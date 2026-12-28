"""Read-only services for automations: thin wrappers over Edibl's REST API.

Each returns data (SupportsResponse.ONLY). Name matching is NOT done here — it is
the REST API's confidence-tiered resolver (/stock/resolve). A low-confidence match
returns ``needs_clarification`` + candidates and never a guess.
"""
from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv

from .const import (
    DOMAIN,
    READ_SERVICES,
    SERVICE_DO_I_HAVE,
    SERVICE_EXPIRING_SOON,
    SERVICE_SHOPPING_LIST,
)
from .coordinator import EdiblApiError

_DO_I_HAVE_SCHEMA = vol.Schema({vol.Required("name"): vol.All(cv.string, vol.Length(min=1))})
_EXPIRING_SCHEMA = vol.Schema({vol.Optional("days", default=5): vol.All(int, vol.Range(min=0, max=365))})
_SHOPPING_SCHEMA = vol.Schema(
    {vol.Optional("status", default="needed"): vol.In(["needed", "bought", "all"])}
)


def _coordinator(hass: HomeAssistant):
    coordinators = list(hass.data.get(DOMAIN, {}).values())
    if not coordinators:
        raise HomeAssistantError("No Edibl instance configured")
    return coordinators[0]


def _lot_summary(lot: dict) -> dict:
    product = lot.get("product") or {}
    location = lot.get("location") or {}
    return {
        "name": product.get("name", ""),
        "quantity": lot.get("quantity"),
        "quantity_text": lot.get("quantityText", ""),
        "unit": lot.get("unit", ""),
        "location": location.get("name", ""),
        "expiry_date": lot.get("expiryDate"),
        "days_to_expiry": lot.get("daysToExpiry"),
    }


def shape_do_i_have(query: str, resolved: dict) -> dict:
    """Map a /stock/resolve reply to the service response."""
    confidence = resolved.get("confidence")
    if confidence == "high" and resolved.get("lot"):
        return {
            "status": "found",
            "have": True,
            "query": query,
            "matched_on": resolved.get("matchedOn", []),
            **_lot_summary(resolved["lot"]),
        }
    if confidence == "low":
        return {
            "status": "needs_clarification",
            "have": None,
            "query": query,
            "message": resolved.get("message", ""),
            "candidates": [
                {
                    "name": c.get("name", ""),
                    "brand": c.get("brand", ""),
                    "location": c.get("location", ""),
                    "next_expiry": c.get("nextExpiry"),
                    "lots": c.get("lots"),
                }
                for c in resolved.get("candidates", [])
            ],
        }
    return {"status": "not_found", "have": False, "query": query}


def shape_expiring(days: int, payload: dict) -> dict:
    items = [_lot_summary(lot) | {"status": lot.get("expiryStatus", "")} for lot in payload.get("items", [])]
    return {"days": days, "count": len(items), "items": items}


def shape_shopping(status: str, items: list) -> dict:
    out = [
        {
            "name": i.get("name", ""),
            "quantity": i.get("quantity"),
            "unit": i.get("unit", ""),
            "note": i.get("note", ""),
            "status": i.get("status", ""),
        }
        for i in items
    ]
    return {"status_filter": status, "count": len(out), "items": out}


def async_register_read_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_DO_I_HAVE):
        return

    async def _do_i_have(call: ServiceCall) -> ServiceResponse:
        name = call.data["name"].strip()
        try:
            resolved = await _coordinator(hass).async_resolve_stock(name)
        except EdiblApiError as err:
            raise HomeAssistantError(str(err)) from err
        return shape_do_i_have(name, resolved)

    async def _expiring(call: ServiceCall) -> ServiceResponse:
        try:
            payload = await _coordinator(hass).async_expiring(call.data["days"])
        except EdiblApiError as err:
            raise HomeAssistantError(str(err)) from err
        return shape_expiring(call.data["days"], payload)

    async def _shopping(call: ServiceCall) -> ServiceResponse:
        try:
            items = await _coordinator(hass).async_shopping_list(call.data["status"])
        except EdiblApiError as err:
            raise HomeAssistantError(str(err)) from err
        return shape_shopping(call.data["status"], items)

    for name, handler, schema in (
        (SERVICE_DO_I_HAVE, _do_i_have, _DO_I_HAVE_SCHEMA),
        (SERVICE_EXPIRING_SOON, _expiring, _EXPIRING_SCHEMA),
        (SERVICE_SHOPPING_LIST, _shopping, _SHOPPING_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.ONLY
        )


def async_remove_read_services(hass: HomeAssistant) -> None:
    for name in READ_SERVICES:
        hass.services.async_remove(DOMAIN, name)
