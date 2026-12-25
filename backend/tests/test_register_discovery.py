"""HA Supervisor discovery payload: hostname resolution and MCP advertisement."""
import http.server
import importlib.util
import pathlib
import threading
import urllib.error

import pytest

from app.settings import load_settings

_PATH = pathlib.Path(__file__).resolve().parents[2] / "addon" / "register-discovery.py"


@pytest.fixture
def disco(monkeypatch):
    spec = importlib.util.spec_from_file_location("register_discovery", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "_integration_token", lambda: "edbl_tok")
    return mod


def _settings(**env):
    return load_settings(env={f"EDIBL_{k}": v for k, v in env.items()}, ha_options={})


def _run(disco, monkeypatch, info, settings):
    calls = []

    def fake_api(method, path, body=None):
        calls.append((method, path, body))
        return info if path == "/addons/self/info" else {}

    monkeypatch.setattr(disco, "_api", fake_api)
    # mcp_config resolves through the app's settings adapter at call time.
    monkeypatch.setattr("app.settings.load_settings", lambda: settings)
    disco.TOKEN = "sup"
    disco.main()
    return [c for c in calls if c[1] == "/discovery"]


def test_host_comes_from_supervisor_hostname(disco, monkeypatch):
    posts = _run(disco, monkeypatch, {"data": {"hostname": "abc123-edibl"}}, _settings())
    cfg = posts[0][2]["config"]
    assert cfg["host"] == "abc123-edibl"
    assert posts[0][2]["service"] == "edibl"


def test_fallback_is_local_slug_never_container_hostname(disco, monkeypatch):
    monkeypatch.setenv("HOSTNAME", "deadbeef0000")
    posts = _run(disco, monkeypatch, {"data": {}}, _settings())
    assert posts[0][2]["config"]["host"] == "local-edibl"


def test_mcp_on_advertises_url_port_and_token(disco, monkeypatch):
    s = _settings(MCP_ENABLED="true", MCP_PORT="7790", MCP_SERVER_TOKEN="srv")
    cfg = _run(disco, monkeypatch, {"data": {"hostname": "h"}}, s)[0][2]["config"]
    assert cfg["mcp_url"] == "http://h:7790/sse"
    assert cfg["mcp_port"] == 7790
    assert cfg["mcp_token"] == "srv"
    assert cfg["token"] == "edbl_tok"


def test_mcp_on_without_server_token_omits_token(disco, monkeypatch):
    s = _settings(MCP_ENABLED="true")
    cfg = _run(disco, monkeypatch, {"data": {"hostname": "h"}}, s)[0][2]["config"]
    assert "mcp_url" in cfg and "mcp_token" not in cfg


def test_mcp_off_publishes_nothing_mcp(disco, monkeypatch):
    s = _settings(MCP_ENABLED="false", MCP_SERVER_TOKEN="srv")
    cfg = _run(disco, monkeypatch, {"data": {"hostname": "h"}}, s)[0][2]["config"]
    assert not [k for k in cfg if k.startswith("mcp")]
    assert set(cfg) == {"host", "port", "token"}


def test_no_supervisor_token_is_a_clean_noop(disco, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("must not call the Supervisor")

    monkeypatch.setattr(disco, "_api", boom)
    disco.TOKEN = None
    disco.main()
    assert "SUPERVISOR_TOKEN not set" in capsys.readouterr().out


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_supervisor_token_never_follows_a_redirect(disco, monkeypatch, code):
    """Real sockets: the first server redirects, the second must hear nothing."""
    seen = []

    def server(on_request):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                on_request(self)

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def record(handler):
        seen.append(handler.headers.get("Authorization"))
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"{}")

    other = server(record)

    def redirect(handler):
        handler.send_response(code)
        handler.send_header("Location", f"http://127.0.0.1:{other.server_port}/x")
        handler.end_headers()

    first = server(redirect)
    monkeypatch.setattr(disco, "BASE", f"http://127.0.0.1:{first.server_port}")
    monkeypatch.setattr(disco, "TOKEN", "sup")
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            disco._api("GET", "/addons/self/info")
        assert err.value.code == code
        assert seen == []
    finally:
        for srv in (first, other):
            srv.shutdown()
            srv.server_close()
