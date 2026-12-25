"""A household's AI key stays with the vendor it was saved for.

Two keys live in single slots — the legacy chat key (`llm_api_key`) and one per
background-job area — with, until now, no record of whose they are. Switching
only the provider then sent the old vendor's key to the new one, or to the Home
Assistant Supervisor in place of its token. EDIBL_LLM_BASE_URL had the same
problem in reverse: it was used for whichever provider the UI picked.

Each test asserts on what actually left the process.
"""
import httpx
import pytest

from app.extensions import db
from app.models import Setting
from app.services import assistant, settings

K, SUPERVISOR = "KEY-SAVED-FOR-OPENAI", "SUPERVISOR-TOKEN-VALUE"
JOB = "/api/v1/assistant/job-settings"
CHAT = "/api/v1/assistant/settings"
HOSTS = {"openai": "api.openai.com", "anthropic": "api.anthropic.com",
         "homeassistant": "supervisor", "ollama": "localhost"}


@pytest.fixture
def wire(monkeypatch):
    """Every outbound httpx request, as (host, headers); `wire.status` answers."""
    class Wire(list):
        status = 200

        def leaked(self, secret):
            return [h for h, hdrs in self if secret in str(hdrs)]

    seen = Wire()

    def handler(request):
        seen.append((request.url.host, dict(request.headers)))
        return httpx.Response(seen.status, json={
            "data": [{"id": "m"}], "models": [{"name": "m"}],
            "choices": [{"message": {"content": "ok"}}], "message": {"content": "ok"},
            "content": [{"type": "text", "text": "ok"}],
            "response": {"speech": {"plain": {"speech": "ok"}}}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        transport=httpx.MockTransport(handler), **k))
    monkeypatch.setenv("SUPERVISOR_TOKEN", SUPERVISOR)
    return seen


def _env(app, provider="", url="", key=""):
    app.config.update(LLM_PROVIDER=provider, LLM_BASE_URL=url, LLM_API_KEY=key)


def _put(client, url, body):
    r = client.put(url, json=body)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _store(app, gid, **rows):
    """Rows as an older version left them: no provider recorded with a key."""
    with app.app_context():
        for key, value in rows.items():
            db.session.add(Setting(group_id=gid, key=key, value=value))
        db.session.commit()


def _run_job(app, gid, kind="enrich", opts=None):
    with app.app_context():
        assistant._complete(assistant.job_cfg(gid, kind, opts), "s", "u", purpose="t")


def _run_chat(app, gid):
    with app.app_context():
        assistant.run_chat(gid, [{"role": "user", "content": "hi"}])


def _restart(app):
    from app import _run_data_backfills
    with app.app_context():
        _run_data_backfills()


# --- job keys -------------------------------------------------------------------


@pytest.mark.parametrize("stored_by_old_version", [False, True])
@pytest.mark.parametrize("area, kind", [("enrich", "enrich"), ("organize", "cluster")])
@pytest.mark.parametrize("to", ["anthropic", "ollama", "homeassistant"])
def test_a_job_key_does_not_follow_a_provider_switch(
        app, auth_client, gid, wire, area, kind, to, stored_by_old_version):
    _env(app)
    if stored_by_old_version:
        _store(app, gid, **{f"{area}_provider": "openai", f"{area}_api_key": K})
    else:
        _put(auth_client, JOB, {area: {"provider": "openai", "apiKey": K}})
    _run_job(app, gid, kind)
    assert wire.leaked(K) == ["api.openai.com"]      # still works where it belongs

    assert not _put(auth_client, JOB, {area: {"provider": to}})[area]["apiKeySet"]
    _run_job(app, gid, kind)
    assert [h for h, _ in wire] == ["api.openai.com", HOSTS[to]]
    assert wire.leaked(K) == ["api.openai.com"]
    if to == "homeassistant":
        assert wire[-1][1]["authorization"] == f"Bearer {SUPERVISOR}"

    # Switching back finds the key again.
    assert _put(auth_client, JOB, {area: {"provider": "openai"}})[area]["apiKeySet"]
    _run_job(app, gid, kind)
    assert wire.leaked(K) == ["api.openai.com"] * 2


@pytest.mark.parametrize("to", ["anthropic", "homeassistant"])
def test_a_job_key_does_not_follow_a_per_run_provider(app, auth_client, gid, wire, to):
    _env(app)
    _put(auth_client, JOB, {"enrich": {"provider": "openai", "apiKey": K}})
    _run_job(app, gid, opts={"provider": to})
    assert [h for h, _ in wire] == [HOSTS[to]] and wire.leaked(K) == []


