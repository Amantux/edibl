"""Background job queue — DB-backed, worker-polled, safe across gunicorn workers.

Ported from the sibling HomeHoard app. A job is a row in ``jobs`` (kind, status,
total/done progress, result/error). The worker poller (``worker.py``) claims pending
jobs with an atomic compare-and-swap, so the two gunicorn workers never run the same
job. A handler updates progress and returns a JSON-serializable result summary; a
killed worker leaves a stale ``running`` row that ``reap_stale`` requeues.

Edibl stores result/params as JSON columns (dicts), so no manual serialization.
"""
from __future__ import annotations

import logging

from sqlalchemy.exc import IntegrityError

from ..extensions import db, read_again
from .metrics import Timer
from .url_guard import GuardRejected
from ..models import Job, utcnow

_LOGGER = logging.getLogger("edibl.jobs")

# Jobs left "running" longer than this (a worker died mid-run) are requeued.
STALE_AFTER_S = 20 * 60

_HANDLERS: dict[str, callable] = {}


_GENERIC_JOB_ERROR = ("The job failed unexpectedly. Try running it again; "
                      "if it keeps failing, check the server log.")


class JobError(RuntimeError):
    """A handler failure that should mark the job errored with this message."""


def register(kind: str):
    def deco(fn):
        _HANDLERS[kind] = fn
        return fn
    return deco


def guarded_job_cfg(gid: str, kind: str, opts: dict) -> dict:
    """The LLM config for an AI job (assistant.job_cfg), with its base URL
    checked up front.

    A URL-guard refusal becomes a JobError carrying the guard's curated reason,
    so the user sees *why* the job failed whatever run_job does with other
    exceptions (job.error is shown in the UI). Checking once here also stops a
    refused base URL from being swallowed per item by the best-effort
    completion helpers, which would end the job "done" with nothing done.
    """
    from .assistant import _assert_base_url_ok, job_cfg
    try:
        cfg = job_cfg(gid, kind, opts)
        _assert_base_url_ok(cfg)
    except GuardRejected as exc:
        raise JobError(exc.reason) from exc
    return cfg


def known_kinds() -> tuple[str, ...]:
    return tuple(_HANDLERS)


def _active_job(gid: str, kind: str) -> Job | None:
    return (db.session.query(Job)
            .filter(Job.group_id == gid, Job.kind == kind,
                    Job.status.in_(("pending", "running")))
            .first())


def _assert_ai_budget(gid: str) -> None:
    """Refuse NEW jobs once this household's metered tokens today have reached
    its daily AI budget (``ai_budget`` setting; unset — or corrupt/negative —
    reads as no budget, so the gate can never be poisoned by hand-edited data).

    The gate is a pause, not a quota: it reads without locking, so two
    concurrent enqueues may both pass before either job runs, and jobs already
    in the queue keep running to completion. Chat never goes through the job
    queue, so it is structurally unaffected either way.
    """
    from .ai_usage import today_tokens
    from .settings import get_ai_budget

    budget = get_ai_budget(gid)
    if budget is not None and today_tokens(gid) >= budget:
        raise JobError("daily AI budget reached")


def enqueue(kind: str, gid: str, params: dict | None = None) -> Job:
    """Create a pending job, or return the group's existing active job of this kind.

    One active job per group+kind is enforced by a partial unique index, so two
    concurrent enqueues can't both create one — the loser's INSERT hits the
    constraint and we return the winner instead of racing two jobs.

    Gated on the household's daily AI token budget (see ``_assert_ai_budget``):
    every registered kind is LLM-driven, so the gate covers them all uniformly;
    it lives here — not in the API layer — so internal enqueuers are covered
    too. The gate is advisory (a pause, not a quota): no locking.
    """
    if kind not in _HANDLERS:
        raise JobError(f"unknown job kind '{kind}'")
    _assert_ai_budget(gid)
    existing = _active_job(gid, kind)
    if existing:
        return existing
    job = Job(kind=kind, group_id=gid, status="pending", params=params or {})
    db.session.add(job)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return _active_job(gid, kind)
    return job


