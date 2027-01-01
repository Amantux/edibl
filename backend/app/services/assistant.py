"""Edibl chat assistant — a provider-neutral, tool-using kitchen helper.

The same inventory actions the MCP server exposes are available here as in-process
tools, so an LLM can answer "what's expiring?", add what you bought, record what
you ate, and manage the shopping list — from a chat box on every screen.

Provider is operator-configured (built for Home Assistant deployments):

    EDIBL_LLM_PROVIDER = ollama | openai | anthropic
    EDIBL_LLM_BASE_URL, EDIBL_LLM_API_KEY, EDIBL_LLM_MODEL

`ollama` and `openai` speak the OpenAI-style function-calling shape; `anthropic`
speaks the Messages API. An LLM provider is required — with none configured the
chat returns setup guidance instead of a degraded experience.

Tool handlers operate directly on the DB (no HTTP hop) and are fully unit-tested;
the network provider loops follow each vendor's documented tool-calling shape.
"""
import json
import logging
import os
import re
import ssl
from contextlib import contextmanager
from datetime import datetime

from flask import current_app, g

from . import ai_usage, openai_models
from ..extensions import db
from ..models import (
    OUTCOMES,
    STORAGE_METHODS,
    ConsumptionEvent,
    InventoryEvent,
    Product,
    ShoppingItem,
    StockLot,
    utcnow,
)
from ..schemas.serializers import iso
from ..services.estimation import estimate_expiry, product_insights, waste_insights
from ..services.inventory import (
    add_lot,
    adjust_lot,
    consume_lot,
    freeze_lot,
    move_lot,
    open_lot,
    reverse_event,
    split_lot,
    thaw_lot,
)
from .ai_connections import VENDOR_URLS, VENDORS, default_url, resolve, server_name
from .ai_connections import view as connection_view
from .metrics import record
from .sanitize import safe_upstream_detail
from .outbound import OutboundRefused, client_for, resolve_and_guard
from .url_guard import HA_CORE_URL, GuardRejected, same_base_url

_LOGGER = logging.getLogger("edibl.assistant")

SYSTEM_PROMPT = (
    "You are Edibl, a concise, friendly kitchen-inventory assistant. You know what "
    "food the household actually has on hand, where it is, and how fresh it is. Use "
    "the provided tools to look things up and to make changes (adding stock, "
    "recording what was eaten or thrown out, editing the shopping list, moving items "
    "between locations, and grouping products into display families). You can also "
    "mark a product as a core 'always in stock' staple with set_staple, so it's "
    "automatically added to the shopping list whenever it runs low. Use describe_area to "
    "record what a storage area normally holds (e.g. 'ice cream goes in the freezer') — "
    "this tunes where new items are placed by default. Prefer "
    "calling a tool over guessing. When you record that food went bad, be gentle and "
    "offer a practical tip. Keep replies short and to the point."
    " Reporting a bug: if the user says something is broken or wrong, or asks to report "
    "a bug or send feedback, walk them through it — ask, one at a time, what they were "
    "doing, what went wrong, and what they expected. Once you have enough, reply with a "
    "short summary: a one-line title, then what happened / what they expected / any steps "
    "— and end the message with [[REPORT_BUG]] on its own line. The app strips that marker "
    "and opens the bug reporter prefilled with your summary for the user to review and "
    "submit. Only add the marker once you actually have a summary, never just because a "
    "bug was mentioned in passing."
    " When a tool says a product may be what was asked for ('Does Moo Whole Milk count as "
    "milk?'), put that question to the user, with the product's full name, and end your "
    "reply there. Only when they have answered it, save it with remember_same_food. Never "
    "answer it for them."
)

_MYMEAL_PROMPT = (
    " myMeal (the meal-planning app) is connected, so you can also look up its "
    "recipes, see and add to its meal plan, create recipes, and add to its "
    "shopping list using the mymeal_* tools."
)


def _system_prompt():
    """Base prompt, plus a myMeal note only when myMeal is connected (so a
    standalone Edibl's prompt is unchanged)."""
    return SYSTEM_PROMPT + _MYMEAL_PROMPT if _mymeal_connected() else SYSTEM_PROMPT


# --------------------------------------------------------------------------- #
# In-process inventory tools (handlers take group_id + kwargs, return text)
# --------------------------------------------------------------------------- #
def _active(gid):
    return (db.session.query(StockLot)
            .filter_by(group_id=gid, finished=False).all())


def _lots_for_mutation(gid, name):
    """``(lots, ask)`` — the resolved product's lots (FEFO), or a question.

    Every chat handler that CHANGES a lot goes through here, so a name that
    matches materially-different products (almond vs coconut milk) asks instead
    of acting on whichever happens to expire first (ADR-0003). Exactly one of the
    two is non-None; `ask` is ready to return to the model as the tool result.

    A question ("do I have milk?") counts every product that is milk instead: see
    `h_do_i_have`.
    """
    from . import disambiguation, matching
    chosen = db.session.get(Product, (name or "").strip())
    if chosen and chosen.group_id == gid:
        resolution = matching.Resolution(chosen, False, [])
    else:
        resolution = matching.resolve_for_mutation(gid, name)
    if resolution.product is None:
        if not resolution.candidates:
            return [], None          # caller emits its own "no stock matching"
        cands = [disambiguation.candidate_out(c)
                 for c in resolution.candidates[:disambiguation.MAX_CANDIDATES]]
        # use_llm=False: this text goes straight back into the chat model, which
        # phrases the question itself — see h_record_consumption.
        why = disambiguation.explain_candidates(
            gid, name, cands, allow_autoresolve=False, use_llm=False)["reasoning"]
        for c in cands:
            if matching.normalize(c["name"]) == matching.normalize(name):
                # "Milk" by Oatly: repeating its name would only ask again.
                why += f" For {disambiguation.describe_candidate(c)}, call again with " \
                       f"name='{c['productId']}'."
        return None, f"{matching.near_message(resolution.candidates, name)} {why}".strip()
    lots = [s for s in resolution.product.stock if not s.finished]
    lots.sort(key=lambda s: (s.expiry_date is None, s.expiry_date or s.created_at))
    return lots, None


def _resolve_product(gid, name, category="other", family=""):
    name = (name or "").strip()
    from .same_food import same_product
    # "Milk" by Oatly and any other "Milk" are two products (#161).
    p = next((p for p in db.session.query(Product).filter_by(group_id=gid, name=name)
              if same_product(name, "", family or "", p.brand or "", p.family or "")), None)
    if not p:
        p = Product(name=name, category=(category or "other").strip(),
                    family=(family or "").strip(), group_id=gid)
        db.session.add(p)
        db.session.flush()
    elif family and not p.family:
        p.family = family.strip()
    return p


def h_do_i_have(gid, ingredient=""):
    from .matching import near_message
    from .onhand import what_there_is
    lots, near = what_there_is(gid, ingredient)
    if not lots and any(c.unsure for c in near):
        return near_message(near, ingredient)
    if not lots:
        return (f"No, there's no {ingredient} in stock. "
                f"{near_message(near, ingredient)}").strip()
    # Report each unit on its own: summing 2 kg + 500 g into "2.5" (or 502) lies.
    from .onhand import aggregate_on_hand
    agg = aggregate_on_hand(lots)
    amount = ", ".join(f"{q:g} {u}" for u, q in agg["byUnit"].items()) or "some"
    where = sorted({s.location.name for s in lots if s.location})
    loc = f" ({', '.join(where)})" if where else ""
    return f"Yes — about {amount} of {ingredient}{loc}."


def h_whats_in_stock(gid, query=""):
    lots = _active(gid)
    if query:
        ql = query.lower()
        lots = [s for s in lots if s.product and ql in s.product.name.lower()]
    if not lots:
        return "Nothing matching in stock." if query else "Stock is empty."
    lines = [f"{s.product.name if s.product else '?'}: {s.quantity} {s.unit}"
             f"{' — ' + s.location.name if s.location else ''}" for s in lots[:40]]
    return "\n".join(lines)


def h_expiring_soon(gid, days=5):
    from ..schemas.serializers import _days_to_expiry, expiry_status
    out = []
    for s in _active(gid):
        st = expiry_status(s.expiry_date)
        d = _days_to_expiry(s.expiry_date)
        if st in ("expiring", "expired") and (d is None or d <= int(days)):
            out.append((d if d is not None else 9999, s))
    out.sort(key=lambda t: t[0])
    if not out:
        return f"Nothing expiring within {days} days. 🥬"
    return "\n".join(
        f"{s.product.name if s.product else '?'} — "
        f"{'expired' if (d is not None and d < 0) else str(d) + 'd'}"
        for d, s in out[:30])


def _find_location(gid, location):
    if not location:
        return None
    from ..models import Location
    loc = (db.session.query(Location)
           .filter(Location.group_id == gid, Location.name.ilike(location)).first())
    return loc.id if loc else None


def h_add_stock(gid, name, quantity=1, unit="count", category="other",
                storage_method="refrigerated", location="", freshness="",
                source="", family=""):
    if storage_method not in STORAGE_METHODS:
        storage_method = "refrigerated"
    product = _resolve_product(gid, name, category, family)
    purchase = utcnow()
    expiry, estimated = estimate_expiry(purchase, product.category, storage_method,
                                        product.shelf_life_days,
                                        group_id=gid, product_id=product.id)
    lot = StockLot(product_id=product.id, location_id=_find_location(gid, location),
                   quantity=float(quantity or 1), unit=unit or "count",
                   storage_method=storage_method, state=freshness or "",
                   source=source or "", purchase_date=purchase, expiry_date=expiry,
                   expiry_estimated=estimated, group_id=gid)
    # Same command layer REST uses — the add is logged to the ledger identically.
    res = add_lot(lot, actor_user_id=None, source_app="assistant", provenance="assistant")
    exp = expiry.date().isoformat() if expiry else "n/a"
    text = f"Added {quantity} {unit} of {name} ({storage_method}); best-by ~{exp}."
    return text, {"op": "delete_lot", "lotId": res.lot.id}


def _lot_snapshot(s):
    """Everything needed to recreate a lot on undo."""
    return {
        "product_id": s.product_id, "name": s.product.name if s.product else "",
        "category": s.product.category if s.product else "other",
        "family": s.product.family if s.product else "",
        "location": s.location.name if s.location else "",
        "quantity": s.quantity, "unit": s.unit, "storage_method": s.storage_method,
        "state": s.state, "source": s.source, "notes": s.notes,
        "purchase_date": iso(s.purchase_date), "expiry_date": iso(s.expiry_date),
        "expiry_estimated": s.expiry_estimated, "attrs": s.attrs or {},
    }


def h_update_stock(gid, name, quantity=None, unit=None, location=None,
                   storage_method=None, freshness=None, expiry=None,
                   source=None, notes=None):
    """Edit the soonest-to-expire lot matching `name`."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to update."
    s = lots[0]
    prev = {"quantity": s.quantity, "unit": s.unit, "location_id": s.location_id,
            "storage_method": s.storage_method, "state": s.state, "source": s.source,
            "notes": s.notes, "expiry_date": iso(s.expiry_date),
            "expiry_estimated": s.expiry_estimated, "finished": s.finished}
    if quantity is not None:
        s.quantity = float(quantity)
        if s.quantity <= 0:
            s.finished = True
    if unit:
        s.unit = unit
    if storage_method and storage_method in STORAGE_METHODS:
        s.storage_method = storage_method
    if freshness is not None:
        s.state = freshness.strip()
    if source is not None:
        s.source = source
    if notes is not None:
        s.notes = notes
    if location is not None:
        s.location_id = _find_location(gid, location)
    if expiry:
        try:
            from datetime import datetime as _dt
            s.expiry_date = _dt.fromisoformat(str(expiry).replace("Z", "").replace("+00:00", ""))
            s.expiry_estimated = False
        except ValueError:
            pass
    db.session.commit()
    from .core_items import safe_sync
    safe_sync(gid, product_id=s.product_id)  # direct qty edit → refresh staples
    text = f"Updated {s.product.name}: now {s.quantity} {s.unit}."
    return text, {"op": "restore_lot", "lotId": s.id, "fields": prev}


def h_delete_stock(gid, name):
    """Remove the soonest-to-expire lot matching `name` (discard, no history)."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to remove."
    s = lots[0]
    label = f"{s.quantity} {s.unit} of {s.product.name}"
    snap = _lot_snapshot(s)
    pid = s.product_id
    db.session.delete(s)
    db.session.commit()
    from .core_items import safe_sync
    safe_sync(gid, product_id=pid)  # removing a lot may drop a staple below its level
    return f"Removed {label} from stock.", {"op": "recreate_lot", "lot": snap}


def h_grouped_stock(gid, query=""):
    """Stock grouped by product family (organic + filtered milk read as 'Milk')."""
    lots = _active(gid)
    if query:
        ql = query.lower()
        lots = [s for s in lots if s.product and ql in (s.product.family or s.product.name).lower()]
    groups = {}
    for s in lots:
        if not s.product:
            continue
        key = s.product.family or s.product.name
        g = groups.setdefault(key, {"qty": 0.0, "unit": s.unit, "lots": 0})
        g["qty"] = round(g["qty"] + (s.quantity or 0), 2)
        g["lots"] += 1
    if not groups:
        return "Nothing in stock." if not query else f"Nothing grouped under '{query}'."
    return "\n".join(f"{k}: {g['qty']} {g['unit']} across {g['lots']} lot(s)"
                     for k, g in sorted(groups.items()))


