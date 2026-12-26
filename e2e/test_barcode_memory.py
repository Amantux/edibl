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


def _lists_are_here(page):
    page.wait_for_function("() => document.querySelectorAll('.modal option').length > 2")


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
    sheet.get_by_role("button", name="Same size").click()
    sheet.get_by_text("Same size pack?").wait_for(state="detached")
    sheet.get_by_text("1 jar holds 340 g").wait_for()
    # The button tapped is gone, so the keyboard is on the one that is left.
    phone.wait_for_function(
        "() => document.activeElement?.getAttribute('aria-label') === 'Change the pack weight'")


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
    sheet.get_by_text("This weight is from another barcode. Is this pack the same size?").wait_for()
    assert sheet.get_by_text("1 tin ·").count() == 1              # counted as it was weighed
    sheet.get_by_role("button", name="Change the pack weight").click()
    sheet.get_by_text("This changes the weight of every Zingy sauce").wait_for()

    # The way it names: the same code, with the size in the name.
    phone.goto(f"{app_url}/#/dashboard")
    _type_barcode(phone, app_url, "4000000000059")
    phone.get_by_text("Known: Zingy sauce").wait_for()
    phone.get_by_label("What is it?").fill("Zingy sauce 200 g")
    phone.get_by_label("What is it?").press("Tab")
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_label("What is it?").wait_for(state="detached")
    own = _api(app_url, "GET", "/products/barcode/4000000000059")["product"]
    assert own["name"] == "Zingy sauce 200 g" and own["id"] != first
    assert _api(app_url, "GET", f"/products/{own['id']}/food-identity")["packWeight"] is None
    left = _api(app_url, "GET", f"/products/{first}/food-identity")
    assert left["packWeight"]["net"] == 400 and left["remembered"]["pack"] == ""


def _label(page, code, size, *contains):
    """This code's label, as Open Food Facts would give it: the test server cannot ask."""
    block = {"source": "openfoodfacts", "rulesetVersion": "allergens/test", "verdicts": [
        {"allergen": a, "label": a.capitalize(), "state": "contains" if a in contains
         else "unknown", "evidence": []} for a in ("milk", "soybeans", "egg")]}

    def answer(route):
        r = route.fetch()
        body = r.json()
        found = {"packSize": size, "allergens": block, "nutrition": None}
        if body["found"]:
            body["label"] = found
        else:
            body["suggestion"] = {"name": "Zappy cream", "brand": "", "category": "other",
                                  "barcode": code, "source": "openfoodfacts", **found}
        route.fulfill(response=r, json=body)
    page.route(f"**/products/barcode/{code}", answer)


def test_two_packs_with_two_labels_show_the_worst_of_both(app_url, phone):
    first, second = "4000000000066", "4000000000073"
    _label(phone, first, "400 g", "soybeans")
    _label(phone, second, "800 g", "milk")
    _type_barcode(phone, app_url, first)
    phone.get_by_text("Found “Zappy cream”").wait_for()
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_label("What is it?").wait_for(state="detached")
    pid = _api(app_url, "GET", f"/products/barcode/{first}")["product"]["id"]
    _api(app_url, "PUT", f"/products/{pid}/pack-weight", {"unit": "tin", "net": 400, "weightUnit": "g"})

    def sheet():
        phone.goto(f"{app_url}/#/dashboard")
        phone.goto(f"{app_url}/#/stock")
        phone.get_by_placeholder("Search stock", exact=False).fill("Zappy cream")
        phone.locator("tr.grp").first.click()
        phone.locator("tr.lot").first.get_by_role("button", name="⋯").click()
        return phone.get_by_role("dialog", name="Item actions")

    # A second barcode whose label nobody read is said, not covered by the first one's.
    _api(app_url, "POST", "/stock", {"name": "Zappy cream", "quantity": 1, "barcode": second})
    s = sheet()
    s.get_by_text("One pack of this product has a label that has not been read.").wait_for()
    assert s.locator("dd", has_text="Milk").inner_text().count("Soybeans") == 0

    phone.goto(f"{app_url}/#/dashboard")
    _type_barcode(phone, app_url, second)
    phone.get_by_text("Known: Zappy cream").wait_for()
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_label("What is it?").wait_for(state="detached")
    s = sheet()
    s.get_by_text("This combines the labels of 2 packs with different barcodes").wait_for()
    contains = s.locator("dd.al-tone-bad").all_inner_texts()
    assert "Milk" in " ".join(contains) and "Soybeans" in " ".join(contains)


