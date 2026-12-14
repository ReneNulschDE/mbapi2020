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

from custom_components.mbapi2020 import client as client_module, repairs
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
        "async_manage_vehicle_unassigned_issues",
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
    assert repairs.assigned_vins(masterdata) == {SYNTH_VIN, OTHER_VIN}
    assert repairs.assigned_vins({"assignedVehicles": []}) == set()
    assert repairs.assigned_vins({"fleets": []}) is None


def _entry(excluded: str = "") -> FakeConfigEntry:
    entry = FakeConfigEntry(options={"excluded_cars": excluded})
    entry.entry_id = "entry1"
    entry.title = "account"
    return entry


def _set_devices(monkeypatch: pytest.MonkeyPatch, disabled: dict[str, bool]) -> None:
    """Register a device per VIN, with its disabled state."""
    devices = [
        SimpleNamespace(identifiers={(repairs.DOMAIN, vin)}, disabled=is_disabled)
        for vin, is_disabled in disabled.items()
    ]
    monkeypatch.setattr(repairs.dr, "async_get", lambda hass: None)
    monkeypatch.setattr(repairs.dr, "async_entries_for_config_entry", lambda registry, entry_id: devices)


def test_manage_issues_creates_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing car gets a fixable issue, an assigned, excluded or disabled car has its issue removed."""
    created: list[tuple[str, dict[str, Any]]] = []
    deleted: list[str] = []
    fake_ir = SimpleNamespace(
        IssueSeverity=repairs.ir.IssueSeverity,
        async_create_issue=lambda hass, domain, issue, **kw: created.append((issue, kw)),
        async_delete_issue=lambda hass, domain, issue: deleted.append(issue),
    )
    monkeypatch.setattr(repairs, "ir", fake_ir)
    excluded_vin = "W1N00000000000003"
    disabled_vin = "W1N00000000000004"
    _set_devices(monkeypatch, {SYNTH_VIN: False, disabled_vin: True})

    known = {SYNTH_VIN: "S-MB 1", OTHER_VIN: "S-MB 2", excluded_vin: "S-MB 3", disabled_vin: "S-MB 4"}
    repairs.async_manage_vehicle_unassigned_issues(None, _entry(excluded_vin), known, {OTHER_VIN})

    assert [issue for issue, _ in created] == [repairs.vehicle_unassigned_issue_id("entry1", SYNTH_VIN)]
    kwargs = created[0][1]
    assert kwargs["is_fixable"] is True
    assert kwargs["data"] == {"entry_id": "entry1", "vin": SYNTH_VIN}
    assert kwargs["translation_placeholders"]["name"] == "S-MB 1"
    assert SYNTH_VIN not in kwargs["translation_placeholders"]["vin"]
    assert deleted == [
        repairs.vehicle_unassigned_issue_id("entry1", OTHER_VIN),
        repairs.vehicle_unassigned_issue_id("entry1", excluded_vin),
        repairs.vehicle_unassigned_issue_id("entry1", disabled_vin),
    ]


def _device(**kwargs: Any) -> Any:
    return SimpleNamespace(id="device1", identifiers={(repairs.DOMAIN, SYNTH_VIN)}, **kwargs)


def _fix_flow(monkeypatch: pytest.MonkeyPatch, device: Any) -> tuple[repairs.VehicleUnassignedFixFlow, list[Any]]:
    """Return the fix flow with a device registry that records the removals."""
    removed: list[Any] = []
    registry = SimpleNamespace(
        async_update_device=lambda device_id, remove_config_entry_id: removed.append(
            (device_id, remove_config_entry_id)
        ),
        async_remove_device=removed.append,
    )
    monkeypatch.setattr(repairs.dr, "async_get", lambda hass: registry)
    devices = [device] if device else []
    monkeypatch.setattr(repairs.dr, "async_entries_for_config_entry", lambda registry, entry_id: devices)
    issue_id = repairs.vehicle_unassigned_issue_id("entry1", SYNTH_VIN)
    flow = asyncio.run(repairs.async_create_fix_flow(None, issue_id, {"entry_id": "entry1", "vin": SYNTH_VIN}))
    assert isinstance(flow, repairs.VehicleUnassignedFixFlow)
    flow.hass = None
    flow.context = {}
    flow.flow_id = "flow1"
    flow.handler = repairs.DOMAIN
    return flow, removed


def _set_issue(monkeypatch: pytest.MonkeyPatch, issue: Any) -> list[tuple[str, str, bool]]:
    """Put an issue into the registry and record what is ignored."""
    ignored: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(repairs.ir, "async_get", lambda hass: SimpleNamespace(async_get_issue=lambda d, i: issue))
    monkeypatch.setattr(
        repairs.ir,
        "async_ignore_issue",
        lambda hass, domain, issue_id, ignore: ignored.append((domain, issue_id, ignore)),
    )
    return ignored


def test_fix_flow_offers_delete_and_ignore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first step is a menu with the placeholders of the issue and changes nothing."""
    flow, removed = _fix_flow(monkeypatch, _device())
    ignored = _set_issue(monkeypatch, SimpleNamespace(translation_placeholders={"name": "S-MB 1"}))
    result = asyncio.run(flow.async_step_init())
    assert result["type"] == "menu"
    assert result["menu_options"] == ["confirm", "ignore"]
    assert result["description_placeholders"] == {"name": "S-MB 1"}
    assert removed == []
    assert ignored == []


def test_fix_flow_asks_before_deleting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Choosing to delete shows a confirmation first."""
    flow, removed = _fix_flow(monkeypatch, _device())
    _set_issue(monkeypatch, SimpleNamespace(translation_placeholders={"name": "S-MB 1"}))
    result = asyncio.run(flow.async_step_confirm())
    assert result["type"] == "form"
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"name": "S-MB 1"}
    assert removed == []


def test_fix_flow_ignores_the_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignoring keeps the device and aborts, so the issue is not deleted."""
    flow, removed = _fix_flow(monkeypatch, _device())
    ignored = _set_issue(monkeypatch, SimpleNamespace(translation_placeholders={"name": "S-MB 1"}))
    result = asyncio.run(flow.async_step_ignore())
    assert result["type"] == "abort"
    assert result["reason"] == "issue_ignored"
    assert ignored == [(repairs.DOMAIN, repairs.vehicle_unassigned_issue_id("entry1", SYNTH_VIN), True)]
    assert removed == []


def test_fix_flow_ignore_without_issue_just_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """An issue cleared meanwhile ends the flow without an error."""
    flow, _ = _fix_flow(monkeypatch, _device())
    ignored = _set_issue(monkeypatch, None)
    result = asyncio.run(flow.async_step_ignore())
    assert result["type"] == "abort"
    assert ignored == []


def test_fix_flow_removes_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirming removes the device, which belongs to this config entry only."""
    flow, removed = _fix_flow(monkeypatch, _device(config_entry_id="entry1"))
    result = asyncio.run(flow.async_step_confirm({}))
    assert result["type"] == "create_entry"
    assert removed == ["device1"]


def test_fix_flow_keeps_a_shared_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before HA 2026.8 two accounts can share the device, so only this config entry is removed from it."""
    flow, removed = _fix_flow(monkeypatch, _device())
    result = asyncio.run(flow.async_step_confirm({}))
    assert result["type"] == "create_entry"
    assert removed == [("device1", "entry1")]


def test_fix_flow_without_device_just_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """A device deleted meanwhile ends the flow without an error."""
    flow, removed = _fix_flow(monkeypatch, None)
    result = asyncio.run(flow.async_step_confirm({}))
    assert result["type"] == "create_entry"
    assert removed == []
