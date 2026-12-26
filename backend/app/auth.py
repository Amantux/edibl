"""Auth: JWT bearer tokens + long-lived API keys, with a DISABLE_AUTH single-
tenant mode. Mirrors HomeHoard's hardened auth."""
import contextlib
import functools
import logging
import os
import secrets
from datetime import datetime, timezone

import jwt
from flask import current_app, g, request, jsonify
from passlib.hash import bcrypt
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import set_committed_value

from . import setup_code
from .extensions import db
from .logsafe import scrub
from .models import User, Group, ApiToken, hash_token, TOKEN_PREFIX

_LOGGER = logging.getLogger("edibl.auth")
DEFAULT_EMAIL = "local@edibl"
DEFAULT_GROUP = "Household"


def hash_password(password: str) -> str:
    return bcrypt.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.verify(password, hashed)
    except (ValueError, TypeError):
        return False


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user.id, "iat": now, "exp": now + current_app.config["JWT_EXPIRES"]}
    return jwt.encode(payload, current_app.config["SECRET_KEY"], algorithm="HS256")


def decode_token(token: str):
    try:
        payload = jwt.decode(token, current_app.config["SECRET_KEY"], algorithms=["HS256"])
        return payload.get("sub")
    except jwt.PyJWTError:
        return None


def _seed_defaults(group_id):
    """Seed a new household's default Kitchen/Fridge/Freezer (idempotent)."""
    from .services.bootstrap import seed_default_locations
    seed_default_locations(group_id)


# Versions before this fix minted synthetic users with this literal password,
# which /users/login's ungated email+password check made a public, guessable
# owner-login backdoor. Rotating it only in the CREATE branch of _default_user/
# _ingress_user would leave every already-provisioned install exposed forever —
# the row already exists, so those functions just return it. Detect and rotate
# it here, on every read, so an upgrade closes the door without a migration.
_KNOWN_BACKDOOR_PASSWORD = "unused"


def is_builtin_account(user: User) -> bool:
    """The shared local account or a Home Assistant one: neither signs in with a
    password of its own."""
    return bool(user.email == DEFAULT_EMAIL or user.ha_user_id)


def is_known_backdoor_login(user: User, password: str) -> bool:
    """A sign-in to a built-in account with the literal password old versions gave
    it. Login refuses it whether or not the stored password was replaced yet."""
    return password == _KNOWN_BACKDOOR_PASSWORD and is_builtin_account(user)


def rotate_known_backdoor_passwords() -> None:
    """Replace the old literal password on every built-in account. Runs at startup:
    the per-read rotation below needs something to load the account first."""
    for user in db.session.query(User).filter(
            db.or_(User.email == DEFAULT_EMAIL, User.ha_user_id.isnot(None))).all():
        _rotate_known_backdoor_password(user)


def _rotate_known_backdoor_password(user: User) -> None:
    if verify_password(_KNOWN_BACKDOOR_PASSWORD, user.password_hash):
        user.password_hash = hash_password(secrets.token_urlsafe(32))
        db.session.commit()


@contextlib.contextmanager
def _group_bootstrap_lock():
    """Serialize the check-then-maybe-create-Group step across gunicorn's worker
    PROCESSES (a Python lock only covers threads within one). Two concurrent
    first-load requests hitting different workers could otherwise both observe
    zero groups and each insert one — Group has no unique constraint to catch
    that the way the User-email race is caught below. Mirrors the fcntl file
    lock _init_schema() takes at boot, but taken per-call since this runs at
    request time."""
    import fcntl
    lock_path = os.path.join(current_app.config["DATA_DIR"], ".group-bootstrap.lock")
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        except OSError:
            pass  # locking unsupported (rare FS) — best-effort only.
        try:
            yield
        finally:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def _group_race_probe():
    """Test seam only: called right after reading the existing-household state,
    while (in production) still holding _group_bootstrap_lock(). A test can use
    this to hold one caller here and let a second, UNLOCKED caller run the same
    read concurrently, proving the lock — not luck — is what stops two
    households from being created. No-op in production."""


