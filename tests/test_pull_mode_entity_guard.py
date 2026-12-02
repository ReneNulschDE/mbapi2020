"""Buttons, switches, locks and covers refuse commands while a car is in pull mode.

In pull mode the car is served over REST and the websocket delivers nothing,
so a command would be sent into the void. The services refuse it already;
the entities called the client directly and skipped that check.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.mbapi2020.button import MercedesMEButton
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.cover import MercedesMeCover
from custom_components.mbapi2020.lock import MercedesMELock
from custom_components.mbapi2020.number import MercedesMeNumber
from custom_components.mbapi2020.switch import MercedesMeSwitch
from homeassistant.exceptions import ServiceValidationError

from .fixtures.build import SYNTH_VIN


class _Client:
    """Fail the test if any command reaches the client."""

    pin = "1234"

    def __getattr__(self, name: str) -> Any:
        async def _command(*args, **kwargs) -> None:
            pytest.fail(f"{name} was sent in pull mode")

        return _command


class _Coordinator:
    client = _Client()


def _entity(cls: type, mode: str = "pull") -> Any:
    entity = cls.__new__(cls)  # bypass __init__: no hass, no coordinator setup
    car = Car(SYNTH_VIN)
    car.data_collection_mode = mode
    entity._car = car
    entity._vin = SYNTH_VIN
    entity._coordinator = _Coordinator()
    return entity


@pytest.mark.parametrize(
    ("cls", "method", "kwargs"),
    [
        (MercedesMEButton, "async_press", {}),
        (MercedesMeSwitch, "async_turn_on", {}),
        (MercedesMeSwitch, "async_turn_off", {}),
        (MercedesMELock, "async_lock", {}),
        (MercedesMELock, "async_unlock", {}),
        (MercedesMeCover, "async_open_cover", {}),
        (MercedesMeCover, "async_close_cover", {}),
        (MercedesMeCover, "async_set_cover_position", {"position": 50}),
        (MercedesMeNumber, "async_set_native_value", {"value": 80.0}),
    ],
)
def test_command_is_refused_in_pull_mode(cls: type, method: str, kwargs: dict[str, Any]) -> None:
    """Every command entry point raises before it reaches the client."""
    entity = _entity(cls)
    with pytest.raises(ServiceValidationError, match="pull mode"):
        asyncio.run(getattr(entity, method)(**kwargs))


def test_push_mode_passes_the_guard() -> None:
    """In push mode the guard lets the command through."""
    _entity(MercedesMEButton, mode="push")._assert_push_mode()
