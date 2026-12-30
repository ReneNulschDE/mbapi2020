"""Status of the services of a car from the websocket message service_status_updates."""

from __future__ import annotations

import logging

import pytest

from custom_components.mbapi2020.car import Car, parse_services
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.proto import client_pb2, service_activation_pb2, vehicle_events_pb2

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import roundtrip
from .test_car_services import ANSWER, SERVICES

OTHER_VIN = "W1K0000000A000002"
ACCOUNT_ID = "synthetic-account-id"


@pytest.fixture
def client() -> Client:
    """Return a client with one car and the services of the REST answer."""
    client = make_client()
    client.websocket = None
    client._hass = None
    car = Car(SYNTH_VIN)
    car.services = parse_services(ANSWER)
    client.cars = {SYNTH_VIN: car}
    return client


def receive(client: Client, updates: dict[int, int], vin: str = SYNTH_VIN) -> client_pb2.ClientMessage:
    """Receive the status of these services and return the acknowledgement."""
    message = vehicle_events_pb2.PushMessage()
    message.service_status_updates.sequence_number = 7
    update = message.service_status_updates.updates[vin]
    update.vin = vin
    update.ciam_id = ACCOUNT_ID
    for service_id, status in updates.items():
        update.updates[service_id] = status
    return client.on_data(roundtrip(message))


@pytest.mark.parametrize("vin", [SYNTH_VIN, OTHER_VIN])
def test_the_message_is_acknowledged_with_its_own_type(client: Client, vin: str) -> None:
    """With another type the server repeats the message, also for a car that is not set up."""
    answer = receive(client, {883: 1}, vin)

    assert answer.WhichOneof("msg") == "acknowledge_service_status_updates_by_vin"
    assert answer.acknowledge_service_status_updates_by_vin.sequence_number == 7


def test_only_the_status_changes(client: Client) -> None:
    """Name, group, rights and license stay, and so does a service that is not in the message."""
    receive(client, {883: 2})

    assert client.cars[SYNTH_VIN].services == {669: SERVICES[669], 883: {**SERVICES[883], "status": "INACTIVE"}}


@pytest.mark.parametrize(
    ("number", "status"),
    [(0, "UNKNOWN"), (1, "ACTIVE"), (2, "INACTIVE"), (3, "ACTIVATION_PENDING"), (4, "DEACTIVATION_PENDING"), (9, "9")],
)
def test_status_names(client: Client, number: int, status: str) -> None:
    """The names are those of the REST answer, a status that is not defined yet stays a number."""
    receive(client, {883: number})

    assert client.cars[SYNTH_VIN].services[883]["status"] == status


def test_every_status_is_covered() -> None:
    """A new status in the message definition should get a look."""
    assert set(service_activation_pb2.ServiceStatus.DESCRIPTOR.values_by_number) == {0, 1, 2, 3, 4}


def test_service_that_was_not_in_the_rest_answer(client: Client) -> None:
    """It is kept without a name, with the same keys as the others and sorted by the ID."""
    receive(client, {789: 1})

    services = client.cars[SYNTH_VIN].services
    assert list(services) == [669, 789, 883]
    assert services[789].keys() == SERVICES[883].keys()
    assert (services[789]["name"], services[789]["status"]) == (None, "ACTIVE")


def test_car_that_is_not_set_up(client: Client) -> None:
    """An excluded car is not added, the known one stays as it is."""
    receive(client, {883: 2}, OTHER_VIN)

    assert list(client.cars) == [SYNTH_VIN]
    assert client.cars[SYNTH_VIN].services == SERVICES


@pytest.mark.parametrize("vin", [SYNTH_VIN, OTHER_VIN])
def test_log_has_no_vin_and_no_account_id(client: Client, vin: str, caplog: pytest.LogCaptureFixture) -> None:
    """The message contains both."""
    with caplog.at_level(logging.DEBUG):
        receive(client, {883: 2, 789: 1}, vin)

    assert "ervice" in caplog.text
    assert vin not in caplog.text
    assert ACCOUNT_ID not in caplog.text
