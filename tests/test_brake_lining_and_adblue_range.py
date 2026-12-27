"""Brake lining wear warning and AdBlue range."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.binary_sensor import _create_binary_sensor_if_eligible
from custom_components.mbapi2020.const import SENSORS, BinarySensors
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.const import UnitOfLength

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798313086
LINING = "warningbrakeliningwear"
RANGE = "rangeadblue"


def receive(attribute: str, status: str | None = None, **values):
    """Return the car and the coordinator after a message with this attribute."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    received = getattr(update, attribute)
    received.metadata.timestamp.seconds = TIMESTAMP
    if status:
        received.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
    for name, value in values.items():
        setattr(received, name, value)
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return client.cars[SYNTH_VIN], coordinator


@pytest.mark.parametrize("worn", [False, True])
def test_brake_lining_wear(worn: bool) -> None:
    """Protobuf leaves out False, so a message without a value means no warning."""
    car, coordinator = receive("warningbrakeliningwear", **({"value": True} if worn else {}))

    entity = _create_binary_sensor_if_eligible(LINING, BinarySensors[LINING], car, coordinator)

    assert entity is not None
    assert entity.is_on is worn


def test_adblue_range() -> None:
    """The range is created with the unit of the car."""
    car, coordinator = receive(
        "range_ad_blue",
        value=3800,
        display_value="3800",
        unit=vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["range_ad_blue"]
        .message_type.fields_by_name["unit"]
        .enum_type.values_by_name["KILOMETERS"]
        .number,
    )

    entity = _create_sensor_if_eligible(RANGE, SENSORS[RANGE], car, coordinator, False)

    assert entity is not None
    entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, None)
    assert entity.state == "3800"
    assert entity.native_unit_of_measurement == UnitOfLength.KILOMETERS


def test_car_without_adblue() -> None:
    """A car without AdBlue marks the range as not available and gets no sensor."""
    car, coordinator = receive("range_ad_blue", status="VALUE_NOT_AVAILABLE")

    assert _create_sensor_if_eligible(RANGE, SENSORS[RANGE], car, coordinator, False) is None
