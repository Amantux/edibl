"""A URL-guard refusal reaches the user through the job path (review item I).

run_job stores a failed job's message in job.error, which /jobs serves to the
UI. On master that is str(exc) of anything; open PR #121 narrows it to typed
JobError messages only (anything else becomes a fixed generic text). Either
way the guard's curated reason must survive, so AI jobs translate a
GuardRejected into a JobError carrying it (jobs.guarded_job_cfg). These tests
assert the JobError itself, so they hold whichever of the two run_job
behaviours is merged.
"""
import httpx
import pytest

from app.extensions import db
from app.models import Job, Product
from app.services import enrich, jobs, tooling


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


# --- refusals raised mid-job, after the up-front check passed --------------------

JOBS = {"categorize": tooling.run_categorize, "cluster": tooling.run_cluster,
        "enrich": jobs._enrich_job}


@pytest.fixture
def one_product(app, gid, monkeypatch):
    app.config.update(LLM_PROVIDER="openai", LLM_BASE_URL="https://93.184.216.34/v1",
                      OLLAMA_SEARCH_KEY="k")
    monkeypatch.setattr(enrich, "web_search", lambda q, **kw: [
        {"title": "Oat Milk", "content": "a snippet", "url": "https://x.example"}])
    with app.app_context():
        for name in ("Oat Milk", "Oat Milk 1L"):
            db.session.add(Product(group_id=gid, name=name))
        db.session.commit()


def _answer(monkeypatch, status, **kw):
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(
        **{**k, "transport": httpx.MockTransport(lambda r: httpx.Response(status, **kw))}))


@pytest.mark.parametrize("kind", JOBS)
def test_a_refusal_mid_job_fails_the_job_with_the_reason(app, gid, one_product,
                                                         monkeypatch, kind):
    """The base URL is fine; its answer redirects inward. The helpers used to
    swallow that per item: categorize ended "done, applied: 0", enrich "done"
    on the search snippet."""
    _answer(monkeypatch, 307, headers={"Location": "https://192.168.1.1/admin"})
    with app.app_context():
        with pytest.raises(jobs.JobError, match="may not redirect to a private"):
            JOBS[kind](_job(gid, kind, {}))


@pytest.mark.parametrize("kind", JOBS)
def test_a_withheld_operator_key_fails_the_job_with_the_reason(app, gid, one_product,
                                                               monkeypatch, kind):
    app.config["LLM_API_KEY"] = "operator-env-key"
    _answer(monkeypatch, 401)
    with app.app_context():
        with pytest.raises(jobs.JobError, match="enter a key for this base URL"):
            JOBS[kind](_job(gid, kind, {"baseUrl": "https://93.184.216.35/v1"}))


@pytest.mark.parametrize("kind", JOBS)
@pytest.mark.parametrize("status", [401, 500])
def test_an_ordinary_model_failure_still_skips_the_item(app, gid, one_product,
                                                        monkeypatch, kind, status):
    _answer(monkeypatch, status)
    with app.app_context():
        result = JOBS[kind](_job(gid, kind, {}))
        if kind == "enrich":  # falls back to the snippet, as before
            assert result["described"] == 2
            assert "a snippet" in db.session.query(Product).first().search_text


def test_enrich_checks_its_ai_server_up_front(app, gid, one_product):
    with app.app_context():
        with pytest.raises(jobs.JobError, match="the async AI server URL is not allowed"):
            jobs._enrich_job(_job(gid, "enrich", {"baseUrl": "http://169.254.169.254/v1"}))


def test_enrich_refuses_a_bad_chat_base_url_even_with_nothing_to_do(app, gid):
    """Up front means before the first item, not when one happens to call out."""
    app.config.update(LLM_PROVIDER="openai", LLM_BASE_URL="http://93.184.216.34/v1",
                      OLLAMA_SEARCH_KEY="k")
    with app.app_context():
        with pytest.raises(jobs.JobError, match="use https://"):
            jobs._enrich_job(_job(gid, "enrich", {}))


def test_the_interactive_describe_keeps_its_snippet_fallback(app, one_product, monkeypatch):
    """POST /products/<id>/describe has no job to fail; a refusal there must not
    become a 500."""
    _answer(monkeypatch, 307, headers={"Location": "https://192.168.1.1/admin"})
    with app.app_context():
        assert enrich.describe({"name": "Oat Milk"})["description"] == "a snippet"
