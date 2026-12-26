# Trust boundaries & data flows

Inventory of Edibl's **data stores**, **data flows**, **trust boundaries** and
**out-of-scope (untrusted) egress**, plus — for every boundary — where the data
goes (database columns, environment variables, logs, MCP responses).

Companion artifact: [`docs/trust-boundaries.manifest`](docs/trust-boundaries.manifest) —
the machine-checkable manifest that enumerates the same stores/boundaries/destinations
and that a future PR must keep in sync (a CI check fails when a new route, MCP tool or
env var appears without a manifest entry). This file is the human-readable narrative;
the manifest is the checkable subset.

The manifest also carries machine-checkable lists of the registered **Flask routes**
(`routes`), the **MCP tools** (`tools`) and the **environment variables** (`env_vars`)
that `tools/check_trust_boundaries.py` compares against — a new surface in any of those
lists without a manifest entry fails the build.

## 1. Data stores

### 1.1 JWT signing secret (stateless tokens — no DB column)

- **Secret location:** env `EDIBL_SECRET_KEY`, or Docker secret `EDIBL_SECRET_KEY_FILE`
  (default `/run/secrets/...`). When neither is supplied the key is **generated once** and
  **persisted** to `<DATA_DIR>/.secret_key` with mode `0600`
  (`backend/app/settings.py` → `ensure_secret_key`, `secrets.token_urlsafe(48)`; fail-closed
  via `MIN_SECRET_LENGTH = 32` and `PLACEHOLDER_SECRETS` in `backend/app/settings.py`).
- **Consumption:** `backend/app/auth.py` → `create_token` / `decode_token` (HS256 over
  `current_app.config["SECRET_KEY"]`, `JWT_EXPIRES` ← `EDIBL_JWT_HOURS`, default 72 h).
- **Where it goes:** the secret never lands in a DB column and is never written to a log
  (covered by the `logsafe` redaction backstop + deployment-secret-value redaction).
  The JWT itself is **stateless** — the `sub` claim is the `users.id` FK — so no token
  table exists.

### 1.2 Long-lived API keys (machine clients) — `api_tokens`

- **Store:** DB table `api_tokens` (`backend/app/models/__init__.py`) — columns
  `token_hash` (SHA-256 hex of the `edbl_…` raw token, via `hash_token`), `hint`
  (first 9 chars), `scope` (`full` | `rest` | `mcp` | `debug`), `access` (`write` | `read`),
  `last_used_at`, `user_id`, `group_id`.
- **Raw token:** returned **once** at creation (`POST /api/v1/tokens`,
  `backend/app/api/tokens.py`, behind `owner_required`; scope `debug` additionally requires
  instance-admin; read-only keys are refused on mutating calls).
- **HA companion integration token:** minted at startup and persisted raw to
  `<DATA_DIR>/.integration_token` (mode `0600`) — `backend/app/integration_token.py` — scope
  `full`, bound to the shared household; handed to Home Assistant via supervisor discovery
  (`addon/register-discovery.py`).

### 1.3 MCP tokens (inbound client→server, outbound server→REST)

- **Inbound** (`backend/edibl_mcp.py`): legacy static `EDIBL_MCP_SERVER_TOKEN` **or** an API
  key with scope `mcp` / `full` (`_authorized`, `_key_ok`, `_auth_required`, `_should_refuse_to_serve`).
  `EDIBL_MCP_EXPOSE_EXTERNAL` is **fail-closed** (the server refuses to serve if no `mcp`-scoped
  key exists). Debug tools (`EDIBL_MCP_DEBUG_TOOLS`) are also fail-closed and gated on the
  `debug` scope.
- **Outbound** (MCP server → Edibl REST): bearer `EDIBL_MCP_API_TOKEN` (`backend/edibl_mcp.py`,
  `_HEADERS` on the internal httpx client that calls `/have`, `/stock`, `/dashboard/*`,
  `/plan/*`, `/integrations/*`).
- **Where it goes:** tokens travel in the `Authorization: Bearer …` header of the SSE-authenticated
  request and of the internal REST calls; tool-call audit lines (`_audit`) go to the instance log.

### 1.4 Chat / session content

- Edibl chat is **stateless per request**: `POST /api/v1/assistant/chat` and
  `POST /api/v1/assistant/chat/stream` (`backend/app/api/assistant.py`) accept
  `{messages: [{role, content}]}` or `{message}`; only the **last 20 messages** with
  **content ≤ 4000 chars** are forwarded; tool handlers commit themselves
  (`assistant.run_chat`, `backend/app/services/assistant.py`).
