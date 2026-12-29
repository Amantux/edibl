"""Token metering for every non-chat AI purpose.

Every purpose that calls the model outside the chat loop lands in the
household's ai_usage ledger: exactly one aggregate row per
(household, day, purpose, provider, model) with the tokens the provider
reported — repeated calls increment that one row, and a broken meter never
breaks the flow it meters (classify, enrich, placement).

The provider HTTP client is faked (assistant._llm_client), so usage parsing
and metering run through production code. Entry points are driven the way the
app drives them: REST endpoints (auth_client), background jobs (enqueue +
run_job), and direct service calls with an explicit gid.
"""
from app.extensions import db
from app.models import Product
from app.services import ai_usage
from app.services import assistant
from app.services import enrich as enrich_service
from app.services import jobs


# --- a fake httpx client: canned JSON replies (same shape as test_chat_usage) --

class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, headers=None, json=None):
        return _FakeResp(self.payload)


def _use_provider(app, monkeypatch, provider="openai"):
    """Point the assistant at ``provider`` with a loopback base URL (the SSRF
    guard allows loopback) and a model name the fake replies are attributed to."""
    monkeypatch.setitem(app.config, "LLM_PROVIDER", provider)
    monkeypatch.setitem(app.config, "LLM_MODEL", "test-model")
    monkeypatch.setitem(app.config, "LLM_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setitem(app.config, "LLM_API_KEY", "")


def _fake_llm(monkeypatch, payload):
    monkeypatch.setattr(assistant, "_llm_client",
                        lambda *a, **k: _FakeClient(payload))


def _reply(content="", prompt=7, completion=3):
    """One openai-style completion carrying usage the ledger must store."""
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


def _today(app, gid):
    with app.app_context():
        return ai_usage.usage_rows(gid)[0]


def _slot(app, gid, purpose):
    """The ledger slot for one purpose today; asserts it exists (and says which
    purposes DID reach the ledger, so a mislabeled purpose is obvious)."""
    day = _today(app, gid)
    slot = day["by_purpose"].get(purpose)
    assert slot is not None, (f"purpose {purpose!r} never reached the ledger "
                              f"(saw {sorted(day['by_purpose'])})")
    return slot


def _one_row(slot, provider="openai", model="test-model"):
    """Exactly one aggregate (provider, model) row — the ledger's unique key."""
    assert len(slot["rows"]) == 1, slot["rows"]
    row = slot["rows"][0]
    assert (row["provider"], row["model"]) == (provider, model)
    return row


def _assert_metered(app, gid, purpose, calls=1, prompt=7, completion=3,
                    provider="openai"):
    slot = _slot(app, gid, purpose)
    _one_row(slot, provider=provider)
    assert slot["calls"] == calls
    assert slot["prompt_tokens"] == prompt * calls
    assert slot["completion_tokens"] == completion * calls


# --- one purpose per entry point ------------------------------------------------ #

def test_classify_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"category": "dairy", "unit": "carton"}'))
    r = auth_client.post("/api/v1/stock/classify", json={"name": "Milk"})
    assert r.status_code == 200
    assert r.get_json()["category"] == "dairy"  # the LLM path actually ran
    with app.app_context():
        day = _today(app, gid)
    assert set(day["by_purpose"]) == {"classify"}  # nothing else leaked in
    _assert_metered(app, gid, "classify")


def test_reprocess_purpose_recorded(app, auth_client, gid, monkeypatch):
    """The reprocess job threads purpose='reprocess' (not 'classify') through."""
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"category": "dairy", "unit": "carton"}'))
    with app.app_context():
        db.session.add(Product(name="Zorbax", group_id=gid, category="other"))
        db.session.commit()
        jobs.enqueue("reprocess", gid)
        jobs.run_job(jobs.claim_one())
        db.session.expire_all()
        p = db.session.query(Product).filter_by(name="Zorbax").first()
        assert p.category == "dairy"  # classify_food ran for real
    _assert_metered(app, gid, "reprocess")


def test_unit_reconcile_purpose_recorded(app, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"toEdibl": [], "toMyMeal": []}'))
    with app.app_context():
        # reconcile_units resolves the provider from the request context in
        # production (the units-sync endpoint); hand it the real cfg for this
        # household so the same code path runs here.
        cfg = assistant._cfg(gid)
        monkeypatch.setattr(assistant, "_cfg", lambda g=None: cfg)
        out = assistant.reconcile_units([{"name": "count"}], [{"name": "piece"}])
    assert out == {"toEdibl": [], "toMyMeal": []}
    _assert_metered(app, gid, "unit-reconcile")


def test_extract_text_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('[{"name": "Milk", "quantity": 2}]'))
    r = auth_client.post("/api/v1/stock/extract", json={"text": "2 x Milk"})
    assert r.status_code == 200
    assert r.get_json()["items"][0]["name"] == "Milk"
    _assert_metered(app, gid, "extract")


def test_vision_extract_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('[{"name": "Milk", "quantity": 2}]'))
    r = auth_client.post("/api/v1/stock/extract",
                         json={"image": "aGVsbG8=", "mediaType": "image/jpeg"})
    assert r.status_code == 200
    assert r.get_json()["items"][0]["name"] == "Milk"
    _assert_metered(app, gid, "vision-extract")


def test_enrich_purpose_recorded(app, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch,
              _reply('{"description": "a tasty snack", "keywords": ["snack"]}'))
    with app.app_context():
        cfg = assistant._cfg(gid)  # real cfg — carries the household's gid
        out = enrich_service._synthesize({"name": "Pretzels"},
                                         [{"title": "t", "content": "c"}], cfg)
    assert out["description"] == "a tasty snack"
    _assert_metered(app, gid, "enrich")


