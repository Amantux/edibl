"""The AI token ledger: failure-isolated daily upserts (services/ai_usage.py).

Covers the card's acceptance criteria — repeated records increment ONE row
and the row count stays bounded across many keys/purposes; today_tokens;
cost None vs computed; failure isolation (a raising upsert never escapes
record); restart survival (rows visible from a fresh app on the same DB
file); retention (record() purges rows older than ai_usage_keep_days —
default 365, blank/'0' keeps forever — and the settings API round-trips the
field); the usage API's CSV/JSON parity (one shared read, ?format=csv) and
the instance-admin-gated DELETE that erases the whole ledger. The Postgres
branch of the upsert is compile-checked here (no live server in this suite —
the same posture as tests/test_db_copy.py).
"""
import csv
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import AiUsageDaily, Group, Setting, User
from app.services import ai_usage
from app.services.ai_usage import estimate_cost, record, today_tokens, usage_rows
from app.services.settings import (
    AI_USAGE_KEEP_DAYS_KEY,
    get_ai_usage_keep_days,
    set_ai_usage_keep_days,
)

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


# --- retention: record() purges rows older than ai_usage_keep_days ---------- #

def _seed_row(gid, days_ago, row_id, model="m"):
    """A ledger row for a past day — record() only meters today, so retention
    tests seed the past directly (the pattern test_assistant_usage.py uses).
    ``model`` varies the unique key when a test seeds two rows on one day."""
    db.session.add(AiUsageDaily(
        id=row_id, group_id=gid,
        day=date.today() - timedelta(days=days_ago),
        purpose="chat", provider="openai", model=model,
        calls=1, prompt_tokens=10, completion_tokens=5))
    db.session.commit()


def _rows_on(gid, days_ago):
    return db.session.execute(
        select(AiUsageDaily).filter_by(
            group_id=gid, day=date.today() - timedelta(days=days_ago))
    ).scalars().all()


def _stored_keep(gid):
    row = db.session.query(Setting).filter_by(
        group_id=gid, key=AI_USAGE_KEEP_DAYS_KEY).first()
    return row.value if row is not None else None


def _store_raw_keep(gid, value):
    """Write a stored value the setter could never produce (a hand-edited
    row): the setter normalises blank to '0', so '' only arises here."""
    row = db.session.query(Setting).filter_by(
        group_id=gid, key=AI_USAGE_KEEP_DAYS_KEY).first()
    if row is None:
        db.session.add(Setting(group_id=gid, key=AI_USAGE_KEEP_DAYS_KEY,
                               value=value))
    else:
        row.value = value
    db.session.commit()


def test_record_purges_rows_older_than_default_keep(app, house):
    with app.app_context():
        _seed_row(house, 400, "ancient")
        _seed_row(house, 10, "recent")
        record(house, "chat", "openai", "m", 1, 1)   # ONE record(), default 365
        assert _rows_on(house, 400) == []            # 400 days old: purged
        assert len(_rows_on(house, 10)) == 1         # 10 days old: kept
        assert len(_rows()) == 2                     # recent + today's upsert


def test_purge_is_group_scoped(app, house):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.commit()
        _seed_row(other.id, 400, "other-ancient")
        record(house, "chat", "openai", "m", 1, 1)   # house metering, default keep
        assert len(_rows_on(other.id, 400)) == 1     # other household untouched


def test_record_keeps_old_rows_when_keep_is_blank_or_zero(app, house):
    with app.app_context():
        _store_raw_keep(house, "")                   # stored empty string
        _seed_row(house, 400, "ancient-blank")
        record(house, "chat", "openai", "m", 1, 1)
        assert len(_rows_on(house, 400)) == 1        # keep forever: nothing purged
        set_ai_usage_keep_days(house, 0)             # the setter stores '0'
        assert _stored_keep(house) == "0"
        _seed_row(house, 400, "ancient-zero", model="m2")   # distinct unique key
        record(house, "chat", "openai", "m", 1, 1)
        assert len(_rows_on(house, 400)) == 2        # '0' keeps forever too


def test_ten_day_old_row_survives_blank_and_zero_keep(app, house):
    with app.app_context():
        _store_raw_keep(house, "")
        _seed_row(house, 10, "ten-blank")
        record(house, "chat", "openai", "m", 1, 1)
        assert len(_rows_on(house, 10)) == 1
        set_ai_usage_keep_days(house, 0)
        record(house, "chat", "openai", "m", 1, 1)
        assert len(_rows_on(house, 10)) == 1         # survives either way


def test_row_exactly_keep_days_old_is_kept(app, house):
    with app.app_context():
        set_ai_usage_keep_days(house, 10)
        _seed_row(house, 10, "edge")
        _seed_row(house, 11, "past-edge")
        record(house, "chat", "openai", "m", 1, 1)
        assert len(_rows_on(house, 10)) == 1         # exactly keep days old: kept
        assert _rows_on(house, 11) == []             # one day past the line: purged


