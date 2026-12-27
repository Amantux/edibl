"""Looking a food's weights up from the form they are typed into.

The first journey asks the real server, which reads the packet text saved with the
product. The others answer the lookup here: a web search needs a paid provider."""
import base64
from types import SimpleNamespace

import pytest

from test_match_foods import _add, _api, _sheet, only, phone  # noqa: F401 - fixtures

PAGE = {"id": "s1", "kind": "web", "title": "<b>Sunita</b> Tahini", "url": "https://shop.example/tahini"}
OTHER = {"id": "s2", "kind": "web", "title": "Another shop", "url": "https://other.example/t"}
OK = {"status": "ok", "reason": None, "message": None}
NOT = {"status": "skipped", "reason": "not_asked", "message": "Not asked for."}
NO_CODE = {"status": "skipped", "reason": "no_barcode", "message": "There is no barcode to look up."}


def _row(grams, source="s1", caution=(), quote="Serving size 1 tbsp (15 g)"):
    return {"grams": grams, "quote": quote, "caution": list(caution), "sources": [source]}


def _answer(web=False, measures=(), weights=()):
    return {"query": {}, "description": None, "measures": list(measures), "weights": list(weights),
            "otherNames": [], "foods": [], "sources": [PAGE, OTHER],
            "status": {"packet": NO_CODE, "photo": NOT, "foodcore": OK, "web": OK if web else NOT},
            "usage": {"aiCalls": 0, "searches": 0}}


FOUND = {
    "measures": [{"amount": 1, "unit": "tbsp", "gramsPerMl": 1.014, **_row(15)},
                 {"amount": 1, "unit": "cup", "gramsPerMl": 1.353,
                  **_row(320, "s2", ["sources disagree"], "1 cup of tahini (320 g)")}],
    "weights": [{"per": "pack", "item": None, "kind": "net", "division": None,
                 **_row(400, quote="Net weight 400 g")},
                {"per": "pack", "item": None, "kind": "drained", "division": None,
                 **_row(240, "s2", quote="Drained weight 240 g")},
                {"per": "item", "item": "cookies", "kind": None,
                 "division": {"grams": 34, "count": 3},
                 **_row(11.33, quote="Serving size 3 cookies (34 g)")}]}


@pytest.fixture()
def lookup(phone):  # noqa: F811
    """Answer lookups here. `all` is the bodies that were sent; with `hold` one stays open."""
    sent = []
    state = {"hold": False}

    def handle(route):
        body = route.request.post_data_json
        sent.append(body)
        if not state["hold"]:
            route.fulfill(json=_answer(web=True, **FOUND) if body.get("web") else _answer())
    phone.route("**/api/v1/products/lookup", handle)
    phone.route("**/api/v1/assistant/config", lambda r: r.fulfill(json={
        "enabled": True, "provider": "anthropic", "stream": False, "tools": True}))
    return SimpleNamespace(all=sent, state=state)


def _identity(url, pid):
    return _api(url, "GET", f"/products/{pid}/food-identity")


def test_the_packets_spoonful_goes_into_the_form_only_when_taken(app_url, phone, only):  # noqa: F811
    pid = _api(app_url, "POST", "/stock", {"name": "Zz lookup paste", "quantity": 1, "unit": "jar",
                                           "nutrition": {"servingSize": "1 tbsp (15 g)"}})["product"]["id"]
    asked = []
    phone.on("request", lambda r: asked.append(r.post_data_json) if r.url.endswith("/lookup") else None)
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Zz lookup paste").wait_for()
    phone.wait_for_timeout(500)
    phone.get_by_role("button", name="Add a food").click()
    phone.get_by_label("Name").fill("Tahini")
    phone.get_by_role("button", name="Look it up").click()
    take = phone.get_by_role("button", name="Use 1 tablespoon: 15 g, from Saved label text")
    take.wait_for()
    assert asked == [{"productId": pid}]                      # free: no web, no photo
    # Nothing is chosen, and there is no way to take everything at once.
    assert phone.get_by_role("button", name="Weigh a cup or spoonful").is_visible()
    assert phone.get_by_role("button", name="all").count() == 0
    take.click()
    phone.get_by_text("1 tablespoon is about 15 g, so 1 cup is about 240 g.").wait_for()
    assert _identity(app_url, pid)["foodKey"] == ""           # only the form's button saves
    phone.get_by_role("button", name="Add and match").click()
    phone.get_by_role("heading", name="Zz lookup paste").wait_for(state="hidden")
    [m] = _identity(app_url, pid)["food"]["measures"]
    assert (m["source"], m["weight"], m["found"]["title"]) == ("found", 15, "Saved label text")


