# ADR-0012: What a person answered about a product is kept, for that product only

**Status:** accepted · **Date:** 2026-12-26 · **Builds on:** ADR-0003 (`same_food`, #161)

## Context
The word rule says "check" when nothing is known about a word: "You have Moo Whole Milk. Does
it count as milk?" Without a memory the same question comes back with every plan.

## Decision
- **One row per product and need** (`same_food_answers`): yes or no, and what differed when the
  yes was given. It is not kept with the food or as another name: those reach every product with
  that food, and a yes about one carton must not.
- **The answer comes before the word rule**, in `matching._Asked.compare`, so every route sees it.
  A "no" also takes the product out of the questions and the shopping note.
- **A yes to something that differs takes a second yes**, to a sentence that says what: a claim
  either side makes, an allergen the product's name shows, a maker of special versions, or two
  names the rule holds for two foods. The client sends that sentence back, and the server
  compares it with the one it would show now.
- **An answer holds for the product as it was.** `state` is a hash of its name, brand, group, food
  and label allergens. A change asks again; putting the old value back restores the answer. The
  question carries the state too, so an answer to an old screen is refused. If a later version of
  Edibl sees a difference the person was not told of, it asks again.
- **The assistant and MCP save an answer, and never the second one.** The assistant's tool only
  works when its last message ended with the question about that product and that need, asked
  nothing else, and the reply is a plain yes or no. That is read in English; in other words
  or another language nothing is saved, and it asks again. MCP has no
  view of the conversation, so there it takes two calls, like `delete_stock`, and takes nothing
  from the stock. An answer that came through MCP or an API key is marked (`via`), and the
  product says so. The server refuses the second yes from an API key.
- **A yes is not an identity.** It says what the household has, not what a new thing is. New
  stock is never filed under a product that only counts as it, whatever the route: white bread
  filed as the gluten-free bread that "counts as white bread" would tell a coeliac's plan that
  there is gluten-free bread. The same goes for staples and groups.
- **Nobody's answer is replaced unseen.** The request says which answer the page showed. If
  another one holds, it is refused (`answered`).

## Consequences
- **+** Asked once, and changed on the product in one tap.
- **−** The export does not carry the answers. An import matches products by name alone, and an
  answer must not land on another product of that name. Backups and the copy to Postgres have them.
- **−** An own food's new name does not ask again; choosing another food does.
- **−** MCP cannot prove that a person answered. The second yes stays out of its reach.
- **−** Downgrading below `0020` drops the answers.