@pytest.mark.parametrize("stored_by_old_version", [False, True])
@pytest.mark.parametrize("change", ["switch", "reset"])
def test_a_same_as_chat_job_key_does_not_follow_chat(
        app, auth_client, gid, wire, stored_by_old_version, change):
    """The area has no provider of its own, so its key is the chat provider's."""
    _env(app, provider="anthropic")
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": ""})
    if stored_by_old_version:
        _store(app, gid, enrich_api_key=K)
    else:
        _put(auth_client, JOB, {"enrich": {"apiKey": K}})
    if change == "switch":
        _put(auth_client, CHAT, {"provider": "anthropic", "baseUrl": ""})
    else:
        assert auth_client.delete(CHAT).status_code == 200
    _run_job(app, gid)
    assert [h for h, _ in wire] == ["api.anthropic.com"] and wire.leaked(K) == []


def test_a_key_typed_for_home_assistant_is_not_shown_as_saved(app, auth_client, gid, wire):
    _env(app)
    view = _put(auth_client, JOB, {"enrich": {"provider": "homeassistant", "apiKey": K}})
    assert view["enrich"]["apiKeySet"] is False
    _run_job(app, gid)
    assert wire[0][1]["authorization"] == f"Bearer {SUPERVISOR}"


def test_a_new_job_key_replaces_the_recorded_provider(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, JOB, {"enrich": {"provider": "openai", "apiKey": K}})
    _put(auth_client, JOB, {"enrich": {"provider": "anthropic", "apiKey": "KEY-2"}})
    _run_job(app, gid)
    assert wire.leaked("KEY-2") == ["api.anthropic.com"]
    # Cleared, then saved again before any provider is known.
    _put(auth_client, JOB, {"enrich": {"provider": "", "clearApiKey": True}})
    _put(auth_client, JOB, {"enrich": {"apiKey": "KEY-3"}})
    _put(auth_client, JOB, {"enrich": {"provider": "openai"}})
    _run_job(app, gid)
    assert wire.leaked("KEY-3") == ["api.openai.com"]


# --- the legacy chat key ----------------------------------------------------------


@pytest.mark.parametrize("to", ["anthropic", "ollama", "homeassistant"])
@pytest.mark.parametrize("ui", [False, True])
def test_the_legacy_key_does_not_follow_a_ui_switch(app, auth_client, gid, wire, to, ui):
    """The switch is the first thing that happens after the upgrade: nothing has
    read the key yet."""
    _env(app, provider="" if ui else "openai")
    _store(app, gid, llm_api_key=K, **({"llm_provider": "openai"} if ui else {}))
    _put(auth_client, CHAT, {"provider": to, "baseUrl": ""})
    _run_chat(app, gid)
    _run_job(app, gid)
    auth_client.post("/api/v1/assistant/models", json={})
    auth_client.post("/api/v1/assistant/test", json={})
    assert wire and {h for h, _ in wire} == {HOSTS[to]} and wire.leaked(K) == []

    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": ""})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


@pytest.mark.parametrize("to", ["anthropic", "homeassistant"])
def test_saved_keys_do_not_follow_a_changed_addon_option(app, auth_client, gid, wire, to):
    """The add-on option can only change across a restart, so the start is what
    records the owner."""
    _env(app, provider="openai")
    _store(app, gid, llm_api_key=K, organize_api_key=K)
    _restart(app)
    _env(app, provider=to)
    _restart(app)
    _run_chat(app, gid)
    _run_job(app, gid, "categorize")
    assert [h for h, _ in wire] == [HOSTS[to]] * 2 and wire.leaked(K) == []


def test_the_legacy_key_never_reaches_home_assistant_even_unrecorded(
        app, auth_client, gid, wire):
    _env(app, provider="homeassistant")
    _store(app, gid, llm_api_key=K, enrich_api_key=K)
    _run_chat(app, gid)
    _run_job(app, gid)
    assert [hdrs["authorization"] for _h, hdrs in wire] == [f"Bearer {SUPERVISOR}"] * 2


def test_a_key_saved_under_the_addon_provider_is_stored_as_its_key(app, auth_client, gid):
    _env(app, provider="openai")
    _put(auth_client, CHAT, {"apiKey": K})
    with app.app_context():
        assert settings.get_llm_overrides(gid) == {"openai_api_key": K}


def test_a_key_saved_before_any_provider_belongs_to_the_first_one(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"apiKey": K})
    _put(auth_client, CHAT, {"provider": "openai"})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]
    _put(auth_client, CHAT, {"provider": "anthropic"})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


def test_startup_is_idempotent_and_per_household(app, auth_client, second_client, gid):
    _env(app, provider="openai")
    _store(app, gid, llm_api_key=K)
    _put(second_client, CHAT, {"provider": "anthropic"})
    _restart(app)
    _env(app, provider="ollama")
    _restart(app)
    with app.app_context():
        rows = db.session.query(Setting).filter_by(key="llm_api_key_provider").all()
        assert [(r.group_id, r.value) for r in rows] == [(gid, "openai")]


# --- which base URL a provider uses -------------------------------------------------


