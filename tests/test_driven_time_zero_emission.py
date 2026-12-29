"""Zero-emission driving time since the start and since the reset."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfTime

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

SENSOR_FIELDS = {"drivenTimeZEReset": "driven_time_z_e_reset", "drivenTimeZEStart": "driven_time_z_e_start"}


def create(key: str, status: str | None = None, value: int | None = None):
    """Return the sensor after a full update with this attribute, None if it is not created."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    received = getattr(update, SENSOR_FIELDS[key])
    received.metadata.timestamp.seconds = 1798313086
    if status:
        received.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
    if value is not None:
        received.value = value
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return _create_sensor_if_eligible(key, SENSORS[key], client.cars[SYNTH_VIN], coordinator, False)


@pytest.mark.parametrize("key", SENSOR_FIELDS)
@pytest.mark.parametrize("minutes", [0, 36])
def test_driven_time(key: str, minutes: int) -> None:
    """The time is shown in minutes, protobuf leaves out the 0 at the start of a trip."""
    entity = create(key, value=minutes)

    assert entity is not None
    entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, None)
    assert int(entity.state) == minutes
    assert entity.device_class == SensorDeviceClass.DURATION
    assert entity.native_unit_of_measurement == UnitOfTime.MINUTES


@pytest.mark.parametrize("key", SENSOR_FIELDS)
def test_car_without_zero_emission_time(key: str) -> None:
    """An electric car marks the time as not available and gets no sensor."""
    assert create(key, status="VALUE_NOT_AVAILABLE") is None
