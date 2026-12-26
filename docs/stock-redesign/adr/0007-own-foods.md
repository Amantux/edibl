# ADR-0007: Foods a household adds itself

**Status:** accepted · builds on ADR-0002 (foodcore owns conversion) and ADR-0006
(persisted food identity)

## Context
The reference dataset has no gochujang. "None of these" stops the question, but the
product then never converts between a cup and grams, and nothing says what it is. FoodCore
is shared, read-only reference data, so a household's own foods have to live in Edibl.

## Options
- **A. Its own table, with a prefixed key in `Product.food_key`** ("own:<uuid>"). One food
  serves every jar of it, and is found by search. *Cost: every reader of `food_key` must
  know the prefix.*
- **B. A name and description on each product.** No new kind of key. *Cost: the second jar
  has to be described again, and the two can disagree.*

**A.** There are few readers of `food_key`, and they are listed below.

## Decision
- **`own_foods`** holds the name and description; **`own_food_measures`** holds one row per
  kind of measure and `item`, with its source. Only `volume` exists today, with no item. Rows
  leave room for a clove and a bulb, or a small and a large egg, without changing this one.
  What a pack weighs belongs to the product, because jars of one food differ in size.
- **A key is worth nothing outside its household.** Every lookup takes the group, and
  `Product.own_food` joins on it too, so a key that got into another household's row by any
  route has no name and no weight there.
- **Readers of `food_key`:** the queue and the product's food line treat an own key as
  current while the food exists, and as gone once it is deleted; it is never `stale`, because
  it has no dataset version (`""` is stored). Consumption converts by the food's measure or
  refuses. `/stock` sends the key with `name` and `gramsPerMl`, because no other app can look
  the key up. The MCP server and the Home Assistant integration do not read it.
- **A measure is stored as it was entered** ("1/3", "cup", 80, "g"), so editing shows the
  person's own numbers, and a third stays a third. The density is worked out when needed.
- **The arithmetic is in `quantity.convert_for_food_key`, not in foodcore's engine.** The
  engine accepts a supplied portion, but refuses when no dataset is loaded, and its spoon
  sizes are rounded: one cup to grams and back came to 1.0000034. The sizes are the ones
  `quantity.py` already had.
- **"About the same as flour" is an estimate that converts.** ADR-0002 refuses foodcore's
  estimates because a float cannot say it is one. Here a person chose the comparison for this
  food, so it is their statement; it is stored as `similar`, shown with "about", and becomes
  `person` only when the weight is changed or the person says so: not in an edit of the name,
  nor in an import that lost the food it was copied from. The figures come from FoodCore. Brown sugar is
  not offered: the dataset only has it packed or loose, which differ too much to pick one.
- **An amount worked out with an estimate says so** (`estimated` on the draws, the preview and
  the cook rows). The lot that remains does not: its amount becomes a plain number, as after
  any use, and correcting the food later does not change it.
- **A food is offered only if the product allows it.** Adding "Milk" to "Oat Milk" is not
  answered with whole milk, and the household's own "Milk" is offered with a warning.
- **Names differing only in case, accents or spaces are one food.** Marks outside Latin, Greek
  and Cyrillic count, because there they make a different letter.
- **After a lost reply** the server says whether the food now there is the one a request
  described (`yours`). Another person's food of the same name is never written over.
- **Adding and matching is one transaction**, so a refused match leaves no stray food.
- **Nothing is inferred from the description.** Allergens stay "not checked", and a food is
  suggested for a "vegan" product only if its *name* says so ("Not vegan" is prose too).
  Words left out of a name follow the rule of ADR-0006, for these foods and for "Did you mean".
- **Undoing an add deletes the food** only while nobody has edited it or used it elsewhere.
- **Two people editing one food: the last save wins.** Accepted for one household.
- **Deleting is two steps** and names the products that use the food. They return to the
  queue. It cannot be undone, and an older Undo that would bring the key back is refused.

## Consequences
- **+** "Half a cup of gochujang" draws grams from the tub.
- **+** Changing a measure affects later conversions only: stock and history hold amounts,
  not references to it.
- **+** The JSON export carries own foods, and an import recreates them and their matches
  under new keys. The database backup and the SQLite to Postgres copy include both tables.
- **−** An import still does not restore matches to dataset foods. That is older than this
  and unchanged.
- **−** Downgrading below `0017` deletes own foods, after clearing the products matched to
  them. Tested on SQLite only.
