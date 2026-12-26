"""Explicit, safe name→product/concept matching.

Replaces scattered substring matching (planning, assistant, MCP) with one ranked
service that returns candidates + confidence + reasons. Reads may aggregate plausible
matches; mutations must not guess across a material boundary (item_type / allergen).
See docs/stock-redesign/adr/0003-matching-service.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..extensions import db
from ..models import Product, StockLot
from . import food_answers, food_reference, own_foods, same_food


def normalize(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # crude singularization so "eggs" ~ "egg", "scallions" ~ "scallion"
    if len(s) > 3 and s.endswith("s") and not s.endswith("ss"):
        s = s[:-1]
    return s


@dataclass
class Candidate:
    product: object
    score: float
    reasons: list = field(default_factory=list)
    # Whether having this covers a need for what was asked. A high score is not enough:
    # "Oat Milk" can be in the group "Milk". When False it is a near match, to be named.
    same: bool = False
    # Not `same`, but nothing says it is another food either: ask ("Moo Whole Milk").
    unsure: bool = False
    # A person said whether it is (services/food_answers.py).
    answered: bool = False

    @property
    def refused(self) -> bool:
        """They said it is not. It is neither offered nor asked about again."""
        return self.answered and not self.same


def _concept_terms(concept) -> list[str]:
    if not concept:
        return []
    terms = [concept.canonical_name] + list(concept.aliases or [])
    return [normalize(t) for t in terms if t]


# Score tiers. The gaps are deliberately wide so a stronger KIND of evidence
# always beats a weaker one no matter how many weak hits pile up: any name/alias
# evidence outranks brand, category and description hits.
#
# MEANINGFUL is the floor for "real evidence the user meant this product".
# Brand/category/description sit BELOW it: they enrich ranking (and let "the
# Califia one" or "that creamy soup base" find something at all) but on their own
# they are never enough to pick between several products.
SCORE_EXACT = 1.0
SCORE_ALIAS = 0.9
SCORE_FAMILY = 0.8
SCORE_SUBSTRING = 0.5
MEANINGFUL = SCORE_SUBSTRING
SCORE_BRAND = 0.4
SCORE_BRAND_CONTAINS = 0.3
SCORE_CATEGORY = 0.3
SCORE_DESCRIPTION = 0.2
ANSWERED = "your answer"
# Longer than any food's name. Reading claims takes long on a very long word.
QUERY_MAX = 500


class _Asked:
    """What was asked for, looked up once for all of a household's products."""

    def __init__(self, gid, query, products):
        self.query = query
        self.answers = food_answers.asked_before(gid, query)
        keys = {p.food_key for p in products if p.food_key}
        self.foods = set()
        if any(own_foods.is_own(k) for k in keys):
            self.foods = own_foods.keys_named(gid, query)
        if any(not own_foods.is_own(k) for k in keys):
            try:
                found = food_reference.resolve_identity(query)
            except food_reference.ReferenceUnavailable:
                found = None
            if found:
                self.foods.add(found["foodKey"])

    def compare(self, p) -> tuple[int, str]:
        """(same_food's answer, why, if a person said so). What they answered about this
        very product comes first, also before the food they chose for it."""
        answer = self.answers.get(p.id)
        counts = food_answers.holds(answer, self.query, p) if answer else None
        if counts is not None:
            return same_food.SAME_WORDS if counts else same_food.DIFFERENT, ANSWERED
        concept = p.concept.canonical_name if p.concept else ""
        said = (p.name, p.brand or "", concept, p.family or "")
        try:
            # What a person chose for it: its food, or another name they gave it.
            by_hand = ("food" if p.food_key and p.food_key in self.foods else
                       "alias/concept" if p.concept
                       # The name is the group's. "Oatly" in the group of "milk" is asked about.
                       and not same_food.maker(p.name, p.brand or "") and any(
                           same_food.same_name(self.query, a)
                           for a in p.concept.aliases or [] if a) else "")
            if by_hand and same_food.claims_agree(self.query, *said):
                return same_food.SAME_WORDS, by_hand
            return same_food.compare(self.query, *said), ""
        except food_reference.ReferenceUnavailable:
            # Without the dataset only the very same name, with nothing beside it.
            if not same_food.same_name(self.query, p.name):
                return same_food.DIFFERENT, ""
            beside = [x for x in said[1:] if x and not same_food.same_name(x, p.name)]
            return same_food.UNSURE if beside else same_food.SAME_WORDS, ""


