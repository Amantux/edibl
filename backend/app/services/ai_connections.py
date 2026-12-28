"""Saved AI connections: which key may be sent where.

A connection is one settings row per (area, provider) — area is ``chat`` or a
background-job area — holding the base URL and API key saved for it. Three rules,
kept here so chat, jobs, probes and the Settings views cannot disagree:

- Choosing another provider never touches a connection; only saving, clearing or
  resetting that connection does.
- A key goes only to the server (scheme, host, port) it was saved with. That
  server is recorded with the key as ``key_url`` — for a blank URL, the default
  one in effect at the time. No ``key_url`` means it is not known: not sent.
- ``older`` is a pseudo-provider for values an earlier version stored without
  saying whose they are. They are never used, only offered in Settings.

Operator credentials (env / add-on options) are not handled here: see
``assistant._finish_cfg``.
"""
import json
from urllib.parse import urlsplit

from flask import current_app
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from ..extensions import db
from ..models import Setting
from .url_guard import HA_CORE_URL, same_origin

VENDORS = ("ollama", "openai", "anthropic")
VENDOR_URLS = {"ollama": "http://localhost:11434",
               "openai": "https://api.openai.com/v1",
               "anthropic": "https://api.anthropic.com",
               "homeassistant": HA_CORE_URL}
JOB_AREAS = ("enrich", "organize")
AREAS = ("chat",) + JOB_AREAS
OLDER = "older"
_BLANK = {"url": "", "key": "", "key_url": ""}


class NotSaved(ValueError):
    """A connection edit that is refused; ``message`` is for the user."""

    message = ""


class NoProvider(NotSaved):
    """A key or URL was sent for an area that has no provider of its own."""

    message = "Choose a provider before saving a server or API key for it."


class ServerNotNamed(NotSaved):
    """A key was sent without its server, and the saved one is not the default."""

    message = ("Send the base URL together with the API key: this provider uses a "
               "custom server, or its default server has changed. If you are on the "
               "Settings page, reload it.")


class SettingsBusy(Exception):
    """SQLite's write lock stayed taken for the whole busy timeout."""


# --- rows -----------------------------------------------------------------------


def all_rows(gid):
    return {s.key: s.value for s in db.session.query(Setting).filter_by(group_id=gid)}


def lock(gid):
    """One settings save at a time per household, until the commit: a connection is
    read, edited and written back whole. A no-op UPDATE of the household takes the
    row lock on Postgres and the write lock on SQLite, which has no FOR UPDATE; it
    also covers a first save, which has no settings row to lock. What this session
    read before it is read again. Raises SettingsBusy."""
    try:
        db.session.execute(text('UPDATE "groups" SET id = id WHERE id = :gid'), {"gid": gid})
    except OperationalError as exc:
        if db.engine.dialect.name == "sqlite" and "locked" in str(exc.orig):
            raise SettingsBusy from exc
        raise
    db.session.query(Setting).filter_by(group_id=gid).populate_existing().all()


def _row_key(area, provider):
    return f"ai_connection_{area}_{provider}"


def _get(d, area, provider):
    try:
        stored = json.loads(d.get(_row_key(area, provider)) or "{}")
    except ValueError:
        stored = {}
    return {k: str(stored.get(k) or "") for k in _BLANK} if isinstance(stored, dict) else dict(_BLANK)


def _put(d, area, provider, conn):
    """Set a connection in a dict of rows; a blank one is removed (None)."""
    d[_row_key(area, provider)] = json.dumps(conn) if any(conn.values()) else None


def _write(gid, rows):
    """Upsert rows; a None value deletes the row. No commit."""
    for key, value in rows.items():
        row = db.session.query(Setting).filter_by(group_id=gid, key=key).first()
        if value is None:
            if row:
                db.session.delete(row)
        elif row:
            row.value = value
        else:
            db.session.add(Setting(group_id=gid, key=key, value=value))
    db.session.flush()


# --- resolution -------------------------------------------------------------------


