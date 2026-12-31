"""AI tooling: confidence-gated auto-categorize (product category), cluster (family)
proposals, review queue, ICL feedback. No live vendor calls (the LLM is stubbed)."""
from app.extensions import db
from app.models import AiSuggestion, Group, Product
from app.services import jobs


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


# ---- undo accepted suggestions ------------------------------------------------


def _seed_undo_rows(app, gid):
    """One categorize suggestion (Cheddar: other → dairy) and one cluster
    suggestion (two milks: "old-milk"/"" → Milk). Returns the ids."""
    with app.app_context():
        p = Product(name="Cheddar", group_id=gid, category="other")
        db.session.add(p)
        db.session.flush()
        s = AiSuggestion(kind="categorize", status="pending", label="dairy",
                         product_id=p.id, group_id=gid)
        db.session.add(s)
        m1 = Product(name="Whole milk", group_id=gid, family="old-milk")
        m2 = Product(name="Skimmed milk", group_id=gid, family="")
        db.session.add_all([m1, m2])
        db.session.flush()
        c = AiSuggestion(kind="cluster", status="pending", label="Milk",
                         payload={"itemIds": [m1.id, m2.id]}, group_id=gid)
        db.session.add(c)
        db.session.commit()
        return s.id, c.id, p.id, [m1.id, m2.id]


def test_accept_stores_before_image(auth_client, app, gid):
    sid, cid, pid, mids = _seed_undo_rows(app, gid)
    assert auth_client.post(f"/api/v1/suggestions/{sid}/accept").status_code == 200
    assert auth_client.post(f"/api/v1/suggestions/{cid}/accept").status_code == 200
    with app.app_context():
        assert db.session.get(AiSuggestion, sid).previous == "other"
        assert db.session.get(AiSuggestion, cid).previous == {
            str(mids[0]): "old-milk", str(mids[1]): ""}


def test_undo_restores_category_and_family(auth_client, app, gid):
    sid, cid, pid, mids = _seed_undo_rows(app, gid)
    auth_client.post(f"/api/v1/suggestions/{sid}/accept")
    auth_client.post(f"/api/v1/suggestions/{cid}/accept")
    r = auth_client.post(f"/api/v1/suggestions/{sid}/undo")
    assert r.status_code == 200
    assert r.get_json() == {"undone": True, "restored": 1, "label": "dairy"}
    r = auth_client.post(f"/api/v1/suggestions/{cid}/undo")
    assert r.status_code == 200
    assert r.get_json() == {"undone": True, "restored": 2, "label": "Milk"}
    with app.app_context():
        assert db.session.get(Product, pid).category == "other"
        assert {i: db.session.get(Product, i).family for i in mids} == {
            mids[0]: "old-milk", mids[1]: ""}
        for i in (sid, cid):
            row = db.session.get(AiSuggestion, i)
            assert row.status == "undone"
            assert row.resolved_at is not None


def test_undo_conflicts_with_manual_edit_then_force_restores(auth_client, app, gid):
    sid, cid, pid, mids = _seed_undo_rows(app, gid)
    auth_client.post(f"/api/v1/suggestions/{sid}/accept")
    auth_client.post(f"/api/v1/suggestions/{cid}/accept")
    # Hand-edit the applied category and one member's family after the accept.
    with app.app_context():
        db.session.get(Product, pid).category = "manual"
        db.session.get(Product, mids[0]).family = "manual"
        db.session.commit()
    r = auth_client.post(f"/api/v1/suggestions/{sid}/undo")
    assert r.status_code == 409
    assert r.get_json() == {"error": "changed_since_accept",
                            "conflicts": [{"id": pid, "name": "Cheddar",
                                           "current": "manual"}]}
    r = auth_client.post(f"/api/v1/suggestions/{cid}/undo")
    assert r.status_code == 409
    assert r.get_json() == {"error": "changed_since_accept",
                            "conflicts": [{"id": mids[0], "name": "Whole milk",
                                           "current": "manual"}]}  # only the edited member
    with app.app_context():
        # ZERO writes on conflict: nothing restored, statuses stay accepted.
        assert db.session.get(Product, pid).category == "manual"
        assert db.session.get(Product, mids[0]).family == "manual"
        assert db.session.get(Product, mids[1]).family == "Milk"
        assert db.session.get(AiSuggestion, sid).status == "accepted"
        assert db.session.get(AiSuggestion, cid).status == "accepted"
    # force overrides the conflict and restores the before-image.
    r = auth_client.post(f"/api/v1/suggestions/{sid}/undo", json={"force": True})
    assert r.status_code == 200
    assert r.get_json() == {"undone": True, "restored": 1, "label": "dairy"}
    r = auth_client.post(f"/api/v1/suggestions/{cid}/undo", json={"force": True})
    assert r.status_code == 200
    assert r.get_json() == {"undone": True, "restored": 2, "label": "Milk"}
    with app.app_context():
        assert db.session.get(Product, pid).category == "other"
        assert {i: db.session.get(Product, i).family for i in mids} == {
            mids[0]: "old-milk", mids[1]: ""}


