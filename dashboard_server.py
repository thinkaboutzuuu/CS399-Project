"""Local HTTP API that connects the React dashboard to the initial_design agents.

Put this file in the repository root, next to the initial_design folder, and run
it from the root (graph paths depend on the working directory):

    python dashboard_server.py             # model if COHERE_API_KEY is set, else offline
    python dashboard_server.py --offline   # never use a model
    python dashboard_server.py --live      # require COHERE_API_KEY

It answers one question the same way `python -m initial_design` does.
For local development only: it listens on 127.0.0.1 and has no login.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import StatisticsError, correlation

from initial_design import trends
from initial_design.agents import Answer, run
from initial_design.charts import DEFAULT_GRAPH_DIR
from initial_design.cihi import CIHI_PATH
from initial_design.trends import Evidence, Query, RateTable

HOST = "127.0.0.1"
MAX_QUESTION_CHARS = 1000
MAX_BODY_BYTES = 20_000
DEFAULT_MODEL = "command-r-08-2024"
run_lock = threading.Lock()  # one question at a time
GRAPH_NAME = re.compile(r"[A-Za-z0-9._-]{1,200}\.png")
EVIDENCE_PREFIXES = ("Evidence:", "Paired evidence", "Source:")
LIVE_EVIDENCE_MARK = "\n\nSupporting evidence\n"


def default_data_path() -> Path:
    # Same default as initial_design/__main__.py
    return CIHI_PATH if CIHI_PATH.exists() else Path(trends.__file__).with_name("synthetic_rates.csv")


def build_client(key: str):
    # Copied from initial_design/__main__.py. Keep the two in sync.
    from autogen_ext.models.openai import OpenAIChatCompletionClient
    from openai import omit

    return OpenAIChatCompletionClient(
        model=os.getenv("COHERE_MODEL", DEFAULT_MODEL), api_key=key,
        base_url="https://api.cohere.ai/compatibility/v1", timeout=60, max_retries=0,
        extra_body={"tool_choice": omit},
        include_name_in_message=False,
        model_info=dict(family="unknown", vision=False, function_calling=True,
                        json_output=False, structured_output=False),
    )


def scrub(text: str, key: str) -> str:
    return text.replace(key, "[redacted]") if key else text


def label(metric: str) -> str:
    return metric.removesuffix(" in long-term care").capitalize()


def interval(query: Query, evidence: Evidence) -> str:
    first, last = evidence.points[0], evidence.points[-1]
    return f"{first.period} to {last.period}" if first.period else f"{query.start}\u2013{query.end}"


def single_finding(board):
    """The Query and Evidence behind the answer, or None when several queries were read.

    One query can have two evidence entries (endpoints first, then every year).
    The answer uses the latest, as it does in initial_design. With several queries
    the board doesn't say which ones the answer cites, so the structured cards stay
    empty rather than guess.
    """
    queries = [p.content for p in board.posts if isinstance(p.content, Query)]
    found = [p.content for p in board.posts if isinstance(p.content, Evidence)]
    if len(queries) == 1 and found and found[-1].points:
        return queries[0], found[-1]
    return None


def conclusion_for(query: Query, evidence: Evidence):
    points, when = evidence.points, interval(query, evidence)
    where = f"{query.place.name} \u2014 " if query.place and not query.other_place else ""
    name = label(query.metric)
    first_label, second_label = query.labels()
    if query.kind == "proportion":
        return {"value": f"{points[0].rate}%", "caption": f"{where}{name}, {points[0].period or query.start}"}
    if query.kind in ("trend", "net change") and evidence.change is not None:
        return {"value": f"{evidence.change:+f} pts",
                "caption": f"{where}{name}, change in percentage points, {when}"}
    if query.kind == "variation":
        rates = [p.rate for p in points]
        return {"value": f"{min(rates)}%\u2013{max(rates)}%",
                "caption": f"{where}{name}, range of annual rates, {when}"}
    if query.kind == "comparison":
        last = points[-1]
        subject = f"{name}, {first_label} vs {second_label}" if query.other_place else f"{first_label} vs {second_label}"
        return {"value": f"{last.rate}% vs {last.other_rate}%", "caption": f"{subject}, {last.period or last.year}"}
    if query.kind == "relationship" and len(points) > 2:
        try:
            r = correlation([float(p.rate) for p in points], [float(p.other_rate) for p in points])
        except StatisticsError:
            return None
        return {"value": f"r = {r:.2f}", "caption": f"{first_label} and {second_label}, {when}"}
    return None


def evidence_for(query: Query, evidence: Evidence) -> dict:
    two = any(p.other_rate is not None for p in evidence.points)
    series = list(query.labels()) if two else [label(query.metric)]
    rows = [{"period": p.period or str(p.year),
             "values": [str(p.rate)] + ([str(p.other_rate)] if two else [])} for p in evidence.points]
    sources = list(dict.fromkeys(s for s in (evidence.source, evidence.other_source) if s))
    return {"series": series, "rows": rows, "sources": sources}


def limitations_for(answer: Answer, finding, data_name: str) -> list[str]:
    items = []
    if answer.status == "insufficient":
        items.append(answer.text.split("\n")[0])
    if answer.status != "clarify" and data_name == "synthetic_rates.csv":
        items.append("This answer uses the small sample file synthetic_rates.csv, not CIHI data.")
    if finding and answer.status == "accepted":
        query, evidence = finding
        if evidence.scope == "endpoints":
            items.append("Only the first and last years were retrieved, so the years in between were not checked.")
        elif evidence.scope == "single":
            items.append("This is based on one reported value.")
        if query.kind == "variation":
            items.append("This shows the spread of the annual rates only. Establishing randomness would need a statistical model.")
        if query.kind == "relationship":
            if len(evidence.points) <= 2:
                items.append("Only two annual pairs are available to describe the association.")
            items.append("A correlation describes how two rates move together. It does not show that one causes the other.")
    return items


def split_answer(text: str, sources: set[str]):
    """Split the answer text into a summary, extra notes and leftover evidence lines."""
    if LIVE_EVIDENCE_MARK in text:  # model-written answers
        summary, _, evidence = text.partition(LIVE_EVIDENCE_MARK)
        return summary.strip(), [], evidence.strip()
    first, *rest = text.split("\n")
    notes, evidence_lines = [], []
    for line in rest:
        if not line.strip():
            continue
        (evidence_lines if line.startswith(EVIDENCE_PREFIXES) or line in sources else notes).append(line)
    return first, notes, "\n".join(evidence_lines)


async def ask(question: str, table: RateTable, key: str) -> dict:
    client = build_client(key) if key else None
    try:
        board = await run(question, table, client=client, graph_dir=DEFAULT_GRAPH_DIR)
    finally:
        if client is not None:
            await client.close()
    answer = board.latest(Answer)
    notice = None
    if answer.status == "accepted":
        for post in board.posts:
            if post.tool == "model_unavailable":
                notice = scrub(f"{post.content.result} This answer was generated offline.", key)
                break
    finding = single_finding(board) if answer.status == "accepted" else None
    evidence = evidence_for(*finding) if finding else None
    summary, notes, evidence_text = split_answer(answer.text, set(evidence["sources"]) if evidence else set())
    return {
        "answer": answer.text,
        "status": answer.status,  # accepted, clarify or insufficient
        "graph": Path(answer.graph.filename).name if answer.graph else None,
        "notice": notice,
        "summary": summary,
        "notes": notes,
        "conclusion": conclusion_for(*finding) if finding else None,
        "evidence": evidence,
        "evidenceText": None if evidence else (evidence_text or None),
        "limitations": limitations_for(answer, finding, table.filename),
    }


def make_handler(args, table: RateTable, key: str):
    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def host_allowed(self):
            return self.headers.get("Host") in {f"{HOST}:{args.port}", f"localhost:{args.port}"}

        def do_GET(self):
            if not self.host_allowed():
                return self.send_json(403, {"error": "Host not allowed."})
            # Serves only PNG files directly inside the graph folder
            name = self.path.split("?")[0].removeprefix("/api/graphs/")
            graphs = DEFAULT_GRAPH_DIR.resolve()
            file = (graphs / name).resolve()
            if (not self.path.startswith("/api/graphs/") or not GRAPH_NAME.fullmatch(name)
                    or file.parent != graphs or not file.is_file()):
                return self.send_json(404, {"error": "Not found."})
            body = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self.host_allowed():
                return self.send_json(403, {"error": "Host not allowed."})
            if self.path != "/api/query":
                return self.send_json(404, {"error": "Not found."})
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"error": "Send JSON."})
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= MAX_BODY_BYTES:
                    raise ValueError
                data = json.loads(self.rfile.read(length))
                question = data["question"]
                if not isinstance(question, str):
                    raise ValueError
                question = question.strip()
                if not question or len(question) > MAX_QUESTION_CHARS:
                    raise ValueError
                context = data.get("context")
                if context is not None and not isinstance(context, dict):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self.send_json(
                    400, {"error": f"Send a question of 1 to {MAX_QUESTION_CHARS} characters."})
            try:
                with run_lock:
                    result = asyncio.run(ask(question, table, key))
            except Exception:
                print(scrub(traceback.format_exc(), key), file=sys.stderr, flush=True)
                return self.send_json(502, {
                    "error": "The question could not be answered. Check the terminal running dashboard_server.py."})
            # initial_design reads only the question, so selected-card context is not used yet.
            result["contextStatus"] = "not_used" if context else "none"
            result["mode"] = "model" if key else "offline"
            self.send_json(200, result)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Dashboard API for initial_design.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data", type=Path, default=default_data_path(),
                        help="CIHI export or metric,year,rate CSV (same default as python -m initial_design).")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Use the Cohere model team. Needs COHERE_API_KEY.")
    modes.add_argument("--offline", action="store_true", help="Never use a model.")
    args = parser.parse_args()

    env_key = os.getenv("COHERE_API_KEY", "").strip()
    if args.live and not env_key:
        raise SystemExit("--live needs COHERE_API_KEY. Set it in this terminal first.")
    key = env_key if (args.live or (env_key and not args.offline)) else ""
    try:
        table = RateTable(args.data)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Could not read {args.data}: {error}")

    print(f"Data: {args.data}", flush=True)
    if args.data.name == "synthetic_rates.csv":
        print("      (small sample; put cihi.csv in the project root for the real data)", flush=True)
    print(f"Mode: {'Cohere ' + os.getenv('COHERE_MODEL', DEFAULT_MODEL) if key else 'offline, no model'}", flush=True)
    print(f"API listening on http://{HOST}:{args.port}", flush=True)
    ThreadingHTTPServer((HOST, args.port), make_handler(args, table, key)).serve_forever()


if __name__ == "__main__":
    main()