- There is **no chat/session table** — the conversation lives in the request payload (or in
  the caller, e.g. the SPA, which only holds the JWT in `localStorage['edibl_token']`,
  `frontend/src/api.js`). Chat latency metrics live in-process
  (`backend/app/services/chat_metrics.py`).

### 1.5 Stock / product records

- **Tables** (`backend/app/models/__init__.py`): `groups`, `users`, `locations`, `units`,
  `food_concepts`, `products`, `acquisition_lots`, `stock_lots`, `shelf_life_profiles`,
  `shopping_items`, `reservations`, `planned_items`, `detections`, `settings`, `consumption_events`,
  `inventory_events`, `jobs`, `ai_suggestions`.
- **Key columns:** `stock_lots.product_id`, `stock_lots.location_id`, `quantity`, `unit`,
  `storage_method`, `package_state`, `state`, `quantity_kind`, `provenance`, `confidence`,
  `purchase_date`, `opened_date`, `expiry_date`, `expiry_estimated`, `best_by`, `use_by`,
  `expiry_basis`, `expiry_confidence`, `cost`, `currency`, `source`, `lot_code`, `finished`,
  `notes`, `attrs` (JSON), `created_by`, `group_id`.
- **Append-only ledger:** `inventory_events` (`type`, `at`, `actor_user_id`, `source_app`
  (`web|api|mcp|assistant|ha`), `idempotency_key`, `reason`, `src_position_id`,
  `dst_position_id`, `delta_value`, `delta_unit`, `state_changes`, `confidence`, `provenance`,
  `reversal_of`, `summary`, `group_id`).

## 2. Trust boundaries

### 2.1 Browser → API (JWT bearer)

- **Surface:** SPA → `POST /api/v1/*` (blueprint prefix `/api/v1`, `backend/app/__init__.py` →
  `_register_blueprints`). JWT obtained via `POST /api/v1/users/login` / `POST /api/v1/users/register`.
- **Credential:** `Authorization: Bearer <jwt>` from `localStorage['edibl_token']`
  (`frontend/src/api.js`); invalid/absent → `401`.
- **Ingress:** Home Assistant add-on ingress is trusted only from the Supervisor peer
  (`172.30.32.2`, checked via the raw (un-rewritten) TCP peer behind `ProxyFix`) using
  `X-Remote-User-Id` / `X-Remote-User-Display-Name` / `X-Remote-User-Name` headers
  (`backend/app/auth.py`); unauthenticated peer → shared local user. Open mode
  (`EDIBL_DISABLE_AUTH`) is the explicit single-tenant fallback only.
- **Hardening in front of the boundary:** CORS (`EDIBL_CORS_ORIGINS`), rate limiting
  (`backend/app/__init__.py` limiter; chat `30/minute`), security headers (CSP, nosniff,
  `Referrer-Policy`, `X-Frame-Options`, HSTS) via `_register_security_headers`, WAF-free.

### 2.2 MCP client → MCP server (SSE + bearer)

- **Surface:** MCP server SSE at `EDIBL_MCP_HOST:EDIBL_MCP_PORT` (`:7767/sse`, run from
  `backend/edibl_mcp.py`).
- **Credential:** bearer = `EDIBL_MCP_SERVER_TOKEN` (legacy) or API key scope `mcp`/`full`;
  read-only keys (`access: read`) are refused on write tool calls (`_body_has_write_toolcall`).
- **Behaviour:** fail-closed when `mcp_expose_external`; debug tools require `debug` scope;
  tool calls audited.

### 2.3 Service → DB

- **Surface:** gunicorn workers (REST + Vue SPA) and the background worker → the database
  (`EDIBL_DATABASE_URL`, or the HA "Shared PostgreSQL" add-on).
- **Mechanics:** SQLite (WAL + `busy_timeout` + FK on) or Postgres; Alembic migrations +
  one-shot schema init under an exclusive file lock; backups via `GET /api/v1/export/backup.db`
  (instance-admin), `GET /api/v1/export`, `GET /api/v1/export/stock.csv`, `POST /api/v1/import`,
  `POST /api/v1/migrate/postgres`.

### 2.4 Addon → backend

