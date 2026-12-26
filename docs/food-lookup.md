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
  "description": {"text": "A paste of ground sesame seeds, used in dressings.", "sources": ["s1"]},
  "measures": [
    {"amount": 1, "unit": "tbsp", "grams": 15, "gramsPerMl": 1.014,
     "quote": "1 tbsp (15 g)", "verified": true, "conflict": false, "sources": ["s1"]}
  ],
  "weights": [
    {"per": "pack", "item": null, "kind": "net", "grams": 280,
     "quote": "Net weight 280 g", "verified": true, "conflict": false, "sources": ["s1"]},
    {"per": "item", "item": "cookies", "kind": null, "grams": 11.33,
     "quote": "3 cookies (34 g)", "verified": true, "conflict": false, "sources": ["s1"]}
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
- `unit` is `tsp`, `tbsp`, `cup`, `fl oz`, `ml` or `l`. `amount` can be a part (0.25 cup).
- `per` is `item` (grams for one; `item` is the source's own word, which may be a
  plural) or `pack` (`kind` is `net` or `drained`, never mixed).
- `verified` true: code found the quoted words, with that number and unit, in the text
  the source returned (or it is FoodCore's). It does not mean the source is right.
  **False: only a model has seen it**, which is so for every label photo and for OpenAI
  answers that came without page snippets. Show those as "check this".
- `quote` is only the words the number was read from. It is null for FoodCore.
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

A number is kept only if every word around it is a known measuring word or part of the
food's own name, and the statement names the food in full, or names none and the page
title is about this food alone. So "1 cup of peanut butter" says nothing about butter, nor
does "serving size 1 cup" on a page titled "Lemon tahini dressing" about tahini. Expect
gaps more often than wrong rows; a person still has to check every row.

`status.<source>.status` is `ok`, `empty` (looked, found nothing), `skipped` or
`failed`. `message` can be shown as it is. Reasons:

| Status | `reason` |
|---|---|
| skipped | `not_asked`, `no_barcode`, `barcode_lookup_off`, `reference_unavailable`, `no_name`, `no_provider`, `search_unsupported`, `photo_unsupported`, `budget_reached` |
| empty | `not_found`, `no_standard_food`, `no_results` |
| failed | `key_refused`, `server_not_allowed`, `request_refused`, `provider_busy`, `provider_error`, `unreachable`, `timeout`, `unreadable_answer` |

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
