"""State of the blinds of the sunroof and the windows."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS, BinarySensors, SensorConfigFields as scf
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.const import STATE_UNKNOWN

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

WINDOW_STATES = {0: "intermediate", 1: "completely_opened", 2: "completely_closed"}
SUNROOF_STATES = {**WINDOW_STATES, 3: "opening", 4: "closing"}
BLINDS = {
    "sunroof_status_front_blind": SUNROOF_STATES,
    "sunroof_status_rear_blind": SUNROOF_STATES,
    "window_status_rear_blind": WINDOW_STATES,
    "window_status_rear_left_blind": WINDOW_STATES,
    "window_status_rear_right_blind": WINDOW_STATES,
}
NUMBERS = [(field, number, name) for field, states in BLINDS.items() for number, name in [*states.items(), (99, "99")]]


def create(field: str, state: int = 0, status: str | None = None, sent: bool = True):
    """Return the sensor of a blind after a full update, None if it is not created."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    if sent:
        attribute = getattr(update, field)
        attribute.metadata.timestamp.seconds = 1798313086
        if status:
            attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
        else:
            attribute.value = state
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    key = field.replace("_", "")
    entity = _create_sensor_if_eligible(key, SENSORS[key], client.cars[SYNTH_VIN], coordinator, False)
    if entity:
        entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, "error")
    return entity


@pytest.mark.parametrize(("field", "number", "name"), NUMBERS)
def test_state(field: str, number: int, name: str) -> None:
    """The state is a name, protobuf leaves out intermediate and an unknown state stays a number."""
    assert create(field, number).state == name


@pytest.mark.parametrize("field", BLINDS)
def test_car_without_the_blind(field: str) -> None:
    """A car that does not have it gets no sensor, a missing value is unknown."""
    assert create(field, status="VALUE_NOT_AVAILABLE") is None
    assert create(field, sent=False) is None
    assert create(field, status="VALUE_NOT_RECEIVED").state == STATE_UNKNOWN


@pytest.mark.parametrize("field", BLINDS)
@pytest.mark.parametrize("language", ["en", "de"])
def test_every_state_is_translated(field: str, language: str) -> None:
    """A missing translation would show the internal name."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
    assert set(sensors[field.replace("_", "")]["state"]) == set(BLINDS[field].values())


def test_windows_closed_has_no_blind_attributes() -> None:
    """They never had a value, as their names did not match the messages."""
    attributes = BinarySensors["windowStatusOverall"][scf.EXTENDED_ATTRIBUTE_LIST.value]
    assert not [name for name in attributes if "blind" in name.lower()]
