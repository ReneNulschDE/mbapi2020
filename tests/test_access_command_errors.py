"""Commands that open, lock or start the car raise when they can't be sent.

A log line alone looks like a success in the UI and lets an automation go on.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.helper import LogHelper as loghelper
from custom_components.mbapi2020.lock import MercedesMELock
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import SYNTH_VIN, make_client

MOVE_ARGS = {"front_left": 0, "front_right": 0, "rear_left": 0, "rear_right": 0}

# command, capability, extra arguments
PIN_COMMANDS = [
    ("doors_unlock", "DOORS_UNLOCK", {}),
    ("doors_unlock_with_pin", "DOORS_UNLOCK", {}),
    ("charge_coupler_stop", "CHARGE_COUPLER_STOP", {}),
    ("engine_start", "ENGINE_START", {}),
    ("sunroof_open", "SUNROOF_OPEN", {}),
    ("sunroof_tilt", "SUNROOF_LIFT", {}),
    ("windows_open", "WINDOWS_OPEN", {}),
    ("windows_ventilate", "WINDOWS_VENTILATE", {}),
    ("windows_move", "variableOpenableWindow", MOVE_ARGS),
]
PLAIN_COMMANDS = [
    ("doors_lock", "DOORS_LOCK", {}),
    ("engine_stop", "ENGINE_STOP", {}),
    ("sunroof_close", "SUNROOF_CLOSE", {}),
    ("windows_close", "WINDOWS_CLOSE", {}),
]


def make_car_client(features: dict[str, bool]):
    """Return an offline client with one car and a recorded command channel."""
    client = make_client()
    car = Car(SYNTH_VIN)
    car.features = features
    client.cars[SYNTH_VIN] = car
    client.execute_car_command = AsyncMock()
    return client


@pytest.mark.parametrize(("command", "capability", "kwargs"), PIN_COMMANDS + PLAIN_COMMANDS)
def test_missing_capability_raises(command: str, capability: str, kwargs: dict) -> None:
    """A command the car does not support is refused with a message naming the car."""
    client = make_car_client({capability: False})
    if (command, capability, kwargs) in PIN_COMMANDS:
        kwargs = {**kwargs, "pin": "1234"}

    with pytest.raises(ServiceValidationError, match=f"does not accept the command {capability}") as raised:
        asyncio.run(getattr(client, command)(SYNTH_VIN, **kwargs))

    assert SYNTH_VIN not in str(raised.value)
    assert loghelper.Mask_VIN(SYNTH_VIN) in str(raised.value)
    client.execute_car_command.assert_not_awaited()


@pytest.mark.parametrize(("command", "capability", "kwargs"), PIN_COMMANDS)
def test_missing_pin_raises(command: str, capability: str, kwargs: dict) -> None:
    """Without a PIN in the call and in the options the command is refused."""
    client = make_car_client({capability: True})

    with pytest.raises(ServiceValidationError, match="Security PIN is required"):
        asyncio.run(getattr(client, command)(SYNTH_VIN, **kwargs, pin=""))

    client.execute_car_command.assert_not_awaited()


@pytest.mark.parametrize(("command", "capability", "kwargs"), PIN_COMMANDS + PLAIN_COMMANDS)
def test_supported_command_is_sent(command: str, capability: str, kwargs: dict) -> None:
    """The accepted commands still go out once."""
    client = make_car_client({capability: True})
    if (command, capability, kwargs) in PIN_COMMANDS:
        kwargs = {**kwargs, "pin": "1234"}

    asyncio.run(getattr(client, command)(SYNTH_VIN, **kwargs))

    client.execute_car_command.assert_awaited_once()


def make_lock(options: dict | None = None) -> MercedesMELock:
    """Return a lock entity on a stubbed client, the car being locked."""
    lock = MercedesMELock.__new__(MercedesMELock)
    lock._vin = SYNTH_VIN  # noqa: SLF001
    lock._assert_push_mode = MagicMock()  # noqa: SLF001
    lock._feature_name = lock._object_name = lock._attrib_name = None  # noqa: SLF001
    lock._get_car_value = MagicMock(return_value="2")  # noqa: SLF001
    client = SimpleNamespace(
        config_entry=SimpleNamespace(options=options or {}),
        doors_lock=AsyncMock(),
        doors_unlock_with_pin=AsyncMock(),
    )
    lock._coordinator = SimpleNamespace(client=client)  # noqa: SLF001
    return lock


@pytest.mark.parametrize("kwargs", [{}, {"code": None}, {"code": " "}])
def test_unlock_without_code_raises(kwargs: dict) -> None:
    """Unlocking without any PIN is an error, not a silent no-op."""
    lock = make_lock()

    with pytest.raises(ServiceValidationError, match="Security PIN is required"):
        asyncio.run(lock.async_unlock(**kwargs))

    lock._coordinator.client.doors_unlock_with_pin.assert_not_awaited()  # noqa: SLF001


@pytest.mark.parametrize(("options", "expected"), [({}, "1234"), ({"pin": "9999"}, "9999")])
def test_unlock_prefers_the_stored_pin(options: dict, expected: str) -> None:
    """The PIN of the options wins over the code, as before."""
    lock = make_lock(options)

    with patch("custom_components.mbapi2020.lock.asyncio.sleep", AsyncMock()):
        asyncio.run(lock.async_unlock(code="1234"))

    lock._coordinator.client.doors_unlock_with_pin.assert_awaited_once_with(SYNTH_VIN, expected)  # noqa: SLF001


@pytest.mark.parametrize("action", ["lock", "unlock"])
def test_failed_command_does_not_leave_the_lock_in_transition(action: str) -> None:
    """The error reaches the caller and the entity does not stay in locking/unlocking."""
    lock = make_lock({"pin": "1234"})
    client = lock._coordinator.client  # noqa: SLF001
    client.doors_lock.side_effect = client.doors_unlock_with_pin.side_effect = HomeAssistantError("offline")

    with pytest.raises(HomeAssistantError, match="offline"):
        asyncio.run(getattr(lock, f"async_{action}")())

    assert not lock.is_locking
    assert not lock.is_unlocking
