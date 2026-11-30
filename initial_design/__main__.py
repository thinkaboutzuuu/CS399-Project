"""Run from the repository root with python -m initial_design."""
import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict
from getpass import getpass
from pathlib import Path

from .agents import Answer, run
from .charts import DEFAULT_GRAPH_DIR
from .cihi import CIHI_PATH
from .trends import RateTable


async def main() -> None:
    parser = argparse.ArgumentParser(description="Ask the blackboard agents a question about your data.")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("question", nargs="?", help="Question to ask the agents.")
    inputs.add_argument("--input", type=Path, help="Read one question from a UTF-8 text file.")
    parser.add_argument("--data", type=Path,
                        default=CIHI_PATH if CIHI_PATH.exists() else Path(__file__).with_name("synthetic_rates.csv"),
                        help="CIHI export or metric,year,rate CSV. Defaults to the root cihi.csv when present.")
    parser.add_argument("--max-queries", type=int, help="Maximum source reads (default 8 with a model, 2 offline).")
    parser.add_argument("--trace", action="store_true", help="Print each public blackboard post.")
    parser.add_argument("--graph-dir", type=Path, default=DEFAULT_GRAPH_DIR,
                        help="Where to save graphs. Defaults to initial_design/graphs.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Try the model-driven team. Prompt for a Cohere key if needed.")
    modes.add_argument("--offline", action="store_true", help="Use local interpretation and evidence checks without a model.")
    args = parser.parse_args()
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
        table = RateTable(args.data)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    client = None
    key = os.getenv("COHERE_API_KEY", "").strip()
    if args.live or (key and not args.offline):
        from autogen_ext.models.openai import OpenAIChatCompletionClient
        from openai import omit

        if not key and sys.stdin.isatty():
            key = getpass("Paste your Cohere API key (input hidden), then press Return: ").strip()
        if not key:
            parser.error("A Cohere API key is required. Run --live in a terminal or set COHERE_API_KEY.")
        client = OpenAIChatCompletionClient(
            model=os.getenv("COHERE_MODEL", "command-r-08-2024"), api_key=key,
            base_url="https://api.cohere.ai/compatibility/v1", timeout=60, max_retries=0,
            # AutoGen adds tool_choice="auto". Cohere's compatibility API selects tools with the tools field alone.
            extra_body={"tool_choice": omit},
            include_name_in_message=False,
            model_info=dict(family="unknown", vision=False, function_calling=True,
                            json_output=False, structured_output=False),
        )
    try:
        board = await run(question, table, max_queries=args.max_queries, client=client, graph_dir=args.graph_dir)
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
    if answer.status == "accepted":
        for post in board.posts:
            if post.tool == "model_unavailable":
                print(f"{post.content.result} The answer below was generated offline.", file=sys.stderr)
    print(answer.text)
    if answer.graph:
        print(f"Graph: {answer.graph.filename}")


if __name__ == "__main__":
    asyncio.run(main())
