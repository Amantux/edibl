"""gpt-6-luna as the default OpenAI model, and models that are shut down.

`vendor` answers by the rules OpenAI documents (26 December 2026): gpt-6-luna takes
tools in Chat Completions only with reasoning_effort "none", and an unknown model is a
404 with code "model_not_found". No real server was asked.
"""
import json
import socket

import httpx
import pytest

from app.services import assistant, food_web_search, jobs, openai_models, tooling
from app.models import Job, Product
from app.extensions import db

GATEWAY = "https://93.184.216.34/v1"
EU = "https://eu.api.openai.com/v1"
API = "/api/v1/assistant"
OLD = "gpt-4o-mini"


@pytest.fixture
def vendor(monkeypatch):
    class Vendor(list):
        gone = ()
        refusal = None

    sent = Vendor()

    def handler(request):
        body = json.loads(request.content or b"{}")
        sent.append((request.url, body))
        if body.get("model") in sent.gone:
            return sent.refusal or httpx.Response(404, json={"error": {
                "message": "sk-echoed-secret", "code": "model_not_found"}})
        if (body.get("model") == "gpt-6-luna" and body.get("tools")
                and request.url.path.endswith("/chat/completions")
                and body.get("reasoning_effort") != "none"):
            return httpx.Response(400, json={"error": {"code": "unsupported_parameter"}})
        if body.get("stream"):
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                                            "data: [DONE]\n\n")
        return httpx.Response(200, json={
            "output": [], "status": "completed",
            "choices": [{"message": {"role": "assistant", "content": "hi"}}],
            "message": {"content": "hi"}, "content": [{"type": "text", "text": "hi"}]})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        **{**k, "transport": httpx.MockTransport(handler)}))
    return sent


def _use(app, model="", url="", provider="openai"):
    app.config.update(LLM_PROVIDER=provider, LLM_BASE_URL=url, LLM_API_KEY="k",
                      LLM_MODEL=model)


ASK = [{"role": "user", "content": "hello"}]


def _every_call(gid):
    """Each way Edibl uses Chat Completions."""
    cfg = assistant._cfg(gid)
    yield assistant.run_chat(gid, ASK)["reply"]
    yield list(assistant.run_chat_stream(gid, ASK))[-1]["reply"]
    yield assistant._complete(cfg, "s", "u", "test")
    yield assistant._complete_vision(cfg, "s", "u", "aW1n", "image/png", "test")


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """The URL guard looks a host up before it is called."""
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: (
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        if host.endswith((".openai.com", ".evil.test")) else real(host, *a, **k)))


@pytest.mark.parametrize("url, own", [
    ("https://api.openai.com/v1", True), ("https://API.OpenAI.com:443/v1/", True),
    *((f"https://{r}.api.openai.com/v1", True) for r in ("eu", "us", "au", "jp", "in")),
    ("https://api.openai.com.evil.test/v1", False), ("https://notapi.openai.com/v1", False),
    ("https://evil.test/?u=api.openai.com", False), ("https://x@evil.test/.api.openai.com", False),
    ("https://openai.com", False), ("https://[broken", False), ("", False), (None, False)])
def test_which_servers_are_openai(url, own):
    assert openai_models.asks_openai(url) is own


@pytest.mark.parametrize("model, url", [
    ("", ""), ("gpt-6-luna", ""), ("", EU), ("gpt-6-luna", EU)])
def test_the_default_model_is_told_not_to_reason_in_every_call(app, gid, vendor, model, url):
    _use(app, model, url)
    with app.app_context():
        assert list(_every_call(gid)) == ["hi"] * 4
    assert [b["model"] for _, b in vendor] == [model or "gpt-6-luna"] * 4
    assert [b["reasoning_effort"] for _, b in vendor] == ["none"] * 4


