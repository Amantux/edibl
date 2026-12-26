"""A food identity persisted on Product, and the deduction it unblocks.

`convert_for_food` existed with no production caller because of IDENTITY, not
arithmetic (ADR-0005): the only food name available in a consumption path is the
product's free text, and resolving it *at the moment of a deduction* is the
guess ADR-0003 reserves for the matching service. `Product.food_key` is the
prerequisite — an identity chosen once, deliberately, and looked up by exact key.

Two things these tests exist to hold down, because both are corrections in
someone's pantry if they slip:

1. **A low-confidence match persists NOTHING.** An identity stored from a guess
   is inherited silently by every later conversion, which is worse than no
   identity at all.
2. **The round-trip is gone.** Up to foodcore 0.2.4 its two directions did not
   always invert. 0.3.0 fixed that — see
   `test_foodcore_directions_invert_for_a_food_with_two_portions` — and Edibl
   still converts once, in one direction.
"""
import hashlib
import json
from pathlib import Path

import pytest

from app.extensions import db
from app.models import Product, StockLot
from app.services import food_reference as fr
from app.services.inventory import selection
from app.services.quantity import convert, convert_for_food_key

# Two real foods from the shipped USDA snapshot, picked for opposite reasons.
HONEY = "usda:169640"      # one cup portion -> its directions DO invert
ALFALFA = "usda:168384"    # publishes 1 cup = 33 g AND 1 tbsp = 3 g, which
                           # disagree (16 tbsp/cup would be 48 g)


@pytest.fixture(autouse=True)
def _fresh_dataset():
    fr.reset_cache()
    yield
    fr.reset_cache()


@pytest.fixture()
def version():
    """The dataset version the loaded snapshot actually declares."""
    return fr.dataset_version("usda")


class _Lot:
    """A stock lot, without the database. `plan_consumption` takes any object."""

    def __init__(self, quantity, unit, food_key="", dataset_version="",
                 created_at=0):
        self.quantity, self.unit = quantity, unit
        self.finished, self.package_state, self.expiry_date = False, "", None
        self.created_at = created_at
        self.product = type("P", (), {
            "food_key": food_key, "food_key_dataset_version": dataset_version,
            "pack_unit": "", "item_weights": ()})()


# --------------------------------------------------------------------------- #
# foodcore's two directions agree since 0.3.0
# --------------------------------------------------------------------------- #
def test_foodcore_directions_invert_for_a_food_with_two_portions():
    """Alfalfa sprouts publish a cup portion AND a tbsp portion that disagree.

    Up to foodcore 0.2.4 each direction read a different one, so 10 g came back
    as 14.5 g. 0.3.0 answers both from the same row. Edibl still does not
    round-trip (ADR-0006): this pins the engine, it does not license that.
    """
    as_tbsp = convert_for_food_key(10.0, "g", "tbsp", ALFALFA)
    assert as_tbsp == pytest.approx(10 / 3, abs=1e-3)

    back = convert_for_food_key(as_tbsp, "tbsp", "g", ALFALFA)
    assert back == pytest.approx(10.0, abs=1e-6)


# --------------------------------------------------------------------------- #
# Resolution refuses rather than guessing
# --------------------------------------------------------------------------- #
def test_an_unambiguous_name_resolves_to_a_key_and_its_snapshot(version):
    identity = fr.resolve_identity("honey")

    assert identity["foodKey"] == HONEY
    assert identity["datasetVersion"] == version


def test_an_ambiguous_name_resolves_to_nothing_but_still_explains():
    """Raw rice is 185 g a cup and cooked is 158 g. Nothing may be persisted —
    but a read may aggregate the candidates and say why (ADR-0003)."""
    assert fr.resolve_identity("rice") is None

    names = [c["name"] for c in fr.candidates("rice")]
    assert len(names) >= 2
    assert any("cooked" in n.lower() for n in names)


def test_a_key_chosen_against_another_snapshot_is_not_current(version):
    assert fr.key_is_current(HONEY, version) is True
    assert fr.key_is_current(HONEY, "SR Legacy 1999-01") is False
    assert fr.key_is_current("", version) is False


