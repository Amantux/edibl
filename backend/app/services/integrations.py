"""Outbound clients for sibling apps (myMeal, HomeHoard).

Bounded (short timeout, no retries) and gracefully degrading: when a sibling is
not configured or unreachable, callers get a clear {configured/reachable:false}
rather than an exception. Edibl is the source of truth for inventory; these are
for pulling recipes/plans (myMeal) or cross-querying non-food items (HomeHoard).
"""
from .outbound import OutboundRefused, client_for, resolve_and_guard
from .sanitize import safe_upstream_detail
import logging
import os

from flask import current_app

from .metrics import record

_LOGGER = logging.getLogger("edibl.integrations")
_TIMEOUT = 8.0        # real data fetches (recipes / plans)
_PROBE_TIMEOUT = 1.5  # bounded probes during add-on discovery (matches myMeal)


def _client(target, token, timeout=None):
    """Build the sibling httpx client from a RESOLVED + GUARDED target.

    Takes ONLY a :class:`~app.services.outbound.ResolvedTarget` — the single
    producer ``resolve_and_guard`` hands back after resolving + guarding — so the
    bearer token is only ever attached to a client that passed the guard. Callers
    resolve first via ``resolve_and_guard``; refusal raises before a client exists.

    Delegates to the single client producer, :func:`app.services.outbound.client_for`.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    # ResolvedTarget.url is the scheme://host[:port][/path] the guard approved
    # (credentials stripped); relative paths join onto that resolved origin.
    return client_for(target, headers=headers, timeout=timeout if timeout is not None else _TIMEOUT)


def _url_refusal(base_url, operator_set=False):
    """SSRF guard at the point of USE for a sibling URL: the curated refusal
    reason, or None when the URL may be reached.

    Policy: url_guard.sibling_url_ok (the LLM opt-in does not apply). The URL is
    set by a household owner (UI override) or the operator (env), and the env
    path bypasses any save-time check, so it is validated here — right before the
    bearer token is attached. *operator_set* says which one is in effect.
    """
    from .url_guard import sibling_url_ok
    ok, err = sibling_url_ok(base_url or "", operator_set=operator_set)
    if ok:
        return None
    # A refused sibling endpoint is a security-relevant event, so it leaves the
    # structured metric trail (log line + ring) before refusing.
    try:
        record("url_guard", ok=False, reason=err)
    except Exception:  # noqa: BLE001 - metrics must never mask the guard's verdict
        pass
    return err or "connected-app URL is not allowed"


def _curated_error(exc, denied_hint=None):
    """What a sibling failure may tell the caller: the status class at most —
    never the upstream body, the exception text or the target URL (that turns
    the integration into a port/status oracle for whoever set the URL).
    *denied_hint* replaces it when the app refused us for want of a credential
    we deliberately did not send (_mymeal_conn)."""
    import httpx
    if isinstance(exc, httpx.HTTPStatusError):
        if denied_hint and exc.response.status_code in (401, 403):
            return denied_hint
        return f"connected app answered with an HTTP {exc.response.status_code // 100}xx error"
    return "connected app is unreachable"


def _get(base_url, token, path, params=None, operator_set=False, denied_hint=None):
    if not base_url:
        return {"configured": False, "reachable": False}
    refusal = _url_refusal(base_url, operator_set)
    if refusal:
        return {"configured": True, "reachable": False, "error": refusal}
    try:
        # The policy verdict above and this connect gate share one policy, so they
        # agree; the gate additionally resolves the host and strips credentials.
        target = resolve_and_guard(base_url, kind="sibling")
    except OutboundRefused:
        return {"configured": True, "reachable": False,
                "error": "connected-app URL is not allowed"}
    try:
        with _client(target, token) as c:
            r = c.get(path, params=params or {})
            r.raise_for_status()
            return {"configured": True, "reachable": True, "data": r.json()}
    except Exception as e:  # noqa: BLE001 - bounded, best-effort
        _LOGGER.warning("integration GET %s%s failed: %s", base_url, path, e)
        return {"configured": True, "reachable": False,
                "error": _curated_error(e, denied_hint)}


def _write(method, base_url, token, path, payload=None, operator_set=False,
           denied_hint=None):
    """POST/PUT/DELETE to a sibling. Same {configured, reachable, data} envelope
    as `_get`; DELETE (204, no body) yields data=None."""
    if not base_url:
        return {"configured": False, "reachable": False}
    refusal = _url_refusal(base_url, operator_set)
    if refusal:
        return {"configured": True, "reachable": False, "error": refusal}
    try:
        target = resolve_and_guard(base_url, kind="sibling")
    except OutboundRefused:
        return {"configured": True, "reachable": False,
                "error": "connected-app URL is not allowed"}
    try:
        with _client(target, token) as c:
            r = c.request(method, path, json=payload)
            r.raise_for_status()
            return {"configured": True, "reachable": True,
                    "data": r.json() if r.content else None}
    except Exception as e:  # noqa: BLE001 - bounded, best-effort
        _LOGGER.warning("integration %s %s%s failed: %s", method, base_url, path, e)
        return {"configured": True, "reachable": False,
                "error": _curated_error(e, denied_hint)}


def _mymeal_overrides():
    try:
        from ..auth import current_group
        from .settings import get_mymeal_overrides
        return get_mymeal_overrides(current_group().id)
    except Exception:  # noqa: BLE001 — no request/group context
        return {}


_MYMEAL_TOKEN_WITHHELD = (
    "myMeal refused the request: the token in the server's configuration is only "
    "sent to the myMeal URL configured with it. Enter a token for this URL next "
    "to it in Settings.")


def is_operator_mymeal_url(url):
    """True when *url* is the one the operator configured (EDIBL_MYMEAL_URL)."""
    from .url_guard import same_base_url
    return same_base_url(url, current_app.config["MYMEAL_URL"])


def _mymeal_conn():
    """(url, token, call_kwargs): the effective myMeal connection.

    The operator's token (EDIBL_MYMEAL_TOKEN) goes only to the operator's URL. A
    household owner may point the UI override anywhere — with open registration
    that is anyone who signs up — so an overridden URL gets only the token saved
    with it. An override naming the operator's own URL counts as the operator's.
    """
    cfg = current_app.config
    ov = _mymeal_overrides()
    ui_url, env_token = ov.get("mymeal_url"), cfg["MYMEAL_TOKEN"]
    operator_set = not ui_url or is_operator_mymeal_url(ui_url)
    token = ov.get("mymeal_token") or (env_token if operator_set else "")
    return (cfg["MYMEAL_URL"] if operator_set else ui_url, token,
            {"operator_set": operator_set,
             "denied_hint": _MYMEAL_TOKEN_WITHHELD if env_token and not token else None})


def mymeal_cfg():
    """Effective myMeal connection: UI-set (persisted) > add-on/env."""
    url, token, _kw = _mymeal_conn()
    return url, token


def mymeal_get(path, params=None):
    url, token, kw = _mymeal_conn()
    return _get(url, token, path, params, **kw)


def mymeal_post(path, payload=None):
    url, token, kw = _mymeal_conn()
    return _write("POST", url, token, path, payload, **kw)


def mymeal_put(path, payload=None):
    url, token, kw = _mymeal_conn()
    return _write("PUT", url, token, path, payload, **kw)


def mymeal_delete(path):
    url, token, kw = _mymeal_conn()
    return _write("DELETE", url, token, path, **kw)


def mymeal_suggest():
    """Rank myMeal recipes by what's in Edibl stock. myMeal fetches Edibl's own stock
    (via /have) and returns {suggestions:[{recipeId,name,slug,haveCount,totalCount,
    missingCount,coverage,missing[]}], ediblAvailable}. Graceful envelope on failure."""
    return mymeal_post("/api/v1/ai/suggest")


def mymeal_use_it_up(days=None, limit=None):
    """Rank myMeal recipes that use soon-expiring Edibl stock. Returns
    {suggestions:[{recipeId,name,slug,uses[],usesCount,soonestDaysLeft}], expiring[]}."""
    body = {}
    if days is not None:
        body["days"] = days
    if limit is not None:
        body["limit"] = limit
    return mymeal_post("/api/v1/ai/use-it-up", body)


def mymeal_recipe(recipe_id):
    """Fetch one myMeal recipe (id or slug) with its ingredients[], for cook/shop."""
    return mymeal_get(f"/api/v1/recipes/{recipe_id}")


def homehoard_get(path, params=None):
    cfg = current_app.config
    # Env / add-on options only — operator-set.
    return _get(cfg["HOMEHOARD_URL"], cfg["HOMEHOARD_TOKEN"], path, params,
                operator_set=True)


def mymeal_public():
    """UI view of the myMeal connection (never returns the token)."""
    url, token = mymeal_cfg()
    ov = _mymeal_overrides()
    env_url = current_app.config["MYMEAL_URL"]
    return {"url": url, "hasToken": bool(token),
            "source": "ui" if ov.get("mymeal_url") else ("addon" if env_url else "none")}


def _supervisor_get(path):
    """GET the Home Assistant Supervisor API (add-on has hassio_api). Returns the
    parsed JSON, or None when not running under the Supervisor / on error."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        # The Supervisor API is an outbound call like any other: resolve + guard the
        # fixed internal supervisor origin before any client (that would carry the
        # supervisor bearer token) is built.
        target = resolve_and_guard("http://supervisor", kind="supervisor")
        with _client(target, token, timeout=_PROBE_TIMEOUT) as c:
            r = c.get(path)
            r.raise_for_status()
            return r.json()
    except Exception as e:  # noqa: BLE001 — best-effort
        _LOGGER.info("supervisor GET %s failed: %s", path, e)
        return None


