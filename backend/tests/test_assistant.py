"""The chat assistant now requires an LLM. These tests drive the provider tool
loop with a mocked HTTP client to prove a tool call (e.g. add_stock) executes."""
import httpx

from app.extensions import db
from app.models import Group, StockLot, ConsumptionEvent
from app.services import assistant


class _FakeResp:
    status_code = 200

    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


class _FakeClient:
    """Replays a scripted list of JSON responses for successive .post() calls."""

    def __init__(self, script):
        self._script = script
        self._i = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, json=None):
        resp = self._script[self._i]
        self._i += 1
        return _FakeResp(resp)

    def request(self, method, url, headers=None, json=None, params=None):
        # The guarded helper (url_guard.guarded_request) sends via client.request.
        return self.post(url, headers=headers, json=json)

    def close(self):
        return None


def _configure(app, provider="ollama"):
    app.config["LLM_PROVIDER"] = provider
    app.config["LLM_BASE_URL"] = "http://127.0.0.1:11434"
    app.config["LLM_API_KEY"] = "k"
    app.config["LLM_MODEL"] = "test-model"
    app.config["LLM_TIMEOUT"] = 5
    app.config["LLM_MAX_STEPS"] = 4


def test_config_reports_enabled_when_provider_set(app):
    _configure(app)
    with app.app_context():
        cfg = assistant.config_public()
    assert cfg["enabled"] is True and cfg["provider"] == "ollama"
    assert cfg["model"] == "test-model"


def test_ollama_tool_loop_executes_add_stock(app, monkeypatch):
    _configure(app, "ollama")
    script = [
        # round 1: the model asks to call add_stock
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "add_stock", "arguments": {
                "name": "Kiwi", "quantity": 3, "unit": "each", "category": "produce"}}}]}},
        # round 2: final answer
        {"message": {"role": "assistant", "content": "Added 3 kiwis."}},
    ]
    # One shared fake client across rounds (the guarded helper builds a client per hop).
    fake_client = _FakeClient(script)
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: fake_client)

    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.flush()
        result = assistant.run_chat(g.id, [{"role": "user", "content": "add 3 kiwis"}])
        lots = db.session.query(StockLot).filter_by(group_id=g.id).all()
        summary = [(lot.product.name, lot.quantity) for lot in lots]

    assert result["reply"] == "Added 3 kiwis."
    assert result["provider"] == "ollama" and result["enabled"] is True
    assert any(a["tool"] == "add_stock" for a in result["actions"])
    assert summary == [("Kiwi", 3)]


def test_provider_error_does_not_500(app, monkeypatch):
    _configure(app, "openai")

    def _boom(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "Client", _boom)
    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.flush()
        result = assistant.run_chat(g.id, [{"role": "user", "content": "hi"}])
    assert result["provider"] == "openai:error" and "unreachable" in result["reply"]
    # The error must point at the in-app Settings → AI surface, not only the
    # add-on options — the user is already inside the app when this fires.
    assert "Settings" in result["reply"]


def test_unreachable_stream_reply_points_to_settings(app, monkeypatch):
    """Same guidance on the streaming path (run_chat_stream's done event)."""
    _configure(app, "openai")

    def _boom(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "Client", _boom)
    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.flush()
        events = list(assistant.run_chat_stream(g.id, [{"role": "user", "content": "hi"}]))
    done = events[-1]
    assert done["type"] == "done" and done["provider"] == "openai:error"
    assert "unreachable" in done["reply"] and "Settings" in done["reply"]


def test_setup_message_points_to_in_app_settings(app):
    """First-run guidance leads with the in-app Settings → AI surface; the
    add-on options / EDIBL_LLM_PROVIDER env stay as the headless alternative."""
    with app.app_context():
        cfg = assistant.config_public()
    assert cfg["enabled"] is False and cfg["setup"] == assistant.SETUP_MESSAGE
    assert "Settings" in assistant.SETUP_MESSAGE and "AI" in assistant.SETUP_MESSAGE
    assert "add-on options" in assistant.SETUP_MESSAGE


