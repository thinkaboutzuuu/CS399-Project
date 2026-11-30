"""Local HTTP API so the dashboard can send questions through demo.py.

Put this file next to demo.py and mediation.py, then run:
    .venv/bin/python server.py                          # local excerpt, rule rewrite
    .venv/bin/python server.py --live                   # Cohere answers
    .venv/bin/python server.py --live --rewrite model   # Cohere answers and rewrite

For local development only: it listens on 127.0.0.1 and has no login.
"""
import argparse
import asyncio
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from demo import COHERE_TIMEOUT_SECONDS, DEFAULT_COHERE_MODEL, DOCUMENTS, run_route
from mediation import MAX_QUESTION_LENGTH, Query

HOST = "127.0.0.1"
MAX_WORDS = 20
MAX_BODY_BYTES = 10_000
CARD_TITLES = {
    "General Results", "Created Graph", "Conclusion", "Implications", "Limitations",
}


def add_context(question, context):
    """Add the selected card to the question, within the mediator's length limit.

    Returns the question and "none", "sent", "shortened" or "dropped".
    """
    if context is None:
        return question, "none"
    # Leave blank questions unchanged so the mediator still blocks them.
    if not question.strip():
        return question, "dropped"
    title = context["title"]
    text = " ".join(context["text"].split())
    start = f'{question} [Selected dashboard card: {title}'
    room = MAX_QUESTION_LENGTH - len(start) - 1  # 1 for the closing bracket
    if room < 0:
        return question, "dropped"
    if not text:
        return f"{start}]", "sent"
    label = ". Card text: "
    available = room - len(label)
    if available >= len(text):
        return f"{start}{label}{text}]", "sent"
    if available > 0:
        return f"{start}{label}{text[:available]}]", "shortened"
    return f"{start}]", "shortened"


async def answer(question, index, args):
    client = None
    if args.live or args.rewrite == "model":
        from autogen_ext.models.openai import OpenAIChatCompletionClient

        # Same settings as demo.py. The key stays on the server.
        client = OpenAIChatCompletionClient(
            model=os.getenv("COHERE_MODEL", DEFAULT_COHERE_MODEL),
            api_key=os.environ["COHERE_API_KEY"].strip(),
            base_url="https://api.cohere.ai/compatibility/v1",
            model_info={
                "family": "unknown",
                "vision": False,
                "function_calling": False,
                "json_output": False,
                "structured_output": False,
            },
            timeout=COHERE_TIMEOUT_SECONDS,
            max_retries=0,
        )
    try:
        reply = await run_route(
            "mediated",
            Query(question, index, MAX_WORDS),
            receiver_client=client if args.live else None,
            rewrite_client=client if args.rewrite == "model" else None,
        )
        return reply.text
    finally:
        if client is not None:
            await client.close()


def make_handler(args):
    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def allowed_host(self):
            allowed = {f"{HOST}:{args.port}", f"localhost:{args.port}"}
            return self.headers.get("Host") in allowed

        def do_GET(self):
            if not self.allowed_host():
                return self.send_json(403, {"error": "Host not allowed."})
            if self.path != "/api/documents":
                return self.send_json(404, {"error": "Not found."})
            self.send_json(200, {"documents": list(DOCUMENTS)})

        def do_POST(self):
            if not self.allowed_host():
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
                question, index = data["question"], data["index"]
                if not isinstance(question, str) or not isinstance(index, str):
                    raise ValueError
                context = data.get("context")
                if context is not None and not (
                    isinstance(context, dict)
                    and isinstance(context.get("title"), str)
                    and context["title"] in CARD_TITLES
                    and isinstance(context.get("text"), str)
                ):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self.send_json(400, {"error": "Send a question and an index."})
            try:
                full_question, status = add_context(question, context)
                text = asyncio.run(answer(full_question, index, args))
            except Exception:
                traceback.print_exc()
                return self.send_json(
                    502, {"error": "The query failed. Check the server terminal."}
                )
            self.send_json(
                200, {"answer": text, "index": index, "contextStatus": status}
            )

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Dashboard API for the mediator demo.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rewrite", choices=("rules", "model"), default="rules")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if (args.live or args.rewrite == "model") and not os.getenv("COHERE_API_KEY", "").strip():
        raise SystemExit("Set COHERE_API_KEY first.")
    print(f"API listening on http://{HOST}:{args.port}", flush=True)
    ThreadingHTTPServer((HOST, args.port), make_handler(args)).serve_forever()


if __name__ == "__main__":
    main()
