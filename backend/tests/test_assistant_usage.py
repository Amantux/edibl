"""GET /api/v1/assistant/usage — per-day AI token usage for the authenticated
household, priced from its token price table.

Covers the card's acceptance criteria: per-day/per-purpose totals (seeded via
ai_usage.record); costUsd computed when prices are set; costUsd null with
tokens present when the price table is empty; 401 unauthenticated; group
scoping (household B never sees household A's usage); ?days clamped to
1..365; budgetTokens and the price table echoed back."""
from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import AiUsageDaily
from app.services import ai_usage
from app.services.settings import set_ai_budget, set_ai_prices

PRICES = {"openai": {"in": 0.15, "out": 0.60}}


def _ledger_row(gid, day, purpose, provider, calls, prompt, completion):
    """A ledger row for a day `record()` cannot reach (it always meters
    today) — the same direct-insert pattern tests/test_ai_usage.py uses for
    past days."""
    db.session.add(AiUsageDaily(
        id=f"{gid}-{day}-{purpose}-{provider}", group_id=gid, day=day,
        purpose=purpose, provider=provider, model="m",
        calls=calls, prompt_tokens=prompt, completion_tokens=completion))
    db.session.commit()


def test_usage_totals_per_day_and_purpose(auth_client, gid, app):
    with app.app_context():
        ai_usage.record(gid, "chat", "openai", "m1", 100, 50)
        ai_usage.record(gid, "chat", "openai", "m1", 100, 50)   # same key → same row
        ai_usage.record(gid, "enrich", "openai", "m2", 30, 20)
        _ledger_row(gid, date.today() - timedelta(days=1), "chat", "openai", 7, 10, 5)
    body = auth_client.get("/api/v1/assistant/usage").get_json()
    days = body["days"]
    assert len(days) == 30                        # default window, zero-filled
    today, yesterday = days[0], days[1]
    assert today["day"] == date.today().isoformat()
    assert (today["calls"], today["promptTokens"], today["completionTokens"],
            today["tokens"]) == (3, 230, 120, 350)
    assert set(today["byPurpose"]) == {"chat", "enrich"}
    assert today["byPurpose"]["chat"] == {"calls": 2, "tokens": 300, "costUsd": None}
    assert today["byPurpose"]["enrich"] == {"calls": 1, "tokens": 50, "costUsd": None}
    assert yesterday["day"] == (date.today() - timedelta(days=1)).isoformat()
    assert (yesterday["calls"], yesterday["tokens"]) == (7, 15)
    # day-descending, zero-filled to the end of the window
    assert [d["day"] for d in days] == sorted((d["day"] for d in days), reverse=True)
    assert days[-1]["day"] == (date.today() - timedelta(days=29)).isoformat()
    assert days[-1]["calls"] == 0 and days[-1]["byPurpose"] == {}


def test_usage_costs_computed_from_price_table(auth_client, gid, app):
    with app.app_context():
        ai_usage.record(gid, "chat", "openai", "m", 1_000_000, 0)        # $0.15
        ai_usage.record(gid, "chat", "openai", "m2", 0, 1_000_000)       # +$0.60
        ai_usage.record(gid, "enrich", "mistral", "m", 500_000, 500_000)  # unknown
        set_ai_prices(gid, PRICES)
        set_ai_budget(gid, 5000)
    body = auth_client.get("/api/v1/assistant/usage").get_json()
    assert body["prices"] == PRICES
    assert body["budgetTokens"] == 5000
    today = body["days"][0]
    # A purpose's costUsd sums its priced rows; the day sums its priced purposes.
    assert today["byPurpose"]["chat"]["costUsd"] == pytest.approx(0.75)
    assert today["byPurpose"]["enrich"]["costUsd"] is None    # unknown provider
    assert today["costUsd"] == pytest.approx(0.75)


def test_usage_without_prices_shows_tokens_only(auth_client, gid, app):
    with app.app_context():
        ai_usage.record(gid, "chat", "openai", "m", 100, 50)
    body = auth_client.get("/api/v1/assistant/usage").get_json()
    assert body["prices"] == {} and body["budgetTokens"] is None
    today = body["days"][0]
    assert today["tokens"] == 150 and today["costUsd"] is None
    assert today["byPurpose"]["chat"] == {"calls": 1, "tokens": 150, "costUsd": None}


def test_usage_requires_auth(client):
    assert client.get("/api/v1/assistant/usage").status_code == 401


def test_usage_is_group_scoped(auth_client, second_client, gid, app):
    with app.app_context():
        ai_usage.record(gid, "chat", "openai", "m", 100, 50)
    # Household B sees none of household A's usage...
    body = second_client.get("/api/v1/assistant/usage").get_json()
    assert sum(d["calls"] for d in body["days"]) == 0
    assert all(d["costUsd"] is None for d in body["days"])
    # ...while household A still sees its own.
    assert auth_client.get("/api/v1/assistant/usage").get_json()["days"][0]["calls"] == 1


def test_usage_days_clamped(auth_client):
    assert len(auth_client.get("/api/v1/assistant/usage?days=0").get_json()["days"]) == 1
    assert len(auth_client.get("/api/v1/assistant/usage?days=999").get_json()["days"]) == 365
    assert len(auth_client.get("/api/v1/assistant/usage").get_json()["days"]) == 30