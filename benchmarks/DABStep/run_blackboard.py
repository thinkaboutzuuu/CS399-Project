"""Run the real CS399 blackboard team on DABStep with official local scoring.

Launch in the terminal where OPENAI_API_KEY is already exported.
The model never receives the answer field, reference file, or task ID.
"""
import argparse
import asyncio
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from blackboard_agent import solve
from initial_design.providers import api_key, build_client, model_name
from upstream.evaluation.scorer import question_scorer

BASE = Path(__file__).resolve().parent
REPO = BASE.parents[1]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def load(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

async def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--split", choices=("dev", "all"), default="dev")
    p.add_argument("--layout", choices=("original","merchant","merchant_csv"), default="merchant")
    p.add_argument("--provider", choices=("openai","cohere","gemini"), default="openai")
    p.add_argument("--max-requests", type=int, default=12)
    p.add_argument("--budget", type=int, default=8)
    p.add_argument("--ids", nargs="+")
    p.add_argument("--out", type=Path)
    p.add_argument("--variant", choices=("baseline", "semantics", "semantic_tools", "general_review", "general_review_raw", "consolidated"), default="baseline")
    p.add_argument("--max-seconds", type=int, default=240)
    p.add_argument("--max-total-input-tokens",type=int,help="Optional soft run ceiling; stop before starting another question after recorded input usage reaches this amount.")
    a=p.parse_args()
    if not api_key(a.provider):
        raise SystemExit("No key exported in this shell. No API call was made.")
    if a.budget < 1 or a.max_requests < 1 or a.max_seconds < 1 or (a.max_total_input_tokens is not None and a.max_total_input_tokens<1):
        p.error("positive budgets and timeout required")
    source=BASE/"data"/"tasks"/f"{a.split}.jsonl"
    context=BASE/"data"/("context" if a.layout == "original" else a.layout)
    rows=load(source)
    if a.ids:
        rows=[r for r in rows if str(r["task_id"]) in a.ids]
        if set(map(lambda r:str(r["task_id"]),rows))!=set(a.ids):
            p.error("unknown task id")
    out=a.out or BASE/"runs"/("blackboard_"+datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True,exist_ok=False)
    # No credentials, provider bodies or private CIHI data in logs.
    commit=subprocess.check_output(["git","rev-parse","HEAD"],cwd=REPO,text=True).strip()
    hashes={str(path.relative_to(REPO)):sha(path) for path in (
          REPO/"initial_design"/"deliberation.py",REPO/"initial_design"/"verification.py",REPO/"initial_design"/"workflow_policy.py",REPO/"initial_design"/"document_index.py",REPO/"initial_design"/"agents.py",BASE/"blackboard_agent.py",
          BASE/"sql_agent.py",BASE/"fee_tools.py",Path(__file__).resolve())}
    hashes.update({str(path.relative_to(BASE)):sha(path) for path in sorted(context.rglob("*")) if path.is_file() and not path.name.startswith(".")})
    cfg=dict(provider=a.provider,model=model_name(a.provider),variant=a.variant,split=a.split,layout=a.layout,
             task_ids=[r["task_id"] for r in rows],max_requests=a.max_requests,source_read_budget=a.budget,
             timeout_seconds=a.max_seconds,soft_input_token_ceiling=a.max_total_input_tokens,commit=commit,task_file_sha256=sha(source),sha256=hashes,
             start_utc=datetime.now(timezone.utc).isoformat())
    (out/"config.json").write_text(json.dumps(cfg,indent=2)+"\n")
    snapshot=out/"source_snapshot"
    for code_path in (REPO/"initial_design"/"deliberation.py", REPO/"initial_design"/"verification.py", REPO/"initial_design"/"workflow_policy.py", REPO/"initial_design"/"document_index.py", REPO/"initial_design"/"agents.py", BASE/"blackboard_agent.py",
                      BASE/"sql_agent.py", BASE/"fee_tools.py", Path(__file__).resolve()):
        target=snapshot/code_path.relative_to(REPO)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(code_path,target)

    print(f"Benchmark run: {out.name}. {len(rows)} tasks, provider {a.provider}, model {model_name(a.provider)}",flush=True)
    client=build_client(api_key(a.provider),a.provider)
    results=[]
    stop_reason=None
    try:
        with (out/"predictions.jsonl").open("x") as preds,(out/"scores.jsonl").open("x") as scores:
            for row in rows:
                task={"question":row["question"],"guidelines":row["guidelines"],"context_dir":str(context)}
                try:
                    result=await asyncio.wait_for(solve(task,client,a.provider,a.budget,a.max_requests,a.variant),a.max_seconds)
                    status=result["status"]
                except asyncio.TimeoutError:
                    result={"agent_answer":"","status":"timeout"}
                    status="timeout"
                except Exception as exc:
                    # Avoid printing raw provider error bodies, which may contain sensitive data.
                    result={"agent_answer":"","status":"exception","error_type":type(exc).__name__}
                    status="exception"
                answer=result["agent_answer"]
                truth=row.get("answer")
                score=None if a.split=="all" else (int(question_scorer(answer,str(truth))) if status=="accepted" else 0)
                prediction={"task_id":row["task_id"],"agent_answer":answer}
                metrics={**prediction,"level":row["level"],"score":score,**{k:v for k,v in result.items() if k!="agent_answer"}}
                preds.write(json.dumps(prediction,ensure_ascii=False)+"\n");preds.flush()
                scores.write(json.dumps(metrics,ensure_ascii=False)+"\n");scores.flush()
                results.append(metrics)
                print(f"{row['task_id']} {row['level']} status={status} score={score} calls={result.get('model_calls','?')} sec={result.get('seconds','?')}",flush=True)
                if a.max_total_input_tokens is not None and sum(r.get("input_tokens",0) for r in results)>=a.max_total_input_tokens:
                    stop_reason="soft input token ceiling reached; remaining tasks not started"
                    print(stop_reason,flush=True)
                    break
                if a.variant=="consolidated" and any(t.get("action")=="model_unavailable" for t in result.get("trace",[])):
                    stop_reason="provider unavailable; stopping rather than repeating failed requests"
                    print(stop_reason,flush=True)
                    break
    finally:
        await client.close()
        summary={}
        for group in ("easy","hard","overall"):
            sel=[r for r in results if group=="overall" or r["level"]==group]
            scored=[r["score"] for r in sel if r["score"] is not None]
            summary[group]={"attempted":len(sel),"scored":len(scored),"correct":sum(scored),
                            "accuracy_pct":round(100*sum(scored)/len(scored),2) if scored else None,
                            "accepted":sum(r["status"]=="accepted" for r in sel),
                            "model_calls":sum(r.get("model_calls",0) for r in sel),
                            "source_reads":sum(r.get("source_reads",0) for r in sel),
                            "tool_errors":sum(r.get("tool_errors",0) for r in sel),
                            "input_tokens":sum(r.get("input_tokens",0) for r in sel),
                            "output_tokens":sum(r.get("output_tokens",0) for r in sel)}
        (out/"summary.json").write_text(json.dumps({"protocol":"official local scorer; dev only; execution failures scored incorrect","config":cfg,"metrics":summary,"complete":len(results)==len(rows),"stop_reason":stop_reason},indent=2)+"\n")
        print(json.dumps(summary,indent=2),flush=True)

if __name__=="__main__":
    asyncio.run(main())

