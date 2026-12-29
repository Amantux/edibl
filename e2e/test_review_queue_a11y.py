"""Review-queue accessibility journeys: every Accept/Reject button names its row,
rows form a positioned list, and after accept/reject focus lands on the next
actionable row — never on <body> (the clicked button's DOM node is gone with the
row, so an unmanaged focus would fall there).

The seeded e2e DB contains no AI suggestions, so these tests stub the suggestions
API with page.route BEFORE navigating. The stubs pin the response shapes the UI
reads: the list endpoint's {"items": [...]} (item shape per suggestions.py::_out,
including a categorize item whose "product" is null), the accept endpoint's
{"applied": n, "label": ...} (the toast text is built from "label"), and the
reject endpoint's {"rejected": true}.
"""
import json
import re

# --- stub payloads -----------------------------------------------------------
# Three categorize suggestions with distinct products/labels — the third has
# product: null, which the real API can return and the UI must not render as
# 'undefined' — plus one cluster suggestion with a members array.
CAT_ITEMS = [
    {"id": "cat-1", "kind": "categorize", "status": "pending", "label": "Dairy",
     "confidence": 0.92, "rationale": "Milk is a dairy product",
     "createdAt": "2026-12-01T10:00:00",
     "product": {"id": "p-1", "name": "Whole Milk", "category": None}},
    {"id": "cat-2", "kind": "categorize", "status": "pending", "label": "Grains",
     "confidence": 0.85, "rationale": None,
     "createdAt": "2026-12-01T10:01:00",
     "product": {"id": "p-2", "name": "Brown Rice", "category": "Staples"}},
    {"id": "cat-3", "kind": "categorize", "status": "pending", "label": "Beverages",
     "confidence": 0.7, "rationale": "Looks like a drink",
     "createdAt": "2026-12-01T10:02:00",
     "product": None},
]
CLU_ITEMS = [
    {"id": "clu-1", "kind": "cluster", "status": "pending",
     "label": "Breakfast grains", "confidence": 0.8, "rationale": "Similar items",
     "createdAt": "2026-12-01T10:03:00",
     "members": [{"id": "p-3", "name": "Oats"}, {"id": "p-4", "name": "Granola"}]},
]
LABEL_BY_ID = {item["id"]: item["label"] for item in CAT_ITEMS + CLU_ITEMS}

# Anchored so the leading ".*" absorbs the scheme+host under either full-match
# or search semantics; the "$" keeps them from swallowing /suggestions/count.
CAT_GET = re.compile(r".*/api/v1/suggestions\?kind=categorize$")
CLU_GET = re.compile(r".*/api/v1/suggestions\?kind=cluster$")
ACCEPT = re.compile(r".*/api/v1/suggestions/[^/]+/accept$")
REJECT = re.compile(r".*/api/v1/suggestions/[^/]+/reject$")
ACCEPT_ID = re.compile(r"/api/v1/suggestions/([^/]+)/accept")


def _stub_suggestions(page, cat_items=CAT_ITEMS, clu_items=CLU_ITEMS):
    """Intercept exactly the four endpoints the Review queue calls; everything
    else (e.g. /suggestions/count for the nav badge) reaches the real backend."""
    def serve(items):
        def handler(route):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"items": items}))
        return handler

    def accept(route):
        sugg_id = ACCEPT_ID.search(route.request.url).group(1)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"applied": 1, "label": LABEL_BY_ID[sugg_id]}))

    def reject(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"rejected": True}))

    page.route(CAT_GET, serve(cat_items))
    page.route(CLU_GET, serve(clu_items))
    page.route(ACCEPT, accept)
    page.route(REJECT, reject)


def _open_review(page, app_url, cat_items=CAT_ITEMS, clu_items=CLU_ITEMS):
    _stub_suggestions(page, cat_items, clu_items)
    page.goto(f"{app_url}/#/review", wait_until="networkidle")
    page.wait_for_selector("ul.review-list li.review-row", timeout=5000)


def _rows(page):
    return page.locator("ul.review-list > li.review-row")


def _active(page):
    """The focused element as plain data — rowId is the data-id of the closest
    row, or None for headings etc. A focus on <body> shows up as tag BODY."""
    return page.evaluate(
        """() => {
             const el = document.activeElement;
             if (!el) return null;
             const li = el.closest ? el.closest('li[data-id]') : null;
             return {tag: el.tagName, text: (el.textContent || '').trim(),
                     label: el.getAttribute ? el.getAttribute('aria-label') : null,
                     rowId: li ? li.dataset.id : null};
           }""")


def _wait_focused(page, tag, row_id):
    """Wait until focus actually sits on a <tag> inside the row data-id=row_id
    (focus lands a microtask after the row unmounts; poll for it, don't sleep)."""
    page.wait_for_function(
        """([tag, rowId]) => {
             const el = document.activeElement;
             if (!el || el.tagName !== tag) return false;
             const li = el.closest ? el.closest('li[data-id]') : null;
             return rowId === null ? !li : !!li && li.dataset.id === rowId;
           }""",
        arg=[tag, row_id], timeout=5000)


# --- the assertions ----------------------------------------------------------