def test_categorize_job_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"category": "dairy", "confidence": 0.95, '
                                  '"rationale": "milk"}'))
    with app.app_context():
        db.session.add(Product(name="Whole milk", group_id=gid, category="other"))
        db.session.commit()
        jobs.enqueue("categorize", gid)
        jobs.run_job(jobs.claim_one())
        db.session.expire_all()
        p = db.session.query(Product).filter_by(name="Whole milk").first()
        assert p.category == "dairy"  # high-confidence reply auto-applied
    _assert_metered(app, gid, "categorize")


def test_cluster_job_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"clusters": [{"name": "Milk", '
                                  '"indices": [0, 1], "confidence": 0.9, '
                                  '"rationale": "both milk"}]}'))
    with app.app_context():
        db.session.add(Product(name="Almond Milk", group_id=gid))
        db.session.add(Product(name="Coconut Milk", group_id=gid))
        db.session.commit()
        jobs.enqueue("cluster", gid)
        jobs.run_job(jobs.claim_one())
    _assert_metered(app, gid, "cluster")


def test_placement_purpose_recorded(app, auth_client, gid, monkeypatch):
    """The classify endpoint's LLM tiebreak meters as 'placement' — and the
    tiebreak really ran: 'suggested'/'low' is its signature (every heuristic
    path above answers 'high')."""
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply("1"))  # pick the second area
    auth_client.post("/api/v1/locations", json={"name": "Attic", "kind": "other"})
    auth_client.post("/api/v1/locations", json={"name": "Basement", "kind": "other"})
    r = auth_client.post("/api/v1/stock/classify", json={"name": "Zorbax"})
    assert r.status_code == 200
    sug = r.get_json()["suggestedLocation"]
    assert sug["reason"] == "suggested" and sug["confidence"] == "low"
    with app.app_context():
        day = _today(app, gid)
    assert set(day["by_purpose"]) == {"classify", "placement"}
    _assert_metered(app, gid, "classify")
    _assert_metered(app, gid, "placement")


def test_describe_area_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply("Dry goods and staples live here."))
    loc = auth_client.post("/api/v1/locations",
                           json={"name": "Pantry", "kind": "pantry"}).get_json()
    r = auth_client.post(f"/api/v1/locations/{loc['id']}/describe")
    assert r.status_code == 200
    assert r.get_json()["description"] == "Dry goods and staples live here."
    _assert_metered(app, gid, "describe-area")


def test_disambiguate_purpose_recorded(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply("Almond is nut-based; coconut is fruit-based."))
    auth_client.post("/api/v1/stock", json={"name": "Almond Milk", "quantity": 5,
                                            "unit": "count", "category": "other"})
    auth_client.post("/api/v1/stock", json={"name": "Coconut Milk", "quantity": 5,
                                            "unit": "count", "category": "other"})
    r = auth_client.post("/api/v1/stock/consume",
                         json={"name": "milk", "quantity": 2, "explain": True})
    assert r.status_code == 409  # asks, never acts
    assert r.get_json()["status"] == "needs_confirmation"
    _assert_metered(app, gid, "disambiguate")


# --- providers without usage fields, and repeated calls ------------------------ #

def test_homeassistant_purpose_call_metered_with_zero_tokens(app, gid, monkeypatch):
    _use_provider(app, monkeypatch, "homeassistant")
    _fake_llm(monkeypatch, {"response": {"speech": {"plain": {"speech": "dairy"}}}})
    with app.app_context():
        out = assistant.classify_food("Milk", gid=gid)
    assert out["source"] in ("llm", "heuristic")  # metered either way
    _assert_metered(app, gid, "classify", prompt=0, completion=0,
                    provider="homeassistant")


def test_repeated_calls_increment_one_row(app, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"category": "dairy"}'))
    with app.app_context():
        assistant.classify_food("Milk", gid=gid)
        assistant.classify_food("Milk", gid=gid)
    slot = _slot(app, gid, "classify")
    assert len(slot["rows"]) == 1  # one aggregate row, not one per call
    assert slot["calls"] == 2
    assert slot["prompt_tokens"] == 14
    assert slot["completion_tokens"] == 6


# --- a broken meter never breaks the flow it meters ---------------------------- #

def _broken_record(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("ledger on fire")

    monkeypatch.setattr(ai_usage, "record", _boom)


def test_broken_meter_never_breaks_classify(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply('{"category": "dairy"}'))
    _broken_record(monkeypatch)
    r = auth_client.post("/api/v1/stock/classify", json={"name": "Milk"})
    assert r.status_code == 200
    assert r.get_json()["category"] == "dairy"  # normal reply, not a fallback


def test_broken_meter_never_breaks_enrich(app, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch,
              _reply('{"description": "a tasty snack", "keywords": []}'))
    _broken_record(monkeypatch)
    with app.app_context():
        cfg = assistant._cfg(gid)
        out = enrich_service._synthesize({"name": "Pretzels"},
                                         [{"title": "t", "content": "c"}], cfg)
    assert out["description"] == "a tasty snack"


def test_broken_meter_never_breaks_placement(app, auth_client, gid, monkeypatch):
    _use_provider(app, monkeypatch)
    _fake_llm(monkeypatch, _reply("1"))
    _broken_record(monkeypatch)
    auth_client.post("/api/v1/locations", json={"name": "Attic", "kind": "other"})
    auth_client.post("/api/v1/locations", json={"name": "Basement", "kind": "other"})
    r = auth_client.post("/api/v1/stock/classify", json={"name": "Zorbax"})
    assert r.status_code == 200
    assert r.get_json()["suggestedLocation"]["reason"] == "suggested"