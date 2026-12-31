"""State and last event of the interior and the exterior monitoring."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.components.sensor import SensorDeviceClass

from .conftest import REPO_ROOT, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798313086
STATES = {
    "exterior": {
        0: "idle",
        1: "wake_up",
        2: "request_submitted",
        3: "recording",
        4: "announce",
        5: "uploading",
        6: "completed",
        101: "ae_request_denied",
        106: "ae_incapable",
        108: "ae_overruled",
        110: "ae_play_protection_active",
        111: "ae_precondition_missing",
    },
    "interior": {
        0: "idle",
        1: "wake_up",
        2: "recording",
        3: "picture_taken",
        4: "announce",
        5: "uploading",
        6: "completed",
        101: "camera_broken",
        102: "pipeline_error",
        103: "memory_full",
        105: "privacy_mode_active",
        106: "picture_taking_disabled",
        108: "active_burstmode",
        110: "picture_taking_interrupted",
    },
}
NUMBERS = [(side, number, name) for side, states in STATES.items() for number, name in [*states.items(), (99, "99")]]


def create(side: str, sensor: str, state: int = 0, event: int = 0, status: str | None = None, sent: bool = True):
    """Return the sensor of one side after a full update, None if it is not created."""
    key = f"{side}Monitoring{sensor}"
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    if sent:
        monitoring_status = getattr(update, f"{side}_monitoring_status")
        last_event = getattr(update, f"{side}_monitoring_last_event")
        for received in (monitoring_status, last_event):
            received.metadata.timestamp.seconds = TIMESTAMP
            if status:
                received.metadata.status = vehicle_events_pb2.AttributeStatus.Value(status)
        if not status:
            monitoring_status.value = state
            last_event.value.seconds = event
    client._process_vehicle_status_updates(message)
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    entity = _create_sensor_if_eligible(key, SENSORS[key], client.cars[SYNTH_VIN], coordinator, False)
    if entity:
        entity._state = entity._get_car_value(entity._feature_name, entity._object_name, entity._attrib_name, "error")
    return entity


@pytest.mark.parametrize(("side", "number", "name"), NUMBERS)
def test_status(side: str, number: int, name: str) -> None:
    """The state is a name, protobuf leaves out idle and an unknown state stays a number."""
    assert create(side, "Status", state=number).state == name


@pytest.mark.parametrize("side", STATES)
@pytest.mark.parametrize("language", ["en", "de"])
def test_every_status_is_translated(side: str, language: str) -> None:
    """A missing translation would show the internal name."""
    path = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations", f"{language}.json")
    sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]

    assert set(sensors[f"{side}monitoringstatus"]["state"]) == set(STATES[side].values())


@pytest.mark.parametrize("side", STATES)
def test_last_event(side: str) -> None:
    """The time of the last event is a timestamp with a time zone."""
    entity = create(side, "LastEvent", event=TIMESTAMP)

    assert entity.state == "2026-12-26T19:24:46+00:00"
    assert entity.device_class == SensorDeviceClass.TIMESTAMP


@pytest.mark.parametrize("side", STATES)
def test_no_event_so_far(side: str) -> None:
    """A car without an event reports 1970, the sensor is unknown then."""
    assert create(side, "LastEvent").state is None


@pytest.mark.parametrize("side", STATES)
@pytest.mark.parametrize("sensor", ["Status", "LastEvent"])
def test_car_without_monitoring(side: str, sensor: str) -> None:
    """A car that does not have it gets no sensor."""
    assert create(side, sensor, status="VALUE_NOT_AVAILABLE") is None
    assert create(side, sensor, sent=False) is None