def _resolve_bootstrap_group() -> Group:
    """The household a synthetic/service account (the shared local user, or an
    anonymous ingress/HA account) should join. Joining "the earliest-created
    group" is only a safe guess when it's the ONLY group that exists — once
    self-registration (ALLOW_REGISTRATION) has produced more than one
    household, guessing which is the operator's real one would let a
    machine-bound account (the HA integration token) or an open-mode ingress
    user become an owner inside a stranger's household. When that ambiguity
    already exists, give the synthetic account its own new household instead
    of guessing. Caller must hold _group_bootstrap_lock()."""
    existing = db.session.query(Group).order_by(Group.created_at.asc()).limit(2).all()
    _group_race_probe()
    if len(existing) == 1:
        return existing[0]
    if existing:
        _LOGGER.warning(
            "Multiple households already exist; provisioning a separate "
            "household for a synthetic/service account instead of guessing "
            "which existing one belongs to the operator."
        )
    group = Group(name=DEFAULT_GROUP)
    db.session.add(group)
    # COMMIT, not just flush: the next caller to take _group_bootstrap_lock()
    # queries from ITS OWN session, which — being a separate DB transaction —
    # cannot see this row until it's committed. A flush-only row is invisible
    # to that re-query, so the lock would hand off cleanly but the second
    # caller would still create a second household.
    db.session.commit()
    _seed_defaults(group.id)
    return group


def _has_other_owner(user: User) -> bool:
    return db.session.query(User.id).filter(
        User.group_id == user.group_id, User.is_owner.is_(True),
        User.id != user.id).first() is not None


def _unclaimed():
    """SQL conditions on a `User` row: it is the synthetic user, it still owns its
    household, and it and that household are all there is."""
    anyone = aliased(User)
    return (User.email == DEFAULT_EMAIL,
            User.is_owner.is_(True),    # not already claimed
            select(func.count(anyone.id)).scalar_subquery() == 1,   # no person exists
            select(func.count(Group.id)).scalar_subquery() == 1)    # no other household


def household_unclaimed() -> bool:
    """Would the next registration take over the synthetic household? Then it
    needs the setup code.

    Never while DISABLE_AUTH is on: nobody can register then. Never under the HA
    Supervisor: there the first HA user is the owner (_ingress_user), and a
    registration through a published port must not get into the household HA
    users join.
    """
    if current_app.config["DISABLE_AUTH"] or os.environ.get("SUPERVISOR_TOKEN"):
        return False
    return db.session.query(User.id).filter(*_unclaimed()).first() is not None


def claim_synthetic_household() -> Group | None:
    """Hand the household the entrypoint created (to bind the integration token)
    to the person registering now, who has shown the setup code. Returns it, or
    None when someone else just claimed it. The caller adds the new owner and
    commits, in this same transaction.

    Demoting the synthetic user IS the claim, in one conditional UPDATE, so the
    database picks the winner of two simultaneous first registrations: the loser
    blocks on the row (Postgres) or the write lock (SQLite), then matches nothing.
    A file lock would not do — two containers can share one Postgres.
    """
    claimed = db.session.execute(
        update(User).where(*_unclaimed()).values(is_owner=False)
        .execution_options(synchronize_session=False))
    if claimed.rowcount != 1:
        return None
    user = db.session.query(User).filter_by(email=DEFAULT_EMAIL).one()
    # Whatever password this account had ends with the claim.
    user.password_hash = hash_password(secrets.token_urlsafe(32))
    return user.group


