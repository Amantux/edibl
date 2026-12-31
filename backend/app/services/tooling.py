"""AI tooling jobs (ported from HomeHoard): auto-categorize products (assign a
category) and propose family groupings.

Confidence-gated: a high-confidence category within the known CATEGORIES is applied
automatically; anything else (new/unknown category, low confidence, any cluster
grouping) lands in the review queue (``AiSuggestion``, status ``pending``). Review
decisions (accepted/rejected) feed back as few-shot in-context-learning examples to
later runs.
"""
from __future__ import annotations

import json
import logging

from flask import current_app

from ..extensions import db
from ..models import AiSuggestion, CATEGORIES, Product, utcnow
from . import assistant

_LOGGER = logging.getLogger("edibl.tooling")
_CATEGORIZE_MAX = 200
_CLUSTER_ITEMS_MAX = 300


def _threshold() -> float:
    return float(current_app.config.get("AI_CONFIDENCE_THRESHOLD", 0.8))


def _confidence(value) -> float:
    try:
        c = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, c))


def _job_cfg_or_raise(gid, kind, opts):
    """Config for an organize job, honouring per-run opts > the stored "Background"
    async preference > the chat provider (see assistant.job_cfg)."""
    from .jobs import JobError, guarded_job_cfg
    cfg = guarded_job_cfg(gid, kind, opts)
    if cfg["provider"] not in assistant._PROVIDERS:
        raise JobError("No LLM provider configured (set one in Settings).")
    return cfg


def _complete_obj(cfg, system, user, purpose) -> dict:
    """One completion → parsed JSON object, or {} on a model failure. A guard
    refusal (a refused redirect hop, a withheld key) is not one: every item would
    hit it, so it fails the job with its reason. ``purpose`` labels the call in
    the household's usage ledger."""
    from .jobs import JobError
    from .url_guard import GuardRejected
    try:
        reply = assistant._complete(cfg, system, user, purpose)
        s, e = reply.find("{"), reply.rfind("}")
        if s != -1 and e > s:
            data = json.loads(reply[s:e + 1])
            return data if isinstance(data, dict) else {}
    except GuardRejected as exc:
        raise JobError(exc.reason) from exc
    except Exception as exc:  # noqa: BLE001 - best-effort
        _LOGGER.info("completion failed: %s", exc)
    return {}


def _example_text(sugg) -> str:
    return sugg.product.name if sugg.product else sugg.label


def icl_examples(gid, kind, limit=8) -> str:
    rows = (db.session.query(AiSuggestion)
            .filter(AiSuggestion.group_id == gid, AiSuggestion.kind == kind,
                    AiSuggestion.status.in_(("accepted", "rejected", "undone")))
            .order_by(AiSuggestion.resolved_at.desc()).limit(limit * 3).all())
    pos = [r for r in rows if r.status == "accepted"][:limit]
    # An undo is the user's strongest rejection signal: they saw the applied
    # result and reverted it — it must feed back as a negative, never a positive.
    neg = [r for r in rows if r.status in ("rejected", "undone")][:limit]
    parts = []
    if pos:
        parts.append("The user ACCEPTED (do more like these): "
                     + "; ".join(f"'{_example_text(r)}' → {r.label}" for r in pos))
    if neg:
        parts.append("The user REJECTED or UNDONE (avoid these): "
                     + "; ".join(f"'{_example_text(r)}' → {r.label}" for r in neg))
    return "\n".join(parts)


# --- categorize (product.category) ----------------------------------------
_CATEGORIZE_SYSTEM = "You categorize grocery/pantry products. Respond ONLY with JSON."


