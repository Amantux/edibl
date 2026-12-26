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


def test_adding_a_food_from_a_search_then_finding_editing_and_deleting_it(
        app_url, phone, only):
    first = _add(app_url, "Zz Chung Jung One paste")
    second = _add(app_url, "Zz second jar")
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Zz Chung Jung One paste").wait_for()
    phone.get_by_label("Search for a food").fill("zzgochujang")
    _tap(phone, "Add “zzgochujang”")

    form = phone.get_by_role("form", name="Add a food")
    assert form.get_by_label("Name").input_value() == "zzgochujang"
    form.get_by_label("Description (optional)").fill("Fermented chilli paste")
    form.get_by_role("button", name="Weigh a cup or spoonful").click()
    weight = form.get_by_role("textbox", name="weighs")

    def pressed(group):
        return form.get_by_role("group", name=group).locator("[aria-pressed=true]").inner_text()
    assert (pressed("Measure"), pressed("Weight unit")) == ("cup", "grams")
    form.get_by_text("Cups and spoons are US sizes: 1 cup is 237 ml.").wait_for()
    # A quick fill follows the measure...
    form.get_by_role("button", name="Honey").click()
    assert weight.input_value() == "339"
    form.get_by_role("button", name="tablespoon", exact=True).click()
    assert weight.input_value() == "21"
    form.get_by_text("1 tablespoon is about 21 g, like honey", exact=False).wait_for()
    # ...a typed weight does not.
    form.get_by_role("button", name="cup", exact=True).click()
    weight.fill("2500")
    form.get_by_text("Did you mean 250 g?").wait_for()
    form.get_by_role("button", name="Use 250 g").click()
    form.get_by_text("1 cup = 250 g, so 1 tablespoon is about 16 g.").wait_for()
    form.get_by_role("button", name="½ cup").click()
    assert weight.input_value() == "250"
    form.get_by_role("button", name="cup", exact=True).click()
    assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
    form.get_by_role("button", name="Add and match").click()

    phone.get_by_role("heading", name="Zz second jar").wait_for()
    assert _status(app_url, first)[:2] == ("current", "zzgochujang")
    phone.get_by_label("Search for a food").fill("zzgoch")
    phone.get_by_text("Added by you").wait_for()
    _tap(phone, "Edit zzgochujang")
    edit = phone.get_by_role("form", name="Edit your food")
    edit.get_by_role("button", name="Change the weight").click()
    assert edit.get_by_role("textbox", name="weighs").input_value() == "250"
    edit.get_by_label("Name").fill("Zzssamjang")
    edit.get_by_role("button", name="Save changes").click()
    phone.get_by_label("Search for a food").fill("zzssam")
    phone.get_by_role("button", name="Zzssamjang").first.click()
    phone.get_by_role("heading", name="All done").wait_for()
    assert _status(app_url, second)[1] == _status(app_url, first)[1] == "Zzssamjang"

    phone.goto(f"{app_url}/#/stock")
    phone.get_by_placeholder("Search stock", exact=False).fill("Zz second jar")
    phone.locator("tr.grp").first.click()
    phone.locator("tr.lot", has_text="Zz second jar").get_by_role("button", name="⋯").click()
    sheet = phone.get_by_role("dialog", name="Item actions")
    sheet.get_by_role("button", name="Edit this food").click()
    sheet.get_by_role("button", name="Delete this food").click()
    sheet.get_by_text("Zz Chung Jung One paste, Zz second jar will no longer be matched", exact=False).wait_for()
    assert _status(app_url, first)[0] == "current"
    sheet.get_by_role("button", name="Delete Zzssamjang").click()
    sheet.get_by_text("Food: not chosen").wait_for()
    assert {_status(app_url, p)[0] for p in (first, second)} == {"none"}


