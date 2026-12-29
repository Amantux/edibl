"""SSRF guard for every operator- or owner-supplied outbound URL.

The LLM base URL, the connected-app (myMeal / HomeHoard) URL, the Postgres
provisioning URL, the barcode product-DB URL and the MCP sidecar's API base all
arrive from places that bypass a save-time check (env, add-on options, per-run
job options, Supervisor discovery),
so this module is the single implementation every save path and point of use
calls: validate_url decides, per call-site context (the table above it), and
llm_url_ok / llm_target_ok / sibling_url_ok / assert_url_ok are thin wrappers.

Policy: https anywhere; plain HTTP on loopback only (the single-box install);
a plain-HTTP RFC1918 private-LAN base URL — the common self-hosted-Ollama
case — needs the owner opt-in (LLM_ALLOW_INSECURE_LAN / add-on option
llm_allow_insecure_lan). Public addresses stay HTTPS-only. Link-local (notably
the cloud metadata endpoint 169.254.169.254 / fe80::) is always refused, and
the opt-in never relaxes it.

The host is resolved ONCE, every resolved address is validated, and the
outbound client is pinned to the validated addresses (:func:`pinned_client`) —
the socket connects to a validated IP while keeping the original host for the
TLS SNI and the Host header, so a resolver that changed between the check and
the connect (DNS rebinding) is refused at connect time. A host that cannot be
resolved is still allowed through to the request (ADR-0001's documented
residual): there is nothing to validate and nothing to pin.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
from typing import Iterable
from urllib.parse import urlsplit, urlparse

import httpx

# The ranges the owner opt-in (LLM_ALLOW_INSECURE_LAN) admits for plain HTTP:
# the RFC1918 private LAN set. Deliberately not ipaddress.is_private, which is
# too broad (it also covers 100.64/10 carrier-grade NAT and friends).
_PRIVATE_LAN = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

# The Home Assistant Supervisor's add-on network, from the Supervisor source
# (home-assistant/supervisor @2fe5dc97, supervisor/const.py:70-72):
#   DOCKER_IPV4_NETWORK_MASK  = 172.30.32.0/23   (the whole "hassio" bridge)
#   DOCKER_IPV4_NETWORK_RANGE = 172.30.33.0/24   (IPRange add-on containers get)
#   DOCKER_IPV6_NETWORK_MASK  = fd0c:ac1e:2100::/48
# supervisor/docker/network.py:183-210 hands the low 172.30.32.x addresses to the
# gateway (.1), Supervisor (.2), DNS (.3), audio, cli and observer. Only the
# add-on allocation range is admitted for a sibling, never those.
_ADDON_RANGE_V4 = ipaddress.ip_network("172.30.33.0/24")
# The IPv6 subnet has no separate add-on range, so a v6 address in it is only
# accepted alongside a v4 address in _ADDON_RANGE_V4 for the same name (a
# dual-stack add-on), never on its own.
_HASSIO_V6 = ipaddress.ip_network("fd0c:ac1e:2100::/48")
_HASSIO_V4 = ipaddress.ip_network("172.30.32.0/23")

# Private networks an OPERATOR-set sibling URL (env / add-on option) may use
# over plain HTTP: RFC1918 plus IPv6 unique-local fc00::/7.
_PRIVATE_NETWORKS = _PRIVATE_LAN + (ipaddress.ip_network("fc00::/7"),)

# What the LLM owner opt-in admits for plain HTTP: the private networks plus
# the 100.64.0.0/10 CGNAT space Tailscale assigns to its peers (from #108). An
# explicit list, not ipaddress.is_private, which reads False for 100.64/10 and
# is otherwise too broad (TEST-NET, benchmarking, 0.0.0.0/8).
_LLM_LOCAL_NETWORKS = _PRIVATE_NETWORKS + (ipaddress.ip_network("100.64.0.0/10"),)

# The Home Assistant provider's one and only endpoint: HA Core's API proxied by
# the Supervisor. The Supervisor token is sent to it, so the provider never
# talks to any other base URL (services/assistant.py), and the guard trusts
# exactly this origin + /core path when running as an add-on.
HA_CORE_URL = "http://supervisor/core"

_LOGGER = logging.getLogger(__name__)


def is_ha_core_url(url) -> bool:
    """True for HA_CORE_URL itself or a path under it — no userinfo, port,
    query, fragment or dot segment, so nothing can steer the request elsewhere.
    httpx collapses ``/core/../host/reboot`` to ``/host/reboot``; a percent sign
    or backslash is refused outright, since either can spell a dot segment that
    a server further along decodes."""
    try:
        p = urlsplit(url or "")
        port = p.port
    except ValueError:
        return False
    return (p.scheme == "http" and p.hostname == "supervisor" and port is None
            and not p.username and not p.password and not p.query
            and not p.fragment and "?" not in url and "#" not in url
            and "%" not in p.path and "\\" not in p.path
            and not {".", ".."} & set(p.path.split("/"))
            and (p.path == "/core" or p.path.startswith("/core/")))


def _parse_and_resolve(url, label):
    """Shared front half of every URL check: (error, parsed, host, addrs).

    ``error`` is set for a URL that must be refused outright (bad scheme, no
    host). ``addrs`` is None when there is nothing to check — a blank URL (falls
    back to the configured default) or an unresolvable host (the real request
    fails later rather than a validation 500) — and otherwise the resolved
    addresses, with IPv4-mapped IPv6 unwrapped to the IPv4 it connects to.
    """
    if not url:
        return None, None, None, None
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        # e.g. "http://[::1/x" (unbalanced IPv6 bracket): refuse cleanly rather
        # than let urlparse's ValueError become a 500 (from #84).
        return f"{label} is not a valid URL", None, None, None
    if parsed.scheme not in ("http", "https"):
        return f"{label} must be http or https", parsed, None, None
    if not host:
        return f"{label} has no host", parsed, None, None
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        # Unresolvable / malformed host: let the real request fail rather than 500.
        return None, parsed, host, None
    addrs = []
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        # An IPv4-mapped IPv6 address (::ffff:169.254.169.254) connects to the real
        # IPv4 on a dual-stack host, so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        addrs.append(addr)
    return None, parsed, host, addrs


# Structured outcome codes (from #114), so callers and logs branch on the
# failure MODE, never on prose.
GUARD_BLOCKED = "ssrf_blocked"          # the policy refused the target
GUARD_CONNECT_FAILED = "connect_failed"  # an allowed target could not be connected


class GuardRejected(ValueError):
    """The guard's policy refused an outbound URL (code ``ssrf_blocked``).

    Subclasses ValueError because the existing callers and tests catch that.
    ``str()`` is the curated reason — safe to return across the API boundary.
    """

    code = GUARD_BLOCKED

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class EndpointUnreachable(Exception):
    """An ALLOWED endpoint could not be connected to (refused, TLS handshake,
    connect timeout) — code ``connect_failed``. Deliberately not a
    GuardRejected: nothing was refused, and the user must not be told so."""

    code = GUARD_CONNECT_FAILED

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _query_or_fragment_error(url, label):
    """A base URL gets a path appended (``/api/chat``, ``/units``…). A ``?`` or
    ``#`` in it would swallow that path and let the caller choose the real
    target path (``http://supervisor/host/reboot?``), so refuse both."""
    if url and ("?" in url or "#" in url):
        return f"{label} must not contain a query string (?) or fragment (#)"
    return None


# One policy, explicit per call-site context (from #109). Every context: http
# or https only, a host is required, blank passes (callers fall back to a
# configured default), an unresolvable host passes (the request itself fails),
# and every resolved address is judged — one disallowed address refuses the
# URL. A base URL — one the app appends a path to — may not carry a query
# string or fragment. The never-allowed addresses (_never_allowed: link-local —
# the cloud metadata endpoint — unspecified, multicast, reserved) are refused
# on any scheme in every context; HTTPS is otherwise allowed. Contexts differ
# in where PLAIN HTTP may go:
#
#   llm          plain HTTP: loopback; as an add-on exactly http://supervisor/core;
#                a private network or 100.64/10 only with the owner opt-in
#                (LLM_ALLOW_INSECURE_LAN). Key + prompts.
#   sibling      plain HTTP: loopback; as an add-on the add-on container range;
#                other private networks only when operator-set. Bearer token +
#                read-back to the household.
#   provisioner  plain HTTP: loopback or a private network. Code-chosen
#                candidates (Supervisor discovery / add-on list), provisioning
#                token, run before the app starts.
#   barcode      plain HTTP: loopback or a private network. Env / add-on option
#                only (operator-set); carries the product-DB key.
#   mcp          plain HTTP: loopback, a private network or 100.64/10 (a
#                Tailscale peer). Env only (EDIBL_MCP_API); every tool call
#                carries the MCP API token.
# "A private network" is RFC1918 or IPv6 unique-local fc00::/7 everywhere.
#
# context -> (label used in messages, the app appends a path to it)
_CONTEXTS = {
    "llm": ("base URL", True),
    "sibling": ("connected-app URL", True),
    "provisioner": ("provisioning URL", False),
    "barcode": ("barcode DB URL", False),
    "mcp": ("MCP API URL", True),
}

# Extra plain-HTTP networks for the operator-only "service" contexts.
_SERVICE_NETWORKS = {
    "provisioner": _PRIVATE_NETWORKS,
    "barcode": _PRIVATE_NETWORKS,
    "mcp": _LLM_LOCAL_NETWORKS,
}


def _never_allowed(addr):
    """Addresses no context may reach, whatever the scheme or opt-in.

    Link-local is the cloud metadata endpoint (169.254.169.254, fe80::).
    Unspecified (0.0.0.0, ::) connects to the local host on most stacks, and
    multicast / reserved (224/4, 240/4, 255.255.255.255) are never a real
    endpoint (from #107). Loopback is excluded from the reserved test because
    Python files ::1 under the reserved ::/8 block.
    """
    return (addr.is_link_local or addr.is_unspecified or addr.is_multicast
            or (addr.is_reserved and not addr.is_loopback))


def _check_url(url, *, context, allow_insecure_lan=False, operator_set=False,
               is_base=True):
    """Resolve ONCE and apply *context*'s policy: ``(error, parsed, host, addrs)``.

    ``error`` is the curated refusal (None when the URL may be reached);
    ``addrs`` are the addresses that were judged — exactly the ones
    :func:`resolve_and_validate` hands back to pin at connect time. None when
    there is nothing to check (a blank URL, or a host that does not resolve:
    ADR-0001's documented pass-through).
    """
    label, appends_path = _CONTEXTS[context]
    if is_base and appends_path:
        err = _query_or_fragment_error(url, label)
        if err:
            return err, None, None, None
    err, parsed, host, addrs = _parse_and_resolve(url, label)
    if err or addrs is None:
        return err, parsed, host, None
    for addr in addrs:
        if _never_allowed(addr):
            return f"{label} host is not allowed", parsed, host, None
    if parsed.scheme == "https":
        return None, parsed, host, addrs
    if context == "llm":
        ok, err = _plain_http_llm(url, host, addrs, allow_insecure_lan)
    elif context == "sibling":
        ok, err = _plain_http_sibling(label, addrs, operator_set)
    else:
        nets = _SERVICE_NETWORKS[context]
        ok = all(addr.is_loopback or any(addr in net for net in nets)
                 for addr in addrs)
        err = None if ok else (
            f"plain HTTP {label}s are only allowed on loopback or a "
            "private network; use https:// for a public host")
    return (None if ok else err), parsed, host, (addrs if ok else None)


def validate_url(url, *, context, allow_insecure_lan=False, operator_set=False,
                 is_base=True):
    """Return ``(ok, error)`` for an outbound URL under *context*'s policy.

    The single SSRF decision every save path and point of use goes through.
    *allow_insecure_lan* is the LLM owner opt-in (``llm`` only). *operator_set*
    says the URL in effect came from env / an add-on option rather than a
    household's UI override (``sibling`` only). *is_base* is False for a
    redirect hop, which may carry a query string.

    Checks the addresses the host resolves to now; callers that build the
    outbound client themselves use :func:`resolve_and_validate` instead, which
    returns those same judged addresses for the connect-time pin.
    """
    err, _parsed, _host, _addrs = _check_url(
        url, context=context, allow_insecure_lan=allow_insecure_lan,
        operator_set=operator_set, is_base=is_base)
    return err is None, err


def resolve_and_validate(url, *, context="llm", allow_insecure_lan=False,
                         operator_set=False, is_base=True):
    """Return ``(ok, pinned, error)``: the verdict plus the addresses to pin.

    ``pinned`` is the list of validated address strings the outbound client
    connects to (``None`` when there is nothing to pin: a blank URL falls back
    to the configured default, and a host that does not resolve is passed
    through — ADR-0001's documented residual — with the real request failing
    later). The addresses are the very ones :func:`validate_url` judged: the
    host is resolved once, every address is checked, and the pin makes the
    connect land on a checked address instead of a re-resolved one (DNS
    rebinding).
    """
    err, _parsed, _host, addrs = _check_url(
        url, context=context, allow_insecure_lan=allow_insecure_lan,
        operator_set=operator_set, is_base=is_base)
    if err:
        return False, None, err
    if not addrs:
        return True, None, None
    pinned = []
    for addr in addrs:
        ip = str(addr)
        if ip not in pinned:
            pinned.append(ip)
    return True, pinned, None


def assert_url_ok(url, *, context):
    """Point-of-use form of :func:`validate_url` for the operator-only contexts
    (provisioner, mcp): raise :class:`GuardRejected` with the curated reason."""
    ok, err = validate_url(url, context=context, operator_set=True)
    if not ok:
        raise GuardRejected(f"refusing to reach that {_CONTEXTS[context][0]}: {err}")


def _plain_http_llm(url, host, addrs, allow_insecure_lan):
    """LLM plain HTTP: the API key and the prompts ride on this connection.

    Loopback (the single-box install); running as an add-on, exactly the Home
    Assistant provider's fixed endpoint (trusted by URL, not address range);
    a private network or Tailscale's 100.64/10 only with the owner opt-in."""
    if all(addr.is_loopback for addr in addrs):
        return True, None
    if os.environ.get("SUPERVISOR_TOKEN") and is_ha_core_url(url):
        return True, None
    local = all(addr.is_loopback
                or any(addr in net for net in _LLM_LOCAL_NETWORKS) for addr in addrs)
    if allow_insecure_lan and local:
        # Host only in the log line — never the path, query or userinfo.
        _LOGGER.debug("plain-HTTP LLM base URL allowed on local network: %s", host)
        return True, None
    if local:
        # Only here would the opt-in change the verdict, so only here name it.
        return False, (
            "plain HTTP base URLs are only allowed on loopback/private LAN networks; "
            "enable the owner option EDIBL_LLM_ALLOW_INSECURE_LAN (add-on option "
            "llm_allow_insecure_lan) to allow plain HTTP on your local network"
        )
    return False, ("plain HTTP base URLs are not allowed for a public host; "
                   "use https://")


def _plain_http_sibling(label, addrs, operator_set):
    """Connected-app plain HTTP: the bearer token rides on it and the response is
    shown to the household, so a household owner (any registrant) must not be
    able to aim it at the LAN. Every address must be: loopback; as an add-on,
    the add-on container range (plus its v6 twin beside a v4 add-on address);
    or — only when *operator_set* — RFC1918 / fc00::/7."""
    as_addon = bool(os.environ.get("SUPERVISOR_TOKEN"))
    addon_v4 = as_addon and any(
        addr.version == 4 and addr in _ADDON_RANGE_V4 for addr in addrs)

    def _ok(addr):
        if addr.is_loopback:
            return True
        if addon_v4 and (addr in _ADDON_RANGE_V4 or addr in _HASSIO_V6):
            return True
        return operator_set and any(addr in net for net in _PRIVATE_NETWORKS)

    if all(_ok(addr) for addr in addrs):
        return True, None
    if not operator_set and all(
            addr.is_loopback or any(addr in net for net in _PRIVATE_NETWORKS)
            for addr in addrs):
        return False, (f"plain HTTP {label}s on a private network are only "
                       "allowed when set by the operator in the environment "
                       "(EDIBL_MYMEAL_URL); use https://")
    return False, (f"plain HTTP {label}s are only allowed on loopback or a "
                   "Home Assistant add-on; use https:// for any other host")


def llm_url_ok(url, allow_insecure_lan=False):
    """(ok, error) for an LLM base URL — validate_url, context ``llm``. Called at
    save time and at the point of use."""
    return validate_url(url, context="llm", allow_insecure_lan=allow_insecure_lan)


def llm_target_ok(url, allow_insecure_lan=False):
    """(ok, error) for one hop of an LLM request (may carry a query string)."""
    return validate_url(url, context="llm", allow_insecure_lan=allow_insecure_lan,
                        is_base=False)


def sibling_url_ok(url, operator_set=False):
    """(ok, error) for a connected-app (myMeal / HomeHoard) base URL —
    validate_url, context ``sibling``. The LLM opt-in has no effect."""
    return validate_url(url, context="sibling", operator_set=operator_set)


# --- Per-hop redirect policy -------------------------------------------------
#
# The base URL is validated at the point of USE (llm_url_ok above, plus
# _assert_base_url_ok / _fetch_models in the assistant), but the outbound request
# can be answered with a redirect that moves to another origin. The per-hop policy
# lives here, next to the guard, so the redirect-following path re-validates every
# resolved target and drops credentials on an origin change — no duplicated guard.

_RE_CREDENTIAL_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization"}
)
_API_KEY_SUFFIX = "api-key"


