"""SSRF guard for operator- and owner-supplied LLM base URLs.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation every caller funnels through.

Policy shape:

- :func:`validate_url` — the ONE policy function. ``validate_url(url, *, allow_private,
  context) -> (ok, error)`` decides whether an outbound target may be reached at all.
- :func:`llm_url_ok` — the SAVE-TIME wrapper (Settings API / job opts / UI): thin
  pass-through over :func:`validate_url` keeping the historical save semantics — blank
  URL → OK (fall back to the configured default), scheme must be http/https, unresolvable
  host → OK (let the real request fail rather than 500), link-local → rejected.
- :func:`assert_url_ok` — the POINT-OF-USE wrapper (before an outbound client is
  built): the same policy, but raises ``ValueError`` on failure instead of returning an
  error tuple.

Loopback and private LAN stay allowed (``allow_private=True``) — a self-hosted Ollama
legitimately runs there — while the link-local cloud metadata endpoint
(169.254.169.254 / fe80::) is always refused.

Accepted residual: validation resolves the hostname at check time only, so it is not
hardened against DNS rebinding (a previously-checked hostname could be repointed at a
link-local address before the request is made). Accepted for a semi-trusted owner
configuring their own endpoint.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


def validate_url(url, *, allow_private: bool, context: str) -> tuple[bool, str | None]:
    """Return ``(ok, error)`` — the single SSRF policy for a candidate URL.

    ``allow_private=False`` additionally refuses loopback / private-LAN targets (only
    globally-routable addresses pass); the save/use paths for a self-hosted Ollama
    pass ``allow_private=True``.

    ``context`` labels the target in error messages (e.g. ``"base URL"``).

    Blank ``url`` → ``(True, None)`` (nothing configured → nothing to reach; the Home
    Assistant provider uses the Supervisor). Unresolvable host → ``(True, None)`` so the
    real request fails rather than a validation 500.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, f"{context} must be http or https"
    host = parsed.hostname
    if not host:
        return False, f"{context} has no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Unresolvable / malformed host: let the real request fail rather than 500.
        return True, None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real
        # IPv4 on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_link_local or (not allow_private and not addr.is_global):
            return False, f"{context} host is not allowed"
    return True, None


def llm_url_ok(url, *, allow_private: bool = True) -> tuple[bool, str | None]:
    """Save-time guard: may this LLM base URL be persisted / used?

    Thin wrapper over :func:`validate_url` preserving the historical save-time
    semantics: blank URL → OK (fall back to the configured default), the scheme must
    be http/https, an unresolvable host → OK, and a link-local host → rejected. Loopback
    and private LAN stay allowed (``allow_private=True``) where a self-hosted Ollama
    legitimately runs; pass ``allow_private=False`` to refuse those too.
    """
    return validate_url(url, allow_private=allow_private, context="base URL")


def assert_url_ok(url, *, context: str, allow_private: bool = True) -> None:
    """Point-of-use guard: refuse an outbound target before a client is built.

    Same policy as :func:`llm_url_ok` (save-time semantics), but raises ``ValueError``
    instead of returning ``(ok, error)`` so the failure surfaces as a hard error at the
    boundary. Run immediately before building the outbound client.
    """
    ok, err = validate_url(url, allow_private=allow_private, context=context)
    if not ok:
        raise ValueError(f"refusing to reach that {context}: {err}")
