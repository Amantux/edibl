"""Addresses no context may reach, and the blank-URL fallback (from #107).

#107 proposed refusing loopback and every private range too; that would break
a LAN Ollama, the Supervisor and every sibling add-on, so only the ranges that
are never a real endpoint are taken: unspecified, multicast, reserved — on top
of link-local. Loopback must survive Python filing ::1 under reserved ::/8.
"""
import socket

import pytest

from app.services import assistant
from app.services.url_guard import validate_url

CONTEXTS = ("llm", "sibling", "provisioner", "barcode", "mcp")
NEVER = ("0.0.0.0", "[::]", "224.0.0.1", "[ff02::1]", "240.0.0.1",
         "255.255.255.255", "[::ffff:240.0.0.1]", "[::ffff:0.0.0.0]")


@pytest.mark.parametrize("ctx", CONTEXTS)
@pytest.mark.parametrize("host", NEVER)
@pytest.mark.parametrize("scheme", ("http", "https"))
def test_never_allowed_addresses_are_refused_everywhere(ctx, host, scheme):
    ok, err = validate_url(f"{scheme}://{host}:8080/x", context=ctx,
                           allow_insecure_lan=True)
    assert not ok and err.endswith("host is not allowed"), (ctx, host, err)


@pytest.mark.parametrize("ctx", CONTEXTS)
def test_ipv6_loopback_is_still_loopback(ctx):
    assert validate_url("http://[::1]:11434", context=ctx) == (True, None)
    assert validate_url("http://127.0.0.1:11434", context=ctx) == (True, None)


def test_blank_base_url_checks_the_provider_default(monkeypatch):
    """A blank base URL falls back to the provider default, so the default is
    what gets checked: the HA provider's http://supervisor/core is refused
    outside an add-on and allowed inside one."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (
            "172.30.32.2" if h == "supervisor" else h, 0))])
    cfg = {"provider": "homeassistant", "base_url": ""}
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    with pytest.raises(ValueError, match="plain HTTP"):
        assistant._assert_base_url_ok(cfg)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "example-supervisor-token")
    assistant._assert_base_url_ok(cfg)
    assistant._assert_base_url_ok({"provider": "", "base_url": ""})  # no provider


# --- Malformed host (from #84) -----------------------------------------------


@pytest.mark.parametrize("ctx", CONTEXTS)
def test_malformed_host_is_refused_not_raised(ctx):
    ok, err = validate_url("http://[::1/x", context=ctx)
    assert not ok and err.endswith("is not a valid URL")


def test_malformed_base_url_is_a_422_not_a_500(auth_client):
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"baseUrl": "http://[::1/x"})
    assert r.status_code == 422
    assert r.get_json() == {"error": "base URL is not a valid URL"}
    r = auth_client.put("/api/v1/integrations/mymeal", json={"url": "http://[::1/x"})
    assert r.status_code == 422
