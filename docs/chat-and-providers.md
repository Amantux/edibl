# Chat + AI providers — architecture & reuse guide

How the chat assistant and the pluggable LLM/SLM provider layer are wired, written
so the structure can be lifted into a new project. HomeHoard is the reference
implementation; the same shape ships in the sibling apps (Edibl, myMeal) with two
documented variations (per-group vs instance-global config; Edibl's self-contained
provider module).

Everything here is provider-agnostic: the app code never imports a vendor SDK
directly. Swapping Ollama ↔ OpenAI-compatible ↔ Claude is a config change.

---

## 1. The layers at a glance

```
UI (Chat.vue) ──POST /chat or /chat/stream──▶ api/chat.py (endpoint: session + commit)
                                                     │
                                                     ▼
                                        services/ai/agent.py
                                        run_chat / run_chat_stream
                                        (tool loop: model ↔ execute_tool)
                                                     │  provider.chat / chat_stream
                                                     ▼
                                        services/ai/registry.py  ──▶  provider_config.py
                                        get_provider()               (env + DB overrides,
                                                     │                 SSRF guard)
                          ┌──────────────────────────┼──────────────────────────┐
                          ▼                          ▼                          ▼
                   ollama.py                  openai.py                   claude.py
              (AIProvider adapters: available / _complete / chat / chat_stream)
```

Two operations cover every AI feature:
- **`complete_json`** — one-shot "return structured data" (enrichment, categorize,
  cluster). Portable by *prompting for JSON and parsing*, never a vendor's
  structured-output API.
- **`chat` / `chat_stream`** — a conversational turn with optional tool-calling.

---

## 2. The provider interface (`services/ai/base.py`)

```python
@dataclass
class ToolCall:      id: str; name: str; arguments: dict
@dataclass
class ChatResult:    content: str = ""; tool_calls: list[ToolCall] = []

class AIProvider(ABC):
    name: str
    def available(self) -> bool: ...                     # has key/host/model?
    def _complete(self, system, prompt, max_tokens) -> str: ...
    def chat(self, messages, system="", tools=None, max_tokens=2048) -> ChatResult: ...
    def chat_stream(self, messages, system="", tools=None, max_tokens=2048): ...  # generator
    def complete_json(self, prompt, system="", max_tokens=4096) -> dict:          # uses _complete + extract_json
```

- **`tools`** uses a neutral schema `[{name, description, parameters}]` where
  `parameters` is JSON-Schema. Each adapter translates to its own wire format.
- **`ChatResult`** is the normalized return: text plus a provider-agnostic list of
  `ToolCall`. The agent loop only ever sees this — it has zero vendor knowledge.
