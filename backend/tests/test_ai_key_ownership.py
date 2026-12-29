"""A saved AI key goes only to the server it was saved with.

A connection is one (area, provider): a base URL and the key saved with it
(services/ai_connections.py). Switching the provider, in Settings, in the add-on
options or for one run, changes which connection is used and never what is in it.
Rows of earlier versions do not say what belongs together; what cannot be known is
not sent, and Settings offers it for confirmation.

Each test asserts on what actually left the process.
"""
import random
import re
import socket
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import Setting
from app.services import ai_connections, assistant, settings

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

    # The mock answers at the socket: it is the client's transport, and also the
    # inner of a guarded one (the connected-app client mounts GuardedTransport,
    # which builds its inner from httpx.HTTPTransport), so the guard still runs.
    mock = httpx.MockTransport(handler)
    real = httpx.Client
    monkeypatch.setattr(httpx, "HTTPTransport", lambda *a, **k: mock)

    def client(**k):
        k.setdefault("transport", mock)
        return real(**k)
    monkeypatch.setattr(httpx, "Client", client)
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


GW = "https://gw.example/v1"
GW_ORIGIN = "https://gw.example"
VENDORS = ("openai", "anthropic", "ollama")
AREAS = ("enrich", "organize")
KIND = {"enrich": "enrich", "organize": "cluster"}
URLS = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com",
        "ollama": "http://localhost:11434"}


def _list(client, **body):
    return client.post("/api/v1/assistant/models", json=body).get_json()


def _test(client, **body):
    return client.post("/api/v1/assistant/test", json=body).get_json()


def _rows(app, gid):
    with app.app_context():
        return {s.key: s.value for s in db.session.query(Setting).filter_by(group_id=gid)}


def _drive(app, client, gid, area):
    """The same connection through every path: run, list, and (chat) test."""
    if area == "chat":
        _run_chat(app, gid)
        _list(client)
        _test(client)
    else:
        _run_job(app, gid, KIND[area])
        view = client.get(JOB).get_json()[area]
        _list(client, area=area, provider=view["provider"], baseUrl=view["baseUrl"])


def _save(client, area, **body):
    """Save one area the way the form does; the answer is that area's connections."""
    if area == "chat":
        return _put(client, CHAT, body)["connections"]
    return _put(client, JOB, {area: body})["connections"][area]


# --- switching never moves or loses a connection -------------------------------------


@pytest.mark.parametrize("area", ("chat",) + AREAS)
@pytest.mark.parametrize("away", ["anthropic", "homeassistant", ""])
@pytest.mark.parametrize("old_page", [False, True])
def test_switching_away_and_back_keeps_url_and_key_together(
        app, auth_client, gid, wire, area, away, old_page):
    """The gateway's key went to api.openai.com after "Same as chat" and back: the
    form posted the URL it had hidden as blank, and the key stayed."""
    _env(app)
    _save(auth_client, area, provider="openai", baseUrl=GW, apiKey=K)
    _drive(app, auth_client, gid, area)
    assert set(wire.leaked(K)) == {"gw.example"}
    wire.clear()
    blank = {"baseUrl": "", "model": ""} if old_page else {}
    _save(auth_client, area, provider=away, **blank)
    _run_chat(app, gid)
    _run_job(app, gid)
    assert wire.leaked(K) == []
    # Selecting it again shows its URL at once, and lists models from there.
    view = auth_client.get(CHAT).get_json() if area == "chat" else (
        auth_client.get(JOB).get_json()["connections"][area])
    conn = (view["connections"] if area == "chat" else view)["openai"]
    assert (conn["baseUrl"], conn["ownKey"], conn["keyWithheld"]) == (GW, True, False)
    _list(auth_client, provider="openai", baseUrl=conn["baseUrl"], area=area)
    assert wire.leaked(K) == ["gw.example"]
    _save(auth_client, area, provider="openai")
    _drive(app, auth_client, gid, area)
    assert {h for h in wire.leaked(K)} == {"gw.example"}


@pytest.mark.parametrize("area", ("chat",) + AREAS)
def test_an_old_page_posting_blanks_loses_the_url_but_not_the_key(
        app, auth_client, gid, wire, area):
    """A blank URL saved for the provider itself means its default server; the key
    does not go along."""
    _env(app)
    _save(auth_client, area, provider="openai", baseUrl=GW, apiKey=K)
    conn = _save(auth_client, area, provider="openai", baseUrl="", model="")["openai"]
    assert conn["keyWithheld"] is (area == "chat") or conn["ownKey"]
    _drive(app, auth_client, gid, area)
    assert wire and wire.leaked(K) == []
    _save(auth_client, area, provider="openai", baseUrl=GW)
    _drive(app, auth_client, gid, area)
    assert set(wire.leaked(K)) == {"gw.example"}


def test_saving_one_area_leaves_the_other_alone(app, auth_client, gid, wire):
    _env(app)
    _save(auth_client, "enrich", provider="openai", baseUrl=GW, apiKey=K)
    before = _rows(app, gid)
    _put(auth_client, JOB, {"enrich": {}, "organize": {"provider": "ollama", "model": "m"}})
    after = _rows(app, gid)
    assert {k: after[k] for k in before} == before
    _run_job(app, gid)
    assert wire.leaked(K) == ["gw.example"]


@pytest.mark.parametrize("area", AREAS)
@pytest.mark.parametrize("to", ["anthropic", "ollama", "homeassistant"])
def test_a_per_run_provider_uses_its_own_connection(app, auth_client, gid, wire, area, to):
    _env(app)
    _save(auth_client, area, provider="openai", baseUrl=GW, apiKey=K)
    _run_job(app, gid, KIND[area], opts={"provider": to})
    assert [h for h, _ in wire] == [HOSTS[to]] and wire.leaked(K) == []
    # A per-run server gets no saved key either.
    _run_job(app, gid, KIND[area], opts={"baseUrl": "https://per-run.example/v1"})
    assert wire[-1][0] == "per-run.example" and wire.leaked(K) == []


def test_a_per_run_provider_for_a_same_as_chat_task_uses_chats(app, auth_client, gid, wire):
    _env(app)
    _save(auth_client, "enrich", provider="openai", baseUrl="https://own.example", apiKey="OWN")
    _save(auth_client, "enrich", provider="")
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    _run_job(app, gid, opts={"provider": "openai"})
    assert wire.leaked(K) == ["gw.example"]


@pytest.mark.parametrize("to", ["anthropic", "homeassistant"])
def test_connections_do_not_follow_a_changed_addon_option(app, auth_client, gid, wire, to):
    _env(app, provider="openai")
    _put(auth_client, CHAT, {"baseUrl": GW, "apiKey": K})
    _env(app, provider=to)
    _restart(app)
    _run_chat(app, gid)
    _run_job(app, gid)
    assert [h for h, _ in wire] == [HOSTS[to]] * 2 and wire.leaked(K) == []


