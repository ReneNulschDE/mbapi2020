"""The websocket stays open while the ignition of a connected car is on."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import IGNITION_ON_MAX_SILENCE_SECONDS, Client
from custom_components.mbapi2020.websocket import Websocket

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_vehicle_status_updates, build_vep_updates

IGNITION_OFF = 1
IGNITION_ON = 4
DISCONNECTED = 0
CONNECTED = 1
OTHER_VIN = "W1NTEST0000000002"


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

    assert client.vins_with_ignition_on() == ([SYNTH_VIN] if expected else [])


def test_ignition_state_of_a_vep_update() -> None:
    """The string of the older message type is still recognized."""
    client = make_client()
    message = build_vep_updates()
    attribute = message.vepUpdates.updates[SYNTH_VIN].attributes["ignitionstate"]
    attribute.int_value = IGNITION_ON
    attribute.timestamp = 1780591500

    client._process_vep_updates(message)

    assert client.vins_with_ignition_on() == [SYNTH_VIN]


def test_connection_lost_with_the_ignition_on() -> None:
    """Partial updates carry one attribute only, the other one keeps its last value."""
    client = make_client()
    send(client, full_update=True, ignition=IGNITION_ON, connection=CONNECTED)

    send(client, connection=DISCONNECTED)
    assert client.vins_with_ignition_on() == []

    send(client, connection=CONNECTED)
    assert client.vins_with_ignition_on() == [SYNTH_VIN]

    send(client, ignition=IGNITION_OFF)
    assert client.vins_with_ignition_on() == []


def silence(car: Car, seconds: float) -> None:
    """Move the last message of the car back in time."""
    car.last_message_received = round((time.time() - seconds) * 1000)


def test_silent_car_no_longer_counts() -> None:
    """The ignition state is ignored after a long silence, until the car sends again."""
    client = make_client()
    send(client, full_update=True, ignition=IGNITION_ON, connection=CONNECTED)

    silence(client.cars[SYNTH_VIN], IGNITION_ON_MAX_SILENCE_SECONDS - 10)
    assert client.vins_with_ignition_on() == [SYNTH_VIN]

    silence(client.cars[SYNTH_VIN], IGNITION_ON_MAX_SILENCE_SECONDS + 10)
    assert client.vins_with_ignition_on() == []

    # A partial update without the ignition is enough, the last state still applies
    send(client, connection=CONNECTED)
    assert client.vins_with_ignition_on() == [SYNTH_VIN]


def test_silent_car_next_to_a_driving_one() -> None:
    """Each car is judged by its own messages."""
    client = make_client()
    send(client, full_update=True, ignition=IGNITION_ON, connection=CONNECTED)
    silent = Car(OTHER_VIN)
    silent.odometer = client.cars[SYNTH_VIN].odometer
    client.cars[OTHER_VIN] = silent

    silence(silent, IGNITION_ON_MAX_SILENCE_SECONDS + 10)
    assert client.vins_with_ignition_on() == [SYNTH_VIN]

    silence(silent, 0)
    assert client.vins_with_ignition_on() == [SYNTH_VIN, OTHER_VIN]


@pytest.mark.parametrize(
    ("ignition", "silent_seconds", "kept_open"),
    [
        (IGNITION_ON, 30, True),
        (IGNITION_ON, IGNITION_ON_MAX_SILENCE_SECONDS + 10, False),
        (IGNITION_OFF, 30, False),
    ],
)
def test_watchdog_keeps_the_connection(ignition: int, silent_seconds: int, kept_open: bool) -> None:
    """30 seconds without a message close the connection, unless a car with the ignition on is still sending."""
    client = make_client()
    send(client, full_update=True, ignition=ignition, connection=CONNECTED)
    silence(client.cars[SYNTH_VIN], silent_seconds)
    socket = Websocket.__new__(Websocket)
    socket._LOGGER = MagicMock()
    socket._vins_with_ignition_on = client.vins_with_ignition_on
    socket._watchdog = MagicMock(trigger=AsyncMock())
    socket._reconnectwatchdog = MagicMock()
    socket._graceful_shutdown_and_optionally_reconnect = AsyncMock()
    socket.is_stopping = False
    socket.paused_until = None

    asyncio.run(socket.initiatiate_connection_disconnect_with_reconnect())

    assert socket.is_stopping is not kept_open
    assert socket._watchdog.trigger.await_count == int(kept_open)