def test_your_own_food_is_offered_with_a_warning_where_it_may_not_fit(app_url, phone, only):
    jar = _add(app_url, "Zz jar")
    _api(app_url, "POST", f"/products/{jar}/food-identity/own", {"name": "Zzdrink"})
    _add(app_url, "Vegan Zzdrink")
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Vegan Zzdrink").wait_for()
    _tap(phone, "Add a food")
    form = phone.get_by_role("form", name="Add a food")
    form.get_by_label("Name").fill("Zzdrink")
    form.get_by_role("button", name="Add and match").click()
    form.get_by_text("it may not be what Vegan Zzdrink is").wait_for()
    assert "secondary" in form.get_by_role("button", name="Use Zzdrink").get_attribute("class")


def _sheet(phone, app_url, name):
    phone.goto(f"{app_url}/#/stock")
    phone.reload()                    # the address may be the same, with a sheet still open
    phone.get_by_placeholder("Search stock", exact=False).fill(name)
    phone.locator("tr.grp").first.click()
    phone.locator("tr.lot", has_text=name).get_by_role("button", name="⋯").click()
    return phone.get_by_role("dialog", name="Item actions")


def test_what_one_clove_and_one_tin_weigh(app_url, phone, only):
    def stock(name, quantity, unit, food):
        pid = _api(app_url, "POST", "/stock", {
            "name": name, "quantity": quantity, "unit": unit})["product"]["id"]
        _api(app_url, "PUT", f"/products/{pid}/food-identity", {"foodKey": food})
        return pid
    garlic = stock("Zz garlic", 100, "g", "usda:169230")
    tin = stock("Zz chickpeas", 2, "tin", "usda:173800")

    sheet = _sheet(phone, app_url, "Zz garlic")
    sheet.get_by_role("button", name="Add item weight").click()
    form = sheet.get_by_role("form", name="How much does one item weigh?")
    form.get_by_role("group", name="Which item?").wait_for()
    assert form.locator("[aria-pressed=true]").count() == 0        # nothing is preselected
    form.get_by_role("button", name="clove", exact=True).click()
    form.get_by_role("button", name="Save").click()
    form.get_by_role("alert").get_by_text("How much does 1 clove weigh?").wait_for()
    form.get_by_role("button", name="Use about 3 g").click()
    form.get_by_text("1 clove is about 3 g (usual weight).").wait_for()
    form.get_by_role("button", name="grams").click()               # already so: still an estimate
    form.get_by_text("1 clove is about 3 g (usual weight).").wait_for()
    form.get_by_label("Weight of 1 clove").fill("5")
    form.get_by_text("1 clove weighs 5 g.").wait_for()
    form.get_by_role("button", name="Add another item").click()
    form.get_by_role("button", name="something else").click()
    form.get_by_label("What is it called?").fill("head")
    form.get_by_label("Weight of 1 head").fill("45")
    assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # A slow answer: the old weights must not show meanwhile.
    phone.route("**/food-identity?suggest=1", lambda route: (phone.wait_for_timeout(400), route.continue_()))
    form.get_by_role("button", name="Save").click()
    sheet.get_by_role("button", name="Change item weights").wait_for()
    sheet.get_by_text("1 clove weighs 5 g").wait_for()
    sheet.get_by_text("1 head weighs 45 g").wait_for()
    used = _api(app_url, "POST", "/stock/consume", {
        "productId": garlic, "quantity": 2, "unit": "cloves"})
    assert used["consumed"] == 2 and used["draws"][0]["amount"] == 10

    sheet.get_by_role("button", name="Change item weights").click()
    sheet.get_by_role("button", name="Remove the weight of 1 head").click()
    sheet.get_by_role("button", name="Save").click()
    sheet.get_by_role("button", name="Change item weights").wait_for()
    assert sheet.get_by_text("1 head weighs 45 g").count() == 0

    sheet = _sheet(phone, app_url, "Zz chickpeas")
    sheet.get_by_role("button", name="Add a pack weight").click()
    form = sheet.get_by_role("form", name="How much does one pack weigh?")
    form.get_by_role("button", name="tin", exact=True).and_(
        form.locator("[aria-pressed=true]")).wait_for()             # it is stocked in tins
    form.get_by_label("Net weight").fill("240")
    form.get_by_label("Drained weight").fill("400")
    form.get_by_role("button", name="Save").click()
    form.get_by_role("alert").get_by_text("can’t be more than the net weight").wait_for()
    form.get_by_label("Net weight").fill("400")
    form.get_by_label("Drained weight").fill("240")
    form.get_by_text("1 tin holds 400 g, 240 g drained.").wait_for()
    form.get_by_role("button", name="Save").click()
    sheet.get_by_role("button", name="Change the pack weight").wait_for()
    sheet.get_by_text("1 tin holds 400 g, 240 g drained").wait_for()
    used = _api(app_url, "POST", "/stock/consume", {
        "productId": tin, "quantity": 120, "unit": "g"})
    assert used["consumed"] == 120 and used["draws"][0]["amount"] == 0.5