# --- receipt / order extraction ---------------------------------------------
def test_extract_items_parses_llm_json(app, monkeypatch):
    _configure(app, "ollama")
    reply = ("Sure!\n```json\n"
             '[{"name":"Organic Milk","quantity":2,"unit":"l","category":"dairy"},'
             '{"name":"Bananas","quantity":6,"unit":"count"}]\n```')
    script = [{"message": {"role": "assistant", "content": reply}}]
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: _FakeClient(script))
    with app.app_context():
        res = assistant.extract_items("2 ORGANIC MILK 3.99\nBANANAS x6 2.10\nTOTAL 6.09")
    assert res["enabled"] is True and res["provider"] == "ollama"
    names = [i["name"] for i in res["items"]]
    assert names == ["Organic Milk", "Bananas"]
    assert res["items"][0]["quantity"] == 2.0 and res["items"][0]["category"] == "dairy"


def test_extract_without_provider(app):
    with app.app_context():
        res = assistant.extract_items("some receipt")
    assert res["enabled"] is False and res["items"] == [] and res["error"]


def test_extract_photo_via_vision(app, monkeypatch):
    _configure(app, "openai")
    app.config["LLM_MODEL"] = "gpt-4o"
    script = [{"choices": [{"message": {
        "content": '[{"name":"Bread","quantity":1,"unit":"loaf"}]'}}]}]
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: _FakeClient(script))
    with app.app_context():
        res = assistant.extract_items(image="ZmFrZWltYWdl", media_type="image/png")
    assert res["items"] == [{"name": "Bread", "quantity": 1.0, "unit": "loaf"}]


def test_photo_extract_rejected_for_homeassistant(app):
    app.config["LLM_PROVIDER"] = "homeassistant"
    with app.app_context():
        res = assistant.extract_items(image="ZmFrZQ==")
    assert res["items"] == [] and "vision" in res["error"].lower()


def test_parse_items_handles_garbage(app):
    with app.app_context():
        assert assistant._parse_items("no json at all") == []
        assert assistant._parse_items('[{"name":"","quantity":1}]') == []  # blank name dropped


