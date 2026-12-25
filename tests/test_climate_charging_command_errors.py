"""Climate, charging and signaling commands raise when they can't be sent.

A log line alone looks like a success in the UI and lets an automation go on.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.client import Client
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import SYNTH_VIN, make_client

NO_TIMERS = (None,) * 12

# command, positional arguments after the VIN
COMMANDS = [
    ("auxheat_configure", (0, 0, 0, 0)),
    ("auxheat_start", ()),
    ("auxheat_stop", ()),
    ("battery_max_soc_configure", (80,)),
    ("charging_break_clocktimer_configure", NO_TIMERS),
    ("hv_battery_start_conditioning", ()),
    ("hv_battery_stop_conditioning", ()),
    ("preconditioning_configure", ()),
    ("preconditioning_configure_seats", (True,)),
    ("preheat_start", ()),
    ("preheat_start_departure_time", (480,)),
    ("preheat_start_immediate", ()),
    ("preheat_stop", ()),
    ("preheat_stop_departure_time", ()),
    ("sigpos_start", ()),
    ("temperature_configure", (21,)),
]


def make_car_client(features: dict[str, bool]) -> Client:
    """Return an offline client with one car and a recorded command channel."""
    client = make_client()
    car = Car(SYNTH_VIN)
    car.features = features
    client.cars[SYNTH_VIN] = car
    client.execute_car_command = AsyncMock()
    return client


@pytest.mark.parametrize(("command", "args"), COMMANDS)
def test_missing_capability_raises(command: str, args: tuple) -> None:
    """A command the car does not support is refused with a message that masks the VIN."""
    client = make_car_client({})

    with pytest.raises(ServiceValidationError, match="not available for this car") as raised:
        asyncio.run(getattr(client, command)(SYNTH_VIN, *args))

    assert SYNTH_VIN not in str(raised.value)
    client.execute_car_command.assert_not_awaited()


def test_unknown_sigpos_type_raises() -> None:
    """An unknown signaling mode is refused."""
    client = make_car_client({"SIGPOS_START": True})

    with pytest.raises(ServiceValidationError, match="Unknown sigpos_type 99"):
        asyncio.run(client.sigpos_start(SYNTH_VIN, sigpos_type=99))


def test_car_without_acoustic_signaling_raises() -> None:
    """The horn button reports a car that only offers light signaling."""
    client = make_car_client({"SIGPOS_START": True})
    client._allowed_sigpos_types = lambda _vin: {"LIGHT_ONLY"}  # noqa: SLF001

    with pytest.raises(ServiceValidationError, match="No acoustic signaling mode"):
        asyncio.run(client.sigpos_start_horn(SYNTH_VIN))


def test_failed_image_download_raises(tmp_path: Path) -> None:
    """Images that can't be written are an error of the action, without the VIN in the message."""
    client = make_car_client({})
    client.webapi = SimpleNamespace(download_images=AsyncMock(return_value=b"zip"))
    client._hass = SimpleNamespace(  # noqa: SLF001
        config=SimpleNamespace(path=lambda *_: str(tmp_path)),
        async_add_executor_job=AsyncMock(side_effect=OSError("disk full")),
    )

    with pytest.raises(HomeAssistantError, match="disk full") as raised:
        asyncio.run(client.download_images(SYNTH_VIN))

    assert SYNTH_VIN not in str(raised.value)
