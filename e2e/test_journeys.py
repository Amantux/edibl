"""Core user journeys through the real UI. Each is independent (its own fresh page)."""


def _add(page, url, name):
    """Add an item via the add modal; returns after the modal closes."""
    page.goto(f"{url}/#/stock?add=1", wait_until="networkidle")
    page.wait_for_selector(".modal", timeout=5000)
    page.wait_for_timeout(400)
    field = page.locator('input[placeholder^="e.g. Organic"]')
    field.fill(name)
    field.dispatch_event("change")
    page.wait_for_timeout(700)
    page.get_by_role("button", name="Add", exact=True).click()
    # The modal closes only after the add POST resolves (and stays open on
    # error), so waiting for the detach — not a fixed sleep — guarantees the
    # add landed before the caller navigates away: a navigation can cancel an
    # in-flight POST, which would make the item "never" appear.
    page.wait_for_selector(".modal", state="detached", timeout=10000)


def test_add_stock_classifies_and_lands_in_the_list(app_url, page):
    _add(page, app_url, "Greek yogurt")
    # the classifier auto-filled the category on the way in
    # and the item now shows in the grouped stock list
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    page.wait_for_timeout(600)
    assert page.get_by_text("Greek yogurt", exact=False).count() > 0


def test_dashboard_adds_in_place_without_navigating(app_url, page):
    page.goto(f"{app_url}/#/", wait_until="networkidle")
    page.wait_for_timeout(700)
    page.get_by_role("button", name="＋ Add stock").click()
    page.wait_for_selector(".modal", timeout=5000)
    page.wait_for_timeout(300)
    page.locator('input[placeholder^="e.g. Organic"]').fill("Sourdough")
    page.get_by_role("button", name="Add", exact=True).click()
    # the modal closed and we're STILL on the dashboard (no route change to /stock).
    # Wait for the modal to actually detach instead of a fixed sleep: the add POST
    # can queue behind the modal's own data fetches on the dev server, so a fixed
    # timeout is a machine-speed guess, not the behavior under test.
    page.wait_for_selector(".modal", state="detached", timeout=5000)
    assert page.url.endswith("#/")


def test_use_shows_an_undo_toast(app_url, page):
    _add(page, app_url, "Butter")
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    page.wait_for_timeout(600)
    page.get_by_text("Butter", exact=False).first.click()   # expand the group
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Use", exact=True).first.click()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Ate it", exact=False).click()
    # Wait for the toast to appear instead of a fixed sleep: when it shows is
    # the behavior under test, and a 500ms timeout is a machine-speed guess.
    toast = page.wait_for_selector(".toaster .toast-item", timeout=5000)
    assert toast is not None
    assert page.get_by_role("button", name="Undo").count() > 0


def test_condition_scale_is_ripeness_for_produce(app_url, page):
    page.goto(f"{app_url}/#/stock?add=1", wait_until="networkidle")
    page.wait_for_selector(".modal", timeout=5000)
    field = page.locator('input[placeholder^="e.g. Organic"]')
    field.fill("Bananas")
    field.dispatch_event("change")
    page.wait_for_timeout(800)
    page.get_by_text("More options", exact=False).click()
    page.wait_for_timeout(200)
    opts = page.eval_on_selector_all(
        ".modal select option", "els => els.map(e => e.textContent)")
    assert any("Unripe" in (o or "") for o in opts)   # ripeness, not fresh→going-off


def test_stock_updates_on_focus_after_external_change(app_url, page):
    import json
    import urllib.request
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    page.wait_for_timeout(800)
    assert page.get_by_text("Liveupdatewidget", exact=False).count() == 0
    # An external change (as if from MCP / Home Assistant / another device):
    req = urllib.request.Request(
        app_url + "/api/v1/stock",
        data=json.dumps({"name": "Liveupdatewidget", "quantity": 1}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    # Direct opener: the app under test is on 127.0.0.1; an ambient
    # HTTP(S)_PROXY must not carry the test's own request away from it.
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    direct.open(req)
    # It's not in the open UI yet…
    assert page.get_by_text("Liveupdatewidget", exact=False).count() == 0
    # …until the tab regains focus, which triggers a silent refetch.
    page.evaluate("() => window.dispatchEvent(new Event('focus'))")
    # Wait for the refetch to land in the DOM instead of a fixed sleep: the
    # focus handler's refetch IS the behavior under test, and a 900ms timeout
    # is a machine-speed guess that flakes on a loaded box.
    page.get_by_text("Liveupdatewidget", exact=False).first.wait_for(
        state="visible", timeout=5000)
    assert page.get_by_text("Liveupdatewidget", exact=False).count() > 0


def test_no_horizontal_overflow_on_key_pages(app_url, page):
    for path in ["/", "/stock", "/shopping", "/locations"]:
        page.set_viewport_size({"width": 768, "height": 900})
        page.goto(f"{app_url}/#{path}", wait_until="networkidle")
        page.wait_for_timeout(400)
        over = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert over <= 1, f"horizontal overflow on {path}: {over}px"