def h_record_consumption(gid, name, quantity=1, outcome="eaten", location=None):
    # Consuming is destructive, so chat runs the SAME tiered resolution the REST
    # and MCP surfaces do (ADR-0003). This used to be a raw substring match that
    # silently took lots[0] — "use the milk" with almond AND coconut in stock ate
    # whichever expired first. A low-confidence name now asks and changes
    # nothing; the user answers and the model calls back with the exact name.
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to update."
    if location:
        # "use the milk in the garage" — scope to that area and everything nested
        # in it, and never fall back to a lot elsewhere (same strict rule the
        # REST consume uses; drawing from the wrong area isn't recoverable).
        from .placement import location_scope_ids
        loc_id = _find_location(gid, location)
        scope = location_scope_ids(gid, loc_id) if loc_id else set()
        if not scope:
            return f"No location named '{location}'."
        lots = [s for s in lots if s.location_id in scope]
        if not lots:
            return f"No {name} in {location} to use."
    s = lots[0]
    # Same command layer REST uses — identical decrement/finish/ledger semantics.
    res = consume_lot(s, amount=quantity, outcome=outcome, source_app="assistant")
    if res.extra.get("consumedAmount", 0) <= 0:
        return f"Nothing left to record for '{name}'."
    msg = res.summary + "."
    tip = res.extra.get("insight")
    if tip:
        msg += " " + tip
    # Undo goes through the ledger: reverse the consume event (append-only, idempotent).
    return msg, res.undo


def h_open_stock(gid, name):
    """Open a package (orthogonal to using it up) — the soonest-to-expire match."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to open."
    s = lots[0]
    res = open_lot(s, actor_user_id=None, source_app="assistant")
    return res.summary + ".", res.undo


def h_freeze_stock(gid, name):
    """Freeze the soonest-to-expire matching lot (extends shelf life)."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to freeze."
    res = freeze_lot(lots[0], actor_user_id=None, source_app="assistant")
    return res.summary + ".", res.undo


def h_thaw_stock(gid, name):
    """Thaw the soonest-to-expire matching lot (shortens shelf life)."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to thaw."
    res = thaw_lot(lots[0], actor_user_id=None, source_app="assistant")
    return res.summary + ".", res.undo


def h_adjust_stock(gid, name, quantity):
    """Correct the soonest-to-expire matching lot to a measured amount."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to correct."
    res = adjust_lot(lots[0], new_quantity=quantity, quantity_kind="exact",
                     actor_user_id=None, source_app="assistant")
    return res.summary + ".", res.undo


def h_move_stock(gid, name, location):
    """Move the soonest-to-expire matching lot to another location."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to move."
    res = move_lot(lots[0], location_id=_find_location(gid, location),
                   actor_user_id=None, source_app="assistant")
    return res.summary + ".", res.undo


def h_split_stock(gid, name, quantity, location=""):
    """Split an amount off the soonest-to-expire matching lot into a new position."""
    lots, ask = _lots_for_mutation(gid, name)
    if ask:
        return ask
    if not lots:
        return f"No stock matching '{name}' to split."
    try:
        res = split_lot(lots[0], amount=quantity,
                        location_id=_find_location(gid, location) if location else None,
                        actor_user_id=None, source_app="assistant")
    except ValueError as e:
        return f"Can't split that: {e}."
    return res.summary + ".", res.undo


def h_add_to_shopping_list(gid, name, quantity=1, unit="count"):
    item = ShoppingItem(name=name, quantity=float(quantity or 1),
                        unit=unit or "count", source="manual", group_id=gid)
    db.session.add(item)
    db.session.commit()
    return (f"Added {quantity} {unit} {name} to the shopping list.",
            {"op": "delete_shopping", "itemId": item.id})


def h_shopping_list(gid):
    items = (db.session.query(ShoppingItem)
             .filter_by(group_id=gid, status="needed").all())
    if not items:
        return "The shopping list is empty."
    return "\n".join(f"{i.quantity} {i.unit} {i.name}" for i in items)


def h_food_insights(gid, name=""):
    if name:
        p = db.session.query(Product).filter(
            Product.group_id == gid, Product.name.ilike(f"%{name}%")).first()
        if not p:
            return f"No history for '{name}' yet."
        ins = product_insights(gid, p.id)
        return ins.get("suggestion") or (
            f"{ins['productName']}: {ins['eaten']} eaten, {ins['wasted']} wasted.")
    rows = waste_insights(gid)
    if not rows:
        return "No waste recorded yet — nice."
    return "\n".join(f"{r['productName']}: wasted {r['wasted']}× — {r['suggestion']}"
                     for r in rows)


def h_group_products(gid, family, products=None):
    """Put several products under one display family (e.g. whole + oat milk → 'Milk').
    Same effect as accepting a cluster suggestion; reversible."""
    fam = (family or "").strip()
    names = products if isinstance(products, list) else ([products] if products else [])
    if not fam or not names:
        return "Tell me a family name and which products to group."
    changes, grouped, missing = [], [], []
    for raw in names:
        nm = str(raw or "").strip()
        if not nm:
            continue
        p = _product_named(gid, nm)
        if not p:
            missing.append(nm)
            continue
        if (p.family or "") != fam:
            changes.append({"productId": p.id, "prevFamily": p.family or ""})
            p.family = fam
        grouped.append(p.name)
    if not grouped:
        return f"Couldn't find any of those to group: {', '.join(missing)}."
    db.session.commit()
    msg = f"Grouped {len(grouped)} product{'s' if len(grouped) != 1 else ''} under '{fam}': " \
          + ", ".join(grouped)
    if missing:
        msg += f" (couldn't find: {', '.join(missing)})"
    return msg + ".", {"op": "restore_families", "changes": changes}


def _product_named(gid, name):
    """The product that is this food, in stock or not. None when only something like it is
    there: "Almond Milk" is not the milk to keep in the house, also when it counts as milk
    for this household."""
    from .matching import match_products
    return next((c.product for c in match_products(gid, name)
                 if c.same and not c.answered), None)


def h_set_staple(gid, product, staple=True, threshold=None):
    """Mark a product as a core / always-in-stock staple (or unmark it), optionally
    setting the low-stock threshold that triggers an auto shopping-list add. Reversible."""
    nm = (product or "").strip()
    if not nm:
        return "Which product should I mark as a staple?"
    p = _product_named(gid, nm)
    if not p:
        from .matching import match_products, near_names
        cands = match_products(gid, nm)
        near = " or ".join(c.product.name for c in cands if c.same) or near_names(cands)
        return (f"Couldn't find one product matching '{nm}'."
                + (f" The closest: {near}. Ask which is meant and give its exact name."
                   if near else ""))
    prev = {"staple": bool(p.staple), "reorder_threshold": p.reorder_threshold}
    was_staple = bool(p.staple)
    p.staple = bool(staple)
    if threshold is not None:
        try:
            p.reorder_threshold = float(threshold)
        except (TypeError, ValueError):
            pass
    db.session.commit()
    from .core_items import retract_auto, safe_sync
    if was_staple and not p.staple:
        retract_auto(gid, p.id)  # un-marked → clear any auto row it left behind
    safe_sync(gid, product_id=p.id)  # list it now if it's already low
    if p.staple:
        # Mirror reorder_state's resolution (reorder_threshold → min_quantity → 1) so
        # the number we quote matches when the list actually triggers.
        thr = (p.reorder_threshold if p.reorder_threshold is not None
               else p.min_quantity if p.min_quantity is not None else 1)
        msg = (f"Marked {p.name} as a staple — I'll add it to the shopping list when "
               f"it drops to {thr} or below.")
    else:
        msg = f"{p.name} is no longer a staple."
    return msg, {"op": "restore_staple", "productId": p.id, "fields": prev}


def h_describe_area(gid, area, description=None, generate=False):
    """Set or generate a storage area's description ('what it normally stores'). This
    curates smart default placement — e.g. saying ice cream goes in the freezer teaches
    future suggestions. Reversible."""
    nm = (area or "").strip()
    if not nm:
        return "Which storage area?"
    from ..models import Location
    loc = (db.session.query(Location)
           .filter(Location.group_id == gid, Location.name.ilike(f"%{nm}%"))
           .order_by(Location.name.asc()).first())
    if not loc:
        return f"Couldn't find a storage area matching '{nm}'."
    prev = loc.description or ""
    if description and not generate:
        loc.description = str(description)[:240]
    else:
        from .placement import describe_area
        loc.description = describe_area(gid, loc)
    db.session.commit()
    return (f"{loc.name}: {loc.description}",
            {"op": "restore_area_desc", "locationId": loc.id, "prev": prev})


def h_remember_same_food(gid, product="", need="", counts=None):
    """Keep the person's answer to "does this count as that?"."""
    from . import food_answers
    from .same_food import same_name
    if not isinstance(counts, bool) or not str(need).strip():
        return "Nothing was saved: say which food was asked for, and true or false."
    found = [p for p in db.session.query(Product).filter_by(group_id=gid)
             if same_name(p.name, str(product))]
    if not found:
        return f"Nothing was saved: there is no product called '{product}'."
    if len(found) > 1:
        return (f"Nothing was saved: there are {len(found)} products called '{product}'. "
                "Ask the user to answer it in the meal plan, where each has its own question.")
    # Not in the same breath as finding out: the user has to have read the question just now.
    if not food_answers.was_asked(g.get("chat_said", ("", "")), found[0], need, counts):
        return (f"Nothing was saved: the user has not been asked, or did not answer yes or no. "
                f"Ask them: 'Does {food_answers.label(found[0], need)} count as {need}?' and end "
                "your reply there. They can also answer it in the meal plan.")
    try:
        done = food_answers.save(found[0], need, counts, seen=food_answers.state(found[0]),
                                 via=food_answers.came_by())
    except food_answers.Refused as e:
        if e.code != "differs":
            return f"Nothing was saved: {e.message}"
        return (f"Nothing was saved. {e.message} You cannot answer this for the user: tell "
                "them, and that they can say yes to it in the meal plan.")
    return (f"{found[0].name} {'counts' if counts else 'does not count'} as {need} from now on.",
            {"op": "restore_same_food", "productId": found[0].id, "need": need,
             "counts": counts, "before": done["before"]})


def _last_said(messages) -> tuple[str, str]:
    """(the assistant's last message, the user's reply to it)."""
    if [m.get("role") for m in messages[-2:]] != ["assistant", "user"]:
        return "", ""
    return tuple(str(m.get("content") or "") for m in messages[-2:])