def test_accept_and_reject_buttons_are_row_named(page, app_url):
    """(a) Every action button exposes a row-specific accessible name that begins
    with its visible text (WCAG 2.5.3 label-in-name); the visible text itself is
    unchanged. The null-product row omits the product part — never 'undefined'."""
    _open_review(page, app_url)
    cases = [
        # (accessible name, visible text)
        ("Accept suggestion for Whole Milk: Dairy", "Accept"),
        ("Reject suggestion for Whole Milk: Dairy", "Reject"),
        ("Accept suggestion for Brown Rice: Grains", "Accept"),
        ("Reject suggestion for Brown Rice: Grains", "Reject"),
        ("Accept suggestion: Beverages", "Accept"),
        ("Reject suggestion: Beverages", "Reject"),
        ('Accept & group suggestion for family "Breakfast grains" (2 items)',
         "Accept & group"),
        ('Reject suggestion for family "Breakfast grains" (2 items)', "Reject"),
    ]
    for name, visible in cases:
        btn = page.get_by_role("button", name=name, exact=True)
        assert btn.count() == 1, f"expected exactly one button named {name!r}"
        assert btn.inner_text().strip() == visible
    # and no button anywhere on the page falls back to a bare, unnamed action
    for btn in page.locator(".rr-btns button").all():
        assert btn.get_attribute("aria-label"), "action button without aria-label"


def test_rows_are_a_positioned_list(page, app_url):
    """(b) Rows are <li> elements inside <ul> per card, in payload order — the
    list semantics announce position and count to a screen reader."""
    _open_review(page, app_url)
    assert page.locator("ul.review-list").count() == 2
    rows = _rows(page)
    assert rows.count() == len(CAT_ITEMS) + len(CLU_ITEMS)
    # the old div-row markup is gone: no row lives outside a ul
    assert page.locator("div.review-row").count() == 0
    ids = [rows.nth(i).get_attribute("data-id") for i in range(rows.count())]
    assert ids == [s["id"] for s in CAT_ITEMS + CLU_ITEMS]


def test_decorative_glyphs_are_hidden_and_data_stays_readable(page, app_url):
    """(c) The '→' glyph is decorative and aria-hidden; the confidence percentage
    and rationale remain plain readable text."""
    _open_review(page, app_url)
    arrows = page.locator("li.review-row span").filter(has_text="→")
    assert arrows.count() == len(CAT_ITEMS)  # one per categorize row
    hidden = page.locator("li.review-row span[aria-hidden='true']").filter(has_text="→")
    assert hidden.count() == arrows.count()
    meta = page.locator("li.review-row .rr-meta").first
    assert "92%" in meta.inner_text()          # pct(0.92)
    assert "Milk is a dairy product" in meta.inner_text()
    assert meta.get_attribute("aria-hidden") is None


def test_accept_removes_the_row_and_focuses_the_next_row(page, app_url):
    """(d) Accepting a row removes it, announces it via the toast, and leaves
    focus on the NEXT row's Accept button — not on <body>."""
    _open_review(page, app_url)
    first = _rows(page).first
    assert first.get_attribute("data-id") == "cat-1"
    first.get_by_role("button", name="Accept suggestion for Whole Milk: Dairy",
                      exact=True).click()
    page.wait_for_selector("li[data-id='cat-1']", state="detached", timeout=5000)
    toast = page.locator(".toaster .toast-item").filter(has_text="Applied")
    toast.first.wait_for(timeout=5000)
    assert "Dairy" in toast.first.inner_text()
    _wait_focused(page, "BUTTON", "cat-2")
    act = _active(page)
    assert act["label"] == "Accept suggestion for Brown Rice: Grains"


def test_reject_moves_focus_to_the_next_row(page, app_url):
    """(e) Rejecting behaves the same for focus as accepting; it shows no toast."""
    _open_review(page, app_url)
    _rows(page).first.get_by_role("button",
                                  name="Reject suggestion for Whole Milk: Dairy",
                                  exact=True).click()
    page.wait_for_selector("li[data-id='cat-1']", state="detached", timeout=5000)
    _wait_focused(page, "BUTTON", "cat-2")
    act = _active(page)
    assert act["label"] == "Accept suggestion for Brown Rice: Grains"
    assert page.locator(".toaster .toast-item").filter(
        has_text="Applied").count() == 0


def test_accepting_the_last_row_hands_focus_to_the_other_card(page, app_url):
    """(f1) Accepting the last row of a card empties it — its heading unmounts
    with the card — so focus crosses to the remaining card's first row. It must
    never land on <body>."""
    _open_review(page, app_url)
    page.locator("li[data-id='clu-1']").get_by_role(
        "button", name='Accept & group suggestion for family "Breakfast grains" '
                     "(2 items)", exact=True).click()
    page.wait_for_selector("li[data-id='clu-1']", state="detached", timeout=5000)
    # the families card is gone entirely ...
    page.wait_for_selector("h2:has-text('Families')", state="detached", timeout=5000)
    # ... and focus moved to the first row of the categories card
    _wait_focused(page, "BUTTON", "cat-1")
    act = _active(page)
    assert act["label"] == "Accept suggestion for Whole Milk: Dairy"
    assert act["tag"] != "BODY"


def test_accepting_the_very_last_row_focuses_the_page_heading(page, app_url):
    """(f2) With the queue now completely empty, focus lands on the page heading
    (programmatically focusable), never on <body>."""
    _open_review(page, app_url, cat_items=[CAT_ITEMS[0]], clu_items=[])
    page.locator("li[data-id='cat-1']").get_by_role(
        "button", name="Accept suggestion for Whole Milk: Dairy",
        exact=True).click()
    page.wait_for_selector("li[data-id='cat-1']", state="detached", timeout=5000)
    _wait_focused(page, "H1", None)
    act = _active(page)
    assert act["text"] == "Review suggestions"
    assert page.get_by_text("No category or family suggestions right now").count() == 1