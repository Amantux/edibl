"""End-to-end journey tests: boot the real backend serving the built SPA, drive it
with a headless browser. Run with `pytest e2e` from the repo root AFTER building the
frontend (`npm --prefix frontend run build`). Chromium comes from Playwright.
When the build hasn't run, the suite skips (naming the build command) instead of
failing — an unprovisioned environment must not read as a broken suite.

These cover the user-facing flows the unit/API tests can't: the browser actually
clicking through add→classify, consume→undo, mark-low, reconcile, and review."""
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
DIST = os.path.join(ROOT, "frontend", "dist")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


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


@pytest.fixture(scope="session")
def app_url():
    port = _free_port()
    db = os.path.join(tempfile.mkdtemp(), "e2e.db")
    env = {**os.environ, "EDIBL_DISABLE_AUTH": "1", "EDIBL_SEED_DEFAULTS": "1",
           "EDIBL_PORT": str(port), "EDIBL_DATABASE_URL": f"sqlite:///{db}",
           "EDIBL_FRONTEND_DIST": DIST}
    # sys.executable, not "python3": the interpreter running pytest is the one
    # the project's dependencies were installed into. Hardcoding "python3"
    # resolves via PATH and can pick a different interpreter (e.g. a system
    # python without flask when pytest comes from a venv that isn't on PATH),
    # so the backend dies at import and every journey errors in setup.
    #
    # The backend's output is captured, not DEVNULL: when the boot fails its
    # traceback must reach the test report. With the output swallowed, every
    # boot failure — a missing dependency, a bad config, a crash — looks
    # exactly like a slow machine.
    log_path = os.path.join(tempfile.gettempdir(), f"edibl-e2e-backend-{port}.log")
    log = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, "run.py"], cwd=os.path.join(ROOT, "backend"),
                            env=env, stdout=log, stderr=subprocess.STDOUT)

    def boot_failed(reason):
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        log.close()
        try:
            with open(log_path, "r", errors="replace") as fh:
                tail = "".join(fh.readlines()[-15:])
        except OSError:
            tail = "(no backend output captured)"
        raise RuntimeError(
            f"edibl backend did not start for e2e: {reason}\n"
            f"--- backend output (tail); full log: {log_path} ---\n{tail}"
            f"--- end of backend output ---")

    # A health check of 127.0.0.1 must never be routed through an ambient
    # HTTP(S)_PROXY, so poll with a proxy-free opener.
    health = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{port}"
    # A cold boot (migrations + seed defaults) takes ~2s on a dev machine;
    # 90s absorbs a cold, loaded CI box. A dead process ends the wait at once
    # with its traceback, so the budget only costs time on a genuinely slow
    # boot — never on a crash.
    deadline = time.time() + 90
    started = False
    while time.time() < deadline:
        rc = proc.poll()
        if rc is not None:
            boot_failed(f"process exited (rc={rc}) during boot")
        try:
            health.open(base + "/api/v1/meta", timeout=1)
            started = True
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    if not started:
        boot_failed("no response within 90s while the process was still running")
    yield base
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        proc.kill()
    log.close()
    try:
        os.remove(log_path)
    except OSError:
        pass


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    ctx = browser.new_context(viewport={"width": 1100, "height": 900})
    pg = ctx.new_page()
    yield pg
    ctx.close()