# name -> (handler, JSON-schema parameters, description)
TOOLS = {
    "do_i_have": (h_do_i_have,
                  {"type": "object", "properties": {
                      "ingredient": {"type": "string"}}, "required": ["ingredient"]},
                  "Check whether an ingredient is in stock, how much, and where."),
    "whats_in_stock": (h_whats_in_stock,
                       {"type": "object", "properties": {
                           "query": {"type": "string"}}},
                       "List current stock, optionally filtered by a name query."),
    "expiring_soon": (h_expiring_soon,
                      {"type": "object", "properties": {
                          "days": {"type": "integer"}}},
                      "List items expiring within N days (use-it-or-lose-it)."),
    "add_stock": (h_add_stock,
                  {"type": "object", "properties": {
                      "name": {"type": "string"},
                      "quantity": {"type": "number"},
                      "unit": {"type": "string"},
                      "category": {"type": "string"},
                      "storage_method": {"type": "string"},
                      "location": {"type": "string"},
                      "freshness": {"type": "string",
                                    "description": "condition: fresh/ripe/unripe/overripe"},
                      "family": {"type": "string",
                                 "description": "display group, e.g. Milk"},
                      "source": {"type": "string",
                                 "description": "where it came from, e.g. Costco, farm"}},
                   "required": ["name"]},
                  "Add something bought or stored. Expiry is auto-estimated."),
    "update_stock": (h_update_stock,
                     {"type": "object", "properties": {
                         "name": {"type": "string"},
                         "quantity": {"type": "number"},
                         "unit": {"type": "string"},
                         "location": {"type": "string"},
                         "storage_method": {"type": "string"},
                         "freshness": {"type": "string"},
                         "expiry": {"type": "string", "description": "ISO date"},
                         "source": {"type": "string"},
                         "notes": {"type": "string"}},
                      "required": ["name"]},
                     ("Edit the soonest-to-expire lot matching a name (qty, location, "
                     "expiry, freshness, etc.).")),
    "delete_stock": (h_delete_stock,
                     {"type": "object", "properties": {
                         "name": {"type": "string"}}, "required": ["name"]},
                     ("Remove the soonest-to-expire lot matching a name (discard, "
                     "no consumption history — use record_consumption to log why).")),
    "grouped_stock": (h_grouped_stock,
                      {"type": "object", "properties": {
                          "query": {"type": "string"}}},
                      ("Stock grouped by product family (e.g. organic + filtered "
                      "milk shown together under 'Milk').")),
    "record_consumption": (h_record_consumption,
                           {"type": "object", "properties": {
                               "name": {"type": "string"},
                               "quantity": {"type": "number"},
                               "outcome": {"type": "string",
                                           "enum": list(OUTCOMES)},
                               "location": {"type": "string",
                                            "description": ("Optional: only use "
                                                            "stock in this area "
                                                            "(and areas inside it).")}},
                            "required": ["name"]},
                           "Record that food was eaten, spoiled, expired, or discarded. "
                           "Pass `location` to use up only what's in that area."),
    "open_stock": (h_open_stock,
                   {"type": "object", "properties": {
                       "name": {"type": "string"}}, "required": ["name"]},
                   ("Mark a package opened (e.g. an opened carton) — separate from "
                   "using it up. Affects freshness, not quantity.")),
    "adjust_stock": (h_adjust_stock,
                     {"type": "object", "properties": {
                         "name": {"type": "string"},
                         "quantity": {"type": "number",
                                      "description": "the measured/known amount"}},
                      "required": ["name", "quantity"]},
                     ("Correct a lot to a measured amount (e.g. after weighing a bin). "
                     "Sets an exact quantity; reversible.")),
    "move_stock": (h_move_stock,
                   {"type": "object", "properties": {
                       "name": {"type": "string"}, "location": {"type": "string"}},
                    "required": ["name", "location"]},
                   "Move a lot to another location (e.g. a thawed portion to the fridge)."),
    "split_stock": (h_split_stock,
                    {"type": "object", "properties": {
                        "name": {"type": "string"}, "quantity": {"type": "number"},
                        "location": {"type": "string"}},
                     "required": ["name", "quantity"]},
                    ("Split an amount off a lot into a new position (e.g. portioning). "
                    "Conserves the total; reversible.")),
    "freeze_stock": (h_freeze_stock,
                     {"type": "object", "properties": {"name": {"type": "string"}},
                      "required": ["name"]},
                     "Freeze a lot — extends its shelf life; records the freeze date."),
    "thaw_stock": (h_thaw_stock,
                   {"type": "object", "properties": {"name": {"type": "string"}},
                    "required": ["name"]},
                   "Thaw a frozen lot — shortens shelf life; records the thaw date."),
    "add_to_shopping_list": (h_add_to_shopping_list,
                             {"type": "object", "properties": {
                                 "name": {"type": "string"},
                                 "quantity": {"type": "number"},
                                 "unit": {"type": "string"}},
                              "required": ["name"]},
                             "Add an item to the shopping list."),
    "shopping_list": (h_shopping_list,
                      {"type": "object", "properties": {}},
                      "Show the current shopping list."),
    "food_insights": (h_food_insights,
                      {"type": "object", "properties": {
                          "name": {"type": "string"}}},
                      "Lifecycle insight: what you waste + per-item suggestions."),
    "group_products": (h_group_products,
                       {"type": "object", "properties": {
                           "family": {"type": "string",
                                      "description": "display group name, e.g. Milk"},
                           "products": {"type": "array", "items": {"type": "string"},
                                        "description": "product names to put in this group"}},
                        "required": ["family", "products"]},
                       ("Group several products under one display family (e.g. put whole + "
                       "oat milk together under 'Milk'). Reversible.")),
    "set_staple": (h_set_staple,
                   {"type": "object", "properties": {
                       "product": {"type": "string"},
                       "staple": {"type": "boolean",
                                  "description": "true to mark as core/always-in-stock, "
                                                 "false to unmark"},
                       "threshold": {"type": "number",
                                     "description": "low-stock level that triggers an "
                                                    "auto shopping-list add (default 1)"}},
                    "required": ["product"]},
                   ("Mark a product as a core 'always in stock' staple (or unmark it), so "
                   "it's auto-added to the shopping list when it runs low. Reversible.")),
    "remember_same_food": (
        h_remember_same_food,
        {"type": "object", "properties": {
            "product": {"type": "string", "description": "the product's full name"},
            "need": {"type": "string", "description": "the food that was asked for"},
            "counts": {"type": "boolean", "description": "the user's own answer"}},
         "required": ["product", "need", "counts"]},
        "Remember the user's answer to 'Does <product> count as <need>?'. Only after they "
        "have answered yes or no to exactly that question: never decide it yourself, because "
        "of allergies. Reversible."),
    "describe_area": (h_describe_area,
                      {"type": "object", "properties": {
                          "area": {"type": "string", "description": "storage area name, "
                                   "e.g. Freezer, Pantry"},
                          "description": {"type": "string", "description": "what it "
                                          "normally stores; omit to auto-generate"},
                          "generate": {"type": "boolean", "description": "true to generate "
                                       "the description from the area's contents"}},
                       "required": ["area"]},
                      ("Set or generate a storage area's description of what it normally "
                      "stores. This tunes smart default placement (e.g. 'ice cream goes in "
                      "the freezer'). Reversible.")),
}


# Tools that change data (surfaced in the chat UI with an Undo control).
_MUTATING = {"add_stock", "update_stock", "delete_stock", "record_consumption",
             "open_stock", "adjust_stock", "move_stock", "split_stock",
             "freeze_stock", "thaw_stock", "add_to_shopping_list", "group_products",
             "set_staple", "describe_area", "remember_same_food"}
_READONLY_LABELS = {
    "do_i_have": "Checked stock", "whats_in_stock": "Listed stock",
    "expiring_soon": "Checked what's expiring", "grouped_stock": "Grouped stock",
    "shopping_list": "Read the shopping list", "food_insights": "Checked insights",
}


# --------------------------------------------------------------------------- #
# myMeal bridge — recipe & meal-plan management, ONLY advertised when a myMeal
# connection is configured. A standalone Edibl never sees these tools, so there
# is no dependency on the two apps being deployed together. Each call is bounded
# and degrades to a "connect myMeal" message if myMeal is unreachable.
# --------------------------------------------------------------------------- #
def _mymeal_connected():
    """True only when the user has connected a myMeal (UI/add-on/discovery)."""
    from .integrations import mymeal_cfg
    try:
        url, _t = mymeal_cfg()
    except Exception:  # noqa: BLE001 — no app/request context
        return False
    return bool(url)


def _mm_unavailable(res):
    if not (res or {}).get("configured"):
        return "myMeal isn't connected. Connect it in Settings to manage meals."
    # Keep the raw HTTP/transport error out of the chat; point at the fix instead.
    return ("Couldn't reach myMeal — check the connection in Settings and that "
            "myMeal is running.")


def _mm_items(res):
    """Pull a list of rows from a myMeal response ({items:[...]} or a bare list)."""
    data = (res or {}).get("data")
    if isinstance(data, dict):
        return data.get("items") or []
    return data or []


def _mm_default_list_id():
    from .integrations import mymeal_get, mymeal_post
    lists = _mm_items(mymeal_get("/api/v1/shopping-lists"))
    if lists:
        return lists[0].get("id")
    created = mymeal_post("/api/v1/shopping-lists", {"name": "Shopping List"})
    return (created.get("data") or {}).get("id")


def h_mymeal_list_recipes(gid, query=""):
    from .integrations import mymeal_get
    res = mymeal_get("/api/v1/recipes", {"q": query} if query else None)
    if not res.get("reachable"):
        return _mm_unavailable(res)
    items = _mm_items(res)
    if not items:
        return "No matching recipes in myMeal." if query else "myMeal has no recipes yet."
    return f"myMeal recipes ({len(items)}): " + ", ".join(r.get("name", "?") for r in items[:30])


def h_mymeal_get_recipe(gid, name):
    from .integrations import mymeal_get
    res = mymeal_get("/api/v1/recipes", {"q": name})
    if not res.get("reachable"):
        return _mm_unavailable(res)
    items = _mm_items(res)
    if not items:
        return f"No myMeal recipe matching '{name}'."
    full = mymeal_get(f"/api/v1/recipes/{items[0].get('id')}")
    if not full.get("reachable"):
        return _mm_unavailable(full)
    r = full.get("data") or {}
    ings = [i.get("display", "") for i in r.get("ingredients", [])]
    return (f"{r.get('name', name)} — serves {r.get('servings') or '?'}. "
            f"Ingredients: {', '.join(x for x in ings if x) or 'none listed'}. "
            f"{len(r.get('steps', []))} step(s).")


def h_mymeal_whats_for_dinner(gid, date=""):
    from datetime import date as _date

    from .integrations import mymeal_get
    # Local date on purpose: a meal plan is keyed to the household's day, not UTC.
    day = (date or "").strip() or _date.today().isoformat()  # noqa: DTZ011
    res = mymeal_get("/api/v1/mealplans", {"start": day, "end": day})
    if not res.get("reachable"):
        return _mm_unavailable(res)
    entries = _mm_items(res)
    if not entries:
        return f"Nothing planned in myMeal for {day}."
    meals = "; ".join(
        f"{e.get('mealType', 'meal')}: "
        f"{(e.get('recipe') or {}).get('name') or e.get('title') or '?'}"
        for e in entries)
    return f"myMeal plan for {day}: {meals}"


def h_mymeal_plan_meal(gid, recipe, date="", meal_type="dinner"):
    from datetime import date as _date

    from .integrations import mymeal_get, mymeal_post
    # Local date on purpose: a meal plan is keyed to the household's day, not UTC.
    day = (date or "").strip() or _date.today().isoformat()  # noqa: DTZ011
    body = {"date": day, "mealType": meal_type or "dinner"}
    items = _mm_items(mymeal_get("/api/v1/recipes", {"q": recipe}))
    if items:
        body["recipeId"] = items[0].get("id")
        title = items[0].get("name", recipe)
    else:
        body["title"] = recipe
        title = recipe
    res = mymeal_post("/api/v1/mealplans", body)
    if not res.get("reachable"):
        return _mm_unavailable(res), None
    entry = res.get("data") or {}
    undo = ({"op": "delete_mymeal_mealplan", "entryId": entry["id"]}
            if entry.get("id") else None)
    return f"Planned {title} for {body['mealType']} on {day} in myMeal.", undo


def h_mymeal_add_recipe(gid, name, ingredients=None, steps=None):
    from .integrations import mymeal_post
    body = {"name": name}
    if ingredients:
        body["ingredients"] = [{"display": str(x)} for x in ingredients]
    if steps:
        body["steps"] = [{"text": str(x)} for x in steps]
    res = mymeal_post("/api/v1/recipes", body)
    if not res.get("reachable"):
        return _mm_unavailable(res), None
    r = res.get("data") or {}
    undo = ({"op": "delete_mymeal_recipe", "recipeId": r["id"]}
            if r.get("id") else None)
    return f"Added recipe '{name}' to myMeal.", undo


def h_mymeal_shopping_add(gid, item, quantity=None, unit=""):
    from .integrations import mymeal_post
    list_id = _mm_default_list_id()
    if not list_id:
        return "myMeal isn't reachable to add to its shopping list.", None
    payload = {"display": item}
    if quantity is not None:
        payload["quantity"] = quantity
    if unit:
        payload["unit"] = unit
    res = mymeal_post(f"/api/v1/shopping-lists/{list_id}/items", payload)
    if not res.get("reachable"):
        return _mm_unavailable(res), None
    it = res.get("data") or {}
    undo = ({"op": "delete_mymeal_shopping", "itemId": it["id"]}
            if it.get("id") else None)
    return f"Added '{item}' to myMeal's shopping list.", undo


_MYMEAL_TOOLS = {
    "mymeal_list_recipes": (
        h_mymeal_list_recipes,
        {"type": "object", "properties": {"query": {"type": "string"}}},
        "List recipes in myMeal (optionally filtered by a keyword)."),
    "mymeal_get_recipe": (
        h_mymeal_get_recipe,
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"]},
        "Get a myMeal recipe's ingredients and step count by name."),
    "mymeal_whats_for_dinner": (
        h_mymeal_whats_for_dinner,
        {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD; default today"}}},
        "Show what's planned to eat in myMeal on a date."),
    "mymeal_plan_meal": (
        h_mymeal_plan_meal,
        {"type": "object", "properties": {
            "recipe": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD; default today"},
            "meal_type": {"type": "string",
                          "description": "breakfast/lunch/dinner/snack"}},
         "required": ["recipe"]},
        "Add a meal to the myMeal plan for a date (links a recipe by name if it exists)."),
    "mymeal_add_recipe": (
        h_mymeal_add_recipe,
        {"type": "object", "properties": {
            "name": {"type": "string"},
            "ingredients": {"type": "array", "items": {"type": "string"}},
            "steps": {"type": "array", "items": {"type": "string"}}},
         "required": ["name"]},
        "Create a new recipe in myMeal (name, optional ingredient lines and steps)."),
    "mymeal_shopping_add": (
        h_mymeal_shopping_add,
        {"type": "object", "properties": {
            "item": {"type": "string"}, "quantity": {"type": "number"},
            "unit": {"type": "string"}},
         "required": ["item"]},
        "Add an item to myMeal's shopping list."),
}
_MYMEAL_MUTATING = {"mymeal_plan_meal", "mymeal_add_recipe", "mymeal_shopping_add"}
_MYMEAL_READONLY_LABELS = {
    "mymeal_list_recipes": "Listed myMeal recipes",
    "mymeal_get_recipe": "Read a myMeal recipe",
    "mymeal_whats_for_dinner": "Checked the myMeal plan",
}


def _active_tools():
    """Base Edibl tools, plus the myMeal bridge only when myMeal is connected —
    so standalone Edibl is byte-for-byte unchanged."""
    if _mymeal_connected():
        return {**TOOLS, **_MYMEAL_TOOLS}
    return TOOLS


class ToolError(Exception):
    """A tool failure whose message is safe to show the model and the user."""


def _run_tool(gid, name, args, actions):
    fn = _active_tools().get(name)
    if not fn:
        return f"Unknown tool: {name}"
    try:
        result = fn[0](gid, **(args or {}))
    except ToolError as exc:
        db.session.rollback()
        return f"Tool error: {exc}"
    except Exception:  # noqa: BLE001 — the model gets a fixed message, not exc text
        # The text goes to the external LLM provider and may reach the user; a
        # driver error can echo a DSN. The real exception is logged here.
        _LOGGER.exception("tool %s failed", name)
        db.session.rollback()
        return ("Tool error: that action failed unexpectedly. "
                "Tell the user it didn't work and to try again.")
    # Mutating handlers return (text, undo); read-only ones return just text.
    if isinstance(result, tuple):
        text, undo = result
    else:
        text, undo = result, None
    if name in _MUTATING or name in _MYMEAL_MUTATING:
        label = text
    else:
        label = (_READONLY_LABELS.get(name) or _MYMEAL_READONLY_LABELS.get(name)
                 or name.replace("_", " "))
    actions.append({"tool": name, "label": (label or "")[:160],
                    "undoable": undo is not None, "undo": undo})
    return text


# --------------------------------------------------------------------------- #
# Undo — reverse a single tool call the chat made. Everything is group-scoped;
# the ops only reach the same CRUD the caller already has, so a client-held undo
# descriptor grants no new powers.
# --------------------------------------------------------------------------- #
def _parse_iso(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "").replace("+00:00", ""))
    except (ValueError, TypeError):
        return None


