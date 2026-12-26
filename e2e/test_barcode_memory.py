"""Scanning a barcode this household has answered about before."""
import json
import urllib.request

import pytest

HONEY = "usda:169640"


def _api(url, method, path, body=None):
    req = urllib.request.Request(
        f"{url}/api/v1{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"null")


@pytest.fixture()
def phone(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
    page = ctx.new_page()
    page.set_default_timeout(15000)
    yield page
    ctx.close()


def _remembered(url, name, code):
    """A product that was matched and weighed, then deleted. Never in stock: one that was
    cannot be deleted yet."""
    pid = _api(url, "POST", "/products", {"name": name, "brand": "Heinz", "barcode": code})["id"]
    _api(url, "PUT", f"/products/{pid}/food-identity", {"foodKey": HONEY})
    _api(url, "PUT", f"/products/{pid}/pack-weight",
         {"unit": "jar", "net": 340, "weightUnit": "g"})
    _api(url, "DELETE", f"/products/{pid}")


def _type_barcode(page, url, code):
    page.goto(f"{url}/#/stock?add=1")
    page.get_by_role("button", name="More options").click()
    page.get_by_label("Barcode").fill(code)
    page.get_by_label("Barcode").press("Enter")


def test_a_remembered_barcode_says_so_and_is_changed_in_one_tap(app_url, phone):
    _remembered(app_url, "Squeezy jar", "4000000000011")
    _type_barcode(phone, app_url, "4000000000011")
    phone.get_by_text("Remembered: Squeezy jar.").wait_for()        # once, though asked twice
    assert phone.locator(".toast-item").count() == 0
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_text("Remembered from this barcode: food Honey; 1 jar holds 340 g.").wait_for()
    assert phone.get_by_role("button", name="Check", exact=True).bounding_box()["height"] >= 44
    phone.get_by_role("button", name="Check", exact=True).click()
    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_text("Remembered from this barcode.", exact=True).wait_for()
    sheet.get_by_text("Same size pack?").wait_for()
    # Read again from a label, never remembered.
    sheet.get_by_text("This product has not been screened.").wait_for()

    sheet.get_by_role("button", name="Change food").click()
    sheet.get_by_role("searchbox").fill("garlic raw")
    sheet.locator(".food", has_text="Garlic").first.click()
    sheet.get_by_text("Food: Garlic").wait_for()
    # Now it is their own answer; the weight was not looked at yet.
    assert sheet.get_by_text("Remembered from this barcode.", exact=True).count() == 0
    sheet.get_by_role("button", name="It fits").click()
    sheet.get_by_text("Same size pack?").wait_for(state="detached")
    sheet.get_by_text("1 jar holds 340 g").wait_for()


def test_another_size_is_offered_the_food_chosen_before(app_url, phone):
    pid = _api(app_url, "POST", "/stock", {"name": "Zesty dip 200 g", "brand": "Zed", "quantity": 1,
                                           "unit": "tub", "barcode": "4000000000028"})["product"]["id"]
    _api(app_url, "PUT", f"/products/{pid}/food-identity", {"foodKey": HONEY})
    _api(app_url, "POST", "/stock", {"name": "Zesty dip 500 g", "brand": "Zed", "quantity": 1,
                                     "unit": "tub", "barcode": "4000000000035"})
    phone.goto(f"{app_url}/#/stock")
    phone.get_by_placeholder("Search stock", exact=False).fill("Zesty dip 500")
    phone.locator("tr.grp").first.click()
    phone.locator("tr.lot", has_text="Zesty dip 500").get_by_role("button", name="⋯").click()
    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_text("Food: not chosen").wait_for()              # offered, not applied
    sheet.get_by_role("button", name="Choose").click()
    sheet.get_by_role("button", name="Honey Chosen before for Zesty dip 200 g").click()
    sheet.get_by_text("Food: Honey").wait_for()


def test_a_second_barcode_is_asked_about_and_can_become_its_own_product(app_url, phone):
    first = _api(app_url, "POST", "/stock", {"name": "Zingy sauce", "quantity": 1, "unit": "tin",
                                             "barcode": "4000000000042"})["product"]["id"]
    _api(app_url, "PUT", f"/products/{first}/pack-weight", {"unit": "tin", "net": 400, "weightUnit": "g"})
    phone.goto(f"{app_url}/#/stock?add=1")
    name = phone.get_by_label("What is it?")
    name.fill("Zingy sauce")
    name.press("Tab")
    phone.get_by_role("button", name="More options").click()
    phone.get_by_label("Barcode").fill("4000000000059")
    phone.get_by_label("Barcode").press("Enter")
    line = phone.get_by_text("Barcode not recognized")
    line.wait_for()
    phone.wait_for_timeout(300)
    box, sheet = line.bounding_box(), phone.locator(".modal").last.bounding_box()
    assert box["y"] + box["height"] <= sheet["y"] + sheet["height"] + 1        # it can be seen
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_text("It uses the weight from its other barcode: 1 tin holds 400 g.").wait_for()
    phone.get_by_role("button", name="Check", exact=True).click()
    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_text("Given for another barcode. Does it fit this pack?").wait_for()
    assert sheet.get_by_text("1 tin ·").count() == 1              # counted as it was weighed
    sheet.get_by_role("button", name="Change the pack weight").click()
    sheet.get_by_text("This changes the weight of every Zingy sauce").wait_for()

    # The way it names: the same code, with the size in the name.
    phone.goto(f"{app_url}/#/dashboard")
    _type_barcode(phone, app_url, "4000000000059")
    phone.get_by_text("Known: Zingy sauce").wait_for()
    phone.get_by_label("What is it?").fill("Zingy sauce 200 g")
    phone.get_by_label("What is it?").press("Tab")
    phone.get_by_text("auto-filled").wait_for()               # it moves the buttons down
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_label("What is it?").wait_for(state="detached")
    own = _api(app_url, "GET", "/products/barcode/4000000000059")["product"]
    assert own["name"] == "Zingy sauce 200 g" and own["id"] != first
    assert _api(app_url, "GET", f"/products/{own['id']}/food-identity")["packWeight"] is None
    left = _api(app_url, "GET", f"/products/{first}/food-identity")
    assert left["packWeight"]["net"] == 400 and left["remembered"]["pack"] == ""
