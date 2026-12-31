"""End-to-end journey tests: boot the real backend serving the built SPA, drive it
with a headless browser. Run with `pytest e2e` from the repo root AFTER building the
frontend (`npm --prefix frontend run build`). Chromium comes from Playwright.

These cover the user-facing flows the unit/API tests can't: the browser actually
clicking through add→classify, consume→undo, mark-low, reconcile, and review.

The suite needs a provisioned environment: the built SPA (frontend/dist), the
backend's Python dependencies on the interpreter's path and a Playwright Chromium
install. Where any of them is missing the affected tests SKIP with the fix in the
reason — an unprovisioned sandbox is not a product failure, and CI (which
provisions all three) runs them for real."""
import contextlib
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
BACKEND = os.path.join(ROOT, "backend")
DIST = os.path.join(ROOT, "frontend", "dist")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _opener():
    """A url opener that never routes a 127.0.0.1 call through an ambient
    HTTP(S)_PROXY (the app under test is on this machine)."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


@pytest.fixture(scope="session", autouse=True)
def built_spa():
    """The journeys drive the BUILT SPA; without frontend/dist every page the
    browser opens is a 404. When the build step hasn't run, skip the suite —
    naming the exact command — instead of failing: an environment that simply
    hasn't provisioned the frontend must not read as a broken suite. Autouse +
    session scope so the skip fires before the browser/app_url fixtures, which
    would otherwise attempt a playwright launch first."""
    if not os.path.isfile(os.path.join(DIST, "index.html")):
        pytest.skip("frontend/dist is missing — build the SPA first: "
                    "npm --prefix frontend run build (see e2e/README.md)")


def _backend_python():
    """An interpreter that can ``import app`` from the backend dir, else None.

    How pytest was launched decides what a bare ``python3`` on PATH is: the
    system interpreter (which may need PYTHONPATH to see the backend deps), a
    venv's, or a wrapper. Rather than assume, probe the plausible candidates —
    each in the SAME environment the server subprocess would inherit — and use
    the first that can actually import the app.
    """
    seen = set()
    for cand in (sys.executable, shutil.which("python3"), shutil.which("python")):
        if not cand or cand in seen:
            continue
        seen.add(cand)
        try:
            r = subprocess.run([cand, "-c", "import app"], cwd=BACKEND,
                               capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            return cand
    return None


def _stderr_tail(path, lines=15):
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode(errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    return "\n".join(text.splitlines()[-lines:])


@contextlib.contextmanager
def serve(before=None, **extra_env):
    """Run the real app on a free port and yield its URL. `before(py, env)` runs
    first, for what the container's entrypoint does ahead of the server."""
    py = _backend_python()
    if py is None:
        pytest.skip("no interpreter can import the edibl backend — install the "
                    "backend requirements (or set PYTHONPATH to them) to run e2e")
    port = _free_port()
    tmpdir = tempfile.mkdtemp()
    db = os.path.join(tmpdir, "e2e.db")
    errpath = os.path.join(tmpdir, "backend.err")
    env = {**os.environ, "EDIBL_DISABLE_AUTH": "1", "EDIBL_SEED_DEFAULTS": "1",
           "EDIBL_PORT": str(port), "EDIBL_DATABASE_URL": f"sqlite:///{db}",
           "EDIBL_FRONTEND_DIST": DIST, **extra_env}
    if before:
        before(py, env)
    errfh = open(errpath, "wb")
    # The probed interpreter, not a bare "python3": the probe just proved it
    # can import the app in this exact environment.
    proc = subprocess.Popen([py, "run.py"], cwd=BACKEND, env=env,
                            stdout=subprocess.DEVNULL, stderr=errfh)
    # A health check of 127.0.0.1 must never be routed through an ambient
    # HTTP(S)_PROXY, so poll with a proxy-free opener.
    health = _opener()
    base = f"http://127.0.0.1:{port}"
    up = False
    try:
        # Generous window: a cold interpreter + migrations + seed on a loaded
        # box can outlast the old 10s. A backend that DIES at boot is reported
        # with its stderr instead of being waited on.
        for _ in range(150):
            if proc.poll() is not None:
                break
            try:
                health.open(base + "/api/v1/meta", timeout=1)
                up = True
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        if not up:
            tail = _stderr_tail(errpath)
            raise RuntimeError(
                "edibl backend did not start for e2e"
                + (f"; backend stderr:\n{tail}" if tail else ""))
        yield base
    finally:
        errfh.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()


@pytest.fixture(scope="session")
def app_url():
    with serve() as base:
        yield base


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            # A missing Chromium download is a provisioning gap, not a product
            # failure; anything else (a browser that installs but won't run)
            # is a real error and must surface.
            msg = str(exc)
            if "Executable doesn't exist" in msg or "playwright install" in msg:
                pytest.skip("chromium is not installed for e2e — run: "
                            "python -m playwright install chromium")
            raise
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1100, "height": 900})
    pg = ctx.new_page()
    yield pg
    ctx.close()