- **`extract_json`** tolerates ```` ```json ```` fences and prose, and raises
  `ProviderError` on anything that isn't a JSON object, so callers never defend
  against a non-dict.

### Adapter specifics (the only vendor-aware code)

| | tools out | tool calls parsed from | streaming |
|---|---|---|---|
| **Ollama** (`ollama.py`) | `{"type":"function","function":{name,description,parameters}}` | `message.tool_calls[i].function` (`arguments` already a dict) | `POST /api/chat` with `stream:true` → NDJSON lines, each `message.content` delta; tool calls arrive in the message object |
| **OpenAI** (`openai.py`) | same OpenAI function shape | `msg.tool_calls[].function` (`arguments` a **JSON string** → `json.loads`) | `stream=True` → `choices[0].delta.content`; tool-call args stream **fragmented by index** and must be concatenated before parsing |
| **Claude** (`claude.py`) | `{name, description, input_schema}`, `system` is a top-level param | `content` blocks of type `tool_use` (`input` is a dict) | `client.messages.stream(...)`: `text_stream` for deltas, `get_final_message()` for `tool_use` blocks |

SDKs (`openai`, `anthropic`) are **lazy-imported** inside `_get_client` so a
pure-Ollama install needs neither installed. Floors: `openai>=1.55.3`,
`anthropic>=0.42.0` (older `openai` passes a removed `proxies` kwarg to httpx 0.28
and crashes).

### `chat_stream` event protocol

`chat_stream` is a generator that yields, in order:
- `{"type": "delta", "text": str}` — zero or more, as text is generated
- exactly one terminal `{"type": "final", "result": ChatResult}` — full content + tool calls

`base.py` ships a **non-streaming fallback**: run the blocking `chat()`, emit its
whole content as one delta, then the final. Adapters override it with real token
streaming. This means "streaming works everywhere" even before an adapter has a
true streaming path.

---

## 3. Config resolution (`registry.py` + `provider_config.py`)

- **Precedence, per field:** non-empty DB override **>** env / add-on default.
- Storage is **per-provider namespaced** (`<provider>_<field>`) so one vendor's
  secret is never sent to another's endpoint when you switch providers.
- **`get_provider()`** resolves the effective config in a request, builds the
  active adapter, and raises `ProviderError` if none is configured or it isn't
  fully configured (missing key/host/model). **`provider_for_group(gid)`** builds a
  provider *outside* a request (background worker / MCP) by resolving that group's
  overrides explicitly.
- **SSRF guard** (`url_guard.llm_url_ok`) validates any user-supplied base URL:
  blocks link-local / cloud-metadata (169.254.x, IPv4-mapped, fe80::); allows
  loopback + LAN. Enforced on save and on the model-probe.

### Residual risks & accepted limitations (outbound URL guard)

The authoritative account of accepted residuals, and of the policy amendments
that superseded the original 2026-11-27 text, is the threat-model ADR
(`docs/url-guard-threat-model.md`, Revision 1). Every operator- or owner-supplied
outbound URL — the LLM base URL, the connected-app URL, the MCP API URL, the
barcode DB and the provisioning candidates — is decided by
`url_guard.validate_url` under its call-site context. The operator-facing summary
of what the guard deliberately leaves open:

- **DNS rebinding** — every check resolves the host afresh via `socket.getaddrinfo`,
  so a name re-pointed at a link-local / loopback address after a check is caught by
  the next check. Accepted residual: a rebinding landing between one check and the
  following request is not fully mitigated without resolver pinning.
- **Unresolvable hosts** — a host that cannot be resolved passes validation (there is
  nothing to refuse) and the real request simply fails, which callers already surface
  as a friendly "provider unreachable" error.
- **Redirect hops** — httpx follows a redirect chain, so the base-URL check alone
  would not cover it. Redirects stay enabled for the LLM client (bar the Home
  Assistant provider, which is pinned to the Supervisor origin) and every hop is
  instead re-validated immediately before it is sent (`url_guard.llm_hop_hook`, an
  httpx request event hook): a hop may not leave a public base URL for any private or
  local address, may not land on loopback or the Home Assistant network unless the
  base URL is local of that same kind, chains are capped at five hops, and every
  credential-bearing header is dropped when a hop changes origin
  (`same_origin` / `strip_credentials`).
- **Userinfo** — userinfo in a stored base URL (`http://user@host/`) is not part of
  the address policy: the guard judges the host like any other, and
  credential-bearing headers are dropped from every hop that changes origin
  (`strip_credentials`).
- **IPv6** — IPv4-mapped IPv6 addresses (`::ffff:127.0.0.1`,
  `::ffff:169.254.169.254`) are unwrapped before the loopback / link-local / private
  checks run, so mapped forms are refused too.

These are the deliberate, enumerated gaps in the guard's policy; no further case
is intentionally left unfixed.

### The one variation to know

- **HomeHoard: instance-global** config (an `AppSetting` KV store), editable only
  by the founding-household owner — it drives shared outbound calls.
- **myMeal / Edibl: per-group** config — each household stores its own provider.
  myMeal uses a per-group override store (`settings_access`); Edibl uses UI
  overrides layered in `assistant._cfg()`. Chat + jobs are always per-group +
  `login_required`.

