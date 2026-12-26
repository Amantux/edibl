# ADR-0006: A food identity is chosen once and persisted on `Product`; deductions look it up, never match it

**Status:** accepted · **Date:** 2026-10-19 · **Implemented:** fully — `Product.food_key`,
`Product.food_key_dataset_version`, migration `0014`, and the first production caller of the
food-aware conversion seam.

## Context
ADR-0005 shipped `convert_for_food` with **no production caller**. The arithmetic was never
the blocker. The blocker was **identity**: the only food name available inside
`inventory/selection.py` is the product's free text, and resolving it against USDA *at the
moment of a deduction* is precisely the guess ADR-0003 reserves for the matching service. A
wrong resolution there does not merely return a bad number — it silently deducts the wrong
amount from someone's pantry.

ADR-0005 named the prerequisite exactly: *"a food identity chosen once and persisted on
`Product`"*. This is that.

## Decision

- **Two columns on `Product`.** `food_key` is a foodcore dataset key (`usda:169640`);
  `food_key_dataset_version` is the snapshot it was chosen in (`SR Legacy 2018-04`). Both
  default to `""`, which means *no identity* and is the safe, expected state.
- **Deductions perform an exact lookup, never a match.** `Dataset.food_record(key)` is a
  primary-key read. `services.matching` is not involved, no free text is scored, and there is
  no code path from a consumption request to `resolve_food`.
- **Resolution is an explicit, per-product human act** — `PUT /products/<id>/food-identity` —
  and **not** product creation, not a bulk backfill. A confident match made at create time is
  still a match nobody looked at, derived from text that is usually a brand line ("Tesco
  Finest Clear Honey"), and it would land on thousands of rows where no one would ever see it.
  One product, one decision, a human present.
- **A low-confidence or ambiguous match persists NOTHING.** foodcore refuses to choose between
  raw and cooked rice (185 g vs 158 g per cup); so do we. The endpoint returns **409 with
  candidates** — the same shape `consume` already uses for an ambiguous product — and leaves
  the row untouched. An identity stored from a guess is worse than no identity, because every
  later conversion inherits it invisibly.
- **The stored snapshot version is enforced, not decorative.** A key chosen against a
  different dataset than the one loaded falls back to plain `convert` and is reported as
  `stale`, because foodcore keys are provider ids a rebuild may legitimately re-point.
- **`convert`'s contract is unchanged**, and so is `convert_for_food`'s. The new entry point
  is `convert_for_food_key`, which shares one body and one unit allow-list with its
  free-text sibling so the refusal rules cannot drift apart.
- **The `estimated` / `inferred` refusal stays.** A persisted identity makes the *food*
  certain; it says nothing about whether foodcore applied a convention, and a bare float still
  cannot carry that. Widening it means returning the `Outcome`, not relaxing the check.
  *Update, foodcore 0.3.0:* one narrow exception. A published weight read "as is" (powdered
  sugar unsifted, cream unwhipped) is now labelled `inferred` with `?assumed=` in its source
  id. 0.2.4 called the same rows `calculated`, so Edibl accepts that marker to keep weights it
  already used. Every other `inferred` answer is still refused.

## The round-trip, and the claim this ADR corrects

ADR-0005 stated that foodcore's two directions *"do invert exactly (both come off the same
published portion), so the round-trip is not the obstacle."* **That generalised from a single
food.** The round-trip test covered honey, which publishes one cup portion and therefore does
invert. Measured across all 7,793 foods in the shipped snapshot:

| round-trip error | share of 20,322 mass↔volume round-trips |
|---|---|
| exact (<1e-9) | 95.3% |
| <1% | 3.1% |
| 1–5% | 1.1% |
| 5–20% | 0.4% |
| **≥20%** | **0.13%** (worst: agave syrup tsp, **50.5%**) |

The cause is upstream, not arithmetic: USDA publishes per-food portions that contradict one
another. Alfalfa sprouts carry *1 cup = 33 g* **and** *1 tbsp = 3 g*, though 16 tbsp/cup
implies 48 g. foodcore answers `tbsp→g` from the tbsp row and `g→tbsp` from the cup-derived
density, so round-tripping compounds the gap. Errors concentrate in exactly the units recipes
use — `tbsp` 15.9% of foods, `tsp` 6.6%, `cup` 2.0% — while `ml`/`l`/`fl oz`/`kg` are clean.

*Update, foodcore 0.3.0:* both directions now read the same row, so 10 g of alfalfa is
3.33 tbsp and converts back to 10 g. The figures above describe 0.2.4. The decision below
stands: one conversion per lot is simpler, and does not depend on the engine inverting.

**So the planner stopped using two directions at all.** It converted a lot into the demand
unit to decide what the lot covered, and converted the demand into lot units to decide the
take. Those are opposite directions, and mixing them does not merely lose precision — **it
silently loses stock**: a 6 tbsp demand against a 10 g alfalfa lot credited itself 4.85 tbsp
(the reverse scale) for a lot actually worth 3.33 tbsp, so it reported `shortfall = 0`, drew
13.4 g of the 18 g owed, and never touched the next lot.

`plan_consumption` now probes the conversion **once per lot** —
`per_demand_unit = convert_(1, demand_unit, lot_unit)` — and derives *both* availability
(`avail / factor`) and take (`remaining × factor`) from that single factor. The conversion is
linear (`grams = amount × a per-food factor`), verified dataset-wide with zero non-linear
conversions, so one probe characterises it exactly.

