import logging

from flask import Blueprint, request, jsonify, current_app

from .. import setup_code
from ..extensions import db, limiter
from ..models import User, Group
from ..auth import (DEFAULT_EMAIL, claim_synthetic_household, household_unclaimed,
                    login_required, current_user, hash_password, verify_password,
                    create_token, is_known_backdoor_login)
from ..logsafe import mask_email, scrub

bp = Blueprint("users", __name__)
_LOGGER = logging.getLogger("edibl.auth")
_DUMMY_HASH = hash_password("this-is-not-a-real-password")


@bp.get("/me")
@login_required
def me():
    """The current user + role, so the UI can gate owner-only surfaces. Behind HA
    ingress this reflects the signed-in HA user; the server still enforces roles."""
    u = current_user()
    return jsonify({"id": u.id, "name": u.name, "isOwner": bool(u.is_owner),
                    "ha": bool(u.ha_user_id)})


def _password_ok(pw):
    n = current_app.config["MIN_PASSWORD_LENGTH"]
    if len(pw or "") < n:
        return False, (jsonify({"error": f"password must be at least {n} characters"}), 422)
    if len(pw) > 4096:
        return False, (jsonify({"error": "password too long"}), 422)
    return True, None


def _user_out(u):
    return {"id": u.id, "name": u.name, "email": u.email, "groupId": u.group_id}


def _not_json():
    """Refuse a body not declared as JSON. A page on another site can post
    text/plain here without the browser asking first; JSON needs a preflight."""
    if request.is_json:
        return None
    return jsonify({"error": "send this request as application/json"}), 415


@bp.get("/users/register/status")
def register_status():
    """Public, for the sign-in page: does registering need the setup code? Nothing
    else, and never the code."""
    return jsonify({"setupCodeRequired": bool(
        current_app.config["ALLOW_REGISTRATION"] and household_unclaimed())})


@bp.post("/users/register")
@limiter.limit("5 per minute")
def register():
    if err := _not_json():
        return err
    if current_app.config["DISABLE_AUTH"]:
        return jsonify({"error": "sign-in is turned off on this Edibl, so there are "
                                 "no accounts to create"}), 403
    if not current_app.config["ALLOW_REGISTRATION"]:
        return jsonify({"error": "registration disabled"}), 403
    data = request.get_json() or {}
    email = (data.get("email") or "").strip().lower()
    if not email:
        return jsonify({"error": "email required"}), 422
    # `ha:<id>` is reserved for auto-provisioned Home Assistant identities — a
    # registrant must not squat one (it would collide and DoS that HA user). Nor
    # the synthetic user's address: their household would then look unclaimed.
    if email.startswith("ha:") or email == DEFAULT_EMAIL:
        return jsonify({"error": "invalid email"}), 422
    ok, err = _password_ok(data.get("password") or "")
    if not ok:
        return err
    if db.session.query(User).filter_by(email=email).first():
        return jsonify({"error": "email already registered"}), 409
    taken = None
    if household_unclaimed():
        if not setup_code.matches(data.get("setupCode")):
            _LOGGER.warning("registration without the right setup code from %s",
                            scrub(request.remote_addr))
            return jsonify({"error": "The setup code is missing or not correct. Find it "
                                     "in the container log or in the .setup_code file "
                                     "in the data directory."}), 403
        try:
            taken = setup_code.take()
        except OSError as exc:
            _LOGGER.error("the setup code could not be used: %s", type(exc).__name__)
            return jsonify({"error": "Edibl cannot write to its data directory, so it "
                                     "cannot create the first account. Make the "
                                     "directory writable, then try again."}), 503
        if taken is None:
            return jsonify({"error": "Another account is being created with this setup "
                                     "code. Try again in a moment."}), 409
    try:
        # Without the code there is no claim, whatever changed since the check.
        group = claim_synthetic_household() if taken else None
        if group is None:
            group = Group(name=data.get("groupName") or "Household")
            db.session.add(group)
            db.session.flush()
            from ..services.bootstrap import seed_default_locations
            seed_default_locations(group.id)  # starts with Kitchen/Fridge/Freezer
        elif data.get("groupName"):
            group.name = data["groupName"]
        # A registrant owns the household they created or claimed.
        user = User(name=data.get("name") or "", email=email, is_owner=True,
                    password_hash=hash_password(data["password"]), group_id=group.id)
        db.session.add(user)
        db.session.commit()
    except BaseException:
        if taken:
            setup_code.release(taken)
        raise
    if taken:
        setup_code.discard(taken)
    return jsonify(_user_out(user)), 201


@bp.post("/users/login")
@limiter.limit("10 per minute")
def login():
    if err := _not_json():
        return err
    data = request.get_json() or {}
    email = (data.get("email") or data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    user = db.session.query(User).filter_by(email=email).first()
    valid = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    if not user or not valid or is_known_backdoor_login(user, password):
        _LOGGER.warning("login failed for %s from %s", mask_email(email),
                        scrub(request.remote_addr))
        return jsonify({"error": "invalid credentials"}), 401
    _LOGGER.info("login ok for %s", mask_email(email))
    return jsonify({"token": f"Bearer {create_token(user)}"})


@bp.get("/users/self")
@login_required
def get_self():
    return jsonify({"item": _user_out(current_user())})
