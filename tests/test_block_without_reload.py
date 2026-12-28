"""After a short 429 block the working connection stays open instead of being replaced by a reload."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiohttp import WSServerHandshakeError
import pytest

from custom_components.mbapi2020 import websocket as websocket_module
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.event_log import EventLog
from custom_components.mbapi2020.websocket import Websocket

from .fixtures.build import build_vehicle_status_updates

START = 1_798_300_000.0


class Account:
    """A real websocket object with a scripted server and clock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Create the websocket without a connection."""
        self.now = START
        monkeypatch.setattr(websocket_module.time, "time", lambda: self.now)
        self.reload = MagicMock()
        self.login = AsyncMock()
        entry = SimpleNamespace(entry_id="entry", data={"username": "user", "password": "secret"})
        hass = SimpleNamespace(config_entries=SimpleNamespace(async_schedule_reload=self.reload))
        oauth = SimpleNamespace(_config_entry=entry, async_login_new=self.login)
        self.socket = Websocket(hass, oauth, "Europe", session_id="session")
        self.socket.event_log = EventLog()
        self.socket.component_reload_watcher = SimpleNamespace(trigger=AsyncMock())
        self.client = Client.__new__(Client)
        self.client.websocket = self.socket
        self.client._process_vehicle_status_updates = MagicMock()  # noqa: SLF001
        self.socket._on_data_received = self.client.on_data  # noqa: SLF001
        self.socket.call = AsyncMock()
        self.monkeypatch = monkeypatch

    async def refuse(self, times: int = 1, seconds: int = 12) -> None:
        """Let the server answer with 429 this many times."""
        left = times

        async def connect(_session) -> None:
            raise WSServerHandshakeError(MagicMock(), (), status=429, message="Invalid response status")

        async def sleep(_seconds) -> None:
            nonlocal left
            left -= 1
            self.now += seconds
            self.socket.is_stopping = left == 0

        self.socket._websocket_handler = connect  # noqa: SLF001
        with self.monkeypatch.context() as patch:
            patch.setattr(websocket_module.asyncio, "sleep", sleep)
            await self.socket._start_websocket_handler(SimpleNamespace(closed=False))  # noqa: SLF001
        self.socket.is_stopping = False

    async def receive(self) -> None:
        """Process one message with car data in the real queue handler."""
        self.socket._queue.put_nowait(build_vehicle_status_updates().SerializeToString())  # noqa: SLF001
        self.socket._queue.put_nowait(self.socket._queue_shutdown_sentinel)  # noqa: SLF001
        await self.socket._queue_handler()  # noqa: SLF001

    async def check(self) -> None:
        """Run the check that follows 30 seconds after a connection attempt."""
        self.now += 30
        await self.socket._blocked_account_reload_check()  # noqa: SLF001


def run(monkeypatch: pytest.MonkeyPatch, scenario) -> Account:
    """Run the scenario in an event loop and return the account."""

    async def main() -> Account:
        account = Account(monkeypatch)
        await scenario(account)
        return account

    return asyncio.run(main())


def test_short_block_keeps_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """The new login helped at once: no reload, and the block is over for commands and polling."""

    async def scenario(account: Account) -> None:
        await account.receive()
        await account.refuse()
        assert account.socket.account_blocked is True
        await account.receive()
        await account.check()

    account = run(monkeypatch, scenario)

    account.login.assert_awaited_once()
    account.reload.assert_not_called()
    assert account.socket.account_blocked is False
    assert account.socket.ws_blocked_connection_error_logged is False


def test_second_block_is_handled_like_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same websocket object now lives longer than one block."""

    async def scenario(account: Account) -> None:
        await account.receive()
        for _ in range(2):
            account.socket._relogin_429_attempts = 0  # noqa: SLF001 - reset by a successful connect
            await account.refuse()
            await account.receive()
            await account.check()
            account.now += 18 * 3600

    account = run(monkeypatch, scenario)

    assert account.login.await_count == 2
    account.reload.assert_not_called()


def test_start_during_a_block_still_reloads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without car data before the block some entities can be missing."""

    async def scenario(account: Account) -> None:
        await account.refuse()
        await account.receive()
        await account.check()

    run(monkeypatch, scenario).reload.assert_called_once_with("entry")


def test_long_block_still_reloads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The car data can be outdated."""

    async def scenario(account: Account) -> None:
        await account.receive()
        await account.refuse(times=4, seconds=100)
        await account.receive()
        await account.check()

    run(monkeypatch, scenario).reload.assert_called_once_with("entry")


def test_earlier_connection_problem_does_not_end_the_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message after a network problem was once taken as the end of a block that came hours later."""

    async def scenario(account: Account) -> None:
        account.socket.ws_connect_retry_counter = 1
        await account.receive()
        assert account.socket.ws_connect_retry_counter_reseted is True
        await account.refuse()
        await account.check()

    account = run(monkeypatch, scenario)

    account.reload.assert_not_called()
    assert account.socket.account_blocked is True
