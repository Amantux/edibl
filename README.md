<p align="center">
  <img src="docs/logo.png" alt="Edibl" width="360">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FAmantux%2Fedibl">
    <img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Add the Edibl add-on repository to your Home Assistant.">
  </a>
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Amantux&repository=edibl&category=integration">
    <img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Add the Edibl integration to HACS via My Home Assistant.">
  </a>
</p>

[![HA validate](https://github.com/Amantux/edibl/actions/workflows/ha-validate.yml/badge.svg)](https://github.com/Amantux/edibl/actions/workflows/ha-validate.yml)
[![CI](https://github.com/Amantux/edibl/actions/workflows/ci.yml/badge.svg)](https://github.com/Amantux/edibl/actions/workflows/ci.yml)
[![HACS: custom](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Home Assistant add-on](https://img.shields.io/badge/Home%20Assistant-add--on-41BDF5.svg?logo=home-assistant&logoColor=white)](https://www.home-assistant.io/addons/)
[![Min HA version](https://img.shields.io/badge/Home%20Assistant-%E2%89%A5%202024.4.0-41BDF5.svg)](https://www.home-assistant.io/)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)

# Edibl 🥑

**Edibl is your kitchen's real inventory** — what food you actually have, where it
is, how fresh it is, and what you need to buy. It's a sibling to
[HomeHoard](https://github.com/Amantux/homehoard) (home inventory) and a partner
to **myMeal** (recipes & meal planning):

> **myMeal owns the recipes. Edibl owns the lay of the land. You talk to both to
> plan your food.**

Built on the same hardened stack as HomeHoard: **Flask + SQLite + Vue 3 + Docker**,
with a dedicated **MCP server** so an LLM (in myMeal, Home Assistant, or a chat
client) can query and act on your inventory.

## What it does

- **Track real stock** across multiple sites (home, the lake house), nested
  locations (fridge / freezer / pantry / **wine cellar**), with quantities,
  storage method, cost, and freshness.
- **Grouped, but tracked separately** — organic milk for drinking and filtered
  milk for ice cream are distinct products (own shelf-lives, own buy-dates) that
  roll up under one **Group** ("Milk"); every lot keeps its own expiry.
- **Everything's user-driven** — categories, units, freshness, and groups are
  free-form with autocomplete from what you already use; nothing is a fixed list.
- **Full agent CRUD** — the chat assistant and MCP tools can add, look up,
  **update, and remove** stock, not just query it.
- **Auto-estimate expiry** from the food's category × storage method — leave the
  date blank and Edibl fills it in. Vacuum-sealed + frozen meat lasts *years*;
  fresh dairy days.
- **Learns your food's real shelf life** — mark how things left the kitchen
  (eaten / spoiled / expired / tossed) and their ripeness (unripe/ripe/overripe);
  Edibl personalizes future expiry estimates from *your* losses and suggests what
  to buy less of ("your bananas usually last ~5 days"). Waste feed on the dashboard.
- **"Use it or lose it" dashboard** — what's expiring soon, everywhere.
- **Chat assistant on every screen** — ask "what's expiring?", "do I have eggs?",
  "what am I wasting?", or just tell it what you bought/ate. Provider-neutral and
  built for Home Assistant: point it at a local **Ollama**, any **OpenAI-compatible**
  endpoint, or **Anthropic**. It can look things up *and* act — add, update, and
  remove stock and shopping-list items by chat. (Requires a configured provider.)
- **Flexible bulk add** — log a whole grocery haul, a farm box, or a butchered
  animal in one action, with shared defaults + per-row overrides. **Paste a
  receipt or order** and an LLM extracts the items for you to review and add.
- **Barcode intake** — scan (native browser `BarcodeDetector`) or type a code;
  known products auto-fill, unknown ones can enrich from Open Food Facts.
- **Wine & alcohol** specialty view (vintage / varietal / region).
- **Shopping list → one-click "Copy for delivery"** — a paste-ready list for Uber
  Eats / Instacart, plus auto-suggestions for what you've run out of.
- **Meal-plan reconciliation** — ingest planned recipes from myMeal, see exactly
  what you have vs. need, and **order just the shortfall**.
- **Runout prediction** — learns your consumption rate and forecasts when you'll
  run out.
- **MCP AI tooling** — tools so you can *talk* to your pantry: "do I have
  butter? / what's expiring? / can I make this recipe? / order what I'm short on."
  Point Home Assistant's MCP Client (or myMeal's agent) at it.

## Assistant setup (required for chat)

The chat assistant needs an LLM provider — set one and it can query **and** act
(add / update / remove stock, edit the shopping list). Configure it in the Edibl
**Settings** page **or** in the Home Assistant add-on options (or the env vars
below) — whichever you use is remembered. Pick one:

```bash
# Local Ollama (recommended for Home Assistant / privacy):
EDIBL_LLM_PROVIDER=ollama  EDIBL_LLM_BASE_URL=http://localhost:11434  EDIBL_LLM_MODEL=llama3.1
# Any OpenAI-compatible endpoint:
EDIBL_LLM_PROVIDER=openai  EDIBL_LLM_API_KEY=sk-...  EDIBL_LLM_MODEL=gpt-6-luna
# Anthropic:
EDIBL_LLM_PROVIDER=anthropic  EDIBL_LLM_API_KEY=sk-ant-...  EDIBL_LLM_MODEL=claude-opus-4-8
# As a Home Assistant add-on, reuse HA's own conversation agent (completion-only):
EDIBL_LLM_PROVIDER=homeassistant
```

`ollama` / `openai` / `anthropic` support full chat CRUD (the same tools as the
MCP server: add / update / remove stock, edit the shopping list) and receipt
extraction. `homeassistant` reuses HA's configured chat agent for extraction and
simple Q&A (completion-only). Optional barcode enrichment: `EDIBL_BARCODE_LOOKUP=1`.

## Quick start

```bash
# Dev (auth off, in-memory-safe):
cd backend && EDIBL_DISABLE_AUTH=1 EDIBL_DATA_DIR=./data python run.py   # :7746
cd frontend && npm install && npm run dev                                # :5180

# Production (Docker):
export EDIBL_SECRET_KEY="$(openssl rand -base64 48)"
docker compose up -d --build
# then open http://localhost:7746 and wait for readiness:
until curl -fsS http://localhost:7746/api/v1/ready; do sleep 2; done
```

### MCP from other machines

`EDIBL_MCP_BIND` sets the address the MCP port is published on; the default is this
host only. **If you publish it wider and run with `EDIBL_DISABLE_AUTH=true`, the MCP
server now starts only with a credential**: set `EDIBL_MCP_SERVER_TOKEN` in `.env`, or create a
Full or MCP key in **Home Assistant → Access & keys**, then restart. Clients send it
as a Bearer token. Without one Edibl still runs, and the log says what to set.

### The first account

Applies to a standalone install with authentication on (the default). On the Home
Assistant add-on the first Home Assistant user to open Edibl is the owner instead.

- **Creating the first account needs a one-time setup code**, so that only you can
  do it. Select **Register** on the sign-in page and enter the code. Find it in:
  - the container log, printed at every start until it is used:
    `docker compose logs edibl | grep "setup code"`
  - the file `.setup_code` in the data directory (`/data` in the Docker image)

  In the API, send it as `setupCode`. Edibl deletes the code after use. If the file
  is lost, restart Edibl to get a new one.
- **That account is the instance administrator**, and it owns the household the MCP
  server and the integration key act on. Everyone who registers later gets a separate
  household and needs no code. Set `EDIBL_ALLOW_REGISTRATION=false` afterwards if
  nobody else should have an account.
- With the MCP server switched off (`EDIBL_MCP_ENABLED=false`) there is no household
  waiting, so a new install asks for no code: register before you expose the app.
- **Turning authentication on for an install that ran with `EDIBL_DISABLE_AUTH=true`**
  works the same way: the first account takes over the existing food, unless there is
  already an account (see the next point). Nobody can register while authentication
  is off. Review **Home Assistant → Access & keys** afterwards: keys made while it was
  off still work.
- **"Household split" in the startup log** means the MCP server and the integration
  key act on one household and your account is in another. Edibl does not merge them.
  The way out is a fresh install that imports your food:
  1. Export the JSON from the **Database** page of your account. If food is missing
     there, it is in the other household: export that one too, with the key stored in
     `.integration_token` in the data directory:
     `curl -H "Authorization: Bearer <key>" http://localhost:7746/api/v1/export`
  2. Stop Edibl and move its data directory aside. **Keep it**: the export is not a
     full backup. With Postgres, also point Edibl at a new empty database.
  3. Start Edibl, create the first account with the new setup code, and import each
     JSON file.

  The import restores names, amounts, dates of purchase and expiry, and the shopping
  list. It **loses** nested locations, use-by and opened dates, whether a package is
  open, label allergens, nutrition, minimum quantities, custom units, meal plans,
  your answers to "Does this count as milk?",
  history, settings, API keys and other accounts. An amount recorded as "some" comes
  back as 1. If that matters more than a working MCP server, stay split.

## Home Assistant

[![Add the Edibl add-on repository to your Home Assistant.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FAmantux%2Fedibl)

Click the button above to add the repository, then install **Edibl** — it pulls a
**prebuilt image** (no build on your device; aarch64 / amd64) and runs in the
sidebar via Ingress.

Edibl also ships a **HACS integration**: freshness/expiry **sensors**, an
`add_to_shopping_list` service, and your shopping list as a native **To-do List**.
Wire the chat assistant to a local **Ollama** / **OpenAI** endpoint (or reuse HA's
own conversation agent), or talk to your pantry by voice via HA Assist + MCP.
Full guide: [`docs/home-assistant.md`](docs/home-assistant.md).

## Docs

- [`docs/home-assistant.md`](docs/home-assistant.md) — add-on, HACS integration, Ollama/OpenAI, Assist/voice.
- [`docs/architecture.md`](docs/architecture.md) — data model, services, failure domains.
- [`docs/trust-boundaries.md`](docs/trust-boundaries.md) — trust boundaries & data flows, with the machine-checkable [`docs/trust-boundaries.manifest`](docs/trust-boundaries.manifest).
- [`docs/integration.md`](docs/integration.md) — **myMeal ↔ Edibl ↔ HomeHoard** wiring + the MCP tools.
- [`docs/roadmap.md`](docs/roadmap.md) — computer vision & weight estimation (planned) and more.

## Stack & posture

Flask API (gunicorn, non-root, fail-closed on weak secrets, WAL SQLite,
readiness vs liveness, security headers, rate limiting) · Vue 3 SPA · a separate
MCP (SSE) server · Docker + CI (lint / tests / readiness-gated smoke). Same
production-operability patterns proven on HomeHoard.
