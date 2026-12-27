"""Diagnostics support for MBAPI2020."""

from __future__ import annotations

import json
import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_EXCLUDED_CARS, DOMAIN, JSON_EXPORT_IGNORED_KEYS
from .event_log import async_get_event_log
from .helper import LogHelper as loghelper, MBJSONEncoder
from .ws_pause import pause_enabled, pause_start_hour

# Names the user or the charging provider gave a place, as a sensor and in the raw message
LOCATION_NAMES = (
    "last_event_zone",
    "smartChargingLocation",
    "smartChargingStation",
    "location_name",
    "charging_station_name",
)
# Of no use to find an error
NOT_NEEDED = (
    # The look of the car, helps to recognize it
    "line",
    "paint",
    "upholstery",
    # Links to the manual, with the country and the language of the user, and to a picture
    "userManual",
    "indicatorImageUrl",
    # Unreadable text for each command that is not available, different in every answer
    "reasonDetails",
)
TO_REDACT = (*JSON_EXPORT_IGNORED_KEYS, *LOCATION_NAMES, *NOT_NEEDED)


def _mask_vin_serial(vin: str) -> str:
    """Mask the serial number (positions 12-17) of a VIN or FIN.

    Positions 1-11 (manufacturer, model series, variant, model year, plant)
    stay readable so the vehicle type can still be told from the report.
    This is the format the log uses as well, see Mask_VIN.
    """
    return loghelper.Mask_VIN(vin)


def _mask_excluded_cars(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the entry with the VINs of the excluded cars masked.

    The option is free text, usually a comma-separated list. The separators
    stay, because a wrong one is a reason why a car is not excluded.
    """
    options = entry.get("options") or {}
    if not (excluded := options.get(CONF_EXCLUDED_CARS)):
        return entry
    masked = re.sub(r"[A-Za-z0-9]+", lambda match: _mask_vin_serial(match.group(0)), str(excluded))
    return {**entry, "options": {**options, CONF_EXCLUDED_CARS: masked}}


def _is_latitude_key(key: str) -> bool:
    key = key.lower()
    return key in ("lat", "positionlat") or key.endswith("latitude")


def _round_coordinate(value: Any) -> Any:
    """Round a coordinate to whole degrees, recursing into attribute dicts and lists."""
    if isinstance(value, dict):
        return {k: _round_coordinate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_round_coordinate(v) for v in value]
    if isinstance(value, float):
        return round(value)
    if isinstance(value, str) and "." in value:
        try:
            return str(round(float(value)))
        except ValueError:
            return value
    return value


def _round_latitudes(value: Any) -> Any:
    """Round every value stored under a latitude key so the report does not pinpoint the car."""
    if isinstance(value, dict):
        return {
            k: _round_coordinate(v) if isinstance(k, str) and _is_latitude_key(k) else _round_latitudes(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_round_latitudes(v) for v in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    domain = hass.data[DOMAIN][config_entry.entry_id]

    data = {"entry": _mask_excluded_cars(config_entry.as_dict()), "cars": []}

    paused_until = getattr(getattr(domain.client, "websocket", None), "paused_until", None)
    data["ws_pause"] = {
        "enabled": pause_enabled(config_entry),
        "start_hour": pause_start_hour(config_entry),
        "paused_until": paused_until.isoformat() if paused_until else None,
    }

    websocket = getattr(domain.client, "websocket", None)
    data["connection"] = {
        "state": getattr(websocket, "connection_state", None),
        "account_blocked": getattr(websocket, "account_blocked", None),
    }
    data["events"] = async_get_event_log(hass, config_entry.entry_id).as_dict()

    for car in domain.client.cars.values():
        masked_vin = _mask_vin_serial(car.finorvin)
        car_json = json.dumps(car, cls=MBJSONEncoder)
        # Entity IDs and other values embed the VIN, which key-based redaction does not catch
        identifiers = {car.finorvin, car.masterdata.get("fin"), car.masterdata.get("vin")}
        for identifier in identifiers:
            if isinstance(identifier, str) and identifier:
                car_json = re.sub(
                    re.escape(identifier), lambda m: _mask_vin_serial(m.group(0)), car_json, flags=re.IGNORECASE
                )
        data["cars"].append({masked_vin: _round_latitudes(json.loads(car_json))})

    return async_redact_data(data, TO_REDACT)
