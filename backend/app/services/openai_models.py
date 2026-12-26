"""What OpenAI's own pages say about the models Edibl names. Read on 26 December 2026:
https://developers.openai.com/api/docs/deprecations and .../models/gpt-6-luna
"""
from urllib.parse import urlsplit

DEFAULT_MODEL = "gpt-6-luna"
# For any other server that speaks the protocol: a gateway or an Azure deployment may
# have only this name, so its default and its requests stay as they were.
GATEWAY_MODEL = "gpt-4o-mini"

SHUTDOWN_DATE = "14 January 2027"
_SHUT_DOWN = frozenset((
    "gpt-4o", "gpt-4o-2024-08-06", "gpt-4o-2024-11-20",
    "gpt-4o-mini", "gpt-4o-mini-2024-07-18",
    "gpt-4.1", "gpt-4.1-2025-04-14", "gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"))


def asks_openai(url) -> bool:
    """OpenAI itself, or one of its regional hosts (eu.api.openai.com)."""
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        return False
    return host == "api.openai.com" or host.endswith(".api.openai.com")


def default_model(url) -> str:
    return DEFAULT_MODEL if asks_openai(url) else GATEWAY_MODEL


def is_shut_down(model, url) -> bool:
    return asks_openai(url) and (model or "").strip() in _SHUT_DOWN


def chat_params(model, url) -> dict:
    """What Chat Completions needs beside the model. gpt-6-luna reasons unless told not
    to, and takes tools here only when it does not. Other models get nothing: they may
    refuse the field, and so may another server."""
    return {"reasoning_effort": "none"} if model == DEFAULT_MODEL and asks_openai(url) else {}


def search_params(model) -> dict:
    """The same for a web search in the Responses API, which only OpenAI itself is asked
    for. Reasoning counts against max_output_tokens, so little of it; "none" can make a
    search worse."""
    return {"reasoning": {"effort": "low"}} if model == DEFAULT_MODEL else {}
