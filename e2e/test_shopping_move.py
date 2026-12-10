"""One-tap move of purchased shopping items into stock: the purchased banner
and row button, the success toast with Undo, and the undo path (lot removed,
shopping row restored). Shares the conftest fixtures with test_journeys.py."""


def _add_item(page, name):
    """Add a shopping-list item through the #/shopping add form."""
    page.fill("#sl-add", name)
    page.get_by_role("button", name="Add", exact=True).click()
    page.locator("tr", has_text=name).first.wait_for(timeout=5000)


def _row(page, name):
    return page.locator("tr", has_text=name)


def test_purchased_item_moves_to_stock_in_one_tap_with_undo(app_url, page):
    # 1. Seed a shopping item through the real UI.
    page.goto(f"{app_url}/#/shopping", wait_until="networkidle")
    page.wait_for_timeout(400)
    _add_item(page, "E2E Milk")
    assert _row(page, "E2E Milk").count() == 1

    # 2. Mark it purchased the way the UI does — the row's "Got it" button
    #    (PUTs status "purchased").
    _row(page, "E2E Milk").get_by_role("button", name="Got it", exact=True).click()

    # 3. The purchased banner appears (count + "move to stock"), and the row
    #    itself offers the one-tap move — the row button is the required flow.
    #    wait_for rather than a fixed sleep: the PUT + refetch + re-render
    #    chain is the race this guards.
    banner = page.get_by_text("1 purchased — move to stock", exact=False)
    banner.first.wait_for(timeout=5000)
    assert banner.count() > 0
    milk = _row(page, "E2E Milk")
    assert milk.get_by_role("button", name="Move to stock", exact=True).count() == 1
    milk.get_by_role("button", name="Move to stock", exact=True).click()

    # 4. Success toast with an Undo action (mirrors test_use_shows_an_undo_toast).
    page.locator(".toaster .toast-item").first.wait_for(timeout=5000)
    toast = page.query_selector(".toaster .toast-item")
    assert toast is not None
    assert "Moved 1 to stock" in (toast.text_content() or "")
    assert page.get_by_role("button", name="Undo").count() > 0
    # Dismiss it so its Undo can't collide with the undo-path toast below.
    page.locator(".toaster .toast-item .tclose").click()
    page.wait_for_selector(".toaster .toast-item", state="detached", timeout=3000)

    # 5. The moved item is listed under stock, auto-placed in the seeded Fridge.
    #    The stock view mounts on this hash change and fetches behind it (a
    #    same-document goto does not idle-wait those fetches), so wait for the
    #    row itself rather than a fixed sleep.
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    milk_grp = page.locator("tr.grp", has_text="E2E Milk").first
    milk_grp.wait_for(timeout=10000)
    assert page.get_by_text("E2E Milk", exact=False).count() > 0
    milk_grp.click()   # expand the group
    page.wait_for_timeout(300)
    lot = page.locator("tr.lot", has_text="E2E Milk")
    assert lot.count() == 1
    assert "Fridge" in (lot.text_content() or "")

    # 6. Undo path: move a second fresh item, then take it back out via the
    #    toast's Undo. Undo restores the item's pre-move status — through the
    #    UI that is "purchased" — so the row comes back exactly as it was:
    #    still on the list, still purchased, and movable again.
    page.goto(f"{app_url}/#/shopping", wait_until="networkidle")
    page.wait_for_timeout(400)
    _add_item(page, "E2E Butter")
    _row(page, "E2E Butter").get_by_role("button", name="Got it", exact=True).click()
    butter = _row(page, "E2E Butter")
    butter_move = butter.get_by_role("button", name="Move to stock", exact=True)
    butter_move.wait_for(timeout=5000)
    assert butter_move.count() == 1
    butter_move.click()

    page.locator(".toaster .toast-item").first.wait_for(timeout=5000)
    toast = page.query_selector(".toaster .toast-item")
    assert toast is not None
    assert "Moved 1 to stock" in (toast.text_content() or "")
    page.get_by_role("button", name="Undo").click()

    # The undo confirms, and the lot is gone from stock — the first move is
    # untouched.
    page.get_by_text("Move undone.", exact=False).first.wait_for(timeout=5000)
    page.goto(f"{app_url}/#/stock", wait_until="networkidle")
    # Same same-document caveat as step 5: wait for the surviving milk row so
    # the view has actually loaded before asserting Butter's absence.
    page.locator("tr.grp", has_text="E2E Milk").first.wait_for(timeout=10000)
    assert page.get_by_text("E2E Butter", exact=False).count() == 0
    assert page.get_by_text("E2E Milk", exact=False).count() > 0

    # …and the shopping row is restored to its pre-move state.
    page.goto(f"{app_url}/#/shopping", wait_until="networkidle")
    page.wait_for_timeout(400)
    butter = _row(page, "E2E Butter")
    butter.get_by_role("button", name="Move to stock", exact=True).wait_for(timeout=5000)
    assert butter.count() == 1