def test_a_paid_search_is_its_own_button_and_each_weight_keeps_its_page(app_url, phone, lookup):  # noqa: F811
    pid = _add(app_url, "Zz lookup beans")
    sheet = _sheet(phone, app_url, "Zz lookup beans")
    sheet.get_by_role("button", name="Add a pack weight").click()
    sheet.get_by_role("button", name="Look it up").click()
    sheet.get_by_text("No weight found for this form yet.").wait_for()
    sheet.get_by_text("There is no barcode to look up.").wait_for()     # the reason
    assert lookup.all == [{"productId": pid}]
    sheet.get_by_text("cost a little each time").wait_for()
    sheet.get_by_role("button", name="Search the web").click()
    sheet.get_by_text("“Net weight 400 g”").wait_for()
    assert lookup.all[1:] == [{"productId": pid, "web": True}]
    sheet.get_by_role("status").get_by_text("2 weights found.").wait_for()
    # A stranger's title is text, and its page is a link.
    link = sheet.get_by_role("link", name="<b>Sunita</b> Tahini (shop.example)").first
    assert link.get_attribute("href") == PAGE["url"]
    assert sheet.get_by_label("Net weight", exact=True).input_value() == ""
    sheet.get_by_role("button", name="Use Net weight: 400 g").click()
    sheet.get_by_role("button", name="Use Drained weight: 240 g").click()
    sheet.get_by_role("button", name="tin", exact=True).click()
    sheet.get_by_text("1 tin holds about 400 g, about 240 g drained.").wait_for()
    assert _identity(app_url, pid)["packWeight"] is None
    # Their own number is theirs: no "about" and no page.
    sheet.get_by_label("Net weight", exact=True).fill("410")
    sheet.get_by_role("button", name="Save").click()
    sheet.get_by_role("button", name="Change the pack weight").wait_for()
    sheet.get_by_text("1 tin holds 410 g, about 240 g drained").wait_for()
    pack = _identity(app_url, pid)["packWeight"]
    assert pack["found"] == {"drained": {"title": "Another shop", "url": OTHER["url"],
                                         "quote": "Drained weight 240 g", "caution": []}}
    # Opened again it says the same, and what was paid for is still there.
    sheet.get_by_role("button", name="Change the pack weight").click()
    sheet.get_by_role("button", name="Show what was found").click()
    sheet.get_by_role("button", name="Go to it: Drained weight: 240 g").click()
    assert sheet.get_by_label("Drained weight (optional)").evaluate("e => e === document.activeElement")
    assert len(lookup.all) == 2


def test_a_number_typed_over_a_found_one_is_their_own(app_url, phone, lookup):  # noqa: F811
    pid = _add(app_url, "Zz typed paste")
    now = _identity(app_url, pid)["state"]
    _api(app_url, "POST", f"/products/{pid}/food-identity/own", {"name": "Zz typed paste", "expected": now})
    sheet = _sheet(phone, app_url, "Zz typed paste")
    sheet.get_by_role("button", name="Edit this food").click()
    sheet.get_by_role("button", name="Look it up").click()
    sheet.get_by_role("button", name="Search the web").click()
    sheet.get_by_role("button", name="Use 1 cup: 320 g").click()
    sheet.get_by_role("button", name="Change the weight", exact=True).click()
    sheet.get_by_label("1 cup weighs").fill("300")
    sheet.get_by_role("button", name="Save changes").click()
    sheet.get_by_text("1 cup weighs 300 g").wait_for()
    [m] = _identity(app_url, pid)["food"]["measures"]
    assert (m["source"], m["weight"], m.get("found")) == ("person", 300, None)


