"""Per-household daily AI usage ledger (the ``ai_usage_daily`` table).

One row per (household, day, purpose, provider, model); ``record()`` bumps
calls / prompt_tokens / completion_tokens on EVERY AI call — failures
included — so the budget gate and the usage view survive restarts (the
chat-metrics ring is in-process only). The day basis is the server-local
date (``date.today()``) everywhere: ``record()`` and ``today_tokens()``
must agree, or the gate would compare tokens metered on one day against a
budget read on another.

Invariants ``record()`` upholds (they are the point of this module):

1. It NEVER raises. Metering wraps the AI call it measures; a ledger
   failure must not break the call (or the request it serves) — every
   exception is caught and logged with ``logger.exception``.
2. It writes through its OWN session bound to ``db.engine``, never the
   request-scoped ``db.session`` — so a failed metering transaction can
   never poison the caller's transaction or roll back their work.
3. The upsert is atomic on both supported backends: dialect-aware
   ``ON CONFLICT DO UPDATE`` (``sqlalchemy.dialects.sqlite`` /
   ``...postgresql``; see tests/test_db_copy.py for the two targets), with
   a SELECT-then-UPDATE fallback for any other dialect.

``estimate_cost`` is a pure helper for the usage endpoint: prices are
``{provider: {"in": $/1M prompt tokens, "out": $/1M completion tokens}}``
and an unknown provider/price yields ``None`` — the UI shows tokens only,
never a fabricated $0.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert
from sqlalchemy.orm import Session

from ..extensions import db
from ..models import AiUsageDaily, gen_uuid, utcnow

_LOGGER = logging.getLogger("edibl.ai_usage")

_T = AiUsageDaily.__table__
# The ledger key: one row per (household, day, purpose, provider, model).
# `model` is part of the key and normalized to "" (never NULL) — a NULL
# would make the key distinct and let duplicate rows slip past the unique
# constraint.
_UQ_COLS = ("group_id", "day", "purpose", "provider", "model")


def _nonneg(value) -> int:
    """A count that is missing, non-numeric, or negative counts as 0."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def _ledger_values(gid, purpose, provider, model,
                   prompt_tokens, completion_tokens) -> dict:
    """One ``record()`` call as ledger-row values — the insert side of the
    upsert; the conflict side increments calls / prompt_tokens /
    completion_tokens instead of replacing them."""
    now = utcnow()
    return {
        "id": gen_uuid(),
        "group_id": gid,
        "day": date.today(),
        "purpose": purpose or "",
        "provider": provider or "",
        "model": model or "",
        "calls": 1,
        "prompt_tokens": _nonneg(prompt_tokens),
        "completion_tokens": _nonneg(completion_tokens),
        "created_at": now,
        "updated_at": now,
    }


def _conflict_upsert(insert_factory, values):
    """Atomic ``INSERT ... ON CONFLICT (key) DO UPDATE`` that increments the
    counters. ``insert_factory`` is the dialect-specific ``insert``
    (``sqlalchemy.dialects.sqlite`` / ``...postgresql``); both accept the
    same conflict target and ``excluded`` pseudo-table. ``updated_at`` is
    set explicitly: the ORM's ``onupdate`` does not fire inside a raw
    ON CONFLICT SET clause."""
    stmt = insert_factory(_T).values(**values)
    return stmt.on_conflict_do_update(
        index_elements=[_T.c.group_id, _T.c.day, _T.c.purpose,
                        _T.c.provider, _T.c.model],
        set_={
            _T.c.calls: _T.c.calls + stmt.excluded.calls,
            _T.c.prompt_tokens: _T.c.prompt_tokens + stmt.excluded.prompt_tokens,
            _T.c.completion_tokens: _T.c.completion_tokens + stmt.excluded.completion_tokens,
            _T.c.updated_at: utcnow(),
        },
    )