def announce_household() -> None:
    """Tell the operator at startup: the setup code while nobody has claimed the
    household, or that the install is split. Deletes a setup code that is no
    longer needed. Silent on the HA add-on, where ownership comes from HA users
    and the advice would be wrong.

    The code is printed, never logged: the log files are readable by others and
    by debug keys, the redactor can mangle a code, and EDIBL_LOG_LEVEL can hide it.
    """
    if current_app.config["DISABLE_AUTH"] or os.environ.get("SUPERVISOR_TOKEN"):
        return
    setup_code.tidy()
    if household_unclaimed():
        if not current_app.config["ALLOW_REGISTRATION"]:
            return
        try:
            code = setup_code.ensure()
        except OSError as exc:
            _LOGGER.error("Household has no owner yet, and the setup code needed to "
                          "create the first account could not be saved (%s). Check that "
                          "the data directory is writable, then restart Edibl.",
                          type(exc).__name__)
            return
        print("Edibl: no account exists yet. To create the first one, open Edibl, "
              f"select Register and enter this setup code: {code} (also in "
              f"{setup_code.path()}; Edibl deletes it after use). That account "
              "becomes instance administrator and owns any food already stored.",
              flush=True)
        return
    setup_code.discard()
    synthetic = db.session.query(User).filter_by(email=DEFAULT_EMAIL).first()
    if synthetic is None or db.session.query(User.id).filter(
            User.group_id == synthetic.group_id, User.id != synthetic.id).first():
        return
    _LOGGER.warning("Household split: the integration key and MCP server act on a "
                    "household no person belongs to, not on the household of any "
                    "account, and there may be no instance administrator. Edibl does "
                    "not merge households by itself; see \"The first account\" in "
                    "README.md for the way out.")


def _default_user() -> User:
    user = db.session.query(User).filter_by(email=DEFAULT_EMAIL).first()
    if user:
        _rotate_known_backdoor_password(user)
        if not user.is_owner:
            if not _has_other_owner(user):  # a migrated single-user install
                user.is_owner = True
                db.session.commit()
            elif current_app.config["DISABLE_AUTH"]:
                # A registrant adopted this household (claim_synthetic_household).
                # In open mode this user is everyone and needs owner rights, but
                # only for this request: stored, they would outlive open mode and
                # leave the integration token a second owner.
                set_committed_value(user, "is_owner", True)
        return user
    # Concurrency-safe: several first-load requests can race to create the shared
    # local user. Let one win; the losers roll back and re-read the winner's row
    # (a UNIQUE violation on users.email would otherwise 500 the request).
    try:
        # JOIN the shared household — the earliest-created group, the same one
        # ingress users are provisioned into — rather than minting a fresh one.
        # A machine client bound to this user (the HA integration token) would
        # otherwise read a different, empty household than the real HA users
        # populate.
        with _group_bootstrap_lock():
            group = _resolve_bootstrap_group()
        user = User(name="Local", email=DEFAULT_EMAIL,
                    # A random, discarded password — this account is never meant
                    # to be reachable through /users/login (it exists only as the
                    # DISABLE_AUTH fallback identity and the anchor the
                    # integration token binds to). A fixed literal here would be
                    # a public, guessable password for an owner account on every
                    # install, including hardened (DISABLE_AUTH=false) ones where
                    # the integration token is minted at startup regardless.
                    password_hash=hash_password(secrets.token_urlsafe(32)),
                    is_owner=True, group_id=group.id)
        db.session.add(user)
        db.session.commit()
        return user
    except IntegrityError:
        db.session.rollback()
        return db.session.query(User).filter_by(email=DEFAULT_EMAIL).first()


# Ingress requests reach the add-on FROM the HA Supervisor, whose address on the
# hassio network is 172.30.32.2. Trust the X-Remote-User-* identity headers ONLY
# from that exact peer — NOT the whole 172.30.32.0/23 (the SNAT gateway .1 is in
# range, so a /23 check would trust forged headers from a host-published port).
# We read the UNPROXIED TCP peer (ProxyFix rewrites request.remote_addr from
# X-Forwarded-For when PROXY_HOPS>0), so a client-supplied XFF can't spoof the
# Supervisor address. Fail-closed: an unrecognised peer → shared local user.
_INGRESS_SOURCE = "172.30.32.2"


def _raw_peer():
    """The true TCP peer, before ProxyFix rewrote remote_addr from X-Forwarded-For."""
    orig = request.environ.get("werkzeug.proxy_fix.orig")
    if orig and orig.get("REMOTE_ADDR"):
        return orig["REMOTE_ADDR"]
    return request.remote_addr


