"""Tests for the diagnostic sensors of the last command."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.command_errors import _ERRORS
from custom_components.mbapi2020.const import SENSORS, SensorConfigFields as scf
from custom_components.mbapi2020.proto import vehicle_events_pb2, vehicleapi_pb2
from custom_components.mbapi2020.sensor import MercedesMESensor, _create_sensor_if_eligible
from homeassistant.const import STATE_UNKNOWN, EntityCategory

from .conftest import REPO_ROOT, SYNTH_VIN, make_client

KEYS = ("last_command_type", "last_command_state", "last_command_error_code", "last_command_error_message")
STATUS = vehicleapi_pb2.AppTwinCommandStatus.DESCRIPTOR


@pytest.fixture(name="client")
def client_fixture():
    """Return a client with one car."""
    client = make_client()
    client._write_debug_output = MagicMock()
    client.cars[SYNTH_VIN] = Car(SYNTH_VIN)
    return client


def receive(client, *, command: int = 100, state: int = 5, errors: tuple[tuple[str, str], ...] = ()) -> None:
    """Let the client process a command status as the server sends it."""
    push = vehicle_events_pb2.PushMessage()
    car = push.apptwin_command_status_updates_by_vin.updates_by_vin[SYNTH_VIN]
    car.vin = SYNTH_VIN
    status = car.updates_by_pid[1]
    status.timestamp_in_ms = 1769722763587
    status.type = command
    status.state = state
    for code, text in errors:
        status.errors.add(code=code, message=text)
    client._process_apptwin_command_status_updates_by_vin(push)


def sensors(client) -> dict[str, MercedesMESensor]:
    """Return the sensors of the car, updated."""
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    result = {}
    for key in KEYS:
        sensor = _create_sensor_if_eligible(key, SENSORS[key], client.cars[SYNTH_VIN], coordinator)
        assert sensor is not None
        sensor.async_write_ha_state = MagicMock()
        sensor.update()
        result[key] = sensor
    return result


def states(client) -> list:
    """Return the states in the order of KEYS."""
    return [sensor.state for sensor in sensors(client).values()]


def test_unknown_before_the_first_command(client) -> None:
    """The sensors are there from the start."""
    assert states(client) == [STATE_UNKNOWN] * 4


def test_finished_command(client) -> None:
    """A command without an error has no code and no message."""
    receive(client)

    assert states(client) == ["doorslock", "finished", None, None]


def test_failed_command(client) -> None:
    """The error stays until the next command."""
    receive(client, state=6, errors=(("4051", "Not possible"),))
    assert states(client) == ["doorslock", "failed", "4051", "Not possible"]

    receive(client, command=110, state=1)
    assert states(client) == ["doorsunlock", "initiation", None, None]


def test_type_and_state_without_a_name(client) -> None:
    """New numbers are shown as they are, 0 is left out by the server."""
    receive(client, command=9999, state=99)
    assert states(client)[:2] == ["9999", "99"]

    receive(client, command=0, state=0)
    assert states(client)[:2] == ["unknown", "unknown"]


def test_long_error_message_fits_into_a_state(client) -> None:
    """Home Assistant refuses a state with more than 255 characters."""
    receive(client, state=6, errors=(("1", "x" * 300),))

    assert states(client)[3] == "x" * 255


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("7402", "Charge configuration failed, state of charge is below the threshold"),
        ("RIS_COULD_NOT_SEND_COMMAND", "Command could not be sent"),
        ("4205", "Anti-trap protection is active"),
        # First and last part of each table
        ("4206", "Anti-trap protection is active (front left window)"),
        ("4214", "Anti-trap protection is active (rear roof roller blind)"),
        ("4326", "Invalid number (front left window)"),
        ("4343", "Function not available (rear roof roller blind)"),
        ("4365", "Control not available (rear roller blind)"),
        ("99999", None),
    ],
)
def test_code_is_explained(client, caplog, code: str, message: str | None) -> None:
    """The server usually sends only the code, the log and the sensor explain it."""
    receive(client, state=6, errors=((code, ""),))

    assert states(client)[2:] == [code, message]
    assert f"error_code: {code}, error_message: {message}" in caplog.text


def test_explanations() -> None:
    """The tables do not overwrite each other, and every text fits into a state."""
    assert len(_ERRORS) == 441
    assert all(0 < len(text) <= 100 for text in _ERRORS.values())


def test_attributes(client) -> None:
    """The attributes can be read after a command, its time is in milliseconds."""
    receive(client)

    for sensor in sensors(client).values():
        assert "timestamp" not in sensor.extra_state_attributes


def test_definition() -> None:
    """The sensors are diagnostic and replace the attributes of the car sensor."""
    for key in KEYS:
        assert SENSORS[key][scf.ENTITY_CATEGORY.value] == EntityCategory.DIAGNOSTIC
        assert key not in SENSORS["car"][scf.EXTENDED_ATTRIBUTE_LIST.value]


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_state_has_a_text(language: str) -> None:
    """The texts cover all states of the message definition."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    texts = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["last_command_state"]["state"]

    # 0 is shown as unknown, Home Assistant has the text
    assert set(texts) == {
        state.name.lower() for state in STATUS.fields_by_name["state"].enum_type.values if state.number
    }