@pytest.mark.parametrize("on, code, said", [(True, "5000157024671", 1), (False, "5000157024688", 0),
                                            (True, "", 0)])
def test_it_says_when_the_barcode_goes_to_open_food_facts(app_url, phone, lookup, on, code, said):  # noqa: F811
    name = f"Zz packet {on} {len(code)}"
    _api(app_url, "POST", "/stock", {"name": name, "quantity": 1, "unit": "tin", "barcode": code})

    def options(route):
        r = route.fetch()
        assert r.json()["barcodeLookup"] is False
        route.fulfill(json={**r.json(), "barcodeLookup": on})
    phone.route("**/api/v1/own-foods/measures", options)
    sheet = _sheet(phone, app_url, name)
    sheet.get_by_role("button", name="Add a pack weight").click()
    sheet.get_by_text("Checks the packet and the list of foods for weights. This is free.").wait_for()
    assert sheet.get_by_text("It sends the barcode to Open Food Facts.").count() == said


def test_an_item_and_a_spoonful_side_by_side(app_url, phone, lookup):  # noqa: F811
    pid = _add(app_url, "Zz oat cookies")
    now = _identity(app_url, pid)["state"]
    _api(app_url, "POST", f"/products/{pid}/food-identity/own", {"name": "Zz oat cookies", "expected": now})
    sheet = _sheet(phone, app_url, "Zz oat cookies")
    sheet.get_by_role("button", name="Edit this food").click()
    sheet.get_by_role("button", name="Look it up").click()
    sheet.get_by_role("button", name="Search the web").click()
    sheet.get_by_text("34 g ÷ 3 = 11.33 g each").wait_for()
    sheet.get_by_text("These don’t agree.").wait_for()
    assert sheet.get_by_text("Check: sources disagree").count() == 2     # beside each of the two
    sheet.get_by_text("Also found: a pack weight.").wait_for()
    sheet.get_by_role("button", name="Use 1 cookie: 11.33 g").click()
    sheet.get_by_role("button", name="Use 1 cup: 320 g").click()
    sheet.get_by_text("1 cookie is about 11.33 g").wait_for()
    # Another measure is not what the page weighed: the number goes, not its "about".
    sheet.get_by_role("button", name="Change the weight", exact=True).click()
    sheet.get_by_role("button", name="tablespoon", exact=True).click()
    assert sheet.get_by_label("1 tablespoon weighs").input_value() == ""
    sheet.get_by_role("button", name="Use 1 tablespoon: 15 g").click()
    sheet.get_by_role("button", name="Save changes").click()
    sheet.get_by_role("button", name="Edit this food").wait_for()
    sheet.get_by_text("1 tablespoon is about 15 g").wait_for()
    sheet.get_by_text("Check: sources disagree").wait_for()          # it stays with the number
    food = _identity(app_url, pid)["food"]
    assert food["measures"][0]["found"]["url"] == PAGE["url"]
    assert (food["items"][0]["item"], food["items"][0]["source"]) == ("cookie", "found")


def test_a_search_can_be_stopped_and_is_never_repeated_by_itself(app_url, phone, lookup):  # noqa: F811
    _add(app_url, "Zz slow beans")
    sheet = _sheet(phone, app_url, "Zz slow beans")
    sheet.get_by_role("button", name="Add a pack weight").click()
    sheet.get_by_role("button", name="Look it up").click()
    sheet.get_by_role("button", name="Search the web").wait_for()
    lookup.state["hold"] = True
    sheet.get_by_label("Search the web for").fill("butter beans")
    sheet.get_by_role("button", name="Search the web").click()
    sheet.get_by_text("This can take up to 90 seconds").wait_for()
    here = "() => document.activeElement.classList.contains('fl-panel')"
    phone.wait_for_function(here)               # the button is gone, the place is not lost
    assert sheet.get_by_role("button", name="Search the web").count() == 0    # one at a time
    # It goes on while the form is closed.
    sheet.get_by_role("button", name="Cancel").click()
    sheet.get_by_role("button", name="Add a pack weight").click()
    sheet.get_by_role("button", name="Show what was found").click()
    sheet.get_by_role("button", name="Stop").click()
    sheet.get_by_role("status").get_by_text("Search stopped. You may still be charged for it.").wait_for()
    phone.wait_for_function(here)
    assert [b.get("name") for b in lookup.all] == [None, "butter beans"]


