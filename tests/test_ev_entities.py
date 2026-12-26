"""Entities for the state of the battery, the charging, the connection and the service of a car."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.binary_sensor import _create_binary_sensor_if_eligible
from custom_components.mbapi2020.const import SENSORS, BinarySensors
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.const import STATE_UNKNOWN, UnitOfLength

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1780591500
STATUS = vehicle_events_pb2.AttributeStatus


def distance_unit(attribute, name: str) -> int:
    """Return the number of a distance unit."""
    return attribute.DESCRIPTOR.fields_by_name["unit"].enum_type.values_by_name[name].number


def make_coordinator(full_update: bool = True, **attributes: tuple[int | None, str | None]) -> SimpleNamespace:
    """Return a coordinator whose car received these attributes, each as (value, status)."""
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = full_update
    for name, (value, status) in attributes.items():
        attribute = getattr(update, name)
        attribute.metadata.timestamp.seconds = TIMESTAMP
        if value is not None:
            attribute.value = value
        if hasattr(attribute, "display_value"):
            # Unlike the value, the car always sends it, also for a 0
            attribute.display_value = str(value or 0)
            attribute.unit = distance_unit(attribute, "KILOMETERS")
        if status is not None:
            attribute.metadata.status = STATUS.Value(status)
    client = make_client()
    client._process_vehicle_status_updates(message)
    return SimpleNamespace(hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True)


def make_sensor(key: str, coordinator: SimpleNamespace):
    """Return the sensor with its state read, None when the car does not get it."""
    car = coordinator.client.cars[SYNTH_VIN]
    sensor = _create_sensor_if_eligible(key, SENSORS[key], car, coordinator)
    if sensor:
        sensor.async_write_ha_state = lambda: None
        sensor._state = sensor._get_car_value(sensor._feature_name, sensor._object_name, sensor._attrib_name, "error")
    return sensor


NUMBER_SENSORS = [
    ("hvbatterystateofhealth", "hv_battery_state_of_health", "%"),
    ("serviceintervaldays", "serviceintervaldays", "d"),
    ("serviceintervaldistance", "serviceintervaldistance", "km"),
    ("gainedrange", "gained_range_since_start_of_charging", "km"),
    ("chargingerrordetails", "charging_error_details", None),
]


@pytest.mark.parametrize(("key", "attribute", "unit"), NUMBER_SENSORS)
def test_sensor_reads_the_value(key: str, attribute: str, unit: str | None) -> None:
    """The value of the car is the state, with the unit of the sensor."""
    sensor = make_sensor(key, make_coordinator(**{attribute: (14, None)}))

    assert int(sensor.state) == 14
    assert sensor.unit_of_measurement == unit


@pytest.mark.parametrize(("unit", "expected"), [("MILES", UnitOfLength.MILES), (None, None)])
@pytest.mark.parametrize(
    ("key", "attribute"),
    [
        ("gainedrange", "gained_range_since_start_of_charging"),
        ("serviceintervaldistance", "serviceintervaldistance"),
    ],
)
def test_distance_of_a_car_in_miles(key: str, attribute: str, unit: str | None, expected: str | None) -> None:
    """The value is always in km, only the display value matches the unit the car reports.

    Without a reported unit there is none, rather than miles shown as km.
    """
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    distance = getattr(update, attribute)
    distance.value = 100
    distance.display_value = "62"
    if unit:
        distance.unit = distance_unit(distance, unit)
    distance.metadata.timestamp.seconds = TIMESTAMP
    coordinator = make_coordinator()
    coordinator.client._process_vehicle_status_updates(message)

    sensor = make_sensor(key, coordinator)

    assert sensor.state == "62"
    assert sensor.unit_of_measurement == expected


def test_only_one_service_interval_has_a_value() -> None:
    """The car sends the days or the distance, the other sensor is unknown."""
    coordinator = make_coordinator(serviceintervaldays=(725, None), serviceintervaldistance=(None, "VALUE_INVALID"))

    assert int(make_sensor("serviceintervaldays", coordinator).state) == 725
    assert make_sensor("serviceintervaldistance", coordinator).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "key", ["gainedrange", "chargingerrordetails", "serviceintervaldays", "serviceintervaldistance"]
)
def test_omitted_zero_is_zero(key: str) -> None:
    """Protobuf leaves out a 0, with a timestamp it is a value all the same."""
    attribute = next(attribute for name, attribute, _ in NUMBER_SENSORS if name == key)

    assert int(make_sensor(key, make_coordinator(**{attribute: (None, None)})).state) == 0


@pytest.mark.parametrize(("key", "attribute", "unit"), NUMBER_SENSORS)
def test_sensor_without_a_value(key: str, attribute: str, unit: str | None) -> None:
    """No value yet is unknown, and a car without the attribute gets no sensor."""
    assert make_sensor(key, make_coordinator(**{attribute: (None, "VALUE_INVALID")})).state == STATE_UNKNOWN
    assert make_sensor(key, make_coordinator(**{attribute: (None, "VALUE_NOT_AVAILABLE")})) is None
    assert make_sensor(key, make_coordinator()) is None


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_charging_error_has_a_text(language: str) -> None:
    """Only the reserved numbers stay without a text."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    states = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["chargingerrordetails"]["state"]
    field = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["charging_error_details"]
    values = field.message_type.fields_by_name["value"].enum_type.values

    assert set(states) == {str(value.number) for value in values if "RESERVED" not in value.name}


def make_binary_sensor(key: str, coordinator: SimpleNamespace):
    """Return the binary sensor, None when the car does not get it."""
    car = coordinator.client.cars[SYNTH_VIN]
    return _create_binary_sensor_if_eligible(key, BinarySensors[key], car, coordinator)


@pytest.mark.parametrize(
    ("key", "attribute", "value", "expected"),
    [
        ("vehicleonline", "vehicle_data_connection_state", None, False),
        ("vehicleonline", "vehicle_data_connection_state", 1, True),
        ("hvbatterythermalwarning", "hv_battery_thermal_propagation_event", None, False),
        ("hvbatterythermalwarning", "hv_battery_thermal_propagation_event", 1, True),
        ("hvbatterythermalwarning", "hv_battery_thermal_propagation_event", 2, True),
    ],
)
def test_binary_sensor_state(key: str, attribute: str, value: int | None, expected: bool) -> None:
    """The highest warning level is on, the generic mapping would read the 2 as off."""
    sensor = make_binary_sensor(key, make_coordinator(**{attribute: (value, None)}))

    assert sensor.is_on is expected


@pytest.mark.parametrize(
    ("key", "attribute"),
    [
        ("vehicleonline", "vehicle_data_connection_state"),
        ("hvbatterythermalwarning", "hv_battery_thermal_propagation_event"),
    ],
)
def test_binary_sensor_without_a_value(key: str, attribute: str) -> None:
    """No value must not look like "no warning"; a car without the attribute gets no sensor."""
    for status in ("VALUE_INVALID", "VALUE_NOT_RECEIVED"):
        assert make_binary_sensor(key, make_coordinator(**{attribute: (None, status)})).is_on is None
    assert make_binary_sensor(key, make_coordinator(**{attribute: (None, "VALUE_NOT_AVAILABLE")})) is None
    assert make_binary_sensor(key, make_coordinator()) is None


def test_warning_level_is_an_attribute() -> None:
    """The attribute tells the two warning levels apart."""
    coordinator = make_coordinator(hv_battery_thermal_propagation_event=(2, None))
    sensor = make_binary_sensor("hvbatterythermalwarning", coordinator)

    assert sensor.extra_state_attributes["hvBatteryThermalPropagationEvent"] == 2
