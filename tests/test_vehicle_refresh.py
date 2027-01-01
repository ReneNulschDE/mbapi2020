"""Unit tests for on-demand vehicle status refresh (#497)."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020 import client as client_module
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import REFRESH_VEHICLE_STATUS_COOLDOWN, SERVICE_REFRESH_VEHICLE_STATUS_SCHEMA
from custom_components.mbapi2020.proto import client_pb2, vehicle_events_pb2
from custom_components.mbapi2020.services import refresh_all_accounts
from custom_components.mbapi2020.vehicle_refresh import (
    REFRESH_STATE_ACKED,
    REFRESH_STATE_FAILURE,
    REFRESH_STATE_SUCCESS,
    VehicleStatusRefresh,
    refresh_eligible,
    refresh_state_name,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_vehicle_status_updates, roundtrip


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


def test_only_one_request_and_cooldown() -> None:
    """A second request is refused while one is open and until the cooldown is over."""

    async def run() -> None:
        clock = _Clock()
        tracker = VehicleStatusRefresh(clock=clock)

        tracker.check()
        tracker.start("VIN-1")
        assert tracker.pending_vin() == "VIN-1"
        with pytest.raises(ServiceValidationError, match="already running"):
            tracker.check()

        clock.now += 2.0
        assert tracker.elapsed() == pytest.approx(2.0)
        tracker.finish()
        assert tracker.pending_vin() is None
        assert tracker.elapsed() is None
        with pytest.raises(ServiceValidationError, match="refreshed 2 seconds ago"):
            tracker.check()

        clock.now += REFRESH_VEHICLE_STATUS_COOLDOWN
        tracker.check()

    asyncio.run(run())


def test_only_a_final_state_ends_the_request() -> None:
    """ACKED keeps the request waiting, the first final state counts."""

    async def run() -> None:
        tracker = VehicleStatusRefresh(clock=_Clock())
        tracker.state_received(REFRESH_STATE_SUCCESS)  # no open request, must not raise

        result = tracker.start("VIN-1")
        tracker.state_received(REFRESH_STATE_ACKED)
        assert not result.done()
        tracker.state_received(REFRESH_STATE_FAILURE)
        tracker.state_received(REFRESH_STATE_SUCCESS)
        assert result.result() == REFRESH_STATE_FAILURE

    asyncio.run(run())


def _attribute(timestamp: str) -> SimpleNamespace:
    return SimpleNamespace(timestamp=timestamp)


def _refresh_client(monkeypatch: pytest.MonkeyPatch, *states: int, new_odometer: bool = False) -> Client:
    """Return a client whose backend answers a refresh with the given states."""
    monkeypatch.setattr(client_module, "REFRESH_VEHICLE_STATUS_TIMEOUT", 0.05)
    monkeypatch.setattr(client_module, "REFRESH_VEHICLE_STATUS_DATA_WAIT", 0)
    client = make_client()
    car = SimpleNamespace(
        masterdata={"vehicleConnectivity": "BUILTIN"},
        location=SimpleNamespace(positionLat=_attribute("1798700000")),
        odometer=SimpleNamespace(odo=_attribute("1798600000")),
        electric=None,
        data_collection_mode=SimpleNamespace(value="push"),
    )
    client.cars = {SYNTH_VIN: car}

    async def answer(message: bytes, car_command: bool = False) -> None:
        assert car_command
        assert client_pb2.ClientMessage.FromString(message).refresh_vehicle_status.fin_or_vin == SYNTH_VIN
        for number, state in enumerate(states, start=1):
            push = vehicle_events_pb2.PushMessage()
            push.refresh_vehicle_status_update.sequence_number = number
            push.refresh_vehicle_status_update.state = state
            ack = client.on_data(push)
            assert ack.acknowledge_refresh_vehicle_status_updates.sequence_number == number
        if new_odometer:
            car.odometer.odo = _attribute("1798700000")

    client.websocket = SimpleNamespace(call=AsyncMock(side_effect=answer), ws_connect_retry_counter=0)
    return client


def test_success_logs_which_values_are_newer(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The log shows the old and the new time of a value that has changed."""
    client = _refresh_client(monkeypatch, REFRESH_STATE_ACKED, REFRESH_STATE_SUCCESS, new_odometer=True)
    with caplog.at_level(logging.INFO):
        asyncio.run(client.refresh_vehicle_status(SYNTH_VIN))

    result = next(r.getMessage() for r in caplog.records if "refresh_vehicle_status result" in r.getMessage())
    assert "SUCCESS" in result
    assert "odometer 2026-12-30T03:06:40+00:00 -> 2026-12-31T06:53:20+00:00" in result
    assert "position 2026-12-31T06:53:20+00:00," in result
    assert "state of charge None" in result
    assert SYNTH_VIN not in caplog.text
    assert client._vehicle_refresh.pending_vin() is None


@pytest.mark.parametrize(
    ("states", "outcome"),
    [((REFRESH_STATE_ACKED, REFRESH_STATE_FAILURE), "FAILURE"), ((REFRESH_STATE_ACKED,), "TIMEOUT"), ((), "TIMEOUT")],
)
def test_failure_and_timeout_are_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, states: tuple[int, ...], outcome: str
) -> None:
    """Without a success the service fails, the result is logged and the cooldown stays."""
    client = _refresh_client(monkeypatch, *states)
    with caplog.at_level(logging.INFO), pytest.raises(HomeAssistantError, match=outcome):
        asyncio.run(client.refresh_vehicle_status(SYNTH_VIN))

    assert any("result" in r.getMessage() and outcome in r.getMessage() for r in caplog.records)
    assert client._vehicle_refresh.pending_vin() is None
    with pytest.raises(ServiceValidationError, match="refreshed"):
        client._vehicle_refresh.check()


