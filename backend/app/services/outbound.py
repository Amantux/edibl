"""Outbound target resolution + SSRF guard for producer-side calls.

Single place that turns an operator-supplied outbound URL (LLM base URL, sibling
app URL, ...) into a guarded, resolved target before any HTTP client is built.
Refusal raises :class:`OutboundRefused` — callers never get an ``(ok, err)``
tuple back, they either get a usable :class:`ResolvedTarget` or they stop.
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse, urlunsplit


class OutboundRefused(ValueError):
    """An outbound target was refused by the SSRF guard and must not be contacted."""


@dataclass(frozen=True)
class ResolvedTarget:
    url: str
    host: str
    resolved_ips: tuple
    scheme: str
    tls_hostname: str
    credentials_stripped: bool


def resolve_and_guard(url, kind: str = "llm") -> ResolvedTarget:
    """Resolve ``url`` for an outbound call of ``kind`` and guard it.

    Returns a :class:`ResolvedTarget` when the target is allowed; raises
    :class:`OutboundRefused` when it must not be contacted. Never returns an
    ``(ok, err)`` pair — refusal is an exception.

    - Empty URL → allowed (fallback semantics: the caller falls back to its
      configured default). ``credentials_stripped=True`` (nothing to strip).
    - Scheme must be http/https and a host must be present, else refused.
    - Resolved via ``socket.getaddrinfo``; IPv4-mapped IPv6 is unwrapped before
      the link-local test.
    - Link-local targets are refused (same policy as ``url_guard.llm_url_ok``).
    - Unresolvable hosts are allowed here and fail later at request time, exactly
      like ``url_guard.llm_url_ok`` does.
    """
    raw = url or ""
    if not raw:
        return ResolvedTarget(
            url="", host="", resolved_ips=(), scheme="", tls_hostname="",
            credentials_stripped=True,
        )

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise OutboundRefused(f"the {kind} URL must be http or https")
    host = parsed.hostname
    if not host:
        raise OutboundRefused(f"the {kind} URL has no host")

    credentials_stripped = bool(parsed.username or parsed.password)
    netloc = parsed.netloc.rpartition("@")[2] if "@" in parsed.netloc else parsed.netloc
    path = parsed.path or ""
    if parsed.params:
        path = f"{path};{parsed.params}"
    safe_url = urlunsplit((scheme, netloc, path, parsed.query or "", parsed.fragment or ""))

    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Unresolvable / malformed host: allowed to fail later at request time
        # rather than 500ing here (mirrors url_guard.llm_url_ok).
        return ResolvedTarget(
            url=safe_url, host=host, resolved_ips=(), scheme=scheme,
            tls_hostname=host, credentials_stripped=credentials_stripped,
        )

    resolved_ips: tuple = ()
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real
        # IPv4 on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_link_local:
            raise OutboundRefused(f"the {kind} URL host is not allowed")
        resolved_ips = resolved_ips + (str(addr),)

    return ResolvedTarget(
        url=safe_url, host=host, resolved_ips=resolved_ips, scheme=scheme,
        tls_hostname=host, credentials_stripped=credentials_stripped,
    )


def client_for(target: ResolvedTarget, headers: dict | None = None, timeout: float = 10.0, **extra):
    """Build the httpx client for an ALREADY-RESOLVED + GUARDED target.

    The single place an httpx client is constructed from a :class:`ResolvedTarget`
    (never from a raw operator URL): callers must obtain the target via
    :func:`resolve_and_guard` first — refusal raises before a client exists, so the
    bearer token is only ever attached to a client that passed the guard.
    """
    import httpx
    return httpx.Client(base_url=target.url, headers=headers or {}, timeout=timeout, **extra)
