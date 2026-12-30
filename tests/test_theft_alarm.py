"""Entities of the theft alarm, next to the attributes of theftsystemarmed."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.binary_sensor import _create_binary_sensor_if_eligible
from custom_components.mbapi2020.const import SENSORS, BinarySensors
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import STATE_NAMES, _create_sensor_if_eligible
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import STATE_UNKNOWN

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798313086
ACTIVE = "theftalarmactive"
ARMED = "theftsystemarmed"
WARNING = "lastTheftWarning"
REASON = "lastTheftWarningReason"
TOW = "towProtectionSensorStatus"
INACTIVE = "vehicleTheftAlarmInactiveReason"
FIELDS = {
    ACTIVE: "theft_alarm_active",
    ARMED: "theft_system_armed",
    WARNING: "last_theft_warning",
    REASON: "last_theft_warning_reason",
    TOW: "tow_protection_sensor_status",
    INACTIVE: "vehicle_theft_alarm_inactive_reason",
}


def receive(client=None, status: str | None = None, **values: int | bool):
    """Receive a message with the given fields and return the client."""
    first = client is None
    client = client or make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = first
    for key, value in values.items():
        attribute = getattr(update, FIELDS[key])
        attribute.metadata.timestamp.seconds = TIMESTAMP
        if status:
            attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
        elif key == WARNING:
            attribute.value.seconds = value
        else:
            attribute.value = value
    client._process_vehicle_status_updates(message)
    return client


def create(client, key: str):
    """Return the entity, None if it is not created."""
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    car = client.cars[SYNTH_VIN]
    if key in BinarySensors:
        return _create_binary_sensor_if_eligible(key, BinarySensors[key], car, coordinator)
    entity = _create_sensor_if_eligible(key, SENSORS[key], car, coordinator, False)
    if entity:
        entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, "error")
    return entity


def test_alarm_goes_off_and_ends() -> None:
    """Both changes arrive in partial updates; protobuf leaves out the value of an inactive alarm."""
    client = receive(**{ACTIVE: False})
    assert create(client, ACTIVE).is_on is False
    receive(client, **{ACTIVE: True})
    assert create(client, ACTIVE).is_on is True
    receive(client, **{ACTIVE: False})
    assert create(client, ACTIVE).is_on is False


@pytest.mark.parametrize(("seconds", "state"), [(TIMESTAMP, "2026-12-26T19:24:46+00:00"), (0, None)])
def test_last_warning(seconds: int, state: str | None) -> None:
    """The time has a time zone and is unknown without a warning so far."""
    entity = create(receive(**{WARNING: seconds}), WARNING)
    assert entity.state == state
    assert entity.device_class == SensorDeviceClass.TIMESTAMP


@pytest.mark.parametrize(
    ("key", "number", "name"),
    [
        (REASON, 0, "no_alarm"),
        (REASON, 17, "door_front_left"),
        (REASON, 33, "its"),
        (TOW, 0, "not_active_but_selected"),
        (TOW, 2, "active"),
        (INACTIVE, 0, "no_error"),
        (INACTIVE, 2, "siren_bat"),
    ],
)
def test_state_is_a_name(key: str, number: int, name: str) -> None:
    """The state is a name, also for 0, which protobuf leaves out."""
    assert create(receive(**{key: number}), key).state == name


@pytest.mark.parametrize("key", [REASON, TOW, INACTIVE])
def test_unknown_number_stays_a_number(key: str) -> None:
    """A state that is not in the message definition yet is shown as it is."""
    assert str(create(receive(**{key: 99}), key).state) == "99"


def test_attributes_of_theft_system_armed_stay_the_same() -> None:
    """Templates may read the numbers, so only the new sensors have names."""
    client = receive(**{ARMED: True, ACTIVE: True, WARNING: TIMESTAMP, REASON: 17, TOW: 2})
    attributes = create(client, ARMED).extra_state_attributes
    assert {key: int(attributes[key]) for key in ("theftAlarmActive", WARNING, REASON, TOW)} == {
        "theftAlarmActive": 1,
        WARNING: TIMESTAMP,
        REASON: 17,
        TOW: 2,
    }


@pytest.mark.parametrize("key", [ACTIVE, WARNING, REASON, TOW, INACTIVE])
def test_without_a_value(key: str) -> None:
    """A car without the function gets no entity, a missing value is unknown."""
    assert create(receive(status="VALUE_NOT_AVAILABLE", **{key: 0}), key) is None
    assert create(receive(**{ARMED: True}), key) is None

    entity = create(receive(status="VALUE_NOT_RECEIVED", **{key: 0}), key)
    assert (entity.is_on is None) if key == ACTIVE else (entity.state == STATE_UNKNOWN)


@pytest.mark.parametrize("key", [REASON, TOW, INACTIVE])
@pytest.mark.parametrize("language", ["en", "de"])
def test_every_state_is_translated(key: str, language: str) -> None:
    """A missing translation would show the internal name."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
    assert set(sensors[key.lower()]["state"]) == set(STATE_NAMES[key].values())


@pytest.mark.parametrize("language", ["en", "de"])
def test_interior_and_tow_protection_have_the_same_texts(language: str) -> None:
    """Both have the same states, but the older sensor for the interior shows them as numbers."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
    tow = sensors[TOW.lower()]["state"]
    assert sensors["interiorprotectionsensorstatus"]["state"] == {
        number: tow[name] for number, name in STATE_NAMES[TOW].items()
    }
