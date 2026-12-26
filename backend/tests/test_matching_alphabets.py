"""Names in any alphabet are compared by their letters (#174). Before, every letter
outside a to z was dropped, and "bread 500" took the milk."""
import unicodedata

import pytest

from app.extensions import db
from app.models import FoodConcept, Group, Product, StockLot
from app.services import matching

API = "/api/v1"
# In stock, and asked for: each pair was one name before.
OTHERS = [("молоко 500", "хлеб 500"), ("молоко 500", "Milk 500"), ("молоко био bio", "хлеб bio"),
          ("牛奶 1", "面包 1"), ("दूध 500", "दही 500"), ("öl", "ål"), ("bơ", "bò"), ("mjölk 3", "mjÿlk 3")]
SAME = [("молоко 500", "МОЛОКО 500"), ("牛奶", "牛奶"), ("Weißbrot", "WEISSBROT"), ("Milk", "MILKS"),
        ("Jalapeños", "jalapeño"), ("Γάλα", "γάλα"), ("İncir", "incir"), ("7up", "7UP")]
WITHOUT_ACCENTS = [("crème fraîche", "creme fraiche"), ("Creme fraiche", "crème fraîche"),
                   ("Jalapeño", "jalapeno"), ("Café", "cafe"), ("Yoğurt", "yogurt")]
PARTS = [("Cafe latte", "café"), ("Café au lait", "cafe"), ("Crème fraîche light", "creme fraiche"),
         ("Whole milk", "milk"), ("Milk", "whole milk"), ("Purée", "tomato puree"), ("pâte", "pâté")]


def found(have, asked):
    gid = db.session.query(Group).first().id
    db.session.add(Product(group_id=gid, name=have))
    db.session.flush()
    return [(c.score, c.reasons) for c in matching.match_products(gid, asked)]


@pytest.mark.parametrize("have,asked", OTHERS)
def test_another_word_is_not_found(app, auth_client, have, asked):
    with app.app_context():
        assert found(have, asked) == []


@pytest.mark.parametrize("have,asked", SAME)
@pytest.mark.parametrize("form", ["NFC", "NFD"])            # a Mac may store "é" as two characters
def test_the_same_word_is_exact(app, auth_client, have, asked, form):
    with app.app_context():
        [(score, why)] = found(unicodedata.normalize(form, have), asked)
        assert score == 1.0 or have == "İncir" and why == ["name without accents"]


@pytest.mark.parametrize("have,asked", WITHOUT_ACCENTS)
def test_accents_can_be_left_out(app, auth_client, have, asked):
    with app.app_context():
        assert found(have, asked) == [(0.9, ["name without accents"])]


@pytest.mark.parametrize("have,asked", PARTS)
def test_a_part_of_a_name(app, auth_client, have, asked):
    with app.app_context():
        assert found(have, asked) == [(0.5, ["substring"])]


def test_brand_description_and_concept_too(app, auth_client):
    with app.app_context():
        gid = db.session.query(Group).first().id
        concept = FoodConcept(group_id=gid, canonical_name="молоко 500")
        db.session.add(Product(group_id=gid, name="A", brand="Nestlé 500", concept=concept))
        db.session.add(Product(group_id=gid, name="B", notes="хлеб с маслом 500"))
        db.session.flush()

        def why(q):
            return [(c.product.name, c.reasons[0]) for c in matching.match_products(gid, q)]
        assert why("nestle") == [("A", "brand")] and why("молоко 500") == [("A", "alias/concept")]
        assert why("маслом") == [("B", "description")]
        assert why("сыр 500") == []


def left(app, lot):
    with app.app_context():
        return db.session.get(StockLot, lot["id"]).quantity


@pytest.mark.parametrize("have,asked", OTHERS)
def test_no_other_food_is_taken_from_stock(app, auth_client, add_stock, have, asked):
    lot = add_stock(have, 5)
    used = auth_client.post(f"{API}/stock/consume", json={"name": asked, "quantity": 1})
    assert used.status_code == 404 and left(app, lot) == 5
    cooked = auth_client.post(f"{API}/plan/cook", json={"ingredients": [{"name": asked, "quantity": 1}]})
    assert cooked.status_code == 200 and left(app, lot) == 5
    # What was bought becomes its own product.
    item = auth_client.post(f"{API}/shopping", json={"name": asked, "quantity": 1}).get_json()
    moved = auth_client.post(f"{API}/shopping/move-to-stock", json={"item_ids": [item["id"]]})
    assert moved.status_code == 200, moved.get_json()
    with app.app_context():
        assert {p.name for p in db.session.query(Product)} == {have, asked}


@pytest.mark.parametrize("have,asked", [SAME[0], SAME[2], *WITHOUT_ACCENTS[:3], PARTS[0]])
def test_the_right_food_is_taken(app, auth_client, add_stock, have, asked):
    lot = add_stock(have, 5)
    assert auth_client.post(f"{API}/stock/consume", json={"name": asked, "quantity": 1}).status_code == 200
    assert left(app, lot) == 4
    auth_client.post(f"{API}/plan/cook", json={"ingredients": [{"name": asked, "quantity": 1}]})
    assert left(app, lot) == 3
    item = auth_client.post(f"{API}/shopping", json={"name": asked, "quantity": 1}).get_json()
    auth_client.post(f"{API}/shopping/move-to-stock", json={"item_ids": [item["id"]]})
    with app.app_context():
        assert [p.name for p in db.session.query(Product)] == [have]