def _internal_port(info):
    """myMeal's internal port: prefer ingress_port, else the first mapped container
    port, else a sane default."""
    if info.get("ingress_port"):
        return info["ingress_port"]
    for container_port in (info.get("network") or {}):
        try:
            return int(str(container_port).split("/")[0])
        except (ValueError, TypeError):
            continue
    return 8000


MYMEAL_DEFAULT_PORT = 7850
MYMEAL_HEALTH_PATH = "/api/v1/status"  # public status endpoint on myMeal


def _probe_mymeal(host, port):
    """Probe a candidate. Returns {reachable, status, error}. `reachable` is True
    on any status < 500 (a 401/403 still means 'something is there')."""
    import httpx
    url = f"http://{host}:{port}{MYMEAL_HEALTH_PATH}"
    # Candidates come from the Supervisor add-on list and fixed names, never
    # from a household, and the probe carries no token: operator-level trust.
    if _url_refusal(url, operator_set=True):
        return {"reachable": False, "status": None, "error": "not allowed"}
    try:
        target = resolve_and_guard(url, kind="sibling")
        r = httpx.get(target.url, timeout=_PROBE_TIMEOUT)
        return {"reachable": r.status_code < 500, "status": r.status_code, "error": None}
    except Exception as e:  # noqa: BLE001 — absence is the normal case, not an error
        return {"reachable": False, "status": None, "error": type(e).__name__}


