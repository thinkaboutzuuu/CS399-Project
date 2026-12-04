"""Command-line sender for the evidence-preserving handoff."""
import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from openai import APIError

from ..mediator_demo.cohere_client import make_client, read_key
from . import Request, Result, cihi_sources, run
from .workflow import HandoffTimeout, progress

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"


def show_result(result: Result, path: Path):
    if result.delivery.route == "approved_rewrite":
        explanation = "Both reviewers approved the prompt sent to the receiver."
    else:
        explanation = "The receiver answered the original question with all original sources."
    print(f"Handoff ({result.delivery.route}): {explanation}", file=sys.stderr)
    if result.delivery.outstanding_issues:
        print("Why the handoff fell back:", file=sys.stderr)
        for issue in result.delivery.outstanding_issues:
            if "drafter returned invalid Candidate JSON" in issue:
                issue = "The drafter’s reply could not be read as a prompt and a list of source quotes."
            print("  " + issue.splitlines()[0], file=sys.stderr)
    print(f"Saved record: {path}", file=sys.stderr)
    print("Receiver’s answer:", file=sys.stderr)
    print(result.answer, flush=True)


def show_request(request: Request):
    print(f"Question: {request.query}", file=sys.stderr)
    for source in request.sources:
        print(f"  {source.id}: {source.text}", file=sys.stderr)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--query", help="Send a question, optionally with CIHI source filters.")
    inputs.add_argument("--input", help="Read a JSON request from this file, or - for standard input.")
    inputs.add_argument("--case", choices=sorted(p.stem for p in CASES.glob("*.json")))
    inputs.add_argument("--result", nargs="?", const="latest", metavar="FILE",
                        help="Display a saved handoff, defaulting to the latest run.")
    parser.add_argument("--max-revisions", type=int, default=2)
    parser.add_argument("--cihi", action="append", metavar="COLUMN=VALUE", default=[],
                        help="Attach rows from the root cihi.csv. Repeat to combine exact column filters.")
    args = parser.parse_args()
    if args.max_revisions < 0:
        parser.error("--max-revisions must be nonnegative")
    directory = HERE.parent / "outputs"
    try:
        if args.result is not None:
            if args.cihi:
                parser.error("--cihi selects sources for a new handoff. Remove --result to start one.")
            if args.result == "latest":
                path = max(directory.glob("handoff-*.json"), key=lambda p: p.stat().st_mtime_ns, default=None)
                if path is None:
                    parser.error("There are no saved handoffs yet. Run ./john_mediator/run.sh omitted first.")
            else:
                path = Path(args.result)
            saved = Result.model_validate_json(path.read_text(encoding="utf-8"))
            show_request(saved.original)
            show_result(saved, path)
            return
        if args.case:
            request = Request.model_validate_json((CASES / f"{args.case}.json").read_text(encoding="utf-8"))
        elif args.input:
            raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
            request = Request.model_validate_json(raw)
        else:
            request = Request(query=args.query if args.query is not None else input("Your question: "))
        if args.cihi:
            filters = {}
            for assignment in args.cihi:
                column, separator, value = assignment.partition("=")
                if not separator or not column or column in filters:
                    parser.error("Use --cihi 'COLUMN=VALUE' once per column.")
                filters[column] = value
            request = Request(query=request.query, sources=[*request.sources, *cihi_sources(filters)])
        model = os.getenv("COHERE_MODEL", "command-r-08-2024")
        print(f"Starting {args.case or 'handoff'} with Cohere ({model})…", file=sys.stderr, flush=True)
        show_request(request)
        client = make_client(read_key(), model)
    except (EOFError, OSError, ValueError) as error:
        parser.error(str(error))
    handler = logging.StreamHandler(sys.stderr)
    previous_level = progress.level
    progress.setLevel(logging.INFO)
    progress.addHandler(handler)
    try:
        result = await run(request, client, max_revisions=args.max_revisions)
    except HandoffTimeout as error:
        raise SystemExit(str(error)) from None
    except APIError as error:
        raise SystemExit(f"Cohere request failed ({type(error).__name__}). Check the connection, key, "
                         "model access, and quota.") from None
    finally:
        progress.removeHandler(handler)
        progress.setLevel(previous_level)
        await client.close()
    directory.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                            prefix=f"handoff-{args.case or 'custom'}-", suffix=".json", delete=False) as trace:
        trace.write(result.model_dump_json(indent=2))
    show_result(result, Path(trace.name))


if __name__ == "__main__":
    asyncio.run(main())
