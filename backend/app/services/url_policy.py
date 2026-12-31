"""SSRF policy for every operator- or owner-supplied outbound URL — the single
source of truth (resolve -> guard -> pin, plus the per-hop redirect re-check).

The LLM base URL, the connected-app (myMeal / HomeHoard) URL, the Postgres
provisioning URL, the barcode product-DB URL and the MCP sidecar's API base all
arrive from places that bypass a save-time check (env, add-on options, per-run
job options, Supervisor discovery),
so this module is the single implementation every save path and point of use
calls: validate_url decides, per call-site context (the table above it), and
llm_url_ok / resolve_and_pin / llm_target_ok / sibling_url_ok / assert_url_ok
are thin wrappers. resolve_and_pin is the same decision for the LLM context,
returning the resolved address as well so a caller can pin the connect target.
:mod:`app.services.url_guard` is the historical import path and re-exports this
module.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
from urllib.parse import urlsplit, urlparse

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

# Kept under the historical logger name: url_guard is this module's compatibility
# surface, and the plain-HTTP-LAN allowance log line is part of the observable
# contract the test suite and operators know. Never the path, query or key.
_LOGGER = logging.getLogger("app.services.url_guard")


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


def _decide(url, *, context, allow_insecure_lan=False, operator_set=False,
            is_base=True):
    """``(ok, error, host, addrs)`` — the whole decision for one outbound URL.

    The verdict every public wrapper returns, plus the host it named and the
    addresses it judged (``None`` when there was nothing to check), so
    :func:`resolve_and_pin` can hand back the address it validated.
    """
    label, appends_path = _CONTEXTS[context]
    if is_base and appends_path:
        err = _query_or_fragment_error(url, label)
        if err:
            return False, err, _hostname(url), None
    err, parsed, host, addrs = _parse_and_resolve(url, label)
    if err or addrs is None:
        return err is None, err, host, addrs
    for addr in addrs:
        if _never_allowed(addr):
            return False, f"{label} host is not allowed", host, None
    if parsed.scheme == "https":
        return True, None, host, addrs
    if context == "llm":
        ok, err = _plain_http_llm(url, host, addrs, allow_insecure_lan)
        return ok, err, host, addrs
    if context == "sibling":
        ok, err = _plain_http_sibling(label, addrs, operator_set)
        return ok, err, host, addrs
    nets = _SERVICE_NETWORKS[context]
    if all(addr.is_loopback or any(addr in net for net in nets) for addr in addrs):
        return True, None, host, addrs
    return False, (f"plain HTTP {label}s are only allowed on loopback or a "
                   "private network; use https:// for a public host"), host, addrs


def _hostname(url):
    """The URL's host, or "" when it has none / cannot be parsed."""
    try:
        return urlparse(str(url)).hostname or ""
    except ValueError:
        return ""


def validate_url(url, *, context, allow_insecure_lan=False, operator_set=False,
                 is_base=True):
    """Return ``(ok, error)`` for an outbound URL under *context*'s policy.

    The single SSRF decision every save path and point of use goes through.
    *allow_insecure_lan* is the LLM owner opt-in (``llm`` only). *operator_set*
    says the URL in effect came from env / an add-on option rather than a
    household's UI override (``sibling`` only). *is_base* is False for a
    redirect hop, which may carry a query string.

    Checks the addresses the host resolves to now; the connection then
    resolves again (no pinned connect — DNS rebinding is the accepted residual
    of ADR-0007). Use :func:`resolve_and_pin` when the validated address is
    wanted too.
    """
    ok, err, _host, _addrs = _decide(
        url, context=context, allow_insecure_lan=allow_insecure_lan,
        operator_set=operator_set, is_base=is_base)
    return ok, err


def resolve_and_pin(url, *, pin=True, allow_insecure_lan=False):
    """Return ``(host, ip, error)`` for an LLM base URL — resolve, guard, pin.

    The same decision :func:`llm_url_ok` gives, in the form that also names the
    address it validated:

    * allowed → ``(host, ip, None)``; ``ip`` is the first resolved address, the
      one a caller pins at connect time (``None`` when *pin* is false or
      nothing resolved).
    * refused → ``(host, None, error)`` — the curated reason.

    A blank URL → ``("", None, None)``: nothing to reach, the caller falls back
    to the configured default. An unresolvable host is allowed through with no
    address to pin (the real request fails instead), and one refused address
    refuses the whole URL — a name answering with both a public and a LAN
    address is never half-allowed.
    """
    ok, err, host, addrs = _decide(
        url, context="llm", allow_insecure_lan=allow_insecure_lan)
    host = host or _hostname(url)
    if not ok:
        return host, None, err
    return host, (str(addrs[0]) if pin and addrs else None), None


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
    """(ok, error) for an LLM base URL — the thin verdict facade over
    :func:`resolve_and_pin`. Called at save time and at the point of use."""
    _host, _ip, err = resolve_and_pin(url, allow_insecure_lan=allow_insecure_lan)
    return err is None, err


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
