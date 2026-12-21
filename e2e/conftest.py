"""End-to-end journey tests: boot the real backend serving the built SPA, drive it
with a headless browser. Run with `pytest e2e` from the repo root AFTER building the
frontend (`npm --prefix frontend run build`). Chromium comes from Playwright.

Both are environment prerequisites, not product behaviour: when one is missing the
suite SKIPS with an actionable message instead of failing (CI's e2e job builds the
frontend and installs Chromium first, so the journeys run for real there). A bare
`pytest` on a fresh checkout — where `frontend/dist` is gitignored and Playwright
browsers were never downloaded — stays green on infrastructure it was never given.

These cover the user-facing flows the unit/API tests can't: the browser actually
clicking through add→classify, consume→undo, mark-low, reconcile, and review."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST_INDEX = os.path.join(ROOT, "frontend", "dist", "index.html")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _tail(path, limit=4000):
    """Last `limit` bytes of a file, for failure messages."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return "<no backend log>"


@pytest.fixture(scope="session", autouse=True)
def _frontend_built():
    # `frontend/dist` is gitignored, so a fresh checkout has no built SPA and the
    # journeys would have nothing real to drive. Skip — a documented prerequisite
    # is missing, not a regression.
    if not os.path.isfile(DIST_INDEX):
        pytest.skip("frontend not built — run `npm --prefix frontend run build` "
                    "before `pytest e2e` (see the e2e/conftest docstring)")


@pytest.fixture(scope="session")
def app_url():
    port = _free_port()
    tmpdir = tempfile.mkdtemp(prefix="edibl-e2e-")
    db = os.path.join(tmpdir, "e2e.db")
    logpath = os.path.join(tmpdir, "backend.log")
    env = {**os.environ, "EDIBL_DISABLE_AUTH": "1", "EDIBL_SEED_DEFAULTS": "1",
           "EDIBL_PORT": str(port), "EDIBL_DATABASE_URL": f"sqlite:///{db}",
           "EDIBL_FRONTEND_DIST": os.path.join(ROOT, "frontend", "dist")}
    # sys.executable, not bare "python3": the interpreter running pytest is the
    # one that has the backend dependencies (CI installs backend + e2e
    # requirements together). A bare python3 can resolve to a different
    # interpreter without them, and the child then dies on import — surfacing
    # here as "backend did not start".
    #
    # The child's output goes to a log (not DEVNULL) and the wait is a deadline,
    # not 50 fixed polls: a cold start — first-run .pyc compilation of a fresh
    # venv, then Alembic migrate and reference seeding under the DATA_DIR lock —
    # outgrew the old 10 s budget on slow boxes, and a crashed child was
    # invisible. Failures now carry the child's own log tail, and a child that
    # dies exits fast instead of burning the whole budget.
    deadline = time.monotonic() + 120.0
    log = open(logpath, "wb")
    proc = subprocess.Popen([sys.executable, "run.py"], cwd=os.path.join(ROOT, "backend"),
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        probe_error = None
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                raise RuntimeError(
                    f"edibl backend exited during e2e startup (rc={rc}); "
                    f"log tail:\n{_tail(logpath)}")
            try:
                urllib.request.urlopen(base + "/api/v1/meta", timeout=1)
                break
            except Exception as exc:  # noqa: BLE001
                probe_error = exc
                time.sleep(0.2)
        else:
            raise RuntimeError(
                f"edibl backend did not answer /api/v1/meta within 120 s "
                f"(last probe: {probe_error!r}); log tail:\n{_tail(logpath)}")
        yield base
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                proc.kill()
        log.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        exe = p.chromium.executable_path
        if not exe or not os.path.exists(exe):
            pytest.skip("Playwright chromium is not installed — run "
                        "`python -m playwright install chromium` "
                        "(see the e2e/conftest docstring)")
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1100, "height": 900})
    pg = ctx.new_page()
    yield pg
    ctx.close()