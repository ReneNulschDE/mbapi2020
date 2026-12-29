"""Remote start temperature with the unit of the car."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfTemperature

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

KEY = "remoteStartTemperature"
UNITS = (
    vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["remote_start_temperature"]
    .message_type.fields_by_name["unit"]
    .enum_type.values_by_name
)


def create(status: str | None = None, **values):
    """Return the sensor after a full update with the temperature, None if it is not created."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    received = update.remote_start_temperature
    received.metadata.timestamp.seconds = 1798313086
    if status:
        received.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
    for name, value in values.items():
        setattr(received, name, value)
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return _create_sensor_if_eligible(KEY, SENSORS[KEY], client.cars[SYNTH_VIN], coordinator, False)


@pytest.mark.parametrize(
    ("reported", "display_value", "unit"),
    [("CELSIUS", "21.5", UnitOfTemperature.CELSIUS), ("FAHRENHEIT", "70.5", UnitOfTemperature.FAHRENHEIT)],
)
def test_temperature(reported: str, display_value: str, unit: str) -> None:
    """The unit belongs to the value the car displays, so both are used together."""
    entity = create(value=21.4, display_value=display_value, unit=UNITS[reported].number)

    assert entity is not None
    entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, None)
    assert entity.state == display_value
    assert entity.unit_of_measurement == unit
    assert entity.device_class == SensorDeviceClass.TEMPERATURE


def test_car_without_temperature() -> None:
    """A car that marks the temperature as not available gets no sensor."""
    assert create(status="VALUE_NOT_AVAILABLE") is None
