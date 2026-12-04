"""Shared Cohere configuration for the two mediator prototypes."""
import os
import sys
from getpass import getpass

from autogen_ext.models.openai import OpenAIChatCompletionClient


def read_key():
    key = os.getenv("COHERE_API_KEY", "").strip()
    if not key and sys.stdin.isatty():
        key = getpass("Paste your Cohere API key (input hidden): ").strip()
    if not key:
        raise ValueError("Set COHERE_API_KEY or enter it at the terminal prompt.")
    return key


def make_client(key: str, model: str):
    return OpenAIChatCompletionClient(
        model=model, api_key=key,
        base_url="https://api.cohere.ai/compatibility/v1", timeout=None, max_retries=0,
        model_info=dict(family="unknown", vision=False, function_calling=False,
                        json_output=True, structured_output=False),
    )