def _owned(model, obj_id, gid):
    obj = db.session.get(model, obj_id) if obj_id else None
    return obj if (obj and obj.group_id == gid) else None


def _safe_undo_id(value):
    """An id that goes into a sibling URL path segment must be a plain id —
    never a path. Reject `/`, `..`, `?` and `#` so a client-supplied descriptor
    cannot smuggle a different resource (or query) into the request."""
    s = str(value or "")
    if not s or len(s) > 64:
        return None
    return s if not any(c in s for c in ("/", "..", "?", "#", "\\")) else None


def apply_undo(gid, undo):
    """Reverse one action. Returns a short human message."""
    op = (undo or {}).get("op")
    if op == "delete_lot":  # undo an add
        s = _owned(StockLot, undo.get("lotId"), gid)
        if not s:
            return "Nothing to undo — the added item is already gone."
        name = s.product.name if s.product else "item"
        db.session.delete(s)
        db.session.commit()
        return f"Undone — removed the {name} that was added."
    if op == "restore_lot":  # undo an edit
        s = _owned(StockLot, undo.get("lotId"), gid)
        if not s:
            return "Nothing to undo — that item no longer exists."
        f = undo.get("fields") or {}
        s.quantity = f.get("quantity", s.quantity)
        s.unit = f.get("unit", s.unit)
        s.location_id = f.get("location_id")
        s.storage_method = f.get("storage_method", s.storage_method)
        s.state = f.get("state", s.state)
        s.source = f.get("source", s.source)
        s.notes = f.get("notes", s.notes)
        s.expiry_date = _parse_iso(f.get("expiry_date"))
        s.expiry_estimated = bool(f.get("expiry_estimated"))
        s.finished = bool(f.get("finished"))
        db.session.commit()
        return "Undone — the edit was reverted."
    if op == "recreate_lot":  # undo a delete
        lot = undo.get("lot") or {}
        product = _owned(Product, lot.get("product_id"), gid) or _resolve_product(
            gid, lot.get("name"), lot.get("category", "other"),
            lot.get("family", ""))
        s = StockLot(
            product_id=product.id, location_id=_find_location(gid, lot.get("location")),
            quantity=float(lot.get("quantity") or 1), unit=lot.get("unit") or "count",
            storage_method=lot.get("storage_method") or "refrigerated",
            state=lot.get("state") or "", source=lot.get("source") or "",
            notes=lot.get("notes") or "", purchase_date=_parse_iso(lot.get("purchase_date")),
            expiry_date=_parse_iso(lot.get("expiry_date")),
            expiry_estimated=bool(lot.get("expiry_estimated")),
            attrs=lot.get("attrs") or {}, group_id=gid)
        db.session.add(s)
        db.session.commit()
        return f"Undone — restored {lot.get('name') or 'the removed item'}."
    if op == "reverse_event":  # undo via the ledger (append-only, idempotent)
        ev = _owned(InventoryEvent, undo.get("eventId"), gid)
        if not ev:
            return "Nothing to undo — that action is already reversed."
        res = reverse_event(ev, actor_user_id=None, source_app="assistant")
        return f"Undone — {res.summary.lower()}."
    if op == "unconsume":  # undo a record_consumption (legacy descriptor)
        s = _owned(StockLot, undo.get("lotId"), gid)
        if s:
            s.quantity = round((s.quantity or 0) + float(undo.get("amount") or 0), 4)
            if s.quantity > 0:
                s.finished = False
        ev = _owned(ConsumptionEvent, undo.get("eventId"), gid)
        if ev:
            db.session.delete(ev)
        db.session.commit()
        return "Undone — put it back and removed the consumption record."
    if op == "restore_families":  # undo group_products
        for ch in (undo.get("changes") or []):
            p = _owned(Product, ch.get("productId"), gid)
            if p is not None:
                p.family = ch.get("prevFamily", "") or ""
        db.session.commit()
        return "Undone — restored the previous grouping."
    if op == "restore_staple":  # undo set_staple
        p = _owned(Product, undo.get("productId"), gid)
        if p is not None:
            f = undo.get("fields") or {}
            p.staple = bool(f.get("staple"))
            p.reorder_threshold = f.get("reorder_threshold")
            db.session.commit()
            from .core_items import safe_sync
            safe_sync(gid, product_id=p.id)
        return "Undone — reverted the staple change."
    if op == "restore_same_food":  # undo remember_same_food
        from . import food_answers
        p = _owned(Product, undo.get("productId"), gid)
        before = undo.get("before")
        if p is None:
            return "Nothing to undo — that product no longer exists."
        need = str(undo.get("need") or "")
        if not food_answers.is_now(p, need, undo.get("counts")):
            return "Nothing was undone — it was answered again since. Look at the product's page."
        try:
            food_answers.restore(p, need, before if isinstance(before, dict) else None,
                                 undo.get("counts"))
        except food_answers.Refused:          # a yes to something that differs: ask again
            food_answers.forget(p, need)
        return "Undone — Edibl goes by what it knew before."
    if op == "restore_area_desc":  # undo describe_area
        from ..models import Location
        loc = _owned(Location, undo.get("locationId"), gid)
        if loc is not None:
            loc.description = undo.get("prev") or ""
            db.session.commit()
        return "Undone — reverted the area description."
    if op == "delete_shopping":  # undo add_to_shopping_list
        i = _owned(ShoppingItem, undo.get("itemId"), gid)
        if i:
            db.session.delete(i)
            db.session.commit()
            return "Undone — removed it from the shopping list."
        return "Nothing to undo — already gone."
    # Cross-app undo (myMeal) — reverse by DELETE through the sibling client.
    if op in ("delete_mymeal_mealplan", "delete_mymeal_recipe", "delete_mymeal_shopping"):
        from .integrations import mymeal_delete
        raw_id = {
            "delete_mymeal_mealplan": undo.get("entryId"),
            "delete_mymeal_recipe": undo.get("recipeId"),
            "delete_mymeal_shopping": undo.get("itemId"),
        }[op]
        # The descriptor arrives VERBATIM from the client body, and this request
        # runs with the full-scope myMeal integration token — so the id must be
        # a plain path segment, never a path. Without this, "1/../<anything>"
        # steered an authenticated DELETE at any myMeal endpoint. Ported from
        # myMeal's _safe_id (chat.py), which shipped with this guard from day
        # one; Edibl was the missed sibling.
        safe_id = _safe_undo_id(raw_id)
        if safe_id is None:
            return "Nothing to undo — that undo reference is not valid."
        path = {
            "delete_mymeal_mealplan": f"/api/v1/mealplans/{safe_id}",
            "delete_mymeal_recipe": f"/api/v1/recipes/{safe_id}",
            "delete_mymeal_shopping": f"/api/v1/shopping-lists/items/{safe_id}",
        }[op]
        res = mymeal_delete(path)
        if res.get("reachable"):
            return "Undone — reverted that change in myMeal."
        return "Couldn't reach myMeal to undo that change."
    return "Nothing to undo."


# --------------------------------------------------------------------------- #
# Provider config
# --------------------------------------------------------------------------- #
# (base URL, model). Home Assistant reuses its own configured conversation agent via
# the Supervisor API (no separate LLM config; requires homeassistant_api on the
# add-on), at a fixed address: see _finish_cfg.
_DEFAULTS = {p: (VENDOR_URLS[p], model) for p, model in (
    ("ollama", "llama3.1"), ("openai", openai_models.DEFAULT_MODEL),
    ("anthropic", "claude-opus-4-8"), ("homeassistant", ""))}


class KeyWithheld(GuardRejected):
    """The endpoint refused us and a key exists that was not sent to it.
    A GuardRejected: like a refused URL it is a configuration problem every
    later call hits too, so a job must fail with it rather than skip the item."""

    code = "credential_withheld"


class ModelNotFound(GuardRejected):
    """The provider answered that it has no such model. A GuardRejected for the same
    reason as KeyWithheld. ``str()`` is for the person and quotes nothing upstream."""

    code = "model_not_found"


CHAT_MODEL_SETTING = "Settings → Chat assistant → Model"
JOB_MODEL_SETTING = "Settings → AI for background tasks"


def _default_model(provider, base_url):
    if provider == "openai":
        return openai_models.default_model(base_url)
    return _DEFAULTS.get(provider, ("", ""))[1]


def _shut_down(cfg) -> bool:
    return cfg["provider"] == "openai" and openai_models.is_shut_down(
        cfg.get("model"), cfg.get("base_url"))


def shutdown_notice(cfg) -> dict | None:
    """For the settings page, when OpenAI is shutting the chosen model down: what to
    say, and the model to use instead."""
    if not _shut_down(cfg):
        return None
    return {"use": openai_models.DEFAULT_MODEL,
            "text": f"OpenAI's shutdown date for {cfg['model']} is "
                    f"{openai_models.SHUTDOWN_DATE}. After that, AI features that use it "
                    "stop working."}


# "The model `x` does not exist" (OpenAI, vLLM), "model 'x' not found" (Ollama) and
# "model: x" (Anthropic), but not a path with "/models/" in it.
_NO_MODEL = re.compile(r"^model: \S|(?<![/\w])model:?\s+\S+\s+(?:does not exist|not found)", re.I)


def _says_no_such_model(response) -> bool:
    if response.request.method != "POST" or response.status_code not in (400, 403, 404):
        return False
    response.read()
    try:
        body = response.json()
        error = body.get("error") or body              # vLLM may send it flat
    except (ValueError, AttributeError):
        return False
    if isinstance(error, dict):
        if error.get("code") in ("model_not_found", "DeploymentNotFound"):   # OpenAI, Azure
            return True
        error = error.get("message")
    error = str(error or "")
    return ("invalid model name" in error.lower()      # LiteLLM, with a 400
            or response.status_code == 404 and bool(_NO_MODEL.search(error)))


def _no_such_model(cfg) -> str:
    model = cfg.get("model") or ""
    openai = cfg["provider"] == "openai" and openai_models.asks_openai(cfg["base_url"])
    if _shut_down(cfg):
        why = f"OpenAI's shutdown date for it is {openai_models.SHUTDOWN_DATE}."
    else:
        why = "It may be shut down, mistyped or not open to your key."
    return (f"{server_name(cfg['base_url'])} has no model “{model}”. {why} Choose "
            f"{openai_models.DEFAULT_MODEL if openai and model != openai_models.DEFAULT_MODEL else 'another model'}"
            f" in {cfg.get('model_setting') or CHAT_MODEL_SETTING}.")


def _failure_reply(provider, exc) -> str:
    """What chat says when the provider failed."""
    if isinstance(exc, ModelNotFound):
        return str(exc)
    return (f"The '{provider}' assistant is unreachable "
            f"({safe_upstream_detail(exc)}). {_PROVIDER_ERROR_HINT}")


def _unused_key(cfg):
    """Why a key we hold is not used for this request, or ""."""
    if cfg.get("key_server"):
        return (f"The saved API key is for {cfg['key_server']}, so it is not sent to "
                f"{server_name(cfg['base_url'])}. Enter the key for this server in Settings")
    if cfg.get("key_unconfirmed"):
        return ("An API key saved by an earlier version is not used until you confirm "
                "or re-enter it in Settings")
    if cfg.get("env_key_withheld"):
        return ("The key in the server's configuration is only sent to the base URL "
                "configured with it; if this server needs one, enter a key for this base "
                "URL next to it in Settings")
    return ""


def _operator_base_url(c):
    """Where the operator's LLM_API_KEY belongs: the configured base URL, or the
    configured provider's built-in default when none is set ("" = nowhere)."""
    provider = c.get("LLM_PROVIDER") or ""
    if provider == "homeassistant":
        return HA_CORE_URL
    return c.get("LLM_BASE_URL") or _DEFAULTS.get(provider, ("", ""))[0]


