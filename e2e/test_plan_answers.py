"""The meal plan's three answers, on a phone: have it, missing, and check (#161)."""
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


@pytest.fixture()
def plan(app_url, browser):
    _api(app_url, "POST", "/plan/clear")
    # Foods of its own: the other journeys leave theirs in this kitchen.
    lots = [_api(app_url, "POST", "/stock", {"name": n, "quantity": 5, "unit": "l"})["id"]
            for n in ("Moo Parmesan", "Tesco Single Cream", "Yogurt")]
    _api(app_url, "POST", "/integrations/mymeal/plan", {"items": [
        {"name": n, "quantity": 1, "unit": "l"} for n in ("parmesan", "soya yogurt", "single cream")]})
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
    page = ctx.new_page()
    page.set_default_timeout(15000)
    page.goto(f"{app_url}/#/plan")
    yield page
    ctx.close()
    _api(app_url, "POST", "/plan/clear")
    for lot in lots:
        _api(app_url, "DELETE", f"/stock/{lot}")


def test_the_plan_asks_names_and_leaves_the_question_off_the_list(plan):
    rows = {n: plan.locator("tr", has=plan.locator("strong", has_text=n))
            for n in ("parmesan", "soya yogurt", "single cream")}
    assert "Does it count as parmesan?" in rows["parmesan"].first.inner_text()
    assert "You have Yogurt; the recipe asks for soya yogurt." in rows["soya yogurt"].inner_text()
    assert "have it" in rows["single cream"].inner_text()
    assert plan.get_by_text("1 short, 1 to check").is_visible()
    # The text wraps: nothing is pushed off a phone's screen.
    assert plan.evaluate("document.documentElement.scrollWidth <= innerWidth")
    plan.get_by_role("button", name="Order the 1 missing").click()
    plan.get_by_text("Added 1 item(s) to the shopping list. 1 to check: parmesan.").wait_for()
    # A toast this long wraps too: the question is at its end.
    toast = plan.locator(".toast-item").first.bounding_box()
    assert toast["x"] >= 0 and toast["x"] + toast["width"] <= 390
    plan.once("dialog", lambda d: d.accept())
    plan.get_by_role("button", name="Made it").click()
    plan.get_by_text("Nothing deducted for: You have Moo Parmesan. Does it count as parmesan?").wait_for()
