"""A value that is not in the message definition arrives as a number instead of a name."""

from __future__ import annotations

import pytest

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

TIMESTAMP = 1798288384
UNKNOWN = 99


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        ([8], "STATE_OF_CHARGE_TOO_HIGH"),
        ([9, 5], "BATTERY_TEMPERATURE_TOO_LOW, REDUCED_DUE_TO_CHARGING_INFRASTRUCTURE"),
        ([8, UNKNOWN], "STATE_OF_CHARGE_TOO_HIGH, 99"),
    ],
)
def test_charging_power_restriction(reasons: list[int], expected: str) -> None:
    """The reasons are listed by name, an unknown one by its number."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    update.charging_power_restriction.metadata.timestamp.seconds = TIMESTAMP
    update.charging_power_restriction.value.extend(reasons)
    client._process_vehicle_status_updates(message)

    assert client.cars[SYNTH_VIN].electric.chargingPowerRestriction.value == expected


def test_temperature_zone() -> None:
    """An unknown zone is skipped, the known ones keep their temperature."""
    client = make_client()
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.full_update = True
    update.temperature_points.metadata.timestamp.seconds = TIMESTAMP
    for zone, temperature in ((UNKNOWN, 18), (0, 22)):
        point = update.temperature_points.value.add()
        point.zone = zone
        point.temperature.value = temperature
    client._process_vehicle_status_updates(message)

    assert client.cars[SYNTH_VIN].precond.temperature_points_frontLeft.value == 22
