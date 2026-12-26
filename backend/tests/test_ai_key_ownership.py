"""A household's AI key stays with the vendor it was saved for.

Two keys live in single slots — the legacy chat key (`llm_api_key`) and one per
background-job area — with, until now, no record of whose they are. Switching
only the provider then sent the old vendor's key to the new one, or to the Home
Assistant Supervisor in place of its token. EDIBL_LLM_BASE_URL had the same
problem in reverse: it was used for whichever provider the UI picked.

Each test asserts on what actually left the process.
"""
import random
import socket
from collections import Counter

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


def test_an_old_key_row_for_home_assistant_is_not_shown_as_saved(app, auth_client, gid):
    _env(app)
    _store(app, gid, enrich_provider="homeassistant", enrich_api_key=K)
    assert auth_client.get(JOB).get_json()["enrich"]["apiKeySet"] is False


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


def test_a_new_legacy_key_does_not_inherit_the_old_owner(app, auth_client, gid, wire):
    _env(app, provider="anthropic")
    _store(app, gid, llm_api_key="ANT")
    _restart(app)
    _env(app)
    _restart(app)
    _put(auth_client, CHAT, {"apiKey": K})        # no provider in effect
    _put(auth_client, CHAT, {"provider": "openai"})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


@pytest.mark.parametrize("active", ["anthropic", "homeassistant"])
def test_a_legacy_key_of_unknown_owner_is_withheld_and_shown(app, auth_client, gid, wire,
                                                             active):
    """The active provider has its own key (or takes none), so the legacy one is
    some other vendor's. It is sent nowhere, and Settings says so until the owner
    enters it again."""
    _env(app)
    _store(app, gid, llm_api_key=K, llm_provider=active, anthropic_api_key="ANT")
    _restart(app)
    assert auth_client.get(CHAT).get_json()["savedKeyUnknownProvider"] is True
    for provider in ("ollama", "openai", "anthropic"):
        view = _put(auth_client, CHAT, {"provider": provider})
        _run_chat(app, gid)
        assert view["savedKeyUnknownProvider"] is True
        assert view["hasKeys"] == {"openai": False, "anthropic": True, "ollama": False}
    assert len(wire) == 3 and wire.leaked(K) == [] and wire.leaked("ANT") == ["api.anthropic.com"]
    # Replacing a key that was there is not entering the lost one again.
    assert _put(auth_client, CHAT, {"apiKey": "ANT-2"})["savedKeyUnknownProvider"] is True
    view = _put(auth_client, CHAT, {"provider": "openai", "apiKey": K})
    assert view["savedKeyUnknownProvider"] is False
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


def test_no_key_is_stored_for_home_assistant(app, auth_client, gid):
    _env(app)
    _store(app, gid, homeassistant_api_key="left by an older version")
    _put(auth_client, CHAT, {"provider": "homeassistant", "apiKey": K})
    _put(auth_client, JOB, {"enrich": {"provider": "openai", "apiKey": "JOB-KEY"},
                            "organize": {"provider": "homeassistant", "apiKey": K}})
    _put(auth_client, JOB, {"enrich": {"provider": "", "apiKey": K}})   # same as chat
    with app.app_context():
        rows = {s.key: s.value for s in db.session.query(Setting).filter_by(group_id=gid)}
    assert K not in rows.values() and rows["enrich_api_key"] == "JOB-KEY"
    assert auth_client.delete(CHAT).status_code == 200
    with app.app_context():
        assert not db.session.query(Setting).filter_by(key="homeassistant_api_key").count()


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


# --- a saved base URL belongs to its provider -------------------------------------------

GW = "https://openai-gw.example/v1"


@pytest.fixture
def openai_job(app, auth_client):
    """Chat on Anthropic; enrichment on OpenAI behind its own gateway."""
    _env(app)
    _put(auth_client, CHAT, {"provider": "anthropic", "baseUrl": "", "apiKey": "ANT"})
    _put(auth_client, JOB, {"enrich": {"provider": "openai", "baseUrl": GW, "apiKey": K}})


@pytest.mark.parametrize("body, opts", [
    ({"provider": "anthropic", "model": ""}, None),            # a pasted settings string
    ({"provider": "", "model": "", "baseUrl": GW}, None),      # the form's hidden field
    ({"provider": ""}, None),
    (None, {"provider": "anthropic"}),                         # a per-run choice
])
def test_a_job_url_does_not_follow_a_provider_switch(
        app, auth_client, gid, wire, openai_job, body, opts):
    _run_job(app, gid)
    assert [h for h, _ in wire] == wire.leaked(K) == ["openai-gw.example"]
    if body:
        assert _put(auth_client, JOB, {"enrich": body})["enrich"]["baseUrl"] == ""
    _run_job(app, gid, opts=opts)
    assert wire.leaked("ANT") == ["api.anthropic.com"] and len(wire) == 2
    # The URL is still there for its own provider.
    _put(auth_client, JOB, {"enrich": {"provider": "openai"}})
    _run_job(app, gid)
    assert wire.leaked(K) == ["openai-gw.example"] * 2