@pytest.mark.parametrize("model, url, provider", [
    ("llama-3.3-70b", GATEWAY, "openai"), ("gpt-4o-mini", GATEWAY, "openai"),
    ("", GATEWAY, "openai"), ("", "https://api.openai.com.evil.test/v1", "openai"),
    ("gpt-6-luna", GATEWAY, "openai"), ("openai/gpt-6-luna", GATEWAY, "openai"),
    ("gpt-6.2-sol", "", "openai"), ("gpt-6-luna-healthcare", "", "openai"),
    ("gpt-6-luna", "", "ollama")])
def test_no_other_request_changes(app, gid, vendor, model, url, provider):
    """A compatible server, or a model that has no "none", may refuse the field."""
    _use(app, model, url, provider)
    with app.app_context():
        list(_every_call(gid))
    assert len(vendor) == 4
    for _, body in vendor:
        assert set(body) <= {"model", "messages", "tools", "stream", "stream_options"}
        assert body["model"] == (model or OLD)


@pytest.mark.parametrize("chat, area, got", [
    # Nobody chose a model: the default is the one for the server the job asks.
    (dict(url=""), dict(provider="openai", baseUrl=GATEWAY), OLD),
    (dict(url=GATEWAY), dict(provider="openai", baseUrl=EU), "gpt-6-luna"),
    (dict(url="", provider="ollama"), dict(provider="openai"), "gpt-6-luna"),
    (dict(url=GATEWAY), dict(), OLD),
    # The chat model is used too when the area has none of its own.
    (dict(url="", model="gpt-5.5"), dict(provider="openai", baseUrl=GATEWAY), "gpt-5.5"),
    (dict(url="", model="llama9", provider="ollama"), dict(provider="openai"), "gpt-6-luna"),
    (dict(url="", model="gpt-5.5"), dict(provider="openai", model="m", baseUrl=GATEWAY), "m")])
def test_a_jobs_default_model_belongs_to_the_jobs_server(app, gid, auth_client, chat, area, got):
    _use(app, **chat)
    assert auth_client.put(f"{API}/job-settings", json={"enrich": area}).status_code == 200
    with app.app_context():
        assert assistant.job_cfg(gid, "enrich")["model"] == got


@pytest.mark.parametrize("url, model", [("", "gpt-6-luna"), (EU, "gpt-6-luna"), (GATEWAY, OLD)])
def test_the_model_box_suggests_the_default_of_the_saved_server(app, auth_client, url, model):
    _use(app, "", url)
    assert auth_client.get(f"{API}/settings").get_json()["defaults"]["openai"]["model"] == model


@pytest.mark.parametrize("model, sent", [("gpt-6-luna", {"effort": "low"}), ("gpt-5.5", None)])
def test_a_web_search_reasons_little(app, gid, vendor, model, sent):
    _use(app, model)
    with app.app_context():
        with pytest.raises(food_web_search.SearchUnavailable):
            food_web_search.search(assistant._cfg(gid), {"name": "Oats", "brand": ""},
                                   food_web_search.Budget(30))
    url, body = vendor[0]
    assert url.path == "/v1/responses" and body.get("reasoning") == sent


# ---- a model that is gone ----

def test_chat_says_which_setting_to_change_and_to_what(app, gid, vendor):
    vendor.gone = (OLD,)
    _use(app, OLD)
    with app.app_context():
        replies = [assistant.run_chat(gid, ASK)["reply"],
                   list(assistant.run_chat_stream(gid, ASK))[-1]["reply"],
                   assistant.extract_items("milk")["error"],
                   assistant.extract_items(image="aW1n")["error"]]
    assert set(replies) == {
        "https://api.openai.com has no model “gpt-4o-mini”. OpenAI's shutdown date for it is "
        "14 January 2027. Choose gpt-6-luna in Settings → Chat assistant → Model."}
    assert {b["model"] for _, b in vendor} == {OLD}      # never swapped for another


