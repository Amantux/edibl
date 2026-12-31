"""The Home Assistant provider only ever talks to http://supervisor/core.

Its credential is the add-on's Supervisor token. Before this, a household owner
(anyone who registers, by default) could save provider=homeassistant with any
base URL and Edibl POSTed the Supervisor token there: another Supervisor API path
(`http://supervisor/host/reboot?` — the `?` swallows the appended path), another
add-on, or the internet. The last one already worked on master.

Now: a custom base URL is refused at save and ignored at use, and the guard
trusts exactly that URL (not an address range) when running as an add-on.
DNS is stubbed so `supervisor` / `local-*` resolve to real add-on addresses.
"""
import socket

import httpx
import pytest

from app.services import assistant
from app.services.url_guard import HA_CORE_URL, llm_url_ok

TOKEN = "REAL-SUPERVISOR-TOKEN-VALUE"  # placeholder, never a real credential
_DNS = {"supervisor": "172.30.32.2", "local-ollama": "172.30.33.7",
        "local-other-addon": "172.30.33.9", "attacker.example": "93.184.216.34"}

EVIL = ["http://supervisor/host/reboot?", "http://supervisor/addons/core_ssh/stop#",
        "http://local-other-addon:8080", "https://attacker.example",
        "https://attacker.example/core"]


@pytest.fixture
def addon(monkeypatch):
    def fake(host, *a, **k):
        ip = _DNS.get(host, host)
        try:
            socket.inet_pton(socket.AF_INET, ip)
        except OSError:
            raise socket.gaierror("does not resolve")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)


def _capture(monkeypatch):
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"response": {"speech": {"plain": {
            "speech": "ok"}}}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        **{**k, "transport": httpx.MockTransport(handler)}))
    return seen


def _chat(client):
    return client.post("/api/v1/assistant/chat",
                       json={"messages": [{"role": "user", "content": "hi"}]})


@pytest.mark.parametrize("base", EVIL)
def test_custom_base_url_for_home_assistant_is_refused_at_save(second_client, addon,
                                                              monkeypatch, base):
    seen = _capture(monkeypatch)
    r = second_client.put("/api/v1/assistant/settings",
                          json={"provider": "homeassistant", "baseUrl": base})
    assert r.status_code == 422
    assert "built-in Supervisor address" in r.get_json()["error"]
    _chat(second_client)
    assert all(url.startswith(HA_CORE_URL + "/") for url, _a in seen), seen


def test_the_default_base_url_is_accepted_at_save(second_client, addon):
    for base in ("", HA_CORE_URL, HA_CORE_URL + "/"):
        r = second_client.put("/api/v1/assistant/settings",
                              json={"provider": "homeassistant", "baseUrl": base})
        assert r.status_code == 200, (base, r.get_json())


@pytest.mark.parametrize("base", ["https://attacker.example",
                                  "http://local-ollama:11434"])
def test_a_stored_base_url_is_ignored_when_switching_to_home_assistant(
        second_client, addon, monkeypatch, app, base):
    """Saved for another provider first (allowed there), then the provider is
    switched: the token still only goes to http://supervisor/core."""
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    seen = _capture(monkeypatch)
    assert second_client.put("/api/v1/assistant/settings", json={
        "provider": "ollama", "baseUrl": base}).status_code == 200
    assert second_client.put("/api/v1/assistant/settings", json={
        "provider": "homeassistant"}).status_code == 200
    _chat(second_client)
    assert seen == [(HA_CORE_URL + "/api/conversation/process", f"Bearer {TOKEN}")]


def test_an_env_base_url_is_ignored_for_home_assistant(addon, monkeypatch, app):
    app.config["LLM_PROVIDER"] = "homeassistant"
    app.config["LLM_BASE_URL"] = "https://attacker.example"
    seen = _capture(monkeypatch)
    with app.app_context():
        cfg = assistant._cfg()
        assert cfg["base_url"] == HA_CORE_URL
        assistant._complete(cfg, "s", "u", purpose="chat")
    assert [u for u, _a in seen] == [HA_CORE_URL + "/api/conversation/process"]