def _mymeal_reachable(host, port):
    return _probe_mymeal(host, port)["reachable"]


def _parallel_map(fn, items):
    """Apply `fn` to every item CONCURRENTLY, preserving order. Parallel is the
    whole point of discovery speed: N mostly-dead candidate hosts then cost ~one
    probe timeout total instead of N sequential ones — the old sequential probe
    made 'Find myMeal' take several seconds when some candidates don't answer."""
    import concurrent.futures
    if not items:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(items), 8)) as ex:
        return list(ex.map(fn, items))


def _mymeal_candidate_hosts():
    """(host, port, slug, name, running) candidates to try, deduped by host:port.
    Combines the Supervisor add-on list (when permitted — the default add-on role
    can't read a *sibling* add-on's /info) with fixed internal hostnames, so it
    works with no Supervisor access. Reachability is NOT checked here."""
    seen, out = set(), []

    def add(host, port, slug="", name="", running=None):
        if not host or f"{host}:{port}" in seen:
            return
        seen.add(f"{host}:{port}")
        out.append((host, port, slug, name or slug or "myMeal", running))

    for a in ((_supervisor_get("/addons") or {}).get("data") or {}).get("addons", []):
        name, slug = (a.get("name") or ""), (a.get("slug") or "")
        if "meal" not in f"{name} {slug}".lower():
            continue
        info = (_supervisor_get(f"/addons/{slug}/info") or {}).get("data") or {}
        running = a.get("state") == "started"
        port = _internal_port(info) if info else MYMEAL_DEFAULT_PORT
        add(info.get("hostname") or a.get("hostname"), port, slug, name, running)
        if slug:
            add(f"local-{slug}", port, slug, name, running)
            add(slug.replace("_", "-"), port, slug, name, running)

    for host in ("local-mymeal", "mymeal", "homeassistant.local"):
        add(host, MYMEAL_DEFAULT_PORT)
    return out


