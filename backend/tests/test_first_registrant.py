"""The first person to register takes over the household the entrypoint made.

A standalone install with auth and MCP on mints the integration token BEFORE
anyone registers, which creates a household whose only member is the synthetic
`local@edibl` user. The first registrant must join that household as its owner —
otherwise MCP acts on an empty household and nobody is instance admin.

Every test boots in entrypoint order: create_app + mint in one app (the schema
one-shot), then a second create_app on the same data dir (gunicorn).
"""
import logging
import threading

import httpx
import pytest

import edibl_mcp
from app import create_app
from app.auth import DEFAULT_EMAIL, hash_password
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


def _register(app, email, **extra):
    return app.test_client().post(
        "/api/v1/users/register",
        json={"email": email, "password": PW, "name": email, **extra})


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
    # An old install's synthetic row can still hold the literal "unused": the
    # boot path reuses a live token without re-reading (and healing) the user.
    app = boot()
    with app.app_context():
        u = db.session.query(User).filter_by(email=DEFAULT_EMAIL).one()
        u.password_hash = hash_password("unused")
        db.session.commit()
    _join(app, "op@x.test")
    r = app.test_client().post("/api/v1/users/login",
                               json={"email": DEFAULT_EMAIL, "password": "unused"})
    assert r.status_code == 401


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


def test_a_failed_registration_does_not_spend_the_claim(boot, monkeypatch):
    app = boot()
    from app.api import users

    def boom(_pw):
        raise RuntimeError("after the claim, before the commit")
    with monkeypatch.context() as m:
        m.setattr(users, "hash_password", boom)
        assert _register(app, "op@x.test").status_code == 500
    assert _is_instance_admin(_join(app, "op@x.test"))


# --- the race ----------------------------------------------------------------

def test_two_simultaneous_first_registrations_one_adopts(boot, monkeypatch):
    """Hold the first request between its claim and its commit while a second
    one runs: the second must wait for it and then find the claim spent."""
    app = boot()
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

    def go(email):
        codes[email] = _register(app, email).status_code
    a = threading.Thread(target=go, args=("a@x.test",))
    b = threading.Thread(target=go, args=("b@x.test",))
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
    assert _register(boot(ALLOW_REGISTRATION=False), "op@x.test").status_code == 403
    assert _is_instance_admin(_join(boot(), "op@x.test"))   # turned on later


def test_no_adoption_while_auth_is_disabled(boot):
    # In open mode any visitor could otherwise plant a login that owns the
    # household once auth is switched on.
    app = boot(DISABLE_AUTH=True)
    shared = _gid(app.test_client())
    assert _gid(_join(app, "visitor@x.test")) != shared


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
    assert _gid(_join(app, "lan@x.test")) != shared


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


def test_an_already_split_install_is_named_at_startup(boot, caplog):
    app = boot()
    with app.app_context():                      # what the old register() left
        g = Group(name="Household")
        db.session.add(g)
        db.session.flush()
        db.session.add(User(name="Op", email="op@x.test", is_owner=True,
                            password_hash=hash_password(PW), group_id=g.id))
        db.session.commit()
    lines = _boot_warnings(boot, caplog)
    assert lines and all("split" in line for line in lines)
    assert not _boot_warnings(boot, caplog, DISABLE_AUTH=True)


def test_unclaimed_household_with_data_is_named_at_startup(boot, caplog):
    app = boot()
    assert not _boot_warnings(boot, caplog)      # empty: nothing to protect yet
    _token_client(app).post("/api/v1/stock", json={"name": "Rice", "quantity": 1,
                                                   "unit": "kg"})
    lines = _boot_warnings(boot, caplog)
    assert lines and all("first account" in line for line in lines)
    assert not _boot_warnings(boot, caplog, ALLOW_REGISTRATION=False)
    _join(app, "op@x.test")
    assert not _boot_warnings(boot, caplog)      # claimed


def test_no_household_warning_on_the_home_assistant_addon(boot, caplog, monkeypatch):
    app = boot()
    monkeypatch.setenv("SUPERVISOR_TOKEN", "x")
    _token_client(app).post("/api/v1/stock", json={"name": "Rice", "quantity": 1,
                                                   "unit": "kg"})
    assert not _boot_warnings(boot, caplog)      # unclaimed, with data
    _join(app, "lan@x.test")
    assert not _boot_warnings(boot, caplog)      # split


def test_split_way_out_recovers_food_from_either_side(boot):
    """The README's steps: /export works with the integration key as well as a
    login, and /import adds to what the account already has."""
    app = boot(DISABLE_AUTH=True)
    app.test_client().post("/api/v1/stock", json={"name": "Rice", "quantity": 1,
                                                  "unit": "kg"})
    op = _join(app, "op@x.test")                 # registered while open: split
    op.post("/api/v1/stock", json={"name": "Milk", "quantity": 1, "unit": "count"})
    dump = _token_client(app).get("/api/v1/export").get_json()
    assert op.post("/api/v1/import", json=dump).status_code == 200
    assert sorted(_stock(op)) == ["Milk", "Rice"]


def test_two_ordinary_households_do_not_warn(boot, caplog):
    app = boot()
    _join(app, "op@x.test")
    _join(app, "other@x.test")
    assert not _boot_warnings(boot, caplog)
