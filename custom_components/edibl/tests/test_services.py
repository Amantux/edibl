"""Read services: response shapes, needs_clarification, curated errors."""
import pytest
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.edibl.const import CONF_HOST, CONF_TOKEN, DOMAIN

BASE = "http://edibl.test:7746/api/v1"


@pytest.fixture
async def setup(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}/dashboard", json={})
    aioclient_mock.get(f"{BASE}/dashboard/lifecycle", json={"items": []})
    aioclient_mock.get(f"{BASE}/shopping?status=all", json=[])
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="edibl_addon",
        data={CONF_HOST: "http://edibl.test:7746", CONF_TOKEN: "edbl_t"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _call(hass, service, data):
    return hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


LOT = {
    "product": {"name": "Whole milk"}, "location": {"name": "Fridge"},
    "quantity": 2, "quantityText": "2", "unit": "l",
    "expiryDate": "2026-12-28", "daysToExpiry": 3, "expiryStatus": "soon",
}


async def test_do_i_have_high_confidence(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/stock/resolve?q=milk",
                       json={"confidence": "high", "matchedOn": ["name"], "lot": LOT})
    res = await _call(hass, "do_i_have", {"name": "milk"})
    assert res["status"] == "found" and res["have"] is True
    assert res["name"] == "Whole milk" and res["location"] == "Fridge"
    assert res["matched_on"] == ["name"]
    # the integration forwards the REST API's bearer token
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == "Bearer edbl_t"


async def test_do_i_have_low_confidence_asks_and_never_guesses(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/stock/resolve?q=milk", json={
        "confidence": "low",
        "candidates": [{"name": "Whole milk", "location": "Fridge"},
                       {"name": "Almond milk", "location": "Pantry"}]})
    res = await _call(hass, "do_i_have", {"name": "milk"})
    assert res["status"] == "needs_clarification"
    assert res["have"] is None
    assert [c["name"] for c in res["candidates"]] == ["Whole milk", "Almond milk"]
    assert "quantity" not in res and "location" not in res


async def test_do_i_have_not_found(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/stock/resolve?q=saffron",
                       json={"confidence": "none", "candidates": []})
    res = await _call(hass, "do_i_have", {"name": "saffron"})
    assert res == {"status": "not_found", "have": False, "query": "saffron"}


async def test_do_i_have_url_encodes_query(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/stock/resolve?q=a%26b%20c", json={"confidence": "none"})
    res = await _call(hass, "do_i_have", {"name": "a&b c"})
    assert res["status"] == "not_found"


async def test_expiring_soon(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/dashboard/expiring?days=7",
                       json={"items": [LOT], "total": 1})
    res = await _call(hass, "expiring_soon", {"days": 7})
    assert res["days"] == 7 and res["count"] == 1
    assert res["items"][0]["name"] == "Whole milk"
    assert res["items"][0]["days_to_expiry"] == 3 and res["items"][0]["status"] == "soon"


async def test_shopping_list(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/shopping?status=needed", json=[
        {"id": "1", "name": "Eggs", "quantity": 12, "unit": "count", "note": "", "status": "needed"}])
    res = await _call(hass, "shopping_list", {})
    assert res["count"] == 1
    assert res["items"][0] == {"name": "Eggs", "quantity": 12, "unit": "count",
                               "note": "", "status": "needed"}


async def test_upstream_error_is_curated(hass, aioclient_mock, setup):
    aioclient_mock.get(f"{BASE}/dashboard/expiring?days=5", status=500,
                       text="secret-upstream-body host=10.0.0.5")
    with pytest.raises(HomeAssistantError) as exc:
        await _call(hass, "expiring_soon", {})
    assert str(exc.value) == "Edibl API returned 500"
    assert "secret" not in str(exc.value) and "10.0.0.5" not in str(exc.value)


async def test_unreachable_error_is_curated(hass, aioclient_mock, setup):
    import aiohttp
    aioclient_mock.get(f"{BASE}/shopping?status=needed",
                       exc=aiohttp.ClientConnectionError("Cannot connect to host 10.0.0.5:7746"))
    with pytest.raises(HomeAssistantError) as exc:
        await _call(hass, "shopping_list", {})
    assert "10.0.0.5" not in str(exc.value)


async def test_read_services_are_response_only(hass, setup):
    # SupportsResponse.ONLY: calling without return_response must be rejected.
    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "shopping_list", {}, blocking=True)


async def test_services_removed_on_unload(hass, setup):
    assert await hass.config_entries.async_unload(setup.entry_id)
    for s in ("do_i_have", "expiring_soon", "shopping_list"):
        assert not hass.services.has_service(DOMAIN, s)


async def test_no_destructive_services(hass, setup):
    assert set(hass.services.async_services()[DOMAIN]) == {
        "add_to_shopping_list", "do_i_have", "expiring_soon", "shopping_list"}