def test_a_label_with_another_size_says_so(app_url, phone):
    pid = _api(app_url, "POST", "/stock", {"name": "Zippy peas", "quantity": 1, "unit": "tin",
                                           "barcode": "4000000000080"})["product"]["id"]
    _api(app_url, "PUT", f"/products/{pid}/pack-weight", {"unit": "tin", "net": 400, "weightUnit": "g"})
    _label(phone, "4000000000097", "800 g")
    phone.goto(f"{app_url}/#/stock?add=1")
    phone.get_by_label("What is it?").fill("Zippy peas")
    phone.get_by_label("What is it?").press("Tab")
    phone.get_by_role("button", name="More options").click()
    phone.get_by_label("Barcode").fill("4000000000097")
    phone.get_by_label("Barcode").press("Enter")
    phone.get_by_text("Found “Zappy cream”").wait_for()
    assert phone.get_by_label("What is it?").input_value() == "Zippy peas"
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_text("This pack’s label says 800 g, but Edibl still uses the weight from "
                      "its other barcode: 1 tin holds 400 g.").wait_for()
    phone.get_by_role("button", name="Check", exact=True).click()
    s = phone.get_by_role("dialog", name="Item actions")
    s.get_by_text("1 tin holds about 400 g").wait_for()


SLOW_LISTS = """const real = window.fetch
    window.fetch = async (url, o) => {
      if (/products.suggestions/.test(url)) await new Promise((r) => setTimeout(r, 3500))
      return real(url, o)
    }"""


def test_slow_lists_do_not_replace_what_is_typed(app_url, phone):
    phone.add_init_script(SLOW_LISTS)
    with phone.expect_response("**/products/suggestions"):
        phone.goto(f"{app_url}/#/stock")
        search = phone.get_by_placeholder("Search stock", exact=False)
        search.fill("add milk")
        search.press("Enter")
        name = phone.get_by_label("What is it?")
        name.wait_for()
        assert name.input_value() == "milk"                  # there at once
        name.fill("Oat drink")
    phone.wait_for_function("() => document.querySelectorAll('.modal option').length > 1")
    phone.wait_for_timeout(300)
    assert name.input_value() == "Oat drink"
    # And the Enter that opened the form did not add anything.
    assert not [p for p in _api(app_url, "GET", "/products") if p["name"] == "milk"]


def _button_fits(page):
    """Whether the row stays inside the form, and where the button is."""
    return page.evaluate("""() => {
        const field = document.querySelector('.modal .field').getBoundingClientRect()
        const [cancel, , add] = [...document.querySelectorAll('.modal .actions button')]
            .map((b) => b.getBoundingClientRect())
        return [cancel.left >= field.left, Math.round(add.top), Math.round(add.left)]
    }""")


def _lots(url, name):
    return [(s["quantity"], s["unit"]) for s in _api(url, "GET", "/stock")["items"]
            if s["product"]["name"] == name]


def test_adding_before_the_lists_are_here_waits_for_the_unit(app_url, phone):
    for name in ("Tinny peas", "Tinny corn"):
        _api(app_url, "POST", "/stock", {"name": name, "quantity": 1, "unit": "tin"})
    phone.add_init_script(SLOW_LISTS)
    phone.goto(f"{app_url}/#/stock?add=1")
    name = phone.get_by_label("What is it?")
    name.fill("Tinny peas")
    before = _button_fits(phone)
    name.press("Enter")
    name.press("Enter")
    phone.get_by_role("button", name="Adding…").wait_for()                 # it says so
    assert before[0] and _button_fits(phone) == before
    assert len(_lots(app_url, "Tinny peas")) == 1
    name.wait_for(state="detached")
    assert _lots(app_url, "Tinny peas") == [(1, "tin")] * 2                 # one more, in tins
    # Cancelled while it waits: nothing is added.
    phone.goto(f"{app_url}/#/dashboard")
    phone.goto(f"{app_url}/#/stock?add=1")
    name.fill("Tinny corn")
    name.press("Enter")
    phone.get_by_role("button", name="Adding…").wait_for()
    phone.get_by_role("button", name="Cancel", exact=True).click()
    phone.wait_for_timeout(4500)
    assert len(_lots(app_url, "Tinny corn")) == 1


def test_the_answer_of_a_cancelled_add_leaves_the_next_form_alone(app_url, phone):
    phone.add_init_script("""const real = window.fetch
        window.fetch = async (url, o) => {
          const answer = await real(url, o)
          if (/stock$/.test(url) && /Slow plums/.test(o?.body || '')) await new Promise((r) => setTimeout(r, 2500))
          return answer
        }""")
    phone.goto(f"{app_url}/#/stock?add=1")
    _lists_are_here(phone)
    name = phone.get_by_label("What is it?")
    name.fill("Slow plums")
    name.press("Enter")
    phone.get_by_role("button", name="Adding…").wait_for()
    phone.get_by_role("button", name="Cancel", exact=True).click()
    phone.get_by_role("button", name="Add stock").click()
    name.fill("Quick pears")
    phone.get_by_text("Slow plums was already added.").wait_for()        # it was too late to cancel
    phone.wait_for_timeout(300)
    assert name.input_value() == "Quick pears"
    assert phone.get_by_role("button", name="Adding…").count() == 0
    name.press("Enter")
    name.wait_for(state="detached")
    assert len(_lots(app_url, "Quick pears")) == len(_lots(app_url, "Slow plums")) == 1