def run_categorize(job) -> dict:
    from .jobs import _budget_exhausted, bump
    gid = job.group_id
    opts = job.params or {}
    note = str(opts.get("note") or "")
    cfg = _job_cfg_or_raise(gid, "categorize", opts)
    examples = icl_examples(gid, "categorize")
    threshold = _threshold()
    cats = ", ".join(CATEGORIES)

    # Skip products already awaiting review, so a re-run doesn't queue duplicates.
    # Built as a factory so the selection AND the budget-stop "remaining" count
    # share ONE definition — they can't drift, and each call re-evaluates the
    # pending-suggestions subquery against committed state.
    def selection_q():
        pending = (db.session.query(AiSuggestion.product_id)
                   .filter(AiSuggestion.group_id == gid, AiSuggestion.kind == "categorize",
                           AiSuggestion.status == "pending", AiSuggestion.product_id.isnot(None)))
        return (db.session.query(Product)
                .filter(Product.group_id == gid,
                        db.or_(Product.category.is_(None), Product.category == "",
                               Product.category == "other"))
                .filter(~Product.id.in_(pending)))

    products = (selection_q().order_by(Product.created_at.asc())
                .limit(_CATEGORIZE_MAX).all())
    bump(job, done=0, total=len(products))
    applied = queued = 0
    stopped = False
    for i, p in enumerate(products, 1):
        # Mid-run budget check (see jobs._budget_exhausted): stop at the next
        # item boundary and complete normally, reporting what is left.
        if _budget_exhausted(gid):
            stopped = True
            break
        prompt = (f"Choose the single best category for this product from: {cats}.\n"
                  + (f"{examples}\n" if examples else "")
                  + (f"User guidance: {note}\n" if note else "")
                  + f"Product: {p.name}. Brand: {p.brand or '—'}.\n"
                  'Respond ONLY as JSON: {"category": "<one of the list>", '
                  '"confidence": 0.0-1.0, "rationale": "<short>"}.')
        out = _complete_obj(cfg, _CATEGORIZE_SYSTEM, prompt, purpose="categorize")
        # Normalize "dry goods" → "dry_goods" so canonical multi-word categories match.
        name = (out.get("category") or "").strip().lower().replace(" ", "_")[:64]
        # "other" is the uncategorized sentinel, NOT a real categorization — skip it,
        # otherwise a confident "other" reply auto-applies a no-op and accumulates an
        # accepted row (and re-bills) on every run.
        if name and name != "other":
            conf = _confidence(out.get("confidence"))
            known = name in CATEGORIES
            common = dict(kind="categorize", label=name, confidence=conf,
                          rationale=(out.get("rationale") or "")[:500],
                          product_id=p.id, group_id=gid)
            if conf >= threshold and known:
                p.category = name
                db.session.add(AiSuggestion(status="accepted", resolved_at=utcnow(), **common))
                applied += 1
            else:
                db.session.add(AiSuggestion(status="pending", **common))
                queued += 1
        bump(job, done=i)
    result = {"applied": applied, "queued": queued, "scanned": len(products)}
    if stopped:
        result["budgetReached"] = True
        # Items that would still consume an LLM call: the same selection as this
        # run, evaluated now — items applied above dropped out via their category,
        # items queued above via their pending suggestion. Uncapped: the per-run
        # limit is throughput, not remaining work.
        result["remaining"] = selection_q().count()
    return result


# --- cluster (product.family) ---------------------------------------------
_CLUSTER_SYSTEM = "You group grocery products into families. Respond ONLY with JSON."


def run_cluster(job) -> dict:
    from .jobs import _budget_exhausted, bump
    gid = job.group_id
    opts = job.params or {}
    note = str(opts.get("note") or "")
    cfg = _job_cfg_or_raise(gid, "cluster", opts)
    products = (db.session.query(Product)
                .filter(Product.group_id == gid)
                .order_by(Product.created_at.asc()).limit(_CLUSTER_ITEMS_MAX).all())
    bump(job, done=0, total=1)
    if not products:
        return {"proposed": 0, "scanned": 0}
    # One LLM call serves the whole batch, so the mid-run budget check
    # (jobs._budget_exhausted) happens once, before it: either the batch is
    # proposed or it is all remaining work — there is no item boundary inside.
    if _budget_exhausted(gid):
        return {"proposed": 0, "scanned": len(products),
                "budgetReached": True, "remaining": len(products)}
    listing = "\n".join(f"{idx}: {p.name}" for idx, p in enumerate(products))
    prompt = ("Group these grocery products into a few display families (e.g. 'Milk' "
              "for whole + skimmed milk). Only group items that clearly belong "
              "together; leave singletons out.\n"
              + (f"User guidance: {note}\n" if note else "")
              + f"Products (index: name):\n{listing}\n"
              'Respond ONLY as JSON: {"clusters": [{"name": "...", "indices": [0,3], '
              '"confidence": 0.0-1.0, "rationale": "<short>"}]}.')
    data = _complete_obj(cfg, _CLUSTER_SYSTEM, prompt, purpose="cluster")
    valid = {p.id for p in products}
    proposed = 0
    for c in (data.get("clusters") or []):
        name = (c.get("name") or "").strip()[:255]
        seen, idxs = set(), []
        for n in (c.get("indices") or []):
            if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(products) and n not in seen:
                seen.add(n)
                idxs.append(n)
        ids = [products[n].id for n in idxs if products[n].id in valid]
        if not name or len(ids) < 2:
            continue
        db.session.add(AiSuggestion(
            kind="cluster", status="pending", label=name,
            confidence=_confidence(c.get("confidence")),
            rationale=(c.get("rationale") or "")[:500],
            payload={"itemIds": ids}, group_id=gid))
        proposed += 1
    bump(job, done=1, total=1)
    return {"proposed": proposed, "scanned": len(products)}