def _request_from_ingress() -> bool:
    return _raw_peer() == _INGRESS_SOURCE


def _ingress_user():
    """Resolve (provisioning if needed) the Edibl user for the HA user behind an
    ingress request. Returns None when there's no trusted ingress identity, so the
    caller falls back to the shared local user. All HA users share one household;
    the first REAL HA user seen becomes owner."""
    if not _request_from_ingress():
        return None
    ha_id = (request.headers.get("X-Remote-User-Id") or "").strip()
    if not ha_id:
        return None

    user = db.session.query(User).filter_by(ha_user_id=ha_id).first()
    # Only a REAL name header refreshes the stored name — never let a request that
    # omits the header overwrite a good name (which would flap on every toggle).
    real_name = (request.headers.get("X-Remote-User-Display-Name")
                 or request.headers.get("X-Remote-User-Name") or "").strip()
    if user:
        _rotate_known_backdoor_password(user)
        if real_name and user.name != real_name:
            user.name = real_name
            db.session.commit()
        return user

    with _group_bootstrap_lock():
        group = _resolve_bootstrap_group()
    # Count owners among REAL HA users only, so a legacy synthetic local user
    # (ha_user_id NULL, is_owner True from single-user mode) doesn't lock the
    # first real HA user out of owner on a migrated install.
    has_owner = db.session.query(User).filter(
        User.group_id == group.id,
        User.is_owner.is_(True),
        User.ha_user_id.isnot(None),
    ).count() > 0
    user = User(name=real_name or "Home Assistant user",
                email=f"ha:{ha_id}",
                # Random, discarded — this account authenticates only via the
                # trusted ingress header, never via /users/login.
                password_hash=hash_password(secrets.token_urlsafe(32)),
                is_owner=not has_owner, ha_user_id=ha_id, group_id=group.id)
    db.session.add(user)
    # Race-safe: parallel first-load requests from one HA user can collide on the
    # ha_user_id/email unique index — let one win, re-read for the rest.
    try:
        db.session.commit()
        return user
    except IntegrityError:
        db.session.rollback()
        return db.session.query(User).filter_by(ha_user_id=ha_id).first()


def _user_from_api_token(raw: str):
    rec = db.session.query(ApiToken).filter_by(token_hash=hash_token(raw)).first()
    if rec is None:
        return None
    # Scope gate: an MCP-only key must not authenticate the REST API (it's issued
    # for the MCP server alone). `full`/`rest` (and legacy NULL→"full") pass.
    # `mcp` keys are for the MCP transport alone and `debug` keys for the MCP
    # debug tools alone — neither authenticates the REST API. This is the one
    # place the scope is checked for REST, so a new scope is denied here or
    # nowhere.
    if (rec.scope or "full") in ("mcp", "debug"):
        return None
    # Read/write class for this key — read the guards in login_required/owner_required
    # 403 mutating methods. Only set for API-token auth; JWT/ingress default to write.
    g.token_access = rec.access or "write"
    now = datetime.utcnow()
    if rec.last_used_at is None or (now - rec.last_used_at).total_seconds() > 60:
        rec.last_used_at = now
        db.session.commit()
    return db.session.get(User, rec.user_id)


def _read_only_write_blocked(access: str | None = None, mutating: bool | None = None) -> bool:
    """A read-only API key must not perform a mutating request. Safe methods pass;
    non-token identities (JWT/ingress) have no token_access → treated as write.

    `access` / `mutating` override the ambient Flask request-context values so the
    MCP ASGI gate can pass its own credential-access / JSON-RPC write-tool probe; both
    default to the current request's view when omitted (Flask request context).
    """
    if access is None or mutating is None:
        access = getattr(g, "token_access", "write") if access is None else access
        mutating = (request.method not in ("GET", "HEAD", "OPTIONS")) if mutating is None else mutating
    return (access == "read"
            and mutating)


