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
    _row(plan, "parmesan").get_by_text("You have Moo Parmesan. Does it count as parmesan?").wait_for()
    _row(plan, "soya yogurt").get_by_text("You have Yogurt; the recipe asks for soya yogurt.").wait_for()
    _row(plan, "single cream").get_by_text("have it").wait_for()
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
    plan.get_by_text("Nothing deducted for parmesan, soya yogurt: answer below.").wait_for()


def _row(plan, name):
    """The item's own row and the one below it, with what there is to answer."""
    own = plan.locator("tr", has=plan.locator("strong", has_text=name))
    return own.or_(own.locator("xpath=following-sibling::tr[1][td[@colspan]]"))


def _toast(plan, text):
    plan.locator(".toast-item", has_text=text).wait_for()


def test_an_answer_is_kept_and_can_be_changed_on_the_product(plan):
    row = _row(plan, "parmesan")
    # Big enough for a thumb, and too far apart to take one for the other.
    no, yes = (row.get_by_role("button", name=n, exact=True) for n in ("No", "Yes"))
    a, b = no.bounding_box(), yes.bounding_box()
    assert min(a["height"], b["height"]) >= 44 and b["x"] - (a["x"] + a["width"]) >= 16
    yes.click()
    _toast(plan, "Moo Parmesan counts as parmesan from now on.")
    row.get_by_text("have it").wait_for()
    plan.reload()
    row.get_by_text("have it").wait_for()

    plan.goto(plan.url.replace("#/plan", "#/stock"))
    plan.get_by_placeholder("Search stock", exact=False).fill("Moo Parmesan")
    plan.locator("tr.grp").first.click()
    plan.locator("tr.lot", has_text="Moo Parmesan").get_by_role("button", name="⋯").click()
    plan.get_by_text("Counts as parmesan").wait_for()
    plan.get_by_role("button", name="Change to: not parmesan").click()
    plan.get_by_text("Not parmesan").wait_for()
    plan.locator(".toast-item", has_text="doesn’t count as parmesan").get_by_role("button", name="Undo").click()
    plan.get_by_text("Counts as parmesan", exact=True).wait_for()


def test_what_differs_takes_a_second_yes(plan):
    row = _row(plan, "soya yogurt")
    first = row.get_by_role("button", name="Count it anyway")
    first.dblclick()                        # the second tap answers nothing
    row.get_by_text("You need soy yogurt, and Yogurt doesn’t say it is. It contains milk.").wait_for()
    assert plan.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row.get_by_text("short 1").wait_for()
    row.get_by_role("button", name="No", exact=True).click()
    row.get_by_text("You have Yogurt; the recipe asks for soya yogurt.").wait_for()
    row.get_by_role("button", name="Count it anyway").click()
    row.get_by_role("button", name="Yes, count it").click()
    row.get_by_text("have it").wait_for()
    plan.locator(".toast-item", has_text="counts as soya yogurt").get_by_role("button", name="Undo").click()
    row.get_by_role("button", name="Count it anyway").wait_for()


def _focused(plan):
    return plan.evaluate("document.activeElement.innerText")


def test_the_keyboard_can_answer_and_never_twice(plan):
    """Enter on Yes, and Enter again: the second one lands on text, not on the next button."""
    row = _row(plan, "soya yogurt")
    row.get_by_role("button", name="Count it anyway").focus()
    plan.keyboard.press("Enter")
    warning = row.get_by_role("group", name="You need soy yogurt, and Yogurt doesn’t say it is.")
    warning.wait_for()
    assert _focused(plan).startswith("You need soy yogurt")
    plan.keyboard.press("Enter")
    assert warning.is_visible()
    plan.keyboard.press("Tab")
    assert _focused(plan) == "No"
    plan.keyboard.press("Tab")
    plan.keyboard.press("Enter")            # also within the pause: a key press is meant
    row.get_by_text("have it").wait_for()
    plan.wait_for_function("document.activeElement.innerText === 'soya yogurt'")
    # Nothing on the way was disabled, which would have taken the focus and said nothing.
    assert plan.locator("button[disabled]", has_text="Count it").count() == 0


def test_after_cooking_a_recipe_the_question_waits_on_the_page(plan, app_url):
    """myMeal is played here; the answer and what is then deducted are Edibl's own."""
    row = _api(app_url, "POST", "/plan/check", {"ingredients": [
        {"name": "single yogurt", "quantity": 2, "unit": "l"}]})["items"][0]
    assert row["status"] == "check", row
    recipe = {"recipeId": "r1", "name": "Dip", "haveCount": 0, "totalCount": 1, "coverage": 0}

    def reply(body):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    plan.route("**/cook/suggestions*", reply({"configured": True, "reachable": True, "suggestions": [recipe]}))
    plan.route("**/cook/recipe/r1", reply({"recipe": "Dip", "cooked": [
        {"name": "single yogurt", "consumed": 0, "shortfall": 2, "unit": "l", "matched": False,
         "status": "needs_confirmation", "message": row["message"], "nearMatches": row["nearMatches"]}]}))
    plan.reload()
    plan.once("dialog", lambda d: d.accept())
    plan.get_by_role("button", name="Cook it").first.click()
    _toast(plan, "Nothing deducted for single yogurt: answer below.")
    card = plan.locator(".card", has_text="Still to answer")
    # (Other journeys leave their own yogurts here.)
    card.get_by_role("group", name="You have Yogurt. Does it count", exact=False).get_by_role(
        "button", name="Yes", exact=True).click()
    card.get_by_role("button", name="Deduct 2 l").click()
    _toast(plan, "Deducted 1 ingredient(s).")
    assert card.count() == 0
