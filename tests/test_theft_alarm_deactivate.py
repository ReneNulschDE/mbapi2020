"""Command and button that end a theft alarm that is going off."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020 import button
from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import DOMAIN
from homeassistant.exceptions import ServiceValidationError

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

CAPABILITY = "THEFTALARM_STOP"
COMMAND = "theft_alarm_deactivate"


def alarm_client(active: bool | None, available: bool = True) -> Client:
    """Return a client whose car reported the alarm state, None leaves it out."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    if active is not None:
        update.theft_alarm_active.metadata.timestamp.seconds = 1798313086
        update.theft_alarm_active.value = active
    client._process_vehicle_status_updates(message)
    client.cars[SYNTH_VIN].features[CAPABILITY] = available
    client.execute_car_command = AsyncMock()
    return client


@pytest.mark.parametrize("active", [True, False, None])
def test_command_is_sent_whatever_the_known_alarm_state(active: bool | None) -> None:
    """The known state can be outdated. The empty command must survive the serialization."""
    client = alarm_client(active)
    asyncio.run(client.theft_alarm_deactivate(SYNTH_VIN))

    sent = client.execute_car_command.await_args.args[0]
    request = type(sent).FromString(sent.SerializeToString()).commandRequest
    assert request.WhichOneof("command") == "theftalarm_stop"
    assert request.vin == SYNTH_VIN
    assert request.request_id


def test_missing_capability_is_refused() -> None:
    """A car that does not offer the command gets none, even during an alarm."""
    client = alarm_client(True, available=False)
    with pytest.raises(ServiceValidationError, match="does not accept the command") as raised:
        asyncio.run(client.theft_alarm_deactivate(SYNTH_VIN))

    assert SYNTH_VIN not in str(raised.value)
    client.execute_car_command.assert_not_awaited()


@pytest.mark.parametrize("available", [True, False])
def test_button_needs_the_capability(monkeypatch: pytest.MonkeyPatch, available: bool) -> None:
    """The button exists without an active alarm, but only for a car that offers the command."""
    monkeypatch.setattr(button, "MercedesMEButton", lambda config, **_: config[3])
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(client=alarm_client(False, available))}})
    methods: list[str] = []
    asyncio.run(
        button.async_setup_entry(
            hass, SimpleNamespace(entry_id="entry", options={}), lambda added, _: methods.extend(added)
        )
    )
    assert (COMMAND in methods) is available


@pytest.mark.parametrize("language", ["en", "de"])
def test_texts_are_translated(language: str) -> None:
    """Service and button have a text in both languages."""
    path = REPO_ROOT / "custom_components" / "mbapi2020" / "translations" / f"{language}.json"
    texts = json.loads(path.read_text(encoding="utf-8"))
    assert COMMAND in texts["services"]
    assert "btn_theft_alarm_deactivate" in texts["entity"]["button"]
