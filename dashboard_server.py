"""Local HTTP API that connects the React dashboard to the initial_design agents.

Put this file in the repository root, next to the initial_design folder, and run
it from the root (graph paths depend on the working directory):

    python dashboard_server.py             # Gemini if configured, else offline
    python dashboard_server.py --offline   # never use a model
    python dashboard_server.py --live      # require a key for the selected provider

It answers one question the same way `python -m initial_design` does.
For local development only: it listens on 127.0.0.1 and has no login.
"""
import argparse
import asyncio
import json
import mimetypes
import re
import sys
import threading
import traceback
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import StatisticsError, correlation
from time import perf_counter
from uuid import uuid4

from autogen_core import CancellationToken

from initial_design.agents import Answer, Post, Question, Trace, run
from initial_design.charts import DEFAULT_GRAPH_DIR
from initial_design.cihi import COMPARISON_DIR, LTC_DATASETS, METRIC_NAMES, add_data_arguments, default_data_path
from initial_design.home_reports import HomeReport, lookup_peer_report
from initial_design.questions import NATIONAL_BENCHMARK, local_cihi_request, match_metrics, periods
from initial_design.providers import DEFAULT_PROVIDER, PROVIDERS, api_key, build_client, model_name
from initial_design.trends import Evidence, Query, RateTable

HOST = "127.0.0.1"
FRONTEND_DIST = Path(__file__).resolve().parent / "frontend" / "dist"
MAX_QUESTION_CHARS = 1000
MAX_BODY_BYTES = 1_000_000
run_lock = threading.Lock()  # one question at a time
GRAPH_NAME = re.compile(r"[A-Za-z0-9._-]{1,200}\.png")
EVIDENCE_PREFIXES = ("Evidence:", "Paired evidence", "Source:")
LIVE_EVIDENCE_MARK = "\n\nSupporting evidence\n"
QUERY_STREAM = "application/x-ndjson"
MODEL_DIAGNOSTICS = {"model_text_actions", "model_unavailable", "model_incomplete"}


def scrub(text: str, key: str) -> str:
    return text.replace(key, "[redacted]") if key else text


def print_trace(post: Post, key: str) -> None:
    timestamp = datetime.now().strftime("%H:%M:%S")
    action = post.tool or type(post.content).__name__
    payload = scrub(json.dumps(asdict(post.content), ensure_ascii=False, default=str), key)
    print(f"[{timestamp}] {post.author} {action} {payload}", file=sys.stderr, flush=True)


def progress_message(post: Post) -> str | None:
    if post.tool == "coverage":
        return "Checked the requested indicators and reporting years in the workbook."
    if isinstance(post.content, Evidence):
        count = len(post.content.points)
        return f"Retrieved {count} reported observations." if count else "The lookup found no available observations."
    if post.tool == "lookup_peer_comparison" and hasattr(post.content, "result") and post.content.result.startswith("[E"):
        return "Compared reported rates with peer medians and checked coverage."
    if post.tool in {"run_sql", "analyze_rates"} and post.content.result.startswith("[E"):
        return "Calculated results from the selected dataset."
    if post.tool == "read_rows":
        return "Checked the selected worksheet fields."
    if isinstance(post.content, HomeReport):
        return f"Prepared an evidence table with {len(post.content.rows)} rows."
    if post.tool == "set_intent" and post.content.result.startswith("{"):
        return f"Interpreted goal — {json.loads(post.content.result)['goal'][:240]}"
    if post.tool == "assign":
        role = post.content.result.partition(":")[0]
        return f"Assigned work to {role}."
    if post.tool in {"model_request", "model_wait", "model_response", "model_unavailable", "model_incomplete", "local_recovery"}:
        return post.content.result
    return None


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
    start = next((i + 1 for i, p in enumerate(board.posts) if p.tool == "local_recovery"), 0)
    queries = [p.content for p in board.posts[start:] if isinstance(p.content, Query)]
    found = [p.content for p in board.posts[start:] if isinstance(p.content, Evidence)]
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


def home_evidence(report: HomeReport) -> dict:
    return {
        "rowHeader": "Indicator and fiscal year" if report.time_series else "Indicator",
        "series": report.labels,
        "rows": [{
            "period": (f"{row.title}, {row.year}–{row.year + 1}" if row.year is not None else
                       label(METRIC_NAMES.get(row.title, row.title.casefold())) if report.peer_comparison else row.title),
            "direction": row.direction,
            "values": [str(rate) if rate is not None else None for rate in row.rates],
            "intervals": row.intervals,
            "benchmarks": row.benchmarks,
            "peerCount": row.peer_count,
        } for row in report.rows],
        "sources": [report.source],
    }


