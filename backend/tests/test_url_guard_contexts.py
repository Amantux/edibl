"""The non-LLM, non-sibling outbound URLs go through the same policy module.

From #109: the Postgres provisioning URL, the barcode product-DB URL and the
MCP sidecar's API base are operator-configured, carry a credential, and never
pass a save-time check. Each is validated at the point of use under its own
context: https anywhere not link-local / unspecified; plain HTTP only on
loopback or a private network (RFC1918, fc00::/7), plus 100.64/10 for the MCP
API base. DNS is stubbed — several names resolve to more than one address,
because one refused address must refuse the URL.
"""
import os
import socket
import subprocess
import sys

import pytest

from app import pg_provision
from app.services import barcode
from app.services.url_guard import validate_url

_DNS = {"local-shared-postgres": ["172.30.33.9"], "meta": ["169.254.169.254"],
        "public-db": ["93.184.216.34"], "lan-db": ["192.168.1.40"],
        "ula-db": ["fd12:3456::40"], "ts-peer": ["100.100.1.2"],
        "lan-and-public": ["192.168.1.40", "93.184.216.34"],
        "lan-and-meta": ["192.168.1.40", "169.254.169.254"],
        "ula-and-public6": ["fd12:3456::40", "2606:4700::1111"]}


@pytest.fixture
def dns(monkeypatch):
    def fake(host, *a, **k):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
                 6, "", (ip, 0)) for ip in _DNS.get(host, [host])]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


# --- Postgres provisioning ---------------------------------------------------


class _Sent(Exception):
    pass


def _spy_urlopen(monkeypatch):
    sent = []

    def spy(req, *a, **k):
        sent.append(req.full_url)
        raise _Sent()

    monkeypatch.setattr(pg_provision.urllib.request, "urlopen", spy)
    return sent


def test_provisioner_on_the_addon_network_is_reached(dns, monkeypatch):
    sent = _spy_urlopen(monkeypatch)
    with pytest.raises(_Sent):
        pg_provision._provision("http://local-shared-postgres:8080/provision", "tok")
    assert sent == ["http://local-shared-postgres:8080/provision"]


@pytest.mark.parametrize("url", ["http://meta/provision",
                                 "http://public-db:8080/provision",
                                 "http://lan-and-public/provision",
                                 "https://lan-and-meta/provision"])
def test_provisioner_refuses_before_sending_the_token(dns, monkeypatch, url):
    sent = _spy_urlopen(monkeypatch)
    with pytest.raises(ValueError, match="provisioning URL"):
        pg_provision._provision(url, "tok")
    assert sent == []


# --- Barcode product DB ------------------------------------------------------


def _spy_get(monkeypatch):
    import httpx
    calls = []

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"items": [{"title": "Oat Milk", "brand": "Acme"}]}

    monkeypatch.setattr(httpx, "get", lambda url, **k: calls.append(url) or _R())
    return calls


@pytest.mark.parametrize("url", ["https://meta/lookup", "http://public-db/lookup",
                                 "http://lan-and-public/lookup",
                                 "http://ula-and-public6/lookup"])
def test_barcode_db_refused_before_the_key_is_sent(app, dns, monkeypatch, url):
    calls = _spy_get(monkeypatch)
    app.config["BARCODE_DB_URL"] = url
    app.config["BARCODE_DB_KEY"] = "example-key"
    with app.app_context():
        assert barcode._from_product_db("0123456789012") is None
    assert calls == []


@pytest.mark.parametrize("url", ["https://public-db/lookup", "http://lan-db/lookup",
                                 "http://ula-db/lookup"])
def test_barcode_db_allowed_targets_are_reached(app, dns, monkeypatch, url):
    calls = _spy_get(monkeypatch)
    app.config["BARCODE_DB_URL"] = url
    with app.app_context():
        assert barcode._from_product_db("0123456789012")["name"] == "Oat Milk"
    assert calls == [url]


# --- MCP sidecar API base ----------------------------------------------------


def _import_mcp(api):
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "EDIBL_MCP_API": api}
    return subprocess.run([sys.executable, "-c", "import edibl_mcp"], cwd=backend,
                          env=env, capture_output=True, text=True, timeout=60)


def test_mcp_refuses_a_link_local_api_base_at_startup():
    r = _import_mcp("http://169.254.169.254/api/v1")
    assert r.returncode != 0
    assert "refusing to reach that MCP API URL" in r.stderr


def test_mcp_starts_with_a_loopback_api_base():
    r = _import_mcp("http://127.0.0.1:7746/api/v1")
    assert r.returncode == 0, r.stderr[-2000:]


# --- Context table -----------------------------------------------------------


@pytest.mark.parametrize("ctx", ["provisioner", "barcode", "mcp"])
def test_operator_service_contexts(dns, ctx):
    for url in ("http://lan-db", "http://ula-db", "http://127.0.0.1:8087",
                "https://public-db", "http://local-shared-postgres"):
        assert validate_url(url, context=ctx) == (True, None), (ctx, url)
    for url in ("http://public-db", "http://lan-and-public", "http://ula-and-public6",
                "https://meta", "https://lan-and-meta", "http://0.0.0.0:8087"):
        assert validate_url(url, context=ctx)[0] is False, (ctx, url)


def test_only_mcp_admits_a_tailscale_peer(dns):
    assert validate_url("http://ts-peer:7746/api/v1", context="mcp") == (True, None)
    for ctx in ("provisioner", "barcode", "sibling"):
        assert validate_url("http://ts-peer", context=ctx, operator_set=True)[0] is False
    assert validate_url("http://ts-peer", context="llm")[0] is False


def test_mcp_base_may_not_carry_a_query_but_a_barcode_endpoint_may(dns):
    assert validate_url("http://127.0.0.1:7746/api/v1?x", context="mcp")[0] is False
    assert validate_url("https://public-db/lookup?trial=1", context="barcode") == (True, None)