def claim_one() -> Job | None:
    """Atomically claim the oldest pending job. Returns it, or None if none pending /
    another worker won the compare-and-swap race."""
    row = (db.session.query(Job.id).filter(Job.status == "pending")
           .order_by(Job.created_at.asc()).first())
    if not row:
        return None
    updated = (db.session.query(Job)
               .filter(Job.id == row[0], Job.status == "pending")
               .update({"status": "running", "started_at": utcnow()}))
    db.session.commit()
    return db.session.get(Job, row[0]) if updated == 1 else None


def run_job(job: Job) -> None:
    """Execute a claimed job's handler; record result or error. Never raises."""
    # A successful job used to be completely silent and no duration was kept
    # anywhere, so "the nightly job is slow" was unanswerable.
    with Timer("job", name=job.kind, id=job.id) as timer:
        handler = _HANDLERS.get(job.kind)
        try:
            if handler is None:
                raise JobError(f"no handler for kind '{job.kind}'")
            job.result = handler(job) or {}
            job.status = "done"
            job.error = ""
        except Exception as exc:  # noqa: BLE001 - any failure marks the job errored
            db.session.rollback()
            _LOGGER.exception("job %s (%s) failed", job.id, job.kind)
            timer.set(ok=False)
            job = db.session.get(Job, job.id)  # reattach after rollback
            if job:
                job.status = "error"
                # job.error is served by /jobs and shown in the UI: only a typed
                # JobError carries a curated message. Anything else (a DB/driver
                # error can echo the DSN) gets a fixed one; the real exception is
                # in the log above.
                job.error = (str(exc)[:500] if isinstance(exc, JobError)
                             else _GENERIC_JOB_ERROR)
        db.session.commit()


def reap_stale() -> int:
    """Return jobs stuck 'running' past the stale window to 'pending' (worker died)."""
    from datetime import timedelta
    cutoff = utcnow() - timedelta(seconds=STALE_AFTER_S)
    n = (db.session.query(Job)
         .filter(Job.status == "running", Job.started_at < cutoff)
         .update({"status": "pending", "started_at": None}))
    db.session.commit()
    return n


def bump(job: Job, done: int | None = None, total: int | None = None) -> None:
    """Persist incremental progress. Also HEARTBEATS started_at — the poller is
    blocked in run_job for the job's duration and can't reap itself, so a long-but-
    live job keeps refreshing its stale clock; reap_stale fires only when heartbeats
    stop (worker died)."""
    if total is not None:
        job.total = total
    if done is not None:
        job.done = done
    job.started_at = utcnow()
    db.session.commit()


# --- handlers --------------------------------------------------------------
_ENRICH_MAX = 200


_NUTRITION_MAX = 50


