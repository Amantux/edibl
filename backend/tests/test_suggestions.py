"""GET /api/v1/suggestions/count — the review-queue badge count.

Pending-only, group-scoped, no kind filter (the badge covers both the
categorize and cluster proposals). Rows are seeded directly via db.session;
no tooling job is run.
"""
from app.extensions import db
from app.models import AiSuggestion, Group


def _add(gid, kind="categorize", status="pending"):
    s = AiSuggestion(kind=kind, status=status, label="L", group_id=gid)
    db.session.add(s)
    return s


def test_count_pending_rows_of_both_kinds(auth_client, app, gid):

    with app.app_context():
        _add(gid, kind="categorize")
        _add(gid, kind="cluster")
        db.session.commit()
    assert auth_client.get("/api/v1/suggestions/count").get_json()["count"] == 2


def test_count_excludes_accepted_and_rejected(auth_client, app, gid):

    with app.app_context():
        _add(gid, status="accepted")
        _add(gid, status="rejected")
        db.session.commit()
    assert auth_client.get("/api/v1/suggestions/count").get_json()["count"] == 0


def test_count_other_groups_pending_excluded(auth_client, app, gid):

    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        _add(other.id)
        _add(gid)
        db.session.commit()
    assert auth_client.get("/api/v1/suggestions/count").get_json()["count"] == 1


def test_count_unauthenticated_401(client):

    assert client.get("/api/v1/suggestions/count").status_code == 401