---

## 4. The agent tool loop (`services/ai/agent.py`)

```python
messages = history + [{"role":"user","content": user_message}]
for _ in range(max_iters):
    result = provider.chat(messages, system=SYSTEM, tools=TOOLS)
    if not result.tool_calls:
        return {"reply": result.content, "trace": trace}     # done
    messages.append({"role":"assistant","content": result.content or "(using tools)"})
    for call in result.tool_calls:
        sp = db.session.begin_nested()                        # SAVEPOINT per tool
        try:    output = execute_tool(gid, call.name, call.arguments); sp.commit()
        except: sp.rollback(); output = {"error": ...}        # feed the error back, never 500
        trace.append({...})
        messages.append({"role":"user","content": f"Result of {call.name}(...): {json(output)}"})
final = provider.chat(messages, system=SYSTEM)                # loop exhausted → force a plain answer
```

Design rules that make it robust and vendor-uniform:
- **Tool results are fed back as plain user-role text**, not each vendor's native
  tool-result block. One executor + one tool schema drive Ollama/OpenAI/Claude
  identically.
- **Only the final (no-tool) turn produces user-facing text.** Intermediate turns
  are tool-planning.
- **Transaction model:** tools only `flush()` (or run in a `begin_nested()`
  SAVEPOINT so one tool's failure can't poison the turn). **The request owns the
  single commit** — the endpoint commits once after the loop; a `ProviderError`
  rolls back so a failed turn leaves no phantom session.
- **`actions_from_trace(trace)`** extracts the data-changing tool calls for the UI
  to render "what was done" chips (and, where the result carries the ids, an undo).

The tool set is small and typed (`search_items`, `where_is`, `add_label_to_item`,
…). A cross-app integration (myMeal ↔ Edibl) appends extra tools only when the
sibling app is connected.

---

## 5. The chat endpoint (`api/chat.py`)

Non-streaming `POST /chat` (`login_required`, rate-limited):
1. Validate message (422 if empty); `get_provider()` (503 if unconfigured).
2. Load or create a group-scoped `ChatSession`; build `history` from its messages.
3. `run_chat(...)`; on `ProviderError` → `rollback()` + 502.
4. Append user + assistant `ChatMessage` (assistant stores `tool_trace`), bump
   `session.updated_at`, **one `commit()`**.
5. Return `{sessionId, reply, actions, message}`.

Cross-tenant safety: every session/message lookup filters by `current_group()`; a
foreign id is a 404, never a leak.

---

## 6. Streaming (`/chat/stream`, `run_chat_stream`)

Opt-in. Same tool loop, but the visible answer is streamed token-by-token.

### Transport
- **NDJSON over a normal `fetch` POST** (`application/x-ndjson`), one JSON object
  per line. **Not** Server-Sent Events / `EventSource` — auth is a bearer token in
  the `Authorization` header, which `EventSource` cannot set. The client reads
  `response.body.getReader()` (`api.streamPost`).
- Response headers: `Cache-Control: no-cache` and **`X-Accel-Buffering: no`** so
  Home Assistant ingress / nginx don't buffer the stream. Wrap the generator in
  `stream_with_context` so the request context + `db.session` stay alive.

### Event protocol (server → client, one per line)
- `{"type":"delta","text": "..."}` — append to the current assistant bubble
- `{"type":"tool","name": "..."}` — a tool is running (optional status)
- `{"type":"done", sessionId, reply, actions, message}` — terminal success
- `{"type":"error","error": "..."}` — terminal failure

`run_chat_stream` streams **every** model turn via `provider.chat_stream`; a turn
that also asks for tools has its (usually empty) preamble streamed, tools execute
under the same SAVEPOINTs, and the loop continues. `actions` derive from the full
trace, so they can only ship in the terminal `done` frame — after all tool rounds.

