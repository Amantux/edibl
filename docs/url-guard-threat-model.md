# ADR-0007: Threat model — the URL guard (SSRF) for user-influenced outbound URLs

**Status:** accepted, **amended 2026-12-25 (PRs #122, #126) — see "Revision 1" directly below, which supersedes the original text wherever they disagree** · **Date:** 2026-11-27 · **Type:** threat-model ADR (the original 2026-11-27 text was documentation-only)

## Revision 1 — 2026-12-25 (#122, #126)

> **Marked change.** Everything in this section is new. The original sections below are kept
> as written for the record; passages they contain that this revision overturns are flagged
> inline with **[Superseded by Revision 1]**.

### The assumption that failed

The original model rests on **"owner == operator"**: whoever can set an outbound URL is the
person who runs the server, so the "real attacker" column reads *the owner via env/options*.
That is false on an instance with **open registration**. Every registrant gets their own
household and is its owner, and household owners can set the per-household UI overrides
(`llm_*`, `mymeal_*`). An adversarial review (Dec 2026) turned this into three working PoCs:

- the Home Assistant provider sent `SUPERVISOR_TOKEN` to any owner-chosen base URL
  (`http://supervisor/host/reboot?`, `https://attacker.example`, …);
- a self-registered owner pointed the myMeal URL at a LAN device and read its JSON back
  through `/cook/suggestions`;
- `POST /integrations/mymeal/test` echoed the target URL and exact status (a port oracle).

So the model now has **two controllers**: the **operator** (env / add-on options; trusted to
configure the server) and a **household owner** (UI overrides; *not* trusted with the
operator's network position or credentials). Policies are now decided by **where the URL in
effect came from**, not only by what it is.

### Rules as built

1. **Supervisor-token rule.** `SUPERVISOR_TOKEN` is attached **only** when the effective
   base URL is exactly the built-in `http://supervisor/core` (`url_guard.HA_CORE_URL`;
   `is_ha_core_url`: no port, userinfo, query or fragment, path `/core[/…]`). The
   `homeassistant` provider ignores any stored, env or per-run base URL at use, and a custom
   one is refused at save (422). The guard trusts that exact URL over plain HTTP only when
   `SUPERVISOR_TOKEN` is set; there is **no** address-range allowance for the LLM guard.
   Dot segments are refused in it, and this provider follows no redirects.
   **Operator-credential rule.** The same holds for `EDIBL_LLM_API_KEY` and
   `EDIBL_MYMEAL_TOKEN`: an operator credential goes only to the URL the operator
   configured (for the LLM, the configured provider's default when no URL is set). A UI or
   per-request URL gets only a UI-saved or per-request credential
   (`assistant._finish_cfg`, `integrations._mymeal_conn`).
2. **No query/fragment in a base URL.** The app appends a path to the LLM base URL, the
   connected-app URL and the MCP API base; a `?`/`#` would swallow it, so both are refused at
   save and at use. A redirect *target* may carry a query string.
3. **Provenance rule (connected-app URL).** `integrations._mymeal_conn()` reports whether the
   URL in effect is a household UI override or operator-set (env). Plain HTTP is allowed to
   loopback; as an add-on, to the Supervisor's add-on container range `172.30.33.0/24`
   (`supervisor/const.py:70-72` @ `2fe5dc97`; the gateway/Supervisor/DNS addresses in
   `172.30.32.x`, `docker/network.py:183-210`, are excluded) plus `fd0c:ac1e:2100::/48` only
   beside such a v4; and to any other RFC1918 / `fc00::/7` address **only when operator-set**.
   Public plain HTTP is refused. HTTPS is allowed except to the never-allowed addresses.
   HomeHoard (env only) and the discovery probe (Supervisor-listed names, no token) are
   operator-level. Sibling errors return the status class at most.
4. **Never-allowed addresses (all contexts, any scheme, any opt-in):** link-local,
   unspecified, multicast, reserved (loopback excluded from the reserved test). Every
   resolved address is judged; one refused address refuses the URL.
5. **Per-context table** (`url_guard.validate_url`): `llm` (loopback; HA core URL as an
   add-on; private networks + `100.64/10` with `LLM_ALLOW_INSECURE_LAN`), `sibling` (rule 3),
   `provisioner` / `barcode` (loopback or a private network), `mcp` (loopback, a private
   network or `100.64/10`). "Private network" means RFC1918 **or** `fc00::/7` everywhere.
6. **Redirect rule (LLM client).** The initial request gets the base URL's own verdict;
   every hop is re-checked against the base URL's policy and
   credentials are stripped on any origin change (scheme, host or port); at most 5 hops. On
   top: if the base URL has **any** global address, a hop to a different host must resolve
   only to global addresses; and a hop may never land on loopback or the Home Assistant
   network (`172.30.32.0/23`, `fd0c:ac1e:2100::/48`) unless the base itself resolves only to
   that same kind of address. The sibling client never follows redirects; the Postgres
   provisioner uses an opener that refuses every 3xx (urllib's default re-sent the token).
7. **Errors.** A refusal is `GuardRejected` (code `ssrf_blocked`) with a curated reason; a
   connect failure to an allowed LLM endpoint is `EndpointUnreachable` (`connect_failed`),
   never labelled a refusal. AI jobs translate a refusal, up front or mid-job, to `JobError`
   carrying the reason.
   The LAN opt-in is suggested only when enabling it would change the verdict.

### Still not shipped

- **Pinned-address connections are shipped for LLM egress** (D1 below): the connection dials an
  address resolved once, so re-binding the name between the guard's check and the connect cannot
  move that leg. **DNS rebinding of the guard's own per-hop checks remains an accepted residual**,
  and any egress path that does not go through the pinned transport is not covered.
- A household owner on an add-on install can still reach **any** add-on in
  `172.30.33.0/24` over plain HTTP with the sibling token (narrowing it to the discovered
  myMeal needs discovery state at use time).
- The discovery debug endpoint reports `selfHostname` and per-candidate status.

## Context

Edibl's server holds bearer credentials for an LLM provider and for companion apps (myMeal,
HomeHoard) and makes outbound HTTP calls to the endpoint each credential belongs to. Those
endpoints are *operator- or household-configured*, and the configuration reaches the code
through more than one surface that do not all pass through the same validation:

- Env / Home Assistant add-on options — `EDIBL_LLM_PROVIDER`, `EDIBL_LLM_BASE_URL`,
  `EDIBL_LLM_API_KEY`, `EDIBL_LLM_MODEL`, `EDIBL_LLM_AGENT_ID`, `EDIBL_MYMEAL_URL`,
  `EDIBL_MYMEAL_TOKEN`, `EDIBL_HOMEHOARD_URL`, `EDIBL_HOMEHOARD_TOKEN`, `EDIBL_BARCODE_DB_URL`,
  `EDIBL_BARCODE_DB_KEY`, … (read in `backend/app/config.py`;
  add-on options mirrored in `addon/config.yaml` as `llm_*` / `barcode_*`).
- Per-household UI overrides — `llm_*` / `mymeal_*` keys in the settings store
  (`backend/app/services/settings.py`: `LLM_KEYS`, `MYMEAL_KEYS`).

The save-time guards (`PUT /api/v1/assistant/settings`, `PUT /api/v1/assistant/job-settings`,
`POST /api/v1/assistant/models`, `PUT /api/v1/integrations/mymeal`) all call
`url_guard.llm_url_ok`, but the env/add-on-options layer never passes through those endpoints,
so a value set via env or add-on options reaches the outbound client unchecked unless the guard
also runs **at the point of use**.

The threat modelled here is **server-side request forgery (SSRF)**: the server must not be able
to be pointed at an internal / unauthorised target — most importantly the cloud metadata endpoint
`169.254.169.254` / `fe80::` — while still being able to reach endpoints the owner legitimately
configured (a self-hosted Ollama on loopback/LAN, a companion add-on on the private LAN).

The same boundary is where the **pinned-IP egress** design decision is recorded: the outbound
client resolves the configured host and connects to the resolved address, so the TCP leg is
pinned, and the TLS leg must still prove which host it is talking to.

## Decision

This ADR records the threat model for **every outbound callsite that takes a user-influenced
URL**, plus the accepted residuals and the accepted env/options bypass. It is deliberately
documentation-only: no guard code changed, no hardening added, idea 18 not implemented.

### C1 — LLM base URL (assistant): chat / stream / tool-loop / completion / vision / model probe

| Field | Value |
|---|---|
| Callsite | `backend/app/services/assistant.py` — `_cfg()` (chat), `job_cfg()` (background tasks) and `_resolve_llm_cfg()` (model list, test button) all take the base URL and household key from `services/ai_connections.resolve(area, provider)`: the area's saved connection > chat's connection for that provider > app config `LLM_BASE_URL` (only for `LLM_PROVIDER`, or any provider when that is blank) > the vendor default. The outbound calls are `_loop_openai_style`, `_stream_openai_style`, `_loop_anthropic`, `_relay_homeassistant` → `_complete`, `_complete_vision`, and `_fetch_models`. |
| Guard | `backend/app/services/url_guard.llm_url_ok` via `services/assistant._assert_base_url_ok(cfg)` (raises `ValueError("refusing to reach that base URL: …")`), invoked from `run_chat`, `run_chat_stream`, `_complete`, `_complete_vision`; `job_cfg(...)` validates a per-run `baseUrl`; `_fetch_models` validates before constructing the httpx client. |
| Credentials | A household key is sent only to the server (scheme, host, port) recorded when it was saved; a blank URL is recorded as the default server in effect then. Any other URL gets no household key, and Settings and the 401/403 error name the server it is for. An older key whose server is unknown is not sent until the owner confirms it. A key or confirmation sent without a base URL is refused (422) unless the server in effect is the vendor's default: the page it came from may be out of date. With a blank base URL the page also sends the default it showed (`defaultUrl`), and the key is refused if that has changed. The operator's `LLM_API_KEY` goes only to the operator's own base URL; Home Assistant gets only the Supervisor token (or the operator's key configured for it). |
| Controller (owner via env / options / settings) | Provider/base URL via env (`EDIBL_LLM_*`) / add-on options (`llm_*`) / per-household saved connections (`ai_connection_<area>_<provider>`) > env > built-in defaults (`ollama → http://localhost:11434`, `openai → https://api.openai.com/v1`, `anthropic → https://api.anthropic.com`, `homeassistant → http://supervisor/core`). |
| Real attacker | The owner / operator through the env/add-on-options path (which bypasses save-time checks); **not** an untrusted third party. **[Superseded by Revision 1]** — with open registration a household owner is not the operator. |
| Residual risks (accepted) | (1) only link-local is blocked — loopback + private LAN are allowed, deliberately; (2) no DNS-rebinding hardening → **accepted residual** (documented in `llm_url_ok`); (3) blank base URL → allowed, falls back to the configured default; (4) unresolvable host → allowed, the real request fails later. |
| Accepted env/options bypass | The guard runs at the **point of use**, not only at save time; the save-time layers live in `backend/app/api/assistant.py` (`PUT /assistant/settings`, `PUT /assistant/job-settings`, `POST /assistant/models`). |

### C2 — Sibling myMeal URL (`integrations._url_blocked`)

| Field | Value |
|---|---|
| Callsite | `backend/app/services/integrations.py` — `_url_blocked(base_url)` delegates to `llm_url_ok(base_url or "")`; `_get` / `_write` refuse before building a token-bearing httpx client. |
| Controller (owner via env / options / settings) | UI override `mymeal_url` (per household) > env `EDIBL_MYMEAL_URL`; token via `EDIBL_MYMEAL_TOKEN`. |
| Real attacker | The owner through the env/add-on-options path that bypasses the save-time check (`PUT /api/v1/integrations/mymeal` does validate at save, but env/add-on options never pass through it). |
| Residual risks (accepted) | (1) private LAN is allowed **deliberately** — a sibling add-on legitimately runs on the private LAN; (2) link-local is blocked. **[Superseded by Revision 1]** — private plain HTTP only when operator-set; from the UI only loopback and the add-on range. |
| Accepted env/options bypass | The guard runs at the **point of use** (before the bearer token is attached). |

### C3 — Sibling HomeHoard URL

| Field | Value |
|---|---|
| Callsite | `backend/app/services/integrations.py` — `homehoard_get` → `_get` → `_url_blocked` (same policy). |
| Controller (owner via env / options / settings) | Env / add-on options only: `EDIBL_HOMEHOARD_URL`, `EDIBL_HOMEHOARD_TOKEN`. |
| Real attacker | The owner via the env/add-on-options path. |
| Residual risks (accepted) | Same as C2 (private LAN allowed deliberately; link-local blocked). |
| Accepted env/options bypass | Guard at the point of use via `_get` / `_write`. |

### C4 — Barcode product-database URL (no guard yet) **[Superseded by Revision 1 — now guarded, context `barcode`]**

| Field | Value |
|---|---|
| Callsite | `backend/app/services/barcode.py` — `_from_product_db` → `httpx.get(BARCODE_DB_URL, params={"upc": code})` with `BARCODE_DB_URL` from config (`EDIBL_BARCODE_DB_URL`, default `https://api.upcitemdb.com/prod/trial/lookup`) and `BARCODE_DB_KEY`. |
| Controller (owner via env / options / settings) | Operator via env / add-on options (`EDIBL_BARCODE_DB_URL`, `EDIBL_BARCODE_DB_KEY`). |
| Real attacker | The owner via the env/add-on-options path. |
| Residual risks (accepted) | No SSRF guard exists on this callsite today; the default endpoint is public and the lookup is best-effort and off by default. |
| Accepted env/options bypass | n/a today — no guard to bypass; tracked by this threat model. |

### C5–C8 — Remaining outbound callsites (not user-influenced-URL, or internal)

| Callsite | URL source | Notes |
|---|---|---|
| Web search (`services/enrich.py`) | Fixed `https://ollama.com/api/web_search` + `EDIBL_OLLAMA_SEARCH_KEY | No user-influenced URL; out of the guard's threat model. |
| HA notification push (`services/ha.py`) | Fixed internal `http://supervisor` | Internal hop; not user-influenced. |
| MCP server → own REST API (`backend/edibl_mcp.py`) | `EDIBL_MCP_API` (internal) | Internal service-to-service hop; not an external SSRF target. **[Superseded by Revision 1 — now guarded at start-up, context `mcp`]** |
| HA custom integration → Edibl (`custom_components/edibl`) | User-configured host (`CONF_HOST`, default `http://homeassistant.local:7746`) via aiohttp | Outbound from Home Assistant; from Edibl's threat-model perspective it is inbound. Adjacent only. |
| e2e / add-on Supervisor registration | Fixed / internal (`http://supervisor`) | Test/ops tooling; not user-influenced. |

### Accepted summary per callsite

- **LLM base URL (C1):** controller = owner (env / options / UI) · real attacker = owner via env/options bypass of save-time checks · accepted residual risks = link-local-only block, DNS-rebinding accepted residual, blank-URL fallback, unresolvable-host pass-through · accepted bypass = guard at point of use.
- **Sibling myMeal URL (C2):** controller = owner (UI override / env) · real attacker = owner via env/options bypass · accepted residual risks = private-LAN deliberate allowance, link-local blocked · accepted bypass = guard at point of use (before bearer attach).
- **Sibling HomeHoard URL (C3):** same shape as C2 through `_get` / `_write`.
- **Barcode DB URL (C4):** controller = operator (env / options) · real attacker = owner via env · accepted residual = no guard yet; accepted bypass = n/a (no guard).

### D1 — Outbound egress: pinned address, TLS verified against the original hostname

The outbound client for a validated base URL is the pinned transport
(`backend/app/services/pinned_transport.py`): `pin_base_url` resolves the configured host and
returns `(pinned_url, original_host)` — the scheme + resolved address + port, and the configured
hostname — and the pinned transport's TLS layer uses that original host as the TLS servername / SNI
and as the expected hostname for the certificate-chain check.

**TLS verification happens against the original URL's hostname at connect time, never against the
pinned IP.** The pinned IP is the address that is dialed; the original URL hostname is the identity
that is verified. The requirement is **explicit, not implied**, and it holds for every outbound call
routed through the pinned transport:

- a certificate-chain mismatch against the original hostname **refuses the connection**
  (**fail closed**);
- an unresolvable / malformed host raises at connect time (**fail closed**) rather than silently
  permitting the connection.

### D2 — The guard's verdict is not an authorization

`backend/app/services/url_guard.py::llm_url_ok` keeps a fail-open posture on an unresolvable host:
it returns `(True, None)` so the real request can surface a clean error rather than a 500. That is a
guard-time decision and is **not** an authorization of the outbound connection. The connect-time
pinned transport is the **sole point of enforcement** and fails closed there, so a guard-time
`(True, None)` on an unresolvable host never authorizes a pinned connection.

## Idea 18 reconciliation — private/loopback blocking

**Question:** is idea 18 (blocking private/loopback ranges in addition to link-local) in scope
for the LLM path?

**Answer recorded here:** the current accepted policy of `llm_url_ok` is to block **link-local
only** and to allow **loopback + private LAN**, and that policy is mirrored by the sibling path
(`integrations._url_blocked`) because a sibling add-on legitimately runs on the private LAN.

- For the LLM path: `llm_url_ok` only blocks link-local; private/loopback is allowed (and
  deliberately so — a self-hosted Ollama is the common, legitimate case).
- Idea 18 would make the LLM path **stricter than the sibling path it mirrors**. The recorded
  decision is therefore: **not a uniform strengthening** — the two paths keep their mirrored
  policy unless a per-callsite decision says otherwise. If idea 18 is ever acted on, it is scoped
  per-callsite rather than applied uniformly across the LLM and sibling callsites.

## Accepted residuals

1. **DNS rebinding** — the guard resolves the host at check time; a name re-bound between the check
   and the request is not re-validated. Accepted residual.
2. **Redirect following** — accepted residual for the outbound posture; no post-redirect re-validation
   is performed by the pinned transport.
3. **IPv6 / IPv4-mapped address handling** — accepted residual (documented in the guard).

## Kill criterion

**[Revision 1]** The premise below was *not* confirmed (see "The assumption that failed"); redirect
handling was therefore shipped. Pinned-address connections still are not.

If the threat model is confirmed as **“owner configures their own endpoint”**, further hardening
(redirect handling, DNS-rebinding resistance, pinned-address connections) is **gated on evidence
of a real attack** and is **not shipped by default**. The accepted residuals above stand until
that evidence exists.

## Consequences

- Accepted residuals: DNS rebinding for `llm_url_ok` (accepted residual), blank-URL fallback to
  the configured default, unresolvable-host pass-through, deliberate private-LAN allowance, and
  the unguarded barcode-DB callsite (C4) remain as recorded.
- Accepted env/options bypass: the guard runs at the point of use, not only at save time.
- No guard code changed, no hardening added, idea 18 not implemented — as required by this ADR.
- **+** A pinned-IP connection still proves which host it is talking to: the certificate chain is
  checked against the original hostname, never the bare pinned IP, and a mismatch refuses the
  connection.
- **+** An unresolvable host fails closed at connect time rather than being authorized by the
  guard.
- **−** The pinned transport resolves the host itself at connect time; the guard's resolution is
  not shared with the dial path.

## References

- `backend/app/services/pinned_transport.py`
- `backend/app/services/url_guard.py`
- `backend/app/services/assistant.py`
- `backend/app/services/integrations.py`
- `backend/tests/test_pinned_tls.py`
- `backend/tests/test_url_guard.py`
- `docs/adr/0001-url-guard-risk-acceptance.md`
