"""The values of the charge inlet sensors can be translated."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from custom_components.mbapi2020.proto import vehicle_events_pb2
from homeassistant.const import STATE_UNKNOWN

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

INLET = (
    vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["charge_inlets"]
    .message_type.fields_by_name["value"]
    .message_type
)
SENSORS = {
    "chargeinletcoupler": (
        "coupler_state",
        {
            "PLUGGED": "plugged",
            "VEHICLE_PLUGGED": "vehicle_plugged",
            "VEHICLE_NOT_PLUGGED": "vehicle_not_plugged",
            "DEFECT": "defect",
            "UNKNOWN": None,
        },
    ),
    "chargeinletlock": (
        "lock_state",
        {
            "UNLOCKED": "unlocked",
            "LOCKED": "locked",
            "LOCK_STATE_NOT_CLEAR": "state_not_clear",
            "NOT_AVAILABLE": "state_not_available",
            "UNKNOWN": None,
        },
    ),
}


def received_value(sensor: str, field: str, number: int) -> str | None:
    """Return the value of a sensor after a message with this number."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    update.charge_inlets.metadata.timestamp.seconds = 1798288384
    setattr(update.charge_inlets.value.add(), field, number)
    client._process_vehicle_status_updates(message)
    attribute = getattr(client.cars[SYNTH_VIN].electric, sensor, None)
    return attribute.value if attribute else None


@pytest.mark.parametrize("sensor", SENSORS)
def test_values(sensor: str) -> None:
    """Every state of the message definition has its value, a valid translation key without spaces."""
    field, expected = SENSORS[sensor]
    states = {state.name.split("_STATE_", 1)[1]: state.number for state in INLET.fields_by_name[field].enum_type.values}
    assert set(states) == set(expected)

    for name, value in expected.items():
        received = received_value(sensor, field, states[name])
        # Proto3 leaves out the number 0, which is unknown
        assert received == value if value else received in (None, STATE_UNKNOWN)
        assert value is None or re.fullmatch("[a-z0-9_]+", value)


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("sensor", SENSORS)
def test_every_value_has_a_text(sensor: str, language: str) -> None:
    """The texts cover all values the integration returns."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"][sensor]["state"]

    assert set(texts) == {value for value in SENSORS[sensor][1].values() if value}