def _select_then_update(session, values) -> None:
    """Fallback upsert for dialects without ON CONFLICT: read-modify-write
    in the caller's transaction. Two concurrent meters of the same key can
    still race the insert (the loser's increment is logged by ``record``
    and lost) — acceptable on a backend Edibl does not ship; SQLite and
    PostgreSQL both take the atomic path above."""
    row = session.execute(
        select(AiUsageDaily).filter_by(**{k: values[k] for k in _UQ_COLS})
    ).scalar_one_or_none()
    if row is None:
        session.add(AiUsageDaily(**values))
        return
    row.calls += values["calls"]
    row.prompt_tokens += values["prompt_tokens"]
    row.completion_tokens += values["completion_tokens"]


def record(gid, purpose, provider, model, prompt_tokens=0, completion_tokens=0, ok=True):
    """Meter ONE AI call into today's ledger row for ``(gid, purpose,
    provider, model)``.

    Every call is counted, failures included: ``ok`` is accepted for
    call-site clarity, but the ledger deliberately has no success column —
    a failed call that reported tokens still consumed budget, so tokens
    are metered exactly as given (missing / negative / non-numeric counts
    as 0). ``gid`` of None is skipped with a warning: there is no household
    to meter against (the group_id FK would reject it anyway).

    Never raises — see the module docstring for why (own session, atomic
    upsert, swallow-and-log).
    """
    try:
        if not gid:
            _LOGGER.warning("ai_usage: no group id, skipping metering (purpose=%r)",
                            purpose)
            return
        values = _ledger_values(gid, purpose, provider, model,
                                prompt_tokens, completion_tokens)
        dialect = db.engine.dialect.name
        with Session(bind=db.engine) as session:  # OWN session — never db.session
            if dialect == "sqlite":
                session.execute(_conflict_upsert(_sqlite_insert, values))
            elif dialect == "postgresql":
                session.execute(_conflict_upsert(_pg_insert, values))
            else:
                _select_then_update(session, values)
            session.commit()
    except Exception:  # noqa: BLE001 - metering must never break the AI call
        _LOGGER.exception("ai_usage: failed to meter usage "
                          "(purpose=%r provider=%r model=%r)", purpose, provider, model)


def today_tokens(gid) -> int:
    """Tokens (prompt + completion) metered for ``gid`` TODAY — the number
    the job-enqueue budget gate compares against the daily budget. Same
    day basis as ``record()`` (server-local date), so the two always agree.
    """
    if not gid:
        return 0
    total = db.session.execute(
        select(func.coalesce(
            func.sum(_T.c.prompt_tokens + _T.c.completion_tokens), 0))
        .where(_T.c.group_id == gid, _T.c.day == date.today())
    ).scalar()
    return int(total or 0)


