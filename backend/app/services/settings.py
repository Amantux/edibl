"""Per-household runtime settings, stored in the DB so they survive restarts.

Used for the chat LLM provider: values set here override the add-on / env
defaults, so a provider can be configured in Home Assistant *or* in the Edibl UI
and is remembered either way.
"""
import json

from flask import current_app

from ..extensions import db
from ..models import Setting
from . import ai_connections

# The provider choice. The keys and base URLs are in services/ai_connections.py.
LLM_KEYS = ("llm_provider", "llm_model", "llm_agent_id")
MYMEAL_KEYS = ("mymeal_url", "mymeal_token")


def _all(gid):
    """The household's rows, with any AI rows of an earlier version upgraded."""
    return ai_connections.upgraded(ai_connections.all_rows(gid))


def get_llm_overrides(gid):
    """The household's rows, for LLM_KEYS and ai_connections.resolve. Holds keys."""
    return _all(gid)


def saving_provider(gid, area, provider):
    """The provider a save for ``area`` is about: the one sent (blank = the default),
    or the area's stored one when the save does not name one (None). For a job area
    blank means "same as chat", which has nothing of its own to save."""
    if provider is None:
        provider = _all(gid).get("llm_provider" if area == "chat" else f"{area}_provider")
    provider = str(provider or "").strip()
    return provider or (current_app.config.get("LLM_PROVIDER") or "" if area == "chat" else "")