def test_the_newest_snapshot_wins_when_a_provider_has_several(monkeypatch):
    """`sources` arrives ordered by dataset_version ASC, so taking the first
    match reported the OLDEST snapshot while foodcore converted against the
    newest (`Dataset._source_for` picks max by retrieved_at). `key_is_current`
    would then call a re-pointed key current — the staleness check failing
    OPEN, the one direction it must never fail."""
    def source(version, retrieved):
        return type("S", (), {"provider": "usda", "dataset_version": version,
                              "retrieved_at": retrieved})()

    # The third row is what makes this a test rather than a change-detector:
    # its version sorts LOWEST while its retrieval is NEWEST (a 2018 release
    # re-pulled in 2020). Ordering on dataset_version alone would pick
    # "SR Legacy 2019-04" and pass the first assertion by luck, so the rule
    # under test — most recently RETRIEVED wins, as foodcore's own
    # `_source_for` does — is the only one that satisfies both.
    sources = (source("SR Legacy 2018-04", "2018-04-01"),
               source("SR Legacy 2019-04", "2019-04-01"),
               source("SR Legacy 2017-09", "2020-01-01"))
    monkeypatch.setattr(fr, "_dataset",
                        lambda: type("D", (), {"sources": sources})())

    assert fr.dataset_version("usda") == "SR Legacy 2017-09"
    assert fr.key_is_current(HONEY, "SR Legacy 2019-04") is False


def test_an_unknown_key_resolves_to_nothing():
    assert fr.identity_for_key("usda:not-a-real-key") is None
    assert convert_for_food_key(1, "cup", "g", "usda:not-a-real-key") is None


def test_a_food_name_cannot_poison_the_key_lookup_cache():
    """Name resolutions and key lookups are different questions and must not
    share a cache namespace.

    Product names are user-supplied, so a name crafted to look like a cache
    entry for a key ("key:usda:169640") could otherwise either blank out a real
    identity or, worse, answer a key lookup with some other food."""
    assert fr.resolve_identity(f"key:{HONEY}") is None

    assert fr.identity_for_key(HONEY)["name"] == "Honey"
    assert convert_for_food_key(1, "cup", "g", HONEY) == pytest.approx(339.0)


def test_a_persisted_identity_does_not_loosen_the_estimated_guard():
    """A garlic clove is method="estimated" — a convention, not a measurement.
    Knowing exactly WHICH food it is changes nothing about what a bare float can
    say (ADR-0005), so the key path refuses identically to the name path."""
    garlic = fr.resolve_identity("garlic, raw")
    assert garlic is not None

    assert fr.convert_amount_for_key(2, "clove", "g", garlic["foodKey"]) is None
    assert convert_for_food_key(2, "clove", "g", garlic["foodKey"]) is None


# --------------------------------------------------------------------------- #
# plan_consumption: what actually gets deducted
# --------------------------------------------------------------------------- #
def test_without_an_identity_a_cross_dimension_lot_is_still_skipped():
    """Today's behaviour, unchanged and load-bearing: no identity means no
    density, so the lot cannot satisfy a volume demand and the shortfall is
    visible. Under-reporting what we have beats over-drawing it."""
    assert convert(1000, "g", "cup") is None

    picks, shortfall = selection.plan_consumption(
        [_Lot(1000, "g")], 2, demand_unit="cup")

    assert picks == []
    assert shortfall == 2


def test_with_an_identity_the_same_lot_is_drawn(version):
    """The behavioural change. A cup of honey is 339 g, so 2 cups is 678 g."""
    picks, shortfall = selection.plan_consumption(
        [_Lot(1000, "g", HONEY, version)], 2, demand_unit="cup")

    assert len(picks) == 1
    assert picks[0].take == pytest.approx(678.0)
    assert shortfall == 0