def test_a_label_photo_is_turned_upright_and_loses_its_metadata(app_url, phone, lookup, tmp_path):  # noqa: F811
    """A phone stores a portrait photo lying down, with a note to turn it. The server
    drops that note with the rest of the metadata, so the picture has to be turned first."""
    _add(app_url, "Zz jar")
    sheet = _sheet(phone, app_url, "Zz jar")
    flat = base64.b64decode(phone.evaluate("""() => { const c = document.createElement('canvas');
        c.width = 60; c.height = 20; c.getContext('2d').fillRect(0, 0, 60, 20);
        return c.toDataURL('image/jpeg').split(',')[1] }"""))
    exif = (b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0\x06\0\0\0\0\0\0")   # turn by 90 degrees
    photo = tmp_path / "label.jpg"
    photo.write_bytes(flat[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + flat[2:])
    sheet.get_by_role("button", name="Add a pack weight").click()
    sheet.get_by_role("button", name="Look it up").click()
    sheet.get_by_label("Read a label photo").set_input_files(str(photo))
    phone.wait_for_timeout(1500)
    image = lookup.all[-1]["image"]
    assert "web" not in lookup.all[-1]
    size = phone.evaluate("""(b) => new Promise((done) => { const i = new Image();
        i.onload = () => done([i.width, i.height]); i.src = 'data:image/jpeg;base64,' + b })""", image)
    assert size == [20, 60]
    assert b"Exif" not in base64.b64decode(image)


def test_a_description_is_offered_with_its_source_and_never_filled_in(app_url, phone, only):  # noqa: F811
    pid = _api(app_url, "POST", "/stock", {"name": "Zz lookup jar", "quantity": 1,
                                           "unit": "jar"})["product"]["id"]
    packet = {"id": "s1", "kind": "packet", "title": "Open Food Facts",
              "url": "https://world.openfoodfacts.org/product/5000000000001"}
    told = {**_answer(), "sources": [packet], "description": {"text": "Peanut butters", "sources": ["s1"]}}
    told["status"] = {**told["status"], "packet": OK}
    phone.route("**/api/v1/products/lookup", lambda r: r.fulfill(json=told))
    phone.goto(f"{app_url}/#/match-foods")
    phone.get_by_role("heading", name="Zz lookup jar").wait_for()
    phone.wait_for_timeout(500)
    phone.get_by_role("button", name="Add a food").click()
    phone.get_by_label("Name").fill("Zz toast topping")
    box = phone.get_by_role("textbox", name="Description")
    phone.get_by_role("button", name="Look it up").click()
    use = phone.get_by_role("button", name="Use as description: Peanut butters, from Open Food Facts")
    use.wait_for()
    phone.get_by_text("A description found. No weight found for this form yet.").wait_for()
    assert phone.get_by_role("link", name="Open Food Facts").get_attribute("href") == packet["url"]
    assert box.input_value() == ""                              # only when it is asked for
    phone.get_by_label("Name").fill("Zz peanut butter")         # it would only repeat the name
    use.wait_for(state="detached")
    phone.get_by_label("Name").fill("Zz toast topping")
    use.click()
    assert box.input_value() == "Peanut butters"
    phone.get_by_role("button", name="Go to it: Peanut butters").click()
    assert box.evaluate("(e) => e === document.activeElement")
    box.fill("Smooth, for toast")                               # and it can be changed
    assert use.inner_text() == "Replace the description"
    use.click()
    back = phone.get_by_role("button", name="Put my description back")
    assert back.count() == 2                                    # under the box, and here
    back.last.click()
    assert box.input_value() == "Smooth, for toast" and back.count() == 0
    assert box.evaluate("(e) => e === document.activeElement")
    phone.get_by_role("button", name="Add and match").click()
    phone.get_by_role("heading", name="Zz lookup jar").wait_for(state="detached")
    assert _identity(app_url, pid)["food"]["description"] == "Smooth, for toast"


WRITTEN = "A smooth paste of ground sesame seeds. Used in sauces and dips."
SECOND = "A thick sesame paste. Used in dressings."


def test_a_description_is_written_only_when_asked_and_never_filled_in(app_url, phone, only):  # noqa: F811
    pid = _api(app_url, "POST", "/stock", {"name": "Zz written jar", "brand": "Zzbrand", "quantity": 1,
                                           "unit": "jar"})["product"]["id"]
    sent, said = [], {"text": WRITTEN}

    def answer(route):
        sent.append(route.request.post_data_json)
        none = {"status": "empty", "reason": "no_description", "message": "Edibl isn’t showing it."}
        body = _answer()
        route.fulfill(json={**body, "writtenDescription": said["text"] and dict(said),
                            "status": {**body["status"], "description": OK if said["text"] else none}})
    ai = {"enabled": False}
    phone.route("**/api/v1/products/lookup", answer)
    phone.route("**/api/v1/assistant/config", lambda r: r.fulfill(json=ai))

    def form():
        phone.goto(f"{app_url}/#/match-foods")
        phone.reload()
        phone.get_by_role("heading", name="Zz written jar").wait_for()
        phone.wait_for_timeout(500)
        phone.get_by_role("button", name="Add a food").click()
        phone.get_by_label("Name").fill("Zz tahini")
        phone.wait_for_timeout(300)
    form()
    suggest = phone.get_by_role("button", name="Suggest a description")
    assert suggest.count() == 0                                 # no AI provider
    ai["enabled"] = True
    form()
    box = phone.get_by_role("textbox", name="Description")
    phone.get_by_text("costs a little each time. It sends the name and brand, nothing else.").wait_for()
    assert sent == []
    said["text"] = None
    suggest.click()
    phone.get_by_text("Edibl isn’t showing it.").wait_for()
    assert sent == [{"name": "Zz tahini", "brand": "Zzbrand", "describe": True}]
    said["text"] = WRITTEN
    suggest.click()
    phone.get_by_text(WRITTEN).wait_for()
    phone.get_by_text("Written by your AI provider, not checked:").wait_for()
    assert box.input_value() == ""
    box.fill("Mine")
    assert phone.get_by_role("button", name="Use as description").count() == 0
    replace = phone.get_by_role("button", name="Replace the description")
    replace.click()
    assert box.input_value() == WRITTEN
    back = phone.get_by_role("button", name="Put my description back")
    said["text"] = SECOND
    phone.get_by_role("button", name="Suggest another description").click()
    phone.get_by_text(SECOND).wait_for()
    replace.click()                                             # an AI text over an AI text
    assert box.input_value() == SECOND
    back.click()
    assert box.input_value() == "Mine" and back.count() == 0
    replace.click()
    box.fill(SECOND + " Changed")                                # still there after an edit,
    assert back.count() == 1
    replace.click()
    back.click()                                                # which is not lost either
    assert box.input_value() == SECOND + " Changed"
    back.click()
    assert box.input_value() == "Mine"
    back.click()                                                # and going back lost nothing
    assert box.input_value() == SECOND + " Changed"
    replace.click()
    phone.get_by_label("Name").fill("Zz other")                 # the words stay marked as the AI's
    marked = phone.get_by_text("The description above was written by your AI provider, not checked.")
    marked.wait_for()
    box.fill("A paste I made")
    marked.wait_for(state="detached")
    assert phone.get_by_text(SECOND).count() == 0              # it was about another name
    phone.get_by_role("button", name="Add and match").click()
    phone.get_by_role("heading", name="Zz written jar").wait_for(state="detached")
    assert _identity(app_url, pid)["food"]["description"] == "A paste I made"
    assert len(sent) == 3                                       # never again by itself
