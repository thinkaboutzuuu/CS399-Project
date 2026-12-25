"""Read-only, source-attributed lexical retrieval over arbitrary local Markdown documents."""
import math
import re
from collections import Counter
from pathlib import Path

STOP=set("a an the is are was were to of and or in on for by with what which how do does can will would this that".split())
def tokens(text):
    return [x for x in re.findall(r"[a-z0-9]+",text.casefold()) if x not in STOP]

class DocumentIndex:
    def __init__(self, paths):
        self.sections=[]
        for path in sorted(map(Path,paths)):
            txt=path.read_text(encoding="utf-8")
            title=path.name
            pieces=[]
            def emit():
                nonlocal pieces
                if not pieces: return
                content="\n".join(pieces).strip()
                if content:
                    # Keep coherent sections rather than cutting an isolated sentence.
                    self.sections.append({"id":f"D{len(self.sections)+1}","source":path.name,"heading":title,"text":content})
                pieces=[]
            for line in txt.splitlines():
                if re.match(r"^#{1,6}\s+",line):
                    emit(); title=line.lstrip("# ").strip()
                elif sum(len(x)+1 for x in pieces)+len(line)>2200 and pieces and not line.strip():
                    emit()
                else:
                    pieces.append(line)
            emit()
        self.counts=[Counter(tokens(s["heading"]+" "+s["text"])) for s in self.sections]
        self.df=Counter(word for c in self.counts for word in c)
    def catalog(self):
        return [{"id":s["id"],"source":s["source"],"heading":s["heading"]} for s in self.sections]
    def retrieve(self,query=None,section_ids=None,limit=4):
        if not 1<=limit<=8: raise ValueError("limit must be 1–8")
        if section_ids:
            wanted=list(dict.fromkeys(section_ids))
            found={s["id"]:s for s in self.sections}
            if any(x not in found for x in wanted): raise ValueError("Unknown document section ID; use source index.")
            if len(wanted)>limit: raise ValueError("Increase limit or request fewer sections.")
            return [found[x] for x in wanted]
        q=Counter(tokens(query or ""))
        n=len(self.sections)
        scored=[]
        for i,(s,c) in enumerate(zip(self.sections,self.counts)):
            score=sum(min(c[w],3)*math.log((n+1)/(self.df[w]+1))*count for w,count in q.items()) + 2*sum(w in tokens(s["heading"]) for w in q)
            if score>0: scored.append((score,i))
        scored.sort(key=lambda x:(-x[0],x[1]))
        return [self.sections[i] for _,i in scored[:limit]]

