"""Entity creation after the initial car data load (issue #523).

The entry setup has to forward the platforms itself once the data is in,
instead of waiting for a background task to finish the forwarding.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.mbapi2020.coordinator import MBAPI2020DataUpdateCoordinator


def make_coordinator() -> MBAPI2020DataUpdateCoordinator:
    """Return a coordinator with only the attributes the setup path reads."""
    coordinator = object.__new__(MBAPI2020DataUpdateCoordinator)
    coordinator.hass = SimpleNamespace(config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()))
    coordinator.config_entry = object()
    coordinator.client = SimpleNamespace(_dataload_complete_fired=False)
    coordinator.entry_setup_complete = False
    coordinator.setup_in_progress = True
    coordinator._entry_setup_lock = asyncio.Lock()  # noqa: SLF001
    coordinator.dataload_complete = asyncio.Event()
    return coordinator


def test_dataload_during_setup_only_signals() -> None:
    """While the entry setup runs, the data load sets the event and forwards nothing."""

    async def run() -> MBAPI2020DataUpdateCoordinator:
        coordinator = make_coordinator()
        await coordinator.on_dataload_complete()
        return coordinator

    coordinator = asyncio.run(run())

    assert coordinator.dataload_complete.is_set()
    assert coordinator.client._dataload_complete_fired is True  # noqa: SLF001
    assert coordinator.entry_setup_complete is False
    coordinator.hass.config_entries.async_forward_entry_setups.assert_not_awaited()


def test_setup_forwards_once_even_with_a_late_fallback() -> None:
    """The setup forwards the platforms; a fallback call afterwards does not forward again."""

    async def run() -> MBAPI2020DataUpdateCoordinator:
        coordinator = make_coordinator()
        await coordinator.on_dataload_complete()
        coordinator.setup_in_progress = False
        await asyncio.gather(coordinator.async_forward_platforms(), coordinator.on_dataload_complete())
        return coordinator

    coordinator = asyncio.run(run())

    assert coordinator.entry_setup_complete is True
    coordinator.hass.config_entries.async_forward_entry_setups.assert_awaited_once()


def test_dataload_after_setup_forwards() -> None:
    """A data load after a setup timeout creates the entities itself."""

    async def run() -> MBAPI2020DataUpdateCoordinator:
        coordinator = make_coordinator()
        coordinator.setup_in_progress = False
        await coordinator.on_dataload_complete()
        return coordinator

    coordinator = asyncio.run(run())

    assert coordinator.entry_setup_complete is True
    coordinator.hass.config_entries.async_forward_entry_setups.assert_awaited_once()
