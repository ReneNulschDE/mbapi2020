"""Time of the last park event."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.components.sensor import SensorDeviceClass

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

KEY = "lastParkEvent"


@pytest.mark.parametrize(("seconds", "state"), [(1798313086, "2026-12-26T19:24:46+00:00"), (0, None)])
def test_last_park_event(seconds: int, state: str | None) -> None:
    """The time has a time zone, and 1970 for no event so far makes the sensor unknown."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    update.last_park_event.metadata.timestamp.seconds = 1798313086
    update.last_park_event.value.seconds = seconds
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    entity = _create_sensor_if_eligible(KEY, SENSORS[KEY], client.cars[SYNTH_VIN], coordinator, False)

    assert entity is not None
    entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, None)
    assert entity.state == state
    assert entity.device_class == SensorDeviceClass.TIMESTAMP