def discover_mymeal():
    """Find a companion myMeal on the internal add-on network — returns only
    candidates whose status endpoint actually answers, so it works even when the
    Supervisor denies cross-add-on info queries and never lists a dead host. The
    candidates are probed in parallel, so unreachable hosts don't add up."""
    cands = _mymeal_candidate_hosts()
    reachable = _parallel_map(lambda c: _mymeal_reachable(c[0], c[1]), cands)
    candidates = [
        {"slug": slug, "name": name, "hostname": host, "port": port,
         "url": f"http://{host}:{port}", "running": running}
        for (host, port, slug, name, running), ok in zip(cands, reachable)
        if ok
    ]
    return {"available": True, "candidates": candidates}


def discover_mymeal_debug():
    """Read-only diagnostics for the 'Find myMeal' button: whether the Supervisor
    token is present, whether the add-on list was readable, which add-ons matched,
    and every candidate host tried with its probe result. Contains no secrets."""
    token = bool(os.environ.get("SUPERVISOR_TOKEN"))
    # /addons/self/info is readable by the DEFAULT role, so it isolates the two
    # failure modes: if self works but /addons doesn't, it's a role problem
    # (needs hassio_role: manager); if self also fails, it's token/network.
    self_info = (_supervisor_get("/addons/self/info") or {}).get("data") or {}
    addons_env = _supervisor_get("/addons")
    if not token:
        addons_state = "no-supervisor-token"
    elif addons_env is None:
        addons_state = ("denied-need-manager-role" if self_info
                        else "denied-or-unreachable")
    else:
        addons_state = "ok"
    matched = [{"slug": a.get("slug"), "name": a.get("name"), "state": a.get("state")}
               for a in ((addons_env or {}).get("data") or {}).get("addons", [])
               if "meal" in f"{a.get('name', '')} {a.get('slug', '')}".lower()]
    cands = _mymeal_candidate_hosts()
    probes = _parallel_map(lambda c: _probe_mymeal(c[0], c[1]), cands)
    tried = [{"url": f"http://{host}:{port}", **probe}
             for (host, port, _s, _n, _r), probe in zip(cands, probes)]
    return {"supervisorToken": token, "supervisorAddonsQuery": addons_state,
            "selfHostname": self_info.get("hostname"),
            "matchedAddons": matched, "tried": tried,
            "found": [t["url"] for t in tried if t["reachable"]]}


def mymeal_test():
    """Ping myMeal's planned-ingredients endpoint; returns {configured, reachable}."""
    res = mymeal_get("/api/v1/plan/ingredients")
    return {"configured": res.get("configured", False),
            "reachable": res.get("reachable", False),
            "error": res.get("error"),
            "items": len((res.get("data") or {}).get("items", []))
            if res.get("reachable") else None}


def integration_status():
    cfg = current_app.config
    url, _t = mymeal_cfg()
    return {
        "myMeal": {"configured": bool(url), "url": url},
        "homeHoard": {"configured": bool(cfg["HOMEHOARD_URL"]), "url": cfg["HOMEHOARD_URL"]},
    }