# --- apply / reject / undo ---------------------------------------------------
def apply_suggestion(sugg) -> dict:
    """Accept a pending suggestion: set the product's category (categorize) or the
    shared family on every member product (cluster). Idempotent; group-scoped.

    Captures the before-image into ``sugg.previous`` so the accept can be undone
    (see undo_suggestion): categorize → previous category (str); cluster →
    {str(product_id): previous family}; NULL when nothing was applied. The accept
    route's pending→accepted guard means this runs exactly once per suggestion."""
    gid = sugg.group_id
    changed = 0
    if sugg.kind == "categorize" and sugg.product_id:
        p = db.session.get(Product, sugg.product_id)
        if p and p.group_id == gid:
            sugg.previous = p.category
            p.category = sugg.label
            changed = 1
    elif sugg.kind == "cluster":
        ids = (sugg.payload or {}).get("itemIds", [])
        before = {}
        for p in (db.session.get(Product, i) for i in ids):
            if p and p.group_id == gid:
                before[str(p.id)] = p.family
                p.family = sugg.label
                changed += 1
        if before:
            sugg.previous = before
    sugg.status = "accepted"
    sugg.resolved_at = utcnow()
    db.session.commit()
    return {"applied": changed, "label": sugg.label}


def reject_suggestion(sugg) -> None:
    sugg.status = "rejected"
    sugg.resolved_at = utcnow()
    db.session.commit()


def undo_suggestion(sugg, force=False) -> dict:
    """Revert an accepted suggestion: write the before-image (captured by
    apply_suggestion) back onto every product it touched, and mark the row
    ``undone`` — which feeds back as an ICL negative (see icl_examples).
    Returns a result dict the route maps to HTTP:

    * already undone        → {"undone": True, "restored": 0, "label"} (no-op)
    * not accepted          → {"error": "not_accepted"}
    * no before-image       → {"error": "no_before_image"}  (legacy/auto-applied row)
    * manual edit since the accept (unless force) → {"error": "changed_since_accept",
      "conflicts": [{"id", "name", "current"}]} with ZERO writes (all-or-nothing)
    * otherwise             → {"undone": True, "restored": n, "label"}

    Products missing or moved out of the group are skipped, mirroring apply's
    guard."""
    if sugg.status == "undone":
        return {"undone": True, "restored": 0, "label": sugg.label}
    if sugg.status != "accepted":
        return {"error": "not_accepted"}
    if sugg.previous is None:
        return {"error": "no_before_image"}
    gid = sugg.group_id
    restores = []  # (product, field, old value)
    if sugg.kind == "categorize" and sugg.product_id:
        p = db.session.get(Product, sugg.product_id)
        if p and p.group_id == gid:
            restores.append((p, "category", sugg.previous))
    elif sugg.kind == "cluster":
        for pid, fam in sugg.previous.items():
            p = db.session.get(Product, pid)
            if p and p.group_id == gid:
                restores.append((p, "family", fam))
    if not force:
        # Conflict = someone edited the field SINCE the accept wrote sugg.label
        # (comparing against the before-image would flag every clean undo, since
        # the applied value usually differs from the old one).
        conflicts = [{"id": p.id, "name": p.name, "current": getattr(p, field)}
                     for p, field, old in restores
                     if getattr(p, field) != sugg.label]
        if conflicts:
            return {"error": "changed_since_accept", "conflicts": conflicts}
    for p, field, old in restores:
        setattr(p, field, old)
    sugg.status = "undone"
    sugg.resolved_at = utcnow()
    db.session.commit()
    return {"undone": True, "restored": len(restores), "label": sugg.label}
