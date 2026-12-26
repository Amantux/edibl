"""Opening the add form from the Stock page: by its buttons, and by "add …" and Enter."""
import json
import re
import urllib.request

import pytest


def _api(url, method, path, body=None):
    req = urllib.request.Request(
        f"{url}/api/v1{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"null")


def _names(url):
    return [p["name"] for p in _api(url, "GET", "/products")]


def _opens_empty(page):
    name = page.get_by_label("What is it?")
    name.wait_for()
    page.wait_for_function("() => document.querySelectorAll('.modal option').length > 2")
    page.wait_for_timeout(300)                                   # the lists fill the name in
    assert name.input_value() == ""


@pytest.mark.parametrize("button", ["＋ Add stock", "＋ Add"])
def test_the_add_buttons_open_an_empty_form(app_url, page, button):
    page.goto(f"{app_url}/#/stock")
    page.get_by_role("button", name=button, exact=True).click()
    _opens_empty(page)


def test_the_button_of_an_empty_kitchen_opens_an_empty_form(app_url, page):
    nothing = {"items": [], "groups": [], "total": 0}
    page.route(re.compile(r"/stock/grouped"), lambda r: r.fulfill(json=nothing))
    page.goto(f"{app_url}/#/stock")
    page.get_by_role("button", name="Add your first item").click()
    _opens_empty(page)


def test_typing_add_and_enter_shows_the_form_every_time(app_url, page):
    page.goto(f"{app_url}/#/stock")
    for word in ("zesty milk", "zesty butter"):                  # only the second one went wrong
        search = page.get_by_placeholder("Search stock", exact=False)
        search.fill(f"add {word}")
        search.press("Enter")
        page.wait_for_timeout(1500)
        assert page.get_by_label("What is it?").input_value() == word
        assert word not in _names(app_url)
        page.get_by_role("button", name="Cancel", exact=True).click()


def test_enter_in_the_form_adds_a_known_item_as_it_is_counted(app_url, page):
    _api(app_url, "POST", "/stock", {"name": "Zoomy beans", "quantity": 1, "unit": "tin"})
    page.goto(f"{app_url}/#/stock?add=1")
    page.wait_for_function("() => document.querySelectorAll('.modal option').length > 2")
    page.get_by_label("What is it?").fill("Zoomy beans")
    page.get_by_label("What is it?").press("Enter")
    page.get_by_label("What is it?").wait_for(state="detached")
    lots = [s for s in _api(app_url, "GET", "/stock")["items"]
            if s["product"]["name"] == "Zoomy beans"]
    assert [s["unit"] for s in lots] == ["tin", "tin"]


def test_two_quick_submits_add_one_item(app_url, page):
    page.goto(f"{app_url}/#/stock?add=1")
    page.wait_for_function("() => document.querySelectorAll('.modal option').length > 2")
    page.get_by_label("What is it?").fill("Zippy rice")
    page.evaluate("""() => {
        const name = document.querySelector('.modal input')
        const enter = () => name.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
        enter(); enter()
    }""")
    page.get_by_label("What is it?").wait_for(state="detached")
    page.wait_for_timeout(500)
    lots = [s for s in _api(app_url, "GET", "/stock")["items"]
            if s["product"]["name"] == "Zippy rice"]
    assert len(lots) == 1
    # The form is not stuck afterwards, not even after an answer that was an error.
    page.goto(f"{app_url}/#/dashboard")
    page.goto(f"{app_url}/#/stock?add=1")
    page.get_by_label("What is it?").fill("Zippy rice 2")
    page.route(re.compile(r"/stock$"), lambda r: r.abort(), times=1)
    page.get_by_role("button", name="Add", exact=True).last.click()
    page.locator(".toast-item").first.wait_for()
    page.get_by_role("button", name="Add", exact=True).last.click()
    page.get_by_label("What is it?").wait_for(state="detached")
