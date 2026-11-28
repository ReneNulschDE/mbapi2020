"""Known but undefined VSU attributes are logged at DEBUG, everything else still warns.

The backend sends VehicleStatusUpdate fields 278-281 for every car, so far
without a value. Their names are not known, so they stay undefined, and
warning about them on every start would only hide new findings.
"""

from __future__ import annotations

import logging

import pytest

from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.proto_diag import reset_seen_unknown_fields, warn_on_unknown_fields_from_bytes

from .fixtures.build import SYNTH_VIN

# Status VALUE_NOT_RECEIVED, unit 1, no value - the shape seen for 278-281.
_PAYLOAD = bytes.fromhex("12100a0c08c6bd86cc061080f49fc40210011801")


@pytest.fixture(autouse=True)
def _forget_previous_findings():
    """Each test starts with an empty dedup set."""
    reset_seen_unknown_fields()
    yield
    reset_seen_unknown_fields()


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _push_with_vsu_field(number: int) -> bytes:
    """Return a PushMessage whose one car carries an undefined field `number`."""
    update = vehicle_events_pb2.VehicleStatusUpdate()
    update.MergeFromString(_varint(number << 3 | 2) + _varint(len(_PAYLOAD)) + _PAYLOAD)
    message = vehicle_events_pb2.PushMessage()
    message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN].CopyFrom(update)
    return message.SerializeToString()


@pytest.mark.parametrize("number", [278, 279, 280, 281])
def test_known_undefined_fields_stay_debug(caplog, number: int) -> None:
    """Fields 278-281 are still found, but never as a warning."""
    with caplog.at_level(logging.DEBUG):
        found = warn_on_unknown_fields_from_bytes(
            _push_with_vsu_field(number), vehicle_events_pb2.PushMessage.DESCRIPTOR, label="vehicle_status_updates"
        )
    assert found == 1
    records = [record for record in caplog.records if f"field={number}" in record.getMessage()]
    assert [record.levelno for record in records] == [logging.DEBUG]
    assert "Known undefined" in records[0].getMessage()


def test_other_unknown_fields_still_warn(caplog) -> None:
    """A field outside the known list keeps its first-sighting warning."""
    with caplog.at_level(logging.DEBUG):
        warn_on_unknown_fields_from_bytes(
            _push_with_vsu_field(282), vehicle_events_pb2.PushMessage.DESCRIPTOR, label="vehicle_status_updates"
        )
    records = [record for record in caplog.records if "field=282" in record.getMessage()]
    assert [record.levelno for record in records] == [logging.WARNING]
