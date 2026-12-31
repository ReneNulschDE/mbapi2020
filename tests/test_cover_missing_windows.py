"""A car without movable rear windows gets no covers for them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.const import CONF_FT_DISABLE_CAPABILITY_CHECK, CONF_PIN, DOMAIN
from custom_components.mbapi2020.cover import MercedesMeCover, async_setup_entry
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

FRONT = ("windowstatusfrontleft", "windowstatusfrontright")
REAR = ("windowstatusrearleft", "windowstatusrearright")
FRONT_COVERS = {"windows", "window_front_left", "window_front_right"}
ALL_COVERS = FRONT_COVERS | {"window_rear_left", "window_rear_right"}
CLOSED = 2


def set_up_covers(rear_status: str | None, skip_check: bool = False) -> tuple[dict[str, MercedesMeCover], AsyncMock]:
    """Set up the covers of a car with closed front windows and the given status of the rear ones.

    Without a status the car does not send the rear windows at all.
    """
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    for name in FRONT + (REAR if rear_status else ()):
        attribute = getattr(update, name)
        attribute.metadata.timestamp.seconds = 1798288384
        if name in FRONT or rear_status == "VALID":
            attribute.value = CLOSED
        else:
            attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(rear_status)
    client._process_vehicle_status_updates(message)
    client.cars[SYNTH_VIN].features = {"variableOpenableWindow": True}
    client.windows_move = AsyncMock()

    options = {CONF_FT_DISABLE_CAPABILITY_CHECK: skip_check, CONF_PIN: "1234"}
    entry = client.config_entry = SimpleNamespace(entry_id="entry", options=options, data={})
    coordinator = SimpleNamespace(hass=None, config_entry=entry, client=client)
    added: list[MercedesMeCover] = []
    asyncio.run(async_setup_entry(SimpleNamespace(data={DOMAIN: {"entry": coordinator}}), entry, added.extend))
    for cover in added:
        cover.async_write_ha_state = MagicMock()
        cover._schedule_confirmation = MagicMock()
    return {cover.entity_description.key: cover for cover in added}, client.windows_move


@pytest.mark.parametrize("skip_check", [False, True])
def test_no_covers_for_windows_the_car_does_not_have(skip_check: bool) -> None:
    """The car itself says so, which also counts with the capability check switched off."""
    covers, _ = set_up_covers("VALUE_NOT_AVAILABLE", skip_check)
    assert set(covers) == FRONT_COVERS


@pytest.mark.parametrize("rear_status", ["VALID", "VALUE_NOT_RECEIVED", "VALUE_INVALID", None])
def test_covers_stay_without_a_clear_answer(rear_status: str | None) -> None:
    """A value that is only missing or invalid does not remove a cover."""
    covers, _ = set_up_covers(rear_status)
    assert set(covers) == ALL_COVERS


@pytest.mark.parametrize(("rear_status", "rear"), [("VALUE_NOT_AVAILABLE", None), ("VALID", 50)])
def test_position_of_all_windows_only_moves_existing_ones(rear_status: str, rear: int | None) -> None:
    """The cover for all windows leaves out the windows the car does not have."""
    covers, windows_move = set_up_covers(rear_status)
    asyncio.run(covers["windows"].async_set_cover_position(position=50))
    windows_move.assert_awaited_once_with(SYNTH_VIN, 50, 50, rear, rear)


def test_position_of_a_single_window() -> None:
    """A single cover still moves only its own window, also to 0."""
    covers, windows_move = set_up_covers("VALUE_NOT_AVAILABLE")
    asyncio.run(covers["window_front_left"].async_set_cover_position(position=0))
    windows_move.assert_awaited_once_with(SYNTH_VIN, 0, None, None, None)