def usage_rows(gid, days=30):
    """Per-day usage for the last ``days`` days (today included), newest
    first — the data source for the usage endpoint. One entry per day
    (days without usage are zero-filled, so the window is complete):

        {"day": date, "calls": int, "prompt_tokens": int, "completion_tokens": int,
         "by_purpose": {
             "<purpose>": {
                 "calls": int, "prompt_tokens": int, "completion_tokens": int,
                 "rows": [{"provider": str, "model": str, "calls": int,
                           "prompt_tokens": int, "completion_tokens": int}, ...]}}}

    ``rows`` keeps the ledger's (provider, model) granularity so the
    endpoint can price per provider (prices are keyed by provider) and a
    purpose that spanned providers is costed correctly.
    """
    if not gid:
        return []
    start = date.today() - timedelta(days=days - 1)
    ledger = db.session.execute(
        select(AiUsageDaily)
        .where(AiUsageDaily.group_id == gid, AiUsageDaily.day >= start)
        .order_by(AiUsageDaily.day.desc())
    ).scalars().all()
    by_day: dict = {}
    for row in ledger:
        by_day.setdefault(row.day, []).append(row)
    out = []
    for i in range(days):
        day = date.today() - timedelta(days=i)
        rows = by_day.get(day, [])
        by_purpose: dict = {}
        for row in rows:
            slot = by_purpose.setdefault(row.purpose, {
                "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "rows": []})
            slot["calls"] += row.calls
            slot["prompt_tokens"] += row.prompt_tokens
            slot["completion_tokens"] += row.completion_tokens
            slot["rows"].append({
                "provider": row.provider, "model": row.model, "calls": row.calls,
                "prompt_tokens": row.prompt_tokens,
                "completion_tokens": row.completion_tokens})
        out.append({
            "day": day,
            "calls": sum(r.calls for r in rows),
            "prompt_tokens": sum(r.prompt_tokens for r in rows),
            "completion_tokens": sum(r.completion_tokens for r in rows),
            "by_purpose": by_purpose,
        })
    return out


def estimate_cost(provider, prompt_tokens, completion_tokens, prices):
    """USD cost of one usage figure at the configured price table.

    ``prices`` maps provider -> ``{"in": x, "out": y}`` where x / y are
    dollars per 1M prompt / completion tokens; the cost is
    ``(prompt*x + completion*y) / 1e6``. Returns ``None`` when the provider
    or its price is unknown (no entry, missing / non-numeric / negative
    rate) so callers show tokens only — never a fabricated $0. Missing or
    negative token counts count as 0 (the same rule ``record`` applies).
    """
    if not isinstance(prices, dict):
        return None
    entry = prices.get(provider)
    if not isinstance(entry, dict):
        return None
    rate_in, rate_out = entry.get("in"), entry.get("out")
    for rate in (rate_in, rate_out):
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0:
            return None
    p, c = _nonneg(prompt_tokens), _nonneg(completion_tokens)
    return (p * rate_in + c * rate_out) / 1_000_000


def _priced_total(rows, prices):
    """USD cost of a usage figure given its ledger rows (the provider/model
    granularity ``usage_rows`` keeps): the sum of the rows whose provider has
    a known price, or ``None`` when NO row is priced — never a fabricated $0,
    so the UI shows tokens only. ``prices`` is the household price table."""
    total, priced = 0.0, False
    for row in rows:
        cost = estimate_cost(row["provider"], row["prompt_tokens"],
                             row["completion_tokens"], prices)
        if cost is not None:
            total += cost
            priced = True
    return total if priced else None


def usage_report(gid, days=30, prices=None):
    """The usage endpoint's per-day view: ``usage_rows`` reshaped to the API
    wire format (camelCase keys, ISO ``YYYY-MM-DD`` day strings) with
    ``costUsd`` computed per row from the household price table —
    ``(tokens / 1M) * rate`` — and summed per purpose and per day. A
    purpose's or day's ``costUsd`` is the sum of its PRICED rows and
    ``None`` when nothing is priced (unknown provider / missing rate /
    empty table), so an unpriced household simply sees tokens. Days are
    ordered newest first and zero-filled across the window (as ``usage_rows``
    guarantees). ``prices`` is passed in (not read from settings) to keep
    this module free of a settings dependency, mirroring ``estimate_cost``."""
    if not isinstance(prices, dict):
        prices = {}
    out = []
    for entry in usage_rows(gid, days):
        by_purpose = {}
        day_cost = None
        for purpose, slot in sorted(entry["by_purpose"].items()):
            cost = _priced_total(slot["rows"], prices)
            by_purpose[purpose] = {
                "calls": slot["calls"],
                "tokens": slot["prompt_tokens"] + slot["completion_tokens"],
                "costUsd": cost,
            }
            if cost is not None:
                day_cost = (day_cost or 0.0) + cost
        out.append({
            "day": entry["day"].isoformat(),
            "calls": entry["calls"],
            "promptTokens": entry["prompt_tokens"],
            "completionTokens": entry["completion_tokens"],
            "tokens": entry["prompt_tokens"] + entry["completion_tokens"],
            "costUsd": day_cost,
            "byPurpose": by_purpose,
        })
    return out