Three things fall out, which is why this is the right shape rather than another correction
term:
- **Over-drawing becomes structurally impossible**, not clamped: `remaining < avail / factor`
  implies `remaining × factor < avail`. Both the clamp and its credit correction are deleted.
- **A full draw takes the lot's own quantity** — a fact, not a conversion — credited with
  what that quantity is worth *on the same scale*.
- **The two branches can no longer disagree.** They did: one 10 g alfalfa lot reported a
  0.6667 tbsp shortfall at a 4 tbsp demand (right) and 1.1515 at 6 tbsp (should be 2.6667).

**A silent under-draw is as wrong as an over-draw**, and it is precisely the failure mode
that "skip the lot → visible shortfall" was supposed to rule out. Both halves of this were
caught in adversarial review, the second after a first fix addressed only the partial branch
while leaving the identical mistake in the full-draw branch one line away. The tests now
parametrise *both* demands over *both* branches, because a single case is what let the
inconsistency hide.

Concretely: a 10 g lot of alfalfa against a large tbsp demand used to compute a take of
**14.5 g from a 10 g lot** — a 45% over-draw, caught only by `consume_lot`'s own clamp. It is
now 10 g.

**Migration parent.** `0014` names `0012_api_token_access` while
`0013_product_allergens` is in flight on a sibling branch, and is re-pointed to `0013` at
merge. A revision naming a parent that does not exist yet is not a cosmetic problem: Alembic
raises resolving the graph and `app/__init__.py` upgrades in-process at startup, so the
container never serves a request. A branch must be bootable on its own.

## Consequences
- **+** "Use 2 cups of honey" draws 678 g from a 1 kg jar instead of reporting a shortfall.
- **+** The failure direction is unchanged and still safe: no identity, a stale one, an
  unknown key, an ambiguous name, or an `estimated` answer all fall back to `convert` and to
  today's visible shortfall. The new behaviour is strictly opt-in per product.
- **+** An entire class of round-trip error is gone from consumption planning, including for
  products with no food identity at all.
- **−** Two more columns, and a decision users must make per product before they see any
  benefit. Deliberate: the alternative is making it for them, invisibly.
- **+** The picker this ADR left open now exists: the "Match foods" screen (`/match-foods`)
  and a "Food" line in an item's details in Stock. Both show what the identity *is*, say in
  words when it is `stale` or `unknown`, and can clear it. The rules above are unchanged:
  the screen suggests, one product at a time, and saves only what a person taps. There is no
  "accept all".
- **"None of these" is an answer, and it is stored** in `Product.food_match_dismissed_at`
  (migration `0016`; NULL = not answered). Without it, a food the dataset lacks would be asked
  about forever. It is not an identity: `food_key` stays `""` and nothing that converts or
  matches reads it. Choosing or clearing a food resets it. The alternative, a sentinel value
  in `food_key`, needs no column but hands every reader of that key a food that is not one.
- **An answer applies to what the person was looking at.** Two phones often work the same list,
  so a write may carry `expected`, the state its card showed. If the product has changed since,
  the write is refused (409, with `current`) and the first answer stays. `expected` is
  optional, so existing API callers are unaffected.
- **Undo restores the version too.** Each write returns a token holding what it replaced, so
  undoing a confirmed stale food leaves it stale rather than quietly confirming it. Undo is
  refused (409) once the product has changed again. One gap remains: if somebody clears a food
  and then chooses the same one again, the values are identical and an older undo still applies.
- **A suggestion never contradicts the product's name.** A look-up often uses only part of the
  name, and it may leave out only words known to be harmless (`services/food_claims.py`): pack
  words, numbers, the brand, quality and marketing words. The brand is still read for claims
  ("Tesco Free From") and for foods made to replace others ("Quorn"). A word left out that is a food in the
  dataset, or a claim ("dairy free", "sans gluten", "vegan"), withholds the food unless the
  food's name says it too; foodcore's allergen screening is a second check on claims. Any other
  word is unknown: the food is still suggested, never as a clear match, and the screen says which
  words it was matched on. A gap in a word list therefore costs a suggestion or shows that note.
  It is wrong only if a word is wrongly listed as harmless.
  *Update, foodcore 0.3.1:* foodcore now reads "X free" itself, but only in the text it is
  given. The queue also looks up parts of a name, so "Dairy Free Milk" still reaches it as
  "Milk" and the rules here are still needed.
- **An upgrade never moves a stored food.** A test holds every key's name and its grams per cup
  and tablespoon to what foodcore 0.3.0 answered. Names may change meaning: since 0.3.1
  "cornflour" is no longer one clear answer (cornstarch in Britain, a milled grain elsewhere),
  so it is offered with cornstarch first. A product already matched keeps cornstarch. One that
  nobody matched never converted between a cup and grams, and still does not.
- **"Could not look" is never "no such food".** If the dataset is missing or cannot be read, the
  screens say matching is unavailable instead of reporting good matches as gone.
- **Cost of the queue** (`GET /products/food-queue`): one SQL query for the household, one
  memoised key read per distinct food already chosen, and at most 5 dataset scans for each of
  at most 10 products per page. The scans dominate and do not grow with the catalogue.