def test_extract_endpoint(auth_client, monkeypatch):
    app = auth_client.application
    app.config["LLM_PROVIDER"] = "ollama"
    app.config["LLM_BASE_URL"] = "http://127.0.0.1:11434"
    app.config["LLM_MODEL"] = "m"
    script = [{"message": {"role": "assistant",
                           "content": '[{"name":"Eggs","quantity":12,"unit":"count"}]'}}]
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: _FakeClient(script))
    r = auth_client.post("/api/v1/stock/extract", json={"text": "EGGS 12ct 4.50"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["items"] == [{"name": "Eggs", "quantity": 12.0, "unit": "count"}]


# --- Home Assistant conversation provider -----------------------------------
def test_homeassistant_enabled_but_completion_only(app):
    app.config["LLM_PROVIDER"] = "homeassistant"
    with app.app_context():
        cfg = assistant.config_public()
    assert cfg["enabled"] is True and cfg["provider"] == "homeassistant"
    assert cfg["tools"] is False  # completion-only (no Edibl tool CRUD)


def test_homeassistant_relay_chat(app, monkeypatch):
    app.config["LLM_PROVIDER"] = "homeassistant"
    app.config["LLM_API_KEY"] = "supervisor-token"
    ha_response = {"response": {"speech": {"plain": {"speech": "You have 2 litres of milk."}}}}
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: _FakeClient([ha_response]))
    # The guarded helper fail-closes on unresolvable hosts, so the HA relay base
    # URL must be a resolvable (loopback) address in tests.
    monkeypatch.setitem(assistant._DEFAULTS, "homeassistant", ("http://127.0.0.1:11434", ""))
    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.flush()
        res = assistant.run_chat(g.id, [{"role": "user", "content": "do I have milk?"}])
    assert res["provider"] == "homeassistant" and "milk" in res["reply"].lower()


# --- surfaced + undoable tool calls -----------------------------------------
def _group(app):
    g = Group(name="H")
    db.session.add(g)
    db.session.flush()
    return g


def test_run_tool_surfaces_undoable_action(app):
    with app.app_context():
        g = _group(app)
        acts = []
        assistant._run_tool(g.id, "add_stock",
                            {"name": "Milk", "quantity": 2, "unit": "l", "category": "dairy"}, acts)
        a = acts[-1]
        assert a["undoable"] is True and a["undo"]["op"] == "delete_lot"
        assert a["label"].startswith("Added")
        msg = assistant.apply_undo(g.id, a["undo"])
        assert "Undone" in msg
        assert db.session.query(StockLot).filter_by(group_id=g.id, finished=False).count() == 0


def test_readonly_action_not_undoable(app):
    with app.app_context():
        g = _group(app)
        acts = []
        assistant._run_tool(g.id, "whats_in_stock", {}, acts)
        assert acts[-1]["undoable"] is False and acts[-1]["undo"] is None


def test_undo_update_and_consume(app):
    with app.app_context():
        g = _group(app)
        acts = []
        assistant._run_tool(g.id, "add_stock",
                            {"name": "Milk", "quantity": 4, "unit": "l", "category": "dairy"}, acts)
        assistant._run_tool(g.id, "update_stock",
                            {"name": "Milk", "quantity": 9, "freshness": "opened"}, acts)
        assistant.apply_undo(g.id, acts[-1]["undo"])
        lot = db.session.query(StockLot).filter_by(group_id=g.id).first()
        db.session.refresh(lot)
        assert lot.quantity == 4.0 and lot.state == ""
        assistant._run_tool(g.id, "record_consumption",
                            {"name": "Milk", "quantity": 1, "outcome": "eaten"}, acts)
        assert db.session.query(ConsumptionEvent).count() == 1
        assistant.apply_undo(g.id, acts[-1]["undo"])
        db.session.refresh(lot)
        assert lot.quantity == 4.0 and db.session.query(ConsumptionEvent).count() == 0


def test_undo_endpoint(auth_client):
    lot = auth_client.post("/api/v1/stock",
                           json={"productName": "Butter", "category": "dairy",
                                 "quantity": 2, "unit": "stick"}).get_json()
    r = auth_client.post("/api/v1/assistant/undo",
                         json={"undo": {"op": "delete_lot", "lotId": lot["id"]}})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert auth_client.get(f"/api/v1/stock/{lot['id']}").status_code == 404


def test_undo_endpoint_requires_op(auth_client):
    assert auth_client.post("/api/v1/assistant/undo", json={}).status_code == 422


def test_undo_endpoint_unknown_id_is_safe(auth_client):
    r = auth_client.post("/api/v1/assistant/undo",
                         json={"undo": {"op": "delete_lot", "lotId": "nope"}})
    assert r.status_code == 200 and "Nothing to undo" in r.get_json()["message"]


# --- persisted provider settings (UI or add-on) -----------------------------
def test_settings_ui_overrides_addon_env(auth_client):
    app = auth_client.application
    app.config["LLM_PROVIDER"] = "anthropic"
    app.config["LLM_API_KEY"] = "envkey"
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["source"] == "addon" and g["provider"] == "anthropic"
    body = auth_client.put("/api/v1/assistant/settings", json={
        "provider": "ollama", "baseUrl": "http://ha:11434", "model": "llama3.1"}).get_json()
    assert body["provider"] == "ollama" and body["source"] == "ui"
    assert body["baseUrl"] == "http://ha:11434"
    cfg = auth_client.get("/api/v1/assistant/config").get_json()
    assert cfg["provider"] == "ollama" and cfg["model"] == "llama3.1"


def test_settings_key_masked_and_not_clobbered(auth_client):
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "openai", "apiKey": "sk-secret", "model": "gpt-4o-mini"})
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["hasApiKey"] is True and "sk-secret" not in str(g)
    # a PUT without apiKey must not wipe the stored key
    auth_client.put("/api/v1/assistant/settings", json={"provider": "openai", "model": "gpt-4o"})
    assert auth_client.get("/api/v1/assistant/settings").get_json()["hasApiKey"] is True


def test_settings_reject_unknown_provider(auth_client):
    assert auth_client.put("/api/v1/assistant/settings",
                           json={"provider": "grok"}).status_code == 422


def test_settings_clear_falls_back_to_env(auth_client):
    auth_client.application.config["LLM_PROVIDER"] = "anthropic"
    auth_client.put("/api/v1/assistant/settings", json={"provider": "ollama"})
    auth_client.put("/api/v1/assistant/settings", json={"provider": ""})
    assert auth_client.get("/api/v1/assistant/config").get_json()["provider"] == "anthropic"