def _finish_cfg(cfg):
    """Last step of every LLM config: attach an OPERATOR credential, or don't.

    The Home Assistant provider takes no household key: one stored for another
    vendor would reach the Supervisor in place of its token.

    Callers put only a household-saved or per-request key in ``api_key``
    (ai_connections.resolve). The base URL may be one any household owner typed — with open registration, any
    registrant — so the operator's secrets are added here, by destination:

    - LLM_API_KEY only when the final base URL is the operator's own;
    - the add-on's Supervisor token only for the Home Assistant provider, whose
      base URL is always HA_CORE_URL (a stored / env / per-run one is ignored;
      the settings endpoints refuse one at save time).

    ``env_key_withheld`` records that a key exists but was not sent, so a 401/403
    can say what to do about it (_llm_client). Returns cfg.
    """
    c = current_app.config
    if cfg["provider"] == "homeassistant":
        cfg["base_url"], cfg["api_key"] = HA_CORE_URL, ""
    cfg["env_key_withheld"] = False
    env_key = c.get("LLM_API_KEY") or ""
    if cfg["provider"] and not cfg["api_key"]:
        if env_key and same_base_url(cfg["base_url"], _operator_base_url(c)):
            cfg["base_url"], cfg["api_key"] = _operator_base_url(c), env_key
        elif cfg["provider"] == "homeassistant":
            cfg["api_key"] = os.environ.get("SUPERVISOR_TOKEN", "")
        else:
            cfg["env_key_withheld"] = bool(env_key)
    if cfg["api_key"]:
        cfg["key_server"], cfg["key_unconfirmed"] = "", False
    return cfg


def _llm_overrides(gid=None):
    """UI-set (persisted) overrides for a household. Pass ``gid`` explicitly from a
    background job — the worker has an app context but NO request, so there is no
    current group and ``current_group()`` would raise. In a request, ``gid=None``
    resolves the current group; with no request and no gid there are simply no
    overrides. A real DB error is deliberately NOT swallowed (that catch-all is what
    silently hid per-group job config)."""
    from .settings import get_llm_overrides
    if gid is None:
        from flask import g, has_request_context
        if not (has_request_context() and getattr(g, "current_group", None)):
            return {}
        gid = g.current_group.id
    return get_llm_overrides(gid)


def _assert_base_url_ok(cfg, base_url=None,
                        refused="refusing to reach that base URL") -> None:
    """SSRF guard at the point of USE for the LLM base URL.

    The decision itself lives in url_guard.llm_url_ok; this helper applies it and
    raises when the host is refused. llm_url_ok runs at save-time, in list_models
    and in job opts — but the chat and completion paths built cfg via _cfg()
    (which reads LLM_BASE_URL / add-on options directly) and posted to it with
    the API key attached, never checking. An env/options link-local value
    therefore bypassed every other guard. Runs on every outbound call. Empty
    base_url (the homeassistant provider uses the Supervisor) is allowed by
    llm_url_ok.

    ``base_url`` overrides ``cfg["base_url"]`` (the async per-run AI server opt);
    ``refused`` names the refused target in the error, for that context.
    """
    from .url_guard import llm_url_ok
    url = base_url if base_url is not None else (cfg.get("base_url") or "")
    # A blank value falls back to the provider's default base URL, so check
    # that default rather than waving the blank through (from #107).
    url = url or _DEFAULTS.get(cfg.get("provider") or "", ("", ""))[0]
    ok, err = llm_url_ok(url,
                         allow_insecure_lan=cfg.get("allow_insecure_lan", False))
    if not ok:
        # A refused endpoint is a security-relevant event, so it leaves the
        # structured metric trail (log line + ring) before failing closed.
        try:
            record("url_guard", ok=False, reason=err)
        except Exception:  # noqa: BLE001 - metrics must never mask the guard's refusal
            pass
        raise GuardRejected(f"{refused}: {err}")


def _usage_of(data, provider):
    """(prompt, completion) token counts from ONE provider response — openai-style
    ``usage.prompt_tokens/completion_tokens``, anthropic ``usage.input_tokens/
    output_tokens``, ollama ``prompt_eval_count/eval_count``. A provider that
    reports nothing (or reports garbage) yields (0, 0): the call is still
    metered, never dropped. Coerced with ``ai_usage._nonneg`` so the figures
    surfaced here and the figures the ledger stores can never diverge."""
    if provider == "ollama":
        return (ai_usage._nonneg(data.get("prompt_eval_count")),
                ai_usage._nonneg(data.get("eval_count")))
    usage = data.get("usage") or {}
    if provider == "anthropic":
        return (ai_usage._nonneg(usage.get("input_tokens")),
                ai_usage._nonneg(usage.get("output_tokens")))
    return (ai_usage._nonneg(usage.get("prompt_tokens")),
            ai_usage._nonneg(usage.get("completion_tokens")))


def _meter(cfg, purpose, prompt_tokens, completion_tokens):
    """Ledger ONE billed provider round into the household's daily AI-usage
    table (services/ai_usage). ``record()`` never raises by contract, but a
    meter must not be able to break the chat response — or masquerade as a
    provider failure — so anything it raises here is logged and swallowed."""
    try:
        ai_usage.record(cfg.get("gid"), purpose,
                        cfg.get("provider") or "", cfg.get("model") or "",
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens)
    except Exception:  # noqa: BLE001 — metering is diagnostic, never load-bearing
        _LOGGER.warning("ai_usage: metering failed (purpose=%s)", purpose,
                        exc_info=True)


# Redirect hops an LLM call follows before giving up (httpx's default is 20).
_LLM_MAX_REDIRECTS = 5


def _llm_target(cfg):
    """Resolve + guard the LLM base URL into a connectable :class:`ResolvedTarget`.

    The single producer behind ``_llm_client``: the policy decision is
    ``url_guard.llm_url_ok`` (enforced on every entry point via
    ``_assert_base_url_ok``), and this gate resolves the host and strips
    credentials so the client is built only from what the guard approved. A
    refusal here means no client — and no API key — is ever constructed.
    """
    try:
        return resolve_and_guard(cfg.get("base_url") or "", kind="llm")
    except OutboundRefused as e:
        raise ValueError(f"refusing to reach that base URL: {e}") from e


@contextmanager
def _llm_client(timeout, cfg):
    """httpx client for the LLM endpoints, under the consolidated redirect policy.

    Redirects are followed (a provider may answer with a 3xx to another path or
    host), and the policy hook re-runs the URL guard + drops credential headers on
    every hop — see app/services/url_guard.llm_hop_hook. The initial hop is the
    configured base URL; each followed hop is re-validated against it. The owner
    opt-in the base URL was checked with is carried through, so an allowed
    plain-HTTP LAN base URL is not refused by its own hop check.

    The Home Assistant provider follows none: its request carries the Supervisor
    token, and /core has no reason to send it to another Supervisor path.

    A connect failure (refused, TLS handshake, connect timeout) to the allowed
    endpoint becomes :class:`EndpointUnreachable` (code ``connect_failed``) with
    a scrubbed reason (from #114): one attempt, no retry. httpx maps connect-phase
    socket and TLS errors to ConnectError / ConnectTimeout, but a raw
    :class:`ssl.SSLError` or :class:`TimeoutError` escaping its mapping on that leg
    is the same failure and is caught here too; read-phase errors keep their own
    type (ReadTimeout is not a TimeoutError).
    """
    import httpx

    from .url_guard import EndpointUnreachable, llm_hop_hook

    def _explain_withheld_key(response):
        if response.status_code in (401, 403) and _unused_key(cfg):
            raise KeyWithheld(f"the endpoint refused the request. {_unused_key(cfg)}")

    def _explain_missing_model(response):
        if _says_no_such_model(response):
            raise ModelNotFound(_no_such_model(cfg))

    extra = cfg.get("event_hooks") or {}     # a caller's own (services/food_web_search)
    # Connect gate: the base URL becomes a ResolvedTarget (policy-checked, host
    # resolved, credentials stripped) before any client that carries the API key.
    target = _llm_target(cfg)
    with client_for(
        target,
        timeout=timeout,
        follow_redirects=cfg["provider"] != "homeassistant",
        max_redirects=_LLM_MAX_REDIRECTS,
        event_hooks={"request": [llm_hop_hook(
                         cfg["base_url"],
                         allow_insecure_lan=cfg.get("allow_insecure_lan", False)),
                         *extra.get("request", ())],
                     "response": [_explain_withheld_key, *extra.get("response", ()),
                                  _explain_missing_model]},     # reads the body: last
    ) as client:
        try:
            yield client
        except (httpx.ConnectError, httpx.ConnectTimeout, ssl.SSLError,
                TimeoutError) as exc:
            reason = safe_upstream_detail(exc)
            _LOGGER.warning("LLM endpoint connect failed: %s", reason)
            raise EndpointUnreachable(
                f"could not connect to the LLM endpoint ({reason})") from exc


def _chosen_model(ov):
    """The chat model somebody set, or "" for the default."""
    return ov.get("llm_model") or current_app.config.get("LLM_MODEL") or ""


def _cfg(gid=None):
    """Effective config: UI overrides > add-on/env > provider default. Pass ``gid``
    from a background job so it honours that group's UI-configured provider (the
    worker has no request context). The resolved group id rides along on the cfg
    (``gid`` key) so usage-metering sites can ledger against the right household
    — None when there is no request and no gid (record() skips those)."""
    if gid is None:
        from flask import g, has_request_context
        if has_request_context() and getattr(g, "current_group", None):
            gid = g.current_group.id
    c = current_app.config
    ov = _llm_overrides(gid)
    provider = ov.get("llm_provider") or c.get("LLM_PROVIDER") or ""
    conn = resolve(ov, "chat", provider)
    return _finish_cfg({
        "provider": provider,
        **conn,
        "model": _chosen_model(ov) or _default_model(provider, conn["base_url"]),
        "agent_id": ov.get("llm_agent_id") or c.get("LLM_AGENT_ID") or "",
        "timeout": c.get("LLM_TIMEOUT", 60),
        "max_steps": c.get("LLM_MAX_STEPS", 6),
        # Owner opt-in for plain-HTTP LAN base URLs. Carried on the cfg so every
        # guard site (assert/job_cfg/_fetch_models) reads it the same way it
        # reads the base URL — current_app.config works in worker threads too
        # (app context, no request).
        "allow_insecure_lan": c.get("LLM_ALLOW_INSECURE_LAN", False),
        # Household this cfg serves — the ledger key for usage metering.
        "gid": gid,
    })


def job_cfg(gid, kind, opts=None):
    """Effective config for a background job of ``kind`` (enrich / categorize /
    cluster). Precedence: per-run ``opts`` (provider/model) > the stored async
    preference for the kind > the chat provider.

    The server and key are the area's own connection for that provider, else the
    chat connection for it (ai_connections.resolve); an area set to "same as chat"
    uses chat's. Local Ollama needs no key; Home Assistant uses its Supervisor
    token."""
    from .settings import job_override
    opts = {k: str(v or "").strip() for k, v in (opts or {}).items()
            if k in ("provider", "model", "baseUrl", "apiKey")}
    base = _cfg(gid)   # honour this group's UI-configured provider in the worker
    # gid is passed explicitly: jobs run in the worker thread, which has an app
    # context but NO request, so current_group() would raise and the preference
    # (per-group, no env fallback) would be silently dropped.
    pref = job_override(gid, kind)
    provider = opts.get("provider") or pref["provider"] or base["provider"]
    cfg = dict(base, provider=provider)
    model = opts.get("model") or pref["model"]
    if model:
        cfg["model"] = model
    if opts.get("model"):
        cfg["model_setting"] = "the model field of this run"
    elif pref["model"] or pref["provider"]:
        cfg["model_setting"] = JOB_MODEL_SETTING
    if not (opts.get("provider") or pref["provider"] or opts.get("baseUrl")
            or opts.get("apiKey")):
        return cfg      # same as chat
    ov = _llm_overrides(gid)
    cfg.update(resolve(ov, pref["area"] if pref["provider"] else "chat",
                       provider, opts.get("baseUrl") or None, opts.get("apiKey", "")))
    if not model:       # chat's choice is for chat's provider; the default, for this server
        cfg["model"] = ((provider == base["provider"] and _chosen_model(ov))
                        or _default_model(provider, cfg["base_url"]))
    # Validated at the point of USE: a URL can also arrive through per-run opts,
    # which never pass the settings endpoint's guard. The owner opt-in comes from
    # the chat cfg (_cfg()), not from the per-run opts.
    _assert_base_url_ok(cfg, refused="the async AI server URL is not allowed")
    return _finish_cfg(cfg)


def _ollama_headers(cfg):
    """Ollama now supports auth (e.g. Ollama cloud / a secured instance). Send the
    key as a bearer token when one is configured."""
    h = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        h["Authorization"] = f"Bearer {cfg['api_key']}"
    return h


_PROVIDERS = ("ollama", "openai", "anthropic", "homeassistant")
# Providers that support function/tool calling (full chat CRUD). Home Assistant's
# conversation API cannot expose Edibl's tools, so it's completion-only.
_TOOL_PROVIDERS = ("ollama", "openai", "anthropic")

SETUP_MESSAGE = (
    "The chat assistant needs an LLM. Open Settings → AI and set a provider — "
    "ollama, openai, or anthropic — with its base URL, key, and model (e.g. a "
    "local Ollama at http://homeassistant.local:11434 with model llama3.1). "
    "Headless installs can use the add-on options or EDIBL_LLM_PROVIDER instead."
)

