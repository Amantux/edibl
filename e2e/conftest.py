"""End-to-end journey tests: boot the real backend serving the built SPA, drive it
with a headless browser. Run with `pytest e2e` from the repo root AFTER building the
frontend (`npm --prefix frontend run build`). Chromium comes from Playwright.

These cover the user-facing flows the unit/API tests can't: the browser actually
clicking through add→classify, consume→undo, mark-low, reconcile, and review."""
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# First boot runs the alembic migrations and the default seeding, so a cold
# machine needs more than the few hundred milliseconds a warm one takes.
BOOT_TIMEOUT = 60.0

# What the app under test imports at boot. The fixture launches it with
# sys.executable, so "can this process import it" is exactly "can the child".
APP_MODULES = ("flask", "sqlalchemy", "alembic", "httpx")


def _unmet_prerequisite():
    """Why these journeys cannot run here, or None.

    The suite drives the real application, so it needs the app's own
    requirements (e2e/requirements.txt pulls them in) and a built SPA. Without
    them every journey would fail on the same boot traceback / 404 and say
    nothing about the code; one skip that names the fix is the honest report.
    """
    missing = [name for name in APP_MODULES if importlib.util.find_spec(name) is None]
    if missing:
        return ("the app's requirements are not installed for this interpreter (missing "
                + ", ".join(missing) + "): pip install -r e2e/requirements.txt")
    if not os.path.isfile(os.path.join(ROOT, "frontend", "dist", "index.html")):
        return "frontend/dist is not built: npm --prefix frontend run build"
    return None


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _log_tail(path, lines=40):
    try:
        with open(path, "r", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return "<no backend output>"


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        proc.kill()


@pytest.fixture(scope="session")
def app_url():
    unmet = _unmet_prerequisite()
    if unmet:
        pytest.skip(f"e2e drives the real app; {unmet}")
    port = _free_port()
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "e2e.db")
    log_path = os.path.join(tmp, "backend.log")
    env = {**os.environ, "EDIBL_DISABLE_AUTH": "1", "EDIBL_SEED_DEFAULTS": "1",
           "EDIBL_PORT": str(port), "EDIBL_DATABASE_URL": f"sqlite:///{db}",
           "EDIBL_FRONTEND_DIST": os.path.join(ROOT, "frontend", "dist")}
    # sys.executable, not "python3": the app must run under the interpreter that
    # runs pytest, because that is the one the backend requirements are
    # installed for (CI installs them for pytest, not for the PATH's python).
    # stdout/stderr go to a file so a failed boot explains itself instead of
    # presenting as a bare timeout.
    with open(log_path, "wb") as log:
        proc = subprocess.Popen([sys.executable, "run.py"], cwd=os.path.join(ROOT, "backend"),
                                env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + BOOT_TIMEOUT
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"edibl backend exited before it was ready (status {proc.returncode}):\n"
                    + _log_tail(log_path))
            try:
                urllib.request.urlopen(base + "/api/v1/meta", timeout=1)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        else:
            raise RuntimeError(
                f"edibl backend did not start for e2e within {BOOT_TIMEOUT:.0f}s:\n"
                + _log_tail(log_path))
    except BaseException:
        _stop(proc)
        raise
    yield base
    _stop(proc)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - the binaries are a setup step, not the code under test
            if "Executable doesn't exist" not in str(exc):
                raise
            pytest.skip("chromium is not installed: python -m playwright install chromium")
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1100, "height": 900})
    pg = ctx.new_page()
    yield pg
    ctx.close()