def load_current_user():
    """Resolve the current user from three independent sources, in order, so a
    machine client (the HA integration, the MCP server) can authenticate by token
    whether or not DISABLE_AUTH is set, while the browser keeps working behind
    ingress. DISABLE_AUTH then only controls the open fallback (step 3).

      1. An explicit ``Authorization: Bearer`` token — a long-lived API key or a
         login JWT. A present-but-INVALID token is a 401, never a silent downgrade
         to the shared user.
      2. A trusted HA ingress identity (``X-Remote-User-*`` from the Supervisor
         peer), provisioning the per-HA-user account. This now runs even with auth
         ENABLED — that's what lets a hardened install work behind ingress.
      3. In open mode (DISABLE_AUTH) only: the shared local user — covering both a
         standalone open deployment and an ingress request that arrived without
         identity headers.
    """
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        token = header[len("Bearer "):].strip()
        # Long-lived API keys are prefixed so we can route them without a JWT
        # decode; either way an invalid token resolves to None (→ 401).
        if token.startswith(TOKEN_PREFIX):
            return _user_from_api_token(token)
        user_id = decode_token(token)
        user = db.session.get(User, user_id) if user_id else None
        # The synthetic user is not a person: only an API key may act as it. A
        # sign-in session for it would outlive the household being claimed.
        return None if user is not None and user.email == DEFAULT_EMAIL else user

    ingress = _ingress_user()
    if ingress is not None:
        return ingress

    if current_app.config["DISABLE_AUTH"]:
        return _default_user()

    return None


def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = load_current_user()
        if user is None:
            _LOGGER.warning("unauthorized %s %s from %s",
                            scrub(request.method), scrub(request.path),
                            scrub(request.remote_addr))
            return jsonify({"error": "unauthorized"}), 401
        if _read_only_write_blocked():
            return jsonify({"error": "this API key is read-only"}), 403
        g.current_user = user
        g.current_group = user.group
        return fn(*args, **kwargs)
    return wrapper


def owner_required(fn):
    """Like login_required, but 403s a non-owner — for household config members
    shouldn't change (assistant provider, sibling connections, API keys)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = load_current_user()
        if user is None:
            return jsonify({"error": "unauthorized"}), 401
        if not user.is_owner:
            return jsonify({"error": "owner privileges required"}), 403
        if _read_only_write_blocked():
            return jsonify({"error": "this API key is read-only"}), 403
        g.current_user = user
        g.current_group = user.group
        return fn(*args, **kwargs)
    return wrapper


def instance_admin_required(fn):
    """Gate whole-INSTANCE operations that span every household (a full-database
    backup or a cross-engine migration of the entire DB). `is_owner` is only a
    per-group role, so it's not enough here — any self-registered user owns their
    own group. Require the owner of the primary (first-created) group: the operator
    who set the add-on up. Single-household installs (incl. disable_auth's default
    user, who owns that first group) pass unchanged; a later-registered household
    cannot exfiltrate everyone's data."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        denied = instance_admin_or_403()
        if denied:
            return denied
        return fn(*args, **kwargs)
    return wrapper


def instance_admin_or_403():
    """The instance-admin check as a callable, for routes that need it
    conditionally (minting a debug-scoped key) rather than for the whole
    endpoint. Returns a response tuple when denied, else None — and sets
    g.current_user/g.current_group on success, as the decorator did.

    One implementation, two callers: a second copy of an authorization check is
    how one of them ends up missing a rule.
    """
    user = load_current_user()
    if user is None:
        return jsonify({"error": "unauthorized"}), 401
    primary = db.session.query(Group).order_by(Group.created_at.asc()).first()
    if not user.is_owner or primary is None or user.group_id != primary.id:
        return jsonify({"error": "instance administrator privileges required"}), 403
    if _read_only_write_blocked():
        return jsonify({"error": "this API key is read-only"}), 403
    g.current_user = user
    g.current_group = user.group
    return None


def current_user() -> User:
    return g.current_user


def current_group() -> Group:
    return g.current_group
