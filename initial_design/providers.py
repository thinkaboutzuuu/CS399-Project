"""Configuration shared by the dashboard and CLI model clients."""
import os
import re

from openai import APIError

DEFAULT_PROVIDER = "gemini"
PROVIDERS = {
    "openai": ("OpenAI", "gpt-5.4-mini", "https://api.openai.com/v1"),
    "gemini": ("Gemini", "gemini-3.8-flash", "https://generativelanguage.googleapis.com/v1beta/openai/"),
    "cohere": ("Cohere", "command-r-08-2024", "https://api.cohere.ai/compatibility/v1"),
}


def api_key(provider: str) -> str:
    key = os.getenv(f"{provider.upper()}_API_KEY", "").strip()
    return key or (os.getenv("GOOGLE_API_KEY", "").strip() if provider == "gemini" else "")


def model_name(provider: str) -> str:
    return os.getenv(f"{provider.upper()}_MODEL", "").strip() or PROVIDERS[provider][1]


def check_error_detail(body: object, key: str) -> str:
    """Only for the fixed connection probe, never a dashboard request or query log."""
    entries = [body]
    for entry in entries:
        if isinstance(entry, list):
            entries.extend(entry)
        elif isinstance(entry, dict):
            entries.append(entry.get("error"))
            message = entry.get("message")
            if not isinstance(message, str) or not message.strip():
                continue
            if key:
                message = message.replace(key, "[redacted]")
            message = re.sub(r"(?i)(?:bearer\s+|(?:api[_-]?)?key[=:]\s*)[^\s&]+", "[redacted]", message)
            message = re.sub(r"AIza[\w-]+|[\w-]{32,}", "[redacted]", message)
            return " ".join("".join(c if c.isprintable() else " " for c in message).split())[:400]
    return ""


def gemini_bad_request_reason(body: object) -> str:
    """Classify known Google errors without printing provider messages or user data."""
    errors = [body]
    codes = set()
    fields = set()
    statuses = set()
    for entry in errors:
        if isinstance(entry, list):
            errors.extend(entry)
            continue
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("error"), (dict, list)):
            errors.append(entry["error"])
        error = entry
        details = error.get("details", [])
        reasons = set()
        if isinstance(details, list):
            for item in details:
                if not isinstance(item, dict):
                    continue
                reason = item.get("reason")
                if isinstance(reason, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", reason):
                    reasons.add(reason)
                violations = item.get("fieldViolations", [])
                if isinstance(violations, list):
                    for violation in violations:
                        field = violation.get("field") if isinstance(violation, dict) else None
                        if isinstance(field, str) and len(field) <= 120 and re.fullmatch(
                            r"(?:GenerateContentRequest\.)?"
                            r"(?:messages|contents|system_instruction|generation_config|tools|tool_config|model|response_format)"
                            r"(?:\.[a-zA-Z_]{1,32}|\[\d{1,5}\])*", field
                        ):
                            fields.add(field)
        messages = {
            "API_KEY_INVALID": "Gemini rejected the API key. Check GEMINI_API_KEY in the server terminal.",
            "API_KEY_EXPIRED": "The Gemini API key expired. Load a current key in the server terminal.",
            "SERVICE_DISABLED": "The Gemini API is disabled for the Google Cloud project associated with this key.",
            "BILLING_DISABLED": "Gemini reports that billing is disabled for this project.",
            "API_KEY_SERVICE_BLOCKED": "This API key is restricted from using the Gemini API.",
            "API_KEY_IP_ADDRESS_BLOCKED": "This API key does not allow requests from the server's IP address.",
        }
        for code, message in messages.items():
            if code in reasons:
                return message
        codes.update(reasons)
        message = error.get("message", "")
        if isinstance(message, str):
            message = message.casefold()
            if "api key not valid" in message or "api key not found" in message:
                return messages["API_KEY_INVALID"]
            if "api key was reported as leaked" in message:
                return "Gemini blocked this API key after it was reported as leaked. Use a new key."
            if "location is not supported" in message:
                return "Gemini reports that requests from this location are unsupported for the current project or plan."
            if "not supported" in message and "model" in message:
                return "Gemini reports that the configured model or a requested feature is unsupported."
        status = error.get("status")
        if status in ("INVALID_ARGUMENT", "FAILED_PRECONDITION", "PERMISSION_DENIED", "UNAUTHENTICATED"):
            statuses.add(status)
    if fields:
        return f"Gemini rejected these request fields: {', '.join(sorted(fields)[:5])}."
    if "FAILED_PRECONDITION" in statuses:
        return "Gemini reports an unmet project or account requirement. Check project access in Google AI Studio."
    details = ", ".join(sorted(statuses | codes)[:5])
    suffix = f" ({details})" if details else ""
    return f"Gemini rejected the request{suffix}. Check the configured model and project access."


def provider_error(provider: str | None, error: APIError) -> str:
    provider_name = PROVIDERS[provider][0] if provider else "Model service"
    status = getattr(error, "status_code", None)
    if provider == "gemini" and status == 400:
        return gemini_bad_request_reason(error.body)
    if type(error).__name__ == "APITimeoutError":
        return "The connection timed out while waiting for the model."
    if type(error).__name__ == "APIConnectionError":
        return f"The application could not connect to {provider_name}. Check the network connection."
    reasons = {
        400: f"{provider_name} rejected the request format or tool schema.",
        401: f"{provider_name} rejected the API key.",
        403: "The API key does not have permission for this request.",
        404: "The configured model or API endpoint was not found.",
        422: f"{provider_name} could not process the request.",
        429: f"{provider_name}'s rate or usage limit was reached.",
    }
    return reasons.get(status, "The model request failed.")


async def check_provider(key: str, provider: str) -> None:
    """Test the configured client with a fixed message and no workbook data."""
    from autogen_core.models import SystemMessage, UserMessage

    client = build_client(key, provider)
    try:
        reply = await client.create([
            SystemMessage(content="Reply with OK."),
            UserMessage(content="Connection check.", source="board"),
        ])
        if not isinstance(reply.content, str) or not reply.content.strip():
            raise ValueError("The model returned no readable text.")
    finally:
        await client.close()


def build_client(key: str, provider: str = DEFAULT_PROVIDER):
    from autogen_ext.models.openai import OpenAIChatCompletionClient

    return OpenAIChatCompletionClient(
        model=model_name(provider), api_key=key, base_url=PROVIDERS[provider][2],
        timeout=None, max_retries=0, include_name_in_message=False,
        model_info=dict(family="unknown", vision=False, function_calling=True,
                        json_output=False, structured_output=False),
    )