def test_keep_days_getter_parses_stored_values(app, house):
    with app.app_context():
        assert get_ai_usage_keep_days(house) == 365   # missing row -> default
        for stored, want in (("", 0), ("0", 0), ("30", 30), (" 45 ", 45),
                             ("abc", 365), ("-5", 365), ("30.5", 365)):
            _store_raw_keep(house, stored)
            assert get_ai_usage_keep_days(house) == want, stored


def test_keep_days_setter_canonicalizes_and_rejects(app, house):
    with app.app_context():
        assert set_ai_usage_keep_days(house, "") == 0
        assert _stored_keep(house) == "0"            # canonical int as a string
        assert set_ai_usage_keep_days(house, None) == 0
        assert set_ai_usage_keep_days(house, " 45 ") == 45
        assert _stored_keep(house) == "45"
        assert set_ai_usage_keep_days(house, 30) == 30
        assert _stored_keep(house) == "30"
        for bad in (-1, "abc", "30.5", 1.5, True, [], {}):
            with pytest.raises(ValueError):
                set_ai_usage_keep_days(house, bad)
        assert _stored_keep(house) == "30"           # a rejected value never lands


# --- settings API: aiUsageKeepDays ------------------------------------------- #

def test_settings_roundtrip_keep_days(auth_client):
    # The default until it is ever set.
    assert auth_client.get(
        "/api/v1/assistant/settings").get_json()["aiUsageKeepDays"] == 365
    body = auth_client.put("/api/v1/assistant/settings",
                           json={"aiUsageKeepDays": 30}).get_json()
    assert body["aiUsageKeepDays"] == 30
    assert auth_client.get(
        "/api/v1/assistant/settings").get_json()["aiUsageKeepDays"] == 30
    # Blank clears to keep-forever (0), and the PUT response says so.
    body = auth_client.put("/api/v1/assistant/settings",
                           json={"aiUsageKeepDays": ""}).get_json()
    assert body["aiUsageKeepDays"] == 0
    assert auth_client.get(
        "/api/v1/assistant/settings").get_json()["aiUsageKeepDays"] == 0


def test_settings_reject_bad_keep_days(auth_client):
    before = auth_client.get("/api/v1/assistant/settings").get_json()
    assert before["aiUsageKeepDays"] == 365
    for bad in (-1, "abc", 1.5, True, []):
        r = auth_client.put("/api/v1/assistant/settings",
                            json={"aiUsageKeepDays": bad})
        assert r.status_code == 422, bad
    after = auth_client.get("/api/v1/assistant/settings").get_json()
    assert after["aiUsageKeepDays"] == 365           # nothing was stored
    # A rejected retention leaves the provider fields in the SAME body unsaved.
    auth_client.put("/api/v1/assistant/settings",
                    json={"provider": "ollama", "aiUsageKeepDays": -5})
    g = auth_client.get("/api/v1/assistant/settings").get_json()
    assert g["aiUsageKeepDays"] == 365
    assert g["provider"] == before["provider"]


# --- usage API: CSV export (one shared read) + instance-admin erase ---------- #

def _register(app, client, email):
    """Register + log in through the API and pin the session token on the
    client — the pattern tests/test_security.py uses; the FIRST registration
    owns the primary (instance-admin) group."""
    client.post("/api/v1/users/register",
                json={"email": email, "password": "password", "name": email})
    tok = client.post("/api/v1/users/login",
                      json={"email": email, "password": "password"}).get_json()["token"]
    client.environ_base["HTTP_AUTHORIZATION"] = tok


def _read_only_key(app):
    """A read-only API key bound to the default user — which JOINS the
    earliest-created group, so on a fresh app it is the instance admin
    (mirrors tests/test_key_access.py's _key). Call it BEFORE any household
    registers, or the primary group is someone else's."""
    from app.auth import _default_user
    from app.models import ApiToken, generate_raw_token, hash_token
    raw = generate_raw_token()
    with app.app_context():
        u = _default_user()
        db.session.add(ApiToken(name="k-read-usage", scope="full", access="read",
                                token_hash=hash_token(raw), hint=raw[:9],
                                user_id=u.id, group_id=u.group_id))
        db.session.commit()
    return raw