def match_products(gid, query, *, item_types=None, allow_substring=True) -> list[Candidate]:
    """Rank a household's products against `query`. Higher score = better.
      exact name/barcode 1.0 · alias/concept 0.9 · family 0.8 · substring 0.5
      · brand 0.4/0.3 · category 0.3 · description 0.2.
    The last three are WEAK signals — see MEANINGFUL. They improve ranking and
    surface products a bare name match would miss, but never resolve a mutation
    on their own. `Candidate.same` says which of them ARE what was asked for
    (services/same_food.py). `item_types` (e.g. {"food","beverage"}) filters out
    non-matching kinds so a recipe never matches a non-food consumable."""
    # Eager-load the lots (and their locations) every consumer then reads to
    # describe a candidate — `candidate_out` touches p.stock and lot.location per
    # candidate, which was a query per product on the machine-called cook path.
    from sqlalchemy.orm import selectinload
    products = (db.session.query(Product).filter_by(group_id=gid)
                .options(selectinload(Product.stock).selectinload(StockLot.location),
                         selectinload(Product.concept))
                .all())
    return rank(gid, query, products, item_types=item_types,
                allow_substring=allow_substring)


def rank(gid, query, products, *, item_types=None, allow_substring=True) -> list[Candidate]:
    """`match_products` for products that are already loaded."""
    nq = normalize(query)
    said = (query or "").strip().lower()
    if not said or len(said) > QUERY_MAX:
        return []
    out: list[Candidate] = []
    asked = _Asked(gid, query, products)
    for p in products:
        if item_types and (p.item_type or "food") not in item_types:
            continue
        np = normalize(p.name)
        nbrand = normalize(p.brand or "")
        score, reasons = 0.0, []
        name = p.name.strip().lower()
        if said == (p.barcode or "").strip().lower():
            score, reasons = SCORE_EXACT, ["barcode"]
        elif name == said or (nq and np == nq):
            score, reasons = SCORE_EXACT, ["exact name"]
        elif not nq:            # not in Latin letters, so only the name itself can tell
            if allow_substring and (said in name or name in said):
                score, reasons = SCORE_SUBSTRING, ["substring"]
        elif nq in _concept_terms(p.concept):
            score, reasons = SCORE_ALIAS, ["alias/concept"]
        elif p.family and normalize(p.family) == nq:
            score, reasons = SCORE_FAMILY, ["family"]
        # The reverse containment (product name inside the query) is what lets
        # "whole milk" find "Milk", but it needs a length floor: a product named
        # "A" is a substring of almost every query, which used to let it outrank
        # genuine matches.
        elif allow_substring and (nq in np or (len(np) >= 3 and np in nq)):
            score, reasons = SCORE_SUBSTRING, ["substring"]
        elif nbrand and nbrand == nq:
            score, reasons = SCORE_BRAND, ["brand"]
        elif nbrand and nq in nbrand:
            score, reasons = SCORE_BRAND_CONTAINS, ["brand"]
        elif normalize(p.category or "") == nq:
            score, reasons = SCORE_CATEGORY, ["category"]
        # `search_text` is the AI-generated searchable description; `notes` is the
        # household's own. Both are free text, so both are weakest-tier evidence.
        elif nq in normalize(f"{p.search_text or ''} {p.notes or ''}"):
            score, reasons = SCORE_DESCRIPTION, ["description"]
        alike, by_hand = asked.compare(p)
        if score == SCORE_EXACT and (by_hand != ANSWERED or reasons == ["barcode"]):
            # Its name is the very same. If its brand or group says otherwise, ask.
            alike = same_food.SAME_WORDS if reasons == ["barcode"] or \
                alike >= same_food.SAME_FOOD else same_food.UNSURE
        least = 0 if alike == same_food.DIFFERENT else SCORE_ALIAS \
            if alike == same_food.SAME_WORDS else SCORE_SUBSTRING if allow_substring else 0
        if score < least:
            score, reasons = least, [by_hand or "name"]
        if score > 0:
            out.append(Candidate(product=p, score=score, reasons=reasons,
                                 same=alike >= same_food.SAME_FOOD,
                                 unsure=alike == same_food.UNSURE,
                                 answered=by_hand == ANSWERED))
    out.sort(key=lambda c: (-c.score, c.product.name.lower()))
    return out


