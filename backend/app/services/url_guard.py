"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Blocks link-local (notably the cloud metadata endpoint 169.254.169.254 / fe80::)
while still allowing loopback and private LAN, where a self-hosted Ollama
legitimately runs (the default single-box install is ``http://localhost:11434``).

Outbound behaviour: httpx follows redirects by default, which would let a public
base URL that answers with a 3xx hop straight into a private or link-local target —
the guard only ever inspected the first URL. Outbound clients therefore disable
redirect-following (``guarded_client``) and every redirect target is re-validated
through :func:`llm_url_ok` (``guarded_exchange``) before it is followed.

Residual risks — accepted, documented
------------------------------------
- DNS rebinding: each check resolves the host afresh, so a resolver that re-points a
  name at a link-local address after a check is refused by the next check; a rebinding
  landing between one check and the following request is not fully mitigated without
  resolver pinning.
- Unresolvable hosts: nothing to refuse at validation time; the real request simply
  fails, which callers already surface as "provider unreachable".
- Userinfo: a base URL carrying userinfo (``http://user@host/``) is refused.
- Redirect hops: after the operator-configured base URL, every redirect target is
  re-validated with private/loopback disallowed, so an outbound chain cannot move
  into loopback (127.0.0.1 / ::1 / ::ffff:127.0.0.1), private LAN, or link-local
  (169.254.169.254 / fe80::) territory.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def guarded_client(**kwargs) -> httpx.Client:
    """Outbound client with httpx redirect-following DISABLED.

    httpx follows redirects by default, so a base URL answering with a 3xx to a
    private or link-local host would be followed with no second look — the SSRF
    guard only ever inspected the first URL. Building with ``follow_redirects=False``
    and re-validating each redirect target in :func:`guarded_exchange` keeps the
    guard authoritative over the whole outbound chain.
    """
    kwargs["follow_redirects"] = False
    return httpx.Client(**kwargs)


def is_redirect(response) -> bool:
    """True when a response is a redirect that carries a Location to re-validate."""
    return response.status_code in _REDIRECT_STATUSES and bool(response.headers.get("location"))


def guarded_exchange(client, method, url, **kwargs):
    """Run one outbound request through the guard, re-validating every redirect.

    ``method`` is the httpx verb the client exposes (``"GET"`` / ``"POST"``). The
    client is expected to come from :func:`guarded_client` (redirects off); a redirect
    response is resolved against the request URL and re-checked with :func:`llm_url_ok`
    before the next hop is made. The first URL is the operator-configured base URL
    (which may legitimately be loopback / private LAN); every hop it lands on
    afterwards is re-validated with private addresses disallowed. Raises
    ``ValueError`` when the target is not allowed.
    """
    ok, err = llm_url_ok(url)
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")
    while True:
        verb = (method or "GET").upper()
        if verb == "GET":
            r = client.get(url, **kwargs)
        elif verb == "POST":
            r = client.post(url, **kwargs)
        else:
            r = client.request(verb, url, **kwargs)
        if not is_redirect(r):
            return r
        url = str(httpx.URL(url).join(r.headers["location"]))
        ok, err = llm_url_ok(url, allow_private=False)
        if not ok:
            raise ValueError(f"refusing to follow redirect to {url}: {err}")


def llm_url_ok(url, *, allow_private: bool = True):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    ``allow_private`` is True for the operator-configured base URL (a self-hosted
    Ollama on loopback / the LAN is the point of the setting) and False for a
    redirect target, which must not move the outbound chain into loopback, private
    or link-local territory.

    Checks the resolved address now; it is not hardened against DNS-rebinding,
    an acceptable residual for a semi-trusted owner configuring their own
    endpoint.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "base URL must be http or https"
    if parsed.username or parsed.password:
        # userinfo (http://user@host/) is not part of the policy; refuse it outright.
        return False, "base URL must not carry userinfo"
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
        if not allow_private and (addr.is_loopback or addr.is_private):
            # A redirect target must not move the outbound chain into an
            # internal address (loopback / private LAN / link-local).
            return False, "base URL host is not allowed"
    return True, None
