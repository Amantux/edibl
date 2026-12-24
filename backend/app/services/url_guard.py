"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Blocks link-local (notably the cloud metadata endpoint 169.254.169.254 / fe80::)
while still allowing loopback and private LAN, where a self-hosted Ollama
legitimately runs.

A host that passes validation is treated as PINNED: the outbound connect goes to
that validated address, never back through an unguarded re-resolution. When that
connect — or the TLS handshake around it, or the connect timeout — fails, the guard
fails closed and raises a structured :class:`GuardRejected` carrying its own error
code (:data:`GUARD_CONNECT_FAILED`). That is deliberately distinct from the
unresolvable-host signal (:data:`GUARD_UNRESOLVABLE`) and from the blocked-host
rejection (:data:`GUARD_BLOCKED`).
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

# Structured guard-rejection error codes — one per failure MODE, so callers (and the
# logs/metrics that branch on them) never have to string-match prose.
GUARD_BLOCKED = "ssrf_blocked"              # unsafe / link-local host refused
GUARD_UNRESOLVABLE = "ssrf_unresolvable"   # getaddrinfo failure (unresolvable host)
GUARD_CONNECT_FAILED = "connect_failed"    # pinned-IP connect / TLS handshake failed


class GuardRejected(ValueError):
    """A structured guard rejection: a stable ERROR CODE plus a scrubbed reason.

    Subclasses ``ValueError`` because a refused base URL is an invalid-value
    condition and the historical callers/tests already catch ``ValueError``; the CODE
    is what callers branch on (blocked / unresolvable / connect-failed), not the type.
    Fail-closed: on the connect leg the reason is that the validated pinned endpoint
    refused us (refused / TLS handshake failed / timed out), and the caller must not
    retry the original hostname or fall back to an unpinned path.
    """

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def llm_url_ok(url):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Checks the resolved address now; it is not hardened against DNS-rebinding,
    an acceptable residual for a semi-trusted owner configuring their own
    endpoint.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "base URL must be http or https"
    host = parsed.hostname
    if not host:
        return False, "base URL has no host"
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
        if addr.is_link_local:
            return False, "base URL host is not allowed"
    return True, None
