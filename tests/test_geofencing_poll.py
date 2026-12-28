"""Tests for how often the geofencing events of a car are requested."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020 import client as client_module
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import UPDATE_INTERVAL

from .conftest import SYNTH_VIN, make_client

START = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
EVENT = {"type": "LEAVE", "time": 1791296971, "snapshot": {"name": "Home"}}


class Poller:
    """Poll one car with a clock the test controls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer) -> None:
        """Create a client whose geofencing request returns answer."""
        self.now = START
        self.request = AsyncMock(return_value=answer)
        self.client = make_client()
        self.car = self.client.cars[SYNTH_VIN] = Car(SYNTH_VIN)
        self.client.websocket = None
        self.client.webapi = SimpleNamespace(get_car_geofencing_violations=self.request)
        monkeypatch.setattr(client_module.dt_util, "utcnow", lambda: self.now)

    def run(self, duration: timedelta) -> int:
        """Poll at the coordinator interval for duration and return the number of requests."""
        before = self.request.await_count
        end = self.now + duration
        while self.now < end:
            asyncio.run(self.client.update_poll_states(SYNTH_VIN))
            self.now += UPDATE_INTERVAL
        return self.request.await_count - before


def test_every_poll_asks_while_there_are_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """A car with events is asked on every poll and shows the latest event."""
    poller = Poller(monkeypatch, [{**EVENT, "type": "ENTER"}, EVENT])
    assert poller.run(timedelta(hours=1)) == 20
    assert poller.car.geofence_events.last_event_type.value == "LEAVE"
    assert poller.car.geofence_events.last_event_zone.value == "Home"


@pytest.mark.parametrize(
    ("answer", "interval"),
    [
        ([], timedelta(hours=1)),
        (None, timedelta(hours=24)),
        ({"code": 403, "errors": []}, timedelta(hours=24)),
    ],
    ids=["empty list", "refused", "refused with a JSON body"],
)
def test_two_answers_without_an_event_slow_the_requests_down(
    monkeypatch: pytest.MonkeyPatch, answer, interval: timedelta
) -> None:
    """Two requests at the start, then one per interval instead of none."""
    poller = Poller(monkeypatch, answer)
    assert poller.run(2 * UPDATE_INTERVAL) == 2
    assert poller.run(interval - UPDATE_INTERVAL) == 0
    assert poller.run(interval) == 1
    assert poller.run(interval) == 1


def test_first_event_brings_back_the_normal_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first event after empty answers is found and the requests are frequent again."""
    poller = Poller(monkeypatch, [])
    poller.run(timedelta(minutes=30))
    poller.request.return_value = [EVENT]
    poller.run(timedelta(hours=1))
    assert poller.car.geofence_events.last_event_type.value == "LEAVE"
    assert poller.run(timedelta(hours=1)) == 20


def test_an_outage_does_not_slow_down_a_car_with_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connection errors (an empty list) keep the known event and the polling."""
    poller = Poller(monkeypatch, [EVENT])
    poller.run(UPDATE_INTERVAL)
    poller.request.return_value = []
    assert poller.run(timedelta(hours=1)) == 20
    assert poller.car.geofence_events.last_event_type.value == "LEAVE"


def test_a_refusal_slows_down_a_car_with_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused car with an event is asked hourly, not daily, and keeps the event."""
    poller = Poller(monkeypatch, [EVENT])
    poller.run(UPDATE_INTERVAL)
    poller.request.return_value = None
    assert poller.run(2 * UPDATE_INTERVAL) == 2
    assert poller.run(timedelta(hours=3)) == 3
    assert poller.car.geofence_events.last_event_type.value == "LEAVE"
