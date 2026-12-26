"""Another name for a food: given, found, refused when it means something else, removed."""
from test_barcode_memory import _api, _lists_are_here, phone  # noqa: F401 — `phone` is a fixture

FLOUR = "usda:174288"


def _details(page, url, text):
    page.goto(f"{url}/#/dashboard")
    page.goto(f"{url}/#/stock")
    page.get_by_placeholder("Search stock", exact=False).fill(text)
    page.locator("tr.grp").first.click()
    page.locator("tr.lot").first.get_by_role("button", name="⋯").click()
    return page.get_by_role("dialog", name="Item actions")


def test_a_food_gets_another_name_and_is_found_by_it(app_url, phone):  # noqa: F811
    pid = _api(app_url, "POST", "/stock", {"name": "Quality gram flour", "quantity": 1})["product"]["id"]
    _api(app_url, "PUT", f"/products/{pid}/food-identity", {"foodKey": FLOUR})
    sheet = _details(phone, app_url, "Quality gram")
    sheet.get_by_role("button", name="Add another name").click()
    box = sheet.get_by_label("What else do you call it?")
    box.fill("honey")
    sheet.get_by_role("button", name="Add name").click()
    sheet.get_by_role("alert").get_by_text("“honey” already means Honey").wait_for()
    assert box.input_value() == "honey"                      # to be changed, not typed again
    box.fill("pakora powder")
    box.press("Enter")
    sheet.get_by_role("button", name="Remove the name pakora powder").wait_for()
    assert box.input_value() == ""
    sheet.get_by_role("button", name="Done").click()
    sheet.get_by_text("You also call it “pakora powder”").wait_for()

    # Found in stock, and offered instead of a second product.
    _details(phone, app_url, "pakora").get_by_role("heading", name="Quality gram flour").wait_for()
    phone.goto(f"{app_url}/#/dashboard")
    phone.goto(f"{app_url}/#/stock?add=1")
    _lists_are_here(phone)
    name = phone.get_by_label("What is it?")
    add = phone.get_by_role("button", name="Add", exact=True).last
    phone.set_viewport_size({"width": 1100, "height": 900})
    wide = add.bounding_box()
    name.fill("pakora powder")
    phone.get_by_role("button", name="Use Quality gram flour").wait_for()
    assert add.bounding_box() == wide
    phone.set_viewport_size({"width": 390, "height": 844})
    name.fill("")
    phone.get_by_role("button", name="Use Quality gram flour").wait_for(state="detached")
    narrow = add.bounding_box()
    name.fill("pakora powder")
    phone.get_by_text("“pakora powder” is another name for something you already have.").wait_for()
    use = phone.get_by_role("button", name="Use Quality gram flour")
    assert use.bounding_box()["height"] >= 44
    phone.get_by_text("You have this as Quality gram flour. See below.").wait_for()   # above the keyboard
    assert add.bounding_box() == narrow                      # a tap on it does not miss
    use.scroll_into_view_if_needed()
    use.click()
    assert phone.get_by_label("What is it?").input_value() == "Quality gram flour"

    # As easy to take away, and to bring back.
    sheet = _details(phone, app_url, "pakora")
    sheet.get_by_role("button", name="Change other names").click()
    sheet.get_by_role("button", name="Remove the name pakora powder").click()
    phone.get_by_text("is no longer called “pakora powder”.").wait_for()
    assert _api(app_url, "GET", f"/foods/{FLOUR}/names")["names"] == []
    sheet.get_by_role("button", name="Done").click()
    sheet.get_by_role("button", name="Add another name").wait_for()
    phone.get_by_role("button", name="Undo").click()             # also once the form is closed
    sheet.get_by_text("You also call it “pakora powder”").wait_for()
