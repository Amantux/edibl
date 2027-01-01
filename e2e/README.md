# End-to-end journey tests

Playwright drives the **real, built app** (backend serving the SPA) through the core
user flows the unit/API tests can't see — add→classify, use→undo, the produce
ripeness scale, the Dashboard add button, and no-horizontal-overflow at tablet width.

## Run locally

```bash
# from the repo root
npm --prefix frontend run build          # the tests serve frontend/dist
pip install -r e2e/requirements.txt      # includes the backend's runtime deps —
                                         # conftest.py boots the real backend
python -m playwright install chromium     # first time only
pytest e2e -q
```

`e2e/conftest.py` boots `backend/run.py` on a free port with a throwaway SQLite DB
(`EDIBL_DISABLE_AUTH=1`, `EDIBL_SEED_DEFAULTS=1`) and points a headless Chromium at it.
It runs in CI as the **E2E** job in `.github/workflows/ci.yml`.
If `frontend/dist` is absent, the suite skips (exit 0) naming the build command above —
the journeys need the built SPA, and a runner that hasn't executed the build step
shouldn't read as a broken suite; CI builds the SPA first, so there the journeys
always run.

If the chromium binary is not installed (the `playwright install` step was skipped —
e.g. a fresh sandbox provisioned from requirements alone), the journeys are **skipped**
with a message naming the missing piece; the rest of the test suite is unaffected.
Where the binary is installed, the journeys run in full.

Add a new journey by dropping a `test_*` function in `e2e/test_journeys.py` — each
gets a fresh browser `page` and the shared `app_url`.
