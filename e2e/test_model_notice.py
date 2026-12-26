"""A saved model that OpenAI is shutting down: the warning under the model box, its
button that fills the box, and that only Save saves. No provider is asked: the model
list is answered here."""

API = "/api/v1/assistant"
OLD, NEW = "gpt-4o-mini", "gpt-6-luna"


def test_one_tap_fills_the_new_model_and_save_keeps_it(app_url, page):
    page.route("**/assistant/models", lambda r: r.fulfill(json={"models": []}))
    call = page.request
    try:
        call.put(app_url + API + "/settings", data={"provider": "openai", "model": OLD})
        call.put(app_url + API + "/job-settings", data={"enrich": {"model": OLD}})
        page.goto(f"{app_url}/#/settings", wait_until="networkidle")
        lines = page.locator(".model-notice")
        lines.nth(1).wait_for(timeout=5000)
        assert lines.count() == 2 and "14 January 2027" in lines.first.inner_text()

        # About the saved settings only: gone while the box or the address differs.
        box = page.locator('input[list="assistant-models"]')
        url = page.locator(".card", has=box).locator('input[placeholder^="https://api.openai.com"]')
        for field, other, saved in ((box, "gpt-5.5", OLD), (url, "https://gw.example/v1", "")):
            field.fill(other)
            assert lines.count() == 1
            field.fill(saved)
            assert lines.count() == 2

        lines.first.get_by_role("button", name=f"Use {NEW}").click()
        assert box.input_value() == NEW
        assert lines.first.inner_text() == f"Now select Save to use {NEW}."
        assert lines.first.evaluate("e => e === document.activeElement")
        assert call.get(app_url + API + "/settings").json()["model"] == OLD   # not saved yet

        card = page.locator(".card", has=box)
        card.get_by_role("button", name="Save", exact=True).click()
        lines.nth(1).wait_for(state="detached", timeout=5000)
        assert call.get(app_url + API + "/settings").json()["model"] == NEW

        # Another provider: the line is about OpenAI, so it goes away.
        jobs = page.locator(".card", has=page.get_by_role("heading", name="AI for background tasks"))
        jobs.locator("select").first.select_option("ollama")
        assert lines.count() == 0
    finally:
        call.delete(app_url + API + "/settings")
        call.put(app_url + API + "/job-settings", data={"enrich": {"provider": "", "model": ""}})
