"""Climate, charging and signaling commands raise when they can't be sent.

A log line alone looks like a success in the UI and lets an automation go on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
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

    with pytest.raises(ServiceValidationError, match="does not accept the command") as raised:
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


def make_image_client(tmp_path: Path, answer: bytes | None) -> Client:
    """Return a client that gets the given answer to the image request."""

    async def run_job(job: Callable[[], None]) -> None:
        job()

    client = make_car_client({})
    client.webapi = SimpleNamespace(download_images=AsyncMock(return_value=answer))
    client._hass = SimpleNamespace(  # noqa: SLF001
        config=SimpleNamespace(path=lambda *_: str(tmp_path / "images")), async_add_executor_job=run_job
    )
    return client


def test_images_are_saved(tmp_path: Path) -> None:
    """A zip file is written, the folder is created when needed."""
    asyncio.run(make_image_client(tmp_path, b"PK zip").download_images(SYNTH_VIN))

    assert (tmp_path / "images" / f"{SYNTH_VIN}.zip").read_bytes() == b"PK zip"


@pytest.mark.parametrize("answer", [None, b"", b'{"code": 404}', b"\n<html>error</html>", b"Not Found"])
def test_missing_images_raise(tmp_path: Path, answer: bytes | None) -> None:
    """Without images nothing is saved and the action fails."""
    with pytest.raises(HomeAssistantError, match="No images received") as raised:
        asyncio.run(make_image_client(tmp_path, answer).download_images(SYNTH_VIN))

    assert SYNTH_VIN not in str(raised.value)
    assert not (tmp_path / "images").exists()


def test_unwritable_images_raise_without_the_vin(tmp_path: Path) -> None:
    """The file name contains the VIN, so it must not end up in the message."""
    (tmp_path / "images" / f"{SYNTH_VIN}.zip").mkdir(parents=True)

    with pytest.raises(HomeAssistantError, match="Can't write the images") as raised:
        asyncio.run(make_image_client(tmp_path, b"PK zip").download_images(SYNTH_VIN))

    assert SYNTH_VIN not in str(raised.value)
