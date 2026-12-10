# End-to-end journey tests

Playwright drives the **real, built app** (backend serving the SPA) through the core
user flows the unit/API tests can't see — add→classify, use→undo, the produce
ripeness scale, the Dashboard add button, and no-horizontal-overflow at tablet width.

## Run locally

```bash
# from the repo root
npm --prefix frontend run build          # the tests serve frontend/dist
pip install -r e2e/requirements.txt      # playwright + pytest + the app's own requirements
python -m playwright install chromium     # first time only
pytest e2e -q
```

`e2e/conftest.py` boots `backend/run.py` on a free port with a throwaway SQLite DB
(`EDIBL_DISABLE_AUTH=1`, `EDIBL_SEED_DEFAULTS=1`) and points a headless Chromium at it.
Because it drives the real app, the suite needs the app's requirements and a built
SPA; when either is missing it **skips** and names the missing step instead of failing
every journey with the same boot error. It runs in CI as the **E2E** job in
`.github/workflows/ci.yml`.

Add a new journey by dropping a `test_*` function in `e2e/test_journeys.py` — each
gets a fresh browser `page` and the shared `app_url`.