def test_a_unit_that_was_chosen_is_kept(app_url, phone):
    _api(app_url, "POST", "/stock", {"name": "Tinny figs", "quantity": 1, "unit": "tin"})
    phone.goto(f"{app_url}/#/stock?add=1")
    _lists_are_here(phone)
    phone.get_by_label("What is it?").fill("Tinny figs")
    phone.get_by_label("What is it?").press("Tab")
    unit = phone.get_by_label("Unit", exact=True)
    assert unit.input_value() == "tin"
    unit.fill("count")
    phone.get_by_role("button", name="Add", exact=True).last.click()
    phone.get_by_label("What is it?").wait_for(state="detached")
    assert sorted(_lots(app_url, "Tinny figs")) == [(1, "count"), (1, "tin")]


def test_the_buttons_stay_where_they_are(app_url, phone):
    phone.add_init_script(SLOW_LISTS)
    phone.goto(f"{app_url}/#/stock?add=1")
    phone.get_by_label("What is it?").wait_for()
    early = _button_fits(phone)
    _lists_are_here(phone)
    phone.wait_for_timeout(500)
    assert _button_fits(phone) == early
    add, name = phone.get_by_role("button", name="Add", exact=True).last, phone.get_by_label("What is it?")
    before = add.bounding_box()
    name.fill("Frozen vegetable lasagne with extra cheese")
    name.press("Tab")
    phone.get_by_text("Filled in: ").wait_for()
    assert add.bounding_box() == before
    # Nor when a barcode is answered.
    phone.get_by_role("button", name="More options").click()
    code, below = phone.get_by_label("Barcode"), phone.get_by_text("Leave expiry blank", exact=False)
    before = below.bounding_box()["y"] - code.bounding_box()["y"]
    code.fill("4000000000998")
    code.press("Enter")
    phone.get_by_text("Barcode not recognized").wait_for()
    assert below.bounding_box()["y"] - code.bounding_box()["y"] == before


def test_the_add_buttons_open_an_empty_form(app_url, phone):
    phone.goto(f"{app_url}/#/stock")
    phone.get_by_role("button", name="Add stock").click()
    _lists_are_here(phone)                  # the lists are here
    phone.wait_for_timeout(300)
    assert phone.get_by_label("What is it?").input_value() == ""


def test_enter_adds_a_known_item_as_it_is_counted(app_url, phone):
    _api(app_url, "POST", "/stock", {"name": "Zoomy beans", "quantity": 1, "unit": "tin"})
    phone.goto(f"{app_url}/#/stock?add=1")
    _lists_are_here(phone)
    phone.get_by_label("What is it?").fill("Zoomy beans")
    phone.get_by_label("What is it?").press("Enter")
    phone.get_by_label("What is it?").wait_for(state="detached")
    lots = [s for s in _api(app_url, "GET", "/stock")["items"] if s["product"]["name"] == "Zoomy beans"]
    assert [s["unit"] for s in lots] == ["tin", "tin"]


def test_a_second_pack_says_whose_nutrition_it_is(app_url, phone):
    def add(code):
        _api(app_url, "POST", "/stock", {"name": "Zonky oats", "quantity": 1, "barcode": code,
                                         "nutrition": {"per100": {"kcal": 370}}})

    def sheet():
        phone.goto(f"{app_url}/#/dashboard")
        phone.goto(f"{app_url}/#/stock")
        phone.get_by_placeholder("Search stock", exact=False).fill("Zonky")
        phone.locator("tr.grp").first.click()
        phone.locator("tr.lot").first.get_by_role("button", name="⋯").click()
        s = phone.get_by_role("dialog", name="Item actions")
        s.get_by_text("370 kcal").wait_for()
        s.get_by_text("This product has not been screened.").wait_for()
        return s
    says = "These figures are from its first barcode. Other packs may differ."
    add("4000000000110")
    assert sheet().get_by_text(says).count() == 0
    add("4000000000127")
    sheet().get_by_text(says).wait_for()


def test_slow_lists_do_not_take_the_cursor_or_the_answer_away(app_url, phone):
    phone.set_viewport_size({"width": 390, "height": 700})
    phone.add_init_script(SLOW_LISTS)
    with phone.expect_response("**/products/suggestions"):
        phone.goto(f"{app_url}/#/stock?add=1")
        phone.wait_for_function("() => document.activeElement?.placeholder === 'e.g. Organic milk'")
        phone.get_by_role("button", name="More options").click()
        phone.get_by_label("Barcode").fill("4000000000103")
        phone.get_by_label("Barcode").press("Enter")
        line = phone.get_by_text("Barcode not recognized")
        line.wait_for()
    _lists_are_here(phone)
    phone.wait_for_timeout(300)
    assert phone.evaluate("document.activeElement.placeholder") == "scan or type"
    box, sheet = line.bounding_box(), phone.locator(".modal").last.bounding_box()
    assert box["y"] + box["height"] <= sheet["y"] + sheet["height"] + 1
