"""Run DABstep tasks or score saved predictions without a leaderboard service."""
import argparse
import json
import shlex
import subprocess
from datetime import datetime
from pathlib import Path

from upstream.evaluation.scorer import question_scorer

ROOT = Path(__file__).resolve().parent


def records(path):
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            key = str(row["task_id"])
            if key in rows:
                raise ValueError(f"{path}:{line_no} duplicate task_id {key}")
            rows[key] = row
    return rows


def run_command(command, task, context):
    request = {**task, "context_dir": str(context)}
    result = subprocess.run(shlex.split(command), input=json.dumps(request) + "\n",
                            text=True, capture_output=True)
    if result.returncode:
        raise ValueError(f"Agent exited with {result.returncode}. {result.stderr[-500:]}")
    return json.loads(result.stdout)["agent_answer"]


def report(results):
    stats = {}
    for level in ("easy", "hard", "overall"):
        group = [r for r in results if level == "overall" or r["level"] == level]
        if not group:
            continue
        scores = [r["score"] for r in group if r["score"] is not None]
        accuracy = round(sum(scores) / len(scores) * 100, 2) if scores else None
        stats[level] = dict(tasks=len(group), scored=len(scores), correct=sum(scores), accuracy_pct=accuracy)
        label = f"{sum(scores)}/{len(scores)} correct ({accuracy:.2f}%)" if scores else "unscored"
        print(f"{level:8} {label}   {len(group)} selected")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--predictions", type=Path, help="JSONL containing task_id and agent_answer")
    source.add_argument("--agent", help="Command reading one JSON task on stdin and writing one JSON answer")
    source.add_argument("--model", help="Model on an OpenAI-compatible chat server, using the sample SQL agent")
    source.add_argument("--demo", action="store_true", help="Offline scoring smoke test with a constant answer")
    parser.add_argument("--base-url", default="http://localhost:11434/v1")
    parser.add_argument("--split", choices=["all", "dev"], default="dev")
    parser.add_argument("--layout", choices=["original", "merchant", "merchant_csv"], default="original",
                        help="Use the original files, merchant workbook or grouped CSVs")
    parser.add_argument("--level", choices=["easy", "hard"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", nargs="+", help="Space-separated task IDs")
    parser.add_argument("--references", type=Path, help="Local JSONL key with task_id and answer for every selected task")
    parser.add_argument("--out", type=Path, help="New output directory, defaults to runs/<timestamp>")
    args = parser.parse_args()
    context = ROOT / "data" / ("context" if args.layout == "original" else args.layout)
    tasks = records(ROOT / "data/tasks" / (args.split + ".jsonl"))
    keys = records(args.references) if args.references else tasks
    predictions = records(args.predictions) if args.predictions else {}
    ids = [k for k, t in tasks.items() if not args.level or t["level"] == args.level]
    if args.ids:
        if set(args.ids) - set(ids):
            parser.error("Unknown task ID for the requested split and level")
        ids = [k for k in ids if k in args.ids]
    if args.limit is not None and args.limit < 1:
        parser.error("Use a positive limit")
    ids = ids[:args.limit]
    if not ids:
        parser.error("Empty selection")
    if args.predictions and set(ids) - predictions.keys():
        parser.error("Missing predictions for selected tasks. Use --ids or --limit for a subset.")
    if args.references and any(not str(keys.get(k, {}).get("answer", "")).strip()
                               or keys[k]["answer"] is None for k in ids):
        parser.error("Provide a nonempty reference for every selected ID")
    if args.split == "all" and not args.references:
        print("Official test answers are private. Saving predictions only.")
    if args.model:
        from sql_agent import Agent
        agent = Agent(context, args.model, args.base_url)
    out = args.out or ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    out.mkdir(parents=True, exist_ok=False)
    print(f"Output directory {out}", flush=True)
    results = []
    with (out / "predictions.jsonl").open("w", encoding="utf-8") as answers, \
            (out / "scores.jsonl").open("w", encoding="utf-8") as scores:
        for k in ids:
            task = {field: tasks[k][field] for field in ("task_id", "question", "guidelines", "level")}
            if args.agent:
                answer = run_command(args.agent, task, context)
            elif args.model:
                answer = agent.solve(task)
            elif args.demo:
                answer = "Not Applicable"
            else:
                answer = predictions[k]["agent_answer"]
            if not isinstance(answer, (str, int, float)) or isinstance(answer, bool):
                raise ValueError(f"Task {k} needs a string or numeric agent_answer")
            prediction = {"task_id": k, "agent_answer": str(answer)}
            print(json.dumps(prediction, ensure_ascii=False), file=answers, flush=True)
            truth = str(keys[k]["answer"])
            score = question_scorer(str(answer), truth) if truth.strip() else None
            result = {**prediction, "level": task["level"], "score": score}
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), file=scores, flush=True)
    summary = dict(split=args.split, layout=args.layout, model=args.model, demo=args.demo,
                   references="provided" if args.references else "public" if args.split == "dev" else "hidden",
                   metrics=report(results))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from exc
