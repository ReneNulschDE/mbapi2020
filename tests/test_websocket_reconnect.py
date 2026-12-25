"""Regression tests for websocket reconnects after an aborted handshake."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020 import websocket as websocket_module
from custom_components.mbapi2020.websocket import Websocket
from homeassistant.exceptions import HomeAssistantError


def make_socket(monkeypatch: pytest.MonkeyPatch, handler) -> Websocket:
    """Build a websocket whose handler task runs the given coroutine function."""
    socket = Websocket.__new__(Websocket)  # bypass __init__: no hass, no session, no network
    socket._LOGGER = MagicMock()  # noqa: SLF001
    socket._hass = SimpleNamespace(bus=SimpleNamespace(async_listen_once=MagicMock()))  # noqa: SLF001
    socket.ha_stop_handler = None
    socket.is_connecting = False
    socket.paused_until = None
    socket.is_stopping = False
    socket._connect_internal_active_count = 0  # noqa: SLF001
    socket._queue_task = None  # noqa: SLF001
    socket._websocket_task = None  # noqa: SLF001
    socket._on_data_received = None  # noqa: SLF001
    socket._start_queue_handler = AsyncMock()  # noqa: SLF001
    socket._start_websocket_handler = handler  # noqa: SLF001
    socket._cleanup_tasks = AsyncMock()  # noqa: SLF001
    monkeypatch.setattr(websocket_module, "async_get_clientsession", lambda *_: MagicMock())
    return socket


def test_reconnect_after_handler_cancelled_before_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    """A handler cancelled while waiting after a 429 must not block the next connect."""
    calls = 0

    async def handler(_session) -> None:
        nonlocal calls
        calls += 1
        socket.is_connecting = True  # set by _websocket_handler before ws_connect
        raise asyncio.CancelledError  # cancelled by async_stop during the retry sleep

    socket = make_socket(monkeypatch, handler)

    async def run() -> None:
        await socket._async_connect_internal()  # noqa: SLF001
        await socket._async_connect_internal()  # noqa: SLF001

    asyncio.run(run())

    assert calls == 2
    assert socket.is_connecting is False


def test_concurrent_connect_is_still_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """While one connect is running, a second call returns at once."""
    calls = 0
    gate: dict[str, asyncio.Event] = {}

    async def handler(_session) -> None:
        nonlocal calls
        calls += 1
        await gate["open"].wait()

    socket = make_socket(monkeypatch, handler)

    async def run() -> None:
        gate["open"] = asyncio.Event()
        first = asyncio.create_task(socket._async_connect_internal())  # noqa: SLF001
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await socket._async_connect_internal()  # noqa: SLF001
        assert socket.is_connecting is True
        gate["open"].set()
        await first

    asyncio.run(run())

    assert calls == 1
    assert socket.is_connecting is False


def test_command_without_any_connection_names_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the first connect there is no connection object, which must not surface as an AttributeError."""
    socket = make_socket(monkeypatch, AsyncMock())
    socket._unloaded = False  # noqa: SLF001
    socket._connection = None  # noqa: SLF001
    socket._watchdog = MagicMock(trigger=AsyncMock())  # noqa: SLF001
    socket._set_watchdog_timeout = MagicMock()  # noqa: SLF001
    socket.async_connect = AsyncMock()
    monkeypatch.setattr(websocket_module.asyncio, "sleep", AsyncMock())

    with pytest.raises(HomeAssistantError, match="connection is not active"):
        asyncio.run(socket.call(b"command", car_command=True))
