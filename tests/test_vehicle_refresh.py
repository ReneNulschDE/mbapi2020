"""Unit tests for on-demand vehicle status refresh (#497)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import REFRESH_VEHICLE_STATUS_COOLDOWN, REFRESH_VEHICLE_STATUS_TIMEOUT
from custom_components.mbapi2020.vehicle_refresh import (
    REFRESH_STATE_ACKED,
    REFRESH_STATE_FAILURE,
    REFRESH_STATE_SUCCESS,
    VehicleStatusRefresh,
    refresh_eligible,
    refresh_state_name,
)
from homeassistant.exceptions import ServiceValidationError


class _Clock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_refresh_eligible_requires_builtin_connectivity() -> None:
    """Only BUILTIN connectivity cars are eligible."""
    assert refresh_eligible({"vehicleConnectivity": "BUILTIN"}) is True
    assert refresh_eligible({"vehicleConnectivity": "EXTERNAL"}) is False
    assert refresh_eligible({}) is False
    assert refresh_eligible(None) is False


def test_refresh_state_name_formats_known_and_unknown_values() -> None:
    """Known and unknown state numbers format cleanly."""
    assert refresh_state_name(REFRESH_STATE_ACKED) == "ACKED"
    assert refresh_state_name(REFRESH_STATE_SUCCESS) == "SUCCESS"
    assert refresh_state_name(REFRESH_STATE_FAILURE) == "FAILURE"
    assert refresh_state_name(99) == "UNKNOWN(99)"


def test_single_in_flight_timeout_and_cooldown() -> None:
    """Enforce single in-flight refresh, VIN matching, and cooldown."""
    clock = _Clock()
    tracker = VehicleStatusRefresh(clock=clock)

    tracker.check()
    tracker.start("VIN-1")
    assert tracker.pending_vin() == "VIN-1"

    # A second request while in flight is rejected.
    with pytest.raises(ServiceValidationError, match="already running"):
        tracker.check()

    # Data for another VIN leaves the request open.
    clock.now += 2.0
    assert tracker.data_received("VIN-2") is None
    assert tracker.pending_vin() == "VIN-1"

    # Data for the requested VIN finishes it and returns elapsed seconds.
    assert tracker.data_received("VIN-1") == pytest.approx(2.0)
    assert tracker.pending_vin() is None

    # Cooldown still blocks an immediate follow-up.
    with pytest.raises(ServiceValidationError, match="refreshed"):
        tracker.check()

    clock.now += REFRESH_VEHICLE_STATUS_COOLDOWN
    tracker.check()


def test_timeout_clears_pending_vin_and_abort_clears_cooldown() -> None:
    """Timeout drops pending VIN and abort clears cooldown."""
    clock = _Clock()
    tracker = VehicleStatusRefresh(clock=clock)

    tracker.start("VIN-1")
    clock.now += REFRESH_VEHICLE_STATUS_TIMEOUT
    assert tracker.pending_vin() is None
    assert tracker.finish() is None

    tracker.start("VIN-1")
    tracker.abort()
    assert tracker.pending_vin() is None
    tracker.check()


def test_client_refresh_vehicle_status_validates_and_sends() -> None:
    """Client validates VIN and eligibility before sending."""
    async def run() -> None:
        client = Client.__new__(Client)
        client._vehicle_refresh = VehicleStatusRefresh(clock=_Clock())
        client.cars = {"VIN-OK": SimpleNamespace(masterdata={"vehicleConnectivity": "BUILTIN"})}
        client.websocket = SimpleNamespace(call=AsyncMock())

        with pytest.raises(ServiceValidationError, match="Unknown vehicle"):
            await client.refresh_vehicle_status("VIN-MISSING")

        client.cars["VIN-NO"] = SimpleNamespace(masterdata={"vehicleConnectivity": "NONE"})
        with pytest.raises(ServiceValidationError, match="BUILTIN"):
            await client.refresh_vehicle_status("VIN-NO")

        await client.refresh_vehicle_status("VIN-OK")
        client.websocket.call.assert_awaited_once()
        assert client._vehicle_refresh.pending_vin() == "VIN-OK"

    asyncio.run(run())


def test_client_refresh_vehicle_status_aborts_on_send_failure() -> None:
    """Client clears pending state and cooldown if websocket send fails."""
    async def run() -> None:
        client = Client.__new__(Client)
        client._vehicle_refresh = VehicleStatusRefresh(clock=_Clock())
        client.cars = {"VIN-OK": SimpleNamespace(masterdata={"vehicleConnectivity": "BUILTIN"})}
        client.websocket = SimpleNamespace(call=AsyncMock(side_effect=RuntimeError("boom")))

        with pytest.raises(RuntimeError, match="boom"):
            await client.refresh_vehicle_status("VIN-OK")

        assert client._vehicle_refresh.pending_vin() is None
        client._vehicle_refresh.check()

    asyncio.run(run())
