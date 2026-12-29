"""SSRF policy for outbound URLs — historical import path.

The policy implementation lives in :mod:`app.services.url_policy`, which is the
single source of truth (resolve -> guard -> pin, plus the per-hop redirect
re-check). This module keeps the historical ``url_guard`` import path working as
a thin re-export — no policy logic lives here.
"""
from __future__ import annotations

from .url_policy import (  # noqa: F401
    GUARD_BLOCKED,
    GUARD_CONNECT_FAILED,
    HA_CORE_URL,
    EndpointUnreachable,
    GuardRejected,
    assert_url_ok,
    is_credential_header,
    is_ha_core_url,
    llm_hop_hook,
    llm_target_ok,
    llm_url_ok,
    resolve_and_pin,
    same_base_url,
    same_origin,
    sibling_url_ok,
    strip_credentials,
    validate_url,
)

__all__ = [
    "GUARD_BLOCKED",
    "GUARD_CONNECT_FAILED",
    "HA_CORE_URL",
    "EndpointUnreachable",
    "GuardRejected",
    "assert_url_ok",
    "is_credential_header",
    "is_ha_core_url",
    "llm_hop_hook",
    "llm_target_ok",
    "llm_url_ok",
    "resolve_and_pin",
    "same_base_url",
    "same_origin",
    "sibling_url_ok",
    "strip_credentials",
    "validate_url",
]
