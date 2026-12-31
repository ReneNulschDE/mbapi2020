"""Switch support for Mercedes cars with Mercedes ME.

For more details about this component, please refer to the documentation at
https://github.com/ReneNulschDE/mbapi2020/
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import MercedesMeEntity, MercedesMeEntityDescription, async_setup_described_platform
from .const import LOGGER

# Home Assistant runs the commands of this platform one after another. The optimistic
# state relies on that: it only ever belongs to a single running command
PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class MercedesMeSwitchEntityDescription(MercedesMeEntityDescription, SwitchEntityDescription):
    """Configuration class for MercedesMe switch entities."""

    is_on_fn: Callable[[MercedesMeSwitch], Callable[[], Coroutine[Any, Any, bool]]]
    turn_on_fn: Callable[[MercedesMeSwitch], Callable[[], Coroutine[Any, Any, None]]]
    turn_off_fn: Callable[[MercedesMeSwitch], Callable[[], Coroutine[Any, Any, None]]]


SWITCH_DESCRIPTIONS: list[MercedesMeSwitchEntityDescription] = [
    MercedesMeSwitchEntityDescription(
        key="precond",
        translation_key="precond",
        name="Pre-entry climate control",
        icon="mdi:hvac",
        is_on_fn=lambda self: self._get_car_value("precond", "precondStatus", "value", default_value=False),
        turn_on_fn=lambda self, **kwargs: self._coordinator.client.preheat_start_universal(self._vin),
        turn_off_fn=lambda self, **kwargs: self._coordinator.client.preheat_stop_universal(self._vin),
        check_capability_fn=lambda car: car.check_capabilities(
            ["ZEV_PRECONDITIONING_START", "ZEV_PRECONDITIONING_STOP"]
        ),
    ),
    MercedesMeSwitchEntityDescription(
        key="auxheat",
        translation_key="auxheat",
        name="Auxiliary Heating",
        icon="mdi:hvac",
        is_on_fn=lambda self: self._get_car_value("auxheat", "auxheatActive", "value", default_value=False),
        turn_on_fn=lambda self, **kwargs: self._coordinator.client.auxheat_start(self._vin),
        turn_off_fn=lambda self, **kwargs: self._coordinator.client.auxheat_stop(self._vin),
        check_capability_fn=lambda car: car.check_capabilities(["AUXHEAT_START", "AUXHEAT_STOP", "auxHeat"]),
    ),
]


class MercedesMeSwitch(MercedesMeEntity, SwitchEntity, RestoreEntity):
    """Representation of a Mercedes Me Switch."""

    def __init__(self, description: MercedesMeSwitchEntityDescription, vin, coordinator) -> None:
        """Initialize the switch with methods for handling on/off commands."""

        # Initialize command tracking variables
        self._expected_state: bool | None = None

        super().__init__(description.key, description, vin, coordinator)

    async def async_turn_on(self, **kwargs: dict) -> None:
        """Turn the device component on."""
        self._assert_push_mode()
        await self._async_handle_state_change(state=True, **kwargs)

    async def async_turn_off(self, **kwargs: dict) -> None:
        """Turn the device component off."""
        self._assert_push_mode()
        await self._async_handle_state_change(state=False, **kwargs)

    async def _async_handle_state_change(self, state: bool, **kwargs) -> None:
        """Handle changing the device state and manage confirmation duration."""
        # The timer of the previous command must not reset the state of this one
        self._cancel_confirmation()
        self._expected_state = state

        try:
            # Execute the appropriate method and handle any exceptions
            if state:
                await self.entity_description.turn_on_fn(self, **kwargs)
            else:
                await self.entity_description.turn_off_fn(self, **kwargs)

            # Publish the optimistic state unless the car has already confirmed it
            if self._expected_state is not None:
                self._attr_is_on = state
                self._schedule_confirmation(self._reset_expected_state)
                self.async_write_ha_state()

        except asyncio.CancelledError:
            # A stopped script or automation cancels its running command
            self._expected_state = None
            self._cancel_confirmation()
            self._mercedes_me_update()
            raise
        except Exception as err:
            # Catches everything, so that no error leaves the switch in the expected state
            self._expected_state = None
            self._cancel_confirmation()
            self._mercedes_me_update()
            if isinstance(err, HomeAssistantError):
                raise
            raise HomeAssistantError(
                f"Error turning {'on' if state else 'off'} '{self.entity_description.translation_key}': {err}"
            ) from err

    async def _reset_expected_state(self, _) -> None:
        """Reset the expected state after confirmation duration and update the state."""
        self._expected_state = None
        self._confirmation_handle = None
        self._mercedes_me_update()

    def _mercedes_me_update(self) -> None:
        """Update Mercedes Me entity."""
        try:
            actual_state = self.entity_description.is_on_fn(self)
        except Exception as e:  # noqa: BLE001 - a failure to read state marks the entity unavailable,
            # which is better than propagating into the update loop
            LOGGER.error("Error getting actual state for %s: %s", self.name, str(e))
            self._attr_available = False
            return

        if self._expected_state is not None:
            if actual_state == self._expected_state:
                # Expected state reached, cancel confirmation duration
                self._cancel_confirmation()
                self._expected_state = None
                self._attr_is_on = actual_state
            else:
                # Return expected state during the confirmation duration
                self._attr_is_on = self._expected_state
        else:
            self._attr_is_on = actual_state
        self.async_write_ha_state()

    @property
    def assumed_state(self) -> bool:
        """Return True if the state is assumed."""
        return self._expected_state is not None


async def async_setup_entry(
    hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the switch platform for Mercedes Me."""
    await async_setup_described_platform(
        hass, config_entry, async_add_entities, SWITCH_DESCRIPTIONS, MercedesMeSwitch, "switch"
    )
