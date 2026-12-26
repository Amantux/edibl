"""Choosing which food a product is, through the real UI on a phone-sized screen."""
import json
import urllib.request

import pytest


def _api(url, method, path, body=None):
    req = urllib.request.Request(
        f"{url}/api/v1{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"null")


def _add(url, name, **product):
    lot = _api(url, "POST", "/stock", {"name": name, "quantity": 1, "unit": "count"})
    pid = lot["product"]["id"]
    _api(url, "PUT", f"/products/{pid}", product)
    return pid


def _status(url, pid):
    got = _api(url, "GET", f"/products/{pid}/food-identity")
    return got["status"], (got["food"] or {}).get("name"), got["dismissed"]


@pytest.fixture()
def phone(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
    page = ctx.new_page()
    page.set_default_timeout(15000)
    yield page
    ctx.close()


@pytest.fixture()
def only(app_url):
    """Answer everything the other journeys left behind, so this list is ours."""
    while True:
        items = _api(app_url, "GET", "/products/food-queue?limit=10")["items"]
        if not items:
            return
        for i in items:
            _api(app_url, "POST", f"/products/{i['product']['id']}/food-identity/dismiss")


def _tap(page, name, **kw):
    """Tap once the button takes taps: a new card ignores them for a moment."""
    page.get_by_role("button", name=name, **kw).first.click()


def test_match_foods_one_at_a_time_with_undo(app_url, phone, only):
    lurpak = _add(app_url, "Lurpak", brand="Lurpak", family="Butter")
    paste = _add(app_url, "Zz gochujang", family="")

    phone.goto(f"{app_url}/#/review")
    phone.get_by_role("link", name="Match foods").click()
    phone.get_by_role("heading", name="Lurpak").wait_for()
    assert phone.get_by_text("2 left").count() == 1

    _tap(phone, "Butter, salted")
    phone.get_by_role("heading", name="Zz gochujang").wait_for()
    assert _status(app_url, lurpak) == ("current", "Butter, salted", False)

    _tap(phone, "Undo")
    phone.get_by_role("heading", name="Lurpak").wait_for()
    assert _status(app_url, lurpak) == ("none", None, False)

    phone.get_by_label("Search for a food").fill("salted butter")
    _tap(phone, "Butter, salted")
    phone.get_by_role("heading", name="Zz gochujang").wait_for()
    assert phone.get_by_label("Search for a food").input_value() == ""
    _tap(phone, "Nothing fits")
    phone.get_by_role("heading", name="All done").wait_for()
    assert _status(app_url, lurpak)[0] == "current"
    assert _status(app_url, paste) == ("none", None, True)

    phone.goto(f"{app_url}/#/review")
    phone.wait_for_load_state("networkidle")
    assert phone.get_by_role("link", name="Match foods").count() == 0


def test_when_edibl_is_not_sure_it_says_so_and_skipping_is_the_main_choice(app_url, phone, only):
    _add(app_url, "Pistachio Milk")
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Pistachio Milk").wait_for()
    phone.get_by_text("isn\u2019t suggesting anything").wait_for()
    # Someone with an allergy would read "safe" as a verdict on the food.
    assert "safe" not in phone.locator("main").inner_text().lower()
    assert "secondary" in phone.get_by_role("button", name="Stop asking").get_attribute("class")
    assert not phone.get_by_role("button", name="Skip for now").get_attribute("class")


def test_a_products_food_can_be_changed_and_cleared_in_stock(app_url, phone, only):
    pid = _add(app_url, "E2E Lurpak", family="Butter")
    phone.goto(f"{app_url}/#/stock")
    phone.get_by_placeholder("Search stock", exact=False).fill("E2E Lurpak")
    phone.locator("tr.grp").first.click()
    phone.locator("tr.lot", has_text="E2E Lurpak").get_by_role("button", name="⋯").click()

    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_text("Food: not chosen").wait_for()
    sheet.get_by_role("button", name="Choose").click()
    sheet.get_by_role("button", name="Butter, salted").click()
    sheet.get_by_text("Butter, salted").wait_for()
    sheet.get_by_role("button", name="Change").wait_for()
    assert _status(app_url, pid)[:2] == ("current", "Butter, salted")

    sheet.get_by_role("button", name="Clear").click()
    sheet.get_by_text("Food: not chosen").wait_for()
    assert _status(app_url, pid)[0] == "none"


def test_clear_in_stock_keeps_a_newer_answer(app_url, phone, only):
    """The sheet was opened before somebody else changed the food."""
    pid = _add(app_url, "E2E Two Phones", family="Butter")
    identity = f"/products/{pid}/food-identity"
    _api(app_url, "PUT", identity, {"foodKey": "usda:169640"})
    phone.goto(f"{app_url}/#/stock")
    phone.get_by_placeholder("Search stock", exact=False).fill("E2E Two Phones")
    phone.locator("tr.grp").first.click()
    phone.locator("tr.lot", has_text="E2E Two Phones").get_by_role("button", name="⋯").click()
    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_text("Honey").wait_for()
    _api(app_url, "PUT", identity, {"foodKey": "usda:168384"})

    sheet.get_by_role("button", name="Clear").click()
    phone.get_by_text("already answered on another device", exact=False).wait_for()
    sheet.get_by_text("Honey").wait_for(state="detached")
    assert _status(app_url, pid)[0] == "current"


def test_no_list_of_foods_is_not_shown_as_finished(app_url, phone):
    phone.route("**/products/food-queue*", lambda r: r.fulfill(
        json={"available": False, "total": 0, "items": []}))
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Matching isn’t available").wait_for()
    assert phone.get_by_text("All done").count() == 0


def test_a_failed_save_stays_on_the_product(app_url, phone, only):
    pid = _add(app_url, "E2E Offline", family="Butter")
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="E2E Offline").wait_for()
    phone.route("**/food-identity", lambda r: r.abort())
    _tap(phone, "Butter, salted")
    phone.get_by_role("alert").get_by_text("Couldn’t reach Edibl", exact=False).wait_for()
    assert phone.get_by_role("heading", name="E2E Offline").count() == 1
    assert _status(app_url, pid)[0] == "none"