def near(cands) -> list[Candidate]:
    """What is like the thing asked for and does not count, the ones to ask about first."""
    return sorted((c for c in cands if not c.same and not c.refused
                   and c.score >= MEANINGFUL),
                  key=lambda c: not c.unsure)


def near_out(cands, asked: str) -> list[dict]:
    """`question` is there when Edibl does not know. `state` goes back with the answer
    (services/food_answers.py)."""
    return [{"productId": c.product.id, "name": c.product.name,
             "answer": "check" if c.unsure else "different",
             "question": near_message([c], asked) if c.unsure else "",
             "state": food_answers.state(c.product)} for c in near(cands)]


def near_names(cands) -> str:
    return " or ".join(list(dict.fromkeys(c.product.name for c in near(cands)))[:3])


def near_message(cands, asked: str, who: str = "you asked") -> str:
    """'You have Moo Whole Milk. Does it count as milk?', or 'You have Milk; the recipe asks
    for soya milk.' "" if something is the same, or nothing is near."""
    if any(c.same for c in cands):
        return ""
    close = near(cands)
    unsure = [c for c in close if c.unsure]
    names = list(dict.fromkeys(food_answers.label(c.product, asked)
                               for c in unsure or close))[:3]
    if not names:
        return ""
    there = f"You have {' and '.join(names)}"
    if unsure:
        return f"{there}. {'Does it' if len(names) == 1 else 'Do they'} count as {asked}?"
    return f"{there}; {who} for {asked}."


@dataclass
class Resolution:
    product: object          # the resolved product, or None
    ambiguous: bool
    candidates: list         # Candidate list (for the caller to disambiguate)


def resolve_for_mutation(gid, query, *, item_types=None, filing=False) -> Resolution:
    """Pick ONE product for a mutating action. Returns a resolved product only when
    unambiguous — an exact/alias top match clearly ahead of the rest. Otherwise
    ambiguous=True with candidates, so the caller asks instead of guessing across
    materially-different products (ADR-0003). A near match is always a question, also
    when it is the only one.

    `filing`: to put something NEW away. What only counts as it, because a person said so,
    is another product: new white bread is not gluten-free bread."""
    cands = match_products(gid, query, item_types=item_types)
    if filing:
        cands = [c for c in cands if not c.answered]
    if not cands:
        return Resolution(None, False, [])
    top = next((c for c in cands if c.same), None)
    if top is None:
        # Only what is in the house can be offered instead.
        there = [c for c in cands if any(not s.finished for s in c.product.stock)
                 # "Milk" that is "not milk" can still be meant by its own name.
                 and (not c.refused or c.score >= SCORE_EXACT)]
        there.sort(key=lambda c: not c.unsure)
        return Resolution(None, bool(there), there)

    # A UNIQUE exact name/barcode match is unambiguous by KIND: exact identity
    # beats softer evidence, so an alias (0.9) or family (0.8) rival within the
    # 0.3 dominance gap must not turn it into a question. Only another EXACT
    # match (two products literally named the same) is real ambiguity.
    if top.score >= SCORE_EXACT:
        exact_rivals = [c for c in cands if c is not top and not c.refused
                        and c.score >= SCORE_EXACT]
        if not exact_rivals:
            return Resolution(top.product, False, cands)

    # Judge dominance only against REAL rivals: a description-only hit is
    # supplementary ranking info, not a competing interpretation, so it must not
    # turn an otherwise-clear match into a question.
    contenders = [c for c in cands if c is not top and not c.refused
                  and c.score >= MEANINGFUL]
    runner = max((c.score for c in contenders), default=0.0)
    # Confident when the top is a strong match AND clearly ahead of the next.
    if top.score >= SCORE_FAMILY and (top.score - runner) >= 0.3:
        return Resolution(top.product, False, cands)
    if not contenders:
        return Resolution(top.product, False, cands)
    return Resolution(None, True, cands)
