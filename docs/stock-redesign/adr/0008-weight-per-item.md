# ADR-0008: What one clove, slice or tin weighs

**Status:** accepted · builds on ADR-0006 (persisted food identity) and ADR-0007 (own foods)

## Context
Recipes count things: 2 cloves, 1 slice, 1 tin. Stock is often counted too: 12 eggs. Edibl
refused to turn a count into grams, because FoodCore's figures for one item are conventions
("a medium onion") and a bare number cannot say that it is one (ADR-0002).

## Options
- **A. Rows in `own_food_measures`**, whose `item` column was meant for this. No new table.
  *Cost: only the household's own foods have such rows, and eggs, garlic and bread are listed
  foods. People would have to add their own "Egg", which the form talks them out of.*
- **B. A household table keyed by food key, for listed and own foods alike.** *Cost: one more
  table; `own_food_measures.item` stays empty.*

**B.** It is the only one that covers an egg.

## Decision
- **One clove belongs to the food** (`food_item_weights`: household, food key, item). **A pack
  belongs to the product** (`products.pack_*`), because tins of one food differ in size. Net and
  drained weight are stored apart.
- **A weight is used only for its own item.** A slice is not a loaf. Plurals and case do not
  matter. Edibl has always treated "egg", "piece" and "count" as the same unit, so they share
  one weight, called "whole one".
- **When both could answer, the product's pack comes before the food's "tin".**
- **A tin weighs two things, and the question decides which.** Asked for grams from stock kept in
  tins, it gives its drained weight: a recipe wants the chickpeas, not their water. Asked for a
  tin from stock kept in grams, it is its net weight, because that is what was bought: 800 g is
  two 400 g tins. When only the drained weight is known it is used there too, as an estimate.
- **The same item is one for one.** "2 cloves" from a lot counted in cloves needs no weight.
  "Tin" is not one of the items the food form suggests, because its size is the product's; it
  can still be typed there, as a fallback for every product of that food.
- **FoodCore's figure is offered, never used on its own.** Accepting it stores `listed`, an
  estimate that is shown with "about" and marked `estimated` in every amount worked out with it,
  until somebody changes the weight.
- **One conversion, `inventory.selection.factor`,** serves cooking, its preview and the plan.
  Before this the plan used plain units, so it could call for something that cooking then found.
  That also makes the plan use cup weights.
- **Saving sends changes, not the whole list.** An item that is not named keeps its weight, so
  two people, or an older app, cannot wipe each other's. The same now holds for the name, the
  description and the cup measure of an own food: not sent means unchanged, and `[]` clears the
  measure. The form sends only what the person changed.
- **`POST /stock/consume` answers in the unit asked for.** `consumed` used to add up what each lot
  gave, so grams and kilos were summed. `draws` still has each lot's own amount. When the weight
  of one is missing, `notKnown` says so and where to add it.
- **An import that does not say where a weight is from makes it an estimate.**
- **A `stale` food's item weights are not used** until the food is confirmed, like the rest.
  The pack weight does not depend on the food and still is.

## Consequences
- **+** `/stock` carries `product.unitWeights`, so another app can do the same sums.
- **+** The export carries both. Item weights of a listed food are useful after an import only
  once the product is matched again, because imports do not keep those matches (#150).
- **−** "Tin" and "can" are different items, as they always were in Edibl.
- **−** Downgrading below `0018` drops the weights. Tested on SQLite only.
