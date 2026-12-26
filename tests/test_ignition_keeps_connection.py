"""The websocket stays open while the ignition of a connected car is on."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.websocket import Websocket

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_vehicle_status_updates, build_vep_updates

IGNITION_OFF = 1
IGNITION_ON = 4
DISCONNECTED = 0
CONNECTED = 1


def send(
    client: Client, *, full_update: bool = False, ignition: int | None = None, connection: int | None = None
) -> None:
    """Deliver a vehicle_status_updates message with only the given attributes."""
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = full_update
    if ignition is not None:
        update.ignitionstate.value = ignition
        update.ignitionstate.metadata.timestamp.seconds = 1780591500
    if connection is not None:
        update.vehicle_data_connection_state.value = connection
        update.vehicle_data_connection_state.metadata.timestamp.seconds = 1780591500
    client._process_vehicle_status_updates(message)


@pytest.mark.parametrize(
    ("ignition", "connection", "expected"),
    [
        (IGNITION_ON, CONNECTED, True),
        (IGNITION_ON, None, True),
        (IGNITION_ON, DISCONNECTED, False),
        (IGNITION_OFF, CONNECTED, False),
        (None, CONNECTED, False),
    ],
)
def test_ignition_state(ignition: int | None, connection: int | None, expected: bool) -> None:
    """The number of a vehicle_status_updates message is recognized."""
    client = make_client()

    send(client, full_update=True, ignition=ignition, connection=connection)

    assert client.ignition_states == {SYNTH_VIN: expected}


def test_ignition_state_of_a_vep_update() -> None:
    """The string of the older message type is still recognized."""
    client = make_client()
    message = build_vep_updates()
    attribute = message.vepUpdates.updates[SYNTH_VIN].attributes["ignitionstate"]
    attribute.int_value = IGNITION_ON
    attribute.timestamp = 1780591500

    client._process_vep_updates(message)

    assert client.ignition_states == {SYNTH_VIN: True}


def test_connection_lost_with_the_ignition_on() -> None:
    """Partial updates carry one attribute only, the other one keeps its last value."""
    client = make_client()
    send(client, full_update=True, ignition=IGNITION_ON, connection=CONNECTED)

    send(client, connection=DISCONNECTED)
    assert client.ignition_states[SYNTH_VIN] is False

    send(client, connection=CONNECTED)
    assert client.ignition_states[SYNTH_VIN] is True

    send(client, ignition=IGNITION_OFF)
    assert client.ignition_states[SYNTH_VIN] is False


@pytest.mark.parametrize(("ignition", "kept_open"), [(IGNITION_ON, True), (IGNITION_OFF, False)])
def test_watchdog_keeps_the_connection(ignition: int, kept_open: bool) -> None:
    """30 seconds without a message only close the connection with the ignition off."""
    client = make_client()
    send(client, full_update=True, ignition=ignition, connection=CONNECTED)
    socket = Websocket.__new__(Websocket)
    socket._LOGGER = MagicMock()
    socket._ignition_states = client.ignition_states
    socket._watchdog = MagicMock(trigger=AsyncMock())
    socket._reconnectwatchdog = MagicMock()
    socket._graceful_shutdown_and_optionally_reconnect = AsyncMock()
    socket.is_stopping = False
    socket.paused_until = None

    asyncio.run(socket.initiatiate_connection_disconnect_with_reconnect())

    assert socket.is_stopping is not kept_open
    assert socket._watchdog.trigger.await_count == int(kept_open)
