"""What OpenAI's own pages say about the models Edibl names. Read on 26 December 2026:
https://developers.openai.com/api/docs/deprecations and .../models/gpt-6-luna
"""
DEFAULT_MODEL = "gpt-6-luna"

SHUTDOWN_DATE = "14 January 2027"
_SHUT_DOWN = frozenset((
    "gpt-4o", "gpt-4o-2024-08-06", "gpt-4o-2024-11-20",
    "gpt-4o-mini", "gpt-4o-mini-2024-07-18",
    "gpt-4.1", "gpt-4.1-2025-04-14", "gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"))


def is_shut_down(model) -> bool:
    """For a model asked of OpenAI itself: another server may keep the name."""
    return (model or "").strip() in _SHUT_DOWN


def _is_default(model) -> bool:
    # Gateways put the vendor first: "openai/gpt-6-luna".
    return (model or "").strip().rpartition("/")[2] == DEFAULT_MODEL


def chat_params(model) -> dict:
    """What Chat Completions needs beside the model. gpt-6-luna reasons unless told not
    to, and takes tools here only when it does not. Other models get nothing: they may
    refuse the field, and so may the server."""
    return {"reasoning_effort": "none"} if _is_default(model) else {}


def search_params(model) -> dict:
    """The same for a web search in the Responses API. Reasoning counts against
    max_output_tokens, so little of it; "none" can make a search worse."""
    return {"reasoning": {"effort": "low"}} if _is_default(model) else {}
