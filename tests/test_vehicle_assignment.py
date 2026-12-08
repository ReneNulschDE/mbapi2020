"""An auth change is acked and checks whether the account still has its cars.

user_vehicle_auth_changed_update only carries a sequence number, so the
client fetches the vehicle list again and raises a repair issue for each car
set up in Home Assistant that the account can no longer access. A failed or
unusable answer changes nothing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from aiohttp import ClientError
import pytest

from custom_components.mbapi2020 import client as client_module, vehicle_assignment
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import FakeConfigEntry, make_client
from .fixtures.build import SYNTH_VIN

OTHER_VIN = "W1N00000000000002"


def _client() -> tuple[Client, list[Any]]:
    """Return a client with one car whose background tasks are captured, not run."""
    client = make_client()
    client.websocket = None
    car = Car(SYNTH_VIN)
    car.licenseplate = "S-MB 1"
    client.cars[SYNTH_VIN] = car

    scheduled: list[Any] = []

    def _create_task(hass, target, name) -> None:
        scheduled.append(target)

    client.config_entry.async_create_background_task = _create_task  # type: ignore[attr-defined]
    client._hass = SimpleNamespace()
    return client, scheduled


def _auth_changed(sequence: int = 1) -> vehicle_events_pb2.PushMessage:
    message = vehicle_events_pb2.PushMessage()
    message.user_vehicle_auth_changed_update.sequence_number = sequence
    message.user_vehicle_auth_changed_update.ciam_id = "synthetic"
    return message


def _close(scheduled: list[Any]) -> None:
    for coroutine in scheduled:
        coroutine.close()


def _with_answer(client: Client, answer: Any) -> None:
    async def _get_user_info():
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.webapi = SimpleNamespace(get_user_info=_get_user_info)


def _capture_updates(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, str], set[str]]]:
    calls: list[tuple[dict[str, str], set[str]]] = []
    monkeypatch.setattr(
        client_module,
        "async_update_issues",
        lambda hass, entry, known, assigned: calls.append((known, assigned)),
    )
    return calls


def test_auth_change_is_acked_and_schedules_a_check() -> None:
    """The message is acked with its sequence number and triggers one check."""
    client, scheduled = _client()
    ack = client.on_data(_auth_changed(sequence=3))
    assert ack.WhichOneof("msg") == "acknowledge_user_vehicle_auth_changed_update"
    assert ack.acknowledge_user_vehicle_auth_changed_update.sequence_number == 3
    assert len(scheduled) == 1
    _close(scheduled)


def test_a_burst_of_auth_changes_schedules_one_check() -> None:
    """Repeated messages, as from two websocket instances, fold into one check."""
    client, scheduled = _client()
    client.on_data(_auth_changed(1))
    client.on_data(_auth_changed(1))
    assert len(scheduled) == 1
    _close(scheduled)


def test_check_passes_known_and_assigned_vins(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fetched list is compared with the cars set up, named by their plate."""
    client, _ = _client()
    calls = _capture_updates(monkeypatch)
    _with_answer(client, {"assignedVehicles": [{"vin": OTHER_VIN}], "fleets": []})
    asyncio.run(client._check_vehicle_assignment(delay=0))
    assert calls == [({SYNTH_VIN: "S-MB 1"}, {OTHER_VIN})]
    assert client._vehicle_assignment_check_pending is False


@pytest.mark.parametrize("answer", [None, [], {"code": "403", "errors": []}, ClientError("down")])
def test_unusable_answer_changes_nothing(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """An error or an answer without a vehicle list raises no issue."""
    client, _ = _client()
    calls = _capture_updates(monkeypatch)
    _with_answer(client, answer)
    asyncio.run(client._check_vehicle_assignment(delay=0))
    assert calls == []
    assert client._vehicle_assignment_check_pending is False


def test_assigned_vins_reads_assigned_and_fleet_vehicles() -> None:
    """Assigned cars and cars booked in a fleet both count, by VIN or FIN."""
    masterdata = {
        "assignedVehicles": [{"vin": SYNTH_VIN}],
        "fleets": [{"bookedVehicles": [{"fin": OTHER_VIN}]}],
    }
    assert vehicle_assignment.assigned_vins(masterdata) == {SYNTH_VIN, OTHER_VIN}
    assert vehicle_assignment.assigned_vins({"assignedVehicles": []}) == set()
    assert vehicle_assignment.assigned_vins({"fleets": []}) is None


def test_update_issues_creates_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing car gets an issue, an assigned or excluded car has its issue removed."""
    created: list[str] = []
    deleted: list[str] = []
    monkeypatch.setattr(
        vehicle_assignment, "async_create_issue", lambda hass, domain, issue, **kw: created.append(issue)
    )
    monkeypatch.setattr(vehicle_assignment, "async_delete_issue", lambda hass, domain, issue: deleted.append(issue))
    excluded_vin = "W1N00000000000003"
    entry = FakeConfigEntry(options={"excluded_cars": excluded_vin})
    entry.entry_id = "entry1"
    entry.title = "account"

    known = {SYNTH_VIN: "S-MB 1", OTHER_VIN: "S-MB 2", excluded_vin: "S-MB 3"}
    vehicle_assignment.async_update_issues(None, entry, known, {OTHER_VIN})

    assert created == [vehicle_assignment.issue_id("entry1", SYNTH_VIN)]
    assert deleted == [
        vehicle_assignment.issue_id("entry1", OTHER_VIN),
        vehicle_assignment.issue_id("entry1", excluded_vin),
    ]