def test_resetting_chat_keeps_the_background_tasks_own_connection(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "anthropic", "apiKey": "ANT"})
    _save(auth_client, "enrich", provider="openai", baseUrl=GW, apiKey=K)
    assert auth_client.delete(CHAT).status_code == 200
    assert "ANT" not in str(_rows(app, gid))
    _run_job(app, gid)
    assert wire.leaked(K) == ["gw.example"]


# --- a key goes to its server only --------------------------------------------------


@pytest.mark.parametrize("area", ("chat", "enrich"))
@pytest.mark.parametrize("url", ["https://other.example/v1", "http://127.0.0.1:9/v1",
                                 "https://gw.example:8443/v1"])
def test_changing_only_the_url_withholds_the_key_and_says_so(
        app, auth_client, gid, wire, area, url):
    _env(app)
    _save(auth_client, area, provider="openai", baseUrl=GW, apiKey=K)
    # Before the save: listing and testing the edited URL.
    _list(auth_client, provider="openai", baseUrl=url, area=area)
    assert wire and wire.leaked(K) == []
    conn = _save(auth_client, area, provider="openai", baseUrl=url)["openai"]
    assert conn["keyWithheld"] and conn["keyServer"] == GW_ORIGIN
    wire.status = 401
    with app.app_context(), pytest.raises(assistant.KeyWithheld, match=GW_ORIGIN):
        cfg = assistant.job_cfg(gid, "enrich") if area == "enrich" else assistant._cfg(gid)
        assistant._complete(cfg, "s", "u", purpose="t")
    if area == "chat":
        assert GW_ORIGIN in _test(auth_client)["hint"]
    assert wire.leaked(K) == []
    # Entering it for the new server is what allows it.
    wire.status = 200
    _save(auth_client, area, provider="openai", baseUrl=url, apiKey="NEW")
    _drive(app, auth_client, gid, area)
    assert set(wire.leaked("NEW")) == {urlsplit(url).hostname}


def test_another_path_on_the_same_server_keeps_the_key(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    _put(auth_client, CHAT, {"baseUrl": "https://GW.example:443/v2"})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["gw.example"]


def test_a_key_saved_with_a_blank_url_is_for_the_default_server_at_that_time(
        app, auth_client, gid, wire):
    _env(app, provider="openai")
    _put(auth_client, CHAT, {"apiKey": K})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]
    _env(app, provider="openai", url=GW)      # the operator moves it later
    _run_chat(app, gid)
    assert wire[-1][0] == "gw.example" and wire.leaked(K) == ["api.openai.com"]
    view = auth_client.get(CHAT).get_json()["connections"]["openai"]
    assert (view["keyServer"], view["defaultUrl"]) == ("https://api.openai.com", GW)


@pytest.mark.parametrize("chat", ["openai", "ollama"])
def test_an_area_without_its_own_connection_uses_chats(app, auth_client, gid, wire, chat):
    """Settings and the model list said the gateway while the job went to the
    vendor's default server, whenever chat was on another provider."""
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    _put(auth_client, CHAT, {"provider": chat})
    _save(auth_client, "enrich", provider="openai")
    _drive(app, auth_client, gid, "enrich")
    _run_job(app, gid, "cluster", opts={"provider": "openai"})
    assert [h for h, _ in wire] == wire.leaked(K) == ["gw.example"] * 3


def test_an_area_with_only_a_url_gets_chats_key_for_the_same_server_only(
        app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    conn = _save(auth_client, "enrich", provider="openai", baseUrl="https://b.example/v1")
    assert conn["openai"]["keyWithheld"] and conn["openai"]["keyServer"] == GW_ORIGIN
    _run_job(app, gid)
    _save(auth_client, "enrich", provider="openai", baseUrl="https://gw.example/batch")
    _run_job(app, gid)
    assert [h for h, _ in wire] == ["b.example", "gw.example"]
    assert wire.leaked(K) == ["gw.example"]


def test_an_areas_own_key_with_a_blank_url_is_for_the_default_server(
        app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": "CHAT-KEY"})
    _save(auth_client, "enrich", provider="openai", apiKey=K)
    _drive(app, auth_client, gid, "enrich")
    assert set(wire.leaked(K)) == {"api.openai.com"} and wire.leaked("CHAT-KEY") == []
    # Clearing it is explicit, and brings chat's connection back.
    _save(auth_client, "enrich", provider="openai", clearApiKey=True)
    _run_job(app, gid)
    assert wire[-1][0] == "gw.example" and K not in str(_rows(app, gid))


@pytest.mark.parametrize("body", [{"baseUrl": GW}, {"apiKey": K}, {"confirmKey": True}])
def test_a_server_or_key_without_a_provider_is_refused(app, auth_client, gid, body):
    _env(app)
    assert auth_client.put(CHAT, json=body).status_code == 422
    r = auth_client.put(JOB, json={"organize": {"provider": "ollama"}, "enrich": body})
    assert r.status_code == 422 and "provider" in r.get_json()["error"]
    assert _rows(app, gid) == {}


def test_no_key_or_url_is_stored_for_home_assistant(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "homeassistant", "apiKey": K})
    _put(auth_client, JOB, {a: {"provider": "homeassistant", "apiKey": K} for a in AREAS})
    assert K not in str(_rows(app, gid))
    _run_chat(app, gid)
    _run_job(app, gid)
    assert [hdrs["authorization"] for _h, hdrs in wire] == [f"Bearer {SUPERVISOR}"] * 2


def test_the_views_never_contain_a_key(app, auth_client, gid):
    _env(app, provider="openai", key="ENV-SECRET")
    _store(app, gid, llm_api_key="OLD-SECRET", openai_api_key="NAMED-SECRET",
           enrich_api_key="JOB-SECRET", enrich_provider="ollama")
    _save(auth_client, "organize", provider="openai",
          baseUrl="https://user:url-pw@gw.example", apiKey=K)
    body = str(auth_client.get(CHAT).get_json()["connections"])
    body += str(auth_client.get(JOB).get_json())
    assert "SECRET" not in body and K not in body
    assert GW_ORIGIN in body


# --- which provider a save is judged by ------------------------------------------------


def test_a_url_is_judged_by_the_provider_it_is_saved_for(app, auth_client):
    _env(app, provider="openai")
    _put(auth_client, CHAT, {"provider": "homeassistant"})
    assert auth_client.put(CHAT, json={"baseUrl": GW}).status_code == 422
    _put(auth_client, CHAT, {"provider": "", "baseUrl": GW})       # now the add-on's
    _put(auth_client, CHAT, {"provider": "homeassistant"})
    _put(auth_client, JOB, {"enrich": {"provider": "openai"}})
    _put(auth_client, JOB, {"enrich": {"baseUrl": GW}})            # the area's, not chat's
    _put(auth_client, JOB, {"enrich": {"provider": "homeassistant"}})
    r = auth_client.put(JOB, json={"enrich": {"baseUrl": GW}})
    assert r.status_code == 422 and "Supervisor" in r.get_json()["error"]


def test_an_unknown_area_is_refused(auth_client):
    assert auth_client.post("/api/v1/assistant/models", json={"area": "x"}).status_code == 422


# --- which base URL a provider uses -------------------------------------------------


def test_the_env_url_is_not_used_for_another_vendor(app, auth_client, gid, wire):
    """An OpenAI key went to the operator's Anthropic URL."""
    _env(app, provider="anthropic", url="https://claude-gw.example", key="ENV")
    _put(auth_client, CHAT, {"provider": "openai", "apiKey": K})
    _run_chat(app, gid)
    _list(auth_client)
    assert {h for h, _ in wire} == {"api.openai.com"} and wire.leaked("ENV") == []


@pytest.mark.parametrize("env_provider", ["", "openai"])
def test_the_env_url_is_still_used_for_its_own_provider(app, auth_client, gid, wire,
                                                        env_provider):
    """LLM_PROVIDER blank: the URL is for whatever the UI picks, as before."""
    _env(app, provider=env_provider, url=GW, key="ENV")
    _put(auth_client, CHAT, {"provider": "openai"})
    _run_chat(app, gid)
    assert [h for h, _ in wire] == wire.leaked("ENV") == ["gw.example"]


def test_an_inactive_providers_key_state_matches_its_real_url(app, auth_client, wire):
    """Chat is on Ollama; the OpenAI view and probe must describe what OpenAI
    would really use: the operator's gateway, with the operator's key."""
    _env(app, provider="openai", url=GW, key="ENV")
    view = _put(auth_client, CHAT, {"provider": "ollama", "baseUrl": "http://127.0.0.1:11434"})
    assert view["hasKeys"] == {"openai": True, "anthropic": False, "ollama": False}
    r = _test(auth_client, provider="openai")
    assert r["reachable"] and r["hint"] is None
    assert [h for h, _ in wire] == wire.leaked("ENV") == ["gw.example"]


# --- the operator's key and Home Assistant; saying when a key is unused ----------------


def test_the_operators_key_with_the_home_assistant_provider(app, auth_client, gid, wire):
    """LLM_BASE_URL is ignored for that provider, so the key belongs to the
    built-in address — not to a UI provider pointed at LLM_BASE_URL."""
    _env(app, provider="homeassistant", url=GW, key="ENV")
    _run_chat(app, gid)
    assert wire.leaked("ENV") == ["supervisor"]
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW})
    _run_chat(app, gid)
    assert wire[-1][0] == "gw.example" and wire.leaked("ENV") == ["supervisor"]