def test_unknown_or_ineligible_car_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is sent for an unknown car or one without built-in connectivity."""
    client = _refresh_client(monkeypatch)
    with pytest.raises(ServiceValidationError, match="Unknown vehicle"):
        asyncio.run(client.refresh_vehicle_status("VIN-MISSING"))
    client.cars[SYNTH_VIN].masterdata = {"vehicleConnectivity": "NONE"}
    with pytest.raises(ServiceValidationError, match="BUILTIN"):
        asyncio.run(client.refresh_vehicle_status(SYNTH_VIN))
    client.websocket.call.assert_not_awaited()


def test_failed_send_holds_no_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that never reached the backend can be repeated at once."""
    client = _refresh_client(monkeypatch)
    client.websocket.call = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(client.refresh_vehicle_status(SYNTH_VIN))
    assert client._vehicle_refresh.pending_vin() is None
    client._vehicle_refresh.check()


def test_status_update_does_not_end_the_request(caplog: pytest.LogCaptureFixture) -> None:
    """The car also sends updates on its own, so one is only logged with its delay."""

    async def run() -> None:
        client = make_client()
        client._vehicle_refresh = VehicleStatusRefresh(clock=_Clock())
        result = client._vehicle_refresh.start(SYNTH_VIN)
        push = roundtrip(build_vehicle_status_updates())
        push.vehicle_status_updates.sequence_number = 7
        with caplog.at_level(logging.INFO):
            client._process_vehicle_status_updates(push)
        assert not result.done()
        assert client._vehicle_refresh.pending_vin() == SYNTH_VIN

    asyncio.run(run())
    assert "0.00s after the refresh request, Sequence: 7" in caplog.text
    assert SYNTH_VIN not in caplog.text


def _all_client(monkeypatch: pytest.MonkeyPatch, states: dict[str, int], **options) -> tuple[Client, list[str]]:
    """Return a client with one car per entry of states and the list of the requested VINs."""
    monkeypatch.setattr(client_module, "REFRESH_VEHICLE_STATUS_TIMEOUT", 0.05)
    monkeypatch.setattr(client_module, "REFRESH_VEHICLE_STATUS_DATA_WAIT", 0)
    client = make_client(**options)
    client.cars = {
        vin: SimpleNamespace(
            masterdata={"vehicleConnectivity": "BUILTIN"}, data_collection_mode=SimpleNamespace(value="push")
        )
        for vin in states
    }
    requested: list[str] = []

    async def answer(message: bytes, car_command: bool = False) -> None:
        vin = client_pb2.ClientMessage.FromString(message).refresh_vehicle_status.fin_or_vin
        requested.append(vin)
        assert client._vehicle_refresh.pending_vin() == vin
        client._vehicle_refresh.state_received(states[vin])

    client.websocket = SimpleNamespace(call=AsyncMock(side_effect=answer))
    return client, requested


def _domain(*clients: Client) -> dict:
    """Return hass.data of the integration with one coordinator per client."""
    domain: dict = {"other": object()}
    for number, client in enumerate(clients):
        coordinator = DataUpdateCoordinator.__new__(DataUpdateCoordinator)
        coordinator.client = client
        domain[f"entry-{number}"] = coordinator
    return domain


def test_all_cars_of_all_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a VIN every usable car is requested once, a failed one does not stop the others."""
    ok, failed = REFRESH_STATE_SUCCESS, REFRESH_STATE_FAILURE
    first, first_requested = _all_client(
        monkeypatch,
        {"VIN-A": failed, "VIN-B": ok, "VIN-EXCLUDED": ok, "VIN-PULL": ok, "VIN-OLD": ok},
        excluded_cars=["VIN-EXCLUDED"],
    )
    first.cars["VIN-PULL"].data_collection_mode.value = "pull"
    first.cars["VIN-OLD"].masterdata = {"vehicleConnectivity": "NONE"}
    second, second_requested = _all_client(monkeypatch, {"VIN-C": ok})

    with pytest.raises(HomeAssistantError, match="FAILURE"):
        asyncio.run(refresh_all_accounts(_domain(first, second)))
    assert first_requested == ["VIN-A", "VIN-B"]
    assert second_requested == ["VIN-C"]

    # The cooldown starts after the run and refuses the next one without sending
    with pytest.raises(HomeAssistantError, match="refreshed"):
        asyncio.run(refresh_all_accounts(_domain(first, second)))
    assert first_requested == ["VIN-A", "VIN-B"]


def test_all_cars_without_an_account() -> None:
    """Without any car the service says so."""
    with pytest.raises(ServiceValidationError, match="no car"):
        asyncio.run(refresh_all_accounts(_domain()))


def test_vin_is_optional() -> None:
    """The service accepts a call with and without a VIN."""
    assert SERVICE_REFRESH_VEHICLE_STATUS_SCHEMA({}) == {}
    assert SERVICE_REFRESH_VEHICLE_STATUS_SCHEMA({"vin": SYNTH_VIN}) == {"vin": SYNTH_VIN}