@pytest.mark.parametrize("provider, url, model, answer", [
    ("openai", GATEWAY, "gpt-4o", httpx.Response(404, json={"error": {
        "message": "The model `gpt-4o` does not exist", "code": None}})),
    ("openai", "", "typo", httpx.Response(403, json={"error": {"code": "model_not_found"}})),
    ("anthropic", "", "claude-3", httpx.Response(404, json={"type": "error", "error": {
        "type": "not_found_error", "message": "model: claude-3"}})),
    ("ollama", "", "llama9", httpx.Response(404, json={"error": "model 'llama9' not found"})),
    ("openai", GATEWAY, "m", httpx.Response(404, json={       # vLLM, flat
        "object": "error", "message": "The model `m` does not exist.", "type": "NotFoundError",
        "param": None, "code": 404})),
    ("openai", GATEWAY, "m", httpx.Response(400, json={"error": {       # LiteLLM
        "message": "/chat/completions: Invalid model name passed in model=m. Call "
                   "`/v1/models` to view available models for your key.",
        "type": "invalid_request_error", "param": "model", "code": "400"}})),
    ("openai", GATEWAY, "m", httpx.Response(404, json={"error": {       # Azure
        "code": "DeploymentNotFound", "message": "The API deployment for this resource "
                                                 "does not exist."}})),
])
def test_every_provider_says_it_plainly(app, gid, vendor, provider, url, model, answer):
    vendor.gone, vendor.refusal = (model,), answer
    _use(app, model, url, provider)
    with app.app_context():
        reply = assistant.run_chat(gid, ASK)["reply"]
    assert f"has no model “{model}”" in reply and "Settings → Chat assistant → Model" in reply
    assert "14 January" not in reply and "unreachable" not in reply
    assert "exist" not in reply and "Call" not in reply         # nothing upstream wrote


@pytest.mark.parametrize("answer", [
    httpx.Response(404, json={"error": {"code": None, "message":
                   "Invalid URL (POST /v1/models/chat/completions)"}}),
    httpx.Response(404, json={"error": "path /v1/model x not found"}),
    httpx.Response(404, json={"error": "path not found"}), httpx.Response(404, text="model?"),
    httpx.Response(404, json=["model"]), httpx.Response(400, json={"error": "bad model options"}),
    httpx.Response(500, json={"error": {"code": "model_not_found"}})])
def test_another_failure_is_not_blamed_on_the_model(app, gid, vendor, answer):
    vendor.gone, vendor.refusal = ("m",), answer
    _use(app, "m", GATEWAY)
    with app.app_context():
        assert "is unreachable" in assistant.run_chat(gid, ASK)["reply"]


@pytest.mark.parametrize("opts, saved, where", [
    ({}, True, "Settings → AI for background tasks"),
    ({"model": OLD}, False, "the model field of this run"),
    ({}, False, "Settings → Chat assistant → Model")])
def test_a_background_job_stops_and_names_its_own_setting(
        app, gid, auth_client, vendor, opts, saved, where):
    vendor.gone = (OLD,)
    _use(app, OLD)
    if saved:
        auth_client.put(f"{API}/job-settings", json={"organize": {"model": OLD}})
    with app.app_context():
        db.session.add(Product(group_id=gid, name="Oat Milk"))
        job = Job(group_id=gid, kind="categorize", params=opts)
        db.session.add(job)
        db.session.commit()
        with pytest.raises(jobs.JobError, match=f"Choose gpt-6-luna in {where}"):
            tooling.run_categorize(job)


def test_updating_existing_data_stops_too(app, gid, vendor):
    vendor.gone = (OLD,)
    _use(app, OLD)
    with app.app_context():
        db.session.add_all(Product(group_id=gid, name=n, category="other") for n in "ab")
        db.session.commit()
        jobs.enqueue("reprocess", gid)
        job = jobs.claim_one()
        jobs.run_job(job)
        job = db.session.query(Job).one()
        assert job.status == "error" and "Choose gpt-6-luna in" in job.error
        # Adding one food by hand still works, without the model.
        assert assistant.classify_food("milk", gid=gid)["source"] == "heuristic"
    assert len(vendor) == 2


