"""Offline tests for the native number platform (target max SoC)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.car import Car, CarAttribute, Electric
from custom_components.mbapi2020.const import DOMAIN, MERCEDESME_COMPONENTS
from custom_components.mbapi2020.number import NUMBER_DESCRIPTIONS, MercedesMeNumber, async_setup_entry
from custom_components.mbapi2020.proto import client_pb2
from homeassistant.const import PERCENTAGE, Platform
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import REPO_ROOT, make_client
from .fixtures.build import SYNTH_VIN, build_vep_updates, roundtrip

COMPONENT = REPO_ROOT / "custom_components" / "mbapi2020"


def _make_coordinator(client):
    """Build a minimal coordinator stub backed by an offline Client."""
    entry = getattr(client, "config_entry", None) or SimpleNamespace(entry_id="test_entry", options={})
    if not hasattr(entry, "entry_id"):
        entry = SimpleNamespace(entry_id="test_entry", options=getattr(entry, "options", {}))
    return SimpleNamespace(
        client=client,
        config_entry=entry,
        hass=None,
        last_update_success=True,
    )


def _register_car(client, vin: str, *, features: dict[str, bool], commands: list[dict] | None = None) -> Car:
    """Create and attach a Car with explicit features and /commands payload."""
    car = Car(vin)
    car.licenseplate = "TEST-EV"
    car.baumuster_description = "Test Vehicle"
    car.electric = Electric()
    car.entry_setup_complete = True
    car.features = dict(features)
    if commands is not None:
        car.capabilities = {"commands": commands, "features": dict(features)}
    client.cars[vin] = car
    return car


def _attach_test_hooks(entity: MercedesMeNumber) -> tuple[MagicMock, list[object]]:
    """Stub hass write/timer hooks so unit tests run without a full HA core loop."""
    entity.async_write_ha_state = MagicMock()
    entity.platform_data = SimpleNamespace(
        platform_name="mbapi2020",
        domain="number",
        default_language_platform_translations={},
    )
    # The oldest supported Home Assistant reads the translations from here
    entity.platform = entity.platform_data
    cancel = MagicMock()
    scheduled: list[object] = []

    def _schedule(cb):
        entity._cancel_confirmation()
        scheduled.append(cb)
        entity._confirmation_handle = cancel

    entity._schedule_confirmation = _schedule
    return cancel, scheduled


def test_number_platform_metadata() -> None:
    """Platform.NUMBER is registered and max_soc has translation and icon entries."""
    assert Platform.NUMBER in MERCEDESME_COMPONENTS
    en = json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
    icons = json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))
    assert en["entity"]["number"]["max_soc"]["name"] == "Target state of charge"
    assert icons["entity"]["number"]["max_soc"]["default"] == "mdi:battery-charging-high"


def test_number_max_soc_mbos_limits_unit_and_optimistic_update() -> None:
    """MB.OS max_soc exposes % unit, dynamic limits, and optimistic state confirmation."""
    client = make_client()
    commands = [
        {
            "commandName": "CHARGING_CONFIGURE",
            "isAvailable": True,
            "parameters": [{"parameterName": "MAX_SOC", "minValue": 0, "maxValue": 100, "steps": 1}],
        },
        {
            "commandName": "BATTERY_MAX_SOC_CONFIGURE",
            "isAvailable": True,
            "parameters": [{"parameterName": "MAX_SOC", "minValue": 50, "maxValue": 100, "steps": 10}],
        },
    ]
    car = _register_car(
        client,
        SYNTH_VIN,
        features={"CHARGING_CONFIGURE": True, "BATTERY_MAX_SOC_CONFIGURE": True, "CHARGE_PROGRAM_CONFIGURE": False},
        commands=commands,
    )
    car.electric.maxSoc = CarAttribute("80", "VALID", 100, "80", "PERCENT")
    car.electric.maxSocLowerLimit = CarAttribute("30", "VALID", 100, "30", "PERCENT")
    car.electric.maxSocUpperLimit = CarAttribute("100", "VALID", 100, "100", "PERCENT")

    executed: list[client_pb2.ClientMessage] = []
    client.execute_car_command = AsyncMock(side_effect=executed.append)
    coord = _make_coordinator(client)

    num = MercedesMeNumber(NUMBER_DESCRIPTIONS[0], car.finorvin, coord)
    cancel, scheduled = _attach_test_hooks(num)
    num._mercedes_me_update()

    assert num.native_unit_of_measurement == PERCENTAGE
    assert num.unit_of_measurement == PERCENTAGE
    assert num.native_min_value == 30.0
    assert num.native_max_value == 100.0
    assert num.native_step == 1.0
    assert num.native_value == 80.0
    assert num.assumed_state is False
    assert num.extra_state_attributes["max_soc_lower_limit"] == 30
    assert num.extra_state_attributes["max_soc_upper_limit"] == 100

    asyncio.run(num.async_set_native_value(90.0))
    assert num.native_value == 90.0
    assert num.assumed_state is True
    assert len(scheduled) == 1
    assert len(executed) == 1
    assert executed[0].commandRequest.WhichOneof("command") == "charging_configure"
    assert executed[0].commandRequest.charging_configure.max_soc.value == 90

    # Stale update does not clobber optimistic state; matching update clears assumed_state
    num._mercedes_me_update()
    assert num.native_value == 90.0
    assert num.assumed_state is True

    car.electric.maxSoc = CarAttribute("90", "VALID", 200, "90", "PERCENT")
    num._mercedes_me_update()
    assert num.native_value == 90.0
    assert num.assumed_state is False
    cancel.assert_called_once()


def test_number_max_soc_confirmation_timeout_and_removal() -> None:
    """Unconfirmed optimistic values revert on timeout, and removal cancels timers."""
    client = make_client()
    car = _register_car(client, SYNTH_VIN, features={"CHARGING_CONFIGURE": True}, commands=[])
    car.electric.maxSoc = CarAttribute("80", "VALID", 100, "80", "PERCENT")
    client.execute_car_command = AsyncMock()
    coord = _make_coordinator(client)

    num = MercedesMeNumber(NUMBER_DESCRIPTIONS[0], car.finorvin, coord)
    cancel, scheduled = _attach_test_hooks(num)
    num._mercedes_me_update()

    asyncio.run(num.async_set_native_value(90.0))
    assert num.native_value == 90.0
    assert num.assumed_state is True

    asyncio.run(scheduled[0](None))
    assert num.native_value == 80.0
    assert num.assumed_state is False

    # Schedule again and confirm removal cancels the pending handle cleanly
    asyncio.run(num.async_set_native_value(85.0))
    asyncio.run(num.async_will_remove_from_hass())
    cancel.assert_called_once()


def test_number_max_soc_mbux_and_ice_filtering() -> None:
    """MBUX cars use ChargeProgramConfigure with 50% floor / 10% step; ICE cars are skipped."""
    client = make_client()
    mbux = _register_car(
        client,
        SYNTH_VIN,
        features={"CHARGE_PROGRAM_CONFIGURE": True},
        commands=[
            {
                "commandName": "CHARGE_PROGRAM_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "MAX_SOC", "minValue": 50, "maxValue": 100, "steps": 10}],
            }
        ],
    )
    mbux.electric.max_soc = CarAttribute(70, "VALID", 100, "70", "PERCENT")
    mbux.electric.selectedChargeProgram = CarAttribute(2, "VALID", 100, None, None)

    _register_car(client, "W1N00000000000ICE", features={"AUXHEAT_START": True}, commands=[])

    executed: list[client_pb2.ClientMessage] = []
    client.execute_car_command = AsyncMock(side_effect=executed.append)

    coord = _make_coordinator(client)
    coord.hass = SimpleNamespace(data={DOMAIN: {"test_entry": coord}})
    added: list[MercedesMeNumber] = []
    asyncio.run(async_setup_entry(coord.hass, coord.config_entry, added.extend))
    assert [entity._vin for entity in added] == [SYNTH_VIN]

    num = added[0]
    _attach_test_hooks(num)
    num._mercedes_me_update()
    assert num.native_min_value == 50.0
    assert num.native_max_value == 100.0
    assert num.native_step == 10.0
    assert num.native_value == 70.0

    asyncio.run(num.async_set_native_value(80.0))
    assert len(executed) == 1
    assert executed[0].commandRequest.WhichOneof("command") == "charge_program_configure"
    assert executed[0].commandRequest.charge_program_configure.max_soc.value == 80
    assert executed[0].commandRequest.charge_program_configure.charge_program == 2


def test_number_max_soc_edge_cases_and_error_recovery() -> None:
    """None/zero parameter fields, inverted limits, and command errors are handled safely."""
    client = make_client()
    car = _register_car(
        client,
        SYNTH_VIN,
        features={"BATTERY_MAX_SOC_CONFIGURE": True, "CHARGE_PROGRAM_CONFIGURE": False},
        commands=[
            {
                "commandName": "BATTERY_MAX_SOC_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "MAX_SOC", "minValue": None, "maxValue": None, "steps": 0}],
            }
        ],
    )
    car.electric.maxSoc = CarAttribute(80, "VALID", 100, "80", "PERCENT")
    # Inverted vehicle limits should fall back to command bounds (50..100)
    car.electric.maxSocLowerLimit = CarAttribute(95, "VALID", 100, "95", "PERCENT")
    car.electric.maxSocUpperLimit = CarAttribute(60, "VALID", 100, "60", "PERCENT")

    coord = _make_coordinator(client)
    num = MercedesMeNumber(NUMBER_DESCRIPTIONS[0], car.finorvin, coord)
    _attach_test_hooks(num)
    num._mercedes_me_update()

    assert num.native_min_value == 50.0
    assert num.native_max_value == 100.0
    assert num.native_step == 10.0

    # ServiceValidationError reverts optimistic state and propagates
    client.battery_max_soc_configure = AsyncMock(side_effect=ServiceValidationError("invalid target"))
    with pytest.raises(ServiceValidationError, match="invalid target"):
        asyncio.run(num.async_set_native_value(90.0))
    assert num.native_value == 80.0
    assert num.assumed_state is False

    # An unexpected exception reaches the caller and reverts without leaving assumed_state stuck
    client.battery_max_soc_configure = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(HomeAssistantError, match="boom"):
        asyncio.run(num.async_set_native_value(90.0))
    assert num.native_value == 80.0
    assert num.assumed_state is False


def test_max_soc_upper_limit_ingested_from_vep_update() -> None:
    """Track maxSocUpperLimit in ELECTRIC_OPTIONS and tighten native_max_value."""
    client = make_client()
    car = _register_car(
        client,
        SYNTH_VIN,
        features={"CHARGING_CONFIGURE": True},
        commands=[
            {
                "commandName": "CHARGING_CONFIGURE",
                "isAvailable": True,
                "parameters": [{"parameterName": "MAX_SOC", "minValue": 0, "maxValue": 100, "steps": 1}],
            }
        ],
    )
    push = build_vep_updates(vin=SYNTH_VIN, full_update=False)
    attrs = push.vepUpdates.updates[SYNTH_VIN].attributes
    attrs["maxSoc"].int_value = 80
    attrs["maxSocLowerLimit"].int_value = 30
    attrs["maxSocUpperLimit"].int_value = 90
    client._process_vep_updates(roundtrip(push))

    coord = _make_coordinator(client)
    num = MercedesMeNumber(NUMBER_DESCRIPTIONS[0], car.finorvin, coord)
    _attach_test_hooks(num)
    num._mercedes_me_update()

    assert num.native_value == 80.0
    assert num.native_min_value == 30.0
    assert num.native_max_value == 90.0
    assert num.extra_state_attributes["max_soc_upper_limit"] == 90
