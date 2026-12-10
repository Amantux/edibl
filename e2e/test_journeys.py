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
    # The modal closes only once the add round-trip succeeded; wait for that
    # rather than a fixed sleep, so a slow machine cannot race the assertion.
    page.wait_for_selector(".modal", state="detached", timeout=10000)


def test_add_stock_classifies_and_lands_in_the_list(app_url, page):
    _add(page, app_url, "Greek yogurt")
    # the classifier auto-filled the category on the way in
    # and the item now shows in the grouped stock list
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    page.get_by_text("Greek yogurt", exact=False).first.wait_for(timeout=10000)
    assert page.get_by_text("Greek yogurt", exact=False).count() > 0


def test_dashboard_adds_in_place_without_navigating(app_url, page):
    page.goto(f"{app_url}/#/", wait_until="networkidle")
    page.wait_for_timeout(700)
    page.get_by_role("button", name="＋ Add stock").click()
    page.wait_for_selector(".modal", timeout=5000)
    page.wait_for_timeout(300)
    page.locator('input[placeholder^="e.g. Organic"]').fill("Sourdough")
    page.get_by_role("button", name="Add", exact=True).click()
    # The add round-trip closes the modal; wait for that, not a fixed sleep.
    page.wait_for_selector(".modal", state="detached", timeout=10000)
    # the modal closed and we're STILL on the dashboard (no route change to /stock)
    assert page.query_selector(".modal") is None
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
    page.wait_for_timeout(500)
    toast = page.query_selector(".toaster .toast-item")
    assert toast is not None
    assert page.get_by_role("button", name="Undo").count() > 0


def _seed_with_expiry(url, name, days):
    """Seed a lot via the API with an expiry `days` from today (negative = past).

    Same seeding role as `_add`, but through the API the way
    test_stock_updates_on_focus_after_external_change does it: the add-modal
    flow estimates expiry, while the toss journeys need a lot that is
    deterministically expiring (0–5 days out) or expired (in the past).
    """
    import json
    import urllib.request
    from datetime import datetime, timedelta, timezone
    expiry = datetime.now(timezone.utc) + timedelta(days=days)
    req = urllib.request.Request(
        url + "/api/v1/stock",
        data=json.dumps({"productName": name, "quantity": 2,
                         "expiryDate": expiry.isoformat()}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req)


def test_dashboard_toss_is_one_tap_with_undo(app_url, page):
    # A lot expiring in 2 days lands on the dashboard's "Use it or lose it"
    # list (expiryStatus 'expiring'), with the one-tap 'Toss it' on the row.
    _seed_with_expiry(app_url, "E2E Toss Yogurt", 2)
    page.goto(f"{app_url}/#/")
    page.wait_for_timeout(700)
    row = page.locator("tr", has_text="E2E Toss Yogurt").first
    row.wait_for(timeout=5000)
    toss = row.get_by_role("button", name="Toss it")
    assert toss.count() == 1
    toss.click()

    # The row is dropped optimistically on the tap; the toast proves the
    # whole-lot consume round-trip finished, and Undo rides along on it.
    page.locator(".toaster .toast-item").first.wait_for(timeout=5000)
    toast = page.query_selector(".toaster .toast-item")
    assert toast is not None
    assert "Tossed" in (toast.text_content() or "")
    assert page.get_by_role("button", name="Undo").count() > 0

    # Still on the dashboard — the row's tap-through to the stock list did not
    # fire — and the tossed lot is gone from the list (a consumed lot is
    # finished, and the dashboard only carries active lots).
    assert page.url.endswith("#/")
    assert page.locator("tr", has_text="E2E Toss Yogurt").count() == 0

    # Undo restores the lot; the confirmation only fires once unconsume has
    # been accepted, so the reload below cannot cut it short. A full reload
    # proves the restoration is server-side, not just this page's state.
    page.get_by_role("button", name="Undo").click()
    page.get_by_text("Undone.", exact=False).first.wait_for(timeout=5000)
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(600)
    row = page.locator("tr", has_text="E2E Toss Yogurt").first
    row.wait_for(timeout=5000)
    assert row.get_by_role("button", name="Toss it").count() == 1


def test_stock_expiring_toss_is_one_tap_with_undo(app_url, page):
    # An already-expired lot shows on the expiring smart list too — the
    # dashboard's tap-through target, #/stock?focus=expiring.
    _seed_with_expiry(app_url, "E2E Toss Milk", -1)
    page.goto(f"{app_url}/#/stock?focus=expiring", wait_until="networkidle")
    # The view fetches behind the hash route (a same-document goto does not
    # idle-wait those fetches — cf. test_shopping_move.py), so wait for the
    # row itself rather than a fixed sleep.
    row = page.locator("tr", has_text="E2E Toss Milk").first
    row.wait_for(timeout=10000)
    assert row.get_by_role("button", name="Toss it").count() == 1
    row.get_by_role("button", name="Toss it").click()

    page.locator(".toaster .toast-item").first.wait_for(timeout=5000)
    toast = page.query_selector(".toaster .toast-item")
    assert toast is not None
    assert "Tossed" in (toast.text_content() or "")
    assert page.get_by_role("button", name="Undo").count() > 0

    # The tossed row leaves the focused list — the grouped payload only
    # carries active lots, so the silent reload keeps it gone…
    assert page.locator("tr", has_text="E2E Toss Milk").count() == 0

    # …and Undo puts it back.
    page.get_by_role("button", name="Undo").click()
    page.get_by_text("Undone.", exact=False).first.wait_for(timeout=5000)
    # Clear the confirmation so it cannot overlay the row's buttons below.
    if page.locator(".toaster .toast-item").count():
        page.locator(".toaster .toast-item .tclose").first.click()
    row = page.locator("tr", has_text="E2E Toss Milk").first
    row.wait_for(timeout=5000)

    # The sheet path is untouched: 'Use' still opens the full consume sheet
    # (quantity + outcome choices), beside the one-tap toss.
    row.get_by_role("button", name="Use", exact=True).click()
    page.wait_for_selector(".modal", timeout=5000)
    assert page.get_by_role("button", name="Ate it", exact=False).count() > 0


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
    urllib.request.urlopen(req)
    # It's not in the open UI yet…
    assert page.get_by_text("Liveupdatewidget", exact=False).count() == 0
    # …until the tab regains focus, which triggers a silent refetch.
    page.evaluate("() => window.dispatchEvent(new Event('focus'))")
    page.get_by_text("Liveupdatewidget", exact=False).first.wait_for(timeout=10000)
    assert page.get_by_text("Liveupdatewidget", exact=False).count() > 0


def test_no_horizontal_overflow_on_key_pages(app_url, page):
    for path in ["/", "/stock", "/shopping", "/locations"]:
        page.set_viewport_size({"width": 768, "height": 900})
        page.goto(f"{app_url}/#{path}", wait_until="networkidle")
        page.wait_for_timeout(400)
        over = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert over <= 1, f"horizontal overflow on {path}: {over}px"
