"""Sensor for the rating of the battery, built from the message definition as no test car sends it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.mbapi2020.client import _STATE_NAMES
from custom_components.mbapi2020.proto import vehicle_events_pb2
from homeassistant.const import STATE_UNKNOWN

from .conftest import REPO_ROOT, SYNTH_VIN
from .fixtures.build import build_vehicle_status_updates
from .test_ev_entities import TIMESTAMP, make_coordinator, make_sensor

ATTRIBUTE = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["battery_health"].message_type
VALUES = ATTRIBUTE.fields_by_name["value"].enum_type.values


@pytest.mark.parametrize("value", VALUES, ids=lambda value: value.name)
def test_state_is_the_name_of_the_value(value) -> None:
    """Every value of the message definition has the matching name."""
    sensor = make_sensor("batteryhealth", make_coordinator(battery_health=(value.number, None)))

    name = value.name.lower()
    assert sensor.state in {
        name,
        name.removeprefix("battery_").removesuffix("_state"),
        name.removeprefix("battery_health_"),
    }


def test_omitted_zero_is_green() -> None:
    """Protobuf leaves out the 0 of a green battery."""
    assert make_sensor("batteryhealth", make_coordinator(battery_health=(None, None))).state == "green"


def test_value_outside_the_definition_stays_a_number() -> None:
    """A value Mercedes adds later is shown as its number."""
    assert make_sensor("batteryhealth", make_coordinator(battery_health=(99, None))).state == "99"


@pytest.mark.parametrize("status", ["VALUE_INVALID", "VALUE_NOT_RECEIVED"])
def test_no_value_is_not_green(status: str) -> None:
    """Without a value the state is unknown."""
    assert make_sensor("batteryhealth", make_coordinator(battery_health=(None, status))).state == STATE_UNKNOWN


def test_no_sensor_without_the_attribute() -> None:
    """A car that does not have the attribute gets no sensor."""
    assert make_sensor("batteryhealth", make_coordinator(battery_health=(None, "VALUE_NOT_AVAILABLE"))) is None
    assert make_sensor("batteryhealth", make_coordinator()) is None


def test_partial_update() -> None:
    """A partial update without the attribute keeps the state, one with it changes the state."""
    coordinator = make_coordinator(battery_health=(1, None))
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = False
    coordinator.client._process_vehicle_status_updates(message)
    assert make_sensor("batteryhealth", coordinator).state == "yellow"

    update.battery_health.metadata.timestamp.seconds = TIMESTAMP + 60
    update.battery_health.value = 2
    coordinator.client._process_vehicle_status_updates(message)
    assert make_sensor("batteryhealth", coordinator).state == "red"


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_state_has_a_text(language: str) -> None:
    """The states in the translations are the ones of the sensor."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    states = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["batteryhealth"]["state"]

    assert set(states) == set(_STATE_NAMES["batteryHealth"].values())
    assert set(_STATE_NAMES["batteryHealth"]) == {value.number for value in VALUES}
