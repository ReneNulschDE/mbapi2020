"""Tests for the vehicle connection diagnostic sensor (tcuConnectionStateLowChannel)."""

from __future__ import annotations

from google.protobuf.json_format import MessageToDict

from custom_components.mbapi2020.const import SENSORS, SensorConfigFields as scf
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.vsu_helper import normalize_vsu_car
from homeassistant.const import EntityCategory

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_vehicle_status_updates

_TIMESTAMP = 1780591500


def _connection_states(tcu_state: int | None) -> vehicle_events_pb2.PushMessage:
    """Build a VSU message carrying the two connection state attributes."""
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    if tcu_state is not None:
        update.tcu_connection_state_low_channel.value = tcu_state
    update.tcu_connection_state_low_channel.metadata.timestamp.seconds = _TIMESTAMP
    # CONNECTED is 1; DISCONNECTED is the proto3 default 0 and is omitted on the wire.
    update.vehicle_data_connection_state.metadata.timestamp.seconds = _TIMESTAMP
    return message


def test_unplanned_disconnect_is_normalized_to_its_proto_number() -> None:
    """The enum string from MessageToJson maps back to its proto number."""
    message = _connection_states(4)
    vsu_car = MessageToDict(
        message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN],
        preserving_proto_field_name=True,
    )

    attrs = normalize_vsu_car(vsu_car)["attributes"]

    assert attrs["tcuConnectionStateLowChannel"]["value"] == 4


def test_omitted_default_values_are_synthesized_as_zero() -> None:
    """A timestamped entry without value means UNKNOWN / DISCONNECTED, not "keep the old value"."""
    message = _connection_states(None)
    vsu_car = MessageToDict(
        message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN],
        preserving_proto_field_name=True,
    )

    attrs = normalize_vsu_car(vsu_car)["attributes"]

    assert attrs["tcuConnectionStateLowChannel"]["value"] == 0
    assert attrs["vehicleDataConnectionState"]["value"] == 0


def test_client_stores_the_connection_state_on_the_car() -> None:
    """The VSU parser puts the connection state into the odometer group the sensor reads."""
    client = make_client()

    client._process_vehicle_status_updates(_connection_states(4))

    odometer = client.cars[SYNTH_VIN].odometer
    assert odometer.tcuConnectionStateLowChannel.value == 4
    assert odometer.vehicleDataConnectionState.value == 0


def test_sensor_definition_is_a_diagnostic_sensor_on_the_odometer_group() -> None:
    """The sensor reads the attribute from the odometer group and is a diagnostic entity."""
    config = SENSORS["tcuConnectionStateLowChannel"]

    assert config[scf.OBJECT_NAME.value] == "odometer"
    assert config[scf.ATTRIBUTE_NAME.value] == "tcuConnectionStateLowChannel"
    assert config[scf.ENTITY_CATEGORY.value] == EntityCategory.DIAGNOSTIC
    assert "vehicleDataConnectionState" in config[scf.EXTENDED_ATTRIBUTE_LIST.value]
