"""Sensors for the preconditioning of the HV battery."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.const import STATE_UNKNOWN, UnitOfTime

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798288384
STATE = "hvbatteryprecondstate"
DURATION = "hvbatteryprecondduration"
AVAILABILITY = "hvbatteryprecondavailability"
REQUEST = "hvbatteryprecondrequeststate"
STATE_VALUE = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name[
    "hv_battery_precond_state"
].message_type.fields_by_name["value"]
AVAILABILITY_VALUE = vehicle_events_pb2.HvBatteryPrecondAvailabilityEnumAttribute.DESCRIPTOR.fields_by_name["value"]
REQUEST_STATUS = vehicle_events_pb2.HvBatteryPrecondRequestState.DESCRIPTOR.fields_by_name["status"]


def number(side: str, name: str) -> int:
    """Return the number of a state of the charging or the discharging side."""
    return STATE_VALUE.message_type.fields_by_name[side].enum_type.values_by_name[name].number


class PreconditionedCar:
    """A car that receives messages about the preconditioning."""

    def __init__(self) -> None:
        """Initialize."""
        self.client = make_client()
        self.full_update = True

    def receive(
        self,
        side: str = "charging",
        state: str | int | None = None,
        minutes: int | None = None,
        status: str | None = None,
    ) -> None:
        """Receive a message; as in the real ones, an inactive state and 0 minutes are left out."""
        message = build_vehicle_status_updates()
        update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
        update.full_update = self.full_update
        self.full_update = False
        for attribute in (update.hv_battery_precond_state, update.hv_battery_precond_duration):
            attribute.metadata.timestamp.seconds = TIMESTAMP
            if status:
                attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
        if not status:
            update.hv_battery_precond_state.value.SetInParent()
        if state:
            setattr(
                update.hv_battery_precond_state.value, side, number(side, state) if isinstance(state, str) else state
            )
        if minutes:
            update.hv_battery_precond_duration.value = minutes
        self.client._process_vehicle_status_updates(message)

    def receive_reason(
        self, availability: int | None = None, request: int | None = None, status: str | None = None
    ) -> None:
        """Receive the availability and the answer to a request; without a number the default is left out."""
        message = build_vehicle_status_updates()
        update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
        update.full_update = self.full_update
        self.full_update = False
        for attribute in (update.hv_battery_precond_availability, update.hv_battery_precond_request_state):
            attribute.metadata.timestamp.seconds = TIMESTAMP
            if status:
                attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
        if not status:
            # Who asked for it, as a real car reports it for the button in the car
            value = update.hv_battery_precond_request_state.value
            value.main_category = 1
            if request:
                value.status = request
            if availability:
                update.hv_battery_precond_availability.value = availability
        self.client._process_vehicle_status_updates(message)

    def sensor(self, key: str):
        """Return the sensor with its state read, None when the car does not get it."""
        coordinator = SimpleNamespace(
            hass=None, client=self.client, config_entry=SimpleNamespace(options={}), last_update_success=True
        )
        sensor = _create_sensor_if_eligible(key, SENSORS[key], self.client.cars[SYNTH_VIN], coordinator)
        if sensor:
            sensor._state = sensor._get_car_value(
                sensor._feature_name, sensor._object_name, sensor._attrib_name, "error"
            )
        return sensor


def test_heating_before_fast_charging() -> None:
    """The course a real car reported: inactive, heating with a falling time, inactive."""
    car = PreconditionedCar()
    states = []
    for state, minutes in (
        (None, None),
        ("CHARGING_HEATING_ACTIVE", 43),
        ("CHARGING_HEATING_ACTIVE", 21),
        (None, None),
    ):
        car.receive(state=state, minutes=minutes)
        states.append((car.sensor(STATE).state, int(car.sensor(DURATION).state)))

    assert states == [("inactive", 0), ("heating_active", 43), ("heating_active", 21), ("inactive", 0)]
    assert car.sensor(DURATION).unit_of_measurement == UnitOfTime.MINUTES


def test_discharging_side() -> None:
    """The battery can be conditioned for driving as well, which is reported in the other field."""
    car = PreconditionedCar()
    car.receive(side="discharging", state="DISCHARGING_COOLING_ACTIVE")

    assert car.sensor(STATE).state == "cooling_active"


def test_state_the_integration_does_not_know() -> None:
    """A state Mercedes adds arrives as a number and does not stop the rest of the message."""
    car = PreconditionedCar()
    car.receive(state=9, minutes=12)

    assert car.sensor(STATE).state == "9"
    assert int(car.sensor(DURATION).state) == 12


@pytest.mark.parametrize("value", AVAILABILITY_VALUE.enum_type.values, ids=lambda value: value.name)
def test_availability(value) -> None:
    """Every availability is shown by name, also the default that is left out of the message."""
    car = PreconditionedCar()
    car.receive_reason(availability=value.number)

    assert car.sensor(AVAILABILITY).state == value.name.removeprefix("HV_BATTERY_PRECOND_AVAILABILITY_").lower()


@pytest.mark.parametrize("value", REQUEST_STATUS.enum_type.values, ids=lambda value: value.name)
def test_request(value) -> None:
    """Every answer is shown by name, also the default that is left out of the message."""
    car = PreconditionedCar()
    car.receive_reason(request=value.number)

    assert car.sensor(REQUEST).state == value.name.removeprefix("STATE_").lower()


def test_reason_stays_until_the_next_one() -> None:
    """An update about something else keeps the reason, the next answer replaces it."""
    car = PreconditionedCar()
    car.receive_reason(availability=2, request=4)
    car.receive(state="CHARGING_HEATING_ACTIVE", minutes=10)
    assert (car.sensor(AVAILABILITY).state, car.sensor(REQUEST).state) == (
        "temporarily_not_available_low_soc",
        "battery_level_low",
    )

    car.receive_reason(availability=1)
    assert (car.sensor(AVAILABILITY).state, car.sensor(REQUEST).state) == ("fully_available", "ok")


def test_reason_the_integration_does_not_know() -> None:
    """A value Mercedes adds stays a number."""
    car = PreconditionedCar()
    car.receive_reason(availability=99, request=98)

    assert (car.sensor(AVAILABILITY).state, car.sensor(REQUEST).state) == ("99", "98")


@pytest.mark.parametrize("key", [AVAILABILITY, REQUEST])
def test_reason_without_a_value(key: str) -> None:
    """An invalid value is unknown, and a car without the attribute gets no sensor."""
    car = PreconditionedCar()
    car.receive_reason(status="VALUE_INVALID")
    assert car.sensor(key).state == STATE_UNKNOWN

    car = PreconditionedCar()
    car.receive_reason(status="VALUE_NOT_AVAILABLE")
    assert car.sensor(key) is None

    # Such a car can leave the attribute out as well
    car = PreconditionedCar()
    car.receive()
    assert car.sensor(key) is None


@pytest.mark.parametrize("key", [STATE, DURATION])
def test_without_a_value(key: str) -> None:
    """An invalid value is unknown, and a car without the attributes gets no sensors."""
    car = PreconditionedCar()
    car.receive(status="VALUE_INVALID")
    assert car.sensor(key).state == STATE_UNKNOWN

    car = PreconditionedCar()
    car.receive(status="VALUE_NOT_AVAILABLE")
    assert car.sensor(key) is None


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_state_has_a_text(language: str) -> None:
    """The texts cover all states of both fields."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"][STATE]["state"]
    names = {
        value.name.removeprefix(f"{side.upper()}_").lower()
        for side in ("charging", "discharging")
        for value in STATE_VALUE.message_type.fields_by_name[side].enum_type.values
    }

    # Inactive is left out of a message, its different names never arrive
    assert set(texts) == names - {"heating_inactive"} | {"inactive"}


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_reason_has_a_text(language: str) -> None:
    """The texts cover every availability and every answer."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]

    for key, field, prefix in (
        (AVAILABILITY, AVAILABILITY_VALUE, "HV_BATTERY_PRECOND_AVAILABILITY_"),
        (REQUEST, REQUEST_STATUS, "STATE_"),
    ):
        names = {value.name.removeprefix(prefix).lower() for value in field.enum_type.values}
        assert set(texts[key]["state"]) == names