@pytest.mark.parametrize("status, reachable", [(200, True), (401, False), (500, False)])
def test_connection_test_says_the_servers_key_is_unused(app, auth_client, wire, status,
                                                        reachable):
    """A model list that needs no key said just "Connected"; chat then failed."""
    _env(app, provider="openai", key="ENV")
    _put(auth_client, CHAT, {"baseUrl": "https://mine.example/v1"})
    wire.status = status
    v = _test(auth_client)
    assert v["reachable"] is reachable
    assert "key in the server's configuration is" in v["hint"]
    assert ("500" in v["hint"]) is (status == 500)      # the real error is kept
    # With a key typed for the URL there is nothing to say.
    wire.status = 200
    assert _test(auth_client, apiKey="X")["hint"] is None


def test_nothing_is_said_about_a_saved_key_when_the_servers_is_used(app, auth_client, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    _env(app, provider="openai", key="ENV")
    _put(auth_client, CHAT, {"baseUrl": ""})
    assert _test(auth_client)["hint"] is None and wire.leaked("ENV") == ["api.openai.com"]


def test_the_settings_view_says_the_servers_key_is_unused(app, auth_client):
    _env(app, provider="openai", key="ENV")

    def unused(view):
        assert view["envKeyWithheld"] is view["connections"]["openai"]["envKeyWithheld"]
        return view["envKeyWithheld"]
    assert unused(auth_client.get(CHAT).get_json()) is False
    assert unused(_put(auth_client, CHAT, {"baseUrl": "https://mine.example"})) is True
    assert unused(_put(auth_client, CHAT, {"baseUrl": "https://mine.example",
                                           "apiKey": K})) is False


# --- upgrade: a household that only ever used one provider notices nothing ---------------


@pytest.mark.parametrize("vendor", VENDORS)
@pytest.mark.parametrize("url", ["", "https://one-gw.example/v1"])
@pytest.mark.parametrize("ui", [True, False])
@pytest.mark.parametrize("rows", ["named", "single", "area", "area+url", "area only"])
def test_a_single_provider_upgrade_needs_nothing(app, auth_client, gid, wire, vendor, url,
                                                 ui, rows):
    _env(app, provider="" if ui or rows == "area only" else vendor)
    old = {"llm_base_url": url}
    if ui:
        old["llm_provider"] = vendor
    old["llm_api_key" if rows == "single" else f"{vendor}_api_key"] = K
    host = urlsplit(url or URLS[vendor]).hostname
    want = {"enrich": (K, host)}
    if rows.startswith("area"):
        # The area's own key: a blank URL meant chat's.
        own = "https://job-gw.example/v1" if rows == "area+url" else ""
        old.update(enrich_provider=vendor, enrich_api_key="JOB-KEY", enrich_base_url=own)
        want["enrich"] = ("JOB-KEY", urlsplit(own).hostname or host)
    if rows == "area only":
        old = {"enrich_provider": vendor, "enrich_api_key": "JOB-KEY", "enrich_base_url": url}
    else:
        want["chat"] = (K, host)
    _store(app, gid, **old)
    _restart(app)
    before = _rows(app, gid)
    _restart(app)
    assert _rows(app, gid) == before and not set(before) & {
        "llm_base_url", "llm_api_key", f"{vendor}_api_key", "enrich_api_key"}
    for area, (key, where) in want.items():
        wire.clear()
        _drive(app, auth_client, gid, area)
        assert wire and wire.leaked(key) == [where] * len(wire)
    views = [auth_client.get(CHAT).get_json()["connections"][vendor],
             auth_client.get(JOB).get_json()["connections"]["enrich"][vendor]]
    for view in views:
        assert not (view["keyWithheld"] or view["keyUnconfirmed"] or view["olderUrl"])


@pytest.mark.parametrize("vendor, key", [("anthropic", "sk-ant-1"), ("openai", "sk-proj-1"),
                                         ("openai", "sk-1"), ("ollama", "abc.def")])
def test_a_vendors_own_key_format_is_not_questioned(app, auth_client, gid, wire, vendor, key):
    _env(app)
    _store(app, gid, llm_provider=vendor, llm_api_key=key)
    _restart(app)
    _run_chat(app, gid)
    assert wire.leaked(key) == [HOSTS[vendor]]


def test_an_anthropic_key_at_anthropics_openai_endpoint_is_not_questioned(
        app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, llm_provider="openai", openai_api_key="sk-ant-1",
           llm_base_url="https://api.anthropic.com/v1")
    _restart(app)
    _run_chat(app, gid)
    assert wire.leaked("sk-ant-1") == ["api.anthropic.com"]


def test_a_gateway_key_that_looks_like_openais_is_not_questioned(app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, llm_provider="anthropic", llm_api_key="sk-1234", llm_base_url=GW)
    _restart(app)
    _run_chat(app, gid)
    assert wire.leaked("sk-1234") == ["gw.example"]


# --- upgrade: what cannot be known is withheld and offered ----------------------------------

UNKNOWN = {
    # A URL saved under Home Assistant, beside a key for another vendor.
    "home assistant": ("chat", "openai", dict(
        llm_provider="homeassistant", llm_base_url=GW, openai_api_key=K)),
    # Switched before the upgrade: K was saved for OpenAI.
    "area switched": ("enrich", "openai", dict(
        llm_provider="ollama", enrich_provider="anthropic", enrich_api_key=K)),
    "area, telling prefix": ("enrich", "openai", dict(
        enrich_provider="anthropic", enrich_api_key="sk-proj-" + K)),
    "chat, telling prefix": ("chat", "openai", dict(
        llm_provider="anthropic", llm_api_key="sk-proj-" + K)),
    "chat, not anthropic's": ("chat", "openai", dict(
        llm_provider="anthropic", llm_api_key="sk-" + K)),
    "chat, anthropic's elsewhere": ("chat", "openai", dict(
        llm_provider="openai", openai_api_key="sk-ant-" + K, llm_base_url=GW)),
    "chat, two used": ("chat", "openai", dict(
        llm_provider="anthropic", llm_api_key=K, enrich_provider="openai")),
    "chat, another add-on provider": ("chat", "openai", dict(
        llm_provider="openai", llm_api_key=K)),
    "chat, its own key beside it": ("chat", "openai", dict(
        llm_provider="anthropic", anthropic_api_key="ANT", llm_api_key=K)),
    # Saved with a URL that is no longer there.
    "inactive": ("chat", "openai", dict(
        llm_provider="anthropic", anthropic_api_key="ANT", openai_api_key=K)),
    "no provider now": ("chat", "openai", dict(openai_api_key=K, llm_base_url=GW)),
    "area same as chat": ("enrich", "openai", dict(
        llm_provider="openai", enrich_api_key=K, enrich_base_url=GW)),
    "area on home assistant": ("enrich", "openai", dict(
        enrich_provider="homeassistant", enrich_api_key=K, enrich_base_url=GW)),
}


@pytest.mark.parametrize("case", UNKNOWN)
@pytest.mark.parametrize("restart", [True, False])
def test_an_unknown_pairing_is_withheld_until_confirmed(app, auth_client, gid, wire, case,
                                                        restart):
    """Switching is the first thing done after the upgrade, before or after a start."""
    area, owner, rows = UNKNOWN[case]
    _env(app, provider="ollama" if "add-on" in case else "")
    _store(app, gid, **rows)
    if restart:
        _restart(app)
    _run_chat(app, gid)
    for provider in VENDORS + ("homeassistant",):
        for a in ("chat",) + AREAS:
            _save(auth_client, a, provider=provider)
        for a in ("chat",) + AREAS:
            _drive(app, auth_client, gid, a)
    assert wire and wire.leaked(K) == []

    conn = _save(auth_client, area, provider=owner)[owner]
    assert conn["keyUnconfirmed"] and not conn["ownKey"]
    if "homeassistant" in rows.values() or "llm_provider" not in rows and "llm_base_url" in rows:
        assert conn["olderUrl"] == GW
    wire.status = 401
    if area == "chat":
        assert "confirm" in _test(auth_client)["hint"]
    wire.status = 200
    # One action: for this provider, at the URL the form shows.
    wire.clear()
    conn = _save(auth_client, area, provider=owner, confirmKey=True, baseUrl=GW)[owner]
    assert conn["ownKey"] and not (conn["keyUnconfirmed"] or conn["olderUrl"])
    _drive(app, auth_client, gid, area)
    assert wire.leaked(K) == ["gw.example"] * len(wire)


def test_confirming_at_the_default_url(app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, llm_provider="ollama", openai_api_key=K)
    _put(auth_client, CHAT, {"provider": "openai", "confirmKey": True})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


def test_a_task_can_confirm_chats_older_key_without_switching_chat(app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, llm_provider="ollama", openai_api_key=K, enrich_provider="openai")
    _run_job(app, gid)
    assert wire.leaked(K) == []
    assert _save(auth_client, "enrich", provider="openai", confirmKey=True)["openai"]["ownKey"]
    _run_job(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]
    assert auth_client.get(CHAT).get_json()["provider"] == "ollama"


def test_confirming_never_moves_a_key_whose_server_is_known(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": K})
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": "https://other.example",
                             "confirmKey": True})
    _run_chat(app, gid)
    assert [h for h, _ in wire] == ["other.example"] and wire.leaked(K) == []


