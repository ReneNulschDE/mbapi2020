"""A failed switch or cover command reaches the caller and leaves no optimistic state behind."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.cover import WINDOW_COVER_DESCRIPTIONS, MercedesMeCover
from custom_components.mbapi2020.switch import SWITCH_DESCRIPTIONS, MercedesMeSwitch
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import SYNTH_VIN


def make_coordinator(**commands: AsyncMock) -> SimpleNamespace:
    """Return a coordinator stub with one car and the given client commands."""
    car = Car(SYNTH_VIN)
    car.licenseplate = "TEST"
    car.features = {}
    return SimpleNamespace(
        hass=None,
        config_entry=SimpleNamespace(options={}),
        client=SimpleNamespace(cars={SYNTH_VIN: car}, pin="1234", **commands),
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ServiceValidationError("not supported"), ServiceValidationError),
        (HomeAssistantError("offline"), HomeAssistantError),
        (RuntimeError("boom"), HomeAssistantError),
    ],
)
@pytest.mark.parametrize("action", ["turn_on", "turn_off"])
def test_switch_raises_and_resets(action: str, error: Exception, expected: type[Exception]) -> None:
    """The original Home Assistant errors stay as they are, others are wrapped."""
    description = next(d for d in SWITCH_DESCRIPTIONS if d.key == "auxheat")
    command = AsyncMock(side_effect=error)
    switch = MercedesMeSwitch(description, SYNTH_VIN, make_coordinator(auxheat_start=command, auxheat_stop=command))
    switch.async_write_ha_state = MagicMock()

    with pytest.raises(expected, match=str(error)):
        asyncio.run(getattr(switch, f"async_{action}")())

    assert switch.assumed_state is False
    switch.async_write_ha_state.assert_called_once()


def test_cover_without_the_capability_raises() -> None:
    """A window that can't be moved is an error, not a silent no-op."""
    description = next(d for d in WINDOW_COVER_DESCRIPTIONS if d.key == "window_front_left")
    windows_move = AsyncMock()
    cover = MercedesMeCover(description, SYNTH_VIN, make_coordinator(windows_move=windows_move))

    with pytest.raises(ServiceValidationError, match="not available for this car"):
        asyncio.run(cover.async_set_cover_position(position=50))

    windows_move.assert_not_awaited()
