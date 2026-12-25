"""Sensors found after the setup belong to the config entry of their own account.

async_get_platforms returns the platforms of every config entry of the
integration, so with two accounts the right one has to be picked.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.mbapi2020.coordinator import MBAPI2020DataUpdateCoordinator

from .conftest import SYNTH_VIN


def make_platform(config_entry: SimpleNamespace, domain: str) -> SimpleNamespace:
    """Return a platform stub that can be told apart by its add function."""
    return SimpleNamespace(domain=domain, config_entry=config_entry, async_add_entities=AsyncMock())


@pytest.mark.parametrize("own_index", [0, 1])
def test_late_sensors_go_to_their_own_config_entry(own_index: int) -> None:
    """The order in which the accounts were set up must not matter."""
    entries = [SimpleNamespace(entry_id="first"), SimpleNamespace(entry_id="second")]
    platforms = [make_platform(entry, domain) for entry in entries for domain in ("sensor", "binary_sensor")]
    own_sensor, own_binary_sensor = (p for p in platforms if p.config_entry is entries[own_index])

    coordinator = object.__new__(MBAPI2020DataUpdateCoordinator)
    coordinator.hass = SimpleNamespace()
    coordinator.config_entry = entries[own_index]
    coordinator.client = SimpleNamespace(cars={SYNTH_VIN: SimpleNamespace()})
    coordinator.entry_setup_complete = True

    with (
        patch("custom_components.mbapi2020.coordinator.async_get_platforms", return_value=platforms),
        patch(
            "custom_components.mbapi2020.sensor.create_missing_sensors_for_car", AsyncMock(return_value=0)
        ) as sensors,
        patch(
            "custom_components.mbapi2020.binary_sensor.create_missing_binary_sensors_for_car",
            AsyncMock(return_value=0),
        ) as binary_sensors,
    ):
        asyncio.run(coordinator.check_missing_sensors_for_vin(SYNTH_VIN))

    assert sensors.await_args.args[2] is own_sensor.async_add_entities
    assert binary_sensors.await_args.args[2] is own_binary_sensor.async_add_entities
