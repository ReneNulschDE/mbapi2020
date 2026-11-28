"""Shared helpers for description-based platforms and command parameters.

Switches and covers set up their entities with async_setup_described_platform()
and share the optimistic-state timer of MercedesMeEntity. Commands read their
parameters through Car.get_command_parameters().
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from custom_components.mbapi2020 import async_setup_described_platform
from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import CONF_FT_DISABLE_CAPABILITY_CHECK, DOMAIN

from .fixtures.build import SYNTH_VIN


def _description(key: str, capable: bool) -> SimpleNamespace:
    return SimpleNamespace(key=key, check_capability_fn=lambda car: capable)


class _Entity:
    def __init__(self, description, vin, coordinator) -> None:
        if description.key == "broken":
            raise ValueError("cannot build")
        self.key = description.key
        self.vin = vin


def _setup(descriptions: list[SimpleNamespace], skip_check: bool = False) -> list[Any]:
    car = Car(SYNTH_VIN)
    coordinator = SimpleNamespace(client=SimpleNamespace(cars={SYNTH_VIN: car}))
    hass = SimpleNamespace(data={DOMAIN: {"entry": coordinator}})
    config_entry = SimpleNamespace(entry_id="entry", options={CONF_FT_DISABLE_CAPABILITY_CHECK: skip_check})
    added: list[Any] = []
    asyncio.run(async_setup_described_platform(hass, config_entry, added.extend, descriptions, _Entity, "switch"))
    return added


def test_setup_adds_only_capable_descriptions() -> None:
    """A description the car lacks the capability for is skipped."""
    added = _setup([_description("yes", True), _description("no", False)])
    assert [entity.key for entity in added] == ["yes"]
    assert added[0].vin == SYNTH_VIN


def test_setup_ignores_capabilities_when_the_check_is_off() -> None:
    """With the capability check switched off every description is added."""
    added = _setup([_description("yes", True), _description("no", False)], skip_check=True)
    assert [entity.key for entity in added] == ["yes", "no"]


def test_setup_leaves_out_an_entity_that_fails_to_build() -> None:
    """One broken description does not abort the platform setup."""
    added = _setup([_description("broken", True), _description("yes", True)])
    assert [entity.key for entity in added] == ["yes"]


def _car(*commands: dict[str, Any]) -> Car:
    car = Car(SYNTH_VIN)
    car.capabilities = {"commands": list(commands)}
    return car


def test_get_command_parameters_by_name() -> None:
    """The parameters of an available command are returned by parameterName."""
    car = _car(
        {
            "commandName": "SIGPOS_START",
            "isAvailable": True,
            "parameters": [{"parameterName": "SIGPOS_TYPE", "allowedEnums": ["LIGHT_ONLY"]}, {"minValue": 1}],
        }
    )
    assert car.get_command_parameters("SIGPOS_START") == {
        "SIGPOS_TYPE": {"parameterName": "SIGPOS_TYPE", "allowedEnums": ["LIGHT_ONLY"]}
    }


def test_get_command_parameters_is_empty_for_unavailable_or_unknown_commands() -> None:
    """An unavailable or missing command, or unknown capabilities, give no parameters."""
    car = _car({"commandName": "SIGPOS_START", "isAvailable": False, "parameters": [{"parameterName": "X"}]})
    assert car.get_command_parameters("SIGPOS_START") == {}
    assert car.get_command_parameters("DOORS_LOCK") == {}
    assert Car(SYNTH_VIN).get_command_parameters("SIGPOS_START") == {}
