"""Owner opt-in for plain-HTTP LLM base URLs on the private LAN.

Default policy (LLM_ALLOW_INSECURE_LAN off): HTTPS anywhere, plain HTTP on
loopback only; link-local — the cloud-metadata range — is always refused and
never relaxed. With the opt-in, plain HTTP to the RFC1918 private LAN ranges
(10/8, 172.16/12, 192.168/16) is allowed too, so a self-hosted Ollama on the
LAN keeps working behind an explicit owner decision. Public addresses stay
HTTPS-only: plain HTTP to them is refused either way.

IP literals throughout — no DNS involved, except the fail-closed test for
unresolvable hosts (http://llm.test), which raises the resolver via
monkeypatch: an unresolvable host is refused rather than allowed through
(PR #80).
"""
import logging

import pytest

from app.services import assistant
from app.services.url_guard import llm_url_ok

TOKEN = "EDIBL_LLM_ALLOW_INSECURE_LAN"
BARE = "base URL host is not allowed"   # link-local refusal names no option

LAN_URLS = (
    "http://192.168.1.10:1234/v1",
    "http://10.0.0.5:8000/v1",
    "http://172.16.0.9:11434/v1",
)
LINK_LOCAL_URLS = (
    "http://169.254.169.254/v1",              # cloud metadata, v4
    "http://[fe80::1]/v1",                    # link-local v6
    "http://[::ffff:169.254.169.254]/v1",     # IPv4-mapped metadata spelling
)


# --- unit level: the guard itself -------------------------------------------


@pytest.mark.parametrize("url", LAN_URLS)
def test_flag_off_refuses_plain_http_lan(url):
    ok, err = llm_url_ok(url)
    assert ok is False
    assert TOKEN in err
    assert "llm_allow_insecure_lan" in err


@pytest.mark.parametrize("url", LAN_URLS)
def test_flag_on_allows_plain_http_lan(url):
    assert llm_url_ok(url, allow_insecure_lan=True) == (True, None)


@pytest.mark.parametrize("flag", (False, True))
@pytest.mark.parametrize("url", LINK_LOCAL_URLS)
def test_link_local_is_never_allowed(url, flag):
    ok, err = llm_url_ok(url, allow_insecure_lan=flag)
    assert ok is False
    assert err == BARE


@pytest.mark.parametrize("flag", (False, True))
def test_https_and_loopback_are_unaffected_by_the_flag(flag):
    assert llm_url_ok("https://192.168.1.10:1234/v1", allow_insecure_lan=flag) == (True, None)
    assert llm_url_ok("http://127.0.0.1:11434", allow_insecure_lan=flag) == (True, None)
    assert llm_url_ok("http://[::1]:11434", allow_insecure_lan=flag) == (True, None)


def test_unresolvable_hosts_fail_closed(monkeypatch):
    # The merged guard (PR #80) closes the documented fail-open residual: an
    # unresolvable host is refused at the check instead of being allowed through
    # to a real request. The opt-in relaxes the plain-HTTP LAN rule, not the
    # fail-closed resolution rule. The PR's own suite pins the same behaviour
    # (test_security_hardening), with the resolver raised the same way.
    import socket

    def _boom(*args, **kwargs):
        raise socket.gaierror("nodename nor servname provided")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    assert llm_url_ok("http://llm.test:11434") == (
        False, "base URL host could not be resolved")
    assert llm_url_ok("http://llm.test:11434", allow_insecure_lan=True) == (
        False, "base URL host could not be resolved")


# --- save time: the settings and job-settings endpoints ----------------------


@pytest.mark.parametrize("url", LAN_URLS)
def test_put_settings_refuses_plain_http_lan_without_the_opt_in(auth_client, url):
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"provider": "ollama", "baseUrl": url})
    assert r.status_code == 422, url
    err = r.get_json()["error"]
    assert TOKEN in err and "llm_allow_insecure_lan" in err


@pytest.mark.parametrize("url", LAN_URLS)
def test_put_settings_accepts_plain_http_lan_with_the_opt_in(app, auth_client, url):
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"provider": "ollama", "baseUrl": url})
    assert r.status_code == 200, url
    assert r.get_json()["baseUrl"] == url


def test_put_settings_opt_in_does_not_launder_a_metadata_target(app, auth_client):
    # …the opt-in never relaxes link-local, at save time either.
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    r = auth_client.put("/api/v1/assistant/settings",
                        json={"provider": "ollama",
                              "baseUrl": "http://169.254.169.254/v1"})
    assert r.status_code == 422
    assert r.get_json()["error"] == BARE