@pytest.mark.parametrize("stored_by_old_version", [False, True])
def test_a_same_as_chat_job_url_does_not_follow_chat(app, auth_client, gid, wire,
                                                     stored_by_old_version):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "apiKey": K})
    if stored_by_old_version:
        _store(app, gid, enrich_base_url=GW)
    else:
        _put(auth_client, JOB, {"enrich": {"provider": "", "baseUrl": GW}})
    _run_job(app, gid)
    assert wire.leaked(K) == ["openai-gw.example"]
    _put(auth_client, CHAT, {"provider": "anthropic", "apiKey": "ANT"})
    _run_job(app, gid)
    assert wire.leaked("ANT") == ["api.anthropic.com"]


@pytest.mark.parametrize("stored_by_old_version", [False, True])
def test_a_chat_url_does_not_follow_a_changed_addon_provider(
        app, auth_client, gid, wire, stored_by_old_version):
    _env(app, provider="openai")
    _store(app, gid, anthropic_api_key="ANT")
    if stored_by_old_version:
        _store(app, gid, llm_base_url=GW)
    else:
        _put(auth_client, CHAT, {"provider": "", "baseUrl": GW})
    _restart(app)
    _env(app, provider="anthropic")
    _restart(app)
    _run_chat(app, gid)
    _run_job(app, gid)
    assert wire.leaked("ANT") == [h for h, _ in wire] == ["api.anthropic.com"] * 2
    assert auth_client.get(CHAT).get_json()["baseUrl"] == ""


def test_choosing_the_same_url_for_another_provider_is_respected(
        app, auth_client, gid, wire, openai_job):
    """One gateway can serve several vendors; naming the provider is the choice."""
    _put(auth_client, JOB, {"enrich": {"provider": "anthropic", "baseUrl": GW}})
    _run_job(app, gid)
    assert wire.leaked("ANT") == ["openai-gw.example"]


def test_naming_the_provider_already_in_effect_keeps_the_url(app, auth_client):
    """Add-on provider -> the same one picked in the UI is not a switch."""
    _env(app, provider="openai")
    _put(auth_client, CHAT, {"baseUrl": GW})
    assert _put(auth_client, CHAT, {"provider": "openai"})["baseUrl"] == GW


# --- the whole class: random settings histories --------------------------------------------

VENDORS = ("openai", "anthropic", "ollama")
AREAS = ("enrich", "organize")


