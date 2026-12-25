"""Raw exception text must not cross a trust boundary (job.error → /jobs API + UI,
tool errors → external LLM). Typed domain errors keep their curated message."""
import logging

from app.extensions import db
from app.models import Job
from app.services import assistant, jobs

SECRET = "postgresql://edibl:hunter2pw@db.internal:5432/edibl /srv/data/secret.key"


def _run_with(app, gid, kind, handler):
    jobs._HANDLERS[kind] = handler
    try:
        job = jobs.enqueue(kind, gid)
        jobs.run_job(jobs.claim_one())
        return db.session.get(Job, job.id)
    finally:
        jobs._HANDLERS.pop(kind, None)


def test_job_unexpected_error_is_not_stored_raw(auth_client, app, gid, caplog):
    def boom(job):
        raise RuntimeError(f"connection failed: {SECRET}")
    with app.app_context():
        with caplog.at_level(logging.ERROR, logger="edibl.jobs"):
            done = _run_with(app, gid, "t_boom", boom)
        assert done.status == "error"
        assert "hunter2pw" not in done.error and "secret.key" not in done.error
        assert done.error  # tells the user something
        r = auth_client.get("/api/v1/jobs")
        assert "hunter2pw" not in r.get_data(as_text=True)
        # the real exception is still logged server-side
        assert "RuntimeError" in caplog.text


def test_job_domain_error_keeps_curated_message(auth_client, app, gid):
    def bad(job):
        raise jobs.JobError("That product no longer exists.")
    with app.app_context():
        done = _run_with(app, gid, "t_bad", bad)
        assert done.error == "That product no longer exists."


def test_tool_unexpected_error_not_handed_to_llm(app, caplog):
    def boom(gid, **kw):
        raise RuntimeError(f"db down: {SECRET}")
    tools = {"whats_in_stock": (boom, {}, "x")}
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(assistant, "_active_tools", lambda: tools)
    try:
        with app.app_context():
            with caplog.at_level(logging.WARNING):
                out = assistant._run_tool(1, "whats_in_stock", {}, [])
    finally:
        mp.undo()
    assert out.startswith("Tool error")  # structured failure the model can react to
    assert "hunter2pw" not in out and "secret.key" not in out


def test_tool_domain_error_keeps_curated_message(app):
    def bad(gid, **kw):
        raise assistant.ToolError("No product named 'Milk'.")
    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(assistant, "_active_tools", lambda: {"t": (bad, {}, "x")})
    try:
        with app.app_context():
            out = assistant._run_tool(1, "t", {}, [])
    finally:
        mp.undo()
    assert out == "Tool error: No product named 'Milk'."


def test_ha_notify_reason_is_redacted(auth_client, app, gid, monkeypatch):
    import httpx
    from app.services import ha
    monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
    monkeypatch.setattr(ha, "notification_message", lambda snap: "x")
    monkeypatch.setattr(ha, "sensor_snapshot", lambda g: {})

    class Boom:
        def __init__(self, *a, **k): pass
        def __enter__(self): raise httpx.ConnectError(f"failed {SECRET} password=hunter2pw")
        def __exit__(self, *a): return False
    monkeypatch.setattr(httpx, "Client", Boom)
    with app.app_context():
        out = ha.push_notification(gid)
    assert out["sent"] is False and "hunter2pw" not in out["reason"]
