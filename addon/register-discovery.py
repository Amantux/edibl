#!/usr/bin/env python3
"""Register Edibl with the Home Assistant Supervisor so the Edibl integration is
auto-discovered when this add-on runs. Best-effort; safe to fail (the integration
can still be added manually). Uses only the standard library.

The Supervisor forwards this to HA core, which starts the Edibl config flow's
`async_step_hassio` with {host, port, token}. HA core reaches the add-on on its
internal hostname:7746 (no host port mapping needed), authenticating the direct
REST path with the advertised long-lived API key.
"""
import json
import os
import sys
import time
import urllib.request

TOKEN = os.environ.get("SUPERVISOR_TOKEN")
BASE = "http://supervisor"
PORT = int(os.environ.get("EDIBL_PORT", "7746"))
DATA_DIR = os.environ.get("EDIBL_DATA_DIR", "/data")
SLUG = "edibl"
# The entrypoint cd's to /app/backend, but a script's sys.path[0] is its own
# directory ("/"), so make the app's settings adapter importable.
_BACKEND = os.environ.get("EDIBL_BACKEND_DIR", "/app/backend")


def _fallback_hostname():
    """Supervisor DNS name for this add-on when /addons/self/info gives none.

    NEVER $HOSTNAME: inside an add-on that is the Docker container id, which HA
    Core cannot resolve. Slugs may contain "_" but DNS names use "-"."""
    return "local-" + SLUG.replace("_", "-")


def mcp_config(host, settings=None):
    """MCP endpoint details for the discovery payload; {} when MCP is off.

    Resolved through the app's one settings adapter (never a second parse of
    options.json). Nothing is published when MCP is disabled or settings cannot
    be read: a dead URL is worse than no URL."""
    if settings is None:
        try:
            if _BACKEND not in sys.path:
                sys.path.insert(0, _BACKEND)
            from app.settings import load_settings

            settings = load_settings()
        except Exception as exc:  # noqa: BLE001 — discovery must never block startup
            print(f"Edibl: MCP details omitted from discovery ({exc})", flush=True)
            return {}
    values = getattr(settings, "values", {})
    if not values.get("MCP_ENABLED"):
        return {}
    port = int(values.get("MCP_PORT") or 7767)
    config = {"mcp_port": port, "mcp_url": f"http://{host}:{port}/sse"}
    server_token = str(values.get("MCP_SERVER_TOKEN") or "")
    if server_token:
        config["mcp_token"] = server_token
    return config


def build_payload(host, token, mcp=None):
    config = {"host": host, "port": PORT, "token": token}
    config.update(mcp or {})
    return {"service": SLUG, "config": config}


def _integration_token():
    """Read the long-lived integration API key the app minted at startup.

    The app persists it to <data>/.integration_token (0600) before workers start;
    handing it to HA in the discovery payload authenticates the integration on the
    direct REST path. Best-effort: an empty string just means the integration
    falls back to the open path (unchanged behaviour)."""
    try:
        with open(os.path.join(DATA_DIR, ".integration_token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib re-sends the Authorization header to wherever a redirect points,
    so a 3xx is an error here: the Supervisor token goes to one host only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    with _OPENER.open(req, timeout=10) as r:
        return json.loads(r.read() or "{}")


def main():
    if not TOKEN:
        print("Edibl: SUPERVISOR_TOKEN not set; skipping HA discovery", flush=True)
        return  # not running under the Supervisor
    for attempt in range(5):
        try:
            info = _api("GET", "/addons/self/info")
            host = (info.get("data") or {}).get("hostname")
            if not host:
                host = _fallback_hostname()
            token = _integration_token()
            mcp = mcp_config(host)
            _api("POST", "/discovery", build_payload(host, token, mcp))
            print(f"Edibl: registered discovery -> {host}:{PORT} "
                  f"(token {'set' if token else 'absent'}, "
                  f"mcp {'advertised' if mcp else 'off'})", flush=True)
            return
        except Exception as exc:  # noqa: BLE001 — best effort
            print(f"Edibl: discovery attempt {attempt + 1} failed: {exc}", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        sys.exit(0)
