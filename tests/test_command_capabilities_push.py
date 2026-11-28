"""Pushed capability changes are acked and refresh the command capabilities.

The car pushes a command_capabilities_update when the commands it accepts
change. Its proto names differ from the REST names the capability checks read,
so the push only triggers a new REST fetch, folded into one call per burst.
The answer to a refresh_vehicle_status request is acked as the app does.
A failed or unusable fetch keeps the capabilities the car had.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from aiohttp import ClientError

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client, command_capability_features
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import make_client
from .fixtures.build import SYNTH_VIN


def _capabilities(*commands: dict[str, Any]) -> dict[str, Any]:
    return {"commands": list(commands)}


def _sigpos(*types: str) -> dict[str, Any]:
    return {
        "commandName": "SIGPOS_START",
        "isAvailable": True,
        "parameters": [{"parameterName": "SIGPOS_TYPE", "allowedEnums": list(types)}],
    }


def _client(excluded: bool = False) -> tuple[Client, list[Any]]:
    """Return a client with one car whose background tasks are captured, not run."""
    client = make_client(excluded_cars=[SYNTH_VIN] if excluded else None)
    client.websocket = None
    car = Car(SYNTH_VIN)
    car.features = {"SIGPOS_START": True, "SIGPOS_START_HORN": True}
    car.capabilities = _capabilities(_sigpos("LIGHT_ONLY", "HORN_ONLY"))
    client.cars[SYNTH_VIN] = car

    scheduled: list[Any] = []

    def _create_task(hass, target, name) -> None:
        scheduled.append(target)

    client.config_entry.async_create_background_task = _create_task  # type: ignore[attr-defined]
    client._hass = SimpleNamespace(async_add_executor_job=lambda *args: None)
    return client, scheduled


def _capabilities_push(vin: str = SYNTH_VIN, sequence: int = 7) -> vehicle_events_pb2.PushMessage:
    message = vehicle_events_pb2.PushMessage()
    message.command_capabilities_update.sequence_number = sequence
    message.command_capabilities_update.fin_or_vin = vin
    message.command_capabilities_update.full_update = True
    return message


def _close(scheduled: list[Any]) -> None:
    for coroutine in scheduled:
        coroutine.close()


def test_capabilities_push_is_acked_and_schedules_a_refresh() -> None:
    """A capabilities push is acked with its sequence number and triggers a refresh."""
    client, scheduled = _client()
    ack = client.on_data(_capabilities_push(sequence=7))
    assert ack.WhichOneof("msg") == "acknowledge_command_capabilities_update"
    assert ack.acknowledge_command_capabilities_update.sequence_number == 7
    assert len(scheduled) == 1
    _close(scheduled)


def test_a_burst_of_pushes_schedules_one_refresh() -> None:
    """Pushes that arrive before the refresh ran fold into it."""
    client, scheduled = _client()
    for sequence in (1, 2, 3):
        client.on_data(_capabilities_push(sequence=sequence))
    assert len(scheduled) == 1
    _close(scheduled)


def test_push_for_unknown_or_excluded_car_is_acked_without_refresh() -> None:
    """A push for a car the component does not handle is acked, nothing is fetched."""
    client, scheduled = _client()
    ack = client.on_data(_capabilities_push(vin="W1K00000000000000", sequence=3))
    assert ack.acknowledge_command_capabilities_update.sequence_number == 3
    assert scheduled == []

    client, scheduled = _client(excluded=True)
    ack = client.on_data(_capabilities_push(sequence=4))
    assert ack.acknowledge_command_capabilities_update.sequence_number == 4
    assert scheduled == []


def test_refresh_vehicle_status_update_is_acked() -> None:
    """The answer to a status refresh request is acked like the app does."""
    client, _ = _client()
    message = vehicle_events_pb2.PushMessage()
    message.refresh_vehicle_status_update.sequence_number = 11
    message.refresh_vehicle_status_update.state = vehicle_events_pb2.REFRESH_VEHICLE_STATUS_UPDATE_STATE_SUCCESS
    ack = client.on_data(message)
    assert ack.WhichOneof("msg") == "acknowledge_refresh_vehicle_status_updates"
    assert ack.acknowledge_refresh_vehicle_status_updates.sequence_number == 11


def _refresh(client: Client, answer: Any) -> None:
    async def _fetch(vin: str) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.webapi = SimpleNamespace(get_car_capabilities_commands=_fetch)
    client._capabilities_refresh_pending.add(SYNTH_VIN)
    asyncio.run(client._refresh_command_capabilities(SYNTH_VIN, delay=0))


def test_refresh_replaces_capabilities_and_features() -> None:
    """A fresh REST list replaces the capabilities and the flags derived from them."""
    client, _ = _client()
    fresh = _capabilities(_sigpos("LIGHT_ONLY"), {"commandName": "DOORS_LOCK", "isAvailable": False})
    _refresh(client, fresh)
    car = client.cars[SYNTH_VIN]
    assert car.capabilities is fresh
    assert car.features["SIGPOS_START_HORN"] is False
    assert car.features["DOORS_LOCK"] is False
    assert SYNTH_VIN not in client._capabilities_refresh_pending


def test_failed_or_unusable_refresh_keeps_the_capabilities() -> None:
    """An error or an answer without a command list leaves the car as it was."""
    for answer in (ClientError("down"), {"code": "error"}, [], None):
        client, _ = _client()
        before = client.cars[SYNTH_VIN].capabilities
        _refresh(client, answer)
        assert client.cars[SYNTH_VIN].capabilities is before
        assert client.cars[SYNTH_VIN].features["SIGPOS_START_HORN"] is True
        assert SYNTH_VIN not in client._capabilities_refresh_pending


def test_command_capability_features() -> None:
    """The flags derived from the command list match what setup always derived."""
    features = command_capability_features(
        _capabilities(
            _sigpos("LIGHT_ONLY", "PANIC_ALARM"),
            {
                "commandName": "CHARGE_PROGRAM_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "CHARGE_PROGRAM"}],
            },
            {
                "commandName": "ZEV_PRECONDITION_CONFIGURE_SEATS",
                "isAvailable": True,
                "capabilityInformation": ["ZEV_PRECONDITIONING_CONFIGURE_SEATS_FRONT"],
            },
        )
    )
    assert features["SIGPOS_START"] is True
    assert features["SIGPOS_START_HORN"] is True
    # Without MAX_SOC the charge program command is of no use to the component.
    assert features["CHARGE_PROGRAM_CONFIGURE"] is False
    assert features["ZEV_PRECONDITIONING_CONFIGURE_SEATS_FRONT"] is True
    assert command_capability_features(None) == {}
    assert command_capability_features({"code": "error"}) == {}