def test_a_food_lookup_has_a_reason_for_it(app):
    from app.services.food_lookup import REASONS
    code = food_web_search.failure_code(assistant.ModelNotFound("x"))
    assert code == "model_not_found" and "Choose another" in REASONS[code][1]


# ---- the warning before the date ----

@pytest.mark.parametrize("model, url, warned", [
    ("gpt-4o-mini", "", True), ("gpt-4o", "", True), ("gpt-4.1", "", True),
    ("gpt-4.1-mini-2025-04-14", "https://api.openai.com/v1/", True),
    ("gpt-4o-mini", EU, True), ("", GATEWAY, False),
    ("", "", False), ("gpt-6-luna", "", False), ("gpt-4o-mini", GATEWAY, False)])
def test_settings_warn_about_a_chosen_model_and_keep_it(auth_client, app, model, url, warned):
    _use(app, model, url)
    got = auth_client.get(f"{API}/settings").get_json()
    assert bool(got["modelNotice"]) is warned
    if warned:
        assert got["modelNotice"]["text"] == (
            f"OpenAI's shutdown date for {model} is 14 January 2027. After that, AI "
            "features that use it stop working.")
        assert got["modelNotice"]["use"] == "gpt-6-luna"
    jobs_view = auth_client.put(f"{API}/job-settings", json={"enrich": {"model": model}}).get_json()
    assert bool(jobs_view["enrich"]["modelNotice"]) is warned
    assert jobs_view["organize"]["modelNotice"] is None
    assert jobs_view["enrich"]["model"] == model


@pytest.mark.parametrize("area, warned", [
    (dict(provider="openai"), True),                 # blank: the chat model
    (dict(provider="openai", baseUrl=GATEWAY), False), (dict(provider="ollama"), False),
    (dict(provider="openai", model="gpt-6-luna"), False),
    (dict(), False)])                                # same as chat: chat's own line says it
def test_a_background_area_warns_about_the_model_it_ends_up_with(auth_client, app, area, warned):
    _use(app, OLD)
    got = auth_client.put(f"{API}/job-settings", json={"organize": area}).get_json()
    assert bool(got["organize"]["modelNotice"]) is warned


def test_a_saved_gateway_is_not_openai_for_a_background_area(auth_client, app):
    """Chat on Ollama; the OpenAI connection saved earlier is a gateway."""
    app.config["LLM_ALLOW_INSECURE_LAN"] = True
    auth_client.put(f"{API}/settings", json={
        "provider": "openai", "baseUrl": "http://10.0.0.5:4000/v1", "apiKey": "k"})
    auth_client.put(f"{API}/settings", json={"provider": "ollama"})
    got = auth_client.put(f"{API}/job-settings", json={
        "enrich": {"provider": "openai", "model": OLD}}).get_json()
    assert got["enrich"]["model"] == OLD and got["enrich"]["modelNotice"] is None


def test_a_refused_job_server_does_not_break_the_settings_page(auth_client, app, monkeypatch):
    _use(app, OLD)
    auth_client.put(f"{API}/job-settings", json={"enrich": {"model": OLD}})

    def refuse(*a, **k):
        raise assistant.GuardRejected("no")
    monkeypatch.setattr(assistant, "job_cfg", refuse)
    r = auth_client.get(f"{API}/job-settings")
    assert r.status_code == 200 and r.get_json()["enrich"]["modelNotice"] is None


def test_the_default_is_not_one_that_is_shut_down():
    assert assistant._DEFAULTS["openai"][1] == openai_models.DEFAULT_MODEL
    assert openai_models.DEFAULT_MODEL not in openai_models._SHUT_DOWN