def test_undo_legacy_row_without_before_image(auth_client, app, gid):
    with app.app_context():
        p = Product(name="Ancient", group_id=gid, category="other")
        db.session.add(p)
        db.session.flush()
        # Accepted before undo existed (or auto-applied): no before-image.
        s = AiSuggestion(kind="categorize", status="accepted", label="dairy",
                         product_id=p.id, group_id=gid)
        db.session.add(s)
        db.session.commit()
        sid, pid = s.id, p.id
    r = auth_client.post(f"/api/v1/suggestions/{sid}/undo")
    assert r.status_code == 409
    assert r.get_json() == {"error": "no_before_image"}
    with app.app_context():
        assert db.session.get(Product, pid).category == "other"  # unchanged
        assert db.session.get(AiSuggestion, sid).status == "accepted"


def test_undo_is_idempotent(auth_client, app, gid):
    sid, cid, pid, mids = _seed_undo_rows(app, gid)
    auth_client.post(f"/api/v1/suggestions/{sid}/accept")
    auth_client.post(f"/api/v1/suggestions/{sid}/undo")
    with app.app_context():
        first = db.session.get(AiSuggestion, sid).resolved_at
    r = auth_client.post(f"/api/v1/suggestions/{sid}/undo")
    assert r.status_code == 200
    assert r.get_json() == {"undone": True, "restored": 0, "label": "dairy"}
    with app.app_context():
        row = db.session.get(AiSuggestion, sid)
        assert row.status == "undone"
        assert row.resolved_at == first  # the no-op touched nothing


def test_undo_requires_accepted_status(auth_client, app, gid):
    with app.app_context():
        pending = AiSuggestion(kind="categorize", status="pending", label="dairy",
                               group_id=gid)
        rejected = AiSuggestion(kind="categorize", status="rejected", label="bakery",
                                group_id=gid)
        db.session.add_all([pending, rejected])
        db.session.commit()
        pending_id, rejected_id = pending.id, rejected.id
    for i in (pending_id, rejected_id):
        r = auth_client.post(f"/api/v1/suggestions/{i}/undo")
        assert r.status_code == 409
        assert r.get_json() == {"error": "not_accepted"}


def test_undo_cross_group_404(auth_client, app):
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        s = AiSuggestion(kind="categorize", status="accepted", label="x",
                         previous="other", group_id=other.id)
        db.session.add(s)
        db.session.commit()
        sid = s.id
    assert auth_client.post(f"/api/v1/suggestions/{sid}/undo").status_code == 404


def test_undone_feeds_back_as_icl_negative(auth_client, app, gid):
    from app.services.tooling import icl_examples
    sid, cid, pid, mids = _seed_undo_rows(app, gid)
    auth_client.post(f"/api/v1/suggestions/{sid}/accept")
    assert auth_client.post(f"/api/v1/suggestions/{sid}/undo").status_code == 200
    with app.app_context():
        text = icl_examples(gid, "categorize")
        lines = [ln for ln in text.splitlines() if "dairy" in ln]
        assert len(lines) == 1  # exactly one bucket mentions the label
        assert lines[0].startswith("The user REJECTED or UNDONE")  # never a positive
