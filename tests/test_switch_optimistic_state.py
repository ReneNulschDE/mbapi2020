"""Offline tests for optimistic switch state confirmation and entity timer cleanup."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.car import Car, CarAttribute, Precond, Windows
from custom_components.mbapi2020.cover import WINDOW_COVER_DESCRIPTIONS, MercedesMeCover
from custom_components.mbapi2020.switch import SWITCH_DESCRIPTIONS, MercedesMeSwitch

from .conftest import SYNTH_VIN


def _make_coordinator(car: Car, **commands: AsyncMock) -> SimpleNamespace:
    """Return a coordinator stub with one car and the given client commands."""
    return SimpleNamespace(
        hass=None,
        config_entry=SimpleNamespace(entry_id="test_entry", options={}),
        client=SimpleNamespace(cars={car.finorvin: car}, pin="1234", **commands),
        last_update_success=True,
    )


def _attach_test_hooks(entity: MercedesMeSwitch | MercedesMeCover) -> tuple[MagicMock, list[object]]:
    """Stub hass write and timer hooks so unit tests run without a full HA core loop."""
    entity.async_write_ha_state = MagicMock()
    cancel = MagicMock()
    scheduled: list[object] = []

    def _schedule(callback):
        entity._cancel_confirmation()
        scheduled.append(callback)
        entity._confirmation_handle = cancel

    entity._schedule_confirmation = _schedule  # type: ignore[method-assign]
    return cancel, scheduled


def _make_precond_car(*, active: bool) -> Car:
    """Return a synthetic car with preconditioning status initialized."""
    car = Car(SYNTH_VIN)
    car.licenseplate = "TEST-EV"
    car.precond = Precond()
    car.precond.precondStatus = CarAttribute(active, "VALID", 100)
    car.features = {"ZEV_PRECONDITIONING_START": True, "ZEV_PRECONDITIONING_STOP": True}
    return car


def test_switch_optimistic_turn_on_and_immediate_confirmation() -> None:
    """Turning on publishes the optimistic state immediately and keeps it when confirmed."""
    car = _make_precond_car(active=False)
    start = AsyncMock()
    stop = AsyncMock()
    description = next(d for d in SWITCH_DESCRIPTIONS if d.key == "precond")
    switch = MercedesMeSwitch(
        description,
        car.finorvin,
        _make_coordinator(car, preheat_start_universal=start, preheat_stop_universal=stop),
    )
    cancel, scheduled = _attach_test_hooks(switch)
    switch._mercedes_me_update()

    assert switch.is_on is False
    assert switch.assumed_state is False

    switch.async_write_ha_state.reset_mock()
    asyncio.run(switch.async_turn_on())
    start.assert_awaited_once_with(SYNTH_VIN)
    assert switch.is_on is True
    assert switch.assumed_state is True
    assert len(scheduled) == 1
    switch.async_write_ha_state.assert_called_once()

    # Immediate confirmation without any intermediate stale push updates _attr_is_on and clears assumed_state
    car.precond.precondStatus = CarAttribute(True, "VALID", 200)
    switch._mercedes_me_update()
    assert switch.is_on is True
    assert switch.assumed_state is False
    cancel.assert_called_once()


def test_switch_stale_push_keeps_optimistic_state_until_confirmed() -> None:
    """Stale telemetry during confirmation does not clobber the optimistic switch state."""
    car = _make_precond_car(active=True)
    start = AsyncMock()
    stop = AsyncMock()
    description = next(d for d in SWITCH_DESCRIPTIONS if d.key == "precond")
    switch = MercedesMeSwitch(
        description,
        car.finorvin,
        _make_coordinator(car, preheat_start_universal=start, preheat_stop_universal=stop),
    )
    cancel, _ = _attach_test_hooks(switch)
    switch._mercedes_me_update()
    assert switch.is_on is True

    asyncio.run(switch.async_turn_off())
    stop.assert_awaited_once_with(SYNTH_VIN)
    assert switch.is_on is False
    assert switch.assumed_state is True

    # Stale update still reporting True must keep optimistic False
    switch._mercedes_me_update()
    assert switch.is_on is False
    assert switch.assumed_state is True
    cancel.assert_not_called()

    # Matching False confirmation clears optimistic state
    car.precond.precondStatus = CarAttribute(False, "VALID", 200)
    switch._mercedes_me_update()
    assert switch.is_on is False
    assert switch.assumed_state is False
    cancel.assert_called_once()


def test_switch_confirmation_timeout_reads_actual_vehicle_state() -> None:
    """Expiring the confirmation timer restores the actual state reported by the car."""
    car = _make_precond_car(active=True)
    start = AsyncMock()
    stop = AsyncMock()
    description = next(d for d in SWITCH_DESCRIPTIONS if d.key == "precond")
    switch = MercedesMeSwitch(
        description,
        car.finorvin,
        _make_coordinator(car, preheat_start_universal=start, preheat_stop_universal=stop),
    )
    _, scheduled = _attach_test_hooks(switch)
    switch._mercedes_me_update()

    # Re-sending turn_on while already True and timing out must keep True from telemetry, not invert it
    asyncio.run(switch.async_turn_on())
    assert switch.is_on is True
    assert switch.assumed_state is True

    asyncio.run(scheduled[0](None))
    assert switch.is_on is True
    assert switch.assumed_state is False


def test_entity_removal_cancels_pending_confirmation_for_switch_and_cover() -> None:
    """Removing a switch or cover entity cancels any pending optimistic confirmation timer."""
    car = _make_precond_car(active=False)
    car.windows = Windows()
    car.windows.windowStatusOverall = CarAttribute(2, "VALID", 100)
    car.features["WINDOWS_CLOSE"] = True

    coord = _make_coordinator(
        car,
        preheat_start_universal=AsyncMock(),
        preheat_stop_universal=AsyncMock(),
        windows_close=AsyncMock(),
    )

    switch_desc = next(d for d in SWITCH_DESCRIPTIONS if d.key == "precond")
    switch = MercedesMeSwitch(switch_desc, car.finorvin, coord)
    switch_cancel, _ = _attach_test_hooks(switch)
    asyncio.run(switch.async_turn_on())
    asyncio.run(switch.async_will_remove_from_hass())
    switch_cancel.assert_called_once()

    cover_desc = next(d for d in WINDOW_COVER_DESCRIPTIONS if d.key == "windows")
    cover = MercedesMeCover(cover_desc, car.finorvin, coord)
    cover_cancel, _ = _attach_test_hooks(cover)
    asyncio.run(cover.async_close_cover())
    asyncio.run(cover.async_will_remove_from_hass())
    cover_cancel.assert_called_once()


def test_switch_cancelled_second_command_resets_optimistic_state() -> None:
    """Cancelling a second command after it cancelled the first timer resets the optimistic state."""
    car = _make_precond_car(active=False)
    description = next(d for d in SWITCH_DESCRIPTIONS if d.key == "precond")

    async def _wait_for_connection(_vin: str) -> None:
        await asyncio.Event().wait()

    async def _run() -> None:
        start = AsyncMock()
        switch = MercedesMeSwitch(
            description,
            car.finorvin,
            _make_coordinator(car, preheat_start_universal=start, preheat_stop_universal=AsyncMock()),
        )
        cancel, scheduled = _attach_test_hooks(switch)
        switch._mercedes_me_update()
        assert switch.is_on is False

        # First turn_on succeeds without vehicle confirmation yet
        await switch.async_turn_on()
        assert switch.is_on is True
        assert switch.assumed_state is True
        assert len(scheduled) == 1

        # Second turn_on starts (cancelling first timer) and is cancelled while awaiting connection
        start.side_effect = _wait_for_connection
        second = asyncio.create_task(switch.async_turn_on())
        await asyncio.sleep(0)
        cancel.assert_called_once()

        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second

        # The cancelled command must restore actual car state (False) and clear assumed_state
        assert switch.is_on is False
        assert switch.assumed_state is False

    asyncio.run(_run())