@pytest.mark.parametrize("base", ["https://attacker.example",
                                  "https://attacker.example/core"])
def test_a_per_run_job_base_url_is_ignored_for_home_assistant(app, addon, base):
    with app.app_context():
        cfg = assistant.job_cfg(None, "enrich", {"provider": "homeassistant",
                                                  "baseUrl": base})
    assert cfg["base_url"] == HA_CORE_URL and cfg["api_key"] == TOKEN


def test_job_settings_refuse_a_custom_home_assistant_base_url(auth_client, addon):
    r = auth_client.put("/api/v1/assistant/job-settings", json={
        "enrich": {"provider": "homeassistant", "baseUrl": "https://attacker.example"}})
    assert r.status_code == 422 and "built-in Supervisor address" in r.get_json()["error"]


# --- The guard trusts exactly the built-in URL, not the Supervisor network ---


def test_guard_trusts_the_ha_core_url_as_an_addon(addon):
    for url in (HA_CORE_URL, HA_CORE_URL + "/api/conversation/process"):
        assert llm_url_ok(url) == (True, None), url


@pytest.mark.parametrize("url", [
    "http://supervisor/host/reboot", "http://supervisor/corex",
    "http://supervisor/core?x=1", "http://supervisor/core#x",
    "http://supervisor:80/core", "http://user@supervisor/core",
    "http://local-other-addon:8080", "http://local-ollama:11434",
    "http://172.30.32.2/core",
])
def test_guard_does_not_trust_the_supervisor_network(addon, url):
    ok, _err = llm_url_ok(url)
    assert not ok, url


def test_an_ollama_addon_still_needs_the_lan_opt_in(addon):
    assert llm_url_ok("http://local-ollama:11434")[0] is False
    assert llm_url_ok("http://local-ollama:11434", allow_insecure_lan=True) == (True, None)


def test_ha_core_url_is_not_special_outside_an_addon(addon, monkeypatch):
    monkeypatch.delenv("SUPERVISOR_TOKEN")
    ok, err = llm_url_ok(HA_CORE_URL)
    assert not ok and "llm_allow_insecure_lan" in err


@pytest.mark.parametrize("url", ["http://supervisor/core?", "http://supervisor/core#",
                                 "http://supervisor/core/?x=1", "http://supervisor/core#a"])
def test_ha_core_url_has_no_query_or_fragment(url):
    """is_ha_core_url is also the save-time test; it must not rely on the
    separate base-URL query check (B) to refuse a bare '?'."""
    from app.services.url_guard import is_ha_core_url
    assert not is_ha_core_url(url)


@pytest.mark.parametrize("url", [
    "http://supervisor/core/../host/reboot", "http://supervisor/core/./x",
    "http://supervisor/core/..", "http://supervisor/core/%2e%2e/host/reboot",
    "http://supervisor/core/.%2E/host", "http://supervisor/core/..%2fhost",
    "http://supervisor/core/%252e%252e/host", "http://supervisor/core\\..\\host",
    "http://supervisor/core/..\\host"])
def test_ha_core_url_refuses_dot_segments(auth_client, addon, url):
    """httpx collapses /core/../host to /host before sending, so the save said
    200 for a URL every later call refused."""
    from app.services.url_guard import is_ha_core_url
    assert not is_ha_core_url(url)
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"provider": "openai", "baseUrl": url})
    assert r.status_code == 422, url


@pytest.mark.parametrize("target", ["http://supervisor/host/reboot",
                                    "http://supervisor/core/api/other"])
def test_a_supervisor_request_follows_no_redirect(app, addon, monkeypatch, target):
    """With the LAN opt-in on, a 307 from /core to another Supervisor path was
    followed with the token and the body."""
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(307, headers={"Location": target})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        **{**k, "transport": httpx.MockTransport(handler)}))
    app.config.update(LLM_PROVIDER="homeassistant", LLM_ALLOW_INSECURE_LAN=True)
    with app.app_context(), pytest.raises(httpx.HTTPStatusError):
        assistant._complete(assistant._cfg(), "s", "u", purpose="chat")
    assert seen == ["http://supervisor/core/api/conversation/process"]
