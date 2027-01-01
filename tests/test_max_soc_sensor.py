"""The sensor "Max State of Charge" works with and without charge programs.

Most cars report a max SoC per charge program and no maxSoc for the car. The
EQC, the EQV and the MB.OS cars do it the other way round: they report maxSoc,
and their charge programs are not available or not in the message at all.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.mbapi2020.const import SENSORS
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.sensor import _create_sensor_if_eligible

from .conftest import SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates, roundtrip

NOT_AVAILABLE = vehicle_events_pb2.AttributeStatus.Value("VALUE_NOT_AVAILABLE")


class ChargingCar:
    """A car that receives updates with a max SoC, charge programs or both."""

    def __init__(self) -> None:
        """Start without any message."""
        self.client = make_client()

    def receive(self, *, full=True, max_soc=None, programs=None, selected=None) -> None:
        """Process an update; max_soc and programs can be NOT_AVAILABLE, None leaves them out."""
        message = build_vehicle_status_updates()
        update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
        update.full_update = full
        for field in ("max_soc", "charge_programs", "selected_charge_program"):
            update.ClearField(field)

        if max_soc == "not available":
            update.max_soc.metadata.status = NOT_AVAILABLE
        elif max_soc is not None:
            update.max_soc.value = max_soc
            update.max_soc.display_value = str(max_soc)
        if programs == "not available":
            update.charge_programs.metadata.status = NOT_AVAILABLE
        elif programs is not None:
            for program_max_soc in programs:
                update.charge_programs.value.add().max_soc = program_max_soc
        if selected is not None:
            update.selected_charge_program.metadata.timestamp.seconds = 1798313086
            update.selected_charge_program.value = selected
        self.client._process_vehicle_status_updates(roundtrip(message))

    def state(self) -> int | None:
        """Return the state of the sensor, None when the car does not get it."""
        coordinator = SimpleNamespace(
            hass=None, client=self.client, config_entry=SimpleNamespace(options={}), last_update_success=True
        )
        sensor = _create_sensor_if_eligible("max_soc", SENSORS["max_soc"], self.client.cars[SYNTH_VIN], coordinator)
        if sensor is None:
            return None
        sensor._state = sensor._get_car_value(sensor._feature_name, sensor._object_name, sensor._attrib_name, "error")
        return int(sensor.state)


@pytest.mark.parametrize("programs", ["not available", None])
def test_car_without_charge_programs(programs: str | None) -> None:
    """The sensor shows maxSoc and follows a partial update that has nothing else."""
    car = ChargingCar()
    car.receive(max_soc=50, programs=programs, selected=0)
    assert car.state() == 50

    car.receive(full=False, max_soc=80)
    assert car.state() == 80


@pytest.mark.parametrize("selected", [None, 0])
def test_partial_update_without_max_soc_keeps_the_value(selected: int | None) -> None:
    """An update that does not mention maxSoc says nothing about it."""
    car = ChargingCar()
    car.receive(max_soc=50, programs="not available", selected=0)
    car.receive(full=False, selected=selected)
    assert car.state() == 50


def test_charge_programs_take_precedence() -> None:
    """The value of the selected program stays, whatever maxSoc says and in whichever update it comes."""
    car = ChargingCar()
    car.receive(max_soc=50, programs=[100, 100, 80, 60], selected=2)
    assert car.state() == 80

    car.receive(full=False, max_soc=50)
    assert car.state() == 80

    car.receive(full=False, selected=3)
    assert car.state() == 60


@pytest.mark.parametrize("max_soc", ["not available", None])
def test_no_sensor_without_any_value(max_soc: str | None) -> None:
    """A car that reports neither of them does not get the sensor."""
    car = ChargingCar()
    car.receive(max_soc=max_soc, programs="not available")
    assert car.state() is None