def test_confirming_does_not_replace_a_key_that_is_there(app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, llm_provider="anthropic", llm_api_key="OLD", anthropic_api_key=K)
    _put(auth_client, CHAT, {"provider": "anthropic", "confirmKey": True})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.anthropic.com"]


def test_clearing_a_tasks_key_forgets_the_older_one(app, auth_client, gid):
    _env(app)
    _store(app, gid, llm_provider="ollama", enrich_provider="openai", enrich_api_key=K)
    _save(auth_client, "enrich", provider="openai", clearApiKey=True)
    assert K not in str(_rows(app, gid))


def _older(app, gid):
    """What is still waiting: (any key OLD, the remembered address)."""
    rows = str(_rows(app, gid))
    return "OLD-KEY" in rows, GW in rows


def test_a_key_for_one_provider_leaves_anothers_older_key_and_address(app, auth_client, gid,
                                                                      wire):
    _env(app)
    _store(app, gid, llm_provider="homeassistant", llm_api_key="OLD-KEY", llm_base_url=GW)
    view = _put(auth_client, CHAT, {"provider": "openai", "apiKey": K})["connections"]
    assert _older(app, gid) == (True, True)
    assert view["anthropic"]["keyUnconfirmed"] and view["anthropic"]["olderUrl"] == GW
    assert not (view["openai"]["keyUnconfirmed"] or view["openai"]["olderUrl"])
    # Also when the new key is for the remembered address: the older one may be too.
    view = _put(auth_client, CHAT, {"provider": "ollama", "baseUrl": GW, "apiKey": "K2"})
    assert view["connections"]["anthropic"]["keyUnconfirmed"]
    assert view["connections"]["anthropic"]["olderUrl"] == GW
    _put(auth_client, CHAT, {"provider": "anthropic", "baseUrl": GW, "confirmKey": True})
    _run_chat(app, gid)
    assert wire.leaked("OLD-KEY") == ["gw.example"]
    assert not auth_client.get(CHAT).get_json()["connections"]["openai"]["olderUrl"]


