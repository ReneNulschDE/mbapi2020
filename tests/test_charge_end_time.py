"""The charge end time follows the car, including when the car stops predicting one.

CLA 2025 and newer cars have no endofchargetime attribute. Their charge end
time is a Timestamp inside charging_prediction_max_soc, and when charging ends
the car keeps sending that attribute but drops the Timestamp from it. Being a
message field it has explicit presence, so that is a statement and not an
elided proto3 default - the sensor has to follow it rather than keep showing a
charge end time that has already passed.

The distinction these tests pin is between the attribute arriving without the
timestamp and the attribute not arriving at all: only the first says anything.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible
from homeassistant.const import STATE_UNKNOWN

from .conftest import make_client
from .fixtures.build import (
    SYNTH_VIN,
    build_charging_prediction_status_updates,
    build_vep_combustion_updates,
    build_vep_endofchargetime_updates,
    roundtrip,
)


def _client_with(*messages) -> Client:
    """Feed a sequence of VSU messages to one client, in order."""
    client = make_client()
    for message in messages:
        client._process_vehicle_status_updates(roundtrip(message))
    return client


def _end_of_charge(client: Client):
    return client.cars[SYNTH_VIN].electric.endofchargetime


def test_the_predicted_end_time_becomes_the_sensor_state() -> None:
    """A prediction in the message is reported as an aware ISO 8601 timestamp."""
    attribute = _end_of_charge(_client_with(build_charging_prediction_status_updates()))

    assert attribute.display_value == "2026-10-13T12:52:24+00:00"
    assert attribute.value.tzinfo is not None


def test_a_partial_update_that_drops_the_prediction_clears_the_state() -> None:
    """The regression: charging ends on a partial update, and the state has to follow.

    The car sends charging_prediction_max_soc with only the range left in it
    in the same partial update that reports CHARGINGSTATUS_NO_CHARGING. Full
    updates can be hours apart, so waiting for one left the sensor pointing at
    a charge end time in the future that the car had already abandoned.
    """
    client = _client_with(
        build_charging_prediction_status_updates(),
        build_charging_prediction_status_updates(full_update=False, predicted_end_time_seconds=None),
    )

    assert _end_of_charge(client).display_value == STATE_UNKNOWN


def test_a_partial_update_without_the_attribute_keeps_the_state() -> None:
    """Most partial updates do not mention the attribute, and say nothing about it.

    Resetting on those would wipe a perfectly good prediction on the next
    unrelated message about the doors or the odometer.
    """
    client = _client_with(
        build_charging_prediction_status_updates(),
        build_charging_prediction_status_updates(full_update=False, with_prediction=False),
    )

    assert _end_of_charge(client).display_value == "2026-10-13T12:52:24+00:00"


def test_a_full_update_without_the_attribute_still_creates_the_entity() -> None:
    """A full update that mentions neither attribute means the car reports no charge end time.

    The entity has to exist all the same, so a car that can be charged but
    never sends either attribute does not silently lack the sensor.
    """
    client = _client_with(
        build_charging_prediction_status_updates(full_update=True, with_prediction=False),
    )

    assert _end_of_charge(client).display_value == STATE_UNKNOWN
    assert _create_sensor(client) is not None


def test_the_legacy_attribute_wins_over_an_empty_prediction() -> None:
    """Older cars send an empty charging_prediction_max_soc next to endofchargetime.

    Their value comes from the legacy minutes-after-midnight attribute, so the
    empty prediction must not reset them to unknown.
    """
    client = _client_with(
        build_charging_prediction_status_updates(
            full_update=True,
            predicted_end_time_seconds=None,
            endofchargetime_minutes=18 * 60 + 30,
        ),
    )
    attribute = _end_of_charge(client)

    assert attribute.display_value != STATE_UNKNOWN
    # The legacy attribute is a wall clock time, anchored in the timezone Home
    # Assistant is configured for, so the offset depends on that setting and
    # only the local time itself can be asserted.
    assert (attribute.value.hour, attribute.value.minute) == (18, 30)
    assert attribute.value.tzinfo is not None


# Older cars: endofchargetime in minutes after midnight, sent over VEP. While
# the car is not charging it sends the attribute without a value and with a
# status that says why (issue #515). That has to clear the sensor quietly.


def _vep_client_with(*messages) -> Client:
    """Feed a sequence of VEP messages to one client, in order."""
    client = make_client()
    for message in messages:
        client._process_vep_updates(roundtrip(message))
    return client


@pytest.mark.parametrize("status", [1, 3, 4])
def test_a_legacy_attribute_without_value_clears_the_state(status: int, caplog: pytest.LogCaptureFixture) -> None:
    """Not received, invalid and not available all mean: no charge end time, and no warning."""
    caplog.set_level(logging.DEBUG)
    client = _vep_client_with(
        build_vep_endofchargetime_updates(),
        build_vep_endofchargetime_updates(full_update=False, minutes=None, weekday=None, status=status),
    )
    attribute = _end_of_charge(client)

    assert attribute.display_value == STATE_UNKNOWN
    assert attribute.retrievalstatus == status
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_a_legacy_attribute_with_value_sets_the_state() -> None:
    """The charging case keeps working: the wall clock time becomes the state."""
    attribute = _end_of_charge(_vep_client_with(build_vep_endofchargetime_updates()))

    assert attribute.display_value != STATE_UNKNOWN
    assert (attribute.value.hour, attribute.value.minute) == (18, 30)


def test_a_valid_legacy_attribute_without_value_keeps_the_state(caplog: pytest.LogCaptureFixture) -> None:
    """A VALID status without a value is unexpected: keep the state and log it at debug only."""
    caplog.set_level(logging.DEBUG)
    client = _vep_client_with(
        build_vep_endofchargetime_updates(),
        build_vep_endofchargetime_updates(full_update=False, minutes=None, weekday=None),
    )

    assert (_end_of_charge(client).value.hour, _end_of_charge(client).value.minute) == (18, 30)
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert any("endofChargeTime value is None" in record.getMessage() for record in caplog.records)


# Cars that can't be charged (issue #600)


def _create_sensor(client: Client, key: str = "endofchargetime"):
    """Return the sensor the integration creates for the car, None without one."""
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    return _create_sensor_if_eligible(key, SENSORS[key], client.cars[SYNTH_VIN], coordinator)


def test_a_combustion_car_gets_no_sensor() -> None:
    """A car without a battery to charge sends no charge end time, and never will."""
    client = _vep_client_with(build_vep_combustion_updates())

    assert _create_sensor(client) is None
    assert _create_sensor(client, "soc") is None
    assert _create_sensor(client, "tanklevelpercent") is not None


def test_a_combustion_car_sending_vsu_gets_no_sensor() -> None:
    """The newer message type names the status instead of numbering it."""
    message = build_charging_prediction_status_updates(full_update=True, with_prediction=False)
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    for attribute in (update.soc, update.rangeelectric):
        attribute.ClearField("value")
        attribute.metadata.status = vehicle_events_pb2.AttributeStatus.Value("VALUE_NOT_AVAILABLE")

    assert _create_sensor(_client_with(message)) is None


@pytest.mark.parametrize("attribute", ["soc", "chargingstatus"])
@pytest.mark.parametrize("status", [0, 1, 3])
def test_one_charging_attribute_is_enough(attribute: str, status: int) -> None:
    """Only not available rules a car out, a value that is missing right now does not."""
    message = build_vep_combustion_updates()
    received = message.vepUpdates.updates[SYNTH_VIN].attributes[attribute]
    received.timestamp = 1798313086
    received.status = status

    assert _end_of_charge(_vep_client_with(message)).display_value == STATE_UNKNOWN


def test_the_state_of_charge_of_an_earlier_message_counts() -> None:
    """A partial update with an empty prediction rarely repeats the state of charge."""
    first = build_charging_prediction_status_updates(full_update=False, with_prediction=False)
    second = build_charging_prediction_status_updates(full_update=False, predicted_end_time_seconds=None)
    second.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN].ClearField("soc")

    assert _end_of_charge(_client_with(first, second)).display_value == STATE_UNKNOWN
