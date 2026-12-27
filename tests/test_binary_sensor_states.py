"""States of the car that are neither a plain on nor a plain off."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.binary_sensor import MercedesMEBinarySensor
from custom_components.mbapi2020.const import BinarySensors
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798313086
WINDOWS = "window_status_overall"
TIRES = "tirewarninglamp"
WINDOWS_CLOSED = {
    "WINDOW_STATUS_OVERALL_OPEN": False,
    "WINDOW_STATUS_OVERALL_CLOSED": True,
    "WINDOW_STATUS_OVERALL_COMPLETELY_OPEN": False,
    "WINDOW_STATUS_OVERALL_AIRING": False,
    "WINDOW_STATUS_OVERALL_RUNNING": False,
}
TIRE_WARNING = {
    "TIREWARNINGLAMP_NO_COMBI_MESSAGE": False,
    "TIREWARNINGLAMP_CONSTANT_LIGHT": True,
    "TIREWARNINGLAMP_BLINKING_THEN_CONSTANT": True,
}


def states_of(attribute: str) -> dict[str, int]:
    """Return the states of an attribute in the message definition, by name."""
    field = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name[attribute]
    return {state.name: state.number for state in field.message_type.fields_by_name["value"].enum_type.values}


def make_binary_sensor(key: str, client) -> MercedesMEBinarySensor:
    """Return a binary sensor of the car."""
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return MercedesMEBinarySensor(key, BinarySensors[key], SYNTH_VIN, coordinator)


@pytest.mark.parametrize(
    ("key", "attribute", "expected"),
    [("windowStatusOverall", WINDOWS, WINDOWS_CLOSED), ("tirewarninglamp", TIRES, TIRE_WARNING)],
)
def test_every_state_of_the_message_definition(key: str, attribute: str, expected: dict[str, bool]) -> None:
    """Airing or moving windows are not closed, and a blinking tire warning lamp is a warning."""
    received = {}
    for name, number in states_of(attribute).items():
        client = make_client()
        message = build_vehicle_status_updates()
        update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
        update.full_update = True
        getattr(update, attribute).metadata.timestamp.seconds = TIMESTAMP
        if number:
            getattr(update, attribute).value = number
        client._process_vehicle_status_updates(message)
        received[name] = make_binary_sensor(key, client).is_on

    assert received == expected


@pytest.mark.parametrize("closed", [True, False])
def test_windows_from_the_rest_fallback(closed: bool) -> None:
    """The REST fallback derives a bool from the single windows."""
    client = make_client()
    client._process_vehicle_status_updates(build_vehicle_status_updates())
    windows = client.cars[SYNTH_VIN].windows
    windows.windowStatusOverall = SimpleNamespace(value=closed, retrievalstatus="VALID")

    assert make_binary_sensor("windowStatusOverall", client).is_on is closed
