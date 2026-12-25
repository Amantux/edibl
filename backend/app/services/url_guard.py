"""SSRF guard for a user-supplied LLM base URL / Ollama host.

The provider base URL is operator-configurable and arrives from several places —
the Settings API, the add-on options, and the environment. Only the API path used
to validate it, so a value set via env/add-on options reached httpx unchecked.
This module is the single implementation both the save path (api/assistant.py)
and the use path (services/assistant.py::_fetch_models) call.

HTTPS is allowed anywhere; plain HTTP only on loopback, or — with the owner
opt-in (LLM_ALLOW_INSECURE_LAN) — on the RFC1918 private LAN, where a
self-hosted Ollama legitimately runs without a certificate. Link-local (notably
the cloud metadata endpoint 169.254.169.254 / fe80::) is always refused, and
the opt-in never relaxes it.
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

# Private networks an OPERATOR-set sibling URL (env / add-on option) may use
# over plain HTTP: RFC1918 plus IPv6 unique-local fc00::/7.
_PRIVATE_NETWORKS = _PRIVATE_LAN + (ipaddress.ip_network("fc00::/7"),)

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
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return f"{label} must be http or https", parsed, None, None
    host = parsed.hostname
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


def _query_or_fragment_error(url, label):
    """A base URL gets a path appended (``/api/chat``, ``/units``…). A ``?`` or
    ``#`` in it would swallow that path and let the caller choose the real
    target path (``http://supervisor/host/reboot?``), so refuse both."""
    if url and ("?" in url or "#" in url):
        return f"{label} must not contain a query string (?) or fragment (#)"
    return None


def llm_url_ok(url, allow_insecure_lan=False):
    """Return (ok, error) for an LLM *base* URL: :func:`llm_target_ok` plus no
    query string or fragment (a path is appended to it). Called at save time
    and at the point of use; the per-hop redirect check uses llm_target_ok,
    since a redirect target may legitimately carry a query string."""
    err = _query_or_fragment_error(url, "base URL")
    if err:
        return False, err
    return llm_target_ok(url, allow_insecure_lan=allow_insecure_lan)


def llm_target_ok(url, allow_insecure_lan=False):
    """Return (ok, error). Blank URL → ok (falls back to the configured default).

    Checks the resolved address now; it is not hardened against DNS-rebinding,
    an acceptable residual for a semi-trusted owner configuring their own
    endpoint.

    Policy: https anywhere; plain HTTP only when every resolved address is
    loopback, or — with *allow_insecure_lan*, the owner opt-in — when every
    resolved address is in the RFC1918 private LAN. Link-local wins over
    everything and is never relaxed, opt-in or not. A plain-HTTP refusal names
    the opt-in, so the save-time 422 tells the owner what to flip.
    """
    err, parsed, host, addrs = _parse_and_resolve(url, "base URL")
    if err or addrs is None:
        return err is None, err
    # Link-local first, never relaxed: cloud-metadata services answer on this
    # range, and no owner opt-in may reach it.
    for addr in addrs:
        if addr.is_link_local:
            return False, "base URL host is not allowed"
    if parsed.scheme == "https":
        return True, None
    # Plain HTTP. Loopback is the single-box install; the opt-in admits the
    # private LAN. Fail closed: one disallowed address refuses the whole URL,
    # so a name resolving to both a LAN and a public address cannot smuggle
    # traffic out.
    if all(addr.is_loopback for addr in addrs):
        return True, None
    # Running as an add-on, the Home Assistant provider's fixed endpoint
    # (http://supervisor/core) is reached over the host-local Supervisor
    # network; trusted by exact URL, not by address range.
    if os.environ.get("SUPERVISOR_TOKEN") and is_ha_core_url(url):
        return True, None
    if allow_insecure_lan and all(
            any(addr in net for net in _PRIVATE_LAN) for addr in addrs):
        # Host only in the log line — never the path, query or userinfo.
        _LOGGER.debug("plain-HTTP LLM base URL allowed on local network: %s", host)
        return True, None
    return False, (
        "plain HTTP base URLs are only allowed on loopback/private LAN networks; "
        "enable the owner option EDIBL_LLM_ALLOW_INSECURE_LAN (add-on option "
        "llm_allow_insecure_lan) to allow plain HTTP on your local network"
    )



def sibling_url_ok(url, operator_set=False):
    """Return (ok, error) for a connected-app (myMeal / HomeHoard) base URL.

    The bearer token rides on this connection and the response is shown to the
    household, so the URL must not become a way to drive or read arbitrary
    devices on the LAN. *operator_set* is True when the URL in effect came from
    env / an add-on option (the operator) rather than a household's UI
    override — with open registration, any registrant owns a household.

    - No query string or fragment (a path is appended).
    - Link-local and unspecified addresses: always refused.
    - https: any other address.
    - plain HTTP, every resolved address must be one of: loopback; running as
      an add-on (SUPERVISOR_TOKEN), the add-on container range 172.30.33.0/24
      (a sibling's ``http://local-<slug>``), plus its fd0c:ac1e:2100::/48 v6
      twin; or, only when *operator_set*, RFC1918 / fc00::/7 (a compose
      network such as ``http://mymeal:8000``). Public plain HTTP: refused.

    Blank → ok; unresolvable host → ok (the request itself fails).
    """
    label = "connected-app URL"
    err = _query_or_fragment_error(url, label)
    if err:
        return False, err
    err, parsed, _host, addrs = _parse_and_resolve(url, label)
    if err or addrs is None:
        return err is None, err
    for addr in addrs:
        if addr.is_link_local or addr.is_unspecified:
            return False, f"{label} host is not allowed"
    if parsed.scheme == "https":
        return True, None
    as_addon = bool(os.environ.get("SUPERVISOR_TOKEN"))
    addon_v4 = as_addon and any(
        addr.version == 4 and addr in _ADDON_RANGE_V4 for addr in addrs)

    def _plain_http_ok(addr):
        if addr.is_loopback:
            return True
        if addon_v4 and (addr in _ADDON_RANGE_V4 or addr in _HASSIO_V6):
            return True
        return operator_set and any(addr in net for net in _PRIVATE_NETWORKS)

    if all(_plain_http_ok(addr) for addr in addrs):
        return True, None
    if not operator_set and all(
            addr.is_loopback or any(addr in net for net in _PRIVATE_NETWORKS)
            for addr in addrs):
        return False, (f"plain HTTP {label}s on a private network are only "
                       "allowed when set by the operator in the environment "
                       "(EDIBL_MYMEAL_URL); use https://")
    return False, (f"plain HTTP {label}s are only allowed on loopback or a "
                   "Home Assistant add-on; use https:// for any other host")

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


def llm_hop_hook(base_url: str, allow_insecure_lan: bool = False):
    """Build the httpx ``request`` event hook enforcing the redirect policy.

    httpx emits this hook once per hop of a followed redirect chain — the initial
    request, then each resolved redirect target — immediately before the transport
    is contacted, so the target is re-validated here right before connecting and
    credentials are dropped when the hop changes origin. Raise to fail closed; a
    same-origin hop forwards its headers unchanged.

    *allow_insecure_lan* is the owner opt-in the base URL was checked with; every
    hop is held to the same policy, so an allowed plain-HTTP LAN base URL does
    not have its own first hop refused.
    """

    def _hook(request) -> None:
        url = str(request.url)
        ok, err = llm_target_ok(url, allow_insecure_lan=allow_insecure_lan)
        if not ok:
            raise ValueError(f"refusing to reach that base URL: {err}")
        if not same_origin(url, base_url):
            strip_credentials(request)

    return _hook