def test_the_env_url_is_not_used_for_another_vendor(app, auth_client, gid, wire):
    """An OpenAI key went to the operator's Anthropic URL."""
    _env(app, provider="anthropic", url="https://claude-gw.example", key="ENV")
    _put(auth_client, CHAT, {"provider": "openai", "apiKey": K})
    _run_chat(app, gid)
    auth_client.post("/api/v1/assistant/models", json={})
    assert {h for h, _ in wire} == {"api.openai.com"} and wire.leaked("ENV") == []


@pytest.mark.parametrize("env_provider", ["", "openai"])
def test_the_env_url_is_still_used_for_its_own_provider(app, auth_client, gid, wire,
                                                        env_provider):
    """LLM_PROVIDER blank: the URL is for whatever the UI picks, as before."""
    _env(app, provider=env_provider, url="https://gw.example/v1", key="ENV")
    _put(auth_client, CHAT, {"provider": "openai"})
    _run_chat(app, gid)
    assert [h for h, _ in wire] == wire.leaked("ENV") == ["gw.example"]


def test_an_inactive_providers_key_state_matches_its_real_url(app, auth_client, wire):
    """Chat is on Ollama; the OpenAI view and probe must describe what OpenAI
    would really use: the operator's gateway, with the operator's key."""
    _env(app, provider="openai", url="https://gw.example/v1", key="ENV")
    view = _put(auth_client, CHAT, {"provider": "ollama", "baseUrl": "http://127.0.0.1:11434"})
    assert view["hasKeys"] == {"openai": True, "anthropic": False, "ollama": False}
    r = auth_client.post("/api/v1/assistant/test", json={"provider": "openai"}).get_json()
    assert r["reachable"] and r["hint"] is None
    assert [h for h, _ in wire] == wire.leaked("ENV") == ["gw.example"]


def test_probing_another_provider_does_not_use_the_chat_url(app, auth_client, wire):
    """The background-task "List" button sends only a provider."""
    _env(app)
    _put(auth_client, CHAT, {"provider": "anthropic", "baseUrl": "", "apiKey": "ANT"})
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": "https://mine.example/v1"})
    auth_client.post("/api/v1/assistant/models", json={"provider": "anthropic"})
    assert [h for h, _ in wire] == wire.leaked("ANT") == ["api.anthropic.com"]


def test_a_saved_url_does_not_follow_a_provider_only_switch(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "anthropic", "baseUrl": "", "apiKey": "ANT"})
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": "https://mine.example/v1"})
    assert _put(auth_client, CHAT, {"provider": "openai"})["baseUrl"]  # not a switch
    _put(auth_client, CHAT, {"provider": "anthropic"})
    _run_chat(app, gid)
    assert [h for h, _ in wire] == wire.leaked("ANT") == ["api.anthropic.com"]


def test_a_url_saved_before_any_provider_is_kept(app, auth_client):
    _env(app)
    _put(auth_client, CHAT, {"baseUrl": "https://mine.example/v1"})
    assert _put(auth_client, CHAT, {"provider": "openai"})["baseUrl"]


# --- the operator's key and Home Assistant; saying when a key is unused ----------------


def test_the_operators_key_with_the_home_assistant_provider(app, auth_client, gid, wire):
    """LLM_BASE_URL is ignored for that provider, so the key belongs to the
    built-in address — not to a UI provider pointed at LLM_BASE_URL."""
    _env(app, provider="homeassistant", url="https://gw.example/v1", key="ENV")
    _run_chat(app, gid)
    assert wire.leaked("ENV") == ["supervisor"]
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": "https://gw.example/v1"})
    _run_chat(app, gid)
    assert wire[-1][0] == "gw.example" and wire.leaked("ENV") == ["supervisor"]


@pytest.mark.parametrize("status, reachable", [(200, True), (401, False), (500, False)])
def test_connection_test_says_the_servers_key_is_unused(app, auth_client, wire, status,
                                                        reachable):
    """A model list that needs no key said just "Connected"; chat then failed."""
    _env(app, provider="openai", key="ENV")
    _put(auth_client, CHAT, {"baseUrl": "https://mine.example/v1"})
    wire.status = status
    v = auth_client.post("/api/v1/assistant/test", json={}).get_json()
    assert v["reachable"] is reachable
    assert "key in the server's configuration is" in v["hint"]
    assert ("500" in v["hint"]) is (status == 500)      # the real error is kept
    # With a key typed for the URL there is nothing to say.
    wire.status = 200
    assert auth_client.post("/api/v1/assistant/test",
                            json={"apiKey": "X"}).get_json()["hint"] is None


def test_the_settings_view_says_the_servers_key_is_unused(app, auth_client):
    _env(app, provider="openai", key="ENV")
    assert auth_client.get(CHAT).get_json()["envKeyWithheld"] is False
    assert _put(auth_client, CHAT, {"baseUrl": "https://mine.example"})["envKeyWithheld"] is True
    assert _put(auth_client, CHAT, {"apiKey": K})["envKeyWithheld"] is False
