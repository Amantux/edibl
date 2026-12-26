# Integration: myMeal ↔ Edibl ↔ HomeHoard

The design principle: **each app owns what it's authoritative about, and they
query each other.** myMeal knows recipes & meal plans; Edibl knows the real food
inventory; HomeHoard knows the rest of the house. You (via an LLM/chat) talk to
all three.

```
   myMeal (recipes, meal plans)                 HomeHoard (home inventory)
        │  pushes planned ingredients                 ▲ cross-query non-food
        ▼                                             │
   ┌─────────────────────────── Edibl ───────────────┴──────────┐
   │  REST API (/api/v1)   +   MCP server (:7767/sse, 14 tools)  │
   │  what's on hand · expiring · shortfall · order · consume     │
   └─────────────────────────────────────────────────────────────┘
                         ▲ you talk to it (LLM / chat / HA Assist)
```

## 1. myMeal → Edibl (propagate planned ingredients)

myMeal pushes the ingredients its planned recipes need; Edibl reconciles them
against real stock.

```bash
# Push a recipe/plan's ingredients (idempotent by sourceRef):
curl -X POST http://edibl:7746/api/v1/integrations/mymeal/plan \
  -H "Authorization: Bearer <edibl-api-token>" -H "Content-Type: application/json" \
  -d '{"meal":"Pancakes","sourceRef":"recipe-42","items":[
        {"name":"Eggs","quantity":6},
        {"name":"Whole milk","quantity":1,"unit":"l"},
        {"name":"Flour","quantity":200,"unit":"g"}]}'

# See availability + shortfall:
curl http://edibl:7746/api/v1/plan            # {planned, items[], shortfall[], canMakeAll}
# Turn the shortfall into a shopping list:
curl -X POST http://edibl:7746/api/v1/plan/order
```

**Stateless recipe check** (no persistence) — "can I make this right now?":

```bash
curl -X POST http://edibl:7746/api/v1/plan/check \
  -d '{"ingredients":[{"name":"Rice","quantity":200,"unit":"g"},{"name":"Beans"}]}'
```

## 1a. What myMeal reads from `GET /api/v1/stock` (the pantry-match contract)

myMeal answers "what can I cook with what I have" by reading `/stock` and
matching each lot to recipe ingredients itself — the matching is about recipes,
which are myMeal's. These are the fields of `items[]` it depends on, and what
it does with each. **The
contract is additive only**: a field here is never renamed or removed, and both
apps must keep working across a version mismatch in either direction
(`backend/tests/test_stock_contract.py` pins this side).

| Field | Type | Meaning | What myMeal reads it for |
|---|---|---|---|
| `product.name` | string | Product name. | The name match — the fallback when either side has no food identity. |
| `product.foodIdentity` | `{foodKey: string, datasetVersion: string, name?: string, gramsPerMl?: number \| null, estimated?: boolean}` \| `null` | The FoodCore identity persisted on the product (ADR-0006), exactly as stored. `null` = none. `datasetVersion` is the snapshot the key was chosen in; a key only means something against that snapshot. A key starting `own:` is a food the household added (ADR-0007): it is in no dataset, `datasetVersion` is `""`, and only then are `name`, `gramsPerMl` (what a person said it weighs, `null` if they did not) and `estimated` (true when it was copied from a similar food, or looked up) sent. | The identity match: the pair, compared with myMeal's own snapshot. On a lot matched by name instead, which state the key's food declares (cooked, dried, canned…). |
| `product.unitWeights` | `[{unit: string, grams: number, estimated: boolean}]` | What one of a counted unit of this product weighs in this household (ADR-0008): "clove", "tin", or `count` for a plain count (an egg). A tin's is its drained weight when that is known: what it gives a recipe, not what a whole one weighs. Weights of a food that has to be confirmed again are left out, because cooking does not use them either. `estimated` is true for a usual or looked-up weight somebody accepted. Empty when nobody said. It says nothing about any other unit. When it is absent, a count cannot be compared with a weight. | Not read yet. It would let "2 cloves" or "240 g" be compared with a counted lot. |
| `quantity` | number \| `null` | Raw amount in `unit`. `null` for a presence / unknown lot. | Compared only with a recipe line in the very same unit. `0` is "none left". |
| `unit` | string | Raw unit, as stored. | As above; never converted by myMeal. |
| `baseQuantity` | `{value: number, unit: "g" \| "ml" \| "count"}` \| `null` | `quantity` + `unit` normalised to the dimension's base unit, so lots in different units add up and the consumer never learns Edibl's unit spellings. `null` — never 0 — when there is no honest number: a presence / unknown lot, a unit with no base (pack, can, serving, a level, anything unregistered), or an amount that is not finite and non-negative once converted. Never food-aware: a litre stays 1000 ml. | Every other comparison, and adding lots up. `value: 0` is "none left". |
| `quantityKind` | string | `exact` / `estimated` / `approximate` / `presence` / `unknown`. | One value only: `unknown` — not known to be there, so it cannot satisfy a recipe line that asks for no amount. Every other value, and the field's absence, are treated alike (an estimated amount is a number). |
| `expiryDate` | ISO datetime \| `null` | Effective expiry. | A lot dated before today stays on hand and is left out of every sum. |