def _backfill_from_barcode(gid) -> tuple[int, int]:
    """Top up nutrition AND label allergens for barcode-bearing products that are
    missing either, via the same Open Food Facts lookup a scan uses. Returns
    (nutrition_filled, allergens_filled). Best-effort + self-gating (returns zeros
    when EDIBL_BARCODE_LOOKUP is off, since lookup_barcode yields None); bounded
    per run.

    ONE lookup per product serves both fields. A second pass with its own loop
    would double Edibl's traffic to a free, community-run service to fetch a
    response it already had in hand a moment earlier.
    """
    from flask import current_app
    from .allergens import SCREEN_ATTEMPTED, apply_to_product
    from .barcode import lookup_barcode
    from ..models import Product

    # Only run when lookups are actually enabled — otherwise every product would be
    # "attempted" with no chance of a hit and get sentinel-marked as checked (below),
    # so they'd never be retried once the user turns lookups on.
    if not current_app.config.get("BARCODE_LOOKUP"):
        return 0, 0

    rows = (db.session.query(Product)
            .filter(Product.group_id == gid, Product.barcode != "",
                    db.or_(Product.nutrition.is_(None),
                           Product.allergen_source == ""))
            .order_by(Product.created_at.asc()).limit(_NUTRITION_MAX).all())
    filled = screened = 0
    for pid, code in [(p.id, p.barcode) for p in rows]:
        try:
            hit = lookup_barcode(code)
        except Exception:  # noqa: BLE001 — a transient lookup error: leave NULL, retry next run
            continue
        # It took seconds, and somebody may have saved a label meanwhile.
        p = read_again(Product, pid)
        if p is None or p.barcode != code:      # deleted, or another pack's by now
            db.session.commit()
            continue
        nutrition = (hit or {}).get("nutrition")
        if isinstance(nutrition, dict) and nutrition:
            p.nutrition = nutrition
            filled += 1
        elif p.nutrition is None:
            # Looked up cleanly but OFF has no nutrition for this barcode → sentinel {}
            # (serializes back to null, but is non-NULL so it drops out of this query
            # instead of being re-fetched — and re-hammering OFF — on every run).
            p.nutrition = {}
        if apply_to_product(p, (hit or {}).get("allergens")):
            screened += 1
        elif not p.allergen_source:
            # The same "already attempted" marker, but it must NOT be stored as an
            # empty verdict record the way nutrition uses `{}`: an allergen record
            # that exists and says nothing renders as a screened product with no
            # allergens found, which is a false clearance. So the marker goes on
            # `allergen_source` and `label_allergens` stays NULL — `stored_allergens`
            # still reports this product as never screened, which is the truth.
            p.allergen_source = SCREEN_ATTEMPTED
        db.session.commit()
    return filled, screened


@register("enrich")
def _enrich_job(job: Job) -> dict:
    """Describe products missing a search_text (up to _ENRICH_MAX per run), via
    Ollama web search, and top up missing nutrition from barcodes. Commits per item
    so progress + partial results survive."""
    from . import enrich
    from ..api.products import _apply_description, _describe_fields  # local: api↔services
    from ..models import Product

    gid = job.group_id
    # Barcode backfill first — it's OFF-gated, independent of web-search enrichment,
    # so it runs (and reports) even when web search isn't configured.
    nutrition_filled, allergens_screened = _backfill_from_barcode(gid)

    if not enrich.enabled():
        if nutrition_filled or allergens_screened:
            return {"described": 0, "scanned": 0, "remaining": 0,
                    "nutritionFilled": nutrition_filled,
                    "allergensScreened": allergens_screened}
        raise JobError("Web search isn't configured (set an Ollama search key).")
    # Per-run override > the stored "Enrichment" async preference > chat provider.
    cfg = guarded_job_cfg(gid, "enrich", job.params or {})

    def missing_q():
        return (db.session.query(Product)
                .filter(Product.group_id == gid,
                        db.or_(Product.search_text.is_(None), Product.search_text == "")))

    products = missing_q().order_by(Product.created_at.asc()).limit(_ENRICH_MAX).all()
    bump(job, done=0, total=len(products))
    described = 0
    for i, p in enumerate(products, 1):
        try:
            result = enrich.describe(_describe_fields(p), cfg=cfg)
        except GuardRejected as exc:
            raise JobError(exc.reason) from exc
        if result:
            _apply_description(p, result)
            described += 1
        bump(job, done=i)
    return {"described": described, "scanned": len(products),
            "remaining": missing_q().count(), "nutritionFilled": nutrition_filled,
            "allergensScreened": allergens_screened}


@register("categorize")
def _categorize_job(job: Job) -> dict:
    from .tooling import run_categorize
    return run_categorize(job)


@register("cluster")
def _cluster_job(job: Job) -> dict:
    from .tooling import run_cluster
    return run_cluster(job)


@register("reprocess")
def _reprocess_job(job: Job) -> dict:
    """Normalize existing inventory to the current ingestion logic (re-classify
    stuck 'other' items, assign families, recompute estimated expiries)."""
    from .reprocess import run_reprocess
    return run_reprocess(job)


