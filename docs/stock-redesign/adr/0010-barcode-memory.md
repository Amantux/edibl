# ADR-0010: What a barcode brings back

**Status:** accepted · issue #145 · builds on ADR-0005 to ADR-0009

## Context
While a product exists, scanning its barcode finds it with its food and pack weight. Two scans
forget: the barcode of a product that was deleted, and a second barcode of one product (another
size, another shop), which was never stored anywhere although the screen promised to remember it.

## Options
- **A. Keep deleted products,** hidden by a `deleted_at` column. *One column, but every product
  query has to leave them out, a miss shows deleted things, and old allergen verdicts come back.*
- **B. A small table of barcodes** per household, with only the answers to bring back. *One more
  table, but nothing that reads products changes, and it cannot hold what it has no column for.*

**B.** `remembered_barcodes`, one row per household and barcode, migration `0020`.

## Decision
- **The product is the truth while it exists.** The table is written when a product is deleted, so
  the person's latest answer wins by itself: another food, "none of these", or cleared again.
- **Kept:** the food with its dataset version, "none of these", the pack weight with its source, the
  name and brand. Item weights belong to the food and are not lost with a product.
- **Never kept: allergens and nutrition.** There is no column for them. The label is looked up again,
  and without a lookup the product is "not screened".
- **This does not break "nothing is matched at creation".** That rule is about guesses from a name.
  This puts back a person's own answer about this very barcode, says so when the item is added and
  in its details, and stays marked until somebody answers there.
- **An old pack weight is never used silently.** If the label gives another net weight (more than
  3% off) it is dropped, and the screen says what it was. If the label gives none, it is brought back
  marked, and the details ask "Same size pack?" until somebody taps "It fits" or changes it.
- **A second barcode** leads to its product from then on. The pack weight was given for the first
  one, so the message says so and the details ask whether it fits until somebody answers, unless the
  label gives the same weight. The product still has one pack weight. The form says that a change is for every pack of the
  product, and how to add another size as its own. Naming another product with that barcode moves it there.
- **Another size with its own barcode and product** (same brand and name without the size) is offered
  the food chosen before, first in the list. It is a suggestion, never applied.

## API
- `GET /products/barcode/<code>`: `remembered: {food, noneFit, pack}` for a deleted product. Without a
  lookup its name and brand come as a `suggestion` with `source: "remembered"`.
- `POST /stock` takes `packSize` (the label's text) and answers with `remembered`: the same, and
  `packIs`: `remembered`, `otherSize` (not used) or `otherBarcode` (in use, please check). Else null.
- `GET /products/<id>/food-identity`: `remembered: {food: bool, pack: "", "remembered" or
  "otherBarcode"}`. `POST /products/<id>/pack-weight/confirm` says that the weight fits.
- `POST` and `PUT /products` with a barcode that another product here has: 409 with that `product`.

## Consequences
- **−** A product that was ever in stock cannot be deleted today, because its history points at it
  (#159). Until that is fixed, "deleted and bought again" only happens to products that were never
  stocked; the second barcode and the other size work now.
- **−** The label's weight is only known when barcode lookup is on and Open Food Facts has it.
- **−** An export does not hold remembered barcodes.
- **−** Downgrading below `0020` drops them. Products keep their answers. Tested on SQLite only.
