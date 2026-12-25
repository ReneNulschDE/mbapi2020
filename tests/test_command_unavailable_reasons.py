"""Tests for the command unavailable reasons feature (issue #498).

The offline client from conftest gets a car whose capabilities dict lists a
command with isAvailable, reasons and reasonDetails, as the REST capabilities
list reports them. Each test calls the real command method and asserts the
ServiceValidationError carries the car's reasons and details - or nothing at
all when the car reports none.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client, _get_command_reasons
from custom_components.mbapi2020.proto import client_pb2
from homeassistant.exceptions import ServiceValidationError

from .conftest import make_client
from .fixtures.build import SYNTH_VIN


def _command(
    name: str,
    *,
    is_available: bool = True,
    reasons: list[str] | None = None,
    reason_details: list[str] | None = None,
) -> dict[str, Any]:
    """Build a single command dict for capabilities."""
    cmd: dict[str, Any] = {
        "commandName": name,
        "isAvailable": is_available,
    }
    if reasons is not None:
        cmd["reasons"] = reasons
    if reason_details is not None:
        cmd["reasonDetails"] = reason_details
    return cmd


def _client_with_capabilities(
    commands: list[dict[str, Any]],
    *,
    pin: str | None = "1234",
) -> tuple[Client, list[client_pb2.ClientMessage]]:
    """Return a client with one car whose capabilities are set, and sent messages."""
    client = make_client()
    if pin is not None:
        client.config_entry.options["pin"] = pin
    car = Car(SYNTH_VIN)
    car.capabilities = {"commands": list(commands)}
    # _is_car_feature_available reads car.features, which the real flow derives
    # from the capabilities via command_capability_features.
    car.features = {command["commandName"]: bool(command.get("isAvailable")) for command in commands}
    client.cars[SYNTH_VIN] = car

    sent: list[client_pb2.ClientMessage] = []

    async def _capture(message) -> None:
        decoded = client_pb2.ClientMessage()
        decoded.ParseFromString(message.SerializeToString())
        sent.append(decoded)

    client.execute_car_command = _capture  # type: ignore[method-assign]
    return client, sent


# ---- _get_command_reasons ----------------------------------------------------------------------------------------


def test_reasons_of_a_command_with_reasons_and_details() -> None:
    """The reasons and reasonDetails of the listed command come back."""
    client, _ = _client_with_capabilities(
        [_command("ENGINE_START", is_available=False, reasons=["STARTER_BATTERY_CRITICAL"], reason_details=["SoC 8%"])]
    )
    reasons, details = _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START")
    assert reasons == ["STARTER_BATTERY_CRITICAL"]
    assert details == ["SoC 8%"]


def test_reasons_none_when_the_car_reports_none() -> None:
    """A command without reasons and reasonDetails yields (None, None)."""
    client, _ = _client_with_capabilities([_command("ENGINE_START")])
    reasons, details = _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START")
    assert reasons is None
    assert details is None


def test_reasons_none_for_an_unlisted_command() -> None:
    """A command the car does not list yields (None, None)."""
    client, _ = _client_with_capabilities([_command("DOORS_LOCK")])
    reasons, details = _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START")
    assert reasons is None
    assert details is None


def test_reasons_none_without_capabilities() -> None:
    """A car without capabilities (check off, or nothing fetched yet) yields (None, None)."""
    client, _ = _client_with_capabilities([])
    client.cars[SYNTH_VIN].capabilities = {}
    reasons, details = _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START")
    assert reasons is None
    assert details is None


def test_reasons_none_for_a_missing_car() -> None:
    """A None car yields (None, None) instead of raising."""
    reasons, details = _get_command_reasons(None, "ENGINE_START")
    assert reasons is None
    assert details is None


def test_reasons_none_for_a_capabilities_object() -> None:
    """Capabilities that are not a dict yield (None, None) instead of raising."""
    car = Car(SYNTH_VIN)
    car.capabilities = ["not", "a", "dict"]  # type: ignore[assignment]
    reasons, details = _get_command_reasons(car, "ENGINE_START")
    assert reasons is None
    assert details is None


def test_reasons_skip_non_dict_entries() -> None:
    """Non-dict entries in the commands list are skipped, not crash the lookup."""
    client, _ = _client_with_capabilities([])
    client.cars[SYNTH_VIN].capabilities = {"commands": ["garbage", _command("ENGINE_START", reasons=["IGNITION_ON"])]}
    reasons, details = _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START")
    assert reasons == ["IGNITION_ON"]


# ---- the raised ServiceValidationError ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "command_name", "action_text"),
    [
        ("engine_start", "ENGINE_START", "start the engine"),
        ("engine_stop", "ENGINE_STOP", "stop the engine"),
        ("preheat_start", "ZEV_PRECONDITIONING_START", "start PreCond"),
        ("preconditioning_configure_seats", "ZEV_PRECONDITION_CONFIGURE_SEATS", "configure the seats for PreCond"),
        ("windows_ventilate", "WINDOWS_VENTILATE", "ventilate the windows"),
        ("windows_move", "variableOpenableWindow", "move the windows"),
    ],
)
def test_unavailable_command_raises_with_the_car_reasons(method, command_name, action_text) -> None:
    """Each guarded command raises ServiceValidationError with the car's reasons and details."""
    client, sent = _client_with_capabilities(
        [
            _command(
                command_name,
                is_available=False,
                reasons=["DOORS_OPEN"],
                reason_details=["Left front door is open"],
            )
        ]
    )
    call = getattr(client, method)
    kwargs: dict[str, Any] = (
        {"front_left": True}
        if method == "preconditioning_configure_seats"
        else {"front_left": 50, "front_right": 50, "rear_left": 50, "rear_right": 50}
        if method == "windows_move"
        else {}
    )
    with pytest.raises(ServiceValidationError) as err:
        asyncio.run(call(SYNTH_VIN, **kwargs))
    assert action_text in str(err.value)
    assert "DOORS_OPEN" in str(err.value)
    assert "Left front door is open" in str(err.value)
    assert sent == []


def test_unavailable_command_raises_without_reasons() -> None:
    """Without reasons the error still names the command, without a reasons part."""
    client, sent = _client_with_capabilities([_command("ENGINE_START", is_available=False)])
    with pytest.raises(ServiceValidationError) as err:
        asyncio.run(client.engine_start(SYNTH_VIN))
    assert "start the engine" in str(err.value)
    assert "reasons" not in str(err.value)
    assert sent == []


def test_available_command_is_sent() -> None:
    """An available command goes out as before, no error raised."""
    client, sent = _client_with_capabilities([_command("ENGINE_START", is_available=True)])
    asyncio.run(client.engine_start(SYNTH_VIN))
    assert len(sent) == 1
    assert sent[0].commandRequest.WhichOneof("command") == "engine_start"


def test_new_reason_codes_reach_the_message() -> None:
    """The reason codes added with #498 come through in the error message."""
    for reason in (
        "FLIP_WINDOW_OPEN",
        "PET_MODE_NOT_INACTIVE",
        "DOORS_OPEN",
        "DOORS_UNLOCKED",
        "ENGINE_HOOD_OPEN",
        "AUX_HEAT_FUEL_RESERVE",
        "AUX_HEAT_LOW_VOLTAGE",
        "AUX_HEAT_NO_HEATING_BUDGET",
    ):
        client, _ = _client_with_capabilities([_command("ENGINE_START", is_available=False, reasons=[reason])])
        with pytest.raises(ServiceValidationError) as err:
            asyncio.run(client.engine_start(SYNTH_VIN))
        assert reason in str(err.value)
