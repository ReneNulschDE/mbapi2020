"""A binary sensor whose value the car marks as not valid is unknown."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.binary_sensor import MercedesMEBinarySensor
from custom_components.mbapi2020.const import BinarySensors
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798313086


def is_on(key: str, attribute: str, value: int | None = None, status: str | None = None) -> bool | None:
    """Return the state of a binary sensor after a message with this value and status."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    received = getattr(update, attribute)
    received.metadata.timestamp.seconds = TIMESTAMP
    if value:
        received.value = value
    if status:
        received.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return MercedesMEBinarySensor(key, BinarySensors[key], SYNTH_VIN, coordinator).is_on


@pytest.mark.parametrize("status", ["VALUE_INVALID", "VALUE_NOT_RECEIVED", "VALUE_NOT_AVAILABLE"])
@pytest.mark.parametrize("key", ["warningbrakefluid", "warningwashwater", "tirewarninglamp"])
def test_warning_without_a_value(key: str, status: str) -> None:
    """No value is not the same as no problem."""
    assert is_on(key, key, status=status) is None


@pytest.mark.parametrize("key", ["warningbrakefluid", "warningwashwater", "tirewarninglamp"])
def test_warning_with_a_value(key: str) -> None:
    """Protobuf leaves out the 0, without a status it is valid and means no problem."""
    assert is_on(key, key) is False
    assert is_on(key, key, value=1) is True
