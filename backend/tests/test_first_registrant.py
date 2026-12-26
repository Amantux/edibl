"""The first person to register, with the operator's setup code, takes over the
household the entrypoint made.

A standalone install with auth and MCP on mints the integration token BEFORE
anyone registers, which creates a household whose only member is the synthetic
`local@edibl` user. The first registrant must join that household as its owner —
otherwise MCP acts on an empty household and nobody is instance admin.

Every test boots in entrypoint order: create_app + mint in one app (the schema
one-shot), then a second create_app on the same data dir (gunicorn).
"""
import logging
import os
import re
import stat
import threading

import httpx
import pytest

import edibl_mcp
from app import create_app, setup_code
from app.auth import DEFAULT_EMAIL, create_token, hash_password, verify_password
from app.config import Config
from app.extensions import db
from app.integration_token import ensure_integration_token
from app.models import Group, User
from test_mcp_household import _mint, _run_guard

PW = "password"
INGRESS = {"REMOTE_ADDR": "172.30.32.2"}


@pytest.fixture()
def boot(tmp_path, monkeypatch):
    """boot(mint=True, **config) -> the app gunicorn would serve."""
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)

    def _app(**config):
        attrs = {"DATA_DIR": str(tmp_path),
                 "DATABASE_URL": f"sqlite:///{tmp_path}/test.db",
                 "DISABLE_AUTH": False, "RATELIMIT_ENABLED": False, "PROXY_HOPS": 0,
                 "SECRET_KEY": "test-secret-key-that-is-long-enough-32b",
                 "WORKER_ENABLED": False, **config}
        return create_app(type("TestConfig", (Config,), attrs))

    def _boot(mint=True, **config):
        app = _app(**config)
        if mint:
            assert ensure_integration_token(app)
        return _app(**config)
    return _boot


def _code(app):
    """The setup code an operator would read from the data dir, or None."""
    try:
        with open(os.path.join(app.config["DATA_DIR"], setup_code.FILENAME)) as fh:
            return fh.read().strip()
    except FileNotFoundError:
        return None


def _register(app, email, **extra):
    """Register as the operator: with the setup code, whenever there is one."""
    return app.test_client().post(
        "/api/v1/users/register",
        json={"email": email, "password": PW, "name": email,
              "setupCode": _code(app), **extra})


def _code_required(app):
    return app.test_client().get("/api/v1/users/register/status").get_json()


def _counts(app):
    with app.app_context():
        return db.session.query(Group).count(), db.session.query(User).count()