myMeal reads no other field of the row.

`product.foodIdentity` and `baseQuantity` were added together; a consumer that
finds them absent is talking to an older Edibl and must fall back to name
matching and treat amounts as not comparable — never as enough.

myMeal refuses a `/stock` response of more than 5,000 lots or 32 MiB rather
than match against part of it. `/stock` is not paginated; if a pantry ever
approaches that, pagination is the fix here, not a bigger limit there.

## 2. Edibl → myMeal / HomeHoard (outbound queries)

Configure the sibling base URLs + tokens; calls are bounded and degrade
gracefully (a missing/unreachable sibling returns `{configured/reachable:false}`
rather than erroring):

```
EDIBL_MYMEAL_URL, EDIBL_MYMEAL_TOKEN
EDIBL_HOMEHOARD_URL, EDIBL_HOMEHOARD_TOKEN
```

`GET /api/v1/integrations/status` shows what's wired. `POST
/api/v1/integrations/mymeal/pull` pulls the upcoming plan **from** myMeal (expects
myMeal to expose `GET /api/v1/plan/ingredients` → `{items:[{name,quantity,unit}]}`
— adjust the path in `services/integrations.py` to match myMeal's real API).

## 3. The Edibl MCP server (AI tooling)

A separate SSE server (`:7767/sse`, `EDIBL_MCP_SERVER_TOKEN` to require auth; needed, or an
API key, when `EDIBL_MCP_BIND` publishes it beyond this host) with
15 tools an LLM uses to query & act. Point Home Assistant's **MCP Client**, or
myMeal's agent, at it.

**Query:** `do_i_have`, `whats_in_stock`, `expiring_soon`, `runout_forecast`,
`freezer_inventory`, `wine_cellar`, `food_insights` (what you waste + per-item
"lasts ~N days" learning).
**Bridge to recipes:** `check_recipe`, `plan_status`, `ingest_meal_plan`,
`order_shortfall`, `remember_same_food` (the user's answer to "does this count as that?";
a yes to a differing claim or allergen can only be given in Edibl).
**Act:** `add_stock`, `bulk_add_stock` (a whole haul at once), `record_consumption`
(with an `outcome`: eaten/spoiled/expired/discarded — feeds shelf-life learning),
`add_to_shopping_list`, `shopping_list`.

## 4. The in-app chat assistant (same tools, on every screen)

Beside the MCP server (for external agents/HA), Edibl has a **built-in chat
assistant** on every screen — the same inventory tools, provider-neutral so it
suits a Home Assistant deployment:

```
EDIBL_LLM_PROVIDER = ollama | openai | anthropic
EDIBL_LLM_BASE_URL, EDIBL_LLM_API_KEY, EDIBL_LLM_MODEL
```

`ollama`/`openai` use the OpenAI function-calling shape; `anthropic` uses the
Messages API. An LLM provider is **required** — with none configured the chat
returns setup guidance (`/api/v1/assistant/config` reports `enabled:false` +
`setup`). With a provider it can query and full-CRUD stock. Endpoints:
`GET /api/v1/assistant/config`, `POST /api/v1/assistant/chat`
({messages:[{role,content}]} → {reply, actions, enabled}). An unreachable
provider returns an error message rather than 500-ing the chat box.

Example conversation the tools enable:

> *"I'm making pancakes tonight."* → `check_recipe(...)` → *"You have milk but
> you're short 6 eggs and 200 g flour — want me to add them to the list?"* →
> `add_to_shopping_list(...)`. Later: *"I used a dozen eggs"* →
> `record_consumption("eggs", 12)` (feeds runout forecasting).

## Auth for machine clients

Generate a long-lived Edibl API token (`POST /api/v1/tokens`, shown once,
`edbl_…`) and give it to myMeal / the MCP server (`EDIBL_MCP_API_TOKEN`). Tokens
are SHA-256 hashed at rest and revocable.
