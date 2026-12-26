# ADR-0011: Other names for a food

**Status:** accepted · issue #144 · builds on ADR-0008 to ADR-0010

## Context
A household says "besan" and has a product called "Gram flour 1kg". FoodCore knows many second names,
but not "Mum's chilli mix", and nothing here could be told one.

`FoodConcept.aliases` exists already. It does not fit: a concept is a display group that Edibl makes
from the `family` text, not the food a product is matched to. It holds allergens, one name can sit
in two groups, and no screen edits it.

## Options
- **A. Put the names in `FoodConcept.aliases`.** *No migration, but a name would lead to a group that
  carries allergens, a clash can only be found by reading every list, and the names are lost to a
  product whose family changes.*
- **B. A small table of names** per household and food key. *One more table, but the database itself
  keeps one name to one food, and it cannot hold anything else.*

**B.** `food_names`, migration `0021`.

## Decision
- **A name belongs to the food,** listed or the household's own, so it works for every product with it.
- **One name, one food.** A name that already means another food here (an own food, another food's
  other name, a product with another food) or in FoodCore is refused, with a sentence that says
  which. Words that fit several listed foods ("chickpeas") are free for each of them.
- **The person's names win** over what FoodCore would suggest for the same words.
- **A name finds, it never decides.** Nothing is matched by it without a person, and the allergen
  and diet checks do not read it.
- **Only FoodCore offers names,** those in brackets in its own entry, and only free ones. No AI and
  no web page does.
- An own food's names go with it. Renaming it to one of them drops that name from the list.

## API
- `GET /foods/<key>/names`: `names: [{id, name}]` and `ideas`. `POST` with `name`: 201, 400 (no name),
  409 (means another food) or 503 (the list of foods cannot be asked). `DELETE .../names/<id>`.
- `otherNames` in products, stock and `food-identity`. `called` in search results says which other
  name was found. `GET /products?q=` finds them. Exports hold `foodNames`, and an import brings them back.

## Consequences
- **−** Typing "besan" when adding stock still makes a new product, unless "Use …" is tapped.
- **−** Two foods cannot share a name, not even when a household uses it for both.
- **−** Downgrading below `0021` drops the names. Tested on SQLite only.