def test_settings_public_exposes_the_opt_in(app, auth_client):
    assert auth_client.get("/api/v1/assistant/settings").get_json()["allowInsecureLan"] is False
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    assert auth_client.get("/api/v1/assistant/settings").get_json()["allowInsecureLan"] is True


def test_job_settings_refuse_plain_http_lan_without_the_opt_in(auth_client):
    r = auth_client.put("/api/v1/assistant/job-settings",
                        json={"enrich": {"baseUrl": "http://10.0.0.5:8000/v1"}})
    assert r.status_code == 422
    assert TOKEN in r.get_json()["error"]


def test_job_settings_accept_plain_http_lan_with_the_opt_in(app, auth_client):
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    r = auth_client.put("/api/v1/assistant/job-settings",
                        json={"enrich": {"provider": "ollama",
                                         "baseUrl": "http://10.0.0.5:8000/v1"}})
    assert r.status_code == 200
    assert r.get_json()["enrich"]["baseUrl"] == "http://10.0.0.5:8000/v1"


# --- point of use: _cfg threading, job_cfg, _fetch_models, list_models -------


def test_cfg_carries_the_opt_in(app):
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    with app.app_context():
        assert assistant._cfg()["allow_insecure_lan"] is True
    app.config["LLM_ALLOW_INSECURE_LAN"] = False
    with app.app_context():
        assert assistant._cfg()["allow_insecure_lan"] is False


def test_job_cfg_applies_the_opt_in(app, auth_client, gid):
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    with app.app_context():
        cfg = assistant.job_cfg(gid, "enrich", {"baseUrl": "http://192.168.1.50:11434"})
    assert cfg["base_url"] == "http://192.168.1.50:11434"


def test_fetch_models_refuses_plain_http_lan_without_the_opt_in(monkeypatch):
    import httpx

    opened = {"n": 0}

    def spy(*a, **k):
        opened["n"] += 1
        raise AssertionError("client opened for a blocked URL")

    monkeypatch.setattr(httpx, "Client", spy)
    cfg = {"provider": "ollama", "base_url": "http://192.168.1.10:1234/v1",
           "api_key": "", "timeout": 5}
    with pytest.raises(ValueError, match=TOKEN):
        assistant._fetch_models(cfg)
    assert opened["n"] == 0


def test_list_models_endpoint_accepts_plain_http_lan_with_the_opt_in(app, auth_client, monkeypatch):
    app.config["LLM_ALLOW_INSECURE_LAN"] = True

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"models": [{"name": "qwen3:4b"}, {"name": "llama3"}]}

    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, headers=None): return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "Client", _Client)
    r = auth_client.post("/api/v1/assistant/models",
                         json={"provider": "ollama", "baseUrl": "http://192.168.1.10:1234/v1"})
    assert r.status_code == 200
    assert r.get_json()["models"] == ["llama3", "qwen3:4b"]


def test_list_models_endpoint_refuses_plain_http_lan_without_the_opt_in(auth_client):
    r = auth_client.post("/api/v1/assistant/models",
                         json={"provider": "ollama", "baseUrl": "http://192.168.1.10:1234/v1"})
    assert r.status_code == 422
    assert TOKEN in r.get_json()["error"]


# --- the opt-in is visible in the logs, host only, never the key -------------


def test_completion_on_plain_http_lan_logs_the_host_once(monkeypatch, caplog):
    """Exactly one DEBUG line from the guard, containing the host and no API
    key. The mocked client keeps the redirect hop hook out of the picture."""
    import httpx

    class _Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": "ok"}}

    class _Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, **k): return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    cfg = {"provider": "ollama", "base_url": "http://192.168.1.5:11434",
           "api_key": "sk-lan-test-key", "model": "x", "timeout": 5,
           "allow_insecure_lan": True}
    with caplog.at_level(logging.DEBUG, logger="app.services.url_guard"):
        assert assistant._complete(cfg, "sys", "user", purpose="chat") == "ok"
    recs = [r for r in caplog.records
            if r.name == "app.services.url_guard" and r.levelno == logging.DEBUG]
    assert len(recs) == 1
    assert "192.168.1.5" in recs[0].getMessage()
    assert "sk-lan-test-key" not in caplog.text
