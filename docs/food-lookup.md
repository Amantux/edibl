# Look a food up

`POST /api/v1/products/lookup` gathers what is known about a food and returns
**suggestions a person accepts one by one**. Nothing in it is verified. It saves nothing
(AI usage is counted) and runs only when called. Code: `backend/app/services/food_lookup.py`,
`food_evidence.py` (numbers and text), `food_web_search.py` (the searches).

## What the screen must do

Some rows are wrong, and only the person can tell. So the form has to (`FoodLookup.vue`, ADR-0009):

1. Show the `quote`, the page's title, its link and every `caution` beside each number.
2. Preselect nothing.
3. Have no "accept all": each row is accepted on its own.
4. Show the division for items: "3 cookies (34 g)" is 34 / 3 = 11.33 g each.
5. Put rows that disagree side by side.
6. Give the paid search its own button, and never repeat it automatically.
7. Show each source's `message`, so that a missing answer has its reason.
8. Bind everything as text, never as HTML.

## Request

| Field | |
|---|---|
| `productId` | Optional. A product of this household; its saved name, brand and barcode are the starting point. Its saved label text and matched food count only while the name and barcode sent are the saved ones. Another household's is a 404. |
| `name`, `brand`, `barcode` | Optional text. A field that is sent replaces the product's. A name or a barcode is required. |
| `image` | Optional base64 JPEG or PNG of the label, 5 MB at most, `data:` prefix allowed. Its metadata (GPS, orientation) is removed, so draw the photo upright on a canvas first. Without `web`, the packet is not looked up again (`not_asked`). |
| `describe` | `true` has the AI provider write a description from its own knowledge. It costs money too, sends only the name and brand, and without `web` nothing else is looked up. |
| `web` | `true` searches the web as well. It costs money at the AI or search provider, so it never runs unless it is asked for: give it its own button. |

It can take up to about 90 seconds. Errors carry an `error` to show: 422 for a bad
request, 429 when the household is over its limit (6 a minute, 60 a day; counted by each
server process, so up to twice that with the two the add-on runs) or when another lookup
is running. Only one runs at a time, because a lookup keeps one of those two processes
busy.

## Response

```json
{
  "query": {"name": "Tahini", "brand": "Sunita", "barcode": ""},
  "description": {"text": "Tahini", "sources": ["s1"]},
  "writtenDescription": null,
  "measures": [
    {"amount": 1, "unit": "tbsp", "grams": 15, "gramsPerMl": 1.014,
     "quote": "Serving size 1 tbsp (15 g)", "caution": [], "sources": ["s1"]}
  ],
  "weights": [
    {"per": "pack", "item": null, "kind": "net", "grams": 280, "division": null,
     "quote": "Net weight 280 g", "caution": [], "sources": ["s1"]},
    {"per": "item", "item": "cookies", "kind": null, "grams": 11.33, "division": {"grams": 34, "count": 3},
     "quote": "Serving size 3 cookies (34 g)", "caution": [], "sources": ["s1"]}
  ],
  "otherNames": [{"name": "Sesame paste", "sources": ["s1"]}],
  "foods": [{"foodKey": "usda:169640", "name": "Honey", "datasetVersion": "SR Legacy 2018-04",
             "basis": "suggested"}],
  "sources": [{"id": "s1", "kind": "web", "title": "Sunita Tahini 280g", "url": "https://…"}],
  "status": {
    "packet": {"status": "skipped", "reason": "no_barcode", "message": "There is no barcode to look up."},
    "photo": {"status": "skipped", "reason": "not_asked", "message": "Not asked for."},
    "foodcore": {"status": "ok", "reason": null, "message": null},
    "web": {"status": "ok", "reason": null, "message": null},
    "description": {"status": "skipped", "reason": "not_asked", "message": "Not asked for."}
  },
  "usage": {"aiCalls": 2, "searches": 1}
}
```

- Every key is always there. Lists can be empty and `description` can be null.
- `description` is a kind of food ("Honeys") from Open Food Facts' categories, when one is
  on a short fixed list. Nothing about diet, health, age or how it was made is on it. Free
  text from Open Food Facts or a page is never used.
- `writtenDescription` is `{"text": "…"}` in the AI provider's own words, or null. It has no
  source: show "Written by your AI provider, not checked" with it. `food_description.py`
  refuses the whole text unless every word is on its list of plain food and cooking words. The
  list has none for absence, people, health, diets, numbers or links. What the food **is** may show
  an allergen only if the food's own name shows it, and then all of those; if it names other
  ingredients ("of oil and vinegar"), it must show them too. What it is **used** for
  may name one only right after "with", "on", "in", "and", "or" or a comma, and "for" must lead to
  a dish, a meal or a way of cooking. It can still be wrong, so it stays "not checked".
- `otherNames` come only from FoodCore.
- `unit` is `tsp`, `tbsp`, `cup`, `fl oz`, `ml` or `l`. `amount` can be a part (0.25 cup).
  When the source says how much its cup or spoon holds and that is not the US size, the
  row is in `ml`: "1 tbsp (20 ml) honey = 28 g" is 20 ml, 28 g.
