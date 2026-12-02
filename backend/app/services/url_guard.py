"""SSRF policy for outbound URLs — historical import path.

The policy implementation moved to :mod:`app.services.url_policy`, which is now the
single source of truth (resolve -> guard -> pin, plus the per-hop redirect re-check).
This module keeps the historical ``llm_url_ok`` import path working as a thin wrapper
over :func:`app.services.url_policy.resolve_and_pin` — no policy logic lives here.
"""
from __future__ import annotations

from .url_policy import llm_url_ok, resolve_and_pin  # noqa: F401

__all__ = ["llm_url_ok", "resolve_and_pin"]
