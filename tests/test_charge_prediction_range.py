"""The range a car predicts at its max SoC becomes a sensor.

It arrives in charging_prediction_max_soc next to the predicted charge end
time. The field is an int64, so proto3 leaves a range of 0 out: a prediction
without the field is a range of 0. An update without the prediction keeps
the previous value.

The range carries no unit and is always kilometers. The other distances come
in the unit picked in the Mercedes app, so it follows the unit of
rangeelectric and is converted to miles where the car reports miles.
"""

from __future__ import annotations

from custom_components.mbapi2020.client import Client
from custom_components.mbapi2020.const import SENSORS, SensorConfigFields as scf
from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_charging_prediction_status_updates, roundtrip


def _client_with(*messages) -> Client:
    client = make_client()
    for message in messages:
        client._process_vehicle_status_updates(roundtrip(message))
    return client


def _in_miles(message: vehicle_events_pb2.PushMessage) -> vehicle_events_pb2.PushMessage:
    """Let the car report rangeelectric in miles, as with a miles setting in the app."""
    for update in message.vehicle_status_updates.vehicle_status_updates.values():
        update.rangeelectric.unit = vehicle_events_pb2.VehicleAttributeStatus.MILES
    return message


def _range(client: Client):
    return client.cars[SYNTH_VIN].electric.chargingPredictionMaxSocRange


def test_the_predicted_range_becomes_the_sensor_state() -> None:
    """The range in the prediction is reported in kilometers."""
    attribute = _range(_client_with(build_charging_prediction_status_updates(predicted_range=425)))
    assert attribute.value == 425
    assert attribute.display_value == "425"
    assert attribute.unit == "KILOMETERS"


def test_the_range_is_read_without_an_end_time() -> None:
    """When charging ends the car keeps sending the range alone."""
    client = _client_with(
        build_charging_prediction_status_updates(predicted_range=425),
        build_charging_prediction_status_updates(predicted_range=380, predicted_end_time_seconds=None),
    )
    assert _range(client).value == 380


def test_an_update_without_the_prediction_keeps_the_range() -> None:
    """Most partial updates do not mention the attribute and say nothing about it."""
    client = _client_with(
        build_charging_prediction_status_updates(predicted_range=425),
        build_charging_prediction_status_updates(full_update=False, with_prediction=False),
    )
    assert _range(client).value == 425


def test_an_omitted_range_inside_the_prediction_is_zero() -> None:
    """proto3 drops a range of 0; the prediction itself still says it is 0."""
    client = _client_with(
        build_charging_prediction_status_updates(predicted_range=425),
        build_charging_prediction_status_updates(predicted_range=0),
    )
    assert _range(client).value == 0


def test_the_sensor_reads_the_attribute() -> None:
    """The sensor config points at the attribute the parser fills."""
    config = SENSORS["chargingpredictionmaxsocrange"]
    assert config[scf.OBJECT_NAME.value] == "electric"
    assert config[scf.ATTRIBUTE_NAME.value] == "chargingPredictionMaxSocRange"


def test_the_range_follows_a_miles_setting() -> None:
    """A car reporting miles gets the range converted from kilometers."""
    attribute = _range(_client_with(_in_miles(build_charging_prediction_status_updates(predicted_range=425))))
    assert attribute.unit == "MILES"
    assert attribute.value == 264


def test_the_unit_is_remembered_when_rangeelectric_is_missing() -> None:
    """A later update without rangeelectric keeps the unit the car reported before."""
    later = build_charging_prediction_status_updates(predicted_range=100)
    for update in later.vehicle_status_updates.vehicle_status_updates.values():
        update.ClearField("rangeelectric")
    client = _client_with(_in_miles(build_charging_prediction_status_updates(predicted_range=425)), later)
    assert _range(client).unit == "MILES"
    assert _range(client).value == 62