def test_a_fully_drawn_lot_takes_its_own_quantity_not_a_round_trip(version):
    """The over-deduction fix, on the food that exposes it.

    A 10 g lot of alfalfa against a 100 tbsp demand is a FULL draw. The take is
    the lot's own 10 g — a fact. Converting the availability figure back, as
    this module used to, asks for 14.5 g from a 10 g lot (see
    `test_foodcore_directions_do_not_always_invert`)."""
    picks, _ = selection.plan_consumption(
        [_Lot(10, "g", ALFALFA, version)], 100, demand_unit="tbsp")

    assert len(picks) == 1
    assert picks[0].take == pytest.approx(10.0)
    assert picks[0].take <= 10.0


def test_a_draw_never_exceeds_the_lot(version):
    """4 tbsp of alfalfa is 12 g by the measured tbsp portion; the lot holds 10.

    Over-drawing is the one outcome this module must never produce, and with
    availability and take derived from one factor it is structurally impossible
    — `remaining < avail / factor` implies `remaining * factor < avail`."""
    assert convert_for_food_key(4, "tbsp", "g", ALFALFA) == pytest.approx(12.0)

    picks, _ = selection.plan_consumption(
        [_Lot(10, "g", ALFALFA, version)], 4, demand_unit="tbsp")

    assert picks[0].take == pytest.approx(10.0)


@pytest.mark.parametrize("demand,shortfall", [(4, 0.6667), (6, 2.6667)])
def test_a_lot_that_cannot_cover_the_demand_reports_the_true_shortfall(
        version, demand, shortfall):
    """A 10 g lot of alfalfa is worth 10/3 = 3.333 tbsp, so both of these are
    short by `demand - 3.333` — a domain fact off the measured tbsp portion.

    Both parametrisations have been wrong at some point, in the SAME way and
    for the same reason: crediting the lot with a figure taken from the reverse
    conversion (4.85 tbsp for 10 g) instead of the forward one. At 4 tbsp that
    was hidden by a clamp; at 6 tbsp it reported 1.15 and drew 13.4 g of the
    18 g owed. Keeping both pins the two branches to ONE answer."""
    picks, reported = selection.plan_consumption(
        [_Lot(10, "g", ALFALFA, version)], demand, demand_unit="tbsp")

    assert picks[0].take == pytest.approx(10.0)
    assert reported == pytest.approx(shortfall, abs=0.001)


@pytest.mark.parametrize("demand,grams", [(4, 12.0), (6, 18.0)])
def test_an_exhausted_lot_spills_the_rest_of_the_demand(version, demand, grams):
    """The amount that leaves the pantry must equal the amount asked for.

    This is the assertion that catches a mis-credited lot however it is
    mis-credited: a lot credited with more than it is worth drives `remaining`
    to zero early, so the planner declares itself finished while the pantry is
    short. The 6 tbsp case did exactly that — 13.4 g drawn of 18 g owed, with a
    1 kg lot sitting untouched and shortfall reported as 0."""
    lots = [_Lot(10, "g", ALFALFA, version, created_at=1),
            _Lot(1000, "g", ALFALFA, version, created_at=2)]

    picks, shortfall = selection.plan_consumption(lots, demand, demand_unit="tbsp")

    assert len(picks) == 2
    assert shortfall == 0
    assert sum(p.take for p in picks) == pytest.approx(grams, abs=0.01)


def test_a_stale_identity_falls_back_to_plain_conversion(version):
    """A key chosen against a different snapshot is not used. The fallback is
    `convert`, and therefore today's refusal — never a name match."""
    picks, shortfall = selection.plan_consumption(
        [_Lot(1000, "g", HONEY, "SR Legacy 1999-01")], 2, demand_unit="cup")

    assert picks == []
    assert shortfall == 2


def test_same_dimension_draws_are_untouched_by_an_identity(version):
    """g->kg is exact Decimal arithmetic and must not acquire a dependency on
    the reference dataset."""
    for key, ver in ((HONEY, version), ("", "")):
        picks, shortfall = selection.plan_consumption(
            [_Lot(2, "kg", key, ver)], 500, demand_unit="g")
        assert picks[0].take == pytest.approx(0.5)
        assert shortfall == 0