### The one bug worth pinning: writes must live inside the generator
Because the streamed generator runs after the view returns, **do every DB write —
creating the session, persisting messages, the commit — *inside* the generator**,
not in the view. Flushing a new `ChatSession` in the view and inserting its child
messages later from the generator throws a `FOREIGN KEY constraint failed`: the
session row isn't durably present when the child insert runs. Validate an existing
`sessionId` (404) and read its history in the view; **create** a new session inside
the generator. The single-commit / rollback-on-error model is otherwise identical
to the non-streaming path.

### Deployment caveat
The app runs `gunicorn -w 2` (sync workers; myMeal adds `--threads`). A streaming
turn holds one worker/thread for its whole duration, so N concurrent streams
saturate at the worker/thread count — fine at single-household concurrency, worth a
worker-class bump (`gthread`/`gevent`) if streaming becomes the primary path. Keep
turns bounded by `AI_TIMEOUT_SECONDS` and `max_iters`; incremental writes keep the
socket active so sync workers don't hit the request timeout mid-stream.

---

## 7. Stream vs. POST is a user choice

Two levels, so a household can set a default and any device can override:

```
effective_streaming = localStorage[<app>_chat_stream]   // per-browser override ('true'|'false')
                   ?? householdDefault                  // backend GET /settings/chat  (owner-set)
                   ?? false                              // default: classic POST
```

- **Per-browser override:** a toggle in the chat header writes localStorage.
  Appropriate because streaming reliability depends on the device / proxy / network.
- **Household default:** `GET /settings/chat` (any member) / `PUT` (owner), stored
  in the settings KV / per-group store. Set on the Settings/Tools page. **Defaults
  to classic POST** (no worker held open until someone opts in).

The frontend just picks the endpoint: streaming → `streamPost('/chat/stream', …)`
and live-append deltas; otherwise the existing `api.post('/chat', …)`.

---

## 8. AI usage ledger, cost estimates, and the daily budget

Every AI call — every chat turn and every background job — is metered into a
per-household ledger (`services/ai_usage.py`, table `ai_usage_daily`): one row
per **(household, day, purpose, provider, model)**, holding **per-day
aggregates** (calls, prompt/completion tokens). There are no per-call logs,
and `record()` never raises or breaks the call it measures (own session,
atomic upsert, swallow-and-log) — metering is diagnostic, never load-bearing.
Purposes cover every AI surface: `chat`, `chat-stream`, `enrich`, `categorize`,
`cluster`, `reprocess`, `extract`, `vision-extract`, `classify`,
`disambiguate`, `placement`, `describe-area`, `unit-reconcile`.

### `GET /assistant/usage`

`login_required`, scoped to `current_group()` — a household only ever sees its
own numbers. Query: `?days=1..365` (default 30; clamped, non-numeric falls
back to 30).

```json
{
  "days": [
    { "day": "2026-12-10", "calls": 3, "promptTokens": 230000,
      "completionTokens": 120000, "tokens": 350000, "costUsd": 0.1065,
      "byPurpose": {
        "chat":   { "calls": 2, "tokens": 300000, "costUsd": 0.09 },
        "enrich": { "calls": 1, "tokens": 50000,  "costUsd": 0.0165 } } }
  ],
  "budgetTokens": 500000,
  "prices": { "openai": { "in": 0.15, "out": 0.6 } }
}
```

Days are newest-first and zero-filled across the window, so the Data page's
usage panel derives its today/7d/30d cards from the array alone. `costUsd` is
`null` wherever nothing is priced — an unpriced setup sees tokens only, never
a fabricated $0 — and the response echoes the household's `budgetTokens` and
`prices` so the panel loads in one round trip.

`?format=csv` instead exports the same window as a flat CSV attachment
(`edibl-ai-usage.csv`, header `day,purpose,provider,model,tokens`): one row
per ledger key with usage, in the order the JSON emits (days newest first,
purposes sorted), no totals row. It is a reshape of the SAME read the JSON
serves, so the two formats cannot drift. The gate is unchanged —
`login_required`, your own household only.

