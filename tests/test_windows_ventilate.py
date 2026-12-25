"""Ventilating the windows sends WindowsVentilate with the security PIN.

The PIN given to the service wins over the stored one. Without either, or
without the WINDOWS_VENTILATE capability, the call is refused. The button cannot
ask for a PIN, so it refuses with a clear message when none is stored.
"""

from __future__ import annotations

import asyncio

import pytest

from custom_components.mbapi2020.button import MercedesMEButton
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import BUTTONS, CONF_PIN
from custom_components.mbapi2020.proto import client_pb2
from homeassistant.exceptions import ServiceValidationError

from .conftest import make_client
from .fixtures.build import SYNTH_VIN


def _client(stored_pin: str | None = "1234", available: bool = True) -> tuple[Client, list[client_pb2.ClientMessage]]:
    client = make_client()
    if stored_pin is not None:
        client.config_entry.options[CONF_PIN] = stored_pin
    car = Car(SYNTH_VIN)
    car.features = {"WINDOWS_VENTILATE": available}
    client.cars[SYNTH_VIN] = car

    sent: list[client_pb2.ClientMessage] = []

    async def _capture(message) -> None:
        decoded = client_pb2.ClientMessage()
        decoded.ParseFromString(message.SerializeToString())
        sent.append(decoded)

    client.execute_car_command = _capture  # type: ignore[method-assign]
    return client, sent


def test_ventilate_sends_the_stored_pin() -> None:
    """Without a PIN in the call the stored one is used."""
    client, sent = _client()
    asyncio.run(client.windows_ventilate(SYNTH_VIN))
    assert len(sent) == 1
    assert sent[0].commandRequest.WhichOneof("command") == "windows_ventilate"
    assert sent[0].commandRequest.windows_ventilate.pin == "1234"
    assert sent[0].commandRequest.vin == SYNTH_VIN


def test_ventilate_prefers_the_pin_of_the_call() -> None:
    """A PIN given to the service overrides the stored one."""
    client, sent = _client()
    asyncio.run(client.windows_ventilate(SYNTH_VIN, "9876"))
    assert sent[0].commandRequest.windows_ventilate.pin == "9876"


def test_ventilate_without_any_pin_sends_nothing() -> None:
    """No PIN given and none stored: the command is not sent."""
    client, sent = _client(stored_pin=None)
    with pytest.raises(ServiceValidationError, match="PIN"):
        asyncio.run(client.windows_ventilate(SYNTH_VIN, "  "))
    assert sent == []


def test_ventilate_without_the_capability_sends_nothing() -> None:
    """A car that does not offer WINDOWS_VENTILATE gets no command and a ServiceValidationError."""
    client, sent = _client(available=False)
    with pytest.raises(ServiceValidationError, match="Can't ventilate the windows"):
        asyncio.run(client.windows_ventilate(SYNTH_VIN))
    assert sent == []


def test_button_without_a_stored_pin_refuses() -> None:
    """The button raises instead of failing silently when no PIN is stored."""
    client, sent = _client(stored_pin=None)
    button = MercedesMEButton.__new__(MercedesMEButton)  # bypass __init__: no hass
    button._sensor_config = BUTTONS["btn_windows_ventilate"]
    button._coordinator = type("Coordinator", (), {"client": client})()
    button._vin = SYNTH_VIN
    button._car = client.cars[SYNTH_VIN]
    with pytest.raises(ServiceValidationError, match="PIN"):
        asyncio.run(button.async_press())
    assert sent == []