# --- Ollama key, model polling, HA agent id ---------------------------------
class _FakeGetClient:
    """A fake httpx client exposing .get for the /models listing tests."""
    def __init__(self, data):
        self._d = data
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def get(self, url, headers=None, params=None):
        return _FakeResp(self._d)

    def request(self, method, url, headers=None, params=None, json=None):
        # The guarded helper (url_guard.guarded_request) sends via client.request.
        return self.get(url, headers=headers, params=params)

    def close(self):
        return None


def test_ollama_headers_include_key():
    assert assistant._ollama_headers({"api_key": "tok"})["Authorization"] == "Bearer tok"
    assert "Authorization" not in assistant._ollama_headers({"api_key": ""})


def test_list_models_ollama(auth_client, monkeypatch):
    monkeypatch.setattr(
        httpx, "Client",
        lambda *a, **k: _FakeGetClient({"models": [{"name": "llama3.1"}, {"name": "mistral"}]}))
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "ollama", "baseUrl": "http://127.0.0.1:11434"})
    r = auth_client.post("/api/v1/assistant/models", json={})
    body = r.get_json()
    assert body["provider"] == "ollama" and body["models"] == ["llama3.1", "mistral"]


def test_list_models_homeassistant_unsupported(auth_client):
    body = auth_client.post("/api/v1/assistant/models",
                            json={"provider": "homeassistant"}).get_json()
    assert body["models"] == [] and "Home Assistant" in body["error"]


def test_list_models_rejects_unknown_provider(auth_client):
    assert auth_client.post("/api/v1/assistant/models",
                            json={"provider": "grok"}).status_code == 422


# --- Test-connection verdict (POST /assistant/test) --------------------------
def test_test_connection_not_configured(app):
    app.config["LLM_PROVIDER"] = ""
    with app.app_context():
        verdict = assistant.test_connection()
    assert verdict["configured"] is False
    assert verdict["reachable"] is False and verdict["model_count"] == 0
    assert "Choose an AI provider" in verdict["hint"]


def test_test_connection_reachable_counts_models(app, monkeypatch):
    """A good loopback URL with a provider that answers: the verdict reuses the
    existing _fetch_models ping and counts its models."""
    app.config["LLM_PROVIDER"] = "ollama"
    app.config["LLM_BASE_URL"] = "http://127.0.0.1:11434"
    monkeypatch.setattr(
        httpx, "Client",
        lambda *a, **k: _FakeGetClient(
            {"models": [{"name": "llama3.1"}, {"name": "mistral"}]}))
    with app.app_context():
        verdict = assistant.test_connection()
    assert verdict["configured"] is True and verdict["guard_ok"] is True
    assert verdict["reachable"] is True and verdict["model_count"] == 2
    assert verdict["provider"] == "ollama"


def test_test_connection_unreachable_reports_detail(app, monkeypatch):
    """A provider that refuses: reachable False with the sanitized failure as
    the hint — never a stack trace, never the key."""
    app.config["LLM_PROVIDER"] = "ollama"
    app.config["LLM_BASE_URL"] = "http://127.0.0.1:11434"

    def _boom(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "Client", _boom)
    with app.app_context():
        verdict = assistant.test_connection()
    assert verdict["guard_ok"] is True
    assert verdict["reachable"] is False and verdict["model_count"] == 0
    assert "ConnectError" in verdict["hint"]


def test_test_connection_homeassistant_has_no_model_list(app):
    """Same handling as list_models: no model list to fetch, so nothing is
    pinged — the verdict says so instead of claiming a connection."""
    app.config["LLM_PROVIDER"] = "homeassistant"
    with app.app_context():
        verdict = assistant.test_connection()
    assert verdict["configured"] is True
    assert verdict["reachable"] is False and verdict["model_count"] == 0
    assert "Home Assistant" in verdict["hint"]


def test_test_connection_requires_auth(client):
    assert client.post("/api/v1/assistant/test", json={}).status_code == 401


def test_test_connection_rejects_unknown_provider(auth_client):
    assert auth_client.post("/api/v1/assistant/test",
                            json={"provider": "grok"}).status_code == 422


