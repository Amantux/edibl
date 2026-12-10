"""The AI token ledger: failure-isolated daily upserts (services/ai_usage.py).

Covers the card's acceptance criteria — repeated records increment ONE row
and the row count stays bounded across many keys/purposes; today_tokens;
cost None vs computed; failure isolation (a raising upsert never escapes
record); restart survival (rows visible from a fresh app on the same DB
file). The Postgres branch of the upsert is compile-checked here (no live
server in this suite — the same posture as tests/test_db_copy.py).
"""
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import AiUsageDaily, Group
from app.services import ai_usage
from app.services.ai_usage import estimate_cost, record, today_tokens, usage_rows

PRICES = {"openai": {"in": 0.15, "out": 0.60},
          "anthropic": {"in": 3.0, "out": 15.0}}


@pytest.fixture()
def house(app):
    """A real household id — the ledger's group_id is an FK to groups."""
    with app.app_context():
        g = Group(name="Metered")
        db.session.add(g)
        db.session.commit()
        return g.id


def _rows():
    return db.session.execute(select(AiUsageDaily)).scalars().all()


def _count():
    return db.session.execute(select(func.count()).select_from(AiUsageDaily)).scalar()


# --- the upsert increments ONE row; the count stays bounded ---------------- #

def test_repeated_records_increment_one_row(app, house):
    with app.app_context():
        for _ in range(3):
            record(house, "chat", "openai", "gpt-4o", 100, 50)
        record(house, "chat", "openai", "gpt-4o", 20, 5)
        rows = _rows()
        assert len(rows) == 1
        row = rows[0]
        assert (row.calls, row.prompt_tokens, row.completion_tokens) == (4, 320, 155)
        assert row.day == date.today()          # server-local day basis
        assert row.group_id == house
        assert row.purpose == "chat" and row.provider == "openai"
        assert row.model == "gpt-4o"


def test_row_count_bounded_across_keys_and_purposes(app, house):
    purposes = ("chat", "chat-stream", "enrich", "categorize",
                "cluster", "extract", "placement")
    providers = ("openai", "anthropic", "ollama")
    with app.app_context():
        for purpose in purposes:
            for provider in providers:
                for model in ("m1", "m2"):
                    for _ in range(3):          # repeats must NOT add rows
                        record(house, purpose, provider, model, 10, 5)
        # 7 purposes x 3 providers x 2 models = 42 keys, 126 calls metered.
        assert _count() == len(purposes) * len(providers) * 2
        assert db.session.execute(select(func.sum(AiUsageDaily.calls))).scalar() == 126


def test_households_meter_separately(app, house):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.commit()
        record(house, "chat", "openai", "m", 100, 50)
        record(other.id, "chat", "openai", "m", 100, 50)
        assert _count() == 2                    # same key, different gid → 2 rows
        assert today_tokens(house) == 150
        assert today_tokens(other.id) == 150


def test_missing_or_negative_values_count_as_zero(app, house):
    with app.app_context():
        record(house, "chat", "openai", None, None, -5)   # model None → ""
        record(house, "chat", "openai", "", 10, -1)       # "" and None are ONE key
        rows = _rows()
        assert len(rows) == 1
        assert rows[0].model == ""
        assert rows[0].calls == 2
        assert rows[0].prompt_tokens == 10
        assert rows[0].completion_tokens == 0


# --- today_tokens ------------------------------------------------------------ #

def test_today_tokens_sums_prompt_plus_completion(app, house):
    with app.app_context():
        record(house, "chat", "openai", "m", 100, 50)
        record(house, "enrich", "openai", "m", 30, 20)
        assert today_tokens(house) == 200        # (100+50) + (30+20)


def test_today_tokens_is_today_only_and_group_scoped(app, house):
    with app.app_context():
        record(house, "chat", "openai", "m", 100, 50)
        db.session.add(AiUsageDaily(
            id="yesterday", group_id=house, day=date.today() - timedelta(days=1),
            purpose="chat", provider="openai", model="m",
            calls=1, prompt_tokens=999, completion_tokens=999))
        db.session.commit()
        assert today_tokens(house) == 150        # yesterday's 1998 excluded
        assert today_tokens("no-such-group") == 0
        assert today_tokens(None) == 0


# --- failure isolation ------------------------------------------------------- #

