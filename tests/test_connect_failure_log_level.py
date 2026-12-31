"""A single failed websocket connection is not an error, repeated ones are."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientConnectionError
import pytest

from custom_components.mbapi2020 import websocket as websocket_module
from custom_components.mbapi2020.websocket import Websocket

from .conftest import make_client

LOGGER_NAME = "test_connect_failure"


def run_attempts(monkeypatch: pytest.MonkeyPatch, outcomes: list[Exception | None]) -> Websocket:
    """Run the connect loop, one attempt per outcome: an exception, or None for a connection with a message."""
    socket = Websocket.__new__(Websocket)  # bypass __init__: no hass, no session, no network
    socket._LOGGER = logging.getLogger(LOGGER_NAME)  # noqa: SLF001
    socket._log_event = MagicMock()  # noqa: SLF001
    socket.component_reload_watcher = MagicMock(trigger=AsyncMock())
    socket.is_stopping = False
    socket.ws_connect_retry_counter = 0
    client = make_client()
    client.websocket = socket
    remaining = list(outcomes)

    async def attempt(_session) -> None:
        outcome = remaining.pop(0)
        socket.is_stopping = not remaining
        if outcome is not None:
            raise outcome
        client.on_data(MagicMock(WhichOneof=MagicMock(return_value="debugMessage")))

    socket._websocket_handler = attempt  # noqa: SLF001
    monkeypatch.setattr(websocket_module.asyncio, "sleep", AsyncMock())
    asyncio.run(socket._start_websocket_handler(SimpleNamespace(closed=False)))  # noqa: SLF001
    assert not remaining
    return socket


def logged_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages the connect loop logged as an error."""
    return [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME and r.levelno >= logging.WARNING]


@pytest.mark.parametrize("error", [ClientConnectionError("refused"), TimeoutError()])
def test_single_failure_is_no_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """The next attempt works: nothing for the user, but an entry in the event log."""
    caplog.set_level(logging.DEBUG)

    socket = run_attempts(monkeypatch, [error, None])

    assert logged_errors(caplog) == []
    assert "Could not connect" in caplog.text
    socket._log_event.assert_called_once_with(  # noqa: SLF001
        "connect failed", error=type(error).__name__, retry_in=10
    )


def test_second_failure_in_a_row_is_an_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """From the second failed attempt on, each one is an error."""
    socket = run_attempts(
        monkeypatch, [ClientConnectionError("refused"), TimeoutError(), ClientConnectionError("down")]
    )

    assert logged_errors(caplog) == [
        "Could not connect: TimeoutError, retry in 20 seconds...",
        "Could not connect: down, retry in 40 seconds...",
    ]
    assert socket._log_event.call_count == 3  # noqa: SLF001


def test_failures_with_a_connection_in_between(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A message from the server starts the count again."""
    run_attempts(monkeypatch, [ClientConnectionError("refused"), None, ClientConnectionError("refused"), None])

    assert logged_errors(caplog) == []


def test_unexpected_exception_is_an_error_at_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Other exceptions can point to a bug and are not held back."""
    run_attempts(monkeypatch, [ValueError("bug"), None])

    assert logged_errors(caplog) == ["Other error: bug (ValueError)"]