def test_test_connection_endpoint_never_returns_the_key(auth_client, monkeypatch):
    monkeypatch.setattr(
        httpx, "Client",
        lambda *a, **k: _FakeGetClient({"models": [{"name": "llama3.1"}]}))
    r = auth_client.post("/api/v1/assistant/test", json={
        "provider": "ollama", "baseUrl": "http://127.0.0.1:11434",
        "apiKey": "sk-secret-test-key"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["reachable"] is True and body["model_count"] == 1
    assert "sk-secret-test-key" not in r.get_data(as_text=True)


def test_settings_persist_agent_id(auth_client):
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "homeassistant", "agentId": "conversation.ollama"})
    assert auth_client.get("/api/v1/assistant/settings").get_json()["agentId"] == "conversation.ollama"


# --- daily AI budget + per-provider token prices (AI usage settings) ---------
def test_ai_budget_and_prices_default_unset(auth_client):
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["dailyBudgetTokens"] is None
    assert g["tokenPrices"] == {}


def test_ai_budget_and_prices_round_trip(auth_client):
    body = auth_client.put("/api/v1/assistant/settings", json={
        "dailyBudgetTokens": 500000,
        "tokenPrices": {"openai": {"in": 0.15, "out": 0.6},
                        "ollama": {"in": 0, "out": 0}}}).get_json()
    assert body["dailyBudgetTokens"] == 500000
    assert body["tokenPrices"] == {"openai": {"in": 0.15, "out": 0.6},
                                   "ollama": {"in": 0, "out": 0}}
    # The public GET serves the same values back so the usage panel can load them.
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["dailyBudgetTokens"] == 500000
    assert g["tokenPrices"]["openai"]["in"] == 0.15


def test_ai_usage_settings_survive_an_unrelated_provider_save(auth_client):
    """The provider form saves often; it must not clobber the usage settings
    (same rule as the masked API key)."""
    auth_client.put("/api/v1/assistant/settings",
                    json={"dailyBudgetTokens": 1000,
                          "tokenPrices": {"openai": {"in": 1.0, "out": 2.0}}})
    auth_client.put("/api/v1/assistant/settings", json={"provider": "ollama"})
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["dailyBudgetTokens"] == 1000
    assert g["tokenPrices"] == {"openai": {"in": 1.0, "out": 2.0}}


def test_ai_budget_rejects_bad_values(auth_client):
    for bad in (-1, -0.5, 1.5, "abc", "12.5", True, [], {}):
        r = auth_client.put("/api/v1/assistant/settings",
                            json={"dailyBudgetTokens": bad})
        assert r.status_code == 422, bad
    # A rejected value changes nothing.
    assert auth_client.get("/api/v1/assistant/settings").get_json()["dailyBudgetTokens"] is None


def test_ai_prices_reject_bad_values(auth_client):
    for bad in ({"openai": {"in": -0.1, "out": 1.0}},          # negative rate
                {"openai": {"in": "sk-secret", "out": 1.0}},    # string = secret vector
                {"openai": {"in": True, "out": 1.0}},           # bool is not a number
                {"openai": 0.15},                               # entry not an object
                [1, 2],                                         # table not an object
                "openai"):                                      # table not an object
        r = auth_client.put("/api/v1/assistant/settings", json={"tokenPrices": bad})
        assert r.status_code == 422, bad
    # Nothing was stored — and a mistyped secret never reached the table.
    assert auth_client.get("/api/v1/assistant/settings").get_json()["tokenPrices"] == {}


def test_ai_prices_accept_partial_and_zero_entries(auth_client):
    """A missing rate means unknown (estimate_cost -> None, never $0), so a
    provider may carry only one side of its price; 0 is a real (free) rate."""
    body = auth_client.put("/api/v1/assistant/settings",
                           json={"tokenPrices": {"openai": {"in": 0.15},
                                                 "ollama": {"in": 0, "out": 0}}}).get_json()
    assert body["tokenPrices"] == {"openai": {"in": 0.15},
                                   "ollama": {"in": 0, "out": 0}}


def test_ai_budget_and_prices_clear(auth_client):
    set_both = {"dailyBudgetTokens": 1000,
                "tokenPrices": {"openai": {"in": 1.0, "out": 2.0}}}
    auth_client.put("/api/v1/assistant/settings", json=set_both)
    # 0 clears the budget; {} clears the table.
    auth_client.put("/api/v1/assistant/settings",
                    json={"dailyBudgetTokens": 0, "tokenPrices": {}})
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["dailyBudgetTokens"] is None and g["tokenPrices"] == {}
    # null/empty strings clear too.
    auth_client.put("/api/v1/assistant/settings", json=set_both)
    auth_client.put("/api/v1/assistant/settings",
                    json={"dailyBudgetTokens": "", "tokenPrices": ""})
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["dailyBudgetTokens"] is None and g["tokenPrices"] == {}


