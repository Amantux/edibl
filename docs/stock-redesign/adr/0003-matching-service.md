# ADR-0003: One matching service; mutations never guess across material boundaries

**Status:** proposed · **Date:** 2026-07-21 · **Implemented:** Phase 5 (designed now)

## Context
Name resolution is scattered and unsafe: bidirectional substring (`services/planning.py:42`),
`ilike`/`in` in the assistant (`services/assistant.py:67,228,298`) and MCP (`edibl_mcp.py:165`),
three copies of `_resolve_product`. "milk" can match almond milk; "scallions" won't match
"green onion"; nothing guards allergen/dietary/item_type boundaries.

## Decision
A single `services/matching.py` returning **ranked candidates with confidence + reasons**,
keyed on normalized text, aliases, barcode, `FoodConcept`, brand/variant, package size,
location, and unit-compatibility, learning from user corrections.
- **Reads** may aggregate plausible matches and *explain* the ambiguity.
- **Mutations** must **not guess** when candidates differ materially (allergen, dietary,
  `item_type`, concept): return structured candidates for confirmation, or apply an explicit,
  **visible and reversible** household policy. Substring never crosses an allergen/item_type edge.

## Consequences
- **+** "Use the milk" can safely pick the earliest-expiring *open dairy* milk under a visible
  policy, but never silently consume almond milk.
- **+** Kills three divergent resolvers.
- **−** Some agent flows gain a confirmation step — intended (agent safety > convenience).

## Update 2026-12-26: which match counts as the food (#161)
A score says how alike two names are, not whether one food is the other: "Milk" was a lone,
unopposed match for "soya milk", so plans counted it and mutations took it.
`services/same_food.py` now decides, for every read and mutation (`Candidate.same`):

- **the same:** only words known to be harmless differ, or a person said so (the food they
  chose, or an alias), and no claim differs;
- **unsure:** a word nothing is known about differs, usually a brand. A person is asked;
- **another food:** a word that names a food or a claim differs. It is named, never counted.

An unknown word is not assumed to be a brand. Measured on 52 names of foods made to replace
others ("Ripple Milk", "Naturli Butter"), that assumption took 33 for the real thing. A
product's group or concept can only add a difference, since both can be filled in by themselves.
