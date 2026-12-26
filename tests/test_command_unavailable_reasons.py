"""Tests for the command unavailable reasons feature (issue #498).

The offline client from conftest gets a car whose capabilities dict lists a
command with isAvailable and reasons, as the REST capabilities list reports
them. Each test calls the real command method and asserts the
ServiceValidationError carries the masked VIN, command name, and car's reasons
- or uses the no-reasons translation key when the car reports none.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client, _get_command_reasons
from custom_components.mbapi2020.helper import LogHelper as loghelper
from custom_components.mbapi2020.proto import client_pb2
from homeassistant.exceptions import ServiceValidationError

from .conftest import make_client
from .fixtures.build import SYNTH_VIN


def _command(
    name: str,
    *,
    is_available: bool = True,
    reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Build a single command dict for capabilities."""
    cmd: dict[str, Any] = {
        "commandName": name,
        "isAvailable": is_available,
    }
    if reasons is not None:
        cmd["reasons"] = reasons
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


def test_reasons_of_a_command_with_reasons() -> None:
    """The reasons of the listed command come back."""
    client, _ = _client_with_capabilities(
        [_command("ENGINE_START", is_available=False, reasons=["STARTER_BATTERY_CRITICAL"])]
    )
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") == ["STARTER_BATTERY_CRITICAL"]


def test_reasons_none_when_the_car_reports_none() -> None:
    """A command without reasons yields None."""
    client, _ = _client_with_capabilities([_command("ENGINE_START")])
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") is None


def test_reasons_none_when_reasons_list_is_empty() -> None:
    """A command with an empty reasons list yields None."""
    client, _ = _client_with_capabilities([_command("ENGINE_START", reasons=[])])
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") is None


def test_reasons_none_for_an_unlisted_command() -> None:
    """A command the car does not list yields None."""
    client, _ = _client_with_capabilities([_command("DOORS_LOCK")])
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") is None


def test_reasons_none_without_capabilities() -> None:
    """A car without capabilities (check off, or nothing fetched yet) yields None."""
    client, _ = _client_with_capabilities([])
    client.cars[SYNTH_VIN].capabilities = {}
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") is None


def test_reasons_none_for_a_missing_car() -> None:
    """A None car yields None instead of raising."""
    assert _get_command_reasons(None, "ENGINE_START") is None


def test_reasons_none_for_a_capabilities_object() -> None:
    """Capabilities that are not a dict yield None instead of raising."""
    car = Car(SYNTH_VIN)
    car.capabilities = ["not", "a", "dict"]  # type: ignore[assignment]
    assert _get_command_reasons(car, "ENGINE_START") is None


def test_reasons_skip_non_dict_entries() -> None:
    """Non-dict entries in the commands list are skipped, not crash the lookup."""
    client, _ = _client_with_capabilities([])
    client.cars[SYNTH_VIN].capabilities = {"commands": ["garbage", _command("ENGINE_START", reasons=["IGNITION_ON"])]}
    assert _get_command_reasons(client.cars[SYNTH_VIN], "ENGINE_START") == ["IGNITION_ON"]


# ---- the raised ServiceValidationError ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "command_name"),
    [
        ("engine_start", "ENGINE_START"),
        ("engine_stop", "ENGINE_STOP"),
        ("preheat_start", "ZEV_PRECONDITIONING_START"),
        ("preconditioning_configure_seats", "ZEV_PRECONDITION_CONFIGURE_SEATS"),
        ("windows_ventilate", "WINDOWS_VENTILATE"),
        ("windows_move", "variableOpenableWindow"),
    ],
)
def test_unavailable_command_raises_with_the_car_reasons(method: str, command_name: str) -> None:
    """Each guarded command raises ServiceValidationError with masked VIN, command name, and reasons."""
    client, sent = _client_with_capabilities([_command(command_name, is_available=False, reasons=["DOORS_OPEN"])])
    call = getattr(client, method)
    kwargs: dict[str, Any] = (
        {"front_left": True}
        if method == "preconditioning_configure_seats"
        else {"front_left": 50, "front_right": 50, "rear_left": 50, "rear_right": 50}
        if method == "windows_move"
        else {}
    )
    masked_vin = loghelper.Mask_VIN(SYNTH_VIN)
    with pytest.raises(ServiceValidationError) as err:
        asyncio.run(call(SYNTH_VIN, **kwargs))
    assert masked_vin in str(err.value)
    assert SYNTH_VIN not in str(err.value)
    assert command_name in str(err.value)
    assert "DOORS_OPEN" in str(err.value)
    assert err.value.translation_key == "command_not_available"
    assert err.value.translation_placeholders == {
        "vin": masked_vin,
        "command": command_name,
        "reasons": "DOORS_OPEN",
    }
    assert sent == []


def test_unavailable_command_raises_without_reasons() -> None:
    """Without reasons the error uses command_not_available_no_reasons and omits reasons."""
    client, sent = _client_with_capabilities([_command("ENGINE_START", is_available=False)])
    masked_vin = loghelper.Mask_VIN(SYNTH_VIN)
    with pytest.raises(ServiceValidationError) as err:
        asyncio.run(client.engine_start(SYNTH_VIN))
    assert masked_vin in str(err.value)
    assert SYNTH_VIN not in str(err.value)
    assert "ENGINE_START" in str(err.value)
    assert "reasons" not in str(err.value).lower()
    assert err.value.translation_key == "command_not_available_no_reasons"
    assert err.value.translation_placeholders == {
        "vin": masked_vin,
        "command": "ENGINE_START",
    }
    assert sent == []


def test_battery_max_soc_configure_collects_reasons_from_all_checked_commands() -> None:
    """When all three max-SoC commands are unavailable, their deduplicated reasons are reported."""
    client, sent = _client_with_capabilities(
        [
            _command("BATTERY_MAX_SOC_CONFIGURE", is_available=False, reasons=["DOORS_OPEN"]),
            _command("CHARGING_CONFIGURE", is_available=False, reasons=["DOORS_OPEN", "IGNITION_ON"]),
            _command("CHARGE_PROGRAM_CONFIGURE", is_available=False, reasons=["VEHICLE_MOVING"]),
        ]
    )
    masked_vin = loghelper.Mask_VIN(SYNTH_VIN)
    with pytest.raises(ServiceValidationError) as err:
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 80))
    assert masked_vin in str(err.value)
    assert SYNTH_VIN not in str(err.value)
    assert err.value.translation_key == "command_not_available"
    assert err.value.translation_placeholders == {
        "vin": masked_vin,
        "command": "BATTERY_MAX_SOC_CONFIGURE, CHARGING_CONFIGURE, CHARGE_PROGRAM_CONFIGURE",
        "reasons": "DOORS_OPEN, IGNITION_ON, VEHICLE_MOVING",
    }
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