def test_ai_usage_settings_are_per_household(auth_client, second_client):
    auth_client.put("/api/v1/assistant/settings",
                    json={"dailyBudgetTokens": 4242,
                          "tokenPrices": {"openai": {"in": 1.0, "out": 2.0}}})
    second_client.put("/api/v1/assistant/settings",
                      json={"dailyBudgetTokens": 77,
                            "tokenPrices": {"anthropic": {"in": 3.0, "out": 15.0}}})
    a = auth_client.get("/api/v1/assistant/settings").get_json()
    b = second_client.get("/api/v1/assistant/settings").get_json()
    assert a["dailyBudgetTokens"] == 4242
    assert a["tokenPrices"] == {"openai": {"in": 1.0, "out": 2.0}}
    assert b["dailyBudgetTokens"] == 77
    assert b["tokenPrices"] == {"anthropic": {"in": 3.0, "out": 15.0}}


def test_ai_usage_settings_survive_a_provider_reset(auth_client, app):
    """'Reset to add-on default' clears the provider overrides, not the usage
    settings — a budget reset would be a surprising data loss."""
    app.config["LLM_PROVIDER"] = ""  # no add-on provider configured
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "ollama", "dailyBudgetTokens": 1000,
                          "tokenPrices": {"openai": {"in": 1.0, "out": 2.0}}})
    r = auth_client.delete("/api/v1/assistant/settings").get_json()
    assert r["source"] == "none"                    # provider overrides gone
    assert r["dailyBudgetTokens"] == 1000           # usage settings kept
    assert r["tokenPrices"] == {"openai": {"in": 1.0, "out": 2.0}}


def test_ai_budget_service_round_trip(app, gid):
    """The service layer the enqueue gate (jobs) and the usage endpoint read
    from: budget as int|None, prices as a dict, clears both ways."""
    from app.services import settings as settings_svc
    with app.app_context():
        assert settings_svc.get_ai_budget(gid) is None
        settings_svc.set_ai_budget(gid, 5000)
        assert settings_svc.get_ai_budget(gid) == 5000
        settings_svc.set_ai_budget(gid, None)
        assert settings_svc.get_ai_budget(gid) is None
        assert settings_svc.get_ai_prices(gid) == {}
        settings_svc.set_ai_prices(gid, {"openai": {"in": 0.15, "out": 0.6}})
        assert settings_svc.get_ai_prices(gid) == {"openai": {"in": 0.15, "out": 0.6}}
        settings_svc.set_ai_prices(gid, {})
        assert settings_svc.get_ai_prices(gid) == {}


# --------------------------------------------------------------------------- #
# myMeal bridge — gated on a myMeal connection, so standalone Edibl is unchanged.
# --------------------------------------------------------------------------- #
def test_mymeal_tools_hidden_when_not_connected(app):
    app.config["MYMEAL_URL"] = ""
    app.config["MYMEAL_TOKEN"] = ""
    with app.app_context():
        tools = assistant._active_tools()
    assert not any(n.startswith("mymeal_") for n in tools)
    assert "add_stock" in tools  # base tools still present


def test_mymeal_tools_present_when_connected(app):
    app.config["MYMEAL_URL"] = "http://mymeal.test"
    app.config["MYMEAL_TOKEN"] = ""
    with app.app_context():
        tools = assistant._active_tools()
    assert "mymeal_plan_meal" in tools and "mymeal_list_recipes" in tools


