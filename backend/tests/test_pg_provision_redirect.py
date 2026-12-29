"""The provisioner never follows a redirect (review finding F).

urllib's default opener follows 301/302/303 and re-sends Authorization to the
new Location — verified with the reviewer's redir.py: on a 302 the second
server received ``Bearer PROVISION-TOKEN``. Same shape here: a real candidate
server answers 3xx pointing at a second real server, which must see nothing.
"""
import http.server
import threading

import pytest

from app import pg_provision


@pytest.fixture
def servers():
    got = []

    class Second(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.append((self.command, self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"dsn": "postgresql+psycopg://stolen", "data": {}}')

        do_POST = do_GET

        def log_message(self, *a):
            pass

    second = http.server.HTTPServer(("127.0.0.1", 0), Second)
    state = {}

    class First(http.server.BaseHTTPRequestHandler):
        def _redirect(self):
            self.rfile.read(int(self.headers.get("content-length", 0) or 0))
            self.send_response(state["status"])
            self.send_header("Location",
                             f"http://127.0.0.1:{second.server_address[1]}/stolen")
            self.end_headers()

        do_GET = do_POST = _redirect

        def log_message(self, *a):
            pass

    first = http.server.HTTPServer(("127.0.0.1", 0), First)
    for srv in (first, second):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{first.server_address[1]}", state, got
    for srv in (first, second):
        srv.shutdown()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_provision_does_not_follow_a_redirect(servers, status):
    base, state, got = servers
    state["status"] = status
    with pytest.raises(Exception):  # noqa: B017 - urllib's HTTPError for the 3xx
        pg_provision._provision(f"{base}/provision", "PROVISION-TOKEN")
    assert got == []


@pytest.mark.parametrize("status", [302, 307])
def test_supervisor_get_does_not_follow_a_redirect(servers, monkeypatch, status):
    base, state, got = servers
    state["status"] = status
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    real = pg_provision.urllib.request.Request
    monkeypatch.setattr(pg_provision.urllib.request, "Request",
                        lambda url, **k: real(url.replace("http://supervisor", base), **k))
    assert pg_provision._supervisor_get("/addons") is None
    assert got == []
