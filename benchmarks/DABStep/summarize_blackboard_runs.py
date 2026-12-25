"""Produce a matched-task comparison of completed DABStep blackboard runs."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent

def records(path):
    return {str(r["task_id"]):r for r in map(json.loads,path.read_text().splitlines())}

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=ROOT/"BLACKBOARD_RESULTS.md")
    p.add_argument("--runs",nargs="+",type=Path,help="Choose matching run directories in chronological order")
    a=p.parse_args()
    runs=a.runs or sorted(r for r in (ROOT/"runs").glob("blackboard_*") if (r/"summary.json").exists())
    if not runs: raise SystemExit("No completed runs.")
    data=[]
    for run in runs:
        summary=json.loads((run/"summary.json").read_text())
        config=summary["config"]
        scores=records(run/"scores.jsonl")
        if set(scores)!=set(map(str,config["task_ids"])): raise ValueError(f"Incomplete: {run.name}")
        snapshots={}
        for file,source_hash in config["sha256"].items():
            if file.endswith(".py"):
                path=run/"source_snapshot"/file
                snapshots[file]=path.exists() and digest(path)==source_hash
        data.append((run,summary,config,scores,snapshots))
    _,_,base_cfg,base_scores,_=data[0]
    keys=("model","provider","split","layout","max_requests","source_read_budget","timeout_seconds","task_file_sha256","task_ids")
    for run,_,cfg,scores,_ in data:
        if any(cfg[k]!=base_cfg[k] for k in keys) or set(scores)!=set(base_scores):
            raise ValueError(f"Not matched to baseline: {run.name}")
        context={k:v for k,v in cfg["sha256"].items() if k.startswith("data/")}
        base_context={k:v for k,v in base_cfg["sha256"].items() if k.startswith("data/")}
        if context!=base_context: raise ValueError(f"Context files differ: {run.name}")
    lines=["# CS399 DABStep: matched development run results","",
           f"Model: {base_cfg['model']} ({base_cfg['provider']}); layout: {base_cfg['layout']}; split: {base_cfg['split']}; "
           f"{len(base_scores)} tasks; max {base_cfg['max_requests']} model calls and {base_cfg['source_read_budget']} source reads per task.",
           "", "Development-only results using the vendored official scorer. These are not the hidden 450-task leaderboard score. "
           "Tasks were reused for development, so improvements may overfit; execution failures are retained in denominators.", "",
           "| Variant | Easy correct | Hard correct | Overall correct | Accuracy | Model calls | Source reads | Input tokens | Output tokens |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for run,summary,cfg,scores,snapshots in data:
        m=summary["metrics"]; e,h,o=m["easy"],m["hard"],m["overall"]
        lines.append(f"| {cfg['variant']} | {e['correct']}/{e['scored']} | {h['correct']}/{h['scored']} | "
                     f"{o['correct']}/{o['scored']} | {o['accuracy_pct']}% | {o['model_calls']} | {o['source_reads']} | "
                     f"{o['input_tokens']:,} | {o['output_tokens']:,} |")
    lines += ["","## Paired question outcomes","",
              "| Task | Level | "+" | ".join(cfg["variant"] for _,_,cfg,_,_ in data)+" |",
              "|---|---|"+"---|"*len(data)]
    for task_id,row in base_scores.items():
        cols=[]
        for _,_,_,scores,_ in data:
            r=scores[task_id]
            cols.append("Correct" if r["score"]==1 else ("Wrong" if r["status"]=="accepted" else r["status"]))
        lines.append(f"| {task_id} | {row['level']} | "+" | ".join(cols)+" |")
    lines += ["","## Changes vs. baseline",""]
    for run,_,cfg,scores,snapshots in data[1:]:
        gains=[i for i in base_scores if base_scores[i]["score"]==0 and scores[i]["score"]==1]
        losses=[i for i in base_scores if base_scores[i]["score"]==1 and scores[i]["score"]==0]
        lines.append(f"- {cfg['variant']}: {len(gains)} wrong→correct ({', '.join(gains) or 'none'}); {len(losses)} correct→wrong ({', '.join(losses) or 'none'}).")
    lines += ["","## Reproduction / trace locations",""]
    for run,_,cfg,_,snapshots in data:
        lines.append(f"- {cfg['variant']}: `{run.name}`; source snapshot verified files {sum(snapshots.values())}/{len(snapshots)}. "
                     "See config.json, scores.jsonl, predictions.jsonl and summary.json.")
    lines += ["","No public submission was made. Run a non-overlapping holdout and compare a single-agent control with "
              "equivalent tools/model/budget before drawing conclusions about multi-agent architecture or transfer to LTC.",""]
    a.out.write_text("\n".join(lines),encoding="utf-8")
    print(a.out.name,":",len(data),"matched completed runs")

if __name__=="__main__": main()