def home_conclusion(report: HomeReport) -> dict | None:
    if len(report.request.metrics) != 1 or len(report.labels) != 1:
        return None
    reported = [r for r in report.rows if r.rates[0] is not None]
    if not reported:
        return None
    last = reported[-1]
    year = last.year or report.request.year
    caption = f"{report.labels[0]} · {label(report.request.metrics[0])} in {year}–{year+1}"
    if len(reported) > 1:
        first = reported[0]
        caption += f". Change since {first.year}–{first.year+1} was {last.rates[0] - first.rates[0]:+f} percentage points."
    return {"value": f"{last.rates[0]}%", "caption": caption}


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


def offline_peer_overview(question: str, table: RateTable) -> HomeReport | None:
    if table.workbook_rows is not None:
        return None  # The workbook workflow resolves both snapshots and annual panels.
    if not table.locations or not re.search(r"\b(?:quality of care|overall (?:quality|performance))\b", question, re.I):
        return None
    if not re.search(r"\b(?:compare\w*|versus|vs)\b", question, re.I) or not re.search(
        r"\b(?:other|peer)\b.{0,35}\b(?:homes|facilities)\b", question, re.I
    ):
        return None
    if re.search(r"\b(?:over time|trend|since|by age|by sex|rural|urban|private|public|for-profit|non-profit)\b", question, re.I):
        return None
    try:
        places = table.places.match(question)
        homes = [place for place in places if place.level == "Facility"]
        if len(homes) != 1 or any(place != homes[0] and place.name != homes[0].province for place in places):
            return None
        home = homes[0]
        rates = table.locations[home]
        years = [year for series in rates.values() for year in series]
        if not home.province or not years:
            return None
        start, year = periods(question, (min(years), max(years)), "proportion")
    except ValueError:
        return None
    if start != year:
        return None

    return lookup_peer_report(home, tuple(table.titles), year, table)


def offline_followup(question: str, table: RateTable, history: tuple[dict, ...], card: dict[str, str]) -> str:
    if not table.locations:
        return question
    extrema = re.fullmatch(r"(?:which year (?:was|had the)|when was it)\s+(?:the\s+)?(lowest|highest)[?!.]?", question, re.I)
    if table.workbook_rows is not None and not extrema:
        return question
    if not extrema and not re.match(r"^(?:and\b|what about\b|how about\b)", question, re.I):
        return question
    prior_question = card.get("question")
    if not prior_question:
        prior = next((turn for turn in reversed(history) if turn.get("status", "accepted") == "accepted"), {})
        prior_question = prior.get("resolvedQuestion") or prior.get("question", "")
    if not prior_question:
        return question
    metrics = tuple(table.titles)
    if match_metrics(question, metrics):
        return question
    indicators = match_metrics(prior_question, metrics)
    if len(indicators) != 1:
        return question
    try:
        places = table.places.match(question)
        previous = table.places.match(prior_question)
    except ValueError:
        return question
    year = re.fullmatch(r"(?:and|what about|how about)\s+(?:in\s+)?((?:19|20)\d{2})[?!.]?", question, re.I)
    if year and len(previous) == 2 and table.places.national in previous and NATIONAL_BENCHMARK.search(prior_question):
        local = next(place for place in previous if place != table.places.national)
        return f"Was {indicators[0]} in {local.name} significantly different from the national average in {year[1]}?"
    if len(previous) == 1 and year:
        return f"What was the rate for {indicators[0]} in {previous[0].name} in {year[1]}?"
    if len(previous) == 1 and (len(places) == 1 or extrema):
        coverage = {place: table.coverage(place) for place in previous}
        try:
            prior = local_cihi_request(prior_question, metrics, table.places, coverage)
        except ValueError:
            return question
        if isinstance(prior, Query):
            period = f"in {prior.end}" if prior.start == prior.end else f"from {prior.start} to {prior.end}"
            if extrema:
                return f"Show the {extrema[1].lower()} annual rate for {indicators[0]} in {previous[0].name} {period}?"
            action = "Show the trend for" if prior.start != prior.end else "What was the rate for"
            return f"{action} {indicators[0]} in {places[0].name} {period}?"
    return question


