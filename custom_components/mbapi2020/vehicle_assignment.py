"""Integration for Mercedes-Benz vehicles."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue, async_delete_issue

from .const import DOMAIN, LOGGER
from .helper import LogHelper as loghelper

ISSUE_PREFIX = "vehicle_unassigned"


def assigned_vins(masterdata: Any) -> set[str] | None:
    """Return the VINs the account can access, or None when the answer is unusable.

    Covers the vehicles assigned to the user and the vehicles booked in a fleet,
    the same lists the setup reads. An error answer has neither list and must
    not be taken for an account without vehicles.
    """
    if not isinstance(masterdata, dict) or not isinstance(masterdata.get("assignedVehicles"), list):
        return None

    vehicles: list[Any] = list(masterdata["assignedVehicles"])
    for fleet in masterdata.get("fleets") or []:
        if isinstance(fleet, dict):
            vehicles.extend(fleet.get("bookedVehicles") or [])

    vins: set[str] = set()
    for car in vehicles:
        if isinstance(car, dict) and (vin := car.get("vin") or car.get("fin")):
            vins.add(vin)
    return vins


def issue_id(entry_id: str, vin: str) -> str:
    """Return the repair issue id for a vehicle of a config entry."""
    return f"{ISSUE_PREFIX}_{entry_id}_{vin}"


def registered_vins(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    """Return the VINs of the devices registered for a config entry, with the device names."""
    vins: dict[str, str] = {}
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        for domain, identifier in device.identifiers:
            if domain == DOMAIN:
                vins[identifier] = device.name_by_user or device.name or identifier
    return vins


@callback
def async_update_issues(
    hass: HomeAssistant,
    entry: ConfigEntry,
    known: dict[str, str],
    assigned: set[str],
) -> None:
    """Raise a repair issue for each known vehicle the account no longer has, clear it for the others.

    known maps the VINs set up in Home Assistant to a display name.
    """
    excluded = entry.options.get("excluded_cars", []) if entry.options else []
    for vin, name in known.items():
        if vin in assigned or vin in excluded:
            async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id, vin))
            continue

        LOGGER.warning("Vehicle %s is no longer assigned to the account", loghelper.Mask_VIN(vin))
        async_create_issue(
            hass,
            DOMAIN,
            issue_id(entry.entry_id, vin),
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key="vehicle_unassigned",
            translation_placeholders={
                "name": name,
                "vin": loghelper.Mask_VIN(vin),
                "account": entry.title,
            },
        )


@callback
def async_delete_vehicle_issue(hass: HomeAssistant, entry: ConfigEntry, vin: str) -> None:
    """Remove the repair issue of a vehicle, for example after its device was deleted."""
    async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id, vin))
