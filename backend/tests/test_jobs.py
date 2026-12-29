"""Background job engine (ported from HomeHoard): enqueue, atomic claim, run, reap.

Worker poller is disabled in tests (WORKER_ENABLED=False); these drive the job
functions directly. No live vendor calls (enrich.describe is stubbed).
"""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import Group, Job, Product, utcnow
from app.services import jobs
from app.services import settings as settings_svc


def test_enqueue_creates_pending_and_dedups(auth_client, app, gid):

    with app.app_context():
        a = jobs.enqueue("enrich", gid)
        b = jobs.enqueue("enrich", gid)
        assert a.id == b.id and a.status == "pending"


def test_claim_is_atomic_no_double_run(auth_client, app, gid):

    with app.app_context():
        jobs.enqueue("enrich", gid)
        assert jobs.claim_one() is not None
        assert jobs.claim_one() is None


def test_enrich_job_describes_missing_products(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add_all([Product(name="Milk", group_id=gid),
                            Product(name="Eggs", group_id=gid, search_text="already")])
        db.session.commit()
        monkeypatch.setattr("app.services.enrich.enabled", lambda: True)
        monkeypatch.setattr("app.services.enrich.describe",
                            lambda fields, cfg=None: {"description": "dairy", "keywords": ["food"]})

        job = jobs.enqueue("enrich", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result["described"] == 1 and done.result["remaining"] == 0
        milk = db.session.query(Product).filter_by(name="Milk").first()
        assert "dairy" in milk.search_text


def test_enrich_job_errors_when_not_configured(auth_client, app, monkeypatch, gid):

    with app.app_context():
        monkeypatch.setattr("app.services.enrich.enabled", lambda: False)
        job = jobs.enqueue("enrich", gid)
        jobs.run_job(jobs.claim_one())
        assert db.session.get(Job, job.id).status == "error"


def test_reap_stale_requeues_dead_and_spares_live(auth_client, app, gid):

    with app.app_context():
        dead = Job(kind="enrich", group_id=gid, status="running",
                   started_at=utcnow() - timedelta(hours=1))
        db.session.add(dead)
        db.session.commit()
        assert jobs.reap_stale() == 1
        assert db.session.get(Job, dead.id).status == "pending"
        # A different kind so it doesn't collide with the requeued 'enrich' on the
        # one-active-per-group+kind index. A live (recently heartbeated) running job
        # must NOT be reaped.
        live = Job(kind="cleanup", group_id=gid, status="running", started_at=utcnow())
        db.session.add(live)
        db.session.commit()
        assert jobs.reap_stale() == 0
        assert db.session.get(Job, live.id).status == "running"


def test_only_one_active_job_per_group_kind_enforced(auth_client, app, gid):
    from sqlalchemy.exc import IntegrityError

    with app.app_context():
        db.session.add(Job(kind="enrich", group_id=gid, status="pending"))
        db.session.commit()
        db.session.add(Job(kind="enrich", group_id=gid, status="running"))
        try:
            db.session.commit()
            assert False, "expected the partial-unique constraint to fire"
        except IntegrityError:
            db.session.rollback()


def test_create_job_endpoint_and_poll(auth_client):
    r = auth_client.post("/api/v1/jobs/enrich")
    assert r.status_code == 202
    jid = r.get_json()["id"]
    assert auth_client.get(f"/api/v1/jobs/{jid}").get_json()["status"] == "pending"


def test_create_job_unknown_kind_404(auth_client):
    assert auth_client.post("/api/v1/jobs/bogus").status_code == 404


def test_job_get_cross_group_404(auth_client, app):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        j = Job(kind="enrich", group_id=other.id)
        db.session.add(j)
        db.session.commit()
        jid = j.id
    assert auth_client.get(f"/api/v1/jobs/{jid}").status_code == 404


# --- daily AI budget gate ---------------------------------------------------- #
# The household's daily token budget pauses NEW jobs at enqueue (advisory — a
# pause, not a quota; see jobs._assert_ai_budget). Chat never goes through the
# queue, so it keeps working while jobs are refused.

def _set_budget_and_spend(app, gid, budget, spent):
    """Set the household's daily budget and meter ``spent`` tokens today."""
    from app.services import ai_usage, settings as settings_svc
    with app.app_context():
        settings_svc.set_ai_budget(gid, budget)
        ai_usage.record(gid, "chat", "openai", "test-model", spent, 0)


@pytest.mark.parametrize("kind", ["enrich", "categorize", "cluster", "reprocess", "chore"])
def test_budget_reached_refuses_every_kind(auth_client, app, gid, kind):
    _set_budget_and_spend(app, gid, 100, 120)
    r = auth_client.post(f"/api/v1/jobs/{kind}")
    assert r.status_code == 400
    assert "daily AI budget reached" in r.get_json()["error"]
    with app.app_context():  # refused, not queued
        assert db.session.query(Job).filter_by(group_id=gid).count() == 0


def test_enqueue_raises_the_exact_budget_message(app, gid):
    """The acceptance-criterion string, and the >= boundary: tokens exactly AT
    the budget are already 'reached'."""
    _set_budget_and_spend(app, gid, 100, 100)
    with app.app_context():
        with pytest.raises(jobs.JobError) as exc:
            jobs.enqueue("enrich", gid)
        assert str(exc.value) == "daily AI budget reached"


def test_tokens_under_budget_still_enqueue(auth_client, app, gid):
    _set_budget_and_spend(app, gid, 1000, 500)
    assert auth_client.post("/api/v1/jobs/enrich").status_code == 202


def test_chat_still_served_while_jobs_refused(auth_client, app, gid, monkeypatch):
    from app.services import assistant
    _set_budget_and_spend(app, gid, 100, 120)
    monkeypatch.setattr(assistant, "run_chat", lambda g, msgs: {
        "reply": "hi", "actions": [], "provider": "ollama", "model": "m",
        "enabled": True})
    assert auth_client.post("/api/v1/assistant/chat",
                            json={"message": "hi"}).status_code == 200
    assert auth_client.post("/api/v1/jobs/enrich").status_code == 400


def test_clearing_budget_reopens_enqueue(auth_client, app, gid):
    _set_budget_and_spend(app, gid, 100, 120)
    assert auth_client.post("/api/v1/jobs/enrich").status_code == 400
    r = auth_client.put("/api/v1/assistant/settings", json={"dailyBudgetTokens": ""})
    assert r.status_code == 200
    assert r.get_json()["dailyBudgetTokens"] is None
    assert auth_client.post("/api/v1/jobs/enrich").status_code == 202


def test_other_groups_budget_does_not_block_this_group(auth_client, app, gid):
    from app.services import ai_usage, settings as settings_svc
    with app.app_context():
        other = Group(name="Spender")
        db.session.add(other)
        db.session.commit()
        other_id = other.id
        settings_svc.set_ai_budget(other_id, 10)
        ai_usage.record(other_id, "chat", "openai", "test-model", 500, 0)
        with pytest.raises(jobs.JobError):  # the over-budget household is refused
            jobs.enqueue("enrich", other_id)
    # ...but this household's own queue is untouched by the other's budget.
    assert auth_client.post("/api/v1/jobs/enrich").status_code == 202


# --- GET /jobs listing: ordering, ?limit=, per-job summary, scoping ----------- #

def _add_job(gid, kind, *, status="done", result=None, error="", minutes_ago=0):
    """Insert a finished-ish Job row with an explicitly staggered created_at
    (the column default would otherwise bunch same-second timestamps together
    and make ordering assertions non-deterministic)."""
    j = Job(kind=kind, group_id=gid, status=status, error=error,
            created_at=utcnow() - timedelta(minutes=minutes_ago))
    if result is not None:
        j.result = result
    db.session.add(j)
    return j


def test_list_jobs_newest_first(auth_client, app, gid):
    with app.app_context():
        old = _add_job(gid, "enrich", minutes_ago=30)
        mid = _add_job(gid, "cluster", minutes_ago=15)
        new = _add_job(gid, "categorize", minutes_ago=1)
        db.session.commit()
        expected = [new.id, mid.id, old.id]
    items = auth_client.get("/api/v1/jobs").get_json()["items"]
    assert [i["id"] for i in items] == expected


def test_list_jobs_limit_default_invalid_and_clamp(auth_client, app, gid):
    with app.app_context():
        for i in range(55):  # more than the 50 clamp and the 20 default
            _add_job(gid, "cleanup", minutes_ago=60 - i)
        db.session.commit()

    def items(qs=""):
        return auth_client.get("/api/v1/jobs" + qs).get_json()["items"]

    default = items()
    assert len(default) == 20                    # missing limit → today's default
    assert len(items("?limit=abc")) == 20        # invalid → default
    assert len(items("?limit=0")) == 20          # <1 → default
    two = items("?limit=2")
    assert len(two) == 2                         # honoured when valid
    assert [i["id"] for i in two] == [i["id"] for i in default][:2]  # the 2 newest
    assert len(items("?limit=999")) == 50        # absurd → clamped to 50


def test_list_jobs_kind_filter_still_applies(auth_client, app, gid):
    with app.app_context():
        _add_job(gid, "enrich", minutes_ago=2)
        _add_job(gid, "cluster", minutes_ago=1)
        db.session.commit()
    items = auth_client.get("/api/v1/jobs?kind=cluster").get_json()["items"]
    assert [i["kind"] for i in items] == ["cluster"]


def test_list_jobs_summary_per_kind(auth_client, app, gid):
    from sqlalchemy import update as sa_update

    with app.app_context():
        enrich = _add_job(gid, "enrich",
                          result={"described": 12, "scanned": 15, "remaining": 3,
                                  "nutritionFilled": 0, "allergensScreened": 0})
        cat = _add_job(gid, "categorize",
                       result={"applied": 3, "queued": 2, "scanned": 5})
        cluster = _add_job(gid, "cluster", result={"proposed": 4, "scanned": 9})
        reproc = _add_job(gid, "reprocess",
                          result={"reclassified": 5, "familyAssigned": 2,
                                  "expiryUpdated": 1, "scanned": 8})
        boom = _add_job(gid, "enrich", status="error",
                        error="Web search isn't configured (set an Ollama search key).")
        quiet = _add_job(gid, "cleanup", status="error")  # empty error → "Failed"
        pending = _add_job(gid, "categorize", status="pending")
        running = _add_job(gid, "cluster", status="running")
        unknown = _add_job(gid, "bogus", result={"whatever": 1})  # unknown kind
        nul = _add_job(gid, "enrich")  # done, but result forced to NULL below
        db.session.commit()
        db.session.execute(sa_update(Job).where(Job.id == nul.id)
                           .values(result=None))
        db.session.commit()
        ids = {k: v.id for k, v in
               dict(enrich=enrich, cat=cat, cluster=cluster, reproc=reproc,
                    boom=boom, quiet=quiet, pending=pending, running=running,
                    unknown=unknown, nul=nul).items()}

    items = {i["id"]: i for i in auth_client.get("/api/v1/jobs").get_json()["items"]}
    assert "12" in items[ids["enrich"]]["summary"]
    assert "3 still missing" in items[ids["enrich"]]["summary"]
    assert "3" in items[ids["cat"]]["summary"] and "2 queued" in items[ids["cat"]]["summary"]
    assert "4" in items[ids["cluster"]]["summary"]
    assert "5" in items[ids["reproc"]]["summary"]
    assert items[ids["boom"]]["summary"] == "Web search isn't configured (set an Ollama search key)."
    assert items[ids["quiet"]]["summary"] == "Failed"
    assert items[ids["pending"]]["summary"] is None
    assert items[ids["running"]]["summary"] is None
    assert items[ids["unknown"]]["summary"] is None
    assert items[ids["nul"]]["summary"] is None  # done + non-dict result → None
    # The additive field rides along on the single-job GET too.
    one = auth_client.get(f"/api/v1/jobs/{ids['enrich']}").get_json()
    assert one["summary"] == items[ids["enrich"]]["summary"]


def test_list_jobs_other_group_not_listed(auth_client, app, gid):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        mine = _add_job(gid, "enrich", minutes_ago=5)
        _add_job(other.id, "enrich", minutes_ago=1)
        db.session.commit()
        mine_id = mine.id
    items = auth_client.get("/api/v1/jobs").get_json()["items"]
    assert [i["id"] for i in items] == [mine_id]


# --- daily AI chores (auto_chore toggle + the once-per-day worker tick) -------

def _stub_llm(monkeypatch, reply):
    """The LLM stub test_tooling uses: a fixed _complete reply, no vendor call."""
    monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {
        "provider": "ollama", "base_url": "", "api_key": "", "model": "m",
        "timeout": 5, "max_steps": 6, "agent_id": ""})
    monkeypatch.setattr("app.services.assistant._complete",
                        lambda cfg, system, user, purpose=None: reply)


def _chore_count(gid, status=None):
    q = db.session.query(Job).filter(Job.kind == "chore", Job.group_id == gid)
    if status is not None:
        q = q.filter(Job.status == status)
    return q.count()


def test_chore_tick_enqueues_once_per_day(auth_client, app, gid):
    with app.app_context():
        db.session.add(Product(name="Mystery gorp", group_id=gid))
        db.session.commit()
        settings_svc.set_auto_chore(gid, True)

        jobs.chore_tick()
        assert _chore_count(gid, "pending") == 1
        assert settings_svc.get_auto_chore_last(gid)   # stamped at enqueue

        jobs.chore_tick()                              # same day: still exactly one
        assert _chore_count(gid) == 1

        settings_svc.set_auto_chore_last(              # 25h later: eligible again
            gid, (utcnow() - timedelta(hours=25)).isoformat())
        db.session.query(Job).filter_by(kind="chore").delete()
        db.session.commit()
        jobs.chore_tick()
        assert _chore_count(gid, "pending") == 1


def test_chore_tick_budget_skip_recorded_and_cooled_down(auth_client, app, gid):
    _set_budget_and_spend(app, gid, 100, 150)
    with app.app_context():
        db.session.add(Product(name="Mystery gorp", group_id=gid))
        db.session.commit()
        settings_svc.set_auto_chore(gid, True)

        jobs.chore_tick()
        assert _chore_count(gid, "pending") == 0
        assert _chore_count(gid, "running") == 0
        skipped = db.session.query(Job).filter(Job.kind == "chore",
                                               Job.group_id == gid,
                                               Job.status == "done").all()
        assert len(skipped) == 1
        assert skipped[0].result["skipped"] == "daily AI budget reached"
        assert settings_svc.get_auto_chore_last(gid)   # cooldown stamped anyway

        jobs.chore_tick()                              # no retry spam
        assert _chore_count(gid) == 1


def test_chore_tick_skips_household_with_nothing_to_do(auth_client, app, gid):
    with app.app_context():
        db.session.add(Product(name="Butter", group_id=gid, category="dairy",
                               search_text="butter made from milk"))
        db.session.commit()
        settings_svc.set_auto_chore(gid, True)

        jobs.chore_tick()
        assert _chore_count(gid) == 0
        assert settings_svc.get_auto_chore_last(gid) == ""   # not stamped


def test_chore_tick_restart_safe_with_reaped_job(auth_client, app, gid):
    with app.app_context():
        db.session.add(Product(name="Mystery gorp", group_id=gid))
        db.session.commit()
        settings_svc.set_auto_chore(gid, True)
        jobs.chore_tick()
        jobs.chore_tick()        # last stamped + job active: nothing new
        assert _chore_count(gid) == 1

        job = db.session.query(Job).filter_by(kind="chore").first()
        job.status = "running"
        job.started_at = utcnow() - timedelta(hours=1)   # past the stale window
        db.session.commit()
        assert jobs.reap_stale() == 1
        assert db.session.get(Job, job.id).status == "pending"

        settings_svc.set_auto_chore_last(                # due again, but the
            gid, (utcnow() - timedelta(hours=25)).isoformat())
        jobs.chore_tick()                                # reaped job is active:
        assert _chore_count(gid) == 1                    # returned, not duplicated


def test_chore_handler_categorizes_then_enriches_and_notifies(
        auth_client, app, gid, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.ha.push_notification",
                        lambda g, **kw: sent.append((g, kw)) or {"sent": True})
    with app.app_context():
        db.session.add(Product(name="Whole milk", group_id=gid, category="other"))
        db.session.commit()
        _stub_llm(monkeypatch, '{"category": "dairy", "confidence": 0.95}')
        monkeypatch.setattr("app.services.enrich.enabled", lambda: True)
        monkeypatch.setattr("app.services.enrich.describe",
                            lambda fields, cfg=None: {"description": "dairy",
                                                      "keywords": ["food"]})

        job = jobs.enqueue("chore", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result["categorize"]["applied"] == 1
        assert done.result["enrich"]["described"] == 1
        g, kw = sent[0]
        assert g == gid
        assert kw["notification_id"] == "edibl_chores"
        assert kw["message"] == "Categorized 1, queued 0 for review, described 1."


def test_chore_handler_survives_unconfigured_search(auth_client, app, gid, monkeypatch):
    # The optional half (web-search descriptions) must not error the nightly run:
    # its JobError is recorded as a skip inside the result. Outside the Supervisor
    # the notification no-ops and the job still succeeds.
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    with app.app_context():
        db.session.add(Product(name="Mystery", group_id=gid, category="other"))
        db.session.commit()
        _stub_llm(monkeypatch, '{"category": "dairy", "confidence": 0.95}')
        monkeypatch.setattr("app.services.enrich.enabled", lambda: False)

        job = jobs.enqueue("chore", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result["categorize"]["applied"] == 1
        assert done.result["enrich"]["skipped"] == (
            "Web search isn't configured (set an Ollama search key).")


def test_job_settings_auto_chore_roundtrip(auth_client, app, gid):
    r = auth_client.put("/api/v1/assistant/job-settings",
                        json={"autoChore": {"enabled": True}})
    assert r.status_code == 200
    assert r.get_json()["autoChore"] == {"enabled": True, "lastRun": None}

    # persists across requests
    got = auth_client.get("/api/v1/assistant/job-settings").get_json()["autoChore"]
    assert got == {"enabled": True, "lastRun": None}

    bad = auth_client.put("/api/v1/assistant/job-settings",
                          json={"autoChore": {"enabled": "yes"}})
    assert bad.status_code == 422

    off = auth_client.put("/api/v1/assistant/job-settings",
                          json={"autoChore": {"enabled": False}})
    assert off.get_json()["autoChore"]["enabled"] is False
