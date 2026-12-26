# Inbound Trust-Boundary Inventory — Edibl

Date: 2026-11-22 · Task: `t_e6487368` (inventory phase of the trust-boundary plan)

Scope of this pass: **inventory the actual inbound surfaces, trace the guards,
and map existing tests — before writing new tests or docs.** No code changes in
this pass.

## Inbound surfaces and their guards

### 1. Browser / Home Assistant ingress identity header trust

- Guard: `backend/app/auth.py` — `_INGRESS_SOURCE = "172.30.32.2"` (the exact
  Supervisor peer), `_raw_peer()` (reads the un-proxied TCP peer via
  werkzeug's `proxy_fix.orig`), `_request_from_ingress()`, `_ingress_user()`
  (reads `X-Remote-User-Id` + display name). Fail-closed: an unrecognised peer
  falls through to the shared local user / unauthenticated.
- Existing tests: `backend/tests/test_ingress_auth.py` (forged header from a
  non-ingress peer ignored, XFF spoof rejected, member/owner scoping, shared
  household, attribution), `backend/tests/test_integration_auth.py`
  (ingress honoured when auth enabled; forged from LAN → 401; XFF spoof → 401),
  `backend/tests/test_frame_headers.py` (frame headers keyed on ingress peer,
  not auth mode), `backend/tests/test_ha.py` (HA endpoint requires auth).
- Coverage status: **strong**, with one adjacency gap (below).

### 2. Bearer API key / JWT authentication

- Guard: `backend/app/auth.py` — `load_current_user` (Bearer →
  `_user_from_api_token` with the `mcp`/`debug` scope gate; JWT → user), the
  ingress fallback, and the `DISABLE_AUTH` open fallback.
- Write-class enforcement: `_read_only_write_blocked()` is applied in
  `login_required`, `owner_required`, and `instance_admin_or_403`.
- Existing tests: `backend/tests/test_key_access.py`, `backend/tests/test_access_keys.py`,
  `backend/tests/test_integration_auth.py`, `backend/tests/test_mcp_auth.py`,
  `backend/tests/test_security.py` (instance-admin), `backend/tests/test_ha.py`.
- Coverage status: **well covered** for scope/read-only/invalid-token behaviour.

### 3. MCP server authentication

- Guard: `backend/edibl_mcp.py` — `_key_ok`, `_mcp_key_exists`,
  `_usable_mcp_key_exists`, `_expose_external`, `_should_refuse_to_serve`,
  `_auth_required`, `_key_scope`, the `READ_TOOLS` allowlist and the ASGI `_guard`
  (which had to be method-agnostic because Starlette's Mount matches on path only).
- Existing tests: `backend/tests/test_mcp_auth.py`, `backend/tests/test_key_access.py`
  (MCP guard), `backend/tests/test_mcp_tools.py`.
- Coverage status: **well covered** (fail-closed on DB error, open/hardened modes,
  server token, expose-external refusal, read-only key write block, method bypass,
  JSON-RPC batching).

### 4. Flask rate limits (inbound DoS surface)

- Guard wiring: `backend/app/extensions.py` (`Limiter`, `default_limits=[]`),
  `backend/app/__init__.py` (`limiter.init_app`, 429 handler →
  `{"error": "too many requests, slow down"}`), plus decorators:
  - `assistant`: list_models 30/min, chat 30/min, chat_stream 30/min, undo 60/min
  - `products`: by_barcode 60/min, describe_product 20/min, backfill_families 6/hour
  - `stock`: resolve_stock 60/min, consume_by_product 60/min
  - `users`: register 5/min, login 10/min
- Config: `EDIBL_RATELIMIT_ENABLED` (default `true`; disabled automatically under
  tests).
- Existing tests: **none** — no backend test module references the limiter, a 429
  response, or rate limiting.

### 5. SSRF / outbound URL guards

- Guard: `backend/app/services/url_guard.py` (`llm_url_ok` — resolves DNS and
  blocks link-local incl. IPv4-mapped v6, allows loopback/LAN), used by the
  assistant save/use paths and `backend/app/services/integrations.py::_url_blocked`
  for the sibling (myMeal / HomeHoard) URLs.
- Existing tests: `backend/tests/test_security_hardening.py`, `backend/tests/test_security.py`
  (LLM base URL incl. IPv4-mapped/ftp/decimal-encoded/malformed → refused, LAN OK),
  `backend/tests/test_chat_ssrf.py` (chat/complete point-of-use), `backend/tests/test_mymeal_ssrf.py`
  (myMeal `_get`/`_write` blocked before any token-bearing client is built, LAN OK).
- Coverage status: LLM + myMeal boundaries covered; HomeHoard boundary untested.

### 6. Miscellaneous inbound hardening

- X-Request-Id (bounded + charset-checked, echoed on responses) — covered in
  `backend/tests/test_logging.py`.
- Unhandled-exception handler returns a curated 500 body (no driver text) — covered
  via `backend/tests/test_logging.py`.
- SPA path-join safety, instance-admin gates, reserved HA e-mails — covered in
  `backend/tests/test_security*.py`, `backend/tests/test_ingress_auth.py`.

## Findings: boundaries lacking a failing-when-violated test

1. **Flask rate limits — no coverage at all.** All decorated endpoints
   (auth login/register, assistant chat paths, stock resolution/consume, product
   scan/describe/backfill) currently lack red tests. Highest-priority gap for the
   follow-on "add failing boundary tests" task.

2. **Ingress exact-peer boundary adjacency.** The guard trusts only the exact
   Supervisor address (`172.30.32.2`); tests cover forged headers from an
   obviously-untrusted peer and XFF spoofing, but not that an adjacent in-subnet
   peer (e.g. the SNAT gateway `172.30.32.1`) is rejected.

3. **myMeal save-time REST guard.** The point-of-use SSRF guard is covered
   (`test_mymeal_ssrf.py`), but the REST save-time rejection
   (`PUT /api/v1/integrations/mymeal` → 422 on a blocked URL) has no test.

4. **HomeHoard outbound URL guard.** The sibling URL guard is shared, but no test
   exercises the HomeHoard path.

## Baseline verification

- Command (backend deps live in `/work/edibl/pydeps`):
  `cd /work/edibl/ideas/11/repo/backend && PYTHONPATH=/work/edibl/pydeps python -m pytest -q`
- Result: **938 passed, 3 skipped, 0 failed** in 401.57s — baseline green.
