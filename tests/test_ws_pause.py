"""Tests for the daily websocket pause (ws_pause.py and its guards)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from custom_components.mbapi2020 import websocket as websocket_module, ws_pause
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import REGION_CHINA, REGION_EUROPE, WS_PAUSE_DURATION
from custom_components.mbapi2020.websocket import Websocket
from custom_components.mbapi2020.ws_pause import (
    WsPauseScheduler,
    next_pause_start,
    pause_enabled,
    pause_start_hour,
    pause_window,
)
from homeassistant.exceptions import ServiceValidationError

from .conftest import FakeConfigEntry, make_client
from .fixtures.build import SYNTH_VIN

SHANGHAI = ZoneInfo("Asia/Shanghai")
BERLIN = ZoneInfo("Europe/Berlin")
UNTIL = datetime(2026, 12, 8, 23, 4, tzinfo=UTC)


def local(tz, *args) -> datetime:
    """Return an aware local datetime."""
    return datetime(*args, tzinfo=tz)


# --- window -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "inside"),
    [
        (local(SHANGHAI, 2026, 12, 7, 23, 58, 59), False),
        (local(SHANGHAI, 2026, 12, 7, 23, 59), True),
        (local(SHANGHAI, 2026, 12, 8, 3, 0), True),
        (local(SHANGHAI, 2026, 12, 8, 7, 3, 59), True),
        (local(SHANGHAI, 2026, 12, 8, 7, 4), False),
        (local(SHANGHAI, 2026, 12, 8, 12, 0), False),
    ],
)
def test_window_around_midnight(now: datetime, inside: bool) -> None:
    """With start hour 0 the pause runs from 23:59 to 07:04 local time."""
    window = pause_window(now, 0)
    assert (window is not None) is inside
    if window:
        assert window == (
            local(SHANGHAI, 2026, 12, 7, 23, 59).astimezone(UTC),
            local(SHANGHAI, 2026, 12, 8, 7, 4).astimezone(UTC),
        )


def test_window_crossing_midnight_from_the_evening() -> None:
    """A start hour of 22 gives a window from 21:59 to 05:04 the next day."""
    assert pause_window(local(SHANGHAI, 2026, 12, 7, 21, 58), 22) is None
    assert pause_window(local(SHANGHAI, 2026, 12, 7, 21, 59), 22) is not None
    assert pause_window(local(SHANGHAI, 2026, 12, 8, 5, 3), 22) is not None
    assert pause_window(local(SHANGHAI, 2026, 12, 8, 5, 4), 22) is None


@pytest.mark.parametrize("day", [datetime(2026, 3, 29), datetime(2026, 10, 25)])
def test_daylight_saving_change_never_shortens_the_pause(day: datetime) -> None:
    """On both change days the pause still lasts the full duration in real time."""
    start, end = pause_window(local(BERLIN, day.year, day.month, day.day, 3, 0), 0)
    assert end - start == WS_PAUSE_DURATION
    assert start.astimezone(BERLIN).strftime("%H:%M") == "23:59"


def test_next_pause_start() -> None:
    """The next start is tonight, or tomorrow night once tonight's pause has begun."""
    assert next_pause_start(local(SHANGHAI, 2026, 12, 7, 12, 0), 0) == local(SHANGHAI, 2026, 12, 7, 23, 59).astimezone(
        UTC
    )
    assert next_pause_start(local(SHANGHAI, 2026, 12, 7, 23, 59, 30), 0) == local(
        SHANGHAI, 2026, 12, 8, 23, 59
    ).astimezone(UTC)


# --- options ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("region", "options", "expected"),
    [
        (REGION_CHINA, {}, True),
        (REGION_EUROPE, {}, False),
        (REGION_CHINA, {"ws_pause_enabled": False}, False),
        (REGION_EUROPE, {"ws_pause_enabled": True}, True),
    ],
)
def test_pause_enabled_defaults_to_china_only(region: str, options: dict, expected: bool) -> None:
    """Without an option only China pauses; an explicit option always wins."""
    assert pause_enabled(FakeConfigEntry(options=options, data={"region": region})) is expected


@pytest.mark.parametrize(("value", "expected"), [(None, 0), ("5", 5), ("23", 23), ("24", 0), ("x", 0)])
def test_pause_start_hour(value, expected: int) -> None:
    """The selector stores text; anything unusable falls back to midnight."""
    options = {} if value is None else {"ws_pause_start_hour": value}
    assert pause_start_hour(FakeConfigEntry(options=options)) == expected


# --- websocket guards ---------------------------------------------------------------------