# Shared tail for provider-error replies (run_chat / run_chat_stream): point at
# the in-app Settings → AI surface first so the two call sites cannot drift.
_PROVIDER_ERROR_HINT = (
    "Check the base URL and model in Settings → AI, or in the add-on options "
    "for headless setups."
)


def config_public():
    cfg = _cfg()
    enabled = cfg["provider"] in _PROVIDERS
    return {"enabled": enabled, "provider": cfg["provider"] or "none",
            "model": cfg["model"] if enabled else None,
            # Whether the provider can run Edibl's tools (full chat CRUD) vs
            # completion-only (Home Assistant conversation relay + extraction).
            "tools": cfg["provider"] in _TOOL_PROVIDERS,
            "setup": None if enabled else SETUP_MESSAGE}


PROVIDER_CHOICES = ("", "ollama", "openai", "anthropic", "homeassistant")


def settings_public(gid=None):
    """Editable assistant settings for the UI: what's set here (overrides) plus the
    effective provider and whether an API key is on file. Never returns the key.
    ``gid`` is optional — without one the current request's household is used."""
    from .settings import (AI_USAGE_KEEP_DAYS_DEFAULT, get_ai_budget,
                           get_ai_prices, get_ai_usage_keep_days)
    cfg = _cfg(gid)
    ov = _llm_overrides(gid)
    env_provider = current_app.config.get("LLM_PROVIDER") or ""
    source = "ui" if ov.get("llm_provider") else ("addon" if env_provider else "none")

    # What is saved for every provider, so the form shows the selected one's at once.
    connections = {}
    for p in VENDORS:
        eff = _finish_cfg({"provider": p, **resolve(ov, "chat", p)})
        connections[p] = {**connection_view(ov, "chat", p), "hasKey": bool(eff["api_key"]),
                          "envKeyWithheld": eff["env_key_withheld"]}
    return {
        "provider": cfg["provider"] or "",
        "baseUrl": connections.get(cfg["provider"], {}).get("baseUrl", ""),
        "connections": connections,
        # Owner-level opt-in for plain-HTTP LAN base URLs (Data.vue's AI card
        # shows it next to the base URL field). Not a UI-editable setting: it
        # is an env/add-on option, read-only here.
        "allowInsecureLan": bool(current_app.config.get("LLM_ALLOW_INSECURE_LAN", False)),
        "model": ov.get("llm_model", ""),
        "modelNotice": shutdown_notice(cfg),
        # Show the effective agent id so an add-on/env value is visible in the UI
        # (not only a UI override) — the two config surfaces then agree.
        "agentId": ov.get("llm_agent_id") or current_app.config.get("LLM_AGENT_ID", ""),
        "hasApiKey": bool(cfg["api_key"]),
        # The server's configuration has a key, but it is not used for this URL.
        "envKeyWithheld": cfg["env_key_withheld"],
        "hasKeys": {p: v["hasKey"] for p, v in connections.items()},
        "enabled": cfg["provider"] in _PROVIDERS,
        "tools": cfg["provider"] in _TOOL_PROVIDERS,
        "source": source,
        "providers": list(PROVIDER_CHOICES),
        # Ollama supports an optional key; openai/anthropic require one.
        "needsKey": {"openai": True, "anthropic": True, "ollama": False,
                     "homeassistant": False},
        "canListModels": {"ollama": True, "openai": True, "anthropic": True,
                          "homeassistant": False},
        "defaults": {p: {"baseUrl": b, "model": _default_model(
                         p, connections.get(p, {}).get("baseUrl") or default_url(p))}
                     for p, (b, _) in _DEFAULTS.items()},
        # AI usage settings the usage panel loads: the daily token budget (None =
        # unset), the per-provider price table ($/1M tokens, {} = none set), and
        # the ledger retention in days (default 365; 0 = keep forever). None of
        # them is a secret; all are per-household.
        "dailyBudgetTokens": (get_ai_budget(cfg["gid"]) if cfg["gid"] else None),
        "tokenPrices": (get_ai_prices(cfg["gid"]) if cfg["gid"] else {}),
        "aiUsageKeepDays": (get_ai_usage_keep_days(cfg["gid"])
                            if cfg["gid"] else AI_USAGE_KEEP_DAYS_DEFAULT),
    }


# Sentinel for save_settings' budget/price kwargs: tells "this save did not
# carry the field" (leave the stored value alone — the provider form saves often
# and must not clobber them) apart from "clear it" (None / {}).
_UNSET = object()


def save_settings(gid, provider=None, base_url=None, api_key=None, model=None,
                  agent_id=None, confirm_key=False, daily_budget_tokens=_UNSET,
                  token_prices=_UNSET):
    """Persist UI overrides for the chat provider, then return the new view.
    ``daily_budget_tokens`` (int; None clears) and ``token_prices`` (dict; {}
    clears) are applied only when the endpoint actually received them."""
    from .settings import set_ai_budget, set_ai_prices, set_llm
    set_llm(gid, provider=provider, base_url=base_url, api_key=api_key,
            model=model, agent_id=agent_id, confirm_key=confirm_key)
    if daily_budget_tokens is not _UNSET:
        set_ai_budget(gid, daily_budget_tokens)
    if token_prices is not _UNSET:
        set_ai_prices(gid, token_prices)
    return settings_public(gid)


def reset_settings(gid):
    """Clear the UI overrides so the assistant falls back to the add-on/env
    config (source becomes 'addon'/'none' again). The AI budget, price table,
    and ledger retention are usage settings, not provider overrides — they
    survive a reset."""
    from .settings import clear_llm
    clear_llm(gid)
    return settings_public(gid)


def _fetch_models(cfg):
    """Query the provider for its available models. Best-effort; raises on error."""
    p = cfg["provider"]
    # Validate at the point of USE, before any HTTP client exists: the /assistant
    # settings endpoint guards what it saves, but a base URL supplied through the
    # environment or the add-on options never passes through there. HTTPS stays
    # the secure default; loopback is the single-box install; a plain-HTTP
    # private-LAN server (the common self-hosted Ollama case) needs the owner
    # opt-in; link-local — the cloud metadata endpoint — is always refused.
    _assert_base_url_ok(cfg)

    with _llm_client(min(cfg["timeout"], 15), cfg) as client:
        if p == "ollama":
            r = client.get(cfg["base_url"] + "/api/tags", headers=_ollama_headers(cfg))
            r.raise_for_status()
            return sorted(m["name"] for m in r.json().get("models", []) if m.get("name"))
        if p == "openai":
            h = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}
            r = client.get(cfg["base_url"] + "/models", headers=h)
            r.raise_for_status()
            return sorted(m["id"] for m in r.json().get("data", []) if m.get("id"))
        if p == "anthropic":
            h = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
            r = client.get(cfg["base_url"] + "/v1/models", headers=h)
            r.raise_for_status()
            return sorted(m["id"] for m in r.json().get("data", []) if m.get("id"))
    return []


def _resolve_llm_cfg(provider, base_url, api_key, saved, area="chat"):
    """Effective config for the Settings form's values — shared by list_models and
    test_connection, so the Test-connection verdict probes exactly what the model
    picker would reach, and both what chat / the job area would use after a save.
    ``base_url`` None means the saved one, "" the default. ``saved`` is _cfg()."""
    return _finish_cfg({
        "provider": provider,
        **resolve(_llm_overrides(), area, provider, base_url, api_key or ""),
        "timeout": saved["timeout"],
        "allow_insecure_lan": saved.get("allow_insecure_lan", False),
    })


def list_models(provider=None, base_url=None, api_key=None, area="chat"):
    """List models available on the (optionally overridden) provider — lets the UI
    populate a model picker before saving. A job ``area`` with no provider is "same
    as chat". Returns {models, provider, error?}."""
    if not provider:
        area, base_url = "chat", base_url or None
    saved = _cfg()
    provider = provider or saved["provider"]
    if provider not in _PROVIDERS:
        return {"models": [], "provider": provider or "none", "error": "no provider set"}
    cfg = _resolve_llm_cfg(provider, base_url, api_key, saved, area)
    if provider == "homeassistant":
        return {"models": [], "provider": provider,
                "error": "Models are managed in Home Assistant's Ollama integration."}
    try:
        return {"models": _fetch_models(cfg), "provider": provider}
    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
        return {"models": [], "provider": provider,
                "error": safe_upstream_detail(exc)}


def test_connection(provider=None, base_url=None, api_key=None):
    """Structured verdict for the Settings 'Test connection' action, COMPOSED
    from the existing pieces — no guard or HTTP logic duplicated here: the SSRF
    guard (url_guard.llm_url_ok, the same call _fetch_models makes) and the
    provider ping (_fetch_models), on the same config resolution as list_models.

    Returns {configured, guard_ok, guard_reason, reachable, model_count,
    provider, hint}. The api_key argument is used for the ping but NEVER appears
    in the result."""
    from .url_guard import llm_url_ok

    saved = _cfg()
    provider = provider or saved["provider"]
    cfg = _resolve_llm_cfg(provider, base_url, api_key, saved)
    # The EXISTING structured guard, before any ping: a blocked base URL (notably
    # link-local / cloud-metadata) must not be probed at all.
    guard_ok, guard_reason = llm_url_ok(cfg["base_url"],
                                        allow_insecure_lan=cfg["allow_insecure_lan"])
    verdict = {"configured": provider in _PROVIDERS,
               "guard_ok": guard_ok, "guard_reason": guard_reason,
               "reachable": False, "model_count": 0,
               "provider": provider or "none", "hint": None}
    if not verdict["configured"]:
        verdict["hint"] = ("Choose an AI provider (ollama, openai, or anthropic) "
                           "in Settings -> AI.")
        return verdict
    if not guard_ok:
        verdict["hint"] = guard_reason
        return verdict
    if provider == "homeassistant":
        # Same handling as list_models: models are managed in Home Assistant's
        # Ollama integration, so there is no model list to fetch and nothing to
        # ping — the verdict reports that instead of claiming a connection.
        verdict["hint"] = "Models are managed in Home Assistant's Ollama integration."
        return verdict
    try:
        models = _fetch_models(cfg)
    except Exception as exc:  # noqa: BLE001 — the verdict carries the detail
        verdict["hint"] = safe_upstream_detail(exc)
        if _unused_key(cfg) and not isinstance(exc, KeyWithheld):
            verdict["hint"] += f". {_unused_key(cfg)}"
        return verdict
    # Some servers list their models without a key and refuse the first chat.
    verdict["hint"] = _unused_key(cfg) or None
    verdict["reachable"] = True
    verdict["model_count"] = len(models)
    return verdict


def run_chat(gid, messages):
    """messages: [{role: 'user'|'assistant', content: str}] → {reply, actions,
    provider, model, enabled, usage}. Requires a configured LLM provider; without
    one it returns setup guidance rather than a degraded experience. Every
    provider round is metered into the household ledger (purpose 'chat');
    ``usage`` carries this conversation's token totals — absent when no call
    was made (setup guidance or provider error)."""
    cfg = _cfg(gid)
    provider = cfg["provider"]
    if provider not in _PROVIDERS:
        return {"reply": SETUP_MESSAGE, "actions": [], "provider": "none",
                "model": None, "enabled": False}
    actions = []
    try:
        _assert_base_url_ok(cfg)  # SSRF: validate the base URL at point of use
        g.chat_said = _last_said(messages)
        if provider == "homeassistant":
            reply, usage = _relay_homeassistant(messages, cfg)
        elif provider == "anthropic":
            reply, usage = _loop_anthropic(gid, messages, cfg, actions)
        else:
            reply, usage = _loop_openai_style(gid, messages, cfg, actions)
    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
        _LOGGER.warning("assistant provider '%s' failed: %s", provider, exc)
        return {"reply": _failure_reply(provider, exc),
                "actions": actions, "provider": f"{provider}:error",
                "model": cfg["model"], "enabled": True}
    return {"reply": reply, "actions": actions, "provider": provider,
            "model": cfg["model"], "enabled": True, "usage": usage}


def run_chat_stream(gid, messages):
    """Streaming variant of :func:`run_chat`.

    Yields ``{"type":"delta","text"}`` / ``{"type":"tool","name"}`` events and a
    terminal ``{"type":"done", reply, actions, provider, model, enabled, usage}``
    (mirroring run_chat's return). Real token streaming for ollama + openai;
    anthropic and the completion-only homeassistant relay fall back to emitting
    the whole blocking reply as a single delta. Tool handlers commit themselves,
    same as run_chat. Every provider round is metered into the household ledger
    as purpose 'chat-stream'."""
    cfg = _cfg(gid)
    provider = cfg["provider"]
    if provider not in _PROVIDERS:
        yield {"type": "done", "reply": SETUP_MESSAGE, "actions": [],
               "provider": "none", "model": None, "enabled": False}
        return
    actions = []
    usage = None
    try:
        _assert_base_url_ok(cfg)  # SSRF: validate the base URL at point of use
        g.chat_said = _last_said(messages)
        if provider in ("ollama", "openai"):
            reply, usage = yield from _stream_openai_style(gid, messages, cfg, actions)
        elif provider == "homeassistant":
            reply, usage = _relay_homeassistant(messages, cfg, purpose="chat-stream")
            if reply:
                yield {"type": "delta", "text": reply}
        else:  # anthropic — real SSE parsing over raw httpx is heavier; stream the
               # blocking reply as one delta (still honest, just not per-token).
            reply, usage = _loop_anthropic(gid, messages, cfg, actions,
                                           purpose="chat-stream")
            if reply:
                yield {"type": "delta", "text": reply}
    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
        _LOGGER.warning("assistant stream provider '%s' failed: %s", provider, exc)
        yield {"type": "done",
               "reply": _failure_reply(provider, exc),
               "actions": actions, "provider": f"{provider}:error",
               "model": cfg["model"], "enabled": True}
        return
    yield {"type": "done", "reply": reply, "actions": actions, "provider": provider,
           "model": cfg["model"], "enabled": True, "usage": usage}