def test_usage_csv_and_json_parity(app, auth_client, gid):
    """The CSV export is a reshape of the SAME usage_rows read the JSON
    serves: identical figures in the endpoint's order, the tokens column
    summing to the JSON's per-day tokens, no totals row — plus the
    content type and attachment filename."""
    with app.app_context():
        record(gid, "chat", "openai", "m1", 100, 50)
        record(gid, "chat", "openai", "m1", 20, 5)       # same key → one row
        record(gid, "chat", "anthropic", "m9", 4, 1)     # 2nd provider, same purpose
        record(gid, "enrich", "anthropic", "m2", 10, 5)
        _seed_row(gid, 1, "yesterday")                   # a past day: 10+5 = 15
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).isoformat()

    j = auth_client.get("/api/v1/assistant/usage").get_json()
    r = auth_client.get("/api/v1/assistant/usage?format=csv")

    # content type + attachment filename, exactly like data.py's stock CSV
    assert r.mimetype == "text/csv"
    assert "attachment" in r.headers["Content-Disposition"]
    assert "filename=edibl-ai-usage.csv" in r.headers["Content-Disposition"]

    lines = r.get_data(as_text=True).splitlines()
    assert lines[0] == "day,purpose,provider,model,tokens"
    table = list(csv.reader(lines[1:]))

    # per-row equality, in the endpoint's order: days newest first, purposes
    # sorted, (provider, model) sorted within a purpose
    assert table == [
        [today, "chat", "anthropic", "m9", "5"],
        [today, "chat", "openai", "m1", "175"],
        [today, "enrich", "anthropic", "m2", "15"],
        [yesterday, "chat", "openai", "m", "15"],
    ]
    # one row per ledger key with usage — zero-filled days add nothing, and
    # there is no extra totals row
    assert len(table) == 4

    # JSON parity: the CSV tokens column sums to the JSON's per-day tokens...
    csv_sum = sum(int(row[4]) for row in table)
    assert csv_sum == sum(d["tokens"] for d in j["days"]) == 210
    # ...and every (day, purpose) group matches the JSON's byPurpose figure.
    grouped = {}
    for day, purpose, _provider, _model, tokens in table:
        grouped[(day, purpose)] = grouped.get((day, purpose), 0) + int(tokens)
    json_groups = {(d["day"], p): slot["tokens"]
                   for d in j["days"] for p, slot in d["byPurpose"].items()}
    assert grouped == json_groups


def test_erase_usage_instance_admin_wipes_every_household(app):
    """DELETE /assistant/usage is the whole-instance eraser (the backup.db
    scope): a later household's owner is refused with the rows intact, while
    the first-registered owner erases EVERY row and gets the count back."""
    admin, other = app.test_client(), app.test_client()
    _register(app, admin, "admin@x.com")   # first registration → primary group
    _register(app, other, "other@x.com")   # a later, separate household
    with app.app_context():
        admin_gid = db.session.query(User).filter_by(
            email="admin@x.com").first().group_id
        other_gid = db.session.query(User).filter_by(
            email="other@x.com").first().group_id
        record(admin_gid, "chat", "openai", "m", 100, 50)
        record(other_gid, "chat", "openai", "m", 7, 3)
        assert db.session.query(AiUsageDaily).count() == 2

    # The later household owner cannot erase the instance's ledger...
    assert other.delete("/api/v1/assistant/usage").status_code == 403
    with app.app_context():
        assert db.session.query(AiUsageDaily).count() == 2   # rows intact

    # ...only the instance admin can, and the WHOLE table goes.
    r = admin.delete("/api/v1/assistant/usage")
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "deleted": 2}
    with app.app_context():
        assert db.session.query(AiUsageDaily).count() == 0


def test_erase_usage_read_only_key_blocked(app, client):
    """The instance-admin decorator's read-only choke point: a read-only key
    of the instance admin's OWN household still cannot erase the ledger
    (mirrors test_read_only_key_blocks_instance_admin_write on the migrate
    endpoint)."""
    raw = _read_only_key(app)   # default user joins/mints the FIRST group
    with app.app_context():
        from app.auth import _default_user
        gid = _default_user().group_id
        record(gid, "chat", "openai", "m", 10, 5)
        assert db.session.query(AiUsageDaily).count() == 1
    r = client.delete("/api/v1/assistant/usage",
                      headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403
    with app.app_context():
        assert db.session.query(AiUsageDaily).count() == 1   # rows intact


def test_usage_get_stays_200_for_any_authenticated_key(app, auth_client,
                                                       second_client, gid):
    """The GET is NOT gated more tightly than today (@login_required): the
    first household, a later household, and a read-only key all get 200 —
    JSON by default, the CSV too (a safe method the read-only class allows)."""
    with app.app_context():
        record(gid, "chat", "openai", "m", 100, 50)
    r = auth_client.get("/api/v1/assistant/usage")
    assert r.status_code == 200 and "days" in r.get_json()
    r = second_client.get("/api/v1/assistant/usage")
    assert r.status_code == 200 and "days" in r.get_json()

    raw = _read_only_key(app)
    key_client = app.test_client()
    r = key_client.get("/api/v1/assistant/usage",
                       headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200 and "days" in r.get_json()
    r = key_client.get("/api/v1/assistant/usage?format=csv",
                       headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200 and r.mimetype == "text/csv"