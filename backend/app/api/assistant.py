"""Chat assistant endpoints — a conversational surface over the same inventory
actions the MCP server exposes, available from a widget on every screen."""
import csv
import io
import json

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from ..auth import (current_group, instance_admin_required, login_required,
                    owner_required)
from ..extensions import db, limiter
from ..services import ai_usage, assistant
from ..services.ai_connections import AREAS, NotSaved, ServerNotNamed, default_moved
from ..services.settings import (
    get_ai_budget,
    get_ai_prices,
    get_auto_chore,
    get_auto_chore_last,
    get_chat_stream,
    get_job_settings,
    saving_provider,
    set_ai_usage_keep_days,
    set_auto_chore,
    set_chat_stream,
    set_job_settings,
)

# The guard now lives in services/ so the point of USE (_fetch_models) shares the
# one implementation with this save path — a base URL from env/add-on options
# never passes through here, so validating only on save left it unchecked.
from ..services.url_guard import HA_CORE_URL, GuardRejected
from ..services.url_guard import llm_url_ok as _llm_url_ok

bp = Blueprint("assistant", __name__)

_HA_BASE_URL_ERROR = ("The Home Assistant provider always uses the built-in "
                      "Supervisor address; leave Base URL blank.")


def _base_url_error(area, provider, base_url):
    """Why a base URL cannot be saved for ``provider``, or None. It is refused here
    as well as at the point of use, so the mistake is visible while the user is
    looking at the field. Home Assistant takes none but the built-in one: a custom
    one would receive the Supervisor token."""
    base_url = (base_url or "").strip()
    if (saving_provider(current_group().id, area, provider) == "homeassistant"
            and base_url and base_url.rstrip("/") != HA_CORE_URL):
        return _HA_BASE_URL_ERROR
    return _llm_url_ok(base_url, allow_insecure_lan=current_app.config.get(
        "LLM_ALLOW_INSECURE_LAN", False))[1]


def _default_url_error(area, provider, data):
    """Why a key or confirmation with a blank base URL cannot be used, or None: the
    page sends the default it showed as ``defaultUrl``, and that has changed since."""
    if (data.get("defaultUrl") and (data.get("apiKey") or data.get("confirmKey"))
            and not str(data.get("baseUrl") or "").strip()
            and default_moved(saving_provider(current_group().id, area, provider),
                              str(data["defaultUrl"]))):
        return ServerNotNamed.message
    return None


@bp.get("/assistant/config")
@login_required
def config():
    """What the chat widget needs: whether an LLM is wired up, and which, plus the
    household's streaming default (set on the Settings page)."""
    cfg = assistant.config_public()
    cfg["stream"] = get_chat_stream(current_group().id)
    return jsonify(cfg)


@bp.put("/assistant/chat-settings")
@owner_required
def put_chat_settings():
    """Set the household default for streaming chat replies (owner only)."""
    stream = bool((request.get_json(force=True) or {}).get("stream"))
    set_chat_stream(current_group().id, stream)
    return jsonify({"stream": stream})


def _job_settings_view():
    """What each area has saved, with a warning if the model it names is shut down.
    Plus the household's daily-chore toggle (``autoChore``; ``lastRun`` is the
    read-only timestamp of its last enqueue, null when never)."""
    gid = current_group().id
    view = get_job_settings(gid)
    for area in ("enrich", "organize"):
        try:
            notice = (assistant.shutdown_notice(assistant.job_cfg(gid, area))
                      if view[area]["model"] or view[area]["provider"] else None)
        except GuardRejected:       # its server is refused; the job itself says so
            notice = None
        view[area]["modelNotice"] = notice
    view["autoChore"] = {"enabled": get_auto_chore(gid),
                         "lastRun": get_auto_chore_last(gid) or None}
    return view


@bp.get("/assistant/job-settings")
@login_required
def get_job_settings_endpoint():
    """The async-job AI preference: a provider+model default for background work,
    separate from chat. `enrich` = product descriptions; `organize` = categorize +
    cluster. Blank provider = same as chat."""
    return jsonify(_job_settings_view())