@register("chore")
def _chore_job(job: Job) -> dict:
    """The nightly unattended chore: categorize, then enrich.

    An enrich failure — most often "web search isn't configured" — is recorded
    as a skip inside the result, not an error: the optional half must not kill
    the run (and its notification) over the half that worked. On success, push
    the one-line summary under its own notification id so it never clobbers the
    expiry/restock alert."""
    from .ha import push_notification
    from .tooling import run_categorize

    categorize = run_categorize(job)
    try:
        enrich = _enrich_job(job)
    except JobError as exc:
        enrich = {"skipped": str(exc)}
    push_notification(
        job.group_id,
        message=(f"Categorized {categorize.get('applied', 0)}, "
                 f"queued {categorize.get('queued', 0)} for review, "
                 f"described {enrich.get('described', 0)}."),
        notification_id="edibl_chores")
    return {"categorize": categorize, "enrich": enrich}


# --- daily chore tick (the scheduler; there is no other timer in the app) ----
CHORE_INTERVAL_S = 24 * 60 * 60


def _chore_due(gid: str) -> bool:
    """True when the household is due: never ran, or the last enqueue was 24h+
    ago. An unparsable timestamp also counts as due — a hand-edited row must
    not strand the household."""
    from datetime import datetime, timedelta, timezone

    from .settings import get_auto_chore_last

    raw = get_auto_chore_last(gid)
    if not raw:
        return True
    try:
        last = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return utcnow() - last >= timedelta(seconds=CHORE_INTERVAL_S)


def _chore_has_work(gid: str) -> bool:
    """True when any product needs a categorize or enrich pass — the same
    predicates the handlers process (run_categorize's 'other'/blank category,
    _enrich_job's missing search_text, its barcode nutrition backfill) — so an
    idle household never gets a job enqueued."""
    from ..models import Product

    return (db.session.query(Product.id)
            .filter(Product.group_id == gid,
                    db.or_(Product.category.is_(None),
                           Product.category == "",
                           Product.category == "other",
                           Product.search_text.is_(None),
                           Product.search_text == "",
                           db.and_(Product.barcode != "",
                                   Product.nutrition.is_(None))))
            .first()) is not None


def _chore_tick_group(gid: str) -> None:
    from .settings import set_auto_chore_last

    if not _chore_due(gid) or not _chore_has_work(gid):
        return
    stamped = utcnow().isoformat()
    try:
        enqueue("chore", gid)
    except JobError as exc:
        if str(exc) != "daily AI budget reached":
            raise
        # The budget pauses chores like every other job. Stamp the 24h cooldown
        # anyway — the tick runs every poll, and a skip must not retry-spam —
        # and record it as a done job so the household's history shows why the
        # chore didn't run. No notification on a skip.
        _LOGGER.info("chore skipped for group %s: %s", gid, exc)
        set_auto_chore_last(gid, stamped)
        db.session.add(Job(kind="chore", group_id=gid, status="done",
                           result={"skipped": "daily AI budget reached"}))
        db.session.commit()
        return
    # Stamp at ENQUEUE, not completion: the once-per-day gate is then restart-
    # safe, and a chore that errors mid-run cannot retry-loop every poll.
    set_auto_chore_last(gid, stamped)


def chore_tick() -> None:
    """Enqueue at most one chore job per opted-in household per day. Called from
    the worker poller on every pass (worker.py); the 24h gate in ``auto_chore_last``
    makes repeat passes no-ops. Per-group failures are logged and skipped so one
    bad household can never break the poller."""
    from ..models import Setting
    from .settings import AUTO_CHORE_KEY

    try:
        gids = [row[0] for row in
                db.session.query(Setting.group_id)
                .filter(Setting.key == AUTO_CHORE_KEY,
                        Setting.value == "true").all()]
    except Exception:  # noqa: BLE001 — the poller must never die on the tick
        _LOGGER.exception("chore_tick: cannot list opted-in households")
        return
    for gid in gids:
        try:
            _chore_tick_group(gid)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("chore_tick: group %s failed", gid)