def test_spilling_across_lots_still_works_with_an_identity(version):
    """Two 200 g honey lots against a 1 cup (339 g) demand: the first is drawn
    whole, the second partially."""
    lots = [_Lot(200, "g", HONEY, version, created_at=1),
            _Lot(200, "g", HONEY, version, created_at=2)]

    picks, shortfall = selection.plan_consumption(lots, 1, demand_unit="cup")

    # 138.99, not 139.0: `remaining` is rounded to 4dp between lots, which is
    # pre-existing behaviour and costs a hundredth of a gram.
    assert [p.take for p in picks] == [pytest.approx(200.0),
                                       pytest.approx(139.0, abs=0.02)]
    assert shortfall == 0


# --------------------------------------------------------------------------- #
# The API: explicit, confirmable, clearable
# --------------------------------------------------------------------------- #
CORNSTARCH = "usda:169698"


def test_every_food_chosen_under_foodcore_0_3_0_keeps_its_name_and_weights(version):
    """A product stores only a key, so an upgrade that moves what a key means changes
    a pantry nobody touched. The file holds what 0.3.0 answered: a digest of every key
    with its name, and grams per US cup and tablespoon for each food that has one.
    """
    then = json.loads((Path(__file__).parent / "food_weights_0_3_0.json").read_text())
    rows = {row.key: row.name for vowel in "aeiouy"
            for row in fr._dataset().search_foods(vowel, limit=100_000)}
    listed = "\n".join(f"{k} {n}" for k, n in sorted(rows.items()))

    assert version == "SR Legacy 2018-04"       # or every stored key turns stale
    assert len(rows) == then["foods"] == 7793
    assert hashlib.sha256(listed.encode()).hexdigest() == then["names_sha256"]
    moved = {}
    for key in rows:
        now = [convert_for_food_key(1, unit, "g", key) for unit in ("cup", "tbsp")]
        was = then["grams"].get(key, [None, None])
        if any(n != (w and pytest.approx(w, rel=1e-5)) for n, w in zip(now, was)):
            moved[key] = (was, now)
    assert moved == {}


def test_cornflour_already_matched_keeps_its_food_and_still_converts(
        auth_client, add_stock, app, version):
    """0.3.1 no longer reads the NAME as cornstarch. A choice made before stands."""
    pid = add_stock("Cornflour", 500, unit="g")["product"]["id"]
    with app.app_context():
        p = db.session.get(Product, pid)
        p.food_key, p.food_key_dataset_version = CORNSTARCH, version
        db.session.commit()

    body = auth_client.get(f"/api/v1/products/{pid}/food-identity").get_json()
    assert (body["status"], body["food"]["name"]) == ("current", "Cornstarch")
    with app.app_context():
        lots = StockLot.query.filter_by(product_id=pid).all()
        picks, short = selection.plan_consumption(lots, 2, demand_unit="cup")
        assert ([p.take for p in picks], short) == ([pytest.approx(256)], 0)


def test_cornflour_nobody_matched_waits_for_a_person_with_cornstarch_first(
        auth_client, add_stock, app):
    pid = add_stock("Cornflour", 500, unit="g")["product"]["id"]
    url = f"/api/v1/products/{pid}/food-identity"

    asked = auth_client.put(url, json={})
    card = auth_client.get("/api/v1/products/food-queue").get_json()["items"][0]

    assert asked.status_code == 409 and _stored(app, pid) == ("", "")
    assert asked.get_json()["candidates"][0]["foodKey"] == CORNSTARCH
    assert (card["product"]["id"], card["strong"]) == (pid, False)
    assert card["suggestions"][0]["foodKey"] == CORNSTARCH
    assert len(card["suggestions"]) > 1
    with app.app_context():     # by the name alone it never converted, in any version
        lots = StockLot.query.filter_by(product_id=pid).all()
        assert selection.plan_consumption(lots, 2, demand_unit="cup") == ([], 2)


@pytest.fixture()
def product_id(auth_client, add_stock):
    return add_stock("Honey", 1000, unit="g")["product"]["id"]