def default_url(provider):
    """Where a blank base URL goes: the operator's LLM_BASE_URL (it belongs to
    LLM_PROVIDER, or to any provider when that is blank), else the vendor's own."""
    c = current_app.config
    if (provider != "homeassistant" and c.get("LLM_BASE_URL")
            and (c.get("LLM_PROVIDER") or "") in ("", provider)):
        return c["LLM_BASE_URL"]
    return VENDOR_URLS.get(provider, "")


def chat_provider(d):
    """The chat provider in effect: the UI's, else the add-on / env one."""
    return d.get("llm_provider") or current_app.config.get("LLM_PROVIDER") or ""


def _same_server(a, b):
    try:
        return same_origin(a, b)
    except ValueError:
        return False


def default_moved(provider, shown):
    """Whether a blank URL no longer means ``shown``, the default a page displayed."""
    return not _same_server(shown, default_url(provider))


def server_name(url):
    """``scheme://host[:port]`` for messages and for the form to compare with; the
    same text as a browser's ``URL.origin``. Never any userinfo."""
    try:
        p = urlsplit(url)
        host, port = p.hostname or "", p.port
    except ValueError:
        return ""
    if not host:
        return ""
    host = f"[{host}]" if ":" in host else host
    default = {"http": 80, "https": 443}.get(p.scheme)
    return f"{p.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _edited(conn, provider, base_url, api_key):
    """The connection after an edit. None / "" means the field was not touched,
    except that a base URL of "" is a choice: the default server."""
    conn = dict(conn)
    if base_url is not None:
        conn["url"] = base_url.strip()
    if api_key and api_key.strip():
        conn["key"], conn["key_url"] = api_key.strip(), conn["url"] or default_url(provider)
    return conn


def resolve(d, area, provider, base_url=None, api_key=""):
    """The one answer to "where does this area's request go, with which key?".

    ``base_url`` / ``api_key`` are unsaved edits (a form being tested, a per-run
    option). A job area with no URL or key of its own for the provider uses the
    chat connection; one with only a URL may use the chat key, if that key is for
    the same server.

    Returns ``base_url``, ``api_key`` ("" when none may be sent) and why a saved
    key was left out: ``key_server``, the server it is for, or ``key_unconfirmed``.
    """
    chat = _get(d, "chat", provider)
    own = _edited(_get(d, area, provider), provider, base_url, api_key)
    if area != "chat" and not (own["url"] or own["key"]):
        own = chat
    url = own["url"] or default_url(provider)
    out = {"base_url": url, "api_key": "", "key_server": "", "key_unconfirmed": False}
    if provider not in VENDORS:
        return out
    for conn in (own, chat):
        if conn["key"] and conn["key_url"]:
            if _same_server(conn["key_url"], url):
                return {**out, "api_key": conn["key"], "key_server": ""}
            out["key_server"] = out["key_server"] or server_name(conn["key_url"])
    out["key_unconfirmed"] = bool(not out["key_server"] and _unconfirmed(d, area, provider))
    return out


def _unconfirmed(d, area, provider):
    """An older key that could be this provider's: (area, provider it is stored
    under, connection), or None."""
    for a in dict.fromkeys((area, "chat")):
        for p in (provider, OLDER):
            conn = _get(d, a, p)
            if conn["key"] and not conn["key_url"]:
                return a, p, conn
    return None


def view(d, area, provider):
    """What Settings shows for a connection. Never a key."""
    own, r = _get(d, area, provider), resolve(d, area, provider)
    found = _unconfirmed(d, area, provider)
    older = _get(d, area, OLDER)["url"] or (
        _get(d, "chat", OLDER)["url"] if found and found[0] == "chat" else "")
    return {"baseUrl": own["url"],
            "defaultUrl": default_url(provider),
            "ownKey": bool(own["key"] and own["key_url"]),
            "keyServer": (server_name(own["key_url"]) or r["key_server"]
                          or (server_name(r["base_url"]) if r["api_key"] else "")),
            "keyWithheld": bool(r["key_server"]),
            "keyUnconfirmed": r["key_unconfirmed"],
            "olderUrl": "" if own["key_url"] or r["api_key"] else older}


