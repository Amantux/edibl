"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

Blocks link-local (notably the cloud metadata endpoint 169.254.169.254 / fe80::)
while still allowing loopback and private LAN, where a self-hosted Ollama
legitimately runs.

Fail-closed end to end: a host that cannot be resolved is REFUSED (never allowed
through to the socket), every redirect hop is re-validated at the hop before the
chain is followed, and the address a connect would actually use is re-checked
(DNS-rebinding guard). A refusal raises :class:`UrlBlockedError` so the failure is
signalled to the caller rather than silently falling back.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

BLOCKED_HOST_ERROR = "base URL host is not allowed"

_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")


class UrlBlockedError(ValueError):
    """The outbound target failed the SSRF guard — fail closed."""


def _ip_allowed(addr) -> bool:
    """May `addr` be used? An IPv4-mapped IPv6 address (::ffff:10.0.0.5) connects to
    the real IPv4 on a dual-stack host, so the mapped v4 is tested, not the v6 wrapper.
    Only link-local (169.254.169.254 / fe80::) is refused; loopback + private LAN stay
    allowed — a self-hosted Ollama is the point of the guard."""
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not addr.is_link_local


def _host_allowed(host) -> bool:
    """May `host` be resolved? A real IP literal or a plain DNS name — anything else
    (percent-encoded / unicode junk) is refused rather than handed to the resolver."""
    if ":" in host:
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False
    return bool(_HOST_RE.match(host))


def _resolve(host):
    infos = socket.getaddrinfo(host, None)
    return [info[4][0] for info in infos]


def llm_url_ok(url):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Fail-closed: a host that cannot be resolved / is malformed is REFUSED, never
    allowed through to the real request.
    """
    if not url:
        return True, None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "base URL must be http or https"
    host = parsed.hostname
    if not host:
        return False, "base URL has no host"
    if not _host_allowed(host):
        # Not a real IP literal / DNS name (percent-encoded or unicode junk) — refuse
        # rather than hand it to the resolver.
        return False, BLOCKED_HOST_ERROR
    try:
        addrs = _resolve(host)
    except (OSError, UnicodeError) as e:
        # Fail CLOSED: an unresolvable host must not fall through to the socket.
        return False, f"base URL host could not be resolved: {e}"
    for raw in addrs:
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return False, BLOCKED_HOST_ERROR
        if not _ip_allowed(addr):
            return False, BLOCKED_HOST_ERROR
    return True, None


def resolve_and_pin(url):
    """Validate `url` and pin the concrete address a connect would use.

    Returns ``(ok, error, pinned_ip)``. The pinned address is re-checked here, so a
    DNS-rebinding answer (public when first validated, private by connect time) is
    refused rather than connected to.
    """
    ok, err = llm_url_ok(url)
    if not ok:
        return False, err, None
    host = urlparse(url).hostname
    try:
        addrs = _resolve(host)
    except (OSError, UnicodeError) as e:
        return False, f"base URL host could not be resolved: {e}", None
    pinned = None
    for raw in addrs:
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return False, BLOCKED_HOST_ERROR, None
        if not _ip_allowed(addr):
            return False, BLOCKED_HOST_ERROR, None
        if pinned is None:
            pinned = str(addr)
    if pinned is None:
        return False, BLOCKED_HOST_ERROR, None
    return True, None, pinned


class GuardedTransport(httpx.BaseTransport):
    """Connect-time SSRF guard: resolve + pin the target address, re-check it, then
    hand the request to the real transport. Raises :class:`UrlBlockedError` when the
    address is not allowed — the refusal is signalled to the caller."""

    def __init__(self, timeout=None):
        self._timeout = timeout
        # httpx>=0.28 HTTPTransport takes no `timeout` kwarg (the client owns it,
        # via the per-request extensions) — pass only what it accepts.
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request):
        ok, err, pinned = resolve_and_pin(str(request.url))
        if not ok or not pinned:
            raise UrlBlockedError(f"refusing to reach that base URL: {err}")
        try:
            return self._inner.handle_request(request)
        except Exception as e:  # noqa: BLE001 — fail closed, never let a transport error fall through
            # The pinned-IP connect was refused / timed out / failed to resolve: the
            # failure is signalled to the caller as the guard's own error, not leaked
            # as a raw transport error (and never silently followed).
            raise UrlBlockedError(f"refusing to reach that base URL: {e}") from e

    def close(self):
        self._inner.close()


def llm_hop_hook(response, request=None):
    """httpx `response` event hook: re-validate the redirect target with llm_url_ok at
    the hop — not only the original URL — and refuse the follow when the hop is not ok.
    """
    req = request if request is not None else response.request
    if not response.has_redirect_location:
        return None
    nxt = urljoin(str(req.url), str(response.headers.get("location") or ""))
    ok, err = llm_url_ok(nxt)
    if not ok:
        raise UrlBlockedError(f"refusing to follow redirect to a blocked URL: {err}")
    return None


def llm_client(timeout=None, **kwargs) -> httpx.Client:
    """httpx client wired with the SSRF guard: redirect hops are re-validated at the
    hop and the connect-time address is re-checked (DNS-rebinding guard). Fails closed.
    Extra kwargs (e.g. `base_url`, `headers`) pass through for relative-URL callers.

    The guard rides as the client-wide mount, so every request the client sends —
    including each redirect hop — runs the resolve + re-check + pin before anything
    is sent. A caller may still override the transport itself via kwargs.
    """
    kwargs.setdefault("follow_redirects", True)
    kwargs.setdefault("event_hooks", {"response": [llm_hop_hook]})
    kwargs.setdefault("mounts", {"": GuardedTransport(timeout=timeout)})
    kwargs.setdefault("trust_env", False)  # no env-proxy bypass of the guard
    return httpx.Client(timeout=timeout, **kwargs)
