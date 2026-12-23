"""The battery_max_soc_configure action accepts what the car accepts (#513).

The schema takes any whole number from 0 to 100. Before sending, the value is
checked against the same limits as the Target state of charge slider
(max_soc_limits): the MAX_SOC parameter of the command the client will send,
narrowed by maxSocLowerLimit / maxSocUpperLimit. A value outside them is
refused with the allowed range and step instead of being raised to 50 silently.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from custom_components.mbapi2020 import const as mb_const
from custom_components.mbapi2020.car import Car, CarAttribute, Electric, max_soc_limits
from custom_components.mbapi2020.const import CONF_FT_DISABLE_CAPABILITY_CHECK, SERVICE_BATTERY_MAX_SOC_CONFIGURE_SCHEMA
from custom_components.mbapi2020.proto import client_pb2
from homeassistant.exceptions import ServiceValidationError

from .conftest import FakeConfigEntry, make_client
from .fixtures.build import SYNTH_VIN


def _client_with_car(
    features: dict[str, bool], commands: list[dict]
) -> tuple[object, Car, list[client_pb2.ClientMessage]]:
    """Return a client with one car and a list that collects the sent commands."""
    client = make_client()
    car = Car(SYNTH_VIN)
    car.electric = Electric()
    car.features = dict(features)
    car.capabilities = {"commands": commands, "features": dict(features)}
    client.cars[SYNTH_VIN] = car
    sent: list[client_pb2.ClientMessage] = []
    client.execute_car_command = AsyncMock(side_effect=sent.append)
    return client, car, sent


def _charging_configure_car(lower: int | None = 30, upper: int | None = 100):
    """Return a car with CHARGING_CONFIGURE (MAX_SOC 0-100, step 1) and its own limits."""
    client, car, sent = _client_with_car(
        {"CHARGING_CONFIGURE": True, "BATTERY_MAX_SOC_CONFIGURE": True, "CHARGE_PROGRAM_CONFIGURE": False},
        [
            {
                "commandName": "CHARGING_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "MAX_SOC", "minValue": 0, "maxValue": 100, "steps": 1}],
            }
        ],
    )
    if lower is not None:
        car.electric.maxSocLowerLimit = CarAttribute(str(lower), "VALID", 100, str(lower), "PERCENT")
    if upper is not None:
        car.electric.maxSocUpperLimit = CarAttribute(str(upper), "VALID", 100, str(upper), "PERCENT")
    return client, car, sent


def _charge_program_car():
    """Return a car with only CHARGE_PROGRAM_CONFIGURE: MAX_SOC 50-100 in steps of 10."""
    client, car, sent = _client_with_car(
        {"CHARGE_PROGRAM_CONFIGURE": True},
        [
            {
                "commandName": "CHARGE_PROGRAM_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "MAX_SOC", "minValue": 50, "maxValue": 100, "steps": 10}],
            }
        ],
    )
    car.electric.selectedChargeProgram = CarAttribute(2, "VALID", 100, None, None)
    return client, car, sent


@pytest.mark.parametrize("value", [0, 30, 79, 85, 100, "85"])
def test_schema_accepts_any_whole_percentage(value) -> None:
    """The schema no longer limits the action to 30, 40 ... 100."""
    data = SERVICE_BATTERY_MAX_SOC_CONFIGURE_SCHEMA({"vin": SYNTH_VIN, "max_soc": value})
    assert data["max_soc"] == int(value)


@pytest.mark.parametrize("value", [-1, 101])
def test_schema_rejects_values_outside_0_to_100(value) -> None:
    """Anything outside 0-100 is not a state of charge."""
    # Home Assistant swaps voluptuous for its own module on import, so take
    # Invalid from the module the schema was built with.
    with pytest.raises(mb_const.vol.Invalid, match="max_soc"):
        SERVICE_BATTERY_MAX_SOC_CONFIGURE_SCHEMA({"vin": SYNTH_VIN, "max_soc": value})


def test_charging_configure_car_gets_any_value_within_its_limits() -> None:
    """79% goes out as ChargingConfigure, as the slider already allowed."""
    client, _car, sent = _charging_configure_car()
    asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 79))
    assert len(sent) == 1
    assert sent[0].commandRequest.WhichOneof("command") == "charging_configure"
    assert sent[0].commandRequest.charging_configure.max_soc.value == 79


@pytest.mark.parametrize("value", [20, 29])
def test_charging_configure_car_refuses_values_below_its_lower_limit(value) -> None:
    """Below maxSocLowerLimit the action fails with the range, nothing is sent."""
    client, _car, sent = _charging_configure_car(lower=30)
    with pytest.raises(ServiceValidationError, match=r"from 30% to 100% in steps of 1%"):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, value))
    assert sent == []


def test_charging_configure_car_refuses_values_above_its_upper_limit() -> None:
    """Above maxSocUpperLimit the action fails too."""
    client, _car, sent = _charging_configure_car(lower=None, upper=90)
    with pytest.raises(ServiceValidationError, match=r"from 0% to 90%"):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 95))
    assert sent == []


def test_charge_program_car_gets_its_tens() -> None:
    """80% goes out as ChargeProgramConfigure for the program the car runs."""
    client, _car, sent = _charge_program_car()
    asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 80))
    assert len(sent) == 1
    command = sent[0].commandRequest
    assert command.WhichOneof("command") == "charge_program_configure"
    assert command.charge_program_configure.max_soc.value == 80
    assert command.charge_program_configure.charge_program == 2


@pytest.mark.parametrize("value", [30, 40, 49])
def test_charge_program_car_refuses_values_below_50(value) -> None:
    """These used to be raised to 50 without a word. Now the user is told."""
    client, _car, sent = _charge_program_car()
    with pytest.raises(ServiceValidationError, match=r"from 50% to 100% in steps of 10%"):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, value))
    assert sent == []


def test_charge_program_car_refuses_values_between_the_steps() -> None:
    """75% is within the range but not one of the steps."""
    client, _car, sent = _charge_program_car()
    with pytest.raises(ServiceValidationError, match=r"75% can't be set"):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 75))
    assert sent == []


def test_action_and_slider_use_the_same_limits() -> None:
    """The check uses max_soc_limits, the function behind the slider."""
    _client, car, _sent = _charging_configure_car(lower=40, upper=95)
    assert max_soc_limits(car) == (40.0, 95.0, 1.0)
    _client, car, _sent = _charge_program_car()
    assert max_soc_limits(car) == (50.0, 100.0, 10.0)


def test_capability_check_off_sends_the_value_unchecked() -> None:
    """Without capabilities nothing is known about the car, so nothing is refused."""
    client, _car, sent = _charge_program_car()
    client.config_entry = FakeConfigEntry(options={CONF_FT_DISABLE_CAPABILITY_CHECK: True})
    asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 35))
    assert len(sent) == 1
    assert sent[0].commandRequest.charging_configure.max_soc.value == 35


def test_log_line_leaves_out_the_program_for_charging_configure(caplog) -> None:
    """ChargingConfigure does not send a program, so the log does not name one."""
    client, _car, _sent = _charging_configure_car()
    with caplog.at_level(logging.INFO):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 80, charge_program=3))
    start = [record.getMessage() for record in caplog.records if "Start battery_max_soc_configure" in record.message]
    assert len(start) == 1
    assert "program" not in start[0]
    assert "ChargingConfigure" in start[0]


def test_log_line_names_the_program_for_charge_program_configure(caplog) -> None:
    """ChargeProgramConfigure sends the program, so the log names it."""
    client, _car, _sent = _charge_program_car()
    with caplog.at_level(logging.INFO):
        asyncio.run(client.battery_max_soc_configure(SYNTH_VIN, 80))
    start = [record.getMessage() for record in caplog.records if "Start battery_max_soc_configure" in record.message]
    assert len(start) == 1
    assert start[0].endswith("and program 2")