def test_an_old_tab_does_not_undo_another_devices_change(app_url, phone, only):
    pid = _add(app_url, "Zz two tabs")
    key = _api(app_url, "POST", f"/products/{pid}/food-identity/own", {"name": "Zz tabs food"})["foodKey"]
    sheet = _sheet(phone, app_url, "Zz two tabs")
    sheet.get_by_role("button", name="Edit this food").click()
    sheet.get_by_role("button", name="Weigh a cup or spoonful").wait_for()
    _api(app_url, "PUT", f"/own-foods/{key}", {"measures": [
        {"kind": "volume", "amount": "1", "unit": "cup", "weight": "270", "weightUnit": "g"}]})
    sheet.get_by_label("Name").fill("Zz tabs renamed")
    sheet.get_by_role("button", name="Save changes").click()
    sheet.get_by_text("1 cup weighs 270 g").wait_for()
    assert _status(app_url, pid)[1] == "Zz tabs renamed"


def test_adding_a_food_with_only_the_keyboard(app_url, phone, only):
    _api(app_url, "POST", "/stock", {"name": "Zz typing jar", "quantity": 1, "unit": "count"})
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Zz typing jar").wait_for()
    phone.wait_for_timeout(500)
    add = phone.get_by_role("button", name="Add a food")
    add.focus()
    phone.keyboard.press("Enter")
    # The name has the focus; Enter in it saves. "Honey" is in the list already.
    phone.keyboard.type("Honey")
    phone.keyboard.press("Enter")
    phone.get_by_role("alert").get_by_text("Honey is already in the list").wait_for()
    phone.get_by_role("button", name="Cancel").focus()
    phone.keyboard.press("Enter")
    phone.wait_for_function("document.activeElement.textContent.includes('Add a food')")
    phone.keyboard.press("Enter")
    phone.keyboard.type("Zzkeyboard food")
    phone.keyboard.press("Enter")
    phone.get_by_role("heading", name="All done").wait_for()
    _tap(phone, "Undo")
    phone.get_by_role("heading", name="Zz typing jar").wait_for()
    assert _api(app_url, "GET", "/foods/search?q=zzkeyboard")["items"] == []


def test_an_import_says_what_it_left_out(app_url, phone):
    """A file that is partly unreadable: the page names each part, and why."""
    phone.goto(f"{app_url}/#/database")
    phone.locator("input[type=file]").set_input_files({
        "name": "export.json", "mimeType": "application/json", "buffer": json.dumps({
            "products": [{"name": "Imported beans"}],
            "itemWeights": [{"foodKey": "usda-sr:169230", "item": "cup", "weight": 5,
                             "weightUnit": "g"}]}).encode()})
    phone.get_by_text("Imported 1 products").wait_for()
    phone.get_by_text("One thing was left out.").wait_for()
    assert "“cup” is a measure already" in phone.locator(".skipped li").inner_text()