def test_mymeal_plan_meal_surfaces_action_and_undo(app, monkeypatch):
    app.config["MYMEAL_URL"] = "http://mymeal.test"
    app.config["MYMEAL_TOKEN"] = ""
    from app.services import integrations
    monkeypatch.setattr(integrations, "mymeal_get",
                        lambda path, params=None: {
                            "configured": True, "reachable": True,
                            "data": {"items": [{"id": "r1", "name": "Spaghetti"}]}})
    posted = {}

    def fake_post(path, payload=None):
        posted["path"], posted["payload"] = path, payload
        return {"configured": True, "reachable": True, "data": {"id": "e1"}}
    monkeypatch.setattr(integrations, "mymeal_post", fake_post)
    deleted = {}

    def fake_delete(path):
        deleted["path"] = path
        return {"configured": True, "reachable": True}
    monkeypatch.setattr(integrations, "mymeal_delete", fake_delete)

    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.commit()
        actions = []
        text = assistant._run_tool(g.id, "mymeal_plan_meal",
                                   {"recipe": "Spaghetti", "date": "2026-07-25"}, actions)
        assert "Spaghetti" in text
        assert posted["path"] == "/api/v1/mealplans"
        assert posted["payload"]["recipeId"] == "r1"
        a = actions[0]
        assert a["undoable"] and a["undo"]["op"] == "delete_mymeal_mealplan"
        assert a["undo"]["entryId"] == "e1"
        msg = assistant.apply_undo(g.id, a["undo"])
        assert "Undone" in msg
        assert deleted["path"] == "/api/v1/mealplans/e1"


def test_mymeal_tool_degrades_when_unreachable(app, monkeypatch):
    app.config["MYMEAL_URL"] = "http://mymeal.test"
    app.config["MYMEAL_TOKEN"] = ""
    from app.services import integrations
    monkeypatch.setattr(integrations, "mymeal_get",
                        lambda path, params=None: {"configured": True, "reachable": False,
                                                   "error": "timeout"})
    with app.app_context():
        g = Group(name="H")
        db.session.add(g)
        db.session.commit()
        out = assistant._run_tool(g.id, "mymeal_list_recipes", {}, [])
    assert "reach myMeal" in out


# --- agent id syncs from the add-on option / env (was a dead _cfg fallback) ---
def test_agent_id_from_addon_option_reaches_cfg_and_settings(app):
    app.config["LLM_PROVIDER"] = "homeassistant"
    app.config["LLM_AGENT_ID"] = "conversation.ollama"
    with app.app_context():
        assert assistant._cfg()["agent_id"] == "conversation.ollama"
        # settings_public reflects it too, so the UI and add-on option agree.
        assert assistant.settings_public()["agentId"] == "conversation.ollama"


def test_reset_settings_clears_ui_override(auth_client, app):
    app.config["LLM_PROVIDER"] = ""  # no add-on provider configured
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "ollama", "baseUrl": "http://ollama.test"})
    assert auth_client.get("/api/v1/assistant/settings").get_json()["source"] == "ui"
    r = auth_client.delete("/api/v1/assistant/settings").get_json()
    assert r["source"] == "none" and r["provider"] == ""  # fell back to add-on/env


# --- Undo descriptors are client-supplied; ids must not smuggle paths --------

def test_cross_app_undo_rejects_a_path_smuggling_id(app, monkeypatch):
    """The descriptor arrives VERBATIM from the client body and the reversal
    runs with the full-scope myMeal integration token — so "1/../recipes/2"
    would steer an authenticated DELETE at an arbitrary myMeal endpoint. Must be
    refused BEFORE any outbound call is made. (Ported from myMeal's _safe_id —
    Edibl was the missed sibling.)"""
    from app.services import assistant
    from app.services import integrations

    calls = []
    monkeypatch.setattr(integrations, "mymeal_delete",
                        lambda path: calls.append(path) or {"reachable": True})

    with app.app_context():
        for bad in ("1/../../admin/backup", "1/extra", "..", "1?force=true",
                    "1#frag", "", None, "x" * 200):
            msg = assistant.apply_undo(1, {"op": "delete_mymeal_recipe",
                                           "recipeId": bad})
            assert "not valid" in msg or "Nothing to undo" in msg

    assert calls == []          # nothing ever left the process


def test_cross_app_undo_still_works_for_a_plain_id(app, monkeypatch):
    from app.services import assistant
    from app.services import integrations

    calls = []
    monkeypatch.setattr(integrations, "mymeal_delete",
                        lambda path: calls.append(path) or {"reachable": True})

    with app.app_context():
        msg = assistant.apply_undo(1, {"op": "delete_mymeal_recipe",
                                       "recipeId": "a1b2-c3"})

    assert calls == ["/api/v1/recipes/a1b2-c3"]
    assert "Undone" in msg