def _origin(url) -> tuple:
    """(scheme, host, port) of a URL, with default ports normalised away."""
    parts = urlsplit(str(url))
    scheme = (parts.scheme or "").lower()
    port = parts.port
    if scheme == "http" and port == 80:
        port = None
    elif scheme == "https" and port == 443:
        port = None
    return (scheme, (parts.hostname or "").lower(), port)


def same_origin(url_a, url_b) -> bool:
    """True when two URLs share the same origin (scheme + host + port)."""
    return _origin(url_a) == _origin(url_b)


def same_base_url(url_a, url_b) -> bool:
    """True when two base URLs name the same destination: equal as written, or
    equal after normalising case, default port and trailing slashes. Anything
    ambiguous (userinfo, query, fragment, unparseable) only matches as written."""
    a, b = str(url_a or "").strip(), str(url_b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True

    def _norm(url):
        p = urlsplit(url)
        if not p.hostname or "@" in p.netloc or "?" in url or "#" in url:
            return None
        return (*_origin(url), p.path.rstrip("/"))

    try:
        norm = _norm(a)
        return norm is not None and norm == _norm(b)
    except ValueError:
        return False


def is_credential_header(name) -> bool:
    """True for Authorization / Cookie / Proxy-Authorization / X-Api-Key-style headers."""
    key = (name or "").lower()
    if key in _RE_CREDENTIAL_HEADERS:
        return True
    # X-Api-Key-style custom auth headers: `x-api-key`, `X-API-KEY`, `vendor-api-key`, ...
    return key.endswith(_API_KEY_SUFFIX)


def strip_credentials(request) -> None:
    """Drop every credential-bearing header from an outbound hop, in place."""
    for key in [k for k in list(request.headers) if is_credential_header(k)]:
        del request.headers[key]


def _resolved(url):
    """The addresses *url* resolves to now, or None (blank / unparseable /
    unresolvable)."""
    _err, _parsed, _host, addrs = _parse_and_resolve(url, "URL")
    return addrs


def _host_local_kind(addr):
    """'loopback' / 'hassio' for an address that never leaves this machine —
    loopback, or the Home Assistant Supervisor's bridge network (Supervisor,
    DNS, gateway and every add-on) — else None."""
    if addr.is_loopback:
        return "loopback"
    if addr in _HASSIO_V4 or addr in _HASSIO_V6:
        return "hassio"
    return None


# Request-extension key marking a chain whose initial request was already checked.
_REDIRECTED = "edibl_redirected"


def llm_hop_hook(base_url: str, allow_insecure_lan: bool = False):
    """Build the httpx ``request`` event hook enforcing the redirect policy.

    httpx emits this hook once per hop of a followed redirect chain — the initial
    request, then each resolved redirect target — immediately before the transport
    is contacted, so the target is re-validated here right before connecting and
    credentials are dropped when the hop changes origin (scheme, host or port).
    Raise to fail closed; a same-origin hop forwards its headers unchanged.

    Every request is held to the base URL's own policy (with the opt-in it was
    checked with), so the initial one gets the verdict the base URL got. A real
    hop also gets two redirect rules, judged on ALL resolved addresses:

    1. If the base URL has ANY global address, a hop to a different host must
       resolve only to global addresses — a public endpoint cannot bounce the
       client (and a replayed 307/308 POST body) onto the LAN, and a name mixing
       a public and a private address does not count as "local". An
       unresolvable base URL is treated as public (the stricter reading).
    2. A hop may never land on loopback or the Home Assistant network unless the
       base URL itself resolves only to that same kind of address — so a LAN
       server cannot redirect onto the Supervisor or HA Core either.

    A LAN or loopback server redirecting http -> https on its own host still
    works. httpx's own cap (max_redirects, set by the caller) bounds the chain.
    """
    base_host = (urlsplit(base_url or "").hostname or "").lower()
    base_addrs = _resolved(base_url)
    base_public = base_addrs is None or any(a.is_global for a in base_addrs)
    base_kinds = ({_host_local_kind(a) for a in base_addrs}
                  if base_addrs else {None})

    def _hook(request) -> None:
        url = str(request.url)
        # httpx copies a request's extensions onto the redirect it builds from it,
        # so only a hop arrives marked. An unmarked request elsewhere than the
        # base URL is treated as a hop too: fail closed if that ever changes.
        is_hop = _REDIRECTED in request.extensions or not same_origin(url, base_url)
        request.extensions[_REDIRECTED] = True
        ok, err = llm_target_ok(url, allow_insecure_lan=allow_insecure_lan)
        if ok and is_hop:
            addrs = _resolved(url) or []
            if (base_public and (request.url.host or "").lower() != base_host
                    and not all(a.is_global for a in addrs)):
                ok, err = False, ("a public base URL may not redirect to a "
                                  "private or local address")
            else:
                for a in addrs:
                    kind = _host_local_kind(a)
                    if kind and base_kinds != {kind}:
                        ok, err = False, ("a redirect may not move onto loopback "
                                          "or the Home Assistant network")
                        break
        if not ok:
            raise GuardRejected(f"refusing to reach that base URL: {err}")
        if not same_origin(url, base_url):
            strip_credentials(request)

    return _hook


class PinnedHTTPTransport(httpx.HTTPTransport):
    """httpx transport that connects the socket to a pre-validated IP while keeping
    the original host for the TLS SNI and the Host header.

    :func:`resolve_and_validate` already resolved the LLM base URL host ONCE and
    validated every address it resolved to; this transport makes the *outbound* request
    actually land on one of those validated addresses instead of re-resolving at connect
    time (the DNS-rebinding / poisoned-recursive-resolver hole). The Host header and the
    TLS SNI both stay the ORIGINAL hostname, so the request is still name-addressed to
    the pinned IP.
    """

    def __init__(
        self,
        pinned_ip: str,
        pinned_port: int,
        *,
        host: str | None = None,
        validated: Iterable[str] = (),
        **httpx_kwargs,
    ) -> None:
        super().__init__(**httpx_kwargs)
        addresses = tuple(validated)
        if not addresses or pinned_ip not in addresses:
            # Fail closed: never send outbound traffic to an address that was not
            # validated in the first place.
            raise ValueError(
                f"refusing to pin outbound traffic to {pinned_ip!r}: "
                f"not in the validated set {list(addresses)}"
            )
        self._pinned_ip = pinned_ip
        self._pinned_port = pinned_port
        self._host = (host or "").lower() or None
        self._validated_addresses = addresses

    @property
    def pinned_address(self) -> str:
        """The address outbound requests will connect to (always a validated address)."""
        return self._pinned_ip

    def _connect_address(self) -> str:
        """Resolve the pinned address NOW — at connect time — and return it.

        The address a socket would actually reach is re-derived from the resolver at
        the moment of the connect, so a resolver that changed between the check
        (:func:`resolve_and_validate`) and now (DNS rebinding / poisoned resolver) is
        seen here and refused by the caller when it is not the validated address.
        """
        infos = socket.getaddrinfo(self._pinned_ip, self._pinned_port, type=socket.SOCK_STREAM)
        addr = ipaddress.ip_address(infos[0][4][0])
        # An IPv4-mapped IPv6 address connects to the real IPv4 on a dual-stack host,
        # so test the mapped v4, not the v6 wrapper.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if self._host is not None and (url.host or "").lower() != self._host:
            # A redirect hop to another origin: the per-hop policy already
            # re-validated it, and this pin names the BASE host's address —
            # applying it here would deliver the hop to the wrong server.
            return super().handle_request(request)
        # The Host header keeps the ORIGINAL host (name-based virtual hosting),
        # without any userinfo the URL may carry.
        host_header = url.netloc.decode("ascii").rpartition("@")[2] or url.host
        pinned_request = httpx.Request(
            method=request.method,
            url=url.copy_with(host=self._pinned_ip,
                              port=url.port or (443 if url.scheme == "https" else 80)),
            headers=request.headers,
            content=request.content,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        pinned_request.headers["Host"] = host_header
        # Connect to the pinned IP; TLS SNI + Host stay the original hostname. The
        # address we are about to reach must STILL be one of the validated ones —
        # fail closed if the connect-time resolution moved elsewhere.
        if self._connect_address() not in self._validated_addresses:
            raise ValueError(
                f"refusing to pin outbound traffic to {self._pinned_ip!r}: "
                f"not in the validated set {list(self._validated_addresses)}"
            )
        return super().handle_request(pinned_request)


def pinned_client(url, pinned_addresses, **client_kwargs) -> httpx.Client:
    """Return an :class:`httpx.Client` that connects to a validated pinned address.

    Thin factory over :class:`PinnedHTTPTransport`: the outbound client is built on a
    transport that connects the socket to the validated IP while keeping the original
    host for the TLS SNI and the Host header — i.e. the request goes to the address that
    was validated, never to a re-resolved one.

    Refuses (raises ``ValueError``) when there is no validated address to pin to or when
    the address to pin to is not one of the validated addresses.
    """
    addresses = tuple(pinned_addresses or ())
    if not addresses:
        raise ValueError(
            "refusing to make an outbound LLM request: no validated address to pin to"
        )
    parsed = urlparse(url) if url else None
    port = parsed.port if (parsed is not None and parsed.port) else (
        443 if (parsed is not None and parsed.scheme == "https") else 80
    )
    transport = PinnedHTTPTransport(
        pinned_ip=addresses[0], pinned_port=port,
        host=parsed.hostname if parsed is not None else None,
        validated=addresses,
    )
    return httpx.Client(transport=transport, **client_kwargs)