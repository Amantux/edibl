"""Per-household runtime settings, stored in the DB so they survive restarts.

Used for the chat LLM provider: values set here override the add-on / env
defaults, so a provider can be configured in Home Assistant *or* in the Edibl UI
and is remembered either way.
"""
import json

from flask import current_app

from ..extensions import db
from ..models import Setting

# Per-provider API keys — one slot per vendor so switching providers (for chat OR a
# background job) keeps each key separate and never sends one vendor's key to
# another's endpoint. Home Assistant uses its Supervisor token (no stored key).
# `llm_api_key` is the legacy single slot, kept as a read fallback for back-compat;
# `llm_api_key_provider` records whose key it is (see bind_saved_slots).
PROVIDER_KEY_KEYS = ("openai_api_key", "anthropic_api_key", "ollama_api_key")
LLM_KEYS = ("llm_provider", "llm_base_url", "llm_api_key", "llm_model",
            "llm_agent_id", "llm_api_key_provider", "llm_base_url_provider",
            ) + PROVIDER_KEY_KEYS
MYMEAL_KEYS = ("mymeal_url", "mymeal_token")


def _all(gid):
    return {s.key: s.value for s in
            db.session.query(Setting).filter_by(group_id=gid).all()}


def get_llm_overrides(gid):
    """Only the LLM keys the household has explicitly set (may be ''). With a
    legacy key or a base URL stored, ``llm_api_key_provider`` and
    ``llm_base_url_provider`` always say which provider it is for."""
    d = _all(gid)
    ov = {k: d[k] for k in LLM_KEYS if k in d}
    for slot in SLOTS:
        if d.get(f"llm_{slot}"):
            ov[f"llm_{slot}_provider"] = _slot_owner(d, "llm", slot)
    return ov


# Single slots, one per area ("llm" = chat, plus JOB_AREAS), that are only valid
# for the provider they were saved for: {area}_{slot}, with the provider recorded
# in {area}_{slot}_provider. A key must not follow a provider switch to another
# vendor, and a base URL must not either: it would then receive the new
# provider's key.
SLOTS = ("api_key", "base_url")
# Recorded for a legacy key whose provider cannot be known: never sent.
UNKNOWN_PROVIDER = "unknown"


def _chat_provider(d):
    """The chat provider in effect: the UI's, else the add-on / env one."""
    return d.get("llm_provider") or current_app.config.get("LLM_PROVIDER") or ""


def _area_provider(d, prefix):
    """The provider an area uses now; a blank job area is "same as chat"."""
    return d.get(f"{prefix}_provider") or _chat_provider(d)


def _slot_owner(d, prefix, slot):
    """The provider a slot's value belongs to: the one recorded with it, else — a
    value stored before that was recorded — the one the area uses now.

    Not for a legacy chat key beside that provider's own key (which was the one in
    use), or under Home Assistant (which takes none): it is another vendor's, and
    which one cannot be told."""
    recorded = d.get(f"{prefix}_{slot}_provider")
    if recorded:
        return recorded
    provider = _area_provider(d, prefix)
    if (prefix, slot) == ("llm", "api_key") and (
            provider == "homeassistant" or d.get(f"{provider}_api_key")):
        return UNKNOWN_PROVIDER
    return provider


def _save_base_url(gid, prefix, url, provider=None):
    """Store an area's base URL for the provider the area uses now (call it after
    the provider is stored; ``provider`` is the one sent with it, if any).

    A blank provider sent with the URL already stored is a form carrying along a
    field it hides, not a choice of that URL for whichever provider "blank" now
    means: the URL keeps the provider it was saved for."""
    d = _all(gid)
    if provider == "" and url and url == d.get(f"{prefix}_base_url"):
        return
    _set(gid, f"{prefix}_base_url", url)
    _set(gid, f"{prefix}_base_url_provider", _area_provider(d, prefix))


