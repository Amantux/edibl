"""Background job engine (ported from HomeHoard): enqueue, atomic claim, run, reap.

Worker poller is disabled in tests (WORKER_ENABLED=False); these drive the job
functions directly. No live vendor calls (enrich.describe is stubbed).
"""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import AiUsageDaily, Group, Job, Product, utcnow
from app.services import jobs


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


@pytest.mark.parametrize("kind", ["enrich", "categorize", "cluster", "reprocess"])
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
        unknown = _add_job(gid, "chore", result={"whatever": 1})  # unknown kind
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


# --- mid-run budget stop: a RUNNING job finishes cleanly, reporting remaining -- #
# The enqueue gate above pauses NEW jobs; a job already running when the budget
# runs out stops at the next item boundary, commits its result with
# budgetReached + remaining, and resumes exactly where it stopped. Spend is
# driven through each job's OWN fake LLM call (ai_usage.record meters it, so
# today_tokens moves mid-run), which pins the stop to the exact token crossing.

def test_enrich_budget_stop_midrun_and_resume(auth_client, app, monkeypatch, gid):
    """Enrich crosses the budget mid-run: it stops at the next item boundary,
    issues NO further LLM calls, completes normally with budgetReached + the
    items still missing search_text — and the next run (raised budget) finishes
    exactly the remainder without re-billing or re-touching applied items."""
    from app.services import ai_usage, settings as settings_svc

    with app.app_context():
        for n in ("A", "B", "C", "D"):
            db.session.add(Product(name=n, group_id=gid))
            db.session.commit()  # separate commits → distinct created_at → deterministic order
        monkeypatch.setattr("app.services.enrich.enabled", lambda: True)
        calls = []

        def fake_describe(fields, cfg=None):
            calls.append(fields["name"])
            ai_usage.record(gid, "enrich", "ollama", "m", 60, 0)
            return {"description": f"desc-{fields['name']}", "keywords": ["k"]}

        monkeypatch.setattr("app.services.enrich.describe", fake_describe)
        settings_svc.set_ai_budget(gid, 120)  # two 60-token calls fill it exactly

        job = jobs.enqueue("enrich", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"          # a budget stop COMPLETES, never errors
        assert done.result["budgetReached"] is True
        assert done.result["described"] == 2
        assert done.result["remaining"] == 2  # C, D still missing search_text
        assert calls == ["A", "B"]            # no LLM call after exhaustion
        assert ai_usage.today_tokens(gid) == 120
        row = db.session.query(AiUsageDaily).filter_by(group_id=gid).one()
        assert row.calls == 2                 # exactly two metered calls

        # Second run with a raised budget: resumes exactly where it stopped.
        settings_svc.set_ai_budget(gid, 500)
        job2 = jobs.enqueue("enrich", gid)
        jobs.run_job(jobs.claim_one())

        done2 = db.session.get(Job, job2.id)
        assert done2.status == "done"
        assert "budgetReached" not in done2.result  # a completed run keeps today's keys
        assert done2.result["described"] == 2
        assert done2.result["remaining"] == 0
        assert calls == ["A", "B", "C", "D"]  # A/B not re-described, not re-touched
        assert row.calls == 4                 # no re-billing for already-applied items
        for n in ("A", "B", "C", "D"):
            p = db.session.query(Product).filter_by(name=n).first()
            assert f"desc-{n}" in p.search_text


def test_categorize_budget_stop_midrun_and_resume(auth_client, app, monkeypatch, gid):
    """Categorize stops BEFORE an item's _complete_obj when the budget runs
    out, reports remaining from the same selection, and resumes on the next
    run without re-billing the items it already applied."""
    from app.services import ai_usage, settings as settings_svc

    with app.app_context():
        for n in ("A", "B", "C"):
            db.session.add(Product(name=n, group_id=gid, category="other"))
            db.session.commit()
        monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {
            "provider": "ollama", "base_url": "", "api_key": "", "model": "m",
            "timeout": 5, "max_steps": 6, "agent_id": ""})
        calls = []

        def fake_complete(cfg, system, user, purpose=None):
            calls.append(user)
            ai_usage.record(gid, purpose or "categorize", "ollama", "m", 60, 0)
            return '{"category": "dairy", "confidence": 0.95, "rationale": "r"}'

        monkeypatch.setattr("app.services.assistant._complete", fake_complete)
        settings_svc.set_ai_budget(gid, 120)  # two 60-token calls fill it exactly

        job = jobs.enqueue("categorize", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result["budgetReached"] is True
        assert done.result["applied"] == 2 and done.result["queued"] == 0
        assert done.result["remaining"] == 1          # C still needs a call
        assert len(calls) == 2                        # stopped before C's call
        assert all("Product: C." not in u for u in calls)
        row = db.session.query(AiUsageDaily).filter_by(group_id=gid).one()
        assert row.calls == 2

        settings_svc.set_ai_budget(gid, 500)
        job2 = jobs.enqueue("categorize", gid)
        jobs.run_job(jobs.claim_one())

        done2 = db.session.get(Job, job2.id)
        assert done2.status == "done"
        assert "budgetReached" not in done2.result
        assert done2.result["applied"] == 1 and done2.result["scanned"] == 1
        assert len(calls) == 3                        # only C — A/B not re-billed
        assert row.calls == 3
        for p in db.session.query(Product).all():
            assert p.category == "dairy"


def test_cluster_budget_stop_before_single_call(auth_client, app, monkeypatch, gid):
    """Cluster makes ONE LLM call for the whole batch: a budget reached while
    the job waited in the queue stops it before that call, with the whole
    batch reported as remaining — and nothing is proposed or metered."""
    from app.services import ai_usage, settings as settings_svc

    with app.app_context():
        db.session.add_all([Product(name="Milk", group_id=gid),
                            Product(name="Bread", group_id=gid)])
        db.session.commit()
        monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {
            "provider": "ollama", "base_url": "", "api_key": "", "model": "m",
            "timeout": 5, "max_steps": 6, "agent_id": ""})
        calls = []
        monkeypatch.setattr("app.services.assistant._complete",
                            lambda cfg, system, user, purpose=None: calls.append(user) or "")
        settings_svc.set_ai_budget(gid, 120)
        job = jobs.enqueue("cluster", gid)  # gate passes (0 < 120)
        # Budget exhausted while the job sat in the queue (e.g. chat spend).
        ai_usage.record(gid, "chat", "openai", "test-model", 120, 0)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result == {"proposed": 0, "scanned": 2,
                               "budgetReached": True, "remaining": 2}
        assert calls == []                            # the one LLM call never happened
        assert db.session.query(AiUsageDaily).filter_by(group_id=gid).one().calls == 1