@bp.put("/assistant/job-settings")
@owner_required
def put_job_settings_endpoint():
    """Set the async-job AI preference (owner only). Body:
    {enrich:{provider,model,baseUrl,defaultUrl?,apiKey?,clearApiKey?,confirmKey?},
    organize:{...}, autoChore:{enabled}}. defaultUrl: see _default_url_error.
    An omitted field is left alone; blank provider = same as chat. The key is never
    returned, only `apiKeySet` and what `connections` says about it. `autoChore`
    toggles the daily unattended chore run; its `lastRun` is read-only."""
    data = request.get_json(force=True) or {}
    chore = data.get("autoChore")
    if chore is not None and (not isinstance(chore, dict)
                              or not isinstance(chore.get("enabled"), bool)):
        return jsonify({"error": "autoChore.enabled must be a boolean"}), 422
    for area in ("enrich", "organize"):
        blk = data.get(area)
        if not isinstance(blk, dict):
            continue
        if blk.get("provider") and str(blk["provider"]) not in assistant.PROVIDER_CHOICES:
            return jsonify({"error": f"unknown provider {blk['provider']!r}"}), 422
        err = (_base_url_error(area, blk.get("provider"), str(blk.get("baseUrl") or ""))
               or _default_url_error(area, blk.get("provider"), blk))
        if err:
            return jsonify({"error": f"{area}: {err}"}), 422
    try:
        set_job_settings(current_group().id, enrich=data.get("enrich"),
                         organize=data.get("organize"))
    except NotSaved as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), 422
    if chore is not None:
        set_auto_chore(current_group().id, chore["enabled"])
    return jsonify(_job_settings_view())


@bp.get("/assistant/settings")
@login_required
def get_settings():
    """Editable provider settings for the UI (never returns the API key)."""
    return jsonify(assistant.settings_public())


@bp.put("/assistant/settings")
@owner_required
def put_settings():
    """Persist the chat provider from the UI (overrides the add-on/env default).
    Body: { provider, baseUrl, defaultUrl?, model, apiKey?, confirmKey?,
    dailyBudgetTokens?, tokenPrices?, aiUsageKeepDays? }.
    A blank/omitted apiKey is left unchanged; blank provider/baseUrl/model fall
    back to the add-on default. baseUrl and apiKey are saved for the provider sent
    (else the current one); confirmKey accepts an earlier version's key for them.
    dailyBudgetTokens: whole tokens >= 0 (empty or 0 clears the budget). tokenPrices: {provider: {in, out}} in $/1M tokens —
    numbers only, so a mistyped secret can never be stored in (or served back
    from) this table; empty clears it. A missing rate means unknown, never $0.
    aiUsageKeepDays: whole days >= 0 the usage ledger keeps (blank/0 keeps
    forever; the default is 365) — record() purges with it, no scheduler. An
    omitted field leaves the stored value alone. A rejected aiUsageKeepDays is
    a 422 and saves nothing, provider fields included."""
    data = request.get_json(force=True) or {}
    provider = data.get("provider")
    if provider is not None and str(provider) not in assistant.PROVIDER_CHOICES:
        return jsonify({"error": "unknown provider"}), 422
    kwargs = {}
    if "provider" in data:
        kwargs["provider"] = str(data["provider"] or "")
    if "baseUrl" in data:
        err = _base_url_error("chat", provider, str(data["baseUrl"] or ""))
        if err:
            return jsonify({"error": err}), 422
        kwargs["base_url"] = str(data["baseUrl"] or "")
    err = _default_url_error("chat", provider, data)
    if err:
        return jsonify({"error": err}), 422
    if "model" in data:
        kwargs["model"] = str(data["model"] or "")
    if "agentId" in data:
        kwargs["agent_id"] = str(data["agentId"] or "")
    # Only update the key when a non-empty value is supplied (don't clobber it).
    if data.get("apiKey"):
        kwargs["api_key"] = str(data["apiKey"])
    kwargs["confirm_key"] = bool(data.get("confirmKey"))
    if "dailyBudgetTokens" in data:
        raw = data["dailyBudgetTokens"]
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            kwargs["daily_budget_tokens"] = None            # empty/null clears
        else:
            try:
                n = int(raw)
                bad = (isinstance(raw, bool) or n < 0
                       or (isinstance(raw, float) and not raw.is_integer()))
            except (TypeError, ValueError):
                bad = True
            if bad:
                return jsonify({"error": "dailyBudgetTokens must be a whole number >= 0"}), 422
            kwargs["daily_budget_tokens"] = n or None       # 0 clears too
    if "tokenPrices" in data:
        raw = data["tokenPrices"]
        if raw is None or raw == "" or raw == {}:
            kwargs["token_prices"] = {}                     # empty clears
        elif not isinstance(raw, dict):
            return jsonify({"error": "tokenPrices must be an object"}), 422
        else:
            prices = {}
            for prov, block in raw.items():
                if not isinstance(block, dict):
                    return jsonify({"error": f"tokenPrices[{prov!r}] must be an object"}), 422
                entry = {}
                for side in ("in", "out"):
                    v = block.get(side)
                    if v is None:
                        continue                            # missing rate = unknown
                    # Numbers only: a string here could be an API key typed into
                    # the wrong field, and this table is served back to the UI.
                    if (isinstance(v, bool) or not isinstance(v, (int, float))
                            or v < 0):
                        return jsonify({"error": f"tokenPrices[{prov!r}].{side} "
                                                 "must be a non-negative number"}), 422
                    entry[side] = v
                prices[prov] = entry
            kwargs["token_prices"] = prices
    if "aiUsageKeepDays" in data:
        # Saved BEFORE save_settings so a rejected value (ValueError -> 422)
        # leaves the provider fields in the same body unsaved too.
        try:
            set_ai_usage_keep_days(current_group().id, data["aiUsageKeepDays"])
        except ValueError:
            return jsonify({"error": "aiUsageKeepDays must be a whole number "
                                     ">= 0 (blank or 0 keeps forever)"}), 422
    try:
        return jsonify(assistant.save_settings(current_group().id, **kwargs))
    except NotSaved as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), 422


