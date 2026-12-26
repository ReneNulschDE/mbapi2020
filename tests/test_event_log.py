"""The event log in the diagnostics report: what it records, and that it does not identify the user."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError
import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import DOMAIN
from custom_components.mbapi2020.diagnostics import async_get_config_entry_diagnostics
from custom_components.mbapi2020.errors import MBAuthError
from custom_components.mbapi2020.event_log import (
    COMMANDS,
    CONNECTION,
    MAX_EVENTS,
    REST,
    TOKEN,
    EventLog,
    async_get_event_log,
    error_code,
    masked_path,
)
from custom_components.mbapi2020.oauth import Oauth
from custom_components.mbapi2020.proto import client_pb2
from custom_components.mbapi2020.webapi import WebApi
from homeassistant.exceptions import HomeAssistantError

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

MASKED_VIN = "W1NKM5BB6VUXXXXXX"
PRIVATE_BODY = '{"code": "403", "errors": ["user@example.com is not allowed"]}'


class FakeSession:
    """An aiohttp session that answers every request with the same response."""

    closed = False

    def __init__(self, status: int = 200, body: str = "", error: Exception | None = None) -> None:
        """Initialize."""
        self._response = SimpleNamespace(status=status, headers={}, text=AsyncMock(return_value=body))
        self._error = error

    def request(self, *args, **kwargs):
        """Return the context manager of the response."""
        return self

    async def __aenter__(self):
        """Return the response."""
        if self._error:
            raise self._error
        return self._response

    async def __aexit__(self, *args) -> None:
        """Do nothing."""


def without_time(events: list[dict]) -> list[dict]:
    """Return the events without their times."""
    return [{key: value for key, value in event.items() if key not in ("time", "last_time")} for event in events]


def test_repeated_events_are_counted() -> None:
    """A request that keeps failing is one entry, with its first and last time."""
    log = EventLog()
    for _ in range(3):
        log.add(REST, "request failed", status=403)
    log.add(REST, "request failed", status=500)

    events = log.as_dict()[REST]

    assert without_time(events) == [
        {"event": "request failed", "status": 403, "count": 3},
        {"event": "request failed", "status": 500},
    ]
    assert "last_time" in events[0]


def test_repeated_cycle_is_counted() -> None:
    """The connection of a parked car is reopened all day, which must not push out what happened before."""
    log = EventLog()
    log.add(CONNECTION, "closed by the server", code=1001)
    for _ in range(500):
        log.add(CONNECTION, "connected")
        log.add(CONNECTION, "no message received", seconds=30)
        log.add(CONNECTION, "closed by the integration")
    log.add(CONNECTION, "connected")

    assert without_time(log.as_dict()[CONNECTION]) == [
        {"event": "closed by the server", "code": 1001},
        {"event": "connected", "count": 500},
        {"event": "no message received", "seconds": 30, "count": 500},
        {"event": "closed by the integration", "count": 500},
        {"event": "connected"},
    ]


def test_changes_of_a_car_are_not_merged() -> None:
    """Each change of the ignition keeps its own time, also when it goes back and forth."""
    log = EventLog()
    for _ in range(3):
        for ignition in ("4", "0"):
            log.add_change(CONNECTION, "vehicle state", "vin", car=MASKED_VIN, ignition=ignition)

    assert len(log.as_dict()[CONNECTION]) == 6


def test_each_category_is_limited_on_its_own() -> None:
    """Many failed requests do not push the connection events out."""
    log = EventLog()
    log.add(CONNECTION, "connected")
    for number in range(MAX_EVENTS + 50):
        log.add(REST, "request failed", status=number)

    assert len(log.as_dict()[REST]) == MAX_EVENTS
    assert len(log.as_dict()[CONNECTION]) == 1


def test_event_log_outlives_a_reload() -> None:
    """A reload builds a new client, which gets the same log; another entry has its own."""
    hass = SimpleNamespace(data={})

    assert async_get_event_log(hass, "entry") is async_get_event_log(hass, "entry")
    assert async_get_event_log(hass, "entry") is not async_get_event_log(hass, "other")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://host/v2/vehicles?locale=de", "/v2/vehicles"),
        (f"https://host/v1/vehicle/{SYNTH_VIN}/capabilities/commands", "/v1/vehicle/*/capabilities/commands"),
        ("https://host/v1/user/me@example.com", "/v1/user/*"),
        ("https://host/v2/transactions/charging?year=2026&month=12", "/v2/transactions/charging?month=12"),
        ("https://host/v2/vehicles?month=me@example.com", "/v2/vehicles"),
    ],
)
def test_masked_path(url: str, expected: str) -> None:
    """The request stays recognizable without the car or the account."""
    assert masked_path(url) == expected


def test_error_code_ignores_free_text() -> None:
    """Only something that looks like a code is taken from a response."""
    assert error_code({"error": "invalid_grant", "error_description": "secret"}) == "invalid_grant"
    assert error_code({"code": 403}) == "403"
    assert error_code({"code": "user@example.com is not allowed"}) is None
    assert error_code([]) is None


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        (FakeSession(403, ""), {"status": 403, "empty_response": True}),
        (FakeSession(403, PRIVATE_BODY), {"status": 403, "error_code": "403", "empty_response": False}),
        (FakeSession(error=ClientConnectionError()), {"error": "ClientConnectionError"}),
    ],
)
def test_failed_rest_request(session: FakeSession, expected: dict) -> None:
    """A failed request is recorded with its status, without the response text."""
    api = WebApi.__new__(WebApi)
    api._session = session
    api._region = "Europe"
    api._oauth = SimpleNamespace(async_get_cached_token=AsyncMock(return_value={"access_token": "a"}))
    api._app_version = SimpleNamespace(async_refresh=AsyncMock(), apply_webapi_headers=lambda headers: headers)
    api.session_id = "session"
    api.event_log = EventLog()

    asyncio.run(api._request("get", "", url=f"https://host/v1/vehicle/{SYNTH_VIN}/x", ignore_errors=True))

    assert without_time(api.event_log.as_dict()[REST]) == [
        {"event": "request failed", "request": "/v1/vehicle/*/x", **expected}
    ]


def test_failed_token_request() -> None:
    """The reason of a rejected refresh token is recorded, the rest of the response is not."""
    oauth = Oauth.__new__(Oauth)
    oauth._session = FakeSession(400, '{"error": "invalid_grant", "error_description": "secret"}')
    oauth.event_log = EventLog()

    with pytest.raises(MBAuthError):
        asyncio.run(oauth._async_request("post", "https://host/as/token.oauth2"))

    assert without_time(oauth.event_log.as_dict()[TOKEN]) == [
        {
            "event": "request failed",
            "request": "/as/token.oauth2",
            "status": 400,
            "error_code": "invalid_grant",
            "empty_response": False,
        }
    ]


def make_expired_oauth(refresh: AsyncMock) -> Oauth:
    """Return an Oauth with an expired token and this answer to the token request."""
    oauth = Oauth.__new__(Oauth)
    oauth._session = None
    oauth._region = "Europe"
    oauth._sessionid = "session"
    oauth._device_guid = "guid"
    oauth._config_entry = None
    oauth._app_version = SimpleNamespace(async_refresh=AsyncMock(), apply_oauth_headers=lambda headers: headers)
    oauth._get_token_lock = asyncio.Lock()
    oauth._async_request = refresh
    oauth.token = {"expires_at": 0, "refresh_token": "secret"}
    oauth.event_log = EventLog()
    return oauth


@pytest.mark.parametrize("error", [None, ClientConnectionError(), TimeoutError()])
def test_token_refresh(error: Exception | None) -> None:
    """A refresh is recorded with its result, never with a token."""
    answer = {"access_token": "secret", "expires_in": 7200}
    oauth = make_expired_oauth(AsyncMock(return_value=answer, side_effect=error))

    if error:
        with pytest.raises(type(error)):
            asyncio.run(oauth.async_get_cached_token())
        expected = {"event": "refresh failed", "error": type(error).__name__}
    else:
        asyncio.run(oauth.async_get_cached_token())
        expected = {"event": "refreshed"}

    assert without_time(oauth.event_log.as_dict()[TOKEN]) == [expected]


@pytest.mark.parametrize("error", [None, HomeAssistantError("no connection")])
def test_command(error: Exception | None) -> None:
    """A command is recorded with its name, never with its content such as the PIN."""
    client = make_client()
    client.websocket = SimpleNamespace(connection_state="connected", call=AsyncMock(side_effect=error))
    message = client_pb2.ClientMessage()
    message.commandRequest.vin = SYNTH_VIN
    message.commandRequest.doors_unlock.pin = "4711"

    if error:
        with pytest.raises(HomeAssistantError):
            asyncio.run(client.execute_car_command(message))
    else:
        asyncio.run(client.execute_car_command(message))

    expected = {"event": "sent", "car": MASKED_VIN, "command": "doors_unlock"}
    if error:
        expected |= {"event": "not sent", "error": "HomeAssistantError"}
    assert without_time(client.event_log.as_dict()[COMMANDS]) == [expected]


def test_vehicle_state_is_recorded_on_a_change() -> None:
    """The ignition and online state are recorded once, not with every message."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    for attribute in (update.ignitionstate, update.vehicle_data_connection_state):
        attribute.metadata.timestamp.seconds = 1764633600
    update.ignitionstate.value = 4
    update.vehicle_data_connection_state.value = 1

    client._process_vehicle_status_updates(message)
    client._process_vehicle_status_updates(message)
    update.ignitionstate.value = 0
    client._process_vehicle_status_updates(message)

    assert without_time(client.event_log.as_dict()[CONNECTION]) == [
        {"event": "vehicle state", "car": MASKED_VIN, "ignition": "4", "online": "1"},
        {"event": "vehicle state", "car": MASKED_VIN, "ignition": "0", "online": "1"},
    ]


def test_events_are_in_the_diagnostics_report() -> None:
    """The report holds the events and the state of the connection."""
    websocket = SimpleNamespace(connection_state="connected", account_blocked=False, paused_until=None)
    client = SimpleNamespace(cars={SYNTH_VIN: Car(SYNTH_VIN)}, websocket=websocket)
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(client=client)}})
    async_get_event_log(hass, "entry").add(TOKEN, "refreshed")
    entry = SimpleNamespace(entry_id="entry", as_dict=dict, options={}, data={})

    report = asyncio.run(async_get_config_entry_diagnostics(hass, entry))

    assert report["connection"] == {"state": "connected", "account_blocked": False}
    # Not redacted: "token" is a category here, not a secret
    assert without_time(report["events"][TOKEN]) == [{"event": "refreshed"}]
