"""A URL-guard refusal reaches the user through the job path (review item I).

run_job stores a failed job's message in job.error, which /jobs serves to the
UI. On master that is str(exc) of anything; open PR #121 narrows it to typed
JobError messages only (anything else becomes a fixed generic text). Either
way the guard's curated reason must survive, so AI jobs translate a
GuardRejected into a JobError carrying it (jobs.guarded_job_cfg). These tests
assert the JobError itself, so they hold whichever of the two run_job
behaviours is merged.
"""
import pytest

from app.extensions import db
from app.models import Job
from app.services import jobs, tooling


def _job(gid, kind, params):
    return Job(group_id=gid, kind=kind, params=params, status="running")


@pytest.mark.parametrize("handler", [tooling.run_categorize, tooling.run_cluster])
def test_a_refused_per_run_ai_server_is_a_job_error(app, gid, handler):
    with app.app_context():
        app.config["LLM_PROVIDER"] = "ollama"
        job = _job(gid, "categorize", {"baseUrl": "http://169.254.169.254/v1"})
        with pytest.raises(jobs.JobError) as ei:
            handler(job)
    assert "the async AI server URL is not allowed" in str(ei.value)
    assert "base URL host is not allowed" in str(ei.value)


def test_a_refused_chat_base_url_fails_the_job_instead_of_doing_nothing(app, gid):
    """A base URL refused at use (here: env-set, never saved) used to be
    swallowed per item by the best-effort completion helper."""
    with app.app_context():
        app.config["LLM_PROVIDER"] = "ollama"
        app.config["LLM_BASE_URL"] = "http://93.184.216.34:11434"
        with pytest.raises(jobs.JobError) as ei:
            tooling.run_categorize(_job(gid, "categorize", {}))
    assert "plain HTTP base URLs" in str(ei.value)


def test_run_job_stores_the_curated_reason(app, gid):
    with app.app_context():
        app.config["LLM_PROVIDER"] = "ollama"
        job = jobs.enqueue("categorize", gid,
                           {"baseUrl": "http://169.254.169.254/v1"})
        jobs.run_job(jobs.claim_one())
        done = db.session.get(Job, job.id)
    assert done.status == "error"
    assert "the async AI server URL is not allowed" in done.error
