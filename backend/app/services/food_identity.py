"""Writing a product's food identity: choose, clear, "none of these", undo.

Every write goes through here so the three columns move together. `food_key`
without its dataset version cannot be checked later, and a dismissal left beside
a chosen food would contradict it.

Two people often work the same list on two phones, so a write can carry the state
the person was LOOKING AT (`expected`). It is refused if the product has moved on:
an old card must not wipe an answer its reader never saw. The same check guards
undo, whose token is what a write replaced (`restore`) and what it left behind
(`replacing`).
"""
from datetime import datetime, timezone

from ..extensions import db
from ..models import Product, utcnow
from . import barcode_memory, own_foods


def _iso(at: datetime | None) -> str | None:
    """UTC with or without tzinfo (SQLite drops it) as one spelling."""
    if at is None:
        return None
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)
    return at.isoformat()


def state_of(food_key, version, dismissed_at) -> dict:
    return {"foodKey": food_key or "", "datasetVersion": version or "",
            "dismissedAt": _iso(dismissed_at)}


def state(p) -> dict:
    return state_of(p.food_key, p.food_key_dataset_version, p.food_match_dismissed_at)


def _parse(value) -> dict | None:
    """A client-supplied state as column values, or None if it is not one."""
    if not isinstance(value, dict):
        return None
    key, version, at = (value.get("foodKey"), value.get("datasetVersion"),
                        value.get("dismissedAt"))
    if not (isinstance(key, str) and len(key) <= 128
            and isinstance(version, str) and len(version) <= 64):
        return None
    if at is not None:
        try:
            at = datetime.fromisoformat(at)
        except (TypeError, ValueError):
            return None
        if at.tzinfo is not None or key:    # a chosen food is never also dismissed
            return None
    return {"food_key": key, "food_key_dataset_version": version if key else "",
            "food_match_dismissed_at": at}


def valid_state(value) -> bool:
    return _parse(value) is not None


def holds(p, expected: dict) -> bool:
    """Whether the product is still as `expected`. For wording only: the write that
    follows checks again, in the UPDATE itself."""
    return _parse(state(p)) == _parse(expected)


def _replace(p, expected: dict | None, values: dict) -> bool:
    """Write `values`, only if the row still holds `expected`. True if it did.

    The check is in the UPDATE's WHERE, not a read before it, so two requests
    cannot both pass it.
    """
    q = db.session.query(Product).filter(Product.id == p.id,
                                         Product.group_id == p.group_id)
    for column, value in (expected or {}).items():
        column = getattr(Product, column)
        q = q.filter(column.is_(None) if value is None else column == value)
    done = q.update(values, synchronize_session=False) == 1
    if done:
        barcode_memory.answered(p.id, barcode_memory.FOOD)
    # A refused write takes the food just added for it along (own_foods.add).
    db.session.commit() if done else db.session.rollback()
    db.session.refresh(p)
    return done


def _write(p, key: str, version: str, dismissed: bool, expected) -> dict | None:
    before = expected if expected is not None else state(p)
    version = version if key else ""
    # Naive UTC, like the column. Given an aware value Postgres would store it in
    # the session's timezone, and the token below would never match the row again.
    at = utcnow().replace(tzinfo=None) if dismissed else None
    done = _replace(p, _parse(expected), {
        "food_key": key, "food_key_dataset_version": version,
        "food_match_dismissed_at": at})
    # What THIS write stored, not a re-read: another phone may already have changed it.
    return {"restore": before, "replacing": state_of(key, version, at)} if done else None


def choose(p, identity: dict, expected: dict | None = None) -> dict | None:
    """Store a food the caller has already looked up. The undo token, or None if
    the product no longer holds `expected`."""
    return _write(p, identity["foodKey"], identity.get("datasetVersion") or "",
                  False, expected)


def clear(p, expected: dict | None = None) -> dict | None:
    return _write(p, "", "", False, expected)


def dismiss(p, expected: dict | None = None) -> dict | None:
    """A person looked and none of the foods fit. Also drops a stale or unknown
    key: "none of these" is an answer about that one too."""
    return _write(p, "", "", True, expected)


def undo(p, token) -> bool | None:
    """True = restored, False = the product changed since, None = not a token.

    The old key is restored with the version it was chosen in, not today's, so
    undoing a "still right" on a stale food leaves it stale, as it was. It is not
    re-checked against the dataset: an unknown key is inert, and it was there.

    `added` says the write also created the food it chose, so undoing it removes that
    food again unless another product has come to use it.
    """
    if not isinstance(token, dict):
        return None
    restore, replacing = _parse(token.get("restore")), _parse(token.get("replacing"))
    if restore is None or replacing is None:
        return None
    if own_foods.is_own(restore["food_key"]) and not own_foods.get(
            p.group_id, restore["food_key"]):
        return False                    # deleted since, so it cannot come back
    done = _replace(p, replacing, restore)
    if done and token.get("added") is True:
        own_foods.delete_if_untouched(p.group_id, replacing["food_key"])
    return done