@bp.delete("/assistant/settings")
@owner_required
def reset_settings():
    """Clear the UI overrides so the assistant falls back to the add-on/env
    default (the 'Reset to add-on default' action)."""
    return jsonify(assistant.reset_settings(current_group().id))


@bp.post("/assistant/models")
@owner_required
@limiter.limit("30/minute")
def list_models():
    """List models available on the (optionally overridden) provider — the UI polls
    this to populate the model picker. Body: { provider?, baseUrl?, apiKey?, area? };
    area is the background-task area asking, and an omitted baseUrl is the saved one."""
    data = request.get_json(silent=True) or {}
    area = data.get("area") or "chat"
    if area not in AREAS:
        return jsonify({"error": "unknown area"}), 422
    provider = data.get("provider")
    if provider is not None and str(provider) not in assistant.PROVIDER_CHOICES:
        return jsonify({"error": "unknown provider"}), 422
    ok, err = _llm_url_ok(data.get("baseUrl") or "",
                          allow_insecure_lan=current_app.config.get(
                              "LLM_ALLOW_INSECURE_LAN", False))
    err = err if not ok else _default_url_error(area, provider, data)
    if err:
        return jsonify({"error": err}), 422
    return jsonify(assistant.list_models(
        provider=provider, base_url=data.get("baseUrl"), api_key=data.get("apiKey"),
        area=area))


@bp.post("/assistant/test")
@owner_required
@limiter.limit("30/minute")
def test_connection():
    """Test-connection verdict for the Settings AI form: whether the provider is
    configured, its base URL passes the SSRF guard, and it answers with its model
    list — BEFORE anything is saved. Body: { provider?, baseUrl?, apiKey? }, the
    same shape as /assistant/models. Returns {configured, guard_ok, guard_reason,
    reachable, model_count, provider, hint}; the api_key never appears in the
    result. Unlike /assistant/models this does NOT 422 on a bad base URL: the
    verdict carries guard_ok/guard_reason so the UI can show what is wrong."""
    data = request.get_json(silent=True) or {}
    provider = data.get("provider")
    if provider is not None and str(provider) not in assistant.PROVIDER_CHOICES:
        return jsonify({"error": "unknown provider"}), 422
    err = _default_url_error("chat", provider, data)
    if err:
        return jsonify({"error": err}), 422
    return jsonify(assistant.test_connection(
        provider=provider, base_url=data.get("baseUrl"), api_key=data.get("apiKey")))


@bp.get("/assistant/metrics")
@login_required
def chat_metrics():
    """Recent chat-latency samples + a stream-vs-POST summary (total ms, and
    time-to-first-token for streams) — to diagnose why replies feel slow. Each
    request is also logged (grep 'chat-metric' in the add-on log)."""
    from ..services.chat_metrics import recent
    return jsonify(recent())


@bp.get("/assistant/usage")
@login_required
def usage():
    """Per-day AI token usage for this household (?days=1..365, default 30):
    per-day totals + per-purpose breakdown, each costUsd priced from the
    household's token price table — an unknown provider/price leaves costUsd
    null (tokens still shown), so an unpriced setup never sees a fabricated
    $0. Also returns the daily token budget and the price table itself. No
    summary fields: the UI derives today/7d/30d from `days` (day-descending).

    ``?format=csv`` instead exports the same window as a flat
    ``day,purpose,provider,model,tokens`` CSV attachment
    (edibl-ai-usage.csv) — a reshape of the SAME usage_rows read the JSON
    serves (ai_usage.rows), so the two formats cannot drift. The gate stays
    ``@login_required``: any authenticated household reads its own usage."""
    gid = current_group().id
    try:
        days = int(request.args.get("days", 30))
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(days, 365))
    if request.args.get("format") == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["day", "purpose", "provider", "model", "tokens"])
        for r in ai_usage.rows(gid, days):
            w.writerow([r["day"].isoformat(), r["purpose"],
                        r["provider"], r["model"], r["tokens"]])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition":
                                 "attachment; filename=edibl-ai-usage.csv"})
    prices = get_ai_prices(gid)
    return jsonify({
        "days": ai_usage.usage_report(gid, days, prices),
        "budgetTokens": get_ai_budget(gid),
        "prices": prices,
    })