def make_socket(monkeypatch: pytest.MonkeyPatch) -> tuple[Websocket, AsyncMock]:
    """Build a paused websocket whose handler records every connect."""
    handler = AsyncMock()
    socket = Websocket.__new__(Websocket)  # bypass __init__: no hass, no session, no network
    socket._LOGGER = MagicMock()  # noqa: SLF001
    socket._hass = SimpleNamespace(  # noqa: SLF001
        bus=SimpleNamespace(async_listen_once=MagicMock()),
        config_entries=SimpleNamespace(async_schedule_reload=MagicMock()),
    )
    socket.ha_stop_handler = None
    socket.is_connecting = False
    socket.is_stopping = False
    socket._unloaded = False  # noqa: SLF001
    socket._connection = None  # noqa: SLF001
    socket._connect_internal_active_count = 0  # noqa: SLF001
    socket._queue_task = None  # noqa: SLF001
    socket._websocket_task = None  # noqa: SLF001
    socket._on_data_received = None  # noqa: SLF001
    socket._start_queue_handler = AsyncMock()  # noqa: SLF001
    socket._start_websocket_handler = handler  # noqa: SLF001
    socket._cleanup_tasks = AsyncMock()  # noqa: SLF001
    socket._is_orphaned = lambda: False  # noqa: SLF001
    socket._watchdog = MagicMock(trigger=AsyncMock())  # noqa: SLF001
    socket._reconnectwatchdog = MagicMock(trigger=AsyncMock())  # noqa: SLF001
    socket.component_reload_watcher = MagicMock(trigger=AsyncMock())
    socket._ignition_states = {SYNTH_VIN: True}  # noqa: SLF001
    socket.paused_until = UNTIL
    monkeypatch.setattr(websocket_module, "async_get_clientsession", lambda *_: MagicMock())
    return socket, handler


def test_no_connect_during_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither a direct connect nor a reconnect attempt reaches the handshake."""
    socket, handler = make_socket(monkeypatch)

    async def run() -> None:
        await socket._async_connect_internal()  # noqa: SLF001
        await socket._reconnect_attempt()  # noqa: SLF001

    asyncio.run(run())
    handler.assert_not_called()
    socket._reconnectwatchdog.trigger.assert_not_called()  # noqa: SLF001


def test_watchdog_does_not_rearm_with_ignition_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A watchdog fired by a late message stops, even with the ignition on."""
    socket, _ = make_socket(monkeypatch)
    asyncio.run(socket.initiatiate_connection_disconnect_with_reconnect())
    socket._watchdog.trigger.assert_not_called()  # noqa: SLF001
    assert socket.is_stopping is False  # no shutdown task was started


def test_shutdown_does_not_schedule_a_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shutdown that ends a connection leaves the reconnect watchdog alone."""
    socket, _ = make_socket(monkeypatch)
    socket.async_stop = AsyncMock()
    asyncio.run(socket._graceful_shutdown_and_optionally_reconnect())  # noqa: SLF001
    socket._reconnectwatchdog.trigger.assert_not_called()  # noqa: SLF001


def test_car_command_is_refused_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command during the pause raises instead of forcing a connection."""
    socket, _ = make_socket(monkeypatch)
    socket.async_connect = AsyncMock()
    with pytest.raises(ServiceValidationError):
        asyncio.run(socket.call(b"cmd", car_command=True))
    socket.async_connect.assert_not_called()


def test_no_backup_reload_during_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blocked account is not reloaded during the pause; the check runs again later."""
    socket, _ = make_socket(monkeypatch)
    socket.account_blocked = True
    socket.ws_connect_retry_counter_reseted = True
    asyncio.run(socket._blocked_account_reload_check())  # noqa: SLF001
    socket._hass.config_entries.async_schedule_reload.assert_not_called()  # noqa: SLF001
    socket.component_reload_watcher.trigger.assert_awaited_once()


# --- scheduler ----------------------------------------------------------------------------


class _Hass:
    def __init__(self) -> None:
        self.background: list = []

    def async_create_background_task(self, coro, name: str) -> None:
        self.background.append(name)
        coro.close()


def make_scheduler(monkeypatch: pytest.MonkeyPatch, now: datetime):
    """Return a scheduler with a fake websocket, coordinator and timer."""
    scheduled: list[tuple[datetime, str]] = []
    unsub = MagicMock()

    def track(_hass, action, when):
        scheduled.append((when, action.__name__))
        return unsub

    monkeypatch.setattr(ws_pause, "async_track_point_in_time", track)
    monkeypatch.setattr(ws_pause.dt_util, "now", lambda: now)
    monkeypatch.setattr(ws_pause.dt_util, "utcnow", lambda: now.astimezone(UTC))

    websocket = SimpleNamespace(
        paused_until=None, is_connecting=True, async_stop=AsyncMock(), async_connect=MagicMock(return_value=None)
    )

    async def fake_connect(_on_data):
        return None

    websocket.async_connect = MagicMock(side_effect=fake_connect)
    car = Car(SYNTH_VIN)
    client = SimpleNamespace(websocket=websocket, cars={SYNTH_VIN: car}, on_data=object())
    coordinator = SimpleNamespace(client=client, async_request_refresh=AsyncMock())
    hass = _Hass()
    return WsPauseScheduler(hass, coordinator, 0), websocket, car, coordinator, hass, scheduled, unsub


def test_start_inside_the_window_pauses_before_any_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start at 02:00 pauses at once and plans the end for 07:04."""
    now = local(SHANGHAI, 2026, 12, 8, 2, 0)
    scheduler, websocket, car, _, _, scheduled, _ = make_scheduler(monkeypatch, now)
    scheduler.async_start()
    end = local(SHANGHAI, 2026, 12, 8, 7, 4).astimezone(UTC)
    assert websocket.paused_until == end
    assert car.ws_pause_until.value == end
    assert scheduled == [(end, "_async_leave_pause")]