@pytest.mark.parametrize("area, forget", [
    ("chat", lambda c: _put(c, CHAT, {"provider": "openai", "apiKey": "OLD-KEY"})),
    ("chat", lambda c: c.delete(CHAT)),
    ("enrich", lambda c: _put(c, JOB, {"enrich": {"provider": "openai", "clearApiKey": True}}))],
    ids=["entered again", "reset", "cleared"])
def test_an_older_key_and_address_can_be_settled(app, auth_client, gid, area, forget):
    _env(app)
    prefix = "llm" if area == "chat" else area
    _store(app, gid, **{f"{prefix}_provider": "homeassistant", f"{prefix}_api_key": "OLD-KEY",
                        f"{prefix}_base_url": GW})
    assert auth_client.get(JOB).status_code == 200
    forget(auth_client)
    assert GW not in str(_rows(app, gid))
    view = auth_client.get(CHAT if area == "chat" else JOB).get_json()["connections"]
    assert not (view if area == "chat" else view[area])["anthropic"]["keyUnconfirmed"]


def test_clearing_an_own_key_leaves_the_older_one(app, auth_client, gid):
    _env(app)
    _store(app, gid, enrich_provider="homeassistant", enrich_api_key="OLD-KEY",
           enrich_base_url=GW)
    _save(auth_client, "enrich", provider="openai", apiKey=K)
    _save(auth_client, "enrich", provider="openai", clearApiKey=True)
    assert _older(app, gid) == (True, True) and K not in str(_rows(app, gid))


@pytest.mark.parametrize("area", ("chat", "enrich"))
def test_a_key_of_only_spaces_changes_nothing(app, auth_client, gid, area):
    _env(app)
    prefix = "llm" if area == "chat" else area
    _store(app, gid, **{f"{prefix}_provider": "homeassistant", f"{prefix}_api_key": "OLD-KEY",
                        f"{prefix}_base_url": GW})
    _save(auth_client, area, provider="openai", baseUrl="https://b.example", apiKey=K)
    before = _rows(app, gid)
    _save(auth_client, area, provider="openai", apiKey="  ")
    assert _rows(app, gid) == before


def test_a_task_sees_the_address_remembered_with_chats_older_key(app, auth_client, gid):
    _env(app)
    _store(app, gid, llm_provider="homeassistant", llm_base_url=GW, openai_api_key=K)
    view = _save(auth_client, "enrich", provider="openai")["openai"]
    assert view["keyUnconfirmed"] and view["olderUrl"] == GW


# --- pages and scripts that do not know the saved server ---------------------------------


@pytest.mark.parametrize("area", ("chat", "enrich"))
@pytest.mark.parametrize("env", ["", GW])
def test_a_key_without_its_server_is_refused_unless_it_is_the_vendors(
        app, auth_client, gid, wire, area, env):
    """A page opened before the server was changed: the key typed there was for the
    server it showed."""
    _env(app, provider="openai", url=env)
    _save(auth_client, area, provider="openai", apiKey=K, baseUrl="" if env else GW)
    before = _rows(app, gid)
    for edit in ({"apiKey": "TYPED"}, {"confirmKey": True}):
        body = {"provider": "openai", **edit}
        r = (auth_client.put(CHAT, json=body) if area == "chat"
             else auth_client.put(JOB, json={area: body}))
        assert r.status_code == 422 and "base URL" in r.get_json()["error"]
        assert _rows(app, gid) == before
    _save(auth_client, area, provider="anthropic", apiKey="ANT")       # the vendor's own
    _save(auth_client, area, provider="openai", baseUrl="https://a.example", apiKey="TYPED")
    _drive(app, auth_client, gid, area)
    assert set(wire.leaked("TYPED")) == {"a.example"}


@pytest.mark.parametrize("area", ("chat", "enrich"))
@pytest.mark.parametrize("before, after", [("", GW), (GW, ""), (GW, "https://b.example")])
def test_a_key_is_refused_if_the_default_the_page_showed_has_changed(
        app, auth_client, gid, wire, area, before, after):
    _env(app, url=before)
    _store(app, gid, llm_provider="homeassistant", openai_api_key="OLD-KEY")
    _restart(app)
    page = auth_client.get(CHAT).get_json()["connections"]["openai"]["defaultUrl"]
    _env(app, url=after)
    rows = _rows(app, gid)
    body = {"provider": "openai", "baseUrl": "", "defaultUrl": page}
    for edit in ({"apiKey": "TYPED"}, {"confirmKey": True}):
        r = (auth_client.put(CHAT, json={**body, **edit}) if area == "chat"
             else auth_client.put(JOB, json={area: {**body, **edit}}))
        assert r.status_code == 422 and "base URL" in r.get_json()["error"]
    for probe in ("models", "test"):
        r = auth_client.post(f"/api/v1/assistant/{probe}", json={**body, "apiKey": "TYPED"})
        assert r.status_code == 422
    assert _rows(app, gid) == rows and not wire
    # Up to date, or with its own URL, it is saved.
    now = auth_client.get(CHAT).get_json()["connections"]["openai"]["defaultUrl"]
    _save(auth_client, area, **{**body, "defaultUrl": now, "apiKey": "TYPED"})
    _save(auth_client, area, **{**body, "baseUrl": "https://c.example", "apiKey": "TYPED"})


# --- two saves at once --------------------------------------------------------------------


@pytest.mark.parametrize("first", [True, False])
def test_overlapping_saves_keep_both_edits(app, auth_client, gid, monkeypatch, first):
    """One tab saves the URL, another the key. Without a lock the slower one wrote
    back the connection it had read; with nothing saved yet, one of them crashed."""
    _env(app)
    if not first:
        _put(auth_client, CHAT, {"provider": "openai", "model": "m", "baseUrl": GW})
    real, inside, bodies = ai_connections._edited, threading.Event(), {}

    def slow(conn, provider, base_url, api_key):
        out = real(conn, provider, base_url, api_key)
        if api_key and not inside.is_set():
            inside.set()
            time.sleep(1)       # read, not yet written
        return out

    def save(name, **kwargs):
        with app.app_context():
            # A request may have read the rows, and still hold them, before it saves.
            held = db.session.query(Setting).filter_by(group_id=gid).all()
            try:
                settings.set_llm(gid, provider="openai", **kwargs)
                bodies[name] = "ok" if len(held) == (0 if first else 3) else held
            except Exception as exc:  # noqa: BLE001 — reported by the assert
                bodies[name] = repr(exc)
    monkeypatch.setattr(ai_connections, "_edited", slow)
    a = threading.Thread(target=save, args=("key",), kwargs={"base_url": GW, "api_key": K})
    b = threading.Thread(target=save, args=("url",),
                         kwargs={"base_url": "https://gw.example/v2"})
    a.start()
    assert inside.wait(20)
    b.start()
    a.join(20)
    b.join(20)
    assert bodies == {"key": "ok", "url": "ok"}
    with app.app_context():
        r = ai_connections.resolve(settings.get_llm_overrides(gid), "chat", "openai")
    assert (r["base_url"], r["api_key"]) == ("https://gw.example/v2", K)