@bp.delete("/assistant/usage")
@instance_admin_required
def erase_usage():
    """Erase the ENTIRE usage ledger — every household's rows, the same
    whole-instance scope as the backup.db download (not just this
    household's). Instance-admin only, like backup.db: a later household's
    owner is 403. Returns {"ok": true, "deleted": <rows erased>}."""
    return jsonify({"ok": True, "deleted": ai_usage.erase_all()})


@bp.post("/assistant/chat")
@login_required
@limiter.limit("30/minute")
def chat():
    """Body: { messages: [{role, content}] } or { message: "..." }. Returns the
    assistant's reply plus the list of inventory actions it took."""
    data = request.get_json(force=True) or {}
    messages = data.get("messages")
    if not messages and data.get("message"):
        messages = [{"role": "user", "content": str(data["message"])}]
    if not messages:
        return jsonify({"error": "messages[] or message required"}), 422
    messages = [{"role": m.get("role", "user"), "content": str(m.get("content", ""))[:4000]}
                for m in messages if m.get("content")][-20:]
    from ..services.chat_metrics import ChatTimer
    t = ChatTimer("post")
    result = assistant.run_chat(current_group().id, messages)
    t.set(provider=result.get("provider"), model=result.get("model"))
    t.done(ok=bool(result.get("enabled", True)), usage=result.get("usage"))
    return jsonify(result)


@bp.post("/assistant/chat/stream")
@login_required
@limiter.limit("30/minute")
def chat_stream():
    """Streaming twin of :func:`chat`: an NDJSON stream of
    ``{"type":"delta","text"}`` / ``{"type":"tool","name"}`` events ending with a
    terminal ``{"type":"done", reply, actions, provider, model, enabled}`` (or
    ``{"type":"error","error"}``). Edibl chat is stateless (it takes the full
    messages array); tool handlers commit themselves, so there is no session to
    persist here."""
    data = request.get_json(force=True) or {}
    messages = data.get("messages")
    if not messages and data.get("message"):
        messages = [{"role": "user", "content": str(data["message"])}]
    if not messages:
        return jsonify({"error": "messages[] or message required"}), 422
    messages = [{"role": m.get("role", "user"), "content": str(m.get("content", ""))[:4000]}
                for m in messages if m.get("content")][-20:]
    gid = current_group().id

    def generate():
        from ..services.chat_metrics import ChatTimer
        t = ChatTimer("stream")
        usage = None
        try:
            for ev in assistant.run_chat_stream(gid, messages):
                if ev["type"] == "delta":
                    t.first_token()
                elif ev["type"] == "tool":
                    t.tool()
                elif ev["type"] == "done":
                    t.set(provider=ev.get("provider"), model=ev.get("model"))
                    usage = ev.get("usage")
                yield json.dumps(ev) + "\n"
        except Exception:  # noqa: BLE001 - never leak a stack into the stream
            db.session.rollback()
            t.done(ok=False)
            yield json.dumps({"type": "error", "error": "The assistant failed."}) + "\n"
            return
        t.done(usage=usage)

    return Response(
        stream_with_context(generate()),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@bp.post("/assistant/undo")
@login_required
@limiter.limit("60/minute")
def undo():
    """Reverse a single action the chat took. Body: { undo: <descriptor> } from a
    chat response's actions[].undo. All ops are group-scoped."""
    data = request.get_json(force=True) or {}
    descriptor = data.get("undo")
    if not isinstance(descriptor, dict) or not descriptor.get("op"):
        return jsonify({"error": "undo descriptor required"}), 422
    try:
        message = assistant.apply_undo(current_group().id, descriptor)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        # Sanitize: this is a bare except, so `exc` may carry driver/provider text
        # (DSNs, keys) that must not reach the client verbatim.
        from ..services.sanitize import safe_upstream_detail
        return jsonify({"error": f"undo failed: {safe_upstream_detail(exc)}"}), 400
    return jsonify({"ok": True, "message": message})
