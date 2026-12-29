"""Commands and buttons that let the car take a picture of its surroundings or its interior."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020 import button, client as client_module
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.command_errors import explain_command_error
from custom_components.mbapi2020.const import DOMAIN
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import SYNTH_VIN, make_client

EXTERIOR = "exterior_monitoring_take_picture"
INTERIOR = "interior_monitoring_take_picture"
START = datetime(2026, 12, 29, 20, 0, 30, tzinfo=UTC)
TRANSLATIONS = Path(client_module.__file__).parent / "translations"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Set the time the client sees, shown in UTC."""
    clock = SimpleNamespace(now=START)
    monkeypatch.setattr(client_module.dt_util, "utcnow", lambda: clock.now)
    monkeypatch.setattr(client_module.dt_util, "as_local", lambda value: value)
    return clock


def picture_client(available: bool = True) -> Client:
    """Return a client with a car and a recorded command channel."""
    client = make_client()
    car = Car(SYNTH_VIN)
    car.features = {EXTERIOR.upper(): available, INTERIOR.upper(): available}
    client.cars[SYNTH_VIN] = car
    client.execute_car_command = AsyncMock()
    return client


def take(client: Client, command: str = EXTERIOR) -> None:
    """Request a picture."""
    asyncio.run(getattr(client, command)(SYNTH_VIN))


@pytest.mark.parametrize("command", [EXTERIOR, INTERIOR])
def test_empty_command_is_in_the_message(clock: SimpleNamespace, command: str) -> None:
    """The command has no content, but must survive the serialization."""
    client = picture_client()
    take(client, command)

    sent = client.execute_car_command.await_args.args[0]
    request = type(sent).FromString(sent.SerializeToString()).commandRequest
    assert request.WhichOneof("command") == command
    assert request.vin == SYNTH_VIN
    assert request.request_id


@pytest.mark.parametrize("command", [EXTERIOR, INTERIOR])
def test_missing_capability_is_refused(clock: SimpleNamespace, command: str) -> None:
    """A car without the service gets no command, and the attempt does not count."""
    client = picture_client(available=False)

    with pytest.raises(ServiceValidationError, match="does not accept the command") as raised:
        take(client, command)

    assert SYNTH_VIN not in str(raised.value)
    client.execute_car_command.assert_not_awaited()
    assert not client._picture_requests


def test_five_minutes_between_two_pictures(clock: SimpleNamespace) -> None:
    """The error names the next possible time, rounded up to the minute."""
    client = picture_client()
    take(client)

    clock.now = START + timedelta(minutes=4, seconds=59)
    with pytest.raises(ServiceValidationError, match="possible at 20:06") as raised:
        take(client)
    assert raised.value.translation_key == "picture_limit_reached"
    assert SYNTH_VIN not in str(raised.value)

    clock.now = START + timedelta(minutes=5)
    take(client)
    assert client.execute_car_command.await_count == 2


def test_two_pictures_per_hour(clock: SimpleNamespace) -> None:
    """The third one has to wait until the first one is an hour old."""
    client = picture_client()
    take(client)
    clock.now = START + timedelta(minutes=10)
    take(client)

    clock.now = START + timedelta(minutes=59)
    with pytest.raises(ServiceValidationError, match="possible at 21:01"):
        take(client)

    clock.now = START + timedelta(hours=1)
    take(client)
    clock.now = START + timedelta(minutes=66)
    with pytest.raises(ServiceValidationError, match="possible at 21:11"):
        take(client)
    assert client.execute_car_command.await_count == 3


def test_interior_and_exterior_are_counted_separately(clock: SimpleNamespace) -> None:
    """A picture of the surroundings does not delay one of the interior."""
    client = picture_client()
    take(client, EXTERIOR)
    take(client, INTERIOR)
    assert client.execute_car_command.await_count == 2


def test_command_that_was_not_sent_does_not_count(clock: SimpleNamespace) -> None:
    """Without a connection the next attempt is possible right away."""
    client = picture_client()
    client.execute_car_command.side_effect = HomeAssistantError("no connection")
    with pytest.raises(HomeAssistantError, match="no connection"):
        take(client)

    client.execute_car_command.side_effect = None
    take(client)
    assert client.execute_car_command.await_count == 2


def test_second_call_while_the_first_is_being_sent(clock: SimpleNamespace) -> None:
    """Two calls at the same time send one command."""
    client = picture_client()

    async def _send(message) -> None:
        await asyncio.sleep(0)

    client.execute_car_command.side_effect = _send

    async def _both() -> list:
        return await asyncio.gather(
            *(client.exterior_monitoring_take_picture(SYNTH_VIN) for _ in range(2)), return_exceptions=True
        )

    first, second = asyncio.run(_both())
    assert first is None
    assert isinstance(second, ServiceValidationError)
    assert client.execute_car_command.await_count == 1


@pytest.mark.parametrize(("available", "expected"), [(True, {EXTERIOR, INTERIOR}), (False, set())])
def test_buttons_need_the_capability(monkeypatch: pytest.MonkeyPatch, available: bool, expected: set[str]) -> None:
    """Only a car that accepts the commands gets the buttons, and they call the commands."""
    monkeypatch.setattr(button, "MercedesMEButton", lambda config, **_: config[3])
    coordinator = SimpleNamespace(client=picture_client(available))
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}})
    methods: list[str] = []

    asyncio.run(
        button.async_setup_entry(
            hass, SimpleNamespace(entry_id="entry", options={}), lambda added, _: methods.extend(added)
        )
    )

    assert set(methods) == expected


@pytest.mark.parametrize("language", ["en", "de"])
def test_limit_is_translated(language: str) -> None:
    """The translated message uses the placeholders of the error."""
    texts = json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))
    message = texts["exceptions"]["picture_limit_reached"]["message"]
    assert "{vin}" in message
    assert "{time}" in message


@pytest.mark.parametrize("code", ["5302", "5303", "5305"])
def test_error_texts_do_not_mention_the_alarm(code: str) -> None:
    """The codes are shared by the alarm settings and the picture commands."""
    assert "larm" not in explain_command_error(code)
