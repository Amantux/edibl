# Look a food up

`POST /api/v1/products/lookup` gathers what is known about a food and returns a
**proposal for a person to check**. It saves nothing (AI usage is counted) and runs
only when called. Code: `backend/app/services/food_lookup.py`, `food_evidence.py`
(numbers and text), `food_web_search.py` (the searches).

## Request

| Field | |
|---|---|
| `productId` | Optional. A product of this household; its saved name, brand, barcode and category are the starting point. Its saved label text and matched food count only while the name and barcode sent are the saved ones. Another household's is a 404. |
| `name`, `brand`, `barcode`, `category` | Optional text. A field that is sent replaces the product's. A name or a barcode is required. |
| `image` | Optional base64 JPEG or PNG of the label, 5 MB at most, `data:` prefix allowed. Its metadata (GPS, orientation) is removed, so draw the photo upright on a canvas first. |
| `web` | `false` leaves the web search out: no search cost, and fast. |

It can take up to about 90 seconds. Errors carry an `error` to show: 422 for a bad
request, 429 when the household is over its limit (6 a minute, 60 a day; counted by each
server process, so up to twice that with the two the add-on runs) or when another lookup
is running. Only one runs at a time, because a lookup keeps one of those two processes
busy.

## Response

```json
{
  "query": {"name": "Tahini", "brand": "Sunita", "category": "condiment", "barcode": ""},
  "description": {"text": "Sesame paste", "sources": ["s1"]},
  "measures": [
    {"amount": 1, "unit": "tbsp", "grams": 15, "gramsPerMl": 1.014,
     "quote": "Serving size 1 tbsp (15 g)", "verified": true, "conflict": false, "sources": ["s1"]}
  ],
  "weights": [
    {"per": "pack", "item": null, "kind": "net", "grams": 280,
     "quote": "Net weight 280 g", "verified": true, "conflict": false, "sources": ["s1"]},
    {"per": "item", "item": "cookies", "kind": null, "grams": 11.33,
     "quote": "Serving size 3 cookies (34 g)", "verified": true, "conflict": false, "sources": ["s1"]}
  ],
  "otherNames": [{"name": "Sesame paste", "sources": ["s1"]}],
  "foods": [{"foodKey": "usda:169640", "name": "Honey", "datasetVersion": "SR Legacy 2018-04",
             "basis": "suggested"}],
  "sources": [{"id": "s1", "kind": "web", "title": "Sunita Tahini 280g", "url": "https://…"}],
  "status": {
    "packet": {"status": "skipped", "reason": "no_barcode", "message": "There is no barcode to look up."},
    "photo": {"status": "skipped", "reason": "not_asked", "message": "Not asked for."},
    "foodcore": {"status": "ok", "reason": null, "message": null},
    "web": {"status": "ok", "reason": null, "message": null}
  },
  "usage": {"aiCalls": 2, "searches": 1}
}
```

- Every key is always there. Lists can be empty and `description` can be null.
- `description` is a suggestion: Open Food Facts' English generic name, or its most exact
  category. Null without a barcode hit, and when the words make a claim about diet,
  allergens, health, age or safety. **A description written by AI, or taken from the web,
  is not built.**
- `otherNames` come only from Open Food Facts and FoodCore, never from web text.
- `unit` is `tsp`, `tbsp`, `cup`, `fl oz`, `ml` or `l`. `amount` can be a part (0.25 cup).
  When the source says how much its cup or spoon holds and that is not the US size, the
  row is in `ml`: "1 tbsp (20 ml) honey = 28 g" is 20 ml, 28 g.
- `per` is `item` (grams for one; `item` is the source's own word, which may be a
  plural) or `pack` (`kind` is `net` or `drained`, never mixed).
- `verified` true: code found the quoted words, with that number and unit, in the text
  the source returned (or it is FoodCore's). It does not mean the source is right.
  **False: only a model has seen it** (every label photo, and OpenAI answers that came
  without page snippets), **or the page is about this brand's food but says more than its
  name**, so it may be another variety. Show those as "check this".
- `quote` is the whole statement, exactly as in the source. It is null for FoodCore.
- `conflict` true: another row disagrees by more than 15%. Both are listed, never an
  average. Measures are compared by `gramsPerMl`, whatever the unit.
- Rows come best source first: packet, photo, FoodCore, web.
- `foods` has up to three. `basis`: `chosen` (a person matched it before), `name` (it
  fits the typed name) or `suggested` (it fits a generic name the model gave). Keys
  always come from Edibl's own dataset.
- `sources[].kind` is `packet`, `photo`, `foodcore` or `web`. `url` can be null. A web
  `url` is always http(s) and one the search returned. Show it: the vendors ask for
  sources to be credited.
- All text is plain. Bind it as text, never as HTML.
- There is no allergen information, on purpose. Text that touches on it is left out; a
  page whose title does shows its host name. Only `query.name` can hold such words, when
  they are part of the product's own name.

A web page's number is kept only when a whole sentence or label line is one of these,
with nothing before or after it:

- `1 cup [of] FOOD (340 g)`, or with `=`, `is`, `equals` or `weighs`
- `Serving size 1 tbsp (21 g)`
- `1 FOOD (50 g)`, `2 FOOD = 100 g`, `Serving size 3 FOOD (34 g)`, when the food itself is counted
- `Net weight 340 g`, `Drained weight 240 g`, `340 g ℮`

FOOD is the product's name, no more and no less. The two label lines do not name the food,
so there the page title has to, and say nothing else. A number is also dropped when:

- the title, or what stands before it, says anything but the food's name, measuring words
  and other rows of a table ("How much sugar is in honey?", "Cooked rice", "UK cups");
- for a sentence that names the food, anything but such words or label lines follows it
  ("The real figure is 340 g.");
- a nutrient, another country's cup or a cooked state is named anywhere before it;
- the page gives a second, different figure for the same thing, or is about several packs.

So expect far more gaps than rows. A person still has to check every row: a page can be
wrong.

`status.<source>.status` is `ok`, `partial` (the search stopped early; what it found is
there), `empty` (looked, found nothing), `skipped` or `failed`. `message` can be shown as it is. Reasons:

| Status | `reason` |
|---|---|
| skipped | `not_asked`, `no_barcode`, `barcode_lookup_off`, `reference_unavailable`, `no_name`, `no_provider`, `search_unsupported`, `photo_unsupported`, `budget_reached` |
| empty | `not_found`, `no_standard_food`, `no_results` |
| partial | `search_incomplete` |
| failed | `key_refused`, `search_key_refused`, `server_not_allowed`, `request_refused`, `provider_busy`, `provider_error`, `unreachable`, `timeout`, `unreadable_answer` |

## Which search is used

| Setup | Search | Text to check quotes against |
|---|---|---|
| `EDIBL_OLLAMA_SEARCH_KEY` set, any provider but Home Assistant | Ollama's hosted search | The page extract |
| Anthropic, on api.anthropic.com | `web_search_20250305`, 2 searches at most | Cited passages, up to 150 characters each |
| OpenAI, on api.openai.com | Responses API `web_search`, 2 tool calls at most | Snippets when returned, else none (`verified: false`) |
| A gateway, or Ollama without that key | None: `search_unsupported` | |
| Home Assistant | None: `search_unsupported` | |

Home Assistant is left out even with a search key: its agent can control the house, so
it must not read text from strangers' web pages.

Only the name, brand, barcode and category are sent out, and the photo if there is one.
Each search is charged by the vendor on top of tokens, which Edibl's cost view does not
include.