- **Surface:** Home Assistant add-on / HACS integration → Edibl backend.
- **Mechanics:** via HA ingress (Supervisor peer + `X-Remote-User-*`) and/or the long-lived
  integration API key minted by `backend/app/integration_token.py` used by the HACS integration
  (`GET /api/v1/ha/sensors`, `POST /api/v1/ha/notify`); discovery via `addon/register-discovery.py`.

## 3. Where each boundary's data goes

| Boundary | Data | Store / column / env / log / response |
|---|---|---|
| Browser → API | JWT + user content (`Authorization`, chat `messages`) | JWT: stateless (`users.id`); secret: `<DATA_DIR>/.secret_key` / `EDIBL_SECRET_KEY`; chat content: LLM messages (below); logs: auth warnings scrubbed (`backend/app/logsafe.py`) |
| MCP client → MCP server | Bearer token + tool args / results | Token: ApiToken `token_hash` / `EDIBL_MCP_SERVER_TOKEN`; tool args: passed to REST handlers (`/have`, `/stock`, `/dashboard/*`, `/plan/*`, `/integrations/*`); results: JSON over SSE; audit: log file |
| Service → DB | Inventory writes | Columns listed in §1.5; ledger `inventory_events` |
| Addon → backend | Ingress identity + integration key | `X-Remote-User-*` headers; key: ApiToken (`scope full`) / `.integration_token` file; backend logs |

## 4. Out-of-scope untrusted egress

**User content sent to external AI providers is untrusted egress** and is explicitly out of
scope for operator-review controls.

- **In-app chat assistant** (`backend/app/services/assistant.py`): user chat content
  (last ≤20 messages, ≤4000 chars each) plus system prompt and tool schemas become
  provider `messages`; the reply is streamed back. Provider endpoints:
  `EDIBL_LLM_PROVIDER=ollama|openai|anthropic|homeassistant` with
  `EDIBL_LLM_BASE_URL`, `EDIBL_LLM_API_KEY`, `EDIBL_LLM_MODEL`, `EDIBL_LLM_AGENT_ID`,
  `EDIBL_LLM_TIMEOUT`, `EDIBL_LLM_MAX_STEPS` (`backend/app/config.py`). API key resolution:
  per-provider UI overrides → legacy single UI key → env key (`_active_key`); Home Assistant
  provider uses the Supervisor token. Base URL is SSRF-guarded at point of use
  (`backend/app/services/url_guard.py` → `llm_url_ok`).
- **Product enrichment** (`backend/app/services/enrich.py`): product fields →
  `https://ollama.com/api/web_search` with `EDIBL_OLLAMA_SEARCH_KEY`.
- **Barcode enrichment** (`backend/app/services/barcode.py`): barcode →
  `https://world.openfoodfacts.org/api/v2/product/{code}.json` or `EDIBL_BARCODE_DB_URL`
  (UPCitemdb); opt-in via `EDIBL_BARCODE_LOOKUP`.
- **Companion-app egress** (`backend/app/services/integrations.py`): planned ingredients →
  `EDIBL_MYMEAL_URL` / `EDIBL_MYMEAL_TOKEN`, `EDIBL_HOMEHOARD_URL` / `EDIBL_HOMEHOARD_TOKEN`.

**Marker:** all of the above carries **end-user/agent-derived content** (chat, recipe
ingredients, scanned barcodes, enrichment queries) rather than operator-supplied data, with
no per-message operator review. Treat it as **untrusted egress**: scrub/redact before it reaches
logs or provider payloads (`backend/app/logsafe.py`), and never let it drive destructive
actions without the existing human-in-the-loop guards (AI suggestions, detections, confirmations).

## 5. Acceptance checklist (this doc)

- [x] **Data stores** listed: JWT secret, API keys, MCP tokens, chat/session content, stock/product records.
- [x] **Boundaries** listed: browser → API (JWT), MCP client → MCP server, service → DB, addon → backend.
- [x] **Where each goes** stated: DB columns, env vars, logs, MCP responses.
- [x] **Out-of-scope untrusted egress** (user content → external AI providers) marked.

## 6. Related docs

- [`docs/architecture.md`](architecture.md) — data model, services, failure domains.
- [`docs/integration.md`](integration.md) — myMeal ↔ Edibl ↔ HomeHoard wiring + MCP tools.
- [`docs/configuration.md`](configuration.md) — env / add-on option reference.
- [`docs/chat-and-providers.md`](chat-and-providers.md) — chat assistant provider matrix.

---
End of inventory.