### `DELETE /assistant/usage`

`instance_admin_required` — the whole-instance eraser, the same scope as the
backup.db download: it deletes EVERY `ai_usage_daily` row, every household,
and returns `{"ok": true, "deleted": <rows erased>}`. A later household's
owner gets 403, and so does a read-only key even from the instance admin's
own household. Irreversible; the only deletion besides the retention purge.

### Budget and prices live in household settings

Three fields ride the existing `PUT /assistant/settings` (owner) /
`GET /assistant/settings` (any member) flow, stored as `ai_budget` /
`ai_prices` / `ai_usage_keep_days` rows:

| Field | Shape | What it does |
|---|---|---|
| `dailyBudgetTokens` | whole tokens ≥ 0; empty/null/0 clears | When today's metered tokens **reach** it, `enqueue()` refuses every job kind (all four are LLM-driven) with `JobError("daily AI budget reached")` → HTTP 400. A pause, not a quota: the gate reads without locking, jobs already queued run to completion, and **chat is never paused** — it never goes through the job queue. |
| `tokenPrices` | `{provider: {"in": x, "out": y}}`, dollars per 1M prompt/completion tokens; empty/`{}` clears | Non-negative **numbers only** — a mistyped secret can't land in a table that's served back to the UI. A missing rate means *unknown*, never $0. |
| `aiUsageKeepDays` | whole days ≥ 0; blank/0 keeps forever; default 365 | How much ledger history `record()` keeps. Every metered call also runs one scoped `DELETE` of the household's rows older than the window, inside the same transaction as the day's upsert — no scheduler, and the only other deletion is the explicit, instance-admin-gated `DELETE /assistant/usage` erase. A row exactly `keep` days old is kept. The `metrics.record` token lines are already scrubbed and length-capped and age out with the log files; the usage table is the durable store retention covers. |

An omitted field leaves the stored value alone (the provider form saves often
and must not clobber usage settings); a rejected `aiUsageKeepDays` is a 422 and
saves nothing, provider fields in the same body included.
`DELETE /assistant/settings` clears only provider overrides — budget, prices,
and the retention setting survive the reset.

**Costs are estimates, not billing data** — `(tokens / 1M) × rate` from the
editable price table. Your provider's invoice is the source of truth.

---

## 9. Reuse checklist (adding this to a new app)

1. **Provider layer** — copy `services/ai/{base,registry,provider_config,url_guard,
   ollama,openai,claude}.py`. Decide instance-global vs per-group config and wire
   `get_provider()` / `provider_for_group()` accordingly.
2. **Config** — env vars `<APP>_AI_PROVIDER`, per-provider keys/models/base URLs,
   `<APP>_AI_TIMEOUT_SECONDS`; add a UI provider picker (provider select, base URL,
   model + live model probe, write-only key). SSRF-guard the base URL.
3. **Tool loop** — define a small neutral `TOOLS` schema + one `execute_tool`
   dispatcher over your domain; feed results back as text; tools flush, endpoint
   commits once; add `actions_from_trace`.
4. **Endpoints** — `POST /chat` (session + single commit) and, for streaming,
   `POST /chat/stream` (NDJSON, `stream_with_context`, `X-Accel-Buffering: no`,
   **all writes inside the generator**) + `GET/PUT /settings/chat`.
5. **Frontend** — a chat view; `api.streamPost` (fetch + ReadableStream, keep the
   auth header); the per-browser toggle + household-default precedence above.
6. **Tests** — a fake provider (a turn that returns a tool call, then an answer)
   exercises the real loop; a fake **streaming** provider (deltas + final) exercises
   `/chat/stream`; assert the terminal `done`, persistence, auth (401), and no
   secret leakage anywhere the report/telemetry surfaces touch.

Never send secrets to the wrong endpoint (namespace per provider), never let a
tool failure 500 the turn (feed it back), and never trust a user base URL (SSRF
guard). Those three are where the bodies are buried.
