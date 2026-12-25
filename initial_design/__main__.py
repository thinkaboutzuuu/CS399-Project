"""Run from the repository root with python -m initial_design."""
import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from getpass import getpass
from pathlib import Path

from openai import APIError

from .agents import Answer, run
from .charts import DEFAULT_GRAPH_DIR
from .cihi import COMPARISON_DIR, LTC_DATASETS, add_data_arguments, default_data_path
from .providers import DEFAULT_PROVIDER, PROVIDERS, api_key, build_client, check_error_detail, check_provider, model_name, provider_error
from .trends import RateTable


async def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the blackboard agents a question about your data.")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("question", nargs="?", help="Question to ask the agents.")
    inputs.add_argument("--input", type=Path, help="Read one question from a UTF-8 text file.")
    inputs.add_argument("--check-provider", action="store_true", help="Send one connection check to the selected model.")
    add_data_arguments(parser)
    parser.add_argument("--max-queries", type=int, help="Maximum source reads (default 8 with a model, 2 offline).")
    parser.add_argument("--trace", action="store_true", help="Print each public blackboard post.")
    parser.add_argument("--review-mode", choices=("standard", "evidence_only", "consolidated"), default="standard",
                        help="Optional blinded evidence-only verification policy; same source tools and budget.")
    parser.add_argument("--graph-dir", type=Path, help="Override the default directory for this run's charts.")
    parser.add_argument("--provider", choices=PROVIDERS, default=DEFAULT_PROVIDER, help="Live model provider (default Gemini).")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Try the model-driven team. Prompt for an API key if needed.")
    modes.add_argument("--offline", action="store_true", help="Use local interpretation and evidence checks without a model.")
    args = parser.parse_args()
    if args.check_provider:
        if args.offline:
            parser.error("--check-provider requires a live model.")
        key = api_key(args.provider)
        if not key:
            parser.error(f"Set {args.provider.upper()}_API_KEY in this terminal.")
        model = f"{PROVIDERS[args.provider][0]} {model_name(args.provider)}"
        try:
            await check_provider(key, args.provider)
        except APIError as error:
            status = getattr(error, "status_code", None)
            http = f" (HTTP {status})" if status else ""
            detail = check_error_detail(error.body, key) if args.trace else ""
            reason = provider_error(args.provider, error)
            if detail:
                reason += f"\nProvider message (redacted): {detail}"
            parser.exit(1, f"{model}{http}: {reason}\n")
        except ValueError as error:
            parser.exit(1, f"{model}: {error}\n")
        print(f"{model} connection check passed.")
        return
    data = LTC_DATASETS[args.dataset] if args.dataset else args.data or default_data_path()
    graph_dir = args.graph_dir or (COMPARISON_DIR / args.dataset / "graphs" if args.dataset else DEFAULT_GRAPH_DIR)
    if graph_dir.exists() and not graph_dir.is_dir():
        parser.error(f"Graph output must be a directory: {graph_dir}")
    if args.max_queries is not None and args.max_queries < 1:
        parser.error("--max-queries must be positive")
    try:
        if args.question is None:
            input_path = args.input or Path(__file__).with_name("query.in")
            question = input_path.read_text(encoding="utf-8-sig").strip()
            if not question:
                parser.error(f"{input_path} is empty. Add a question and save the file.")
        else:
            question = args.question
        table = RateTable(data)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    client = None
    key = api_key(args.provider)
    if args.live or (key and not args.offline):
        if not key and sys.stdin.isatty():
            key = getpass(f"Paste your {PROVIDERS[args.provider][0]} API key (input hidden): ").strip()
        if not key:
            parser.error(f"Set {args.provider.upper()}_API_KEY or enter it at the live prompt.")
        client = build_client(key, args.provider)
    try:
        board = await run(question, table, max_queries=args.max_queries, client=client, graph_dir=graph_dir,
                          provider=args.provider, review_mode=args.review_mode)
    except OSError as error:
        parser.exit(1, f"Could not complete the run: {error}\n")
    except ModuleNotFoundError as error:
        parser.exit(1, f"Missing dependency {error.name}. Install the packages in initial_design/requirements.txt.\n")
    finally:
        if client is not None:
            await client.close()
    if args.trace:
        for i, post in enumerate(board.posts, 1):
            payload = json.dumps(asdict(post.content), default=str, ensure_ascii=False)
            tool = f" via {post.tool}" if post.tool else ""
            print(f"{i:02} {post.author} {type(post.content).__name__}{tool} {payload}")
    answer = board.latest(Answer)
    print(answer.text)
    if answer.graph:
        print(f"Graph: {answer.graph.filename}")
    if answer.analysis:
        print(f"Report: {graph_dir / answer.analysis['report']}")


if __name__ == "__main__":
    asyncio.run(main())