async def ask(question: str, table: RateTable, key: str, *,
              history: tuple[dict, ...] = (), context: dict[str, str] | None = None,
              provider: str = DEFAULT_PROVIDER, graph_dir: Path | None = None,
              trace: Trace | None = None, cancellation_token: CancellationToken | None = None,
              review_mode: str = "standard") -> dict:
    local_question = offline_followup(question, table, history, context or {})
    local_report = offline_peer_overview(local_question, table) if not key else None
    client = build_client(key, provider) if key else None
    board = None
    report = local_report
    if local_report is None:
        try:
            board = await run(question, table, client=client, graph_dir=graph_dir or DEFAULT_GRAPH_DIR,
                              history=history, context=context or {}, local_question=local_question, provider=provider,
                              trace=trace, cancellation_token=cancellation_token, review_mode=review_mode)
        finally:
            if client is not None:
                await client.close()
        if trace is None:
            for post in board.posts:
                if post.tool in MODEL_DIAGNOSTICS:
                    print(scrub(post.content.result, key), file=sys.stderr, flush=True)
        answer = board.latest(Answer)
        report = next((post.content for post in reversed(board.posts) if isinstance(post.content, HomeReport)), None)
        if client is not None and board.route != "coverage" and answer.status not in {"accepted", "partial"}:
            local_report = offline_peer_overview(local_question, table)
    if local_report is not None:
        report = local_report
        status = "accepted" if any(None not in row.rates for row in report.rows) else "insufficient"
        answer = Answer(status, report.evidence_text())
        if trace:
            if board is None:
                trace(Post(author="user", content=Question(question)))
            trace(Post(author="interaction", tool="peer_comparison", content=answer))
    finding = single_finding(board) if board and board.route != "analysis" and answer.status in {"accepted", "partial"} and report is None else None
    if report is not None:
        evidence = home_evidence(report) if report.rows else None
        summary = report.summary if local_report else answer.text.partition(LIVE_EVIDENCE_MARK)[0]
        notes, evidence_text = report.notes, None
    else:
        evidence = evidence_for(*finding) if finding else None
        summary, notes, evidence_text = split_answer(answer.text, set(evidence["sources"]) if evidence else set())
    recovered = client is not None and (local_report is not None or any(post.tool == "local_recovery" for post in board.posts))
    coverage_only = board is not None and board.route == "coverage"
    mode = "offline" if coverage_only or client is None else "local_recovery" if recovered else "model"
    if coverage_only:
        limitations = ["Missing rates cannot be treated as zero or replaced with rates from a different year."]
    else:
        limitations = report.limitations if report is not None else limitations_for(answer, finding, table.filename)
    return {
        "answer": answer.text,
        "resolvedQuestion": board.resolved_question if board and board.resolved_question else local_question,
        "status": answer.status,  # accepted, partial, clarify or insufficient
        "graph": Path(answer.graph.filename).name if answer.graph else None,
        "notice": None,
        "mode": mode,
        "route": "lookup_peer_comparison" if local_report else board.route,
        "provider": PROVIDERS[provider][0] if mode == "model" else None,
        "summary": summary,
        "notes": notes,
        "conclusion": home_conclusion(report) if report else conclusion_for(*finding) if finding else None,
        "evidence": evidence,
        "evidenceText": None if evidence else (evidence_text or None),
        "limitations": limitations,
        **(answer.analysis or {}),
    }


