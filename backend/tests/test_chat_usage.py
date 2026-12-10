"""Chat-path token metering: every provider round of /assistant/chat and
/assistant/chat/stream lands in the household's ai_usage ledger (purpose
'chat' / 'chat-stream'), the chat-metrics sample carries the token totals,
and a broken meter never breaks the chat response.

The provider loops are exercised for real; only the HTTP client is faked
(assistant._llm_client), so request bodies, usage parsing and metering all
run through production code."""
import json

from app.services import ai_usage
from app.services import assistant


# --- a fake httpx client: canned JSON replies + canned SSE/NDJSON lines ------ #

class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeStreamResp:
    def __init__(self, lines):
        self._lines = lines

    def raise_for_status(self):
        pass

    def iter_lines(self):
        return iter(self._lines)


class _FakeStreamCtx:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return _FakeStreamResp(self._lines)

    def __exit__(self, *exc):
        return False


class _FakeClient:
    def __init__(self, payload=None, lines=None):
        self.payload = payload
        self.lines = lines or []
        self.bodies = []  # every request body sent, for assertions

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, headers=None, json=None):
        self.bodies.append(json)
        return _FakeResp(self.payload)

    def stream(self, method, url, headers=None, json=None):
        self.bodies.append(json)
        return _FakeStreamCtx(self.lines)


def _use_provider(app, monkeypatch, provider):
    """Point the assistant at ``provider`` with a loopback base URL (the SSRF
    guard allows loopback) and a model name the fake replies are attributed to."""
    monkeypatch.setitem(app.config, "LLM_PROVIDER", provider)
    monkeypatch.setitem(app.config, "LLM_MODEL", "test-model")
    monkeypatch.setitem(app.config, "LLM_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setitem(app.config, "LLM_API_KEY", "")


def _fake_llm(monkeypatch, payload=None, lines=None):
    client = _FakeClient(payload=payload, lines=lines)
    monkeypatch.setattr(assistant, "_llm_client", lambda *a, **k: client)
    return client


def _openai_reply(content="hello", prompt=11, completion=5):
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


def _sse(*chunks):
    return [f"data: {json.dumps(c)}" for c in chunks] + ["data: [DONE]"]


def _today(app, gid):
    with app.app_context():
        return ai_usage.usage_rows(gid)[0]


# --- the tests ---------------------------------------------------------------- #

def test_chat_records_usage_with_purpose_chat(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch, "openai")
    _fake_llm(monkeypatch, payload=_openai_reply())
    r = auth_client.post("/api/v1/assistant/chat", json={"message": "hi"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["reply"] == "hello"
    assert body["usage"] == {"promptTokens": 11, "completionTokens": 5}
    chat = _today(app, gid)["by_purpose"]["chat"]
    assert chat["calls"] == 1
    assert chat["prompt_tokens"] == 11
    assert chat["completion_tokens"] == 5
    assert chat["rows"][0]["provider"] == "openai"
    assert chat["rows"][0]["model"] == "test-model"


def test_stream_chat_records_usage_with_purpose_chat_stream(app, auth_client, gid,
                                                            monkeypatch):
    _use_provider(app, monkeypatch, "openai")
    client = _fake_llm(monkeypatch, lines=_sse(
        {"choices": [{"delta": {"content": "hel"}}]},
        {"choices": [{"delta": {"content": "lo"}}]},
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
    ))
    r = auth_client.post("/api/v1/assistant/chat/stream", json={"message": "hi"})
    assert r.status_code == 200
    events = [json.loads(ln) for ln in r.get_data(as_text=True).splitlines() if ln.strip()]
    done = events[-1]
    assert done["type"] == "done"
    assert done["reply"] == "hello"
    assert done["usage"] == {"promptTokens": 7, "completionTokens": 3}
    # openai-style streaming asks the provider for usage on the stream
    assert client.bodies[0].get("stream_options") == {"include_usage": True}
    stream = _today(app, gid)["by_purpose"]["chat-stream"]
    assert stream["calls"] == 1
    assert stream["prompt_tokens"] == 7
    assert stream["completion_tokens"] == 3


def test_homeassistant_relay_is_metered_with_zero_tokens(app, auth_client, gid,
                                                         monkeypatch):
    _use_provider(app, monkeypatch, "homeassistant")
    _fake_llm(monkeypatch, payload={
        "response": {"speech": {"plain": {"speech": "lights on"}}}})
    r = auth_client.post("/api/v1/assistant/chat", json={"message": "hi"})
    assert r.status_code == 200
    assert r.get_json()["reply"] == "lights on"
    chat = _today(app, gid)["by_purpose"]["chat"]
    assert chat["calls"] == 1  # counted even though HA reports no usage
    assert chat["prompt_tokens"] == 0
    assert chat["completion_tokens"] == 0
    assert chat["rows"][0]["provider"] == "homeassistant"


def test_anthropic_usage_mapping(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch, "anthropic")
    _fake_llm(monkeypatch, payload={
        "content": [{"type": "text", "text": "bonjour"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 30, "output_tokens": 9}})
    r = auth_client.post("/api/v1/assistant/chat", json={"message": "hi"})
    assert r.status_code == 200
    assert r.get_json()["reply"] == "bonjour"
    chat = _today(app, gid)["by_purpose"]["chat"]
    assert (chat["prompt_tokens"], chat["completion_tokens"]) == (30, 9)


def test_ollama_stream_reads_counts_from_final_chunk(app, auth_client, gid,
                                                     monkeypatch):
    _use_provider(app, monkeypatch, "ollama")
    _fake_llm(monkeypatch, lines=[
        json.dumps({"message": {"content": "salut"}}),
        json.dumps({"done": True, "prompt_eval_count": 13, "eval_count": 6}),
    ])
    r = auth_client.post("/api/v1/assistant/chat/stream", json={"message": "hi"})
    events = [json.loads(ln) for ln in r.get_data(as_text=True).splitlines() if ln.strip()]
    assert events[-1]["usage"] == {"promptTokens": 13, "completionTokens": 6}
    stream = _today(app, gid)["by_purpose"]["chat-stream"]
    assert (stream["prompt_tokens"], stream["completion_tokens"]) == (13, 6)


def test_metrics_sample_carries_token_totals(app, auth_client, monkeypatch):
    _use_provider(app, monkeypatch, "openai")
    _fake_llm(monkeypatch, payload=_openai_reply(prompt=21, completion=4))
    assert auth_client.post("/api/v1/assistant/chat",
                            json={"message": "hi"}).status_code == 200
    latest = auth_client.get("/api/v1/assistant/metrics").get_json()["recent"][0]
    assert latest["promptTokens"] == 21 and latest["completionTokens"] == 4
    # the latency fields are unchanged
    assert latest["mode"] == "post" and latest["totalMs"] is not None
    assert latest["toolRounds"] == 0


def test_broken_meter_never_breaks_chat(app, auth_client, monkeypatch):
    _use_provider(app, monkeypatch, "openai")
    _fake_llm(monkeypatch, payload=_openai_reply())

    def _boom(*a, **k):
        raise RuntimeError("ledger on fire")

    monkeypatch.setattr(ai_usage, "record", _boom)
    r = auth_client.post("/api/v1/assistant/chat", json={"message": "hi"})
    assert r.status_code == 200
    # the normal reply, not the provider-error fallback
    assert r.get_json()["reply"] == "hello"