def test_record_never_raises_when_the_upsert_fails(app, house, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("metering exploded")
    monkeypatch.setattr(ai_usage, "_conflict_upsert", boom)
    with app.app_context():
        record(house, "chat", "openai", "m", 10, 5)   # returns without raising
        # ...and the caller's own session is untouched and still usable.
        g = Group(name="After")
        db.session.add(g)
        db.session.commit()
        assert db.session.get(Group, g.id) is not None
        assert _count() == 0                         # nothing was metered


def test_record_swallows_database_failures(app, house):
    # A bogus gid violates the group_id FK on commit — record must log and
    # move on, never raise into the AI call it measures.
    with app.app_context():
        record("no-such-group", "chat", "openai", "m", 1, 1)
        assert _count() == 0


def test_record_without_gid_skips(app, house):
    with app.app_context():
        record(None, "chat", "openai", "m", 10, 5)   # warning + skip, no raise
        assert _count() == 0


def test_record_uses_its_own_session_not_the_request_one(app, house):
    with app.app_context():
        pending = Group(name="Pending")
        db.session.add(pending)                      # uncommitted caller work
        record(house, "chat", "openai", "m", 10, 5)
        # record neither flushed nor committed the caller's pending object...
        assert pending in db.session.new
        # ...while its own write committed independently of the caller.
        db.session.rollback()
        assert db.session.execute(select(func.count()).select_from(Group)).scalar() == 1
        assert _count() == 1


# --- restart survival --------------------------------------------------------- #

def test_rows_survive_a_restart_new_app_same_db_file(app, house, tmp_path):
    from app import create_app
    from app.config import Config

    with app.app_context():
        record(house, "chat", "openai", "m", 100, 50)
        url = app.config["SQLALCHEMY_DATABASE_URI"]

    class Restart(Config):
        DATA_DIR = str(tmp_path)
        DATABASE_URL = url
        DISABLE_AUTH = False
        SECRET_KEY = "restart-secret-key-that-is-long-enough"
        RATELIMIT_ENABLED = False
        PROXY_HOPS = 0
        SEED_DEFAULTS = False
        WORKER_ENABLED = False

    restarted = create_app(Restart)          # "the process came back"
    with restarted.app_context():
        assert today_tokens(house) == 150
        rows = usage_rows(house, 1)
        assert rows[0]["calls"] == 1
        assert rows[0]["prompt_tokens"] == 100
        assert rows[0]["completion_tokens"] == 50


# --- the non-Postgres/SQLite fallback path ------------------------------------ #

def test_select_then_update_fallback_inserts_then_increments(app, house):
    with app.app_context():
        values = ai_usage._ledger_values(house, "chat", "openai", "m", 10, 5)
        for _ in range(3):
            with Session(bind=db.engine) as session:
                ai_usage._select_then_update(session, values)
                session.commit()
        row = _rows()[0]
        assert (row.calls, row.prompt_tokens, row.completion_tokens) == (3, 30, 15)


def test_postgres_upsert_statement_compiles():
    # No live Postgres in this suite (same posture as test_db_copy.py): prove
    # the PG branch of the dialect-aware upsert builds valid SQL.
    from sqlalchemy.dialects import postgresql

    values = ai_usage._ledger_values("g", "chat", "openai", "m", 10, 5)
    sql = str(ai_usage._conflict_upsert(ai_usage._pg_insert, values)
              .compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT" in sql and "DO UPDATE" in sql


# --- usage_rows ---------------------------------------------------------------- #

def test_usage_rows_groups_by_day_and_purpose(app, house):
    with app.app_context():
        record(house, "chat", "openai", "m1", 100, 50)
        record(house, "chat", "openai", "m1", 100, 50)   # same key → same row
        record(house, "enrich", "anthropic", "m2", 10, 5)
        rows = usage_rows(house, 7)
        assert len(rows) == 7                        # zero-filled window
        today = rows[0]
        assert today["day"] == date.today()
        assert (today["calls"], today["prompt_tokens"], today["completion_tokens"]) \
            == (3, 210, 105)
        assert set(today["by_purpose"]) == {"chat", "enrich"}
        chat = today["by_purpose"]["chat"]
        assert (chat["calls"], chat["prompt_tokens"], chat["completion_tokens"]) \
            == (2, 200, 100)
        # (provider, model) granularity survives for per-provider pricing.
        assert chat["rows"] == [{"provider": "openai", "model": "m1", "calls": 2,
                                 "prompt_tokens": 200, "completion_tokens": 100}]
        assert rows[-1]["day"] == date.today() - timedelta(days=6)
        assert rows[-1]["calls"] == 0 and rows[-1]["by_purpose"] == {}
        assert [r["day"] for r in rows] == sorted((r["day"] for r in rows), reverse=True)


def test_usage_rows_window_excludes_older_days_and_other_groups(app, house):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.commit()
        record(house, "chat", "openai", "m", 10, 5)
        record(other.id, "chat", "openai", "m", 10, 5)
        old = date.today() - timedelta(days=8)
        db.session.add(AiUsageDaily(
            id="old", group_id=house, day=old, purpose="chat",
            provider="openai", model="m", calls=1, prompt_tokens=1, completion_tokens=1))
        db.session.commit()
        rows = usage_rows(house, 7)
        assert all(r["day"] != old for r in rows)
        assert sum(r["calls"] for r in rows) == 1    # the other group's row excluded
        assert usage_rows(None, 7) == []


# --- estimate_cost -------------------------------------------------------------- #

def test_estimate_cost_computes():
    assert estimate_cost("openai", 1_000_000, 0, PRICES) == pytest.approx(0.15)
    assert estimate_cost("openai", 0, 1_000_000, PRICES) == pytest.approx(0.60)
    # (2M * 3.0 + 0.5M * 15.0) / 1e6 = 13.5
    assert estimate_cost("anthropic", 2_000_000, 500_000, PRICES) == pytest.approx(13.5)
    assert estimate_cost("openai", 0, 0, PRICES) == 0.0
    assert estimate_cost("openai", None, None, PRICES) == 0.0   # missing → 0


def test_estimate_cost_none_when_provider_or_price_unknown():
    assert estimate_cost("mistral", 1000, 1000, PRICES) is None       # unknown provider
    assert estimate_cost("", 1000, 1000, PRICES) is None
    assert estimate_cost("openai", 1000, 1000, {}) is None            # empty table
    assert estimate_cost("openai", 1000, 1000, None) is None
    assert estimate_cost("openai", 1000, 1000, {"openai": {"in": 1.0}}) is None
    # missing / non-numeric / negative / bool rates are all "unknown price"
    assert estimate_cost("openai", 1000, 1000,
                         {"openai": {"in": "x", "out": 1.0}}) is None
    assert estimate_cost("openai", 1000, 1000,
                         {"openai": {"in": -1.0, "out": 1.0}}) is None
    assert estimate_cost("openai", 1000, 1000,
                         {"openai": {"in": True, "out": 1.0}}) is None