def _stream_turn(client, url, headers, body, is_ollama):
    """Consume ONE streamed model turn. Yields ``{"type":"delta","text"}`` as text
    arrives; RETURNS ``(content, tool_calls, assistant_msg, usage)`` where
    assistant_msg is the message to append to the running conversation for the
    next round and usage is the (prompt, completion) token counts this turn
    reported — (0, 0) when the provider says nothing (the call is still metered)."""
    content = ""
    usage = (0, 0)
    with client.stream("POST", url, headers=headers, json=body) as r:
        r.raise_for_status()
        if is_ollama:
            tool_calls = []
            for line in r.iter_lines():
                if not line:
                    continue
                obj = json.loads(line)
                msg = obj.get("message") or {}
                piece = msg.get("content") or ""
                if piece:
                    content += piece
                    yield {"type": "delta", "text": piece}
                tool_calls.extend(msg.get("tool_calls") or [])
                if obj.get("done"):
                    # Ollama reports the counts on the final chunk.
                    usage = _usage_of(obj, "ollama")
                    break
            assistant_msg = {"role": "assistant", "content": content}
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            return content, tool_calls, assistant_msg, usage
        # OpenAI-compatible SSE: `data: {json}` lines, `data: [DONE]` terminates.
        frags = {}
        for line in r.iter_lines():
            if not line or not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]":
                break
            chunk = json.loads(payload)
            if chunk.get("usage"):
                # stream_options={"include_usage": True} → a usage-only chunk
                # (empty choices, last one before [DONE]).
                usage = _usage_of(chunk, "openai")
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if delta.get("content"):
                content += delta["content"]
                yield {"type": "delta", "text": delta["content"]}
            for tc in delta.get("tool_calls") or []:
                slot = frags.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["args"] += fn["arguments"]
        tool_calls = [
            {"id": frags[i]["id"] or f"call_{i}", "type": "function",
             "function": {"name": frags[i]["name"], "arguments": frags[i]["args"]}}
            for i in sorted(frags)
        ]
        assistant_msg = {"role": "assistant", "content": content or None}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        return content, tool_calls, assistant_msg, usage


def _stream_openai_style(gid, user_messages, cfg, actions):
    """Streaming twin of :func:`_loop_openai_style` (OpenAI + Ollama). Yields text
    delta + tool events; RETURNS the final reply and this conversation's token
    totals. Every round is metered as purpose 'chat-stream' — including rounds
    where the provider reports no usage (counted as 0, never dropped)."""
    is_ollama = cfg["provider"] == "ollama"
    convo = [{"role": "system", "content": _system_prompt()}]
    convo += [{"role": m["role"], "content": m.get("content", "")}
              for m in user_messages if m.get("role") in ("user", "assistant")]
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    url = cfg["base_url"] + ("/api/chat" if is_ollama else "/chat/completions")
    total_p = total_c = 0

    with _llm_client(cfg["timeout"], cfg) as client:
        for _ in range(cfg["max_steps"]):
            body = {"model": cfg["model"], "messages": convo,
                    "tools": _openai_tools(), "stream": True}
            if not is_ollama:
                # Ask for usage on the stream itself (ollama reports the counts
                # on its done chunk instead; it ignores unknown fields anyway).
                body["stream_options"] = {"include_usage": True}
                body.update(openai_models.chat_params(cfg["model"], cfg["base_url"]))
            content, tool_calls, assistant_msg, (p, c) = yield from _stream_turn(
                client, url, headers, body, is_ollama)
            _meter(cfg, "chat-stream", p, c)
            total_p += p
            total_c += c
            if not tool_calls:
                return content.strip() or "(no reply)", {
                    "promptTokens": total_p, "completionTokens": total_c}
            convo.append(assistant_msg)
            for tc in tool_calls:
                fn = tc["function"]
                raw_args = fn.get("arguments")
                args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                yield {"type": "tool", "name": fn.get("name", "")}
                result = _run_tool(gid, fn["name"], args, actions)
                tool_msg = {"role": "tool", "content": result}
                if not is_ollama:
                    tool_msg["tool_call_id"] = tc.get("id", "")
                convo.append(tool_msg)
    return "I've done what I can — ask me to continue if there's more.", {
        "promptTokens": total_p, "completionTokens": total_c}


# --------------------------------------------------------------------------- #
# Single-shot completion (no tools) — powers receipt extraction and the Home
# Assistant conversation relay. Works across every provider.
# --------------------------------------------------------------------------- #
def _complete(cfg, system, user, purpose):
    """Return the model's text for one system+user prompt (no tool calling).

    ``purpose`` names WHY the caller is calling (classify, extract, placement, …)
    and labels the call in the household's usage ledger: every completion is
    metered through ``cfg['gid']`` via ai_usage, including providers that report
    no usage (homeassistant → 0 tokens, never dropped)."""
    _assert_base_url_ok(cfg)  # SSRF: validate the base URL at point of use
    provider = cfg["provider"]
    with _llm_client(cfg["timeout"], cfg) as client:
        if provider == "ollama":
            r = client.post(cfg["base_url"] + "/api/chat", headers=_ollama_headers(cfg), json={
                "model": cfg["model"], "stream": False,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return data["message"].get("content", "")
        if provider == "openai":
            headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}
            r = client.post(cfg["base_url"] + "/chat/completions", headers=headers, json={
                "model": cfg["model"], **openai_models.chat_params(cfg["model"], cfg["base_url"]),
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return data["choices"][0]["message"].get("content", "") or ""
        if provider == "anthropic":
            headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
            r = client.post(cfg["base_url"] + "/v1/messages", headers=headers, json={
                "model": cfg["model"], "max_tokens": 2048, "system": system,
                "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return "".join(b.get("text", "") for b in data.get("content", [])
                           if b.get("type") == "text")
        if provider == "homeassistant":
            headers = {"Authorization": f"Bearer {cfg['api_key']}"}
            body = {"text": f"{system}\n\n{user}", "language": "en"}
            if cfg.get("agent_id"):  # target a specific HA conversation agent
                body["agent_id"] = cfg["agent_id"]
            r = client.post(cfg["base_url"] + "/api/conversation/process", headers=headers,
                            json=body)
            r.raise_for_status()
            data = r.json()
            # HA reports no token usage — _usage_of yields (0, 0): the call is
            # still metered under the caller's purpose, never dropped.
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return (((data.get("response") or {}).get("speech") or {})
                    .get("plain") or {}).get("speech", "")
    return ""


def _relay_homeassistant(messages, cfg, purpose="chat"):
    """Pass the latest user message to Home Assistant's conversation agent. HA's
    conversation API can't run Edibl's tools, so this is a chat relay, not CRUD.
    _complete meters the call under ``purpose`` (HA reports no usage → 0 tokens,
    never dropped), so the relay does not meter a second time."""
    last = next((m.get("content", "") for m in reversed(messages)
                 if m.get("role") == "user"), "")
    reply = _complete(cfg, "You are Edibl's kitchen assistant.", last, purpose)
    return reply or "(no reply from Home Assistant)", {
        "promptTokens": 0, "completionTokens": 0}


# --------------------------------------------------------------------------- #
# Receipt / order-form extraction
# --------------------------------------------------------------------------- #
_EXTRACT_SYSTEM = (
    "You extract FOOD/GROCERY items from a pasted receipt or order confirmation. "
    "Return ONLY a JSON array (no prose, no markdown) of objects with keys: "
    "\"name\" (string, the item as written), \"quantity\" (number), \"unit\" (string "
    "like count/g/kg/ml/l/pack), optional \"category\" (e.g. dairy, produce, meat), "
    "\"family\" (a short GENERIC group with brands/sizes stripped, e.g. 'Teriyaki "
    "Marinade' for 'Wegmans Teriyaki Marinade', 'Milk' for 'Organic Whole Milk'), "
    "optional \"price\" (number: the total paid for THAT line — the extended/line "
    "price, not the unit price — as a plain number with no currency symbol; omit if "
    "the line has no price), and "
    "\"confidence\" (number 0-1: how sure you are the name and quantity are correct — "
    "lower it for garbled/ambiguous lines). "
    "Merge obvious duplicates (sum their quantity and price). Skip taxes, totals, "
    "subtotals, discounts, store info, and non-food items. If nothing food-like is "
    "present, return []."
)


def _parse_items(text):
    """Best-effort parse of a model's reply into a clean item list."""
    if not text:
        return []
    raw = text.strip()
    if "```" in raw:  # strip markdown fences
        raw = re.sub(r"```[a-zA-Z]*", "", raw).replace("```", "")
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end == -1 or end < start:
        return []
    try:
        data = json.loads(raw[start:end + 1])
    except (json.JSONDecodeError, ValueError):
        return []
    items = []
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict):
            continue
        name = str(d.get("name") or d.get("item") or "").strip()
        if not name:
            continue
        try:
            qty = float(d.get("quantity") or d.get("qty") or 1)
        except (TypeError, ValueError):
            qty = 1
        from .families import generic_family
        from .units import canonical_unit
        item = {"name": name, "quantity": qty,
                "unit": canonical_unit(d.get("unit"))}
        cat = str(d.get("category") or "").strip()
        if cat:
            item["category"] = cat
        family = str(d.get("family") or d.get("group") or "").strip() or generic_family(name)
        if family and family.lower() != name.lower():
            item["family"] = family
        # Line price (total paid for this line) — pass through for review; the API's
        # to_money() is the authoritative coercion/validation at ingestion.
        from ..schemas.serializers import money_out, to_money
        price = to_money(d.get("price") if d.get("price") is not None else d.get("cost"))
        if price is not None:
            item["price"] = money_out(price)
        try:
            conf = float(d.get("confidence"))
            if 0 <= conf <= 1:
                item["confidence"] = conf
        except (TypeError, ValueError):
            pass  # confidence is optional; absent → the UI shows no chip
        items.append(item)
    return items


_EXTRACT_IMAGE_USER = "Extract the food/grocery items from this receipt or order photo."


def _complete_vision(cfg, system, user, image_b64, media_type, purpose):
    """One completion where the user turn includes an image. Requires a vision
    model (gpt-6-luna / claude / llava). image_b64 is raw base64 (no data: prefix).

    ``purpose`` labels the call in the household's usage ledger, exactly as in
    ``_complete`` — a vision call is one billed call like any other."""
    _assert_base_url_ok(cfg)  # SSRF: validate the base URL at point of use

    provider = cfg["provider"]
    with _llm_client(cfg["timeout"], cfg) as client:
        if provider == "ollama":
            r = client.post(cfg["base_url"] + "/api/chat", headers=_ollama_headers(cfg), json={
                "model": cfg["model"], "stream": False,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user, "images": [image_b64]}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return data["message"].get("content", "")
        if provider == "openai":
            headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}
            data_url = f"data:{media_type};base64,{image_b64}"
            r = client.post(cfg["base_url"] + "/chat/completions", headers=headers, json={
                "model": cfg["model"], **openai_models.chat_params(cfg["model"], cfg["base_url"]),
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": [
                                 {"type": "text", "text": user},
                                 {"type": "image_url", "image_url": {"url": data_url}}]}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return data["choices"][0]["message"].get("content", "") or ""
        if provider == "anthropic":
            headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
            r = client.post(cfg["base_url"] + "/v1/messages", headers=headers, json={
                "model": cfg["model"], "max_tokens": 2048, "system": system,
                "messages": [{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64",
                     "media_type": media_type, "data": image_b64}},
                    {"type": "text", "text": user}]}]})
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, provider)
            _meter(cfg, purpose, p, c)  # one billed call per completion
            return "".join(b.get("text", "") for b in data.get("content", [])
                           if b.get("type") == "text")
    raise ValueError("vision not supported for this provider")


