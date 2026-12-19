"""Outbound clients for sibling apps (myMeal, HomeHoard).

Bounded (short timeout, no retries) and gracefully degrading: when a sibling is
not configured or unreachable, callers get a clear {configured/reachable:false}
rather than an exception. Edibl is the source of truth for inventory; these are
for pulling recipes/plans (myMeal) or cross-querying non-food items (HomeHoard).
"""
from .sanitize import safe_upstream_detail
import logging
import os

from flask import current_app

_LOGGER = logging.getLogger("edibl.integrations")
_TIMEOUT = 8.0        # real data fetches (recipes / plans)
_PROBE_TIMEOUT = 1.5  # bounded probes during add-on discovery (matches myMeal)


def _client(base_url, token):
    from .url_guard import pinned_client, resolve_and_validate
    ok, pinned, err = resolve_and_validate(base_url or "")
    if not ok:
        raise ValueError(f"refusing to reach that base URL: {err}")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    # Outbound sibling traffic goes through the pinned transport: the socket
    # connects to the validated address while the original host is kept for the
    # TLS SNI / Host header (a rebound resolver cannot steer it elsewhere).
    # base_url keeps the sibling's relative request paths working (the callers
    # pass bare paths like "/api/v1/recipes").
    return pinned_client(base_url, pinned, headers=headers, timeout=_TIMEOUT,
                         base_url=base_url.rstrip("/"))


def _url_blocked(base_url):
    """SSRF guard at the point of USE for the sibling URL.

    Same policy Edibl already applies to the owner-supplied LLM base URL
    (url_guard.resolve_and_validate): https anywhere, plain HTTP on loopback
    only, link-local (169.254.169.254) always refused. The sibling guard does
    NOT carry the LLM owner opt-in, so a plain-HTTP RFC1918 LAN sibling URL is
    refused too — a sibling on the owner's LAN must serve HTTPS. The myMeal
    URL is set by the same owner at the same trust level and also arrives via
    env / add-on options that bypass any save-time check, so it must be
    validated here — right before the bearer token is attached.
    """
    from .url_guard import resolve_and_validate
    ok, _pinned, _err = resolve_and_validate(base_url or "")
    return not ok


def _get(base_url, token, path, params=None):
    if not base_url:
        return {"configured": False, "reachable": False}
    if _url_blocked(base_url):
        return {"configured": True, "reachable": False,
                "error": "connected-app URL is not allowed"}
    try:
        with _client(base_url, token) as c:
            r = c.get(path, params=params or {})
            r.raise_for_status()
            return {"configured": True, "reachable": True, "data": r.json()}
    except Exception as e:  # noqa: BLE001 - bounded, best-effort
        _LOGGER.warning("integration GET %s%s failed: %s", base_url, path, e)
        return {"configured": True, "reachable": False,
                "error": safe_upstream_detail(e)}


def _write(method, base_url, token, path, payload=None):
    """POST/PUT/DELETE to a sibling. Same {configured, reachable, data} envelope
    as `_get`; DELETE (204, no body) yields data=None."""
    if not base_url:
        return {"configured": False, "reachable": False}
    if _url_blocked(base_url):
        return {"configured": True, "reachable": False,
                "error": "connected-app URL is not allowed"}
    try:
        with _client(base_url, token) as c:
            r = c.request(method, path, json=payload)
            r.raise_for_status()
            return {"configured": True, "reachable": True,
                    "data": r.json() if r.content else None}
    except Exception as e:  # noqa: BLE001 - bounded, best-effort
        _LOGGER.warning("integration %s %s%s failed: %s", method, base_url, path, e)
        return {"configured": True, "reachable": False,
                "error": safe_upstream_detail(e)}


def _mymeal_overrides():
    try:
        from ..auth import current_group
        from .settings import get_mymeal_overrides
        return get_mymeal_overrides(current_group().id)
    except Exception:  # noqa: BLE001 — no request/group context
        return {}


def mymeal_cfg():
    """Effective myMeal connection: UI-set (persisted) > add-on/env."""
    cfg = current_app.config
    ov = _mymeal_overrides()
    return (ov.get("mymeal_url") or cfg["MYMEAL_URL"],
            ov.get("mymeal_token") or cfg["MYMEAL_TOKEN"])


def mymeal_get(path, params=None):
    url, token = mymeal_cfg()
    return _get(url, token, path, params)


def mymeal_post(path, payload=None):
    url, token = mymeal_cfg()
    return _write("POST", url, token, path, payload)


def mymeal_put(path, payload=None):
    url, token = mymeal_cfg()
    return _write("PUT", url, token, path, payload)


def mymeal_delete(path):
    url, token = mymeal_cfg()
    return _write("DELETE", url, token, path)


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
    return _get(cfg["HOMEHOARD_URL"], cfg["HOMEHOARD_TOKEN"], path, params)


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
    import httpx
    try:
        with httpx.Client(base_url="http://supervisor",
                          headers={"Authorization": f"Bearer {token}"},
                          timeout=_PROBE_TIMEOUT) as c:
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
    try:
        r = httpx.get(f"http://{host}:{port}{MYMEAL_HEALTH_PATH}", timeout=_PROBE_TIMEOUT)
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