@pytest.mark.parametrize("save", [
    lambda gid: settings.set_ai_prices(gid, {"openai": {"in": 1}}),
    lambda gid: settings.set_chat_stream(gid, True),
    lambda gid: settings.set_ai_budget(gid, 5),
    lambda gid: settings.set_ai_usage_keep_days(gid, 5),
    lambda gid: settings.set_mymeal(gid, url="http://mymeal", token="t")],
    ids=["prices", "streaming", "budget", "retention", "mymeal"])
def test_two_first_saves_of_a_setting_both_succeed(app, auth_client, gid, save):
    inside, outcomes = threading.Event(), []

    def slow(session, *_):
        if session.new and not inside.is_set():
            inside.set()
            time.sleep(1)       # found no row, not yet inserted

    def run():
        with app.app_context():
            try:
                save(gid)
                outcomes.append("ok")
            except Exception as exc:  # noqa: BLE001 — reported by the assert
                outcomes.append(repr(exc))
    event.listen(db.session, "before_flush", slow)
    try:
        a, b = threading.Thread(target=run), threading.Thread(target=run)
        a.start()
        assert inside.wait(20)
        b.start()
        a.join(20)
        b.join(20)
    finally:
        event.remove(db.session, "before_flush", slow)
    assert outcomes == ["ok", "ok"]


@pytest.mark.parametrize("url, body", [
    (CHAT, {"provider": "openai", "apiKey": K}),
    (CHAT, {"aiUsageKeepDays": 5}),
    (JOB, {"enrich": {"provider": "openai", "apiKey": K}}),
    ("/api/v1/assistant/chat-settings", {"stream": True})])
def test_a_save_that_cannot_get_the_database_says_try_again(app, auth_client, gid, url, body):
    with app.app_context():
        engine, path = db.engine, db.engine.url.database
        event.listen(engine, "connect",
                     lambda c, _: c.execute("PRAGMA busy_timeout=50").close())
        engine.dispose()
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    r = auth_client.put(url, json=body)
    assert r.status_code == 503 and "Try again" in r.get_json()["error"]
    assert K not in str(r.get_json())
    other.execute("ROLLBACK")
    other.close()
    assert auth_client.put(url, json=body).status_code == 200


def test_the_upgrade_is_per_household_and_reads_the_provider_in_effect_then(
        app, auth_client, second_client, gid, wire):
    _env(app, provider="openai")
    _store(app, gid, llm_api_key=K)
    _put(second_client, CHAT, {"provider": "anthropic"})
    _restart(app)
    _env(app, provider="ollama")
    _restart(app)
    _run_chat(app, gid)
    assert wire.leaked(K) == []
    _put(auth_client, CHAT, {"provider": "openai"})
    _run_chat(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]
    assert not second_client.get(CHAT).get_json()["connections"]["openai"]["ownKey"]


@pytest.mark.parametrize("first", [
    lambda c: _put(c, CHAT, {"provider": "anthropic"}),
    lambda c: _put(c, JOB, {"organize": {"provider": "anthropic"}}),
    lambda c: c.delete(CHAT)], ids=["chat", "job", "reset"])
def test_the_first_change_after_an_upgrade_settles_what_the_old_rows_meant(
        app, auth_client, gid, wire, first):
    """Also without a start in between (a restored backup): one provider was used
    until now, so the task's key is OpenAI's, and stays that."""
    _env(app)
    _store(app, gid, llm_provider="openai", enrich_provider="openai", enrich_api_key=K,
           openai_api_key="CHAT-KEY")
    first(auth_client)
    assert ("CHAT-KEY" in str(_rows(app, gid))) is bool(
        auth_client.get(CHAT).get_json()["provider"])      # a reset forgets it
    _put(auth_client, CHAT, {"provider": "ollama"})
    _run_job(app, gid)
    assert wire.leaked(K) == ["api.openai.com"]


def test_chats_url_is_not_trusted_with_a_provider_from_the_options(app, auth_client, gid, wire):
    """The URL may date from another add-on provider."""
    _env(app, provider="anthropic")
    _store(app, gid, llm_base_url=GW, anthropic_api_key=K, openai_api_key="K2")
    _run_chat(app, gid)
    assert [h for h, _ in wire] == ["gw.example"] and wire.leaked(K) == []
    assert auth_client.get(CHAT).get_json()["connections"]["anthropic"]["keyUnconfirmed"]


def test_rows_an_older_version_wrote_after_a_downgrade_win(app, auth_client, gid, wire):
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": GW, "apiKey": "BEFORE"})
    _store(app, gid, openai_api_key=K, llm_base_url="https://later.example")
    _restart(app)
    _run_chat(app, gid)
    assert wire.leaked(K) == ["later.example"]


def test_a_downgrade_that_saves_blanks_loses_nothing(app, auth_client, gid, wire):
    """The older version writes a blank base URL with every save."""
    _env(app)
    _store(app, gid, llm_provider="homeassistant", llm_api_key="OLD-KEY", llm_base_url=GW)
    _put(auth_client, CHAT, {"provider": "openai", "baseUrl": "https://b.example", "apiKey": K})
    _save(auth_client, "enrich", provider="openai", baseUrl="https://c.example", apiKey="JOB")
    before = _rows(app, gid)
    _store(app, gid, llm_base_url="", llm_api_key="", openai_api_key="", enrich_base_url="",
           enrich_api_key="", organize_base_url="")
    _restart(app)
    assert _rows(app, gid) == before
    # Something saved for another provider does not cost the rest.
    _store(app, gid, anthropic_api_key="ANT", enrich_base_url="https://d.example")
    _restart(app)
    assert auth_client.get(CHAT).get_json()["connections"]["anthropic"]["keyUnconfirmed"]
    _run_chat(app, gid)
    _run_job(app, gid)
    assert wire.leaked(K) == ["b.example"] and wire[-1][0] == "d.example"
    assert wire.leaked("JOB") == [] and _older(app, gid) == (True, True)


