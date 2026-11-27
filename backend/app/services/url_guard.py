"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Blocks loopback, private, reserved, multicast and unspecified addresses, plus the
link-local class (notably the cloud metadata endpoint 169.254.169.254 / fe80::), so
no outbound LLM/sibling request can be aimed at an internal or metadata address.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


def llm_url_ok(url, default_url=None):
    """Return (ok, error). Blank URL → checks the configured default instead.

    Checks the resolved address now; it is not hardened against DNS-rebinding,
    an acceptable residual for a semi-trusted owner configuring their own
    endpoint.
    """
    if not url:
        # Blank means "fall back to the configured default base URL" — check it too.
        url = default_url or ""
    if not url:
        # Nothing configured to check (no provider / no default) — nothing to refuse.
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
        # Loopback, private LAN, reserved, multicast and unspecified are refused too.
        if (addr.is_loopback or addr.is_private or addr.is_reserved
                or addr.is_unspecified or addr.is_multicast):
            return False, "base URL host is not allowed"
    return True, None