class _History:
    """Drives the settings API at random. Every key and URL is named after the
    vendor it is saved for, so the property needs no model of the code:
    a key named for a vendor may only reach that vendor's hosts."""

    def __init__(self, app, client, gid, seed):
        self.app, self.client, self.gid = app, client, gid
        self.rng = random.Random(seed)
        self.env, self.ui, self.area = "", "", dict.fromkeys(AREAS, "")
        self.log, self.n = [], 0
        self.set_env(self.rng.choice(VENDORS + ("", "homeassistant")))
        if self.rng.random() < 0.5:
            self.old_install()

    def set_env(self, provider):
        """An add-on provider with its own gateway or not, and its own key."""
        self.env = provider
        url = (f"https://{provider}-env.example"
               if provider in VENDORS and self.rng.random() < 0.5 else "")
        _env(self.app, provider=provider, url=url,
             key=f"KEY-{provider}-env" if provider in VENDORS else "")

    def old_install(self):
        """Rows of a version that recorded no provider with a key or URL."""
        rows = {}
        self.ui = self.rng.choice(VENDORS + ("",))
        if self.ui:
            rows["llm_provider"] = self.ui
        if self.chat() in VENDORS:
            rows["llm_base_url"] = self.url(self.chat())
            rows["llm_api_key"] = self.key(self.chat())
        for a in AREAS:
            self.area[a] = self.rng.choice(VENDORS + ("",))
            v = self.area[a] or self.chat()
            if self.area[a]:
                rows[f"{a}_provider"] = self.area[a]
            if v in VENDORS:
                rows[f"{a}_base_url"], rows[f"{a}_api_key"] = self.url(v), self.key(v)
        self.log.append(("old install", rows))
        _store(self.app, self.gid, **rows)

    def chat(self):
        return self.ui or self.env

    def url(self, v):
        self.n += 1
        return f"https://{v}-{self.n}.example"

    def key(self, v):
        self.n += 1
        return f"KEY-{v}-{self.n}"

    def value(self, body, vendor):
        """Maybe a URL and a key for the vendor this save is for."""
        if vendor in VENDORS and self.rng.random() < 0.6:
            body["baseUrl"] = self.url(vendor)
        if vendor in VENDORS and self.rng.random() < 0.6:
            body["apiKey"] = self.key(vendor)
        return body

    def echo(self, stored):
        """The stored URL, sent along by a form that hides the field."""
        return {"baseUrl": stored} if self.rng.random() < 0.5 else {}

    def save(self, url, body, before):
        """A URL refused for Home Assistant saves nothing, provider included."""
        r = self.client.put(url, json=body)
        if r.status_code == 422 and "Home Assistant provider" in r.get_json()["error"]:
            self.ui, self.area = before
            self.log.append("refused:")
        else:
            assert r.status_code == 200, r.get_json()

    def step(self):
        ops = ["chat", "chat-provider", "chat-blank", "chat-value", "job", "job-provider",
               "job-blank", "job-value", "reset", "restart", "env"]
        if len(self.log) == 1 and self.log[0][0] == "old install":
            # A switch as the first thing after an upgrade: nothing is recorded yet.
            ops = ["chat-provider", "job-provider", "reset", "env"]
        op = self.rng.choice(ops)
        a = self.rng.choice(AREAS)
        pick = self.rng.choice(VENDORS + ("homeassistant",))
        body, before = None, (self.ui, dict(self.area))
        if op.startswith("chat"):
            old = self.stored("llm_base_url")
            if op == "chat-blank":              # a hidden field sent along, or not
                self.ui = ""
                body = {"provider": "", **self.echo(old)}
            elif op == "chat-value":
                body = self.value({}, self.chat())
            else:
                self.ui = pick
                body = {"provider": pick}
                body = self.value(body, pick) if op == "chat" else body
            self.save(CHAT, body, before)
        elif op.startswith("job"):
            old = self.stored(f"{a}_base_url")
            if op == "job-blank":
                self.area[a] = ""
                body = {"provider": "", "model": "", **self.echo(old)}
            elif op == "job-value":
                body = self.value({}, self.area[a] or self.chat())
            else:
                self.area[a] = pick
                body = {"provider": pick, "model": ""}
                body = self.value(body, pick) if op == "job" else body
            self.save(JOB, {a: body}, before)
        elif op == "reset":
            self.ui = ""
            assert self.client.delete(CHAT).status_code == 200
        else:
            _restart(self.app)
            if op == "env":
                self.set_env(pick)
                _restart(self.app)
        self.log.append((op, a, body, self.env))

    def stored(self, key):
        with self.app.app_context():
            row = db.session.query(Setting).filter_by(group_id=self.gid, key=key).first()
            return row.value if row else ""


def _owner_of(host):
    return next((v for v in VENDORS if host == HOSTS[v] or host.startswith(f"{v}-")), host)


def test_no_settings_history_sends_a_key_to_another_vendor(app, auth_client, gid, wire,
                                                           monkeypatch):
    def no_dns(host, *a, **k):
        if host == "localhost":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        raise socket.gaierror("test")
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    delivered = Counter()
    for seed in range(25):
        with app.app_context():
            db.session.query(Setting).filter_by(group_id=gid).delete()
            db.session.commit()
        h = _History(app, auth_client, gid, seed)
        for _ in range(12):
            h.step()
            wire.clear()
            _run_chat(app, gid)
            for kind in ("enrich", "categorize"):
                for opts in ({}, {"provider": h.rng.choice(VENDORS + ("homeassistant",))}):
                    with app.app_context():
                        cfg = assistant.job_cfg(gid, kind, opts)
                        if cfg["provider"]:
                            assistant._complete(cfg, "s", "u", purpose="t")
            auth_client.post("/api/v1/assistant/models", json={"provider": h.rng.choice(VENDORS)})
            for host, hdrs in wire:
                sent = hdrs.get("x-api-key") or hdrs.get("authorization", "").split(" ")[-1]
                if not sent:
                    continue
                history = f"seed {seed}: {sent} -> {host}\n" + "\n".join(map(str, h.log))
                if host == "supervisor":
                    assert sent == SUPERVISOR, history
                else:
                    assert sent.split("-")[1] == _owner_of(host), history
                delivered[_owner_of(host), "default" if host in HOSTS.values()
                          else "env" if "-env." in host else "saved"] += 1
    # Not vacuous: every vendor's key really went to each kind of place.
    assert all(delivered[v, where] for v in VENDORS
               for where in ("default", "env", "saved")), delivered