def test_start_outside_the_window_waits_for_the_next_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start at noon only plans tonight's pause."""
    now = local(SHANGHAI, 2026, 12, 8, 12, 0)
    scheduler, websocket, _, _, _, scheduled, _ = make_scheduler(monkeypatch, now)
    scheduler.async_start()
    assert websocket.paused_until is None
    assert scheduled == [(local(SHANGHAI, 2026, 12, 8, 23, 59).astimezone(UTC), "_async_enter_pause")]


def test_enter_and_leave(monkeypatch: pytest.MonkeyPatch) -> None:
    """Entering stops the socket and refreshes over REST; leaving connects once."""
    now = local(SHANGHAI, 2026, 12, 8, 23, 59)
    scheduler, websocket, car, coordinator, hass, scheduled, _ = make_scheduler(monkeypatch, now)

    asyncio.run(scheduler._async_enter_pause(now))  # noqa: SLF001
    until = now.astimezone(UTC) + WS_PAUSE_DURATION
    assert websocket.paused_until == until
    websocket.async_stop.assert_awaited_once()
    coordinator.async_request_refresh.assert_awaited_once()
    assert scheduled[-1] == (until, "_async_leave_pause")

    asyncio.run(scheduler._async_leave_pause(until))  # noqa: SLF001
    assert websocket.paused_until is None
    assert car.ws_pause_until.value is None
    assert websocket.is_connecting is False
    websocket.async_connect.assert_called_once_with(coordinator.client.on_data)
    assert hass.background == ["mbapi2020.ws_pause_resume"]
    assert scheduled[-1][1] == "_async_enter_pause"


def test_stop_cancels_the_pending_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """After unload nothing is scheduled and the socket is not reconnected."""
    now = local(SHANGHAI, 2026, 12, 8, 2, 0)
    scheduler, websocket, _, _, hass, scheduled, unsub = make_scheduler(monkeypatch, now)
    scheduler.async_start()
    scheduler.async_stop()
    unsub.assert_called_once()
    asyncio.run(scheduler._async_leave_pause(now + timedelta(hours=6)))  # noqa: SLF001
    assert len(scheduled) == 1
    websocket.async_connect.assert_not_called()
    assert hass.background == []


# --- client -------------------------------------------------------------------------------


def _client_with_car(paused: bool, *, dataload_complete: bool = True):
    client = make_client(dataload_complete=dataload_complete)
    client.cars[SYNTH_VIN] = Car(SYNTH_VIN)
    client.cars[SYNTH_VIN].has_geofencing = False
    client.websocket = SimpleNamespace(
        account_blocked=False, is_paused=paused, paused_until=UNTIL if paused else None, async_connect=AsyncMock()
    )
    client.webapi = SimpleNamespace(get_car_p2b_data_via_rest=AsyncMock(return_value=object()))
    client._process_rest_vep_update = MagicMock()  # noqa: SLF001
    return client


@pytest.mark.parametrize("paused", [True, False])
def test_rest_poll_only_during_pause(paused: bool) -> None:
    """The coordinator poll fetches the car over REST during the pause only."""
    client = _client_with_car(paused)
    asyncio.run(client.update_poll_states(SYNTH_VIN))
    assert client.webapi.get_car_p2b_data_via_rest.await_count == (1 if paused else 0)


def test_setup_inside_the_pause_loads_over_rest() -> None:
    """Starting inside the pause loads the cars over REST and makes no handshake."""
    client = _client_with_car(True, dataload_complete=False)
    dataload_complete = AsyncMock()
    asyncio.run(client.attempt_connect(dataload_complete))
    client.webapi.get_car_p2b_data_via_rest.assert_awaited_once()
    client.websocket.async_connect.assert_not_called()
    # REST delivered nothing usable here, the entities get created anyway.
    dataload_complete.assert_awaited_once()


def test_setup_inside_the_pause_does_not_fire_dataload_twice() -> None:
    """When the REST path already fired dataload-complete, the pause path does not fire it again."""
    client = _client_with_car(True, dataload_complete=True)
    dataload_complete = AsyncMock()
    asyncio.run(client.attempt_connect(dataload_complete))
    dataload_complete.assert_not_awaited()