def _login(app, email):
    c = app.test_client()
    r = c.post("/api/v1/users/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.get_json()
    c.environ_base["HTTP_AUTHORIZATION"] = r.get_json()["token"]
    return c


def _join(app, email, **extra):
    r = _register(app, email, **extra)
    assert r.status_code == 201, r.get_json()
    return _login(app, email)


def _token_client(app):
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {ensure_integration_token(app)}"
    return c


def _gid(client):
    return client.get("/api/v1/users/self").get_json()["item"]["groupId"]


def _stock(client):
    return [s["product"]["name"] for s in client.get("/api/v1/stock").get_json()["items"]]


def _is_instance_admin(client):
    return client.get("/api/v1/export/backup.db").status_code == 200


@pytest.fixture()
def sidecar(monkeypatch):
    """Point the MCP sidecar at the app, holding the real integration token."""
    opened = []

    def _connect(app):
        http = httpx.Client(
            transport=httpx.WSGITransport(app=app),
            base_url="http://testserver/api/v1", timeout=15,
            headers={"Authorization": f"Bearer {ensure_integration_token(app)}"})
        opened.append(http)
        monkeypatch.setattr(edibl_mcp, "_app", app)
        monkeypatch.setattr(edibl_mcp, "_HTTP", http)
        monkeypatch.setattr(edibl_mcp, "_OUTBOUND_GROUP_ID", None)
        monkeypatch.setattr(edibl_mcp, "_OUTBOUND_RETRY_AT", 0.0)
    yield _connect
    for http in opened:
        http.close()


# --- (a) MCP and the integration token act on the operator's household -------

def test_mcp_sees_the_operators_stock_and_accepts_their_key(boot, sidecar):
    app = boot()
    sidecar(app)
    op = _join(app, "op@x.test")
    assert op.post("/api/v1/stock", json={"name": "Milk", "quantity": 1,
                                          "unit": "count"}).status_code == 201

    assert _stock(_token_client(app)) == ["Milk"]
    assert "Milk" in str(edibl_mcp._get("/stock"))
    for scope in ("mcp", "full"):
        assert _run_guard(_mint(op, scope), "whats_in_stock") == (200, True)


# --- (b) the operator is instance admin --------------------------------------

def test_operator_passes_every_instance_admin_gate(boot):
    op = _join(boot(), "op@x.test")
    assert op.get("/api/v1/export/backup.db").status_code == 200
    # 400 = past the gate, refused for the missing targetUrl.
    assert op.post("/api/v1/migrate/postgres", json={}).status_code == 400
    assert op.delete("/api/v1/assistant/usage").status_code == 200
    assert op.post("/api/v1/tokens", json={"scope": "debug"}).status_code == 201


def test_registration_reuses_the_household_and_honours_a_given_name(boot):
    app = boot()
    _join(app, "op@x.test", groupName="The Smiths")
    with app.app_context():
        assert [g.name for g in db.session.query(Group).all()] == ["The Smiths"]


# --- later registrants are isolated ------------------------------------------

def test_second_registrant_gets_their_own_household(boot, sidecar):
    app = boot()
    sidecar(app)
    op = _join(app, "op@x.test")
    op.post("/api/v1/stock", json={"name": "Milk", "quantity": 1, "unit": "count"})
    other = _join(app, "other@x.test")

    assert _gid(other) != _gid(op)
    assert _stock(other) == []
    assert not _is_instance_admin(other)
    assert _is_instance_admin(op)
    assert _run_guard(_mint(other, "mcp"), "whats_in_stock") == (401, False)


# --- the synthetic user afterwards -------------------------------------------

def test_synthetic_user_is_demoted_but_its_token_still_works(boot):
    app = boot()
    op = _join(app, "op@x.test")
    tok = _token_client(app)
    assert tok.get("/api/v1/ha/sensors").status_code == 200
    assert tok.post("/api/v1/stock", json={"name": "Eggs", "quantity": 6,
                                           "unit": "count"}).status_code == 201
    assert _stock(op) == ["Eggs"]
    # Not a competing owner: no owner-only or instance-admin surface.
    assert tok.get("/api/v1/tokens").status_code == 403
    assert not _is_instance_admin(tok)


def test_reminting_a_lost_token_does_not_promote_the_synthetic_user(boot, tmp_path):
    app = boot()
    op = _join(app, "op@x.test")
    (tmp_path / ".integration_token").unlink()
    tok = _token_client(app)
    assert _gid(tok) == _gid(op)
    assert tok.get("/api/v1/tokens").status_code == 403


def test_adoption_kills_the_old_backdoor_password(boot):
    # Asserts on the stored hash: login refuses this password by itself.
    app = boot()
    with app.app_context():
        u = db.session.query(User).filter_by(email=DEFAULT_EMAIL).one()
        u.password_hash = hash_password("unused")
        db.session.commit()
    _join(app, "op@x.test")
    with app.app_context():
        u = db.session.query(User).filter_by(email=DEFAULT_EMAIL).one()
        assert not verify_password("unused", u.password_hash)


def test_no_sign_in_session_acts_as_the_synthetic_user(boot):
    # A session issued before the claim must not read the new owner's food; the
    # integration key, which is not a session, must.
    app = boot()
    with app.app_context():
        session = create_token(db.session.query(User).one())
    _join(app, "op@x.test")
    r = app.test_client().get("/api/v1/stock",
                              headers={"Authorization": f"Bearer {session}"})
    assert r.status_code == 401
    assert _token_client(app).get("/api/v1/stock").status_code == 200


# --- the setup code ----------------------------------------------------------

@pytest.mark.parametrize("supplied", [None, "", "AAAA-AAAA-AAAA-AAAA", 7, ["x"]])
def test_without_the_code_nothing_is_claimed_or_created(boot, supplied):
    app = boot()
    before = _counts(app)
    r = _register(app, "stranger@x.test", setupCode=supplied)
    assert r.status_code == 403
    assert "container log" in r.get_json()["error"]
    assert _counts(app) == before                 # no split household either
    assert _is_instance_admin(_join(app, "op@x.test"))   # the code still works


def test_code_is_private_forgiving_to_type_and_used_once(boot):
    app = boot()
    code = _code(app)
    path = os.path.join(app.config["DATA_DIR"], setup_code.FILENAME)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert len(code) == 16
    typed = f" {code[:4]}-{code[4:8]} {code[8:]} ".lower()
    assert _register(app, "op@x.test", setupCode=typed).status_code == 201
    left = [f for f in os.listdir(app.config["DATA_DIR"]) if f.startswith(".setup_code")]
    assert left == []


def test_code_survives_a_restart_and_a_leftover_is_removed(boot, tmp_path):
    app = boot()
    code = _code(app)
    assert _code(boot(mint=False)) == code
    _join(app, "op@x.test")
    (tmp_path / setup_code.FILENAME).write_text(code)
    assert _code(boot(mint=False)) is None


def test_an_empty_code_file_never_matches_and_is_replaced(boot, tmp_path):
    app = boot()
    (tmp_path / setup_code.FILENAME).write_text("")
    assert _register(app, "x@x.test", setupCode="").status_code == 403
    assert len(_code(boot(mint=False))) == 16


def test_startup_removes_dead_codes_and_restores_the_file_mode(boot, tmp_path):
    app = boot()
    code, path = _code(app), tmp_path / setup_code.FILENAME
    dead = tmp_path / f"{setup_code.FILENAME}.abc123.claimed"
    dead.write_text("AAAA")
    path.chmod(0o644)
    assert _code(boot(mint=False)) == code
    assert not dead.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_code_that_cannot_be_taken_is_explained(boot, monkeypatch):
    app = boot()
    before = _counts(app)

    def refuse(*_a):
        raise PermissionError(13, "nope", "/data/secret-path")
    with monkeypatch.context() as m:
        m.setattr(setup_code.os, "rename", refuse)
        r = _register(app, "op@x.test")
    assert r.status_code == 503
    assert "data directory" in r.get_json()["error"]
    assert "secret-path" not in r.get_data(as_text=True)
    assert _counts(app) == before
    assert _is_instance_admin(_join(app, "op@x.test"))


def test_guesses_are_rate_limited(boot):
    from app.extensions import limiter
    app = boot(RATELIMIT_ENABLED=True)
    try:
        limiter.reset()
        got = [_register(app, "x@x.test", setupCode="NOPE").status_code for _ in range(6)]
        assert got == [403] * 5 + [429]
        assert _register(app, "x@x.test").status_code == 429      # even the right one
    finally:
        limiter.reset()
        limiter.enabled = False


def test_status_says_only_whether_a_code_is_needed(boot):
    app = boot()
    assert _code_required(app) == {"setupCodeRequired": True}
    _join(app, "op@x.test")
    assert _code_required(app) == {"setupCodeRequired": False}
    assert _register(app, "other@x.test", setupCode=None).status_code == 201


def test_no_claim_without_the_code_even_if_the_household_turns_claimable(boot, monkeypatch):
    # The check and the claim are separate statements; the claim must not trust
    # that nothing changed in between.
    app = boot()
    shared = _gid(_token_client(app))
    monkeypatch.setattr("app.api.users.household_unclaimed", lambda: False)
    r = _register(app, "x@x.test", setupCode=None)
    assert r.get_json()["groupId"] != shared


def test_a_second_request_cannot_share_a_code_in_use(boot, monkeypatch):
    app = boot()
    code, before = _code(app), _counts(app)
    monkeypatch.setattr(setup_code, "take", lambda: None)
    assert _register(app, "b@x.test", setupCode=code).status_code == 409
    assert _counts(app) == before


# --- what a request must look like -------------------------------------------

@pytest.mark.parametrize("path", ["register", "login"])
def test_a_body_not_declared_as_json_is_refused(boot, path):
    app = boot()
    body = ('{"email": "op@x.test", "password": "password", "setupCode": "%s"}'
            % _code(app))
    before = _counts(app)
    r = app.test_client().post(f"/api/v1/users/{path}", data=body,
                               content_type="text/plain")
    assert r.status_code == 415
    assert _counts(app) == before


def test_another_site_gets_no_permission_to_send_json(boot):
    r = boot().test_client().options("/api/v1/users/register", headers={
        "Origin": "https://evil.test", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type"})
    assert "Access-Control-Allow-Origin" not in r.headers


# --- each precondition -------------------------------------------------------

def test_nobody_can_register_as_the_synthetic_user(boot):
    # Otherwise a person's own household would look synthetic, and the next
    # registrant would be handed it.
    app = boot(mint=False)
    assert _register(app, "Local@Edibl ").status_code == 422


def test_household_with_another_member_is_not_adopted(boot):
    app = boot()
    with app.app_context():
        gid = db.session.query(Group.id).scalar()
        db.session.add(User(name="H", email="h@x.test", password_hash="x",
                            is_owner=False, group_id=gid))
        db.session.commit()
    assert _gid(_join(app, "op@x.test")) != gid


def test_not_adopted_when_a_second_household_exists(boot):
    app = boot()
    with app.app_context():
        gid = db.session.query(Group.id).scalar()
        db.session.add(Group(name="Someone's"))
        db.session.commit()
    assert _gid(_join(app, "op@x.test")) != gid


def test_a_spent_claim_cannot_be_used_again(boot):
    # is_owner on the synthetic user IS the claim. On Postgres a concurrent
    # loser re-checks only this row, so the flag alone must be enough to refuse.
    app = boot()
    with app.app_context():
        u = db.session.query(User).one()
        gid, u.is_owner = u.group_id, False
        db.session.commit()
    assert _gid(_join(app, "op@x.test")) != gid


def test_a_household_owned_by_one_person_is_not_adopted(boot):
    app = boot(mint=False)
    first = _join(app, "first@x.test")
    assert _gid(_join(app, "second@x.test")) != _gid(first)


def test_a_failed_registration_does_not_spend_the_claim_or_the_code(boot, monkeypatch):
    app = boot()
    code = _code(app)
    from app.api import users

    def boom(_pw):
        raise RuntimeError("after the claim, before the commit")
    with monkeypatch.context() as m:
        m.setattr(users, "hash_password", boom)
        assert _register(app, "op@x.test").status_code == 500
    assert _code(app) == code
    assert _is_instance_admin(_join(app, "op@x.test"))


# --- the race ----------------------------------------------------------------

def test_two_simultaneous_first_registrations_one_adopts(boot, monkeypatch, tmp_path):
    """Two containers share one database, so each has a valid code of its own.
    Hold the first request between its claim and its commit while the second
    runs: the second must wait for it and then find the claim spent."""
    app = boot()
    other = boot(DATA_DIR=str(tmp_path / "second"))
    assert _code(app) and _code(other) and _code(app) != _code(other)
    from app.api import users
    first_claimed, second_sent = threading.Event(), threading.Event()
    real = users.hash_password

    def held(pw):
        if not first_claimed.is_set():
            first_claimed.set()
            second_sent.wait(5)
            threading.Event().wait(0.5)      # let the second reach the database
        return real(pw)
    monkeypatch.setattr(users, "hash_password", held)

    codes = {}

    def go(which, email):
        codes[email] = _register(which, email).status_code
    a = threading.Thread(target=go, args=(app, "a@x.test"))
    b = threading.Thread(target=go, args=(other, "b@x.test"))
    a.start()
    assert first_claimed.wait(5)
    b.start()
    second_sent.set()
    a.join(20)
    b.join(20)

    assert codes == {"a@x.test": 201, "b@x.test": 201}
    ca, cb, tok = _login(app, "a@x.test"), _login(app, "b@x.test"), _token_client(app)
    assert _gid(ca) != _gid(cb)
    assert _gid(ca) == _gid(tok)
    assert [_is_instance_admin(ca), _is_instance_admin(cb)] == [True, False]


# --- configurations ----------------------------------------------------------

def test_registration_disabled_leaves_the_household_unclaimed(boot):
    app = boot(ALLOW_REGISTRATION=False)
    assert _code(app) is None                    # no use printing one
    assert _code_required(app) == {"setupCodeRequired": False}

    on = boot()                                  # turned on later
    off = boot(ALLOW_REGISTRATION=False)         # and off again: a code exists
    assert _code(off)
    r = _register(off, "op@x.test")
    assert (r.status_code, r.get_json()["error"]) == (403, "registration disabled")
    assert _is_instance_admin(_join(on, "op@x.test"))


@pytest.mark.parametrize("used_before", [False, True])
def test_nobody_can_register_while_auth_is_disabled(boot, used_before):
    # In open mode a visitor could otherwise plant a login that owns the food, or
    # a second household that stops the operator from ever claiming it.
    app = boot(mint=False, DISABLE_AUTH=True)
    if used_before:
        _gid(app.test_client())                 # creates the shared household
    before = _counts(app)
    r = _register(app, "visitor@x.test")
    assert r.status_code == 403
    assert "sign-in is turned off" in r.get_json()["error"]
    assert _counts(app) == before
    assert _code_required(app) == {"setupCodeRequired": False}
    assert _is_instance_admin(_join(boot(), "op@x.test"))


def test_switching_auth_on_hands_over_the_open_mode_household(boot):
    app = boot(mint=False, DISABLE_AUTH=True)
    assert app.test_client().post("/api/v1/stock", json={
        "name": "Rice", "quantity": 1, "unit": "kg"}).status_code == 201

    app = boot()                                # DISABLE_AUTH=false from now on
    op = _join(app, "op@x.test")
    assert _stock(op) == ["Rice"]
    assert _is_instance_admin(op)


def test_switching_auth_off_again_keeps_open_mode_usable(boot):
    op_gid = _gid(_join(boot(), "op@x.test"))
    open_client = boot(DISABLE_AUTH=True).test_client()
    assert _gid(open_client) == op_gid
    assert open_client.get("/api/v1/tokens").status_code == 200   # owner surface
    assert open_client.post("/api/v1/tokens", json={"scope": "debug"}).status_code == 201

    # ...and that does not outlive open mode.
    tok = _token_client(boot())
    assert tok.get("/api/v1/tokens").status_code == 403
    assert not _is_instance_admin(tok)


def test_home_assistant_addon_is_unchanged(boot, monkeypatch):
    # There the owner is the first HA user; a registration on a published port
    # must not get into the household HA users are about to join.
    app = boot()
    monkeypatch.setenv("SUPERVISOR_TOKEN", "x")
    shared = _gid(_token_client(app))
    assert _code_required(app) == {"setupCodeRequired": False}
    r = _register(app, "lan@x.test", setupCode=None)
    assert r.status_code == 201 and r.get_json()["groupId"] != shared


def test_first_ha_user_still_owns_the_shared_household(boot, monkeypatch):
    app = boot()
    monkeypatch.setenv("SUPERVISOR_TOKEN", "x")
    me = app.test_client().get("/api/v1/me", headers={"X-Remote-User-Id": "ha-1"},
                               environ_overrides=INGRESS).get_json()
    assert me["isOwner"] is True


# --- startup warnings --------------------------------------------------------

def _boot_warnings(boot, caplog, **config):
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="edibl"):
        boot(mint=False, **config)
    return [r.getMessage() for r in caplog.records if "ousehold" in r.getMessage()]


def _split(app):
    """What registering used to leave: the operator in a second household."""
    with app.app_context():
        g = Group(name="Household")
        db.session.add(g)
        db.session.flush()
        db.session.add(User(name="Op", email="op@x.test", is_owner=True,
                            password_hash=hash_password(PW), group_id=g.id))
        db.session.commit()


def test_an_already_split_install_is_named_at_startup(boot, caplog):
    _split(boot())
    lines = _boot_warnings(boot, caplog)
    assert lines and all("split" in line for line in lines)
    assert not _boot_warnings(boot, caplog, DISABLE_AUTH=True)


def _printed_codes(boot, capfd, **config):
    capfd.readouterr()
    boot(mint=False, **config)
    out, err = capfd.readouterr()
    assert "setup code:" not in err              # printed, not logged
    return re.findall(r"setup code: ([A-Z2-9-]+) ", out)


def test_startup_prints_the_code_while_the_household_is_unclaimed(boot, capfd):
    app = boot()
    shown = _printed_codes(boot, capfd)          # even with nothing stored yet
    assert shown and {c.replace("-", "") for c in shown} == {_code(app)}
    assert _printed_codes(boot, capfd, LOG_LEVEL="ERROR")
    assert not _printed_codes(boot, capfd, ALLOW_REGISTRATION=False)
    assert not _printed_codes(boot, capfd, DISABLE_AUTH=True)
    _join(app, "op@x.test")
    assert not _printed_codes(boot, capfd)       # claimed


def test_the_code_is_never_logged(boot, caplog, tmp_path):
    # Log files are readable by other users and through debug keys.
    with caplog.at_level(logging.DEBUG):
        app = boot()
        _register(app, "x@x.test", setupCode="NOPE")
    code = _code(app)
    logs = [r.getMessage() for r in caplog.records]
    logs += [f.read_text() for f in (tmp_path / "logs").glob("*")]
    assert logs
    assert not [line for line in logs if code in line.replace("-", "")]


def test_startup_survives_a_data_dir_that_cannot_hold_the_code(boot, caplog, monkeypatch):
    def refuse():
        raise PermissionError(13, "nope")
    boot()
    with monkeypatch.context() as m:
        m.setattr(setup_code, "ensure", refuse)
        lines = _boot_warnings(boot, caplog)
    assert lines and all("could not be saved (PermissionError)" in line for line in lines)


def test_nothing_is_announced_on_the_home_assistant_addon(boot, caplog, capfd, monkeypatch):
    app = boot()
    monkeypatch.setenv("SUPERVISOR_TOKEN", "x")
    _token_client(app).post("/api/v1/stock", json={"name": "Rice", "quantity": 1,
                                                   "unit": "kg"})
    assert not _printed_codes(boot, capfd)       # unclaimed, with data
    _join(app, "lan@x.test")
    assert not _boot_warnings(boot, caplog)      # split


def test_split_way_out_recovers_food_from_either_side(boot):
    """The README's steps: /export works with the integration key as well as a
    login, and /import adds to what the account already has."""
    app = boot()
    _token_client(app).post("/api/v1/stock", json={"name": "Rice", "quantity": 1,
                                                   "unit": "kg"})
    _split(app)
    op = _login(app, "op@x.test")
    op.post("/api/v1/stock", json={"name": "Milk", "quantity": 1, "unit": "count"})
    dump = _token_client(app).get("/api/v1/export").get_json()
    assert op.post("/api/v1/import", json=dump).status_code == 200
    assert sorted(_stock(op)) == ["Milk", "Rice"]


def test_two_ordinary_households_do_not_warn(boot, caplog):
    app = boot()
    _join(app, "op@x.test")
    _join(app, "other@x.test")
    assert not _boot_warnings(boot, caplog)