# --- edits ------------------------------------------------------------------------


def save(gid, area, provider, base_url=None, api_key="", clear_key=False, confirm_key=False):
    """Apply an explicit edit to one connection (no commit).

    ``confirm_key`` is the owner saying that an older key is for this provider and
    this URL. It never re-binds a key whose server is known: that key has to be
    entered again.

    An older key of unknown provider, and the address remembered with it, stay until
    confirmed, cleared, reset, or entered again. Raises ServerNotNamed for a key or
    confirmation without a base URL when the server is not the vendor's own: the page
    or script it came from may have had another one in mind."""
    api_key = (api_key or "").strip()
    if provider == "homeassistant":     # always HA_CORE_URL and the Supervisor token
        return
    if provider not in VENDORS:
        if base_url or api_key or confirm_key:
            raise NoProvider
        return
    d = upgraded(all_rows(gid))
    before, older = _get(d, area, provider), _get(d, area, OLDER)
    if ((api_key or confirm_key) and base_url is None
            and not _same_server(before["url"] or default_url(provider), VENDOR_URLS[provider])):
        raise ServerNotNamed
    if clear_key:
        if not before["key"]:
            older["key"] = ""
        before.update(key="", key_url="")
    conn = _edited(before, provider, base_url, api_key)
    found = _unconfirmed(d, area, provider) if confirm_key and not conn["key_url"] else None
    if found:
        source_area, source, old = found
        conn["key"], conn["key_url"] = old["key"], conn["url"] or default_url(provider)
        if (source_area, source) == (area, OLDER):
            older["key"] = ""
    same = api_key and api_key == older["key"]
    if same:
        older["key"] = ""
    _put(d, area, provider, conn)
    # The remembered address may belong to any key still waiting in this area.
    waiting = older["key"] or any(c["key"] and not c["key_url"]
                                  for c in (_get(d, area, p) for p in VENDORS))
    if not waiting and (clear_key or found or same or _same_server(base_url or "", older["url"])):
        older["url"] = ""
    changed = {}
    _put(changed, area, provider, conn)
    _put(changed, area, OLDER, older)
    _write(gid, changed)


def reset(gid, area):
    """Forget every connection of an area (no commit)."""
    _write(gid, {_row_key(area, p): None for p in VENDORS + (OLDER,)})


# --- rows of earlier versions -------------------------------------------------------

# One URL per area; one key per vendor for chat, plus an even older single chat key;
# one key per job area. None says which server, and the single ones not even which
# vendor, the value was saved for.
_LEGACY_ROWS = tuple(f"{p}_api_key" for p in VENDORS + ("homeassistant",)) + tuple(
    f"{a}_{slot}" for a in ("llm",) + JOB_AREAS for slot in ("base_url", "api_key"))


def _issued_by_another(key, provider, url):
    """The key's prefix says it is another vendor's, and the URL is not that
    vendor's. A gateway may use any other ``sk-`` key, Anthropic itself does not."""
    for prefix, vendor in (("sk-ant-", "anthropic"), ("sk-proj-", "openai"),
                           ("sk-svcacct-", "openai")):
        if key.startswith(prefix):
            return vendor != provider and not _same_server(url, VENDOR_URLS[vendor])
    return key.startswith("sk-") and _same_server(url, VENDOR_URLS["anthropic"])


