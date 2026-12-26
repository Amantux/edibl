"""What a person answered to "Does Moo Whole Milk count as milk?", kept for the household.

An answer is about ONE product and the words that were asked for. The person's word wins
over the word rule (services/same_food.py), with these limits:

* it holds for the product as it was. Another name, brand, group, food or label allergen
  and it is asked again;
* a yes to something that differs in a claim (vegan, gluten-free), an allergen its name
  shows, or that comes from a maker of special versions needs a second one, to a sentence that says what differs. Only the app asks for
  that one: an assistant cannot give it;
* it says what the household has, and never what new shopping is: that is filed as what it
  is (matching.resolve_for_mutation).
"""
from __future__ import annotations

import hashlib
import json
import re

from flask import g
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import Product, SameFoodAnswer
from . import food_reference, same_food
from .allergens import stored_allergens
from .food_claims import _CONTAINS, _plain

NEED_MAX = 200


class Refused(Exception):
    """Not saved. `message` is for the person; `code` is for the app."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def need_key(need: str) -> str:
    """"Eggs" and "egg" are one question; "whole milk" and "milk" are two."""
    return _plain(need) or " ".join((need or "").lower().split())


def _names(p) -> tuple:
    return (p.name, p.brand or "", p.concept.canonical_name if p.concept else "",
            p.family or "")


def _on_the_label(p, *states) -> list[str]:
    return sorted(f"{v.get('allergen')}:{v['state']}"
                  for v in (stored_allergens(p) or {}).get("verdicts", ())
                  if isinstance(v, dict) and v.get("state") in states)


def state(p) -> str:
    """What the product is, as far as an answer depends on it."""
    said = [*_names(p), p.food_key or "", _on_the_label(p, "contains", "may_contain")]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()[:32]


def label(p, need: str = "") -> str:
    """"Milk" by Oatly: the name alone would be a strange question."""
    if p.brand and same_food.same_name(p.name, need):
        return f"{p.name} ({p.brand})"
    return p.name


def _said(claim: str) -> str:
    return {"free:meat": "meat-free", "unnamed": "a “free from” food",
            "instead": "a substitute"}.get(claim) or (
        f"{claim.removeprefix('free:')}-free" if claim.startswith("free:") else claim)


def _list(words) -> str:
    *first, last = sorted(words)
    return f"{', '.join(first)} and {last}" if first else last


def differences(need: str, p) -> dict[str, str]:
    """{what differs, and matters to an allergy or a diet: in words}."""
    def allergens(text, claims):
        """What a name shows is in it. Soy yogurt is a yogurt without milk."""
        without = {a for c in claims
                   for a in _CONTAINS.get("dairy" if " " in c else c.removeprefix("free:"), ())}
        return without, {k: word for k, word in food_reference.allergens_named(text or "").items()
                         if k not in without}
    asked, there = same_food.claims_apart(need, *_names(p))
    out = {f"asked:{c}": _said(c) for c in asked}
    out.update({f"there:{c}": _said(c) for c in there})
    without, named = allergens(need, same_food.said_by(need).claims)
    claims = same_food.said_by(p.name, p.brand or "").claims
    for text in _names(p):
        out.update({f"allergen:{key}": word for key, word in allergens(text, claims)[1].items()
                    if key not in named})
    if maker := same_food.maker(p.name, p.brand or ""):       # "Milk" by Oatly
        out[f"maker:{maker}"] = maker
    for word in same_food.glued(need, p.name):                # "Erdnussbutter" for "butter"
        out[f"word:{word}"] = word
    # Asked for without it, and the packet says it is in there.
    for found in _on_the_label(p, "contains", "may_contain"):
        key, how = found.rsplit(":", 1)
        if key in without:
            out[f"{'allergen' if how == 'contains' else 'traces'}:{key}"] = key.replace("_", " ")
    return out


def warning(need: str, p, differs: dict[str, str]) -> str:
    """The sentence the second yes is for, or "" when one is enough."""
    name = label(p, need)

    def of(kind):
        return {word for key, word in differs.items() if key.startswith(kind)}
    said = []
    if of("asked:"):
        said.append(f"You need {_list(of('asked:'))}, and {name} doesn’t say it is.")
    if of("maker:"):
        said.append(f"{name} is by {_list(of('maker:')).title()}, who make special versions "
                    "such as vegan or alcohol-free ones.")
    # Not "Peanut Butter is peanut butter".
    if there := {w for w in of("there:") if not same_food.same_name(w, p.name)}:
        said.append(f"{name} is {_list(there)}.")
    if of("allergen:"):
        said.append(f"{name} contains {_list(of('allergen:'))}.")
    if of("traces:"):
        said.append(f"{name} may contain {_list(of('traces:'))}.")
    if words := of("word:"):
        said.append(f"Edibl doesn’t know the word “{_list(words)}”. Check what is in it.")
    # The name once is enough.
    said[1:] = [s.replace(name, "It", 1) for s in said[1:]]
    if not said and (differs or same_food.compare(need, *_names(p)) == same_food.DIFFERENT):
        said.append(f"By their names, {name} and {need} are two foods.")
    return f"{' '.join(said)} Count it as {need} anyway?" if said else ""


_YES = re.compile(r"(?:yes|yeah|yep|yup|sure|correct|of course|it does|that is right|thats right)(?:,? it does)?\b")
_NO = re.compile(r"(?:no|nope|nah|it does not|it doesnt)(?:,? it (?:does not|doesnt))?\b(?! (?:thank|idea|problem|worr|need|clue))")
# "Yes, but only for baking" and "no, it does" are for the person to say on the page.
_HEDGED = re.compile(r"\b(?:but|only|except|unless|if|when|maybe|not|dont|doesnt|isnt|no|yes|does)\b")


def _bare(text: str) -> str:
    """In lower case, and without the marks a model puts around a name."""
    return " ".join(re.sub(r"[*_`\"'“”‘’]", "", text.lower()).split())


def was_asked(said: tuple[str, str], p, need: str, counts: bool) -> bool:
    """Whether the assistant's last message ended with the question about this product and
    this food, asked nothing else, and the reply is a plain yes or no that agrees. In other
    words, or in another language, it was not: then it is asked again."""
    asked, reply = (_bare(text) for text in said)
    about, food = {_bare(p.name), _bare(label(p, need))}, _bare(need)
    if not any(re.search(rf"(?:^|\W){re.escape(question)}$", asked)
               and question.count("?") == asked.count("?") for name in about for question in (
                   f"does {name} count as {food}?", f"does your {name} count as {food}?",
                   f"you have {name}. does it count as {food}?")):
        return False
    first = (_YES if counts else _NO).match(reply)
    return bool(first) and not _HEDGED.search(reply[first.end():])


def asked_before(gid, need: str) -> dict[str, SameFoodAnswer]:
    """{product id: the answer} for these words, in this household."""
    key = need_key(need)
    return {a.product_id: a for a in db.session.query(SameFoodAnswer)
            .filter_by(group_id=gid, need_key=key)} if key else {}


def holds(answer: SameFoodAnswer, need: str, p) -> bool | None:
    """Whether `p` counts, or None when the answer no longer says so."""
    if answer.state != state(p):
        return None
    if not answer.counts:
        return False
    try:
        differs = differences(need, p)
    except food_reference.ReferenceUnavailable:
        return True                     # looked at when it was answered, and nothing changed
    return True if set(differs) <= set(answer.accepted.split("|")) else None


def out(p) -> list[dict]:
    """The answers that hold for this product."""
    rows = sorted(p.same_food_answers, key=lambda a: a.need.lower())
    return [{"need": a.need, "counts": a.counts, "via": a.via} for a in rows
            if holds(a, a.need, p) is not None]


def _before(p, answer) -> dict | None:
    """What an undo has to put back."""
    if answer is None or holds(answer, answer.need, p) is None:
        return None
    return {"counts": answer.counts, "via": answer.via, "accepted": warning(
        answer.need, p, differences(answer.need, p)) if answer.counts else ""}


def _find(p, need) -> SameFoodAnswer | None:
    return db.session.query(SameFoodAnswer).filter_by(
        group_id=p.group_id, product_id=p.id, need_key=need_key(need)).first()


def is_now(p, need: str, counts) -> bool:
    """Whether this is the answer that holds now, None being none."""
    row = _find(p, need)
    return (row.counts if row is not None and holds(row, need, p) is not None else None) is counts


def save(p: Product, need: str, counts: bool, *, seen: str, shown: bool | None = None,
         accepted: str = "", via: str = "") -> dict:
    """Keep an answer. `seen` is the state the person was asked about, `shown` the answer
    they saw there: somebody else's is never replaced unseen. `accepted` is the
    sentence they said yes to, if one was needed, `via` how it reached Edibl if not from
    its own screens. Returns {before} for an undo."""
    need = " ".join((need or "").split())
    if not need or len(need) > NEED_MAX or len(need_key(need)) > 255:
        raise Refused("invalid", "Say which food was asked for.")
    if seen != state(p):
        raise Refused("changed", f"{p.name} was changed in the meantime. Look at it again.")
    differs = {}
    try:
        if counts:
            differs = differences(need, p)
            sentence = warning(need, p, differs)
            if sentence and accepted != sentence:
                raise Refused("differs", sentence)
        row = _find(p, need)
        before = _before(p, row)
        if before and before["counts"] is not shown:
            if before["counts"] is counts:
                return {"before": before}           # nothing to change
            raise Refused("answered", f"Somebody answered this already: {p.name} "
                          f"{'counts' if row.counts else 'doesn’t count'} as {need}. "
                          "It can be changed on the product’s page.")
    except food_reference.ReferenceUnavailable:
        raise Refused("unavailable", "The list of foods isn’t loaded, so Edibl can’t check "
                                     "this. Nothing was saved.") from None
    if row is None:
        row = SameFoodAnswer(group_id=p.group_id, product_id=p.id, need_key=need_key(need))
        db.session.add(row)
    row.need, row.counts, row.state, row.via = need, counts, seen, via
    row.accepted = "|".join(sorted(differs))
    try:
        db.session.commit()
    except IntegrityError:              # answered on two devices at once
        db.session.rollback()
        raise Refused("changed", "This was just answered on another device. "
                                 "Look at it again.") from None
    return {"before": before}


def came_by(via="") -> str:
    """How this request's answer reaches Edibl. An API key is some app, not our own screens."""
    return how(via) or ("key" if "token_access" in g else "")


def how(via) -> str:
    """`via` as it is stored: only ever a remark that Edibl did not see the answer."""
    return via if via in ("mcp", "key") else ""


def restore(p: Product, need: str, before, shown) -> None:
    """Undo an answer in the chat: put back what was there before it, or nothing. Never the
    second yes: `before` comes from whoever sends the undo."""
    if not before:
        return forget(p, need)
    save(p, need, before.get("counts") is True, seen=state(p), shown=shown,
         via=came_by(before.get("via")))


def forget(p: Product, need: str) -> None:
    """Take an answer back, so that it is asked again."""
    row = _find(p, need)
    if row is not None:
        db.session.delete(row)
        db.session.commit()
