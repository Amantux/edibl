# Changelog

All notable changes to the Edibl add-on. The patch version is **auto-bumped by
CI** on every release push, so Home Assistant always sees an update.

## Unreleased

**Important if anyone in your home has an allergy or a diet: Edibl no longer takes one
food for another.** Until now, "Milk" in your stock covered a recipe that asked for soya
milk, "Butter" covered vegan butter, and "Oat Milk" covered milk. The meal plan said you
had it, and cooking took it from your stock. (#161)

Now there are three answers:

- **Have it:** it is the same food. Size, cut, colour, grade, origin and well-known brands
  make no difference: "Whole milk" is milk, and "Soy milk" is soya milk.
- **Missing:** what you have is another food. Edibl names it: "You have Milk; the recipe
  asks for soya milk." It goes on the shopping list with that note.
- **Check:** Edibl does not know a word in the name, often a brand: "You have Moo Whole
  Milk. Does it count as milk?" It is not counted, taken or put on the shopping list.

**You answer each question once.** Tap "Yes" or "No" in the meal plan, or after cooking a
recipe. Edibl remembers it for that product and that ingredient, for your whole household.

- **It is only about that one product.** Another milk is asked about by itself.
- **What you buy is still stored as what it is.** If gluten-free bread counts as white bread
  for you, new white bread does not become gluten-free bread.
- **You can change it.** Open the product in Stock: it says "Counts as milk" or "Not milk".
- **If something important differs, Edibl says so and asks a second time**, for example
  "Butter doesn’t say it is vegan". That second yes can only be given on Edibl's own screens,
  not by the assistant or another app.
- **An AI app that uses Edibl through MCP can save your answer too.** Edibl cannot check there
  that it asked you, so the product then says "answered through MCP".
- **Nobody's answer is replaced unseen.** If somebody answered while your page was open, Edibl
  tells you instead of saving yours.
- **If you change the product's name, brand, group or food, or its label's allergens change,**
  Edibl asks again.

**At first you will see questions you did not get before**, mostly for brands Edibl does not know.
Filling in the product's brand answers many of them. The same rule applies when you cook or
use something up, in the assistant, in MCP, in Home Assistant, and when myMeal asks Edibl
whether you have something. (Using something up from myMeal's own assistant still picks by
part of the name, until myMeal is updated.) A product's
group no longer makes it that food: "Oat Milk" in the group "Milk" is not milk.

Two things of one name are kept as two products when the brand or group says they differ:
"Milk" by Oatly is no longer filed under your ordinary "Milk". Stock that was filed together
before stays together, so check products like that once.

**Edibl can only judge what you wrote down.** A plant drink saved as just "Milk", with no
brand or group, still counts as milk. The same goes for any special version saved under an
ordinary name. A brand helps, but Edibl knows only some makers of special foods. For foods
that often have such a version (milk, butter, mince, bread, beer, wine, sugar, salt, coffee
and others) it asks about a brand it does not know. For other foods, such as jam, cereal, tea
or soup, it does not ask. So write what matters in the name: "Gluten-free cereal".

**The add buttons on the Stock page open the form again.** Typing "add butter" there and
pressing Enter now always shows the form first, and no longer adds butter by itself. Two
quick taps on Add no longer add the item twice.

**Allergy fix: a product could wrongly say that its label declares no allergens.** Barcodes
that a shop prints itself, as on ham from the counter, are no longer looked up, because the
answer was about another shop's item. A product that got its allergens that way now says that
it has not been screened, so please read its label. Nutrition and serving size that came from
another shop's item stay for now, even if you change the barcode. A label that is saved while
Edibl looks up the same product is also kept now.

**"Look it up" also offers a description** for a food you add yourself. It is a few plain words
from the packet's category on Open Food Facts, and it goes into the form only when you choose it.

**"Suggest a description" writes a fuller one**, if you have set up an AI provider: what the food
is and what it is used for. It runs only when you press it and costs a little each time. It sends
the name and brand, nothing else. Nobody has checked the text, so it says so. Edibl shows it only
if it is made of plain food and cooking words. "Put my description back" returns your own text.

**OpenAI shuts down `gpt-4o-mini` on 14 January 2027, so Edibl now uses `gpt-6-luna`.**
OpenAI also shuts down `gpt-4o`, `gpt-4.1` and `gpt-4.1-mini` that day.

- **You use OpenAI and never chose a model:** nothing to do. `gpt-6-luna` costs less per
  token. If you entered token prices under AI usage, they are now $0.10 in and $0.50 out.
- **You chose one of those models,** in Settings or in the add-on option `llm_model`:
  Edibl keeps your choice. Settings shows a warning below it. Before that date,
  select **Use gpt-6-luna** there, then **Save**.
- **Your base URL is another server,** such as LiteLLM or Azure: nothing changes. Without
  a chosen model, Edibl still asks it for `gpt-4o-mini`. If that server passes requests
  on to OpenAI, see the documentation.
- **When a provider says it has no such model,** Edibl now tells you so, and which setting
  to change. **Update existing data** stops with that message.

**Give the weight of one item or one pack.** Tell Edibl what one clove or one tin weighs,
and it can use that when a recipe asks for grams and you count pieces, or the other way round.

**"Look it up" finds a weight for you.** It is in the forms where you enter one. It checks
the packet's text and Edibl's own list of foods first, which is free. If barcode lookup is on,
that sends the barcode to Open Food Facts.

- **"Search the web" and "Read a label photo" use your AI provider and cost a little each
  time.** They run only when you press them. The search sends the name, brand and barcode;
  the photo button sends only the photo.
- Each number shows where it comes from. Nothing is saved until you choose it and save the
  form, and it counts as an estimate until you type your own.

**Allergy fix, for new scans.** If a label's allergen list says "200 grams flour", that is
now read as wheat and gluten. It was read as "gram flour", which is made of chickpeas.
Raisins, currants, sultanas and more dried fruit now say "May contain" sulfites. Labels rarely
write their allergens this way, so you will probably notice nothing. Products that you scanned
before keep what they say, and matched foods and their weights do not change.

**AI keys now stay with the server they were saved for.** Edibl keeps one server and
key per provider, for chat and for each background task. Switching provider and back
no longer mixes them up, and a key you save from now on is sent only to the server
you saved it for.

**If you have only ever used one AI provider in Edibl, on one server, you have nothing
to do.** That includes your own base URL. Otherwise, check these:

- **You have ever switched provider or server, for chat or a background task.** Check
  each key and base URL in Settings. Edibl cannot always tell that an older key belongs
  elsewhere, and then keeps using it as before:
  - you switched the provider but never gave it a new key;
  - you switched away from your own server and back, and the base URL was lost. The key
    is then used with the provider's default server;
  - you used one key, then changed only the base URL.

  Enter the right base URL and key together.
- **You have used more than one provider.** Older versions did not record which server
  a key was for. These keys are not used until you confirm them:
  - a key for any provider other than the one chat uses now, including when a
    background task relies on it;
  - a background task's own key;
  - chat's own key, if chat's provider comes from the add-on options, or if the key
    dates from before Edibl kept one key per provider.
- **Chat or a task is set to Home Assistant, and you used another provider before.**
  The earlier keys and base URL are kept, but not used until you confirm them.
- **A key is clearly from another provider**, such as an `sk-ant-…` key saved under
  OpenAI. It is not used until you confirm it.

  To confirm, open **Settings → Chat assistant** or **AI for background tasks**, select
  the provider and check the base URL. If Edibl offers an address from an earlier
  version, answer that first. Then press **Use it for …**, or enter the key again.
- **A background task was set to "Same as chat" but still had its own server or key.**
  It now really uses chat's.

From now on, if you change a base URL to another server, enter the key again. Settings
tells you when a key is not used, and which server it is for. If you save keys with a
script, send `baseUrl` with `apiKey` when the provider uses a custom server. If the
add-on's `llm_base_url` changed while Settings was open, reload the page before you
enter a key.

**Keys in the add-on options** (these already apply since 1.6.47):

- **You typed a base URL or picked a provider in Edibl, but the key is in the
  add-on options (`llm_api_key`).** That key is now sent only to the add-on's own
  `llm_provider` and `llm_base_url`. Enter the key in **Settings → Chat assistant →
  API key**, or set the provider and base URL in the add-on options too. A server
  that needs no key keeps working.
- **You typed the myMeal URL in Edibl, but its token comes from
  `EDIBL_MYMEAL_TOKEN`.** Enter the token next to the URL in **Settings → myMeal**.

New in this version: **if you picked a different provider in Edibl than the add-on's
`llm_provider`**, the add-on's `llm_base_url` is no longer used for it. Enter the address
in **Settings → Chat assistant → Base URL**.

## 1.6.0 — Stable release

A stability milestone bringing this cycle's work together.

- **Groceries land in the right place.** Known items (milk, ice cream, …) are
  auto-filed to the correct location on intake; low-confidence guesses go to a
  highlighted **To place** review queue you fix in one tap. Cleaner sub-item
  nesting in the stock table.
- **One database, one AI setup across your apps.** Auto-provision Edibl's database
  on the **Shared PostgreSQL** add-on (opt-in — flip `use_shared_postgres`), copy AI
  provider settings between Edibl / HomeHoard / myMeal from the Settings page
  (optionally including the key), and a Database-page helper for pointing all three
  at one Postgres.
- **MCP, reachable and safe.** Expose the MCP server outside Home Assistant behind
  per-client, revocable API keys (`mcp_expose_external`). Every key now has an
  **access class — Read-Only or Read-Write** — and a scope (Full / REST / MCP),
  enforced on both the API and the MCP tools.
- **Report a bug from chat.** The assistant walks you through a short report and
  opens a prefilled GitHub issue; streaming replies are a Settings toggle.
- **Smarter barcode scanning (1D + 2D).** The scanner now tells 1D product codes
  (UPC/EAN/Code128…) apart from 2D codes (QR/DataMatrix…), so a QR code is no
  longer mistaken for a food barcode. With `barcode_lookup` on, an unknown 1D
  product is identified online (Open Food Facts → product DB → Ollama web-search)
  to prefill the item. New optional `barcode_db_key` for the product DB.

## 1.5.33

- **The companion integration just connects.** The add-on now hands Home Assistant
  a stable, auto-generated key over discovery, so the one-click integration setup
  works even with authentication turned on — no token to copy, and it survives
  restarts. Rotate it any time by revoking and re-adding.
- **You control access from the UI.** In **Settings → Access & keys** each key now
  has a **scope** — *Full* (API + MCP), *REST only*, or *MCP only* — and revoking a
  key cuts that access instantly. One place to grant or pull access for other apps,
  Home Assistant, and AI/MCP clients.
- **MCP access is key-controlled too.** Point an MCP client (e.g. Home Assistant's
  MCP integration) at Edibl and authenticate it with a *Full* or *MCP* key you mint
  in the UI — the same key store as the REST API. The bundled MCP server also keeps
  working in **hardened mode** (`disable_auth: false`), where unauthenticated
  callers now get a clean 401 while ingress and keyed clients keep working.
- Poll interval for the Home Assistant integration is now adjustable (its options),
  and Edibl warns at startup if it's left open on the network with no front door.
- **MCP tools sharpened (HA voice / agents).** New tools surface the AI search
  (`search_products`), on-demand `describe_product`, and policy-aware
  `reorder_suggestions`. Fixed tools that could **silently move/clear a lot's
  location** when given an unknown location name (they now report it), and
  `use_stock` returns a friendly "no stock" instead of a raw error.
- **AI product descriptions (Ollama web search).** Look a product up online and
  store a short, factual **searchable description** so search finds it by what it
  actually is. Batch-enrich from **Settings → AI product descriptions**, or per
  product via the API. Set an Ollama search key (add-on option `ollama_search_key`
  / `EDIBL_OLLAMA_SEARCH_KEY`). First real Alembic delta migration (`0002`).
- **"Find myMeal" is much faster.** Candidate add-on hosts are now probed in
  parallel with a short timeout (instead of one-at-a-time), so discovery returns in
  ~1–2s even when several candidate addresses don't answer.
- **Optional PostgreSQL.** Set `database_url` (add-on option) to a
  `postgresql+psycopg://…` URL to store data in an external Postgres instead of the
  built-in SQLite (still the default and recommended). The schema is created and
  migrated automatically — Edibl now manages its schema with **Alembic** on both
  SQLite and Postgres, and existing SQLite databases are adopted seamlessly on
  upgrade.
- **Move your data to PostgreSQL.** Two ways to copy an existing SQLite database
  into an empty Postgres: **Settings → Migrate to PostgreSQL** in the UI, or set the
  `migrate_from_sqlite` add-on option and restart once. A faithful, id-preserving,
  all-tables copy into an **empty** target (it refuses a non-empty one); your SQLite
  data is never modified.

## 1.5.32

- **The screen keeps up now.** When stock changes from the **chat assistant**, or from
  another device / Home Assistant / an automation, the open page updates its numbers on
  its own — instantly for chat, and for outside changes as soon as you return to the tab
  (plus a quiet periodic refresh while you're looking). No more manual reloads. Applies
  to Dashboard, Stock, Shopping, Meal plan, and Locations.

## 1.5.31

- **Add from the home page, in place.** The Dashboard's "Add stock" now opens the add
  form right there — no jumping to another screen. (Add is now one shared, consistent
  dialog everywhere.)
- **Bulk add is smart too.** Typing an item name in a bulk row auto-fills its
  category, unit, and storage, just like the single add.
- **Tidier Settings.** The settings page is grouped into **Connections** (assistant,
  myMeal) and **Your data** (keys, export/backup, import).

## 1.5.30

- **A review queue for AI detections.** Lower-confidence items from a photo/receipt
  (or a future vision/agent source) can be sent to a **"To review"** list instead of
  added blind — each shows its confidence, flags when you **already have** that
  product, and lets you tweak the amount before confirming or dismissing. Bulk-add
  gains a "🔎 Send to review" option.

## 1.5.29

- **Honest expiry.** Edibl now keeps the raw dates from the pack (best-by, use-by)
  separately from its own forecast, and tells you which it's using: "Best by Aug 12",
  "Use by Aug 12", or "Est. good until Aug 9" — hover any expiry tag to see the basis.
  Freezing/thawing update the forecast and say so.
- **A real database backup.** Settings → "💾 Backup database" downloads a consistent
  point-in-time copy of the whole database (taken safely even while Edibl is running).
- **Sturdier storage.** The database now runs in WAL mode with a busy timeout and
  foreign-key enforcement — better under concurrent access, safer on a single file.

## 1.5.28

- **"Made it" on the meal plan.** One tap deducts a meal's ingredients from your
  actual stock (matching food/beverage products, preferring open packages and
  soonest-to-expire, spilling across lots), tells you what you were short on, and
  clears the satisfied planned items — closing the loop from plan to inventory. It
  never matches a non-food consumable.

## 1.5.27

- **Home Assistant sensors & notifications.** A new `GET /api/v1/ha/sensors` feed
  exposes items-in-stock, expiring-soon, expired, open-packages, and to-restock (with
  the actual item lists as attributes) — drop it into a REST sensor and automate off
  it. `POST /api/v1/ha/notify` sends a "use soon / restock" persistent notification
  you can trigger from a daily automation. See docs/home-assistant.md.

## 1.5.26

- **The condition scale now speaks the item's language.** Adding produce shows a
  ripeness scale (Unripe → Ripe → Overripe), bakery shows staleness (Fresh-baked →
  Stale), meat/seafood their own wording, and everything else the general
  Fresh → Going-off scale — chosen automatically from the item's category.

## 1.5.25

- **Adding stock is smarter and smoother.** As you type an item's name, Edibl now
  classifies it — auto-filling the category, unit, storage, group, and food type —
  so you rarely need "More options". It uses your configured AI model when there is
  one, and a built-in classifier otherwise (works with no setup).
- **Add from anywhere, instantly.** The Dashboard's "Add stock" button now opens the
  add form immediately instead of waiting for the page to load.
- **Reliability fix:** a fast first page-load (which now fetches several things at
  once) could hit a race that returned a server error on brand-new/standalone
  installs — fixed so the shared local user is created safely under concurrency.

## 1.5.24

- Maintenance release — republishes the add-on so Home Assistant picks up the
  latest build. (If HA still doesn't show an update, reload the add-on store:
  Settings → Add-ons → ⋮ → Check for updates / Reload, then hard-refresh.)

## 1.5.22

A visual polish pass — verified on phone, tablet, and desktop.

- **No more sideways scroll or clipped content.** Page headers now wrap their
  actions below the title instead of pushing the page wide, buttons never break
  across two lines, and wide tables scroll neatly inside their card.
- **Clearer "on hand".** The stock list now reads naturally — "2 cartons · 1 open",
  a plain "1" for simple items, and "some" for things you only track as present
  (no more confusing "0 count"). Expiry tags stay on one line.
- **Truer "running low".** The predicted-runout list no longer shows items whose
  amount is unknown as "runs out in ~0 days".
- Small fixes: "1 item" vs "N items", tag chips no longer wrap mid-word.

## 1.5.21

A frontend consistency + accessibility pass across the whole app.

- **Consistent, accessible feedback.** One global notification system replaces the
  old per-page toasts and pop-up alerts; messages are announced to screen readers,
  errors stay until dismissed, and Undo lives right in the toast.
- **Every dialog is keyboard-friendly.** Modals now trap focus, close on **Esc**,
  and return focus where you were — across add, bulk, use, reconcile, item actions,
  and location screens.
- **Nothing fails silently.** Pages that couldn't load used to show nothing; now
  they surface a clear message (with retry) and every action reports success or a
  specific, readable error.
- **Snappier loads.** The Dashboard and Stock pages fetch their data in parallel
  instead of one request after another.
- **Polish.** A visible keyboard focus ring everywhere, a "skip to content" link,
  a proper sign-in form, and a fixed Locations empty state.

## 1.5.20

- **Starts ready to use.** Every household now begins with a **Kitchen** containing a
  **Fridge** and **Freezer**, so you can add stock right away (existing installs get
  them too, once).
- **Condition on the way in.** The add form has a simple **1–5 condition scale**
  (Fresh · Good · Okay · Use soon · Going off) so you can note freshness as you stock.
- **Smarter add.** Item names now **autocomplete from your kitchen** as you type
  (server-side), and when you add something you already have, Edibl **defaults its
  location to wherever most of it already lives**.
- **Chat closes on mobile.** Added a proper ✕ on the chat panel — the bottom sheet no
  longer traps you.

## 1.5.19

- **A dashboard that's a launchpad, not just a readout.** The landing page now opens
  with the same tap-through cards as the Stock page — **Use it or lose it**, **Open
  packages**, **Restock**, **Reconcile a place** — each jumping straight to the right
  view, plus a one-line "here's what needs attention" summary in the header.
- **Restock now** on the dashboard lists what's below your reorder levels (reserved
  stock accounted for) with one-tap **Add to list**.
- At-a-glance tiles (items, locations) are now clickable, expiring items link through,
  and the whole page shares the look and feel of the rest of the app.

## 1.5.18

- **"Running low" in one tap.** Any stock item's ⋯ menu now has **Running low — add
  to list**, which drops it onto the grocery list linked to the product and tagged
  **low**. The shopping list shows that tag (and the note), so a quick delivery order
  can prioritise what you're actually short on.

## 1.5.17

A redesigned stock experience, an easier myMeal connection, and a nicer chat.

- **Stock, reimagined around answers.** The stock page now opens with the things
  you actually want to know — **Use it or lose it**, **Open packages**, **Running
  low**, and **Reconcile a place** — as tap-through cards, plus a single search box
  that also adds items or asks the assistant. The full grouped list is still there,
  one tap away.
- **Running low, handled.** Set a minimum on an item and it shows up under Running
  low with a suggested amount and a one-tap "Add to list" (it even accounts for what
  you've reserved for planned meals).
- **Reconcile a location** from the app: walk a place, fix the counts, mark what's
  missing, add what you found — committed as one undoable step.
- **Cleaner item actions.** Correct / Split / Move / Freeze / Thaw now live in a
  tidy action sheet instead of pop-up prompts.
- **See inside a place.** Tap any location to see exactly what's in it, add there, or
  reconcile it.
- **Easier myMeal connection.** Picking a discovered add-on, or pasting a connect
  link, now connects **and verifies** in one step — with clearer guidance when
  there's nothing set up yet.
- **A friendlier assistant.** The chat opens instantly, looks nicer, animates
  gently (and respects reduced-motion), and works as a proper bottom sheet on phones.

## 1.5.16

The kitchen-stock redesign, phases 2–5 — everyday actions, transformations, and
smarter planning, all on the one shared, fully-reversible engine.

- **Everyday actions, done right.** Correct an amount to what you actually measured,
  move a lot to another location, split a portion off, or merge two of the same
  thing together — each is a single tap, and each can be undone. "Use the milk" now
  draws from the open carton first, then the soonest-to-expire, and spills across
  cartons instead of stopping at one.
- **Stock takes.** A new reconciliation flow lets you walk a location, correct what's
  there, mark what's missing, and add what you found — committed (and undone) as one
  operation. More honest than expecting everyone to log every teaspoon.
- **Kitchens transform, not just consume.** Freeze and thaw (with the shelf-life
  estimate adjusting automatically), and turn stock into other stock — "made stock
  from the carcass", "cooked 2 lb chicken into 4 servings" — keeping the lineage.
  Items bought together now stay linked as one purchase even when split up.
- **Smarter, safer suggestions.** Edibl now understands that "scallions" and "green
  onion" are the same thing, keeps dairy and almond milk apart, and never offers a
  dishwasher tablet for a recipe. Set a minimum/target per item and it suggests what
  to reorder — counting what you've reserved for planned meals, and honest about
  anything it's unsure of.
- Every one of these works from the app, the chat assistant, and the MCP tools
  identically, and writes to the same audit ledger.

## 1.5.15

- **Open a package without using it up.** Stock now tracks whether a package is
  sealed or opened as its own thing (a carton can be frozen *and* open). Each item
  gets an **Open** button, and groups read naturally — "2 cartons: 1 open, 1 sealed".
- **Honest amounts.** You can log that you *have* something without pretending to
  know how much — cilantro shows "some", a spice shows its level — instead of a
  made-up "1". Unknown never silently becomes a number.
- **Undo that means it.** Recording what you used now offers a one-tap **Undo** that
  reverses that exact action from a full history, rather than guessing a quantity.
- **One brain for changes.** The app, the chat assistant, and the MCP tools now make
  inventory changes through one shared engine, so they always behave the same way.
- Under the hood: every stock change is written to an append-only ledger with who/
  when/why, quantities are unit-aware (no more adding litres to grams), and existing
  data migrates automatically with an opening-balance entry. First step of a larger
  kitchen-stock redesign — see docs/stock-redesign.

## 1.5.14

- **Who added it.** In a multi-user household (behind Home Assistant), each stock
  lot now shows who added it (👤 name). Only shown for real HA users, so a
  single-user or standalone install stays uncluttered.

## 1.5.13

- **Multi-user behind Home Assistant.** Each HA user now gets their own Edibl
  identity (auto-provisioned from the ingress sign-in), all sharing one
  household — so stock, plan, and shopping are shared but identity is per-person.
  The **first** user is the **owner** and can change household config (assistant
  provider, myMeal connection, API keys, data import); everyone else is a
  **member** with full inventory / plan / shopping / chat use. The Settings page
  is owner-only. Trust boundary enforced: the identity headers are honored only
  from the Home Assistant Supervisor proxy — a forged header from a directly
  published port is ignored and falls back to the shared local user. Standalone
  installs are unchanged (your account owns its household).

## 1.5.12

- **Access & keys + connect links.** Settings gains a token manager — generate a
  named API key (shown once, copy, revoke) — plus a one-click **connect link**
  that bundles Edibl's address + the key. Paste a myMeal connect link into the
  myMeal card to fill its URL *and* token in one step. This is for **standalone /
  cross-network** setups; behind Home Assistant Ingress siblings still connect
  with no key at all.

## 1.5.11

- **Config UX.** The Settings → Chat assistant card gains **↩ Reset to add-on
  default** (clears the values set in the app so it falls back to the add-on / env
  config), and a note that changes here are instant while add-on *Configuration*
  changes need an add-on restart. Standalone `docker-compose.yml` now loads your
  `.env` so every setting there reaches the container.

## 1.5.10

- **Config syncs both ways.** The Home Assistant conversation-agent id is now a
  real add-on option (`llm_agent_id`) and env var — previously it could only be
  set in the app's Settings page, so the `homeassistant` provider was
  half-configurable from the add-on. The Settings page now also *shows* an
  add-on/env-set agent id (not just a UI override), so the two surfaces agree.
- **Standalone made explicit.** Added a documented `.env.example` covering every
  `EDIBL_*` setting for standalone Docker, with the auth differences between
  running on your own vs behind Home Assistant Ingress called out.

## 1.5.9

- **"Find myMeal" now actually finds it.** Looking up a *sibling* add-on's real
  internal hostname requires the Supervisor **`manager`** role — the default role
  is denied, so discovery was blind (and myMeal's container isn't named
  `mymeal`/`local-mymeal`, so guessing failed too). The add-on now requests
  `hassio_role: manager`. **Updating will ask you to re-approve the add-on's
  permissions in Home Assistant.** The 🔧 Diagnose output also now reports the
  add-on's own hostname and distinguishes a role denial from a token/network
  problem.

## 1.5.8

- **Smoother add-stock.** The Add form now leads with just the essentials — name,
  quantity, unit, location — with everything else tucked under **More options**.
  Typing a name you've used before **auto-fills its category, group, and unit**,
  and a new **Add & another** button keeps the form open (holding your location /
  storage / category) so a grocery haul goes in fast. Name field is focused and
  Enter submits.

## 1.5.7

- **Troubleshoot discovery** — the Settings → myMeal card has a **🔧 Diagnose**
  button (and a read-only `GET /integrations/mymeal/discover/debug` endpoint) that
  shows exactly which hosts "Find myMeal" tried and what each returned. No secrets.

## 1.5.6

- **Fix "Find myMeal".** Discovery relied solely on the Supervisor's per-add-on
  info API, which the default add-on role can't read for a *sibling* add-on — so
  it found nothing. It now also probes the internal add-on hostnames
  (`mymeal` / `local-mymeal:7850`) and returns only instances that actually
  answer, so it works without extra permissions or port mapping.

## 1.5.5

- **Reverse a consumption over the API** — new `POST /stock/<lot>/unconsume`, and
  the consume response now returns `consumptionId`/`consumedAmount`. This lets a
  connected app (e.g. myMeal's chat) offer one-tap **undo** of recording that
  food was eaten/spoiled, restoring the quantity and removing the event.

## 1.5.4

- **One assistant for the whole kitchen.** When a myMeal instance is connected,
  Edibl's chat can now also **manage myMeal** — look up recipes, see and add to
  the meal plan, create recipes, and add to myMeal's shopping list (mutations are
  undoable). It's fully optional and auto-detected: with no myMeal connected these
  tools don't appear and standalone Edibl is unchanged. Paired with myMeal's chat
  gaining Edibl pantry tools, either app's chat manages both — and registering
  both MCP servers (plus HomeHoard) with Home Assistant's MCP Client lets one HA
  Assist pipeline drive everything by chat or voice. See
  [docs/home-assistant.md](../docs/home-assistant.md).

## 1.5.3

- **Zero-URL integration setup, matched to HomeHoard** — the add-on now registers
  its auto-discovery whenever it runs under the Supervisor (previously only in
  auth-disabled mode), falls back to the container hostname if the Supervisor
  doesn't report one, and the config flow **probes the add-on before offering the
  discovered card** so it never creates a dead entry. Add the "Edibl" card and
  you're done — no URL, no token, no port mapping.

## 1.5.2

- **Connect to a myMeal add-on in one click** — the Settings → myMeal card can
  now **find myMeal running as a Home Assistant add-on** (via the Supervisor) and
  fill in its internal address, so Edibl reaches it on the add-on network without
  you knowing the hostname or mapping a port.

## 1.5.1

- **Auto-discovery** — when the add-on runs it registers with the Supervisor, so
  the Edibl integration is offered automatically in Home Assistant (no URL/token,
  no port mapping — HA reaches the add-on internally). Config flow gains a hassio
  discovery step.
- **Connect to myMeal from the UI** — the Settings page has a myMeal card (URL +
  token, Test connection, Pull plan now), persisted per-household and overriding
  the env default.

## 1.5.0

Milestone release rolling up everything since 1.0.0: product grouping, user-driven
categories/units/freshness, full agent CRUD with surfaced + undoable chat actions,
receipt/order extraction (text **and** photo), a Home Assistant To-do shopping
list, notification blueprint, data export/import, mobile-friendly UI with an
in-app Settings page, and configurable providers (incl. Ollama key + model
polling, and targeting your HA conversation agent).

## 1.4.5

- **Better Ollama support** — send Ollama's API key (for secured / cloud Ollama)
  on every call; the Settings page can **list and pick models** polled straight
  from your Ollama server (and from OpenAI / Anthropic).
- **Use your Home Assistant conversation agent** — the `homeassistant` provider
  now takes an optional agent id (e.g. `conversation.ollama`) so it targets your
  Ollama conversation agent instead of the default.

## 1.4.4

- **Configure the chat provider from the UI** — the Settings page now has an
  editable provider form (Ollama / OpenAI / Anthropic / Home Assistant, base URL,
  model, API key). It's persisted per-household and **overrides** the add-on
  default, so you can set it up in Home Assistant *or* in Edibl and it's
  remembered either way. The API key is stored locally and never shown back.

## 1.4.3

- **Mobile-friendly** — the sidebar now collapses into a top-bar menu on phones
  (previously navigation was hidden on small screens), wide tables scroll, and
  modals fit. A new **Settings** page shows the assistant status and the
  export/import tools.
- **Home Assistant messaging** — an importable **notification blueprint** sends
  expiry alerts through any HA notify service (companion app, Telegram, …).

## 1.4.2

- **Surfaced, undoable chat actions** — the chat now shows each tool call it made
  (added / updated / removed stock, shopping edits, consumption) as a distinct
  row, and mutating ones have an **Undo** button that reverses just that action.
- CI now auto-bumps the add-on version on release pushes.

## 1.4.1

- Add-on **icon** and **logo**, an "Add to my Home Assistant" repository button,
  a web favicon, and this changelog.

## 1.4.0

- **Shopping list as a Home Assistant To-do List** entity (HACS integration) —
  add/complete/delete, two-way synced.
- **Receipt photo → items**: snap a photo of a receipt in Bulk add and a
  vision-capable model (gpt-4o / Claude / `llava`) extracts the items.
- **Data export/import** — full JSON snapshot + stock CSV, additive import (a new
  **Data** page).
- Advisory **security-scan CI** (pip-audit, npm audit, gitleaks, Trivy).

## 1.3.0

- **Paste a receipt / order → auto-extract** items with the LLM, review, then add.
- New **`homeassistant`** LLM provider — reuse Home Assistant's own conversation
  agent (completion-only; powers extraction and a relay chat).

## 1.2.0

- The chat assistant now **requires an LLM provider** (ollama / openai /
  anthropic); the limited built-in fallback was removed. Without a provider the
  chat shows setup guidance.

## 1.1.0

- **User-driven** categories, units, and freshness (free-form + autocomplete).
- **Product grouping** — distinct products (organic vs filtered milk) roll up
  under one group while keeping separate shelf-lives; grouped stock view.
- **Full agent CRUD** on stock via the chat assistant and MCP tools.
- Renamed ripeness → **freshness**; added an internal **source** field.

## 1.0.0

- Initial Home Assistant add-on: Ingress-served Edibl, prebuilt multi-arch images
  (aarch64 / amd64) via GitHub Actions, the MCP tool server, and a
  provider-neutral chat assistant (Ollama / OpenAI / Anthropic).
- Lifecycle learning (personalized shelf life from your losses), flexible bulk
  add, barcode intake, wine/freezer views, and the myMeal reconciliation bridge.