def test_a_provider_with_a_saved_connection_counts_as_used(app, auth_client, gid, wire):
    """A task key written by a downgraded version, after the task had used another
    vendor: it may be that vendor's."""
    _env(app)
    _put(auth_client, CHAT, {"provider": "openai", "apiKey": "OA"})
    _save(auth_client, "enrich", provider="anthropic", apiKey="ANT")
    _save(auth_client, "enrich", provider="openai", baseUrl="")
    _store(app, gid, enrich_api_key="ANT2")
    _restart(app)
    _run_job(app, gid)
    assert wire.leaked("ANT2") == [] and wire.leaked("OA") == [HOSTS["openai"]]


def test_an_unreadable_connection_is_no_connection(app, auth_client, gid, wire):
    _env(app)
    _store(app, gid, ai_connection_chat_openai="{oops", ai_connection_chat_ollama="[]",
           llm_provider="openai")
    _run_chat(app, gid)
    assert [h for h, _ in wire] == ["api.openai.com"]


# --- the whole class: random settings histories --------------------------------------------


class _Page:
    """The Settings page, as utils/aiConnection.js and Data.vue drive the API: a form
    per area, filled from the answer. ``old`` is a tab left open from before the
    update: it posts every field, blank for one it hides. There are two tabs, and a
    tab learns only of its own saves. Some keys come from a script that names no URL;
    it means the vendor's own server.

    ``home`` is the property: for each key, the hosts the form showed when the owner
    saved it. It is kept from what the page shows, not from the code under test."""

    def __init__(self, app, client, gid, rng, old):
        self.app, self.client, self.gid, self.rng, self.old = app, client, gid, rng, old
        self.home, self.log, self.n = defaultdict(set), [], 0
        self.tabs = [{}, {}]
        self.focus = rng.choice(("chat",) + AREAS)
        self.env_provider = self.env_url = ""
        self.stale_default = 0

    def set_env(self, provider):
        self.env_provider = provider
        self.env_url = (f"https://env{self.next()}.example"
                        if provider in VENDORS and self.rng.random() < 0.8 else "")
        _env(self.app, provider=provider, url=self.env_url)

    def next(self):
        self.n += 1
        return self.n

    def default(self, provider, env=None):
        """What the form shows as the placeholder of a blank URL: the default when
        this tab was last filled, or for another ``env``."""
        by, url = env or self.seen_env
        return url if url and by in ("", provider) else URLS[provider]

    def old_install(self, shape):
        """Rows of the previous version, from a known past."""
        a, b = self.rng.sample(VENDORS, 2)
        url = f"https://old{self.next()}.example"
        if shape in ("single", "area switched"):
            url = self.rng.choice(["", url])
        key = f"KEY-{self.next()}"
        self.set_env("")
        self.home[key] = {urlsplit(url or URLS[a]).hostname}
        slot = self.rng.choice(["llm_api_key", f"{a}_api_key"])
        rows = {"single": {"llm_provider": a, "llm_base_url": url, slot: key},
                "chat switched": {"llm_provider": b, "llm_base_url": "", f"{a}_api_key": key},
                "area switched": {"llm_provider": a, "enrich_provider": b,
                                  "enrich_base_url": "", "enrich_api_key": key},
                "ha": {"llm_provider": "homeassistant", "llm_base_url": url, slot: key},
                }[shape]
        self.log.append(("old install", shape, rows, self.home[key],
                         "enrich" if shape == "area switched" else "chat", a))
        _store(self.app, self.gid, **rows)
        self.must_work = key if shape == "single" else None

    def switch_tab(self):
        self.tabs[0] = {"chat": self.chat, "jobs": self.jobs, "form": self.form,
                        "seen_env": self.seen_env}
        self.tabs.reverse()
        if self.tabs[0]:
            self.__dict__.update(self.tabs[0])
        else:
            self.load()

    def script(self):
        area, p, key = self.rng.choice(("chat",) + AREAS), self.rng.choice(VENDORS), (
            f"KEY-{self.next()}")
        body = {"provider": p, "apiKey": key}
        self.home[key] = {HOSTS[p]}
        r = self.client.put(CHAT if area == "chat" else JOB,
                            json=body if area == "chat" else {area: body})
        self.log.append(("script", area, body, r.status_code))
        assert r.status_code in (200, 422)
        self.refused += r.status_code == 422

    refused = 0

    def load(self):
        self.seen_env = self.env_provider, self.env_url
        self.chat = self.client.get(CHAT).get_json()
        self.jobs = self.client.get(JOB).get_json()
        self.form = {a: {"provider": self.view(a)["provider"], "baseUrl": self.view(a)["baseUrl"]}
                     for a in ("chat",) + AREAS}

    def view(self, area):
        return self.chat if area == "chat" else self.jobs[area]

    def conn(self, area):
        conns = (self.chat if area == "chat" else self.jobs).get("connections", {})
        conns = conns if area == "chat" else conns.get(area, {})
        return conns.get(self.form[area]["provider"], {})

    def pick(self, area, provider):
        f = self.form[area] = {"provider": provider}
        f["baseUrl"] = "" if self.old else self.conn(area).get("baseUrl", "")
        if self.old and provider == self.view(area)["provider"]:
            f["baseUrl"] = self.view(area)["baseUrl"]
        if area == "chat":
            self.list(area)                 # by itself, as soon as one is picked

    def list(self, area):
        f = self.form[area]
        body = {k: f[k] for k in ("provider", "baseUrl", "apiKey") if k in f}
        if area != "chat":
            body = {"provider": f["provider"]} if self.old else {**body, "area": area}
        if "apiKey" in body and not body["baseUrl"] and not self.old:
            body["defaultUrl"] = self.default(f["provider"])
        if f["provider"] != "homeassistant":
            r = self.client.post("/api/v1/assistant/models", json=body)
            assert r.status_code == 200 or "defaultUrl" in body

    def type(self, area, key):
        f = self.form[area]
        if f["provider"] in VENDORS:
            if self.rng.random() < 0.7:
                f["baseUrl"] = self.rng.choice(["", f"https://u{self.next()}.example/v1"])
            if key and self.rng.random() < 0.8:
                f["apiKey"] = f"KEY-{self.next()}"

    def body(self, area, confirm=False):
        f, view = self.form[area], self.view(area)
        if self.old:
            body = {**f, "model": ""}
            if f["provider"] == "homeassistant":
                body["baseUrl"] = ""
        else:
            body = {}
            if f["provider"] in VENDORS and f["baseUrl"] != self.conn(area).get("baseUrl", ""):
                body["baseUrl"] = f["baseUrl"]
            if "apiKey" in f:
                body["apiKey"] = f["apiKey"]
            if confirm:
                body["confirmKey"] = True
            if "apiKey" in body or confirm:
                body["baseUrl"] = f["baseUrl"]
                if not f["baseUrl"]:
                    body["defaultUrl"] = self.default(f["provider"])
            if body or f["provider"] != view["provider"]:
                body["provider"] = f["provider"]
        if f["provider"] in VENDORS:
            shown = urlsplit(f["baseUrl"] or self.default(f["provider"])).hostname
            if "apiKey" in f:
                self.home[f["apiKey"]].add(shown)
            elif confirm:
                self.confirmed = shown
        return body

    def save(self, areas, confirm=False):
        bodies = {a: self.body(a, confirm) for a in areas}
        self.log.append(("save", bodies))
        r = (self.client.put(CHAT, json=bodies["chat"]) if "chat" in bodies
             else self.client.put(JOB, json=bodies))
        if r.status_code == 422 and "defaultUrl" in str(bodies):
            self.stale_default += 1
        else:
            assert r.status_code == 200, r.get_json()
        self.load()

    def import_(self):
        """A string from a sibling app; Home Assistant came with a leftover URL."""
        p = self.rng.choice(VENDORS + ("homeassistant",))
        chat = {"provider": p, "model": "m"}
        if p in VENDORS:
            chat["baseUrl"] = self.rng.choice(["", f"https://imp{self.next()}.example"])
            if self.rng.random() < 0.5:
                chat["apiKey"] = f"KEY-{self.next()}"
                self.home[chat["apiKey"]].add(
                    urlsplit(chat["baseUrl"] or self.default(
                        p, (self.env_provider, self.env_url))).hostname)
        jobs = {a: {"provider": self.rng.choice(VENDORS + ("",)), "model": ""} for a in AREAS}
        self.log.append(("import", chat, jobs))
        _put(self.client, CHAT, chat)
        _put(self.client, JOB, jobs)
        self.load()

    def step(self):
        if self.rng.random() < 0.4:
            self.switch_tab()
        # Mostly one area, so that a history has a chance to come back to a key.
        area = self.focus if self.rng.random() < 0.8 else self.rng.choice(("chat",) + AREAS)
        op = self.rng.choice(["edit"] * 3 + ["url"] * 2 + ["away and back"] * 3 + [
            "switch", "reset", "import", "env", "env", "confirm", "script"])
        choices = VENDORS + ("homeassistant",) + (("",) if area != "chat" else ())
        now = self.form[area]["provider"]
        if len(self.log) == 1 and self.log[0][0] == "old install":
            op, area = "old key's vendor", self.log[0][4]
        self.log.append((op, area))
        # The job card saves both areas together; an import or API client, one.
        areas = AREAS if area != "chat" and self.rng.random() < 0.5 else (area,)
        if op == "old key's vendor":
            self.pick(area, self.log[0][5])
            self.save(areas)
        elif op in ("edit", "url"):
            if op == "edit":
                self.pick(area, self.rng.choice(choices))
            self.type(area, key=op == "edit")
            self.list(area)
            self.save(areas)
        elif op == "switch":
            self.pick(area, self.rng.choice(choices))
            self.save(areas)
        elif op == "away and back":
            self.pick(area, self.rng.choice([c for c in choices if c != now]))
            self.save(areas)
            self.pick(area, now)
            self.save(areas)
        elif op == "reset":
            assert self.client.delete(CHAT).status_code == 200
            self.load()
        elif op == "import":
            self.import_()
        elif op == "script":
            self.script()
        elif op == "env":
            self.set_env(self.rng.choice(VENDORS + ("homeassistant", "")))
            _restart(self.app)
            if self.old:        # does not send the default it showed: a known limit
                self.tabs = [{}, {}]
                self.load()
            else:               # a tab from before the restart, and a key for its default
                self.pick(area, self.rng.choice(VENDORS))
                self.type(area, key=True)
                self.form[area]["baseUrl"] = ""
                self.save(areas)
        elif not self.old and self.conn(area).get("keyUnconfirmed"):
            # The owner takes responsibility: whichever older key it is, it is now
            # for the host shown, unless another tab has settled it since.
            provider, stale = self.form[area]["provider"], self.conn(area)
            self.load()
            self.form = {**self.form, area: {"provider": provider, "baseUrl": stale["baseUrl"]}}
            waiting = self.conn(area)["keyUnconfirmed"]
            self.save((area,), confirm=True)
            sent = self.sent_by(area)
            if sent and waiting:
                self.home[sent].add(self.confirmed)

    def sent_by(self, area):
        with self.app.app_context():
            cfg = (assistant._cfg(self.gid) if area == "chat"
                   else assistant.job_cfg(self.gid, KIND[area]))
            return cfg["api_key"]