- `per` is `item` (grams for one; `item` is the source's own word, which may be a
  plural) or `pack` (`kind` is `net` or `drained`, never mixed).
- `division` is what the source printed when `grams` was worked out from more than one: 34 g for
  3 cookies. Null when nothing was divided.
- `quote` is the whole sentence or label line the number was read from, exactly as it
  stands in the text the source returned. It is from the first of the row's `sources`:
  show that one's title and link with it. A web number whose sentence is not in that text is not returned. It is null
  only for FoodCore's own rows. A photo's quote is what the model copied from it.
- `caution` is a list, to show as it is. It is empty, or has every one of these that applies:

  | `caution` | |
  |---|---|
  | `read from a photo` | Only a model has read it. |
  | `far from the usual weight` | A measure more than 25% from FoodCore's for the matched food. |
  | `may be another variety` | The page is about this brand's food, but its title says more. |
  | `sources disagree` | Another row differs by more than 15%. Both are listed, never an average. |

  Empty does not mean right: FoodCore has no figure for many foods, and none for the
  weight of one item or a pack.
- Rows come best source first: packet, photo, FoodCore, web.
- `foods` has up to three. `basis`: `chosen` (a person matched it before), `name` (it
  fits the typed name) or `suggested` (it fits a generic name the model gave). Keys
  always come from Edibl's own dataset.
- `sources[].kind` is `packet`, `photo`, `foodcore` or `web`. `url` can be null. A web
  `url` is always http(s), one the search returned, and has the name of a public site: no
  address in numbers, nothing on the home network. (Names are not resolved.) Show it: the vendors ask for
  sources to be credited.
- All text is plain. Bind it as text, never as HTML.
- There is no allergen information, on purpose. Text that touches on it is left out; a
  page whose title does shows its host name. Only `query.name` can hold such words, when
  they are part of the product's own name.

A web page's number is offered only when a whole sentence or label line is one of these:

- `1 cup [of] FOOD (340 g)`, or with `=`, `is`, `equals` or `weighs`
- `Serving size 1 tbsp (21 g)`
- `1 FOOD (50 g)`, `2 FOOD = 100 g`, `Serving size 3 FOOD (34 g)`, when the food itself is counted
- `Net weight 340 g`, `Drained weight 240 g`, `340 g ℮`

FOOD is the product's name, no more and no less. The label lines do not name the food, so
there the page title has to. Words anywhere on the page withdraw a number: a cup or spoon
that is not the US size ("1 cup = 250 ml", "Australian"), a cooked or otherwise changed state, a nutrient, a pack of
several. So does a next sentence with another weight, a second figure for the same thing,
or a title about two foods ("vs", "and", "compare"). A label line in the middle of a
sentence ("This is not the net weight 340 g"), or under a line that runs on into it, is not
offered either.

So expect more gaps than rows, and some wrong rows: on 1,403 test pages, 11 rows were not
what the page says about that food (see `test_no_statement_is_misread`).

`status.<source>.status` is `ok`, `partial` (the search stopped early; what it found is
there), `empty` (looked, found nothing), `skipped` or `failed`. `message` can be shown as it is. Reasons:

| Status | `reason` |
|---|---|
| skipped | `not_asked`, `no_barcode`, `shop_barcode`, `barcode_lookup_off`, `reference_unavailable`, `no_name`, `no_provider`, `search_unsupported`, `photo_unsupported`, `budget_reached` |
| empty | `not_found`, `no_standard_food`, `no_results`, `no_description`, `description_refused` |
| partial | `search_incomplete` |
| failed | `key_refused`, `search_key_refused`, `server_not_allowed`, `model_not_found`, `request_refused`, `provider_busy`, `provider_error`, `unreachable`, `timeout`, `unreadable_answer` |

## Which search is used

| Setup | Search | Text to check quotes against |
|---|---|---|
| `EDIBL_OLLAMA_SEARCH_KEY` set, any provider but Home Assistant | Ollama's hosted search | The page extract |
| Anthropic, on api.anthropic.com | `web_search_20250305`, 2 searches at most | Cited passages, up to 150 characters each |
| OpenAI, on api.openai.com | Responses API `web_search`, 2 tool calls at most | Snippets; when none are returned, nothing is offered |
| A gateway, or Ollama without that key | None: `search_unsupported` | |
| Home Assistant | None: `search_unsupported` | |

Home Assistant is left out even with a search key: its agent can control the house, so
it must not read text from strangers' web pages.

A search sends the name, brand and barcode with fixed instructions, and nothing else. The
category is not sent: it is free text and can be about a person. A photo lookup sends only the
photo and fixed instructions. With `EDIBL_BARCODE_LOOKUP` on, a lookup of the packet, also the
free one, sends the barcode to Open Food Facts; the form says so before the tap, from
`barcodeLookup` in `GET /own-foods/measures`.
Each search is charged by the vendor on top of tokens, which Edibl's cost view does not
include.