def _set(gid, key, value):
    row = db.session.query(Setting).filter_by(group_id=gid, key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(Setting(group_id=gid, key=key, value=value))


def _save(gid, rows):
    """Upsert rows and commit. Locked, or two first saves would both insert."""
    ai_connections.lock(gid)
    for key, value in rows.items():
        _set(gid, key, value)
    db.session.commit()


def set_llm(gid, provider=None, base_url=None, api_key=None, model=None, agent_id=None,
            confirm_key=False):
    """Upsert LLM settings. Any arg left as None is untouched; a string (incl. '')
    is stored. Empty strings fall back to the env default at read time.

    base_url / api_key / confirm_key edit the connection of the provider this save
    is for (ai_connections.save); choosing a provider edits none."""
    ai_connections.migrate(gid)
    target = saving_provider(gid, "chat", provider)
    ai_connections.save(gid, "chat", target, base_url, api_key, confirm_key=confirm_key)
    if provider is not None:
        _set(gid, "llm_provider", provider.strip())
    if model is not None:
        _set(gid, "llm_model", model.strip())
    if agent_id is not None:
        _set(gid, "llm_agent_id", agent_id.strip())
    db.session.commit()


CURRENCY_KEY = "currency"


def get_currency(gid):
    """The household's currency code for prices (single-currency by design). Falls
    back to the EDIBL_CURRENCY env default, else 'USD'. Uppercased, <=8 chars."""
    try:
        stored = (_all(gid).get(CURRENCY_KEY) or "").strip()
    except Exception:  # noqa: BLE001 — best-effort read, never break pricing
        stored = ""
    code = stored or (current_app.config.get("CURRENCY") or "") or "USD"
    return code.strip().upper()[:8]


def set_currency(gid, code):
    _save(gid, {CURRENCY_KEY: (code or "").strip().upper()[:8]})


CHAT_STREAM_KEY = "chat_streaming"


def get_chat_stream(gid):
    """This household's default for streaming chat replies (default False)."""
    try:
        return (_all(gid).get(CHAT_STREAM_KEY) or "").strip().lower() == "true"
    except Exception:  # noqa: BLE001 — best-effort read, never break the widget
        return False


def set_chat_stream(gid, on):
    _save(gid, {CHAT_STREAM_KEY: "true" if on else "false"})


# --- Daily AI chores (unattended background run, once per day) ---------------
# AUTO_CHORE: the household's opt-in for the worker's nightly chore (categorize
# then enrich, see jobs.chore_tick). AUTO_CHORE_LAST: when the last chore was
# enqueued (raw ISO UTC) — the once-per-day gate; stamped at ENQUEUE, not
# completion, so a restart or a crashing run cannot restart the loop.
AUTO_CHORE_KEY = "auto_chore"
AUTO_CHORE_LAST_KEY = "auto_chore_last"


def get_auto_chore(gid):
    """Whether this household runs AI chores unattended every day (default False)."""
    try:
        return (_all(gid).get(AUTO_CHORE_KEY) or "").strip().lower() == "true"
    except Exception:  # noqa: BLE001 — best-effort read, never break the worker
        return False


def set_auto_chore(gid, on):
    _save(gid, {AUTO_CHORE_KEY: "true" if on else "false"})


def get_auto_chore_last(gid):
    """The raw ISO UTC timestamp of the last chore enqueue, or '' when never."""
    try:
        return (_all(gid).get(AUTO_CHORE_LAST_KEY) or "").strip()
    except Exception:  # noqa: BLE001 — best-effort read, never break the worker
        return ""


def set_auto_chore_last(gid, iso):
    _save(gid, {AUTO_CHORE_LAST_KEY: iso})


# --- Async-job AI preference (background work, separate from chat) ----------
# "enrich" = product-description jobs; "organize" = categorize + cluster. Blank
# provider = same as the chat provider.
JOB_AREAS = ai_connections.JOB_AREAS


def job_override(gid, kind):
    """Stored async choice for a background job: its ``area`` and that area's
    provider/model, None when blank ("same as chat"). ``enrich`` has its own; the
    organize jobs (``categorize``/``cluster``) share ``organize``. The server and
    key are the area's connection for the provider (ai_connections.resolve)."""
    area = "enrich" if kind == "enrich" else "organize"
    try:
        d = _all(gid)
    except Exception:  # noqa: BLE001 — best-effort; never break a job
        d = {}
    return {"area": area, "provider": d.get(f"{area}_provider") or None,
            "model": d.get(f"{area}_model") or None}


def get_job_settings(gid):
    """UI view of what each area uses now, plus ``connections``: what it has saved
    for every provider, so the form can show it as soon as one is selected. Never
    includes an API key value."""
    d = _all(gid)
    connections = {area: {p: ai_connections.view(d, area, p) for p in ai_connections.VENDORS}
                   for area in JOB_AREAS}
    out = {}
    for area in JOB_AREAS:
        provider = d.get(f"{area}_provider", "")
        conn = connections[area].get(provider, {})
        out[area] = {"provider": provider, "model": d.get(f"{area}_model", ""),
                     "baseUrl": conn.get("baseUrl", ""),
                     "apiKeySet": conn.get("ownKey", False)}
    return {**out, "connections": connections}


def set_job_settings(gid, enrich=None, organize=None):
    """Upsert the async-job AI preference. Each area is
    {provider, model, baseUrl, apiKey?, clearApiKey?, confirmKey?}; a field left out
    is untouched. A blank provider is "same as chat".

    The server and key belong to the area's connection for its provider. A blank
    apiKey leaves the stored one alone, because the form never receives it back and
    treating blank as a clear would wipe it on every unrelated save. Clearing is
    explicit. Raises NotSaved, saving nothing, when a key's provider or server is
    not clear.
    """
    ai_connections.migrate(gid)
    for area, blk in (("enrich", enrich), ("organize", organize)):
        if not isinstance(blk, dict):
            continue
        ai_connections.save(
            gid, area, saving_provider(gid, area, blk.get("provider")),
            str(blk["baseUrl"] or "")[:300] if "baseUrl" in blk else None,
            str(blk.get("apiKey") or ""), clear_key=bool(blk.get("clearApiKey")),
            confirm_key=bool(blk.get("confirmKey")))
        if "provider" in blk:
            _set(gid, f"{area}_provider", str(blk.get("provider") or "").strip())
        if "model" in blk:
            _set(gid, f"{area}_model", str(blk.get("model") or "").strip()[:100])
    db.session.commit()


def clear_llm(gid):
    """Drop the chat provider choice and its saved connections, so the effective
    config falls back to the add-on / env defaults (the 'reset to add-on default'
    action). A background task's own connections stay."""
    ai_connections.migrate(gid)
    ai_connections.reset(gid, "chat")
    (db.session.query(Setting)
     .filter(Setting.group_id == gid, Setting.key.in_(LLM_KEYS))
     .delete(synchronize_session=False))
    db.session.commit()


# --- AI usage: daily token budget + per-provider price table ------------------
# Budget: str(int) tokens per day; missing or empty means no budget. Prices: a
# JSON object {provider: {"in": $/1M prompt tokens, "out": $/1M completion
# tokens}}; a missing provider or rate means unknown, so consumers show tokens
# only and never a fabricated $0 (ai_usage.estimate_cost enforces that).
# Neither value is ever a secret — the settings API accepts numbers only.
AI_BUDGET_KEY = "ai_budget"
AI_PRICES_KEY = "ai_prices"


def get_ai_budget(gid):
    """This household's daily AI token budget, or None when unset. A corrupt or
    negative stored value also reads as no budget: the enqueue gate must never
    be poisoned by hand-edited data (a negative budget would block everything)."""
    try:
        raw = (_all(gid).get(AI_BUDGET_KEY) or "").strip()
        n = int(raw) if raw else None
    except Exception:  # noqa: BLE001 — best-effort read, never break the caller
        return None
    return n if n is not None and n >= 0 else None


def set_ai_budget(gid, n):
    """Set the daily AI token budget, or clear it with None. The API layer
    validates the value (whole number >= 0) before it gets here."""
    _save(gid, {AI_BUDGET_KEY: "" if n is None else str(int(n))})


def get_ai_prices(gid):
    """The household's per-provider AI token price table:
    {provider: {"in": x, "out": y}} in $/1M tokens. A missing provider or rate
    means unknown. Absent or corrupt row -> {} (best-effort read)."""
    try:
        raw = (_all(gid).get(AI_PRICES_KEY) or "").strip()
        data = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 — best-effort read, never break the caller
        return {}
    return data if isinstance(data, dict) else {}


def set_ai_prices(gid, prices):
    """Store the price table ({} clears). The API layer validates the shape
    (object of non-negative numeric in/out rates) before it gets here."""
    _save(gid, {AI_PRICES_KEY: json.dumps(prices or {}, sort_keys=True)})


# Retention for the usage ledger (ai_usage_daily): how many days of rows
# record() keeps per household. There is no scheduler — record() purges as
# part of metering (see services/ai_usage.py), so the ledger cannot grow
# without bound even on an instance that never opens the usage panel.
AI_USAGE_KEEP_DAYS_KEY = "ai_usage_keep_days"
AI_USAGE_KEEP_DAYS_DEFAULT = 365


def get_ai_usage_keep_days(gid, session=None):
    """Days of AI-usage ledger history to keep for ``gid``; 0 = keep forever.

    A missing row (never configured) or a corrupt/negative stored value reads
    as the default (``AI_USAGE_KEEP_DAYS_DEFAULT``); a stored empty string or
    '0' is an explicit keep-forever. ``ai_usage.record`` runs its purge inside
    its OWN transaction, so it passes that ``session`` here — reading through
    the request-scoped ``db.session`` instead would let metering autoflush the
    caller's pending work. Best-effort like ``get_currency``: never raises
    into an AI call.
    """
    sess = db.session if session is None else session
    try:
        row = (sess.query(Setting)
               .filter_by(group_id=gid, key=AI_USAGE_KEEP_DAYS_KEY)
               .first())
        stored = row.value if row is not None else None
    except Exception:  # noqa: BLE001 — best-effort read, never break metering
        return AI_USAGE_KEEP_DAYS_DEFAULT
    if stored is None:
        return AI_USAGE_KEEP_DAYS_DEFAULT      # never configured
    raw = (stored or "").strip()
    if not raw:
        return 0                               # explicitly cleared: keep forever
    try:
        n = int(raw)
    except ValueError:
        return AI_USAGE_KEEP_DAYS_DEFAULT      # garbage -> default, never raise
    return n if n >= 0 else AI_USAGE_KEEP_DAYS_DEFAULT


def set_ai_usage_keep_days(gid, value):
    """Set the ledger retention in days; blank/None means 0 = keep forever.

    Anything else must be a non-negative whole number (bools and fractional
    floats are refused — they would silently truncate or mean something
    else); ValueError otherwise, which the API turns into a 422. Stores the
    canonical int as a string (" 45 " -> "45") and returns it.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        n = 0
    else:
        if isinstance(value, bool) or (isinstance(value, float)
                                       and not value.is_integer()):
            raise ValueError("ai_usage_keep_days must be a whole number >= 0")
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError("ai_usage_keep_days must be a whole number >= 0") from None
        if n < 0:
            raise ValueError("ai_usage_keep_days must be a whole number >= 0")
    _save(gid, {AI_USAGE_KEEP_DAYS_KEY: str(n)})
    return n


def get_mymeal_overrides(gid):
    d = _all(gid)
    return {k: d[k] for k in MYMEAL_KEYS if k in d}


def set_mymeal(gid, url=None, token=None):
    rows = {"mymeal_url": url if url is None else url.strip(), "mymeal_token": token}
    _save(gid, {k: v for k, v in rows.items() if v is not None})
