"""SSRF policy for outbound URLs — historical import path.

The policy implementation lives in :mod:`app.services.url_policy`, which is the
single source of truth (resolve -> guard -> pin, plus the per-hop redirect re-check).
This module keeps the historical ``url_guard`` import path working as a thin
re-export — no policy logic lives here.
"""
from __future__ import annotations

from .url_policy import (  # noqa: F401
    is_credential_header,
    llm_hop_hook,
    llm_url_ok,
    resolve_and_pin,
    same_origin,
    strip_credentials,
)

__all__ = [
    "is_credential_header",
    "llm_hop_hook",
    "llm_url_ok",
    "resolve_and_pin",
    "same_origin",
    "strip_credentials",
]