def bind_saved_slots(gid):
    """Record the owner of every slot value that has none yet (no commit).

    Runs before anything that changes which provider is in effect — the setters
    below, and startup for a changed env / add-on option — so a key or base URL
    never moves to another vendor along with the provider."""
    d = _all(gid)
    for prefix in ("llm",) + JOB_AREAS:
        for slot in SLOTS:
            if d.get(f"{prefix}_{slot}"):
                _set(gid, f"{prefix}_{slot}_provider", _slot_owner(d, prefix, slot))


def bind_all_saved_slots():
    """Startup pass over every household; idempotent."""
    for (gid,) in db.session.query(Setting.group_id).distinct().all():
        bind_saved_slots(gid)
    db.session.commit()


def _set(gid, key, value):
    row = db.session.query(Setting).filter_by(group_id=gid, key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(Setting(group_id=gid, key=key, value=value))


def set_llm(gid, provider=None, base_url=None, api_key=None, model=None, agent_id=None):
    """Upsert LLM settings. Any arg left as None is untouched; a string (incl. '')
    is stored. Empty strings fall back to the env default at read time.

    A stored key or base URL is only used for the provider it was saved for."""
    bind_saved_slots(gid)
    if provider is not None:
        provider = provider.strip()
        _set(gid, "llm_provider", provider)
    if base_url is not None:
        _save_base_url(gid, "llm", base_url.strip(), provider)
    if model is not None:
        _set(gid, "llm_model", model.strip())
    if agent_id is not None:
        _set(gid, "llm_agent_id", agent_id.strip())
    if api_key is not None:
        # Store the key under the provider it belongs to, so each vendor's key stays
        # separate. Fall back to the legacy single slot only when no provider is known;
        # that key belongs to the first provider chosen, not to an earlier key's.
        # Home Assistant takes no key, so there is nothing to store one for.
        d = _all(gid)
        target = _chat_provider(d)
        if not target:
            _set(gid, "llm_api_key", api_key)
            _set(gid, "llm_api_key_provider", "")
        elif target != "homeassistant":
            if (d.get("llm_api_key_provider") == UNKNOWN_PROVIDER
                    and not d.get(f"{target}_api_key")):
                # The owner has entered the key again: drop the unusable copy.
                _set(gid, "llm_api_key", "")
                _set(gid, "llm_api_key_provider", "")
            _set(gid, f"{target}_api_key", api_key)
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
    _set(gid, CURRENCY_KEY, (code or "").strip().upper()[:8])
    db.session.commit()


CHAT_STREAM_KEY = "chat_streaming"


def get_chat_stream(gid):
    """This household's default for streaming chat replies (default False)."""
    try:
        return (_all(gid).get(CHAT_STREAM_KEY) or "").strip().lower() == "true"
    except Exception:  # noqa: BLE001 — best-effort read, never break the widget
        return False


def set_chat_stream(gid, on):
    _set(gid, CHAT_STREAM_KEY, "true" if on else "false")
    db.session.commit()


# --- Async-job AI preference (background work, separate from chat) ----------
# "enrich" = product-description jobs; "organize" = categorize + cluster. Blank
# provider = same as the chat provider.
JOB_KEYS = ("enrich_provider", "enrich_model", "organize_provider", "organize_model")


JOB_AREAS = ("enrich", "organize")
_BLANK_JOB = {"provider": None, "model": None, "base_url": None, "api_key": None,
              "api_key_provider": None, "base_url_provider": None}


def job_override(gid, kind):
    """Stored async override for a background job: provider/model/base_url/api_key,
    and the only provider that key (``api_key_provider``) and that URL
    (``base_url_provider``) may be used for.

    ``enrich`` has its own; the organize jobs (``categorize``/``cluster``) share
    ``organize``. Blank fields mean "same as chat", so an unset area behaves
    exactly as before.

    The base URL matters on its own: the usual setup is a fast hosted model for
    chat and a small local model on your own box for the slow async work. Without
    a per-area host that is only possible when the two are different PROVIDERS —
    two Ollama servers would both resolve the single shared base URL.
    """
    prefix = "enrich" if kind == "enrich" else "organize"
    try:
        d = _all(gid)
    except Exception:  # noqa: BLE001 — best-effort; never break a job
        return dict(_BLANK_JOB)
    return {
        "provider": d.get(f"{prefix}_provider") or None,
        "model": d.get(f"{prefix}_model") or None,
        "base_url": d.get(f"{prefix}_base_url") or None,
        "api_key": d.get(f"{prefix}_api_key") or None,
        **{f"{slot}_provider": (_slot_owner(d, prefix, slot) or None
                                if d.get(f"{prefix}_{slot}") else None)
           for slot in SLOTS},
    }


def get_job_settings(gid):
    """UI view of what the area uses now. Never includes the API key value — only
    whether one is stored for its provider; a base URL saved for another provider
    is not in use, so it is not shown."""
    d = _all(gid)

    def used(area, slot):
        return (d.get(f"{area}_{slot}", "")
                if _slot_owner(d, area, slot) == _area_provider(d, area) else "")
    return {area: {"provider": d.get(f"{area}_provider", ""),
                   "model": d.get(f"{area}_model", ""),
                   "baseUrl": used(area, "base_url"),
                   "apiKeySet": (bool(used(area, "api_key"))
                                 and _area_provider(d, area) != "homeassistant")}
            for area in JOB_AREAS}


def set_job_settings(gid, enrich=None, organize=None):
    """Upsert the async-job AI preference. Each area is
    {provider, model, baseUrl, apiKey?, clearApiKey?}; a field left out is
    untouched, '' clears it (falls back to the chat provider).

    The key follows the same rule as the chat provider's: a blank apiKey leaves
    the stored one alone, because the form never receives it back and treating
    blank as a clear would wipe it on every unrelated save. Clearing is explicit.
    Key and base URL are recorded as belonging to the provider they are saved for.
    """
    bind_saved_slots(gid)
    for area, blk in (("enrich", enrich), ("organize", organize)):
        if not isinstance(blk, dict):
            continue
        if "provider" in blk:
            _set(gid, f"{area}_provider", str(blk.get("provider") or "").strip())
        if "model" in blk:
            _set(gid, f"{area}_model", str(blk.get("model") or "").strip()[:100])
        if "baseUrl" in blk:
            _save_base_url(gid, area, str(blk.get("baseUrl") or "").strip()[:300],
                           str(blk.get("provider") or "").strip() if "provider" in blk else None)
        if blk.get("clearApiKey"):
            _set(gid, f"{area}_api_key", "")
        elif blk.get("apiKey") and _area_provider(_all(gid), area) != "homeassistant":
            _set(gid, f"{area}_api_key", str(blk["apiKey"]))
            _set(gid, f"{area}_api_key_provider", _area_provider(_all(gid), area))
    db.session.commit()


def clear_llm(gid):
    """Drop all LLM overrides so the effective config falls back to the add-on /
    env defaults (the 'reset to add-on default' action)."""
    bind_saved_slots(gid)   # "same as chat" job keys and URLs must not follow
    (db.session.query(Setting)
     .filter(Setting.group_id == gid, Setting.key.in_(LLM_KEYS + ("homeassistant_api_key",)))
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
    _set(gid, AI_BUDGET_KEY, "" if n is None else str(int(n)))
    db.session.commit()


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
    _set(gid, AI_PRICES_KEY, json.dumps(prices or {}, sort_keys=True))
    db.session.commit()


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
    _set(gid, AI_USAGE_KEEP_DAYS_KEY, str(n))
    db.session.commit()
    return n


def get_mymeal_overrides(gid):
    d = _all(gid)
    return {k: d[k] for k in MYMEAL_KEYS if k in d}


def set_mymeal(gid, url=None, token=None):
    if url is not None:
        _set(gid, "mymeal_url", url.strip())
    if token is not None:
        _set(gid, "mymeal_token", token)
    db.session.commit()