@pytest.mark.parametrize("old_page", [False, True])
def test_no_settings_history_sends_a_key_anywhere_but_its_server(app, auth_client, gid, wire,
                                                                 monkeypatch, old_page):
    def no_dns(host, *a, **k):
        if host == "localhost":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        raise socket.gaierror("test")
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    delivered, refused, stale_default = Counter(), 0, 0
    for seed in range(15):
        with app.app_context():
            db.session.query(Setting).filter_by(group_id=gid).delete()
            db.session.commit()
        rng = random.Random(seed)
        page = _Page(app, auth_client, gid, rng, old_page)
        page.set_env(rng.choice(VENDORS + ("", "homeassistant")))
        if seed % 2:
            page.old_install(("ha", "chat switched", "single", "area switched")[seed // 2 % 4])
            _restart(app)
        page.load()
        if seed % 2 and page.must_work:
            assert page.sent_by("chat") == page.must_work, page.log
        for _ in range(8):
            wire.clear()
            page.step()
            _run_chat(app, gid)
            for kind in KIND.values():
                for opts in ({}, {"provider": rng.choice(VENDORS)}):
                    with app.app_context():
                        cfg = assistant.job_cfg(gid, kind, opts)
                        if cfg["provider"]:
                            assistant._complete(cfg, "s", "u", purpose="t")
            for host, hdrs in wire:
                sent = hdrs.get("x-api-key") or hdrs.get("authorization", "").split(" ")[-1]
                if not sent:
                    continue
                want = {"supervisor"} if sent == SUPERVISOR else page.home[sent]
                assert host in want, f"seed {seed}: {sent} -> {host}, not {want}\n" + "\n".join(
                    map(str, page.log))
                delivered["default" if host in HOSTS.values()
                          else re.match("[a-z]+", host)[0]] += 1
            # And the page tells the truth: a key it calls saved is one that is sent.
            shown = auth_client.get(CHAT).get_json()
            if shown["provider"] in VENDORS:
                assert bool(page.sent_by("chat")) == shown["hasKeys"][shown["provider"]], page.log
        refused += page.refused
        stale_default += page.stale_default
    assert refused and (stale_default or old_page)
    # Not vacuous: keys were really delivered to each kind of place.
    assert all(delivered[k] for k in ("default", "u", "old", "env", "imp")), delivered