def upgraded(d):
    """Rows with any legacy ones turned into connections (pure; ``migrate`` stores
    it). A key keeps working without a question only if its server is known:

    - the chat provider's own key, with the chat URL: they are saved together;
    - a key stored without its vendor, if the household only ever used one.

    Everything else waits for the owner: not sent, shown in Settings.
    """
    if not any(k in d for k in _LEGACY_ROWS):
        return d
    # A blank row says nothing; an earlier version writes one with every save.
    old = {k: d[k].strip() for k in _LEGACY_ROWS if (d.get(k) or "").strip()}
    saved = {k: v for k, v in d.items() if k not in _LEGACY_ROWS}
    if not old:
        return saved
    d = {k: v for k, v in saved.items() if not k.startswith("ai_connection_")}
    chat = chat_provider(d)
    named = {p: old[f"{p}_api_key"] for p in VENDORS if old.get(f"{p}_api_key")}
    used = {chat, current_app.config.get("LLM_PROVIDER"), *named,
            *(d.get(f"{a}_provider") for a in JOB_AREAS),
            *(p for p in VENDORS for a in AREAS if any(_get(saved, a, p).values()))} - {"", None}
    chat_url = old.get("llm_base_url", "")

    def bind(area, provider, url, key):
        """Key and URL together, unless the key is visibly another vendor's."""
        at = url or default_url(provider)
        if key and _issued_by_another(key, provider, at):
            _put(d, area, provider, {**_BLANK, "url": url})
            return False
        _put(d, area, provider, {"url": url, "key": key, "key_url": at if key else ""})
        return True

    for p, key in named.items():
        _put(d, "chat", p, {**_BLANK, "key": key})
    older = {**_BLANK, "key": old.get("llm_api_key", "")}
    if chat in VENDORS:
        own = named.get(chat) if d.get("llm_provider") or len(used) == 1 else ""
        if own:
            if not bind("chat", chat, chat_url, own):
                _put(d, "chat", chat, {"url": chat_url, "key": own, "key_url": ""})
        elif named.get(chat):
            _put(d, "chat", chat, {"url": chat_url, "key": named[chat], "key_url": ""})
        elif len(used) == 1 and bind("chat", chat, chat_url, older["key"]):
            older["key"] = ""
        else:
            _put(d, "chat", chat, {**_BLANK, "url": chat_url})
    else:
        older["url"] = chat_url
    if older["key"] in named.values():
        older["key"] = ""
    _put(d, "chat", OLDER, older)

    for a in JOB_AREAS:
        url, key = old.get(f"{a}_base_url", ""), old.get(f"{a}_api_key", "")
        provider = d.get(f"{a}_provider") or ""
        older = {**_BLANK, "url": url, "key": key}
        if provider in VENDORS:
            older["url"] = ""
            if key and not url and provider == chat:
                url = chat_url          # what a blank URL meant for this key
            if used == {provider} and bind(a, provider, url, key):
                older["key"] = ""
            else:
                _put(d, a, provider, {**_BLANK, "url": old.get(f"{a}_base_url", "")})
        _put(d, a, OLDER, older)
    for a in AREAS:     # saved before a downgrade
        for p in VENDORS + (OLDER,):
            _put(d, a, p, _merged(_get(saved, a, p), _get(d, a, p)))
    return {k: v for k, v in d.items() if v is not None}


def _merged(saved, new):
    """A connection from before a downgrade, with what was entered since."""
    if new["key_url"]:
        return new
    keep = not new["key"] or new["key"] == saved["key"]
    key = saved if keep else new
    return {"url": new["url"] or saved["url"], "key": key["key"], "key_url": key["key_url"]}


def migrate(gid):
    """Store what ``upgraded`` says, dropping the legacy rows (no commit).

    Runs at startup, and before anything that changes a provider: what an old row
    means depends on the provider in effect when it was last used. Holds the
    household's lock for the edit that follows."""
    lock(gid)
    before = all_rows(gid)
    after = upgraded(before)
    if after is not before:
        _write(gid, {**{k: None for k in before if k not in after},
                     **{k: v for k, v in after.items() if before.get(k) != v}})


def migrate_all():
    """Startup pass over every household; idempotent."""
    rows = db.session.query(Setting.group_id).filter(Setting.key.in_(_LEGACY_ROWS))
    for (gid,) in rows.distinct().all():
        migrate(gid)
        db.session.commit()
