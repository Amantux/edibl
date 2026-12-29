"""AI tooling: confidence-gated auto-categorize (product category), cluster (family)
proposals, review queue, ICL feedback. No live vendor calls (the LLM is stubbed)."""
import json

from app.extensions import db
from app.models import AiSuggestion, Group, Job, Product
from app.services import jobs, tooling


def _use_llm(monkeypatch, reply):
    monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {
        "provider": "ollama", "base_url": "", "api_key": "", "model": "m",
        "timeout": 5, "max_steps": 6, "agent_id": ""})
    monkeypatch.setattr("app.services.assistant._complete",
                        lambda cfg, system, user, purpose=None: reply)


def _run(kind, gid):
    jobs.enqueue(kind, gid)
    jobs.run_job(jobs.claim_one())


def test_categorize_auto_applies_high_confidence_known_category(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add(Product(name="Whole milk", group_id=gid, category="other"))
        db.session.commit()
        _use_llm(monkeypatch, '{"category": "dairy", "confidence": 0.95, "rationale": "milk"}')

        _run("categorize", gid)

        p = db.session.query(Product).filter_by(name="Whole milk").first()
        assert p.category == "dairy"
        assert db.session.query(AiSuggestion).filter_by(status="accepted").count() == 1


def test_categorize_queues_unknown_category(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add(Product(name="Mystery", group_id=gid, category="other"))
        db.session.commit()
        _use_llm(monkeypatch, '{"category": "exotica", "confidence": 0.99}')  # not in CATEGORIES

        _run("categorize", gid)

        p = db.session.query(Product).filter_by(name="Mystery").first()
        assert p.category == "other"  # unchanged
        assert db.session.query(AiSuggestion).filter_by(status="pending").count() == 1


def test_categorize_rerun_does_not_duplicate_pending(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add(Product(name="Mystery", group_id=gid, category="other"))
        db.session.commit()
        _use_llm(monkeypatch, '{"category": "exotica", "confidence": 0.4}')
        _run("categorize", gid)
        _run("categorize", gid)
        assert db.session.query(AiSuggestion).filter_by(status="pending").count() == 1


def test_categorize_malformed_confidence_completes(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add(Product(name="Thing", group_id=gid, category="other"))
        db.session.commit()
        _use_llm(monkeypatch, '{"category": "dairy", "confidence": "high"}')
        _run("categorize", gid)
        from app.models import Job
        assert db.session.query(Job).filter_by(kind="categorize").first().status == "done"


def test_accept_categorize_sets_category(auth_client, app, gid):

    with app.app_context():
        p = Product(name="Cheddar", group_id=gid, category="other")
        db.session.add(p)
        db.session.flush()
        s = AiSuggestion(kind="categorize", status="pending", label="dairy",
                         confidence=0.4, product_id=p.id, group_id=gid)
        db.session.add(s)
        db.session.commit()
        sid, pid = s.id, p.id
    assert auth_client.post(f"/api/v1/suggestions/{sid}/accept").status_code == 200
    with app.app_context():
        assert db.session.get(Product, pid).category == "dairy"


def test_cluster_and_accept_sets_family(auth_client, app, monkeypatch, gid):

    with app.app_context():
        for n in ("Whole milk", "Skimmed milk", "Bread"):
            db.session.add(Product(name=n, group_id=gid))
        db.session.commit()
        _use_llm(monkeypatch, '{"clusters": [{"name": "Milk", "indices": [0, 1], "confidence": 0.9}]}')

        _run("cluster", gid)

        s = db.session.query(AiSuggestion).filter_by(kind="cluster", status="pending").first()
        assert s and s.label == "Milk"
        sid = s.id
    assert auth_client.post(f"/api/v1/suggestions/{sid}/accept").status_code == 200
    with app.app_context():
        fams = {p.name: p.family for p in db.session.query(Product).all()}
        assert fams["Whole milk"] == "Milk" and fams["Skimmed milk"] == "Milk"
        assert fams["Bread"] == ""  # not a member


def test_reject_suggestion(auth_client, app, gid):

    with app.app_context():
        s = AiSuggestion(kind="categorize", status="pending", label="dairy",
                         confidence=0.3, group_id=gid)
        db.session.add(s)
        db.session.commit()
        sid = s.id
    assert auth_client.post(f"/api/v1/suggestions/{sid}/reject").status_code == 200
    with app.app_context():
        assert db.session.get(AiSuggestion, sid).status == "rejected"


def test_categorize_job_errors_without_provider(auth_client, app, monkeypatch, gid):

    with app.app_context():
        db.session.add(Product(name="X", group_id=gid, category="other"))
        db.session.commit()
        monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {"provider": ""})
        job = jobs.enqueue("categorize", gid)
        jobs.run_job(jobs.claim_one())
        from app.models import Job
        assert db.session.get(Job, job.id).status == "error"


def test_delete_product_with_suggestion_succeeds(auth_client, app, gid):

    with app.app_context():
        p = Product(name="Disposable", group_id=gid)
        db.session.add(p)
        db.session.flush()
        db.session.add(AiSuggestion(kind="categorize", status="accepted", label="dairy",
                                    confidence=0.9, product_id=p.id, group_id=gid))
        db.session.commit()
        pid = p.id
    assert auth_client.delete(f"/api/v1/products/{pid}").status_code in (200, 204)
    with app.app_context():
        assert db.session.query(AiSuggestion).filter_by(product_id=pid).count() == 0


def test_categorize_other_reply_skipped_no_accumulation(auth_client, app, monkeypatch, gid):
    # "other" is the uncategorized sentinel, not a real category — a confident "other"
    # reply must not auto-apply a no-op or accumulate accepted rows across runs.

    with app.app_context():
        db.session.add(Product(name="Weird thing", group_id=gid, category="other"))
        db.session.commit()
        _use_llm(monkeypatch, '{"category": "other", "confidence": 0.99}')
        _run("categorize", gid)
        _run("categorize", gid)
        assert db.session.query(AiSuggestion).count() == 0
        assert db.session.query(Product).filter_by(name="Weird thing").first().category == "other"


def test_categorize_applies_model_override(auth_client, app, monkeypatch, gid):

    captured = {}
    with app.app_context():
        db.session.add(Product(name="X", group_id=gid, category="other"))
        db.session.commit()
        monkeypatch.setattr("app.services.assistant._cfg", lambda gid=None: {
            "provider": "ollama", "base_url": "", "api_key": "", "model": "default",
            "timeout": 5, "max_steps": 6, "agent_id": ""})

        def fake_complete(cfg, system, user, purpose=None):
            captured["model"] = cfg["model"]
            return '{"category": "dairy", "confidence": 0.1}'
        monkeypatch.setattr("app.services.assistant._complete", fake_complete)
        jobs.enqueue("categorize", gid, {"model": "qwen2.5"})
        jobs.run_job(jobs.claim_one())
        assert captured["model"] == "qwen2.5"


def test_suggestion_cross_group_404(auth_client, app):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        s = AiSuggestion(kind="categorize", status="pending", label="x", group_id=other.id)
        db.session.add(s)
        db.session.commit()
        sid = s.id
    assert auth_client.post(f"/api/v1/suggestions/{sid}/accept").status_code == 404


def test_categorize_rejected_product_never_reasked(auth_client, app, monkeypatch, gid):
    # Rejections stick: a re-run never asks the LLM about a rejected product again
    # (no call, no new row), and a manually categorized product never enters the
    # candidate set at all.

    with app.app_context():
        db.session.add(Product(name="Mystery", group_id=gid, category="other"))
        db.session.add(Product(name="Cheddar", group_id=gid, category="dairy"))
        db.session.commit()
        mystery_id = db.session.query(Product).filter_by(name="Mystery").one().id

        _use_llm(monkeypatch, '{"category": "exotica", "confidence": 0.4}')
        calls = []

        def counting_complete(cfg, system, user, purpose=None):
            calls.append(user)
            return '{"category": "exotica", "confidence": 0.4}'
        monkeypatch.setattr("app.services.assistant._complete", counting_complete)

        _run("categorize", gid)
        assert len(calls) == 1  # only "Mystery"; "Cheddar" has a real category
        s = db.session.query(AiSuggestion).filter_by(
            kind="categorize", status="pending", product_id=mystery_id).one()
        tooling.reject_suggestion(s)

        _run("categorize", gid)
        assert len(calls) == 1  # the rejected product was not re-asked
        rows = db.session.query(AiSuggestion).filter_by(product_id=mystery_id).all()
        assert len(rows) == 1 and rows[0].status == "rejected"
        results = [j.result for j in
                   db.session.query(Job).filter_by(kind="categorize").all()]
        assert sorted(r["scanned"] for r in results) == [0, 1]
        assert sorted(r["suppressed"] for r in results) == [0, 1]


def test_cluster_rejected_shape_not_reproposed(auth_client, app, monkeypatch, gid):
    # The same (label, item set) is never re-queued after a rejection. The batch
    # LLM call still happens (it can't be pre-filtered), but the proposal is skipped.

    with app.app_context():
        for n in ("Whole milk", "Skimmed milk"):
            db.session.add(Product(name=n, group_id=gid))
        db.session.commit()
        reply = '{"clusters": [{"name": "Milk", "indices": [0, 1], "confidence": 0.9}]}'
        _use_llm(monkeypatch, reply)

        _run("cluster", gid)
        s = db.session.query(AiSuggestion).filter_by(kind="cluster", status="pending").one()
        assert s.label == "Milk"
        tooling.reject_suggestion(s)

        _run("cluster", gid)  # same reply → same proposal shape
        rows = db.session.query(AiSuggestion).filter_by(kind="cluster").all()
        assert len(rows) == 1 and rows[0].status == "rejected"
        results = [j.result for j in
                   db.session.query(Job).filter_by(kind="cluster").all()]
        assert sorted(r["proposed"] for r in results) == [0, 1]


def test_rejected_suggestions_are_group_scoped(auth_client, app, monkeypatch, gid):
    # Rejections are remembered per household: a rejected row in ANOTHER group —
    # even one carrying this group's product ids — must not suppress anything here.

    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        db.session.add(Product(name="Mystery", group_id=gid, category="other"))
        db.session.add(Product(name="Milk A", group_id=gid))
        db.session.add(Product(name="Milk B", group_id=gid))
        db.session.commit()

        prods = (db.session.query(Product).filter_by(group_id=gid)
                 .order_by(Product.created_at.asc()).all())
        mystery_id = next(p.id for p in prods if p.name == "Mystery")
        milk_idxs = [i for i, p in enumerate(prods) if p.name.startswith("Milk")]
        milk_ids = [prods[i].id for i in milk_idxs]

        # Adversarial rows in the other group, pointing at this group's products.
        db.session.add(AiSuggestion(kind="categorize", status="rejected", label="exotica",
                                    confidence=0.4, product_id=mystery_id, group_id=other.id))
        db.session.add(AiSuggestion(kind="cluster", status="rejected", label="Milk",
                                    payload={"itemIds": milk_ids}, group_id=other.id))
        db.session.commit()

        _use_llm(monkeypatch, '{"category": "exotica", "confidence": 0.4}')
        _run("categorize", gid)
        assert db.session.query(AiSuggestion).filter_by(
            kind="categorize", status="pending", group_id=gid,
            product_id=mystery_id).count() == 1

        reply = json.dumps({"clusters": [{"name": "Milk", "indices": milk_idxs,
                                          "confidence": 0.9}]})
        _use_llm(monkeypatch, reply)
        _run("cluster", gid)
        s = db.session.query(AiSuggestion).filter_by(
            kind="cluster", status="pending", group_id=gid).one()
        assert s.label == "Milk"
        assert sorted(s.payload["itemIds"]) == sorted(milk_ids)
