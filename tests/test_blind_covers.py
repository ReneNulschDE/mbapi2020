"""Covers that move the blinds of the sunroof and the windows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.const import CONF_FT_DISABLE_CAPABILITY_CHECK, DOMAIN
from custom_components.mbapi2020.cover import MercedesMeBlindCover, async_setup_entry
from custom_components.mbapi2020.proto import vehicle_events_pb2
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

# Cover: field of the status, command, field of the position
BLINDS = {
    "sunroof_blind_front": ("sunroof_status_front_blind", "sunroof_blinds_move", "sunroof_blind_front"),
    "sunroof_blind_rear": ("sunroof_status_rear_blind", "sunroof_blinds_move", "sunroof_blind_rear"),
    "window_blind_rear": ("window_status_rear_blind", "window_blinds_move", "rear_blind"),
    "window_blind_rear_left": ("window_status_rear_left_blind", "window_blinds_move", "rear_left_blind"),
    "window_blind_rear_right": ("window_status_rear_right_blind", "window_blinds_move", "rear_right_blind"),
}
CAPABILITIES = {"SUNROOF_BLIND_MOVE": True, "WINDOWS_BLIND_MOVE": True}
INTERMEDIATE, OPENED, CLOSED, OPENING, CLOSING = range(5)


def receive(client, states: dict[str, int | str], full: bool = False) -> None:
    """Receive the state of the given blinds, a text is a status without a value."""
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = full
    for key, state in states.items():
        attribute = getattr(update, BLINDS[key][0])
        attribute.metadata.timestamp.seconds = 1798313086
        if isinstance(state, str):
            attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value(state)
        else:
            attribute.value = state
    client._process_vehicle_status_updates(message)


def set_up(
    states: dict[str, int | str], features: dict[str, bool] | None = None, skip_check: bool = False
) -> dict[str, MercedesMeBlindCover]:
    """Set up the covers of a car that reports the given blinds and return those of the blinds."""
    client = make_client()
    receive(client, states, full=True)
    client.cars[SYNTH_VIN].features = CAPABILITIES if features is None else features
    client.execute_car_command = AsyncMock()

    entry = SimpleNamespace(entry_id="entry", options={CONF_FT_DISABLE_CAPABILITY_CHECK: skip_check}, data={})
    client.config_entry = entry
    coordinator = SimpleNamespace(hass=None, config_entry=entry, client=client)
    added: list = []
    asyncio.run(async_setup_entry(SimpleNamespace(data={DOMAIN: {"entry": coordinator}}), entry, added.extend))
    covers = {cover.entity_description.key: cover for cover in added if isinstance(cover, MercedesMeBlindCover)}
    for cover in covers.values():
        cover.async_write_ha_state = MagicMock()
        cover._schedule_confirmation = MagicMock()
    return covers


def sent_request(cover: MercedesMeBlindCover):
    """Return the only command that was sent, as the server reads it."""
    command = cover._coordinator.client.execute_car_command
    command.assert_awaited_once()
    message = command.await_args.args[0]
    return type(message).FromString(message.SerializeToString()).commandRequest


@pytest.mark.parametrize("skip_check", [False, True])
def test_only_blinds_the_car_reports(skip_check: bool) -> None:
    """The capabilities also list blinds the car does not have."""
    states = {"sunroof_blind_front": CLOSED, "sunroof_blind_rear": "VALUE_NOT_AVAILABLE"}
    assert set(set_up(states, skip_check=skip_check)) == {"sunroof_blind_front"}


def test_each_command_needs_its_own_capability() -> None:
    """A car that reports a blind but can't move it keeps only the sensor."""
    states = dict.fromkeys(BLINDS, CLOSED)
    assert not set_up(states, {})
    sunroof = {key for key in BLINDS if key.startswith("sunroof")}
    assert set(set_up(states, {"SUNROOF_BLIND_MOVE": True})) == sunroof
    assert set(set_up(states, {"WINDOWS_BLIND_MOVE": True})) == set(BLINDS) - sunroof


@pytest.mark.parametrize("key", BLINDS)
@pytest.mark.parametrize(
    ("method", "arguments", "position"),
    [
        ("async_open_cover", {}, 100),
        ("async_close_cover", {}, 0),
        ("async_set_cover_position", {"position": 30}, 30),
        ("async_set_cover_position", {"position": 0}, 0),
    ],
)
def test_command_moves_only_this_blind(key: str, method: str, arguments: dict, position: int) -> None:
    """Position 0 must survive the serialization, and no PIN is needed."""
    cover = set_up(dict.fromkeys(BLINDS, INTERMEDIATE))[key]
    asyncio.run(getattr(cover, method)(**arguments))

    _, command, field = BLINDS[key]
    request = sent_request(cover)
    assert request.vin == SYNTH_VIN
    assert request.WhichOneof("command") == command
    assert [(item.name, value.value) for item, value in getattr(request, command).ListFields()] == [(field, position)]
    assert cover.current_cover_position == position


@pytest.mark.parametrize(
    ("state", "position", "closed", "opening", "closing"),
    [
        (INTERMEDIATE, 50, False, False, False),
        (OPENED, 100, False, False, False),
        (CLOSED, 0, True, False, False),
        (OPENING, None, None, True, False),
        (CLOSING, None, None, False, True),
        (99, None, None, False, False),
        ("VALUE_NOT_RECEIVED", None, None, False, False),
    ],
)
def test_state(state: int | str, position: int | None, closed: bool | None, opening: bool, closing: bool) -> None:
    """A moving blind has no known position."""
    cover = set_up({"sunroof_blind_front": state})["sunroof_blind_front"]
    assert cover.current_cover_position == position
    assert cover.is_closed is closed
    assert bool(cover.is_opening) is opening
    assert bool(cover.is_closing) is closing


def test_expected_position_until_the_car_confirms() -> None:
    """The position of the command is shown while the blind moves."""
    cover = set_up({"sunroof_blind_front": CLOSED})["sunroof_blind_front"]
    client = cover._coordinator.client
    asyncio.run(cover.async_open_cover())
    assert cover.is_opening

    receive(client, {"sunroof_blind_front": OPENING})
    cover._mercedes_me_update()
    assert cover.current_cover_position == 100
    assert cover.is_opening
    assert not cover.is_closing

    receive(client, {"sunroof_blind_front": OPENED})
    cover._mercedes_me_update()
    assert cover._expected_position is None
    assert cover.current_cover_position == 100
    assert not cover.is_opening


def test_command_that_was_not_sent_changes_nothing() -> None:
    """The cover keeps the state the car reported."""
    cover = set_up({"sunroof_blind_front": CLOSED})["sunroof_blind_front"]
    cover._coordinator.client.execute_car_command.side_effect = HomeAssistantError("no connection")
    with pytest.raises(HomeAssistantError, match="no connection"):
        asyncio.run(cover.async_open_cover())
    assert cover.current_cover_position == 0


@pytest.mark.parametrize("command", ["sunroof_blinds_move", "window_blinds_move"])
def test_missing_capability_is_refused(command: str) -> None:
    """The client checks it as well, as it can be withdrawn after the setup."""
    client = set_up({"sunroof_blind_front": CLOSED})["sunroof_blind_front"]._coordinator.client
    client.cars[SYNTH_VIN].features = {}
    with pytest.raises(ServiceValidationError, match="does not accept the command") as raised:
        asyncio.run(getattr(client, command)(SYNTH_VIN, rear=50))
    assert SYNTH_VIN not in str(raised.value)
    client.execute_car_command.assert_not_awaited()