def test_reprocess_budget_stop_midrun_and_resume(app, auth_client, monkeypatch, gid):
    """Reprocess stops before classify_food when the budget runs out: the
    LLM-free family work for the item already reached still lands, the job
    completes normally reporting remaining = items that would still consume a
    call, and the next run classifies exactly the remainder."""
    from app.services import ai_usage, reprocess, settings as settings_svc

    with app.app_context():
        # generic_family only strips known store brands — prefixed names give
        # the LLM-free family step something to assign.
        for n in ("Costco Milk A", "Costco Milk B", "Costco Milk C"):
            db.session.add(Product(name=n, category="other", family="", group_id=gid))
            db.session.commit()
        db.session.add(Product(name="Plain", category="dairy", family="Dairy", group_id=gid))
        db.session.commit()
        calls = []

        def fake_classify(name, purpose=None, gid=None):
            calls.append(name)
            ai_usage.record(gid, purpose or "reprocess", "ollama", "m", 60, 0)
            return {"category": "dairy", "family": "Milk"}

        monkeypatch.setattr(reprocess, "classify_food", fake_classify)
        settings_svc.set_ai_budget(gid, 120)  # two 60-token calls fill it exactly

        job = jobs.enqueue("reprocess", gid)
        jobs.run_job(jobs.claim_one())

        done = db.session.get(Job, job.id)
        assert done.status == "done"
        assert done.result["budgetReached"] is True
        assert done.result["reclassified"] == 2       # A, B done before the stop
        assert done.result["familyAssigned"] == 3     # A, B, C — LLM-free work continued
        assert done.result["remaining"] == 1         # C still needs a classify call
        assert calls == ["Costco Milk A", "Costco Milk B"]
        row = db.session.query(AiUsageDaily).filter_by(group_id=gid).one()
        assert row.calls == 2
        db.session.expire_all()
        c = db.session.query(Product).filter_by(name="Costco Milk C").first()
        assert c.family == "Milk C"                   # reached item's family work landed
        assert c.category == "other"                  # ...but it was NOT classified

        settings_svc.set_ai_budget(gid, 500)
        job2 = jobs.enqueue("reprocess", gid)
        jobs.run_job(jobs.claim_one())

        done2 = db.session.get(Job, job2.id)
        assert done2.status == "done"
        assert "budgetReached" not in done2.result
        assert done2.result["reclassified"] == 1      # only C left
        assert calls == ["Costco Milk A", "Costco Milk B", "Costco Milk C"]
        assert row.calls == 3                         # A/B not re-billed
        db.session.expire_all()
        assert db.session.query(Product).filter_by(
            name="Costco Milk C").first().category == "dairy"