def extract_items(text=None, image=None, media_type="image/jpeg"):
    """LLM-extract items from receipt/order *text or a photo*. Returns
    {items, provider, enabled}. No inventory is changed — caller reviews + bulk-adds."""
    cfg = _cfg()
    if cfg["provider"] not in _PROVIDERS:
        return {"items": [], "enabled": False, "provider": "none", "error": SETUP_MESSAGE}
    try:
        if image:
            if cfg["provider"] == "homeassistant":
                return {"items": [], "enabled": True, "provider": cfg["provider"],
                        "error": "Photo extraction needs a vision model — use "
                                 "ollama/openai/anthropic (e.g. gpt-6-luna, claude, llava)."}
            reply = _complete_vision(cfg, _EXTRACT_SYSTEM, _EXTRACT_IMAGE_USER,
                                     image, media_type or "image/jpeg",
                                     purpose="vision-extract")
        else:
            t = (text or "").strip()[:8000]
            if not t:
                return {"items": [], "enabled": True, "provider": cfg["provider"],
                        "error": "empty text"}
            reply = _complete(cfg, _EXTRACT_SYSTEM, t, purpose="extract")
    except ModelNotFound as exc:
        return {"items": [], "enabled": True, "provider": cfg["provider"], "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
        _LOGGER.warning("extract via '%s' failed: %s", cfg["provider"], exc)
        return {"items": [], "enabled": True, "provider": cfg["provider"],
                "error": f"provider unreachable: {safe_upstream_detail(exc)}"}
    return {"items": _parse_items(reply), "enabled": True, "provider": cfg["provider"]}


# --------------------------------------------------------------------------- #
# Food classification — contextualize an item as it's entered (category, unit,
# storage, item type, tracking mode, canonical group, shelf life). Uses the LLM
# when configured, and always falls back to a fast keyword heuristic so the add
# form gets sensible defaults even with no model.
# --------------------------------------------------------------------------- #
_CLASSIFY_SYSTEM = (
    "You classify a single kitchen/grocery item for an inventory app. Given an "
    "item name, return ONLY a JSON object (no prose, no markdown) with keys:\n"
    "  category: one of produce, dairy, meat, seafood, bakery, frozen, beverage, "
    "wine, spirits, beer, dry_goods, condiment, snack, other\n"
    "  unit: a sensible default purchase unit (count, g, kg, oz, lb, ml, l, "
    "carton, bottle, can, jar, bag, box, pack, bunch, portion)\n"
    "  storage: one of fresh, refrigerated, frozen, vacuum_sealed, pantry\n"
    "  itemType: food, beverage, or consumable (consumable = non-food like foil, "
    "bags, dishwasher tablets)\n"
    "  tracking: presence, level, count, measure, package, or portions\n"
    "  family: a short canonical group name (e.g. 'Milk' for 'Organic whole milk')\n"
    "  shelfLifeDays: integer estimate of typical shelf life once bought, or null\n"
    "Be accurate and concise. Return the JSON object only."
)

# Keyword → (category, unit, storage) heuristic. Order matters (first match wins).
_KW = [
    (("milk", "cream", "yogurt", "yoghurt", "cheese", "butter", "kefir"), ("dairy", "carton", "refrigerated")),
    (("chicken", "beef", "pork", "lamb", "turkey", "bacon", "sausage", "steak", "mince"), ("meat", "lb", "refrigerated")),
    (("salmon", "tuna", "shrimp", "prawn", "cod", "fish"), ("seafood", "lb", "refrigerated")),
    (("lettuce", "spinach", "kale", "tomato", "onion", "pepper", "carrot", "cucumber",
      "apple", "banana", "berry", "berries", "grape", "lemon", "lime", "avocado",
      "cilantro", "parsley", "herb", "broccoli", "potato", "garlic", "ginger"), ("produce", "count", "refrigerated")),
    (("bread", "bagel", "roll", "croissant", "muffin", "tortilla"), ("bakery", "count", "pantry")),
    (("wine",), ("wine", "bottle", "pantry")),
    (("beer", "lager", "ale", "ipa"), ("beer", "can", "refrigerated")),
    (("whiskey", "vodka", "gin", "rum", "tequila", "spirit"), ("spirits", "bottle", "pantry")),
    (("juice", "soda", "cola", "water", "tea", "coffee", "kombucha"), ("beverage", "bottle", "refrigerated")),
    (("flour", "sugar", "rice", "pasta", "oat", "cereal", "bean", "lentil", "salt"), ("dry_goods", "kg", "pantry")),
    (("oil", "vinegar", "sauce", "ketchup", "mustard", "mayo", "jam", "honey", "syrup",
      "paprika", "cumin", "spice", "pepper", "seasoning", "stock", "broth"), ("condiment", "bottle", "pantry")),
    (("chip", "cracker", "cookie", "candy", "chocolate", "snack", "nuts"), ("snack", "pack", "pantry")),
    (("foil", "wrap", "bag", "napkin", "towel", "filter", "tablet", "detergent", "soap"), ("other", "pack", "pantry")),
    (("ice cream", "frozen", "pizza"), ("frozen", "pack", "frozen")),
]


_NONFOOD = ("foil", "wrap", "bag", "napkin", "towel", "filter", "tablet",
            "detergent", "soap", "paper", "sponge")


def _heuristic_classify(name):
    n = (name or "").lower()
    for keys, (cat, unit, storage) in _KW:
        if any(k in n for k in keys):
            item_type = ("consumable" if any(k in n for k in _NONFOOD)
                         else "beverage" if cat in ("beverage", "wine", "spirits", "beer")
                         else "food")
            return {"category": cat, "unit": unit, "storage": storage, "itemType": item_type}
    it = "consumable" if any(k in n for k in _NONFOOD) else "food"
    return {"category": "other", "unit": "count", "storage": "pantry", "itemType": it}


def _normalize_classification(name, raw):
    """Coerce a (possibly LLM) classification onto Edibl's known values, filling
    any gaps from the heuristic + category-based defaults."""
    from ..models import CATEGORIES, ITEM_TYPES, STORAGE_METHODS, TRACKING_MODES
    from .tracking import default_tracking_mode

    h = _heuristic_classify(name)
    raw = raw or {}

    def pick(key, valid, fallback):
        v = str(raw.get(key, "") or "").strip().lower()
        return v if v in valid else fallback

    category = pick("category", set(CATEGORIES), h["category"])
    storage = pick("storage", set(STORAGE_METHODS), h["storage"])
    item_type = pick("itemType", set(ITEM_TYPES), h.get("itemType", "food"))
    tracking = pick("tracking", set(TRACKING_MODES), default_tracking_mode(category))
    unit = str(raw.get("unit", "") or "").strip().lower() or h["unit"]
    family = str(raw.get("family", "") or "").strip()
    shelf = raw.get("shelfLifeDays")
    try:
        shelf = int(shelf) if shelf not in (None, "") else None
    except (TypeError, ValueError):
        shelf = None
    return {"name": name, "category": category, "unit": unit, "storageMethod": storage,
            "itemType": item_type, "trackingMode": tracking, "family": family,
            "shelfLifeDays": shelf}


_UNIT_SYNC_SYSTEM = (
    "You reconcile two lists of kitchen units of measure — from Edibl (inventory) and "
    "myMeal (recipes) — so both apps share ONE vocabulary, deduplicated by MEANING "
    "(count≈each≈piece, cup≈cups, tbsp≈tablespoon, g≈gram). Respond ONLY as JSON: "
    '{"toEdibl":[{"name","pluralName","abbreviation","dimension"}],'
    '"toMyMeal":[{"name","pluralName","abbreviation"}]}. '
    "toEdibl = units myMeal has that Edibl lacks by meaning; toMyMeal = units Edibl has "
    "that myMeal lacks. Use canonical lowercase names; dimension is count/weight/volume "
    "or empty. Never include a unit a side already has (by meaning)."
)


def reconcile_units(edibl_units, mymeal_units):
    """LLM-contextual reconciliation of two unit vocabularies into what each side is
    missing. Returns {"toEdibl": [...], "toMyMeal": [...]} or None when no LLM is
    configured / it fails (caller then falls back to a deterministic canonical union).
    Never raises."""
    cfg = _cfg()
    if cfg["provider"] not in _PROVIDERS:
        return None
    try:
        payload = json.dumps({"edibl": edibl_units, "mymeal": mymeal_units})
        reply = _complete(cfg, _UNIT_SYNC_SYSTEM, payload, purpose="unit-reconcile")
        if reply:
            s, e = reply.find("{"), reply.rfind("}")
            if s != -1 and e != -1 and e > s:
                data = json.loads(reply[s:e + 1])
                if isinstance(data, dict):
                    # Keep only well-formed {name, …} objects — models sometimes emit
                    # bare strings or a stray shape despite the prompt.
                    def dicts(key):
                        return [u for u in (data.get(key) or [])
                                if isinstance(u, dict) and u.get("name")]
                    return {"toEdibl": dicts("toEdibl"), "toMyMeal": dicts("toMyMeal")}
    except Exception as exc:  # noqa: BLE001 — surface tool errors to the model
        _LOGGER.info("unit reconcile via '%s' failed: %s", cfg["provider"], exc)
    return None


def classify_food(name, purpose="classify", gid=None):
    """Contextualize a food item. Returns a normalized classification dict plus a
    `source` of llm | heuristic. Never raises — degrades to the heuristic — except
    ModelNotFound for the reprocess job, which stops: every item would get it.

    ``purpose`` labels the usage-ledger row (the reprocess job passes 'reprocess');
    ``gid`` comes from a background job so the group's provider and the ledger
    key resolve without a request context."""
    name = (name or "").strip()
    if not name:
        return {"name": "", "source": "none"}
    cfg = _cfg(gid)
    if cfg["provider"] in _PROVIDERS:
        try:
            reply = _complete(cfg, _CLASSIFY_SYSTEM, name, purpose=purpose)
            raw = None
            if reply:
                s, e = reply.find("{"), reply.rfind("}")
                if s != -1 and e != -1 and e > s:
                    raw = json.loads(reply[s:e + 1])
            if isinstance(raw, dict):
                return {**_normalize_classification(name, raw), "source": "llm"}
        except Exception as exc:  # noqa: BLE001 — fall back to the heuristic
            if purpose == "reprocess" and isinstance(exc, ModelNotFound):
                raise
            _LOGGER.info("classify via '%s' failed, using heuristic: %s", cfg["provider"], exc)
    return {**_normalize_classification(name, None), "source": "heuristic"}


# --------------------------------------------------------------------------- #
# OpenAI-style providers (OpenAI + Ollama share the function-calling shape)
# --------------------------------------------------------------------------- #
def _openai_tools():
    return [{"type": "function",
             "function": {"name": n, "description": d, "parameters": p}}
            for n, (_fn, p, d) in _active_tools().items()]


def _loop_openai_style(gid, user_messages, cfg, actions, purpose="chat"):
    is_ollama = cfg["provider"] == "ollama"
    convo = [{"role": "system", "content": _system_prompt()}]
    convo += [{"role": m["role"], "content": m.get("content", "")}
              for m in user_messages if m.get("role") in ("user", "assistant")]
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    url = cfg["base_url"] + ("/api/chat" if is_ollama else "/chat/completions")
    total_p = total_c = 0

    with _llm_client(cfg["timeout"], cfg) as client:
        for _ in range(cfg["max_steps"]):
            body = {"model": cfg["model"], "messages": convo,
                    "tools": _openai_tools()}
            if is_ollama:
                body["stream"] = False
            else:
                body.update(openai_models.chat_params(cfg["model"], cfg["base_url"]))
            r = client.post(url, headers=headers, json=body)
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, cfg["provider"])
            _meter(cfg, purpose, p, c)  # one billed call per provider round
            total_p += p
            total_c += c
            msg = (data["message"] if is_ollama
                   else data["choices"][0]["message"])
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return (msg.get("content") or "").strip() or "(no reply)", {
                    "promptTokens": total_p, "completionTokens": total_c}
            convo.append(msg)
            for tc in tool_calls:
                fn = tc["function"]
                raw_args = fn.get("arguments")
                args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                result = _run_tool(gid, fn["name"], args, actions)
                tool_msg = {"role": "tool", "content": result}
                if not is_ollama:
                    tool_msg["tool_call_id"] = tc.get("id", "")
                convo.append(tool_msg)
    return "I've done what I can — ask me to continue if there's more.", {
        "promptTokens": total_p, "completionTokens": total_c}


# --------------------------------------------------------------------------- #
# Anthropic Messages API
# --------------------------------------------------------------------------- #
def _anthropic_tools():
    return [{"name": n, "description": d, "input_schema": p}
            for n, (_fn, p, d) in _active_tools().items()]


def _loop_anthropic(gid, user_messages, cfg, actions, purpose="chat"):
    convo = [{"role": m["role"], "content": m.get("content", "")}
             for m in user_messages if m.get("role") in ("user", "assistant")]
    headers = {"Content-Type": "application/json",
               "x-api-key": cfg["api_key"],
               "anthropic-version": "2023-06-01"}
    url = cfg["base_url"] + "/v1/messages"
    total_p = total_c = 0

    with _llm_client(cfg["timeout"], cfg) as client:
        for _ in range(cfg["max_steps"]):
            body = {"model": cfg["model"], "max_tokens": 1024,
                    "system": _system_prompt(), "tools": _anthropic_tools(),
                    "messages": convo}
            r = client.post(url, headers=headers, json=body)
            r.raise_for_status()
            data = r.json()
            p, c = _usage_of(data, cfg["provider"])
            _meter(cfg, purpose, p, c)  # one billed call per provider round
            total_p += p
            total_c += c
            blocks = data.get("content", [])
            if data.get("stop_reason") != "tool_use":
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                return text.strip() or "(no reply)", {
                    "promptTokens": total_p, "completionTokens": total_c}
            convo.append({"role": "assistant", "content": blocks})
            results = []
            for b in blocks:
                if b.get("type") == "tool_use":
                    result = _run_tool(gid, b["name"], b.get("input") or {}, actions)
                    results.append({"type": "tool_result",
                                    "tool_use_id": b["id"], "content": result})
            convo.append({"role": "user", "content": results})
    return "I've done what I can — ask me to continue if there's more.", {
        "promptTokens": total_p, "completionTokens": total_c}
