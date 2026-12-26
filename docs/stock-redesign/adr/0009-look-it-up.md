# ADR-0009: Taking a looked-up weight into a form

**Status:** accepted · builds on `docs/food-lookup.md`, ADR-0007 (own foods) and ADR-0008 (weight per item)

## Context
`POST /products/lookup` finds weights in the packet's text, the list of foods, a label photo and
the web. Some are wrong, and only the person can tell. They belong in three forms: a cup or spoon
in the food form, one item in the item form, a pack in the product's pack form.

## Options
- **A. One lookup screen** that sends each number to its form. *Cost: a form that is half filled
  in has to be left or saved first, and the number and the field it goes into are never on screen
  together.*
- **B. "Look it up" inside each form,** showing the numbers that form can hold, with one kept
  result per product. *Cost: a number for another form has to be taken there, in a second step.*

**B.** The number lands in the field in front of the person. The kept result means that the second
form does not search, or pay, again.

## Decision
- **The free sources are asked first,** by "Look it up". The web search and the photo are paid, so
  each has its own button, and the cost is said above them. Only a tap asks. A result lives as long
  as the page is open; closing the form does not stop a search or lose what it found.
- **One number at a time.** Nothing is chosen for the person and there is no way to take all.
- **A taken number is an estimate,** `source = "found"`, until the person types their own. It is
  `estimated` in every amount worked out with it, like a similar food's weight. Choosing another
  measure or weight unit empties the field, because the page did not say that figure.
- **It keeps where it was read:** `{title, url, quote, caution}` in one nullable JSON column beside
  the weight (`own_food_measures.found`, `food_item_weights.found`), and one per weight for a pack
  (`products.pack_found`), because net and drained can come from different pages. One column and not
  three, because it is only ever read and written whole. A found weight without a title is refused.
- **Everything from a page is text.** Only an http(s) address becomes a link; the server drops any
  other, and the screen checks again.
- **The lookup sends the division** behind the weight of one (34 g for 3), so the screen does not
  have to read it out of the quote.

## Consequences
- **+** The export and import carry the source.
- **−** Stopping only stops the waiting. The server finishes, so a search may still be charged, and
  for that long another lookup is told to try again.
- **−** Downgrading below `0019` drops the sources and keeps the weights, which then look like the
  person's own in a pack. Tested on SQLite only.