def make_handler(args, table: RateTable, key: str, *, output_dir: Path | None = None):
    graph_dir = output_dir / "graphs" if output_dir else DEFAULT_GRAPH_DIR
    log_path = output_dir / "queries.jsonl" if output_dir else None
    configured_model = model_name(args.provider) if key else None
    active = {}
    active_lock = threading.Lock()

    def trace(post: Post):
        print_trace(post, key)

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_event(self, event_type, **fields):
            self.wfile.write((json.dumps({"type": event_type, **fields}, ensure_ascii=False) + "\n").encode())
            self.wfile.flush()

        async def stream_query(self, question, history, card):
            request_id = uuid4().hex
            token = CancellationToken()
            loop = asyncio.get_running_loop()
            task = asyncio.current_task()

            def stop():
                if not token.is_cancelled():
                    token.cancel()
                    task.cancel()

            def observe(post: Post):
                if args.trace:
                    trace(post)
                elif post.tool in MODEL_DIAGNOSTICS:
                    print(scrub(post.content.result, key), file=sys.stderr, flush=True)
                message = progress_message(post)
                if message:
                    try:
                        self.send_event("progress", agent=post.author, message=scrub(message, key))
                    except ConnectionError:
                        stop()

            with active_lock:
                active[request_id] = lambda: loop.call_soon_threadsafe(stop)
            try:
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", f"{QUERY_STREAM}; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-transform")
                self.send_header("Connection", "close")
                self.end_headers()
                self.send_event("started", requestId=request_id, dataset=table.filename)
                result = await ask(question, table, key, history=tuple(history), context=card,
                                   provider=args.provider, graph_dir=graph_dir, trace=observe, cancellation_token=token,
                                   review_mode=getattr(args,"review_mode","standard"))
                return 200, result
            except (asyncio.CancelledError, ConnectionError):
                return 499, {"status": "cancelled"}
            finally:
                with active_lock:
                    del active[request_id]

        def host_allowed(self):
            port = self.server.server_port
            return self.headers.get("Host") in {f"{HOST}:{port}", f"localhost:{port}"}

        def do_GET(self):
            if not self.host_allowed():
                return self.send_json(403, {"error": "Host not allowed."})
            path = self.path.partition("?")[0]
            if path in {"/", "/index.html"}:
                file = FRONTEND_DIST / "index.html"
                if not file.is_file():
                    return self.send_error(503, "Build the dashboard from the project root with npm --prefix frontend ci and npm --prefix frontend run build, then refresh.")
            elif path.startswith("/api/reports/"):
                name = path.removeprefix("/api/reports/")
                file = (graph_dir / name).resolve()
                if not re.fullmatch(r"peers-[0-9a-f]{18}\.html", name) or file.parent != graph_dir.resolve():
                    return self.send_json(404, {"error": "Not found."})
            elif path.startswith("/api/graphs/"):
                name = path.removeprefix("/api/graphs/")
                file = (graph_dir / name).resolve()
                if not GRAPH_NAME.fullmatch(name) or file.parent != graph_dir.resolve():
                    return self.send_json(404, {"error": "Not found."})
            elif path.startswith(("/assets/", "/figma/")) or path == "/favicon.ico":
                asset = "figma/logo.svg" if path == "/favicon.ico" else path.lstrip("/")
                file = (FRONTEND_DIST / asset).resolve()
                if not file.is_relative_to(FRONTEND_DIST):
                    return self.send_json(404, {"error": "Not found."})
            else:
                return self.send_json(404, {"error": "Not found."})
            if not file.is_file():
                return self.send_json(404, {"error": "Not found."})
            body = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self.host_allowed():
                return self.send_json(403, {"error": "Host not allowed."})
            if self.path not in {"/api/query", "/api/query/cancel"}:
                return self.send_json(404, {"error": "Not found."})
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"error": "Send JSON."})
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= MAX_BODY_BYTES:
                    raise ValueError
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError
                if self.path == "/api/query/cancel":
                    request_id = data.get("requestId")
                    if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
                        return self.send_json(400, {"error": "Send a valid query ID."})
                    with active_lock:
                        cancel = active.get(request_id)
                        if cancel:
                            cancel()
                    return self.send_json(200, {"stopping": cancel is not None})
                question = data["question"]
                if not isinstance(question, str):
                    raise ValueError
                question = question.strip()
                if not question or len(question) > MAX_QUESTION_CHARS:
                    raise ValueError
                context = data.get("context")
                if context is not None and not isinstance(context, dict):
                    raise ValueError
                history = data.get("history", [])
                if not isinstance(history, list):
                    raise ValueError
                for turn in history:
                    if not isinstance(turn, dict) or not {"question", "answer"} <= turn.keys():
                        raise ValueError
                    for name, value in turn.items():
                        if name == "context":
                            if (not isinstance(value, dict) or set(value) - {"title", "text", "question"}
                                    or any(not isinstance(text, str) or len(text) > 1600 for text in value.values())):
                                raise ValueError
                        elif (name not in {"question", "answer", "resolvedQuestion", "status", "graph", "route"}
                              or not isinstance(value, str) or len(value) > 1600):
                            raise ValueError
                card = {name: context[name][:1600] for name in ("title", "text", "question")
                        if context and isinstance(context.get(name), str)}
            except (ValueError, KeyError, TypeError):
                return self.send_json(
                    400, {"error": f"Send a question of 1 to {MAX_QUESTION_CHARS} characters."})
            streaming = QUERY_STREAM in self.headers.get("Accept", "")
            if not run_lock.acquire(blocking=not streaming):
                return self.send_json(409, {"error": "Another query is running on this dashboard."})
            try:
                started_at = datetime.now(timezone.utc).isoformat()
                start = perf_counter()
                http_status = 200
                try:
                    if streaming:
                        http_status, result = asyncio.run(self.stream_query(question, history, card))
                    else:
                        result = asyncio.run(ask(question, table, key, history=tuple(history),
                                                 context=card, provider=args.provider, graph_dir=graph_dir,
                                                 trace=trace if args.trace else None, review_mode=getattr(args,"review_mode","standard")))
                except Exception:
                    print(scrub(traceback.format_exc(), key), file=sys.stderr, flush=True)
                    http_status = 502
                    result = {"error": "The question could not be answered. Check the terminal running dashboard_server.py."}
                result["dataset"] = table.filename
                if log_path is not None:
                    record = {
                        "startedAt": started_at, "dataset": table.filename,
                        "provider": args.provider if key else None, "model": configured_model,
                        "reviewMode": getattr(args,"review_mode","standard"),
                        "elapsedSeconds": round(perf_counter() - start, 3),
                        "request": {"question": question, "history": history, "context": card},
                        "httpStatus": http_status, "response": result,
                    }
                    try:
                        with log_path.open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                    except OSError as error:
                        print(f"Could not save query record to {log_path}: {error}", file=sys.stderr, flush=True)
                        if http_status == 200:
                            result["notice"] = "This answer could not be saved to the query log."
            finally:
                run_lock.release()
            if streaming:
                try:
                    if http_status == 200:
                        self.send_event("result", response=result)
                    elif http_status == 499:
                        self.send_event("cancelled")
                    else:
                        self.send_event("error", message=result["error"])
                except ConnectionError:
                    pass  # The browser has already disconnected.
            else:
                self.send_json(http_status, result)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Dashboard API for initial_design.")
    parser.add_argument("--port", type=int, help="Listen on 8000 by default, 8001 with HL, or 8002 without HL.")
    add_data_arguments(parser)
    parser.add_argument("--output-dir", type=Path,
                        help="Save query records and graphs here instead of the dataset's default output directory.")
    parser.add_argument("--trace", action="store_true", help="Print public blackboard posts and model progress live in the terminal.")
    parser.add_argument("--provider", choices=PROVIDERS, default=DEFAULT_PROVIDER, help="Live model provider (default Gemini).")
    parser.add_argument("--review-mode", choices=("standard","evidence_only","consolidated"), default="standard",
                        help="Choose the shared blackboard verification and efficiency policy (default standard).")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Require a key for the selected live provider.")
    modes.add_argument("--offline", action="store_true", help="Never use a model.")
    args = parser.parse_args()
    data = LTC_DATASETS[args.dataset] if args.dataset else args.data or default_data_path()
    port = args.port if args.port is not None else {"with-hl": 8001, "without-hl": 8002}.get(args.dataset, 8000)
    output_dir = args.output_dir or (COMPARISON_DIR / args.dataset if args.dataset else None)

    env_key = api_key(args.provider)
    if args.live and not env_key:
        raise SystemExit(f"--live needs {args.provider.upper()}_API_KEY. Set it in this terminal first.")
    key = env_key if (args.live or (env_key and not args.offline)) else ""
    try:
        table = RateTable(data)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not read {data}: {error}\n")
    if output_dir:
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "queries.jsonl").touch()
        except OSError as error:
            parser.exit(1, f"Could not prepare the query log in {output_dir}: {error}\n")

    print(f"Data: {data}", flush=True)
    if output_dir:
        print(f"Query log: {output_dir / 'queries.jsonl'}", flush=True)
    mode = f"{PROVIDERS[args.provider][0]} {model_name(args.provider)}" if key else "offline, no model"
    print(f"Mode: {mode}; review policy: {args.review_mode}", flush=True)
    with ThreadingHTTPServer((HOST, port), make_handler(args, table, key, output_dir=output_dir)) as server:
        print(f"Open the dashboard at http://{HOST}:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