def _stored(app, product_id):
    with app.app_context():
        p = db.session.get(Product, product_id)
        return p.food_key, p.food_key_dataset_version


def test_a_product_starts_with_no_identity(auth_client, product_id):
    body = auth_client.get(f"/api/v1/products/{product_id}/food-identity").get_json()

    assert body["status"] == "none"
    assert body["food"] is None


def test_creating_a_product_never_resolves_an_identity_by_itself(
        auth_client, add_stock, app):
    """No automatic resolution: a match nobody looked at, stored on every
    product at once, is the silent-wrong-identity failure mode."""
    pid = add_stock("Honey", 500, unit="g")["product"]["id"]

    assert _stored(app, pid) == ("", "")


def test_an_ambiguous_name_is_refused_and_persists_nothing(
        auth_client, add_stock, app):
    """THE guard. 409 with candidates, and the product is untouched."""
    pid = add_stock("Rice", 1000, unit="g")["product"]["id"]

    res = auth_client.put(f"/api/v1/products/{pid}/food-identity", json={})

    assert res.status_code == 409
    assert res.get_json()["confirmWith"] == "foodKey"
    assert len(res.get_json()["candidates"]) >= 2
    assert _stored(app, pid) == ("", "")


def test_an_explicit_key_is_accepted_and_persisted(
        auth_client, product_id, app, version):
    res = auth_client.put(f"/api/v1/products/{product_id}/food-identity",
                          json={"foodKey": HONEY})

    assert res.status_code == 200
    assert res.get_json()["food"]["name"] == "Honey"
    assert _stored(app, product_id) == (HONEY, version)


def test_a_key_the_dataset_does_not_have_is_rejected_and_persists_nothing(
        auth_client, product_id, app):
    res = auth_client.put(f"/api/v1/products/{product_id}/food-identity",
                          json={"foodKey": "usda:not-a-real-key"})

    assert res.status_code == 400
    assert _stored(app, product_id) == ("", "")


def test_an_identity_can_be_cleared(auth_client, product_id, app):
    auth_client.put(f"/api/v1/products/{product_id}/food-identity",
                    json={"foodKey": HONEY})

    res = auth_client.delete(f"/api/v1/products/{product_id}/food-identity")

    assert res.status_code == 200
    assert res.get_json()["status"] == "none"
    assert _stored(app, product_id) == ("", "")


def test_an_identity_from_another_snapshot_reports_itself_stale(
        auth_client, product_id, app):
    """The user-visible half of the dataset-version column. `stale` is reported,
    not smoothed into `none`, because an identity that quietly stopped meaning
    what it said is exactly what has to be visible."""
    auth_client.put(f"/api/v1/products/{product_id}/food-identity",
                    json={"foodKey": HONEY})
    with app.app_context():
        db.session.get(Product, product_id).food_key_dataset_version = "SR Legacy 1999-01"
        db.session.commit()

    body = auth_client.get(
        f"/api/v1/products/{product_id}/food-identity").get_json()

    assert body["status"] == "stale"


def test_the_identity_is_visible_on_the_product_itself(auth_client, product_id,
                                                       version):
    auth_client.put(f"/api/v1/products/{product_id}/food-identity",
                    json={"foodKey": HONEY})

    listing = auth_client.get("/api/v1/products").get_json()
    row = next(r for r in listing if r["id"] == product_id)

    assert row["foodIdentity"] == {"foodKey": HONEY, "datasetVersion": version}


def test_a_product_without_an_identity_serialises_null(auth_client, product_id):
    listing = auth_client.get("/api/v1/products").get_json()
    row = next(r for r in listing if r["id"] == product_id)

    assert row["foodIdentity"] is None


def test_another_household_cannot_read_or_set_an_identity(second_client,
                                                          product_id):
    assert second_client.get(
        f"/api/v1/products/{product_id}/food-identity").status_code == 404
    assert second_client.put(f"/api/v1/products/{product_id}/food-identity",
                             json={"foodKey": HONEY}).status_code == 404
