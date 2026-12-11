"""Sensor support for Mercedes cars with Mercedes ME.

For more details about this component, please refer to the documentation at
https://github.com/ReneNulschDE/mbapi2020/
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNKNOWN, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.util import dt as dt_util, slugify

from . import MercedesMeEntity
from .charging_transactions import ChargingSession
from .const import (
    CONF_FT_DISABLE_CAPABILITY_CHECK,
    DOMAIN,
    LOGGER,
    SENSORS,
    SENSORS_POLL,
    DefaultValueModeType,
    SensorConfigFields as scf,
)
from .coordinator import MBAPI2020DataUpdateCoordinator


def _create_sensor_if_eligible(key, config, car, coordinator, should_poll=False, initial_setup=False):
    """Check if sensor should be created and return device if eligible."""
    # Skip special sensors during dynamic loading, but allow during initial setup
    if key in ["car", "data_mode"] and not initial_setup:
        return None

    if (
        config[scf.CAPABILITIES_LIST.value] is None
        or coordinator.config_entry.options.get(CONF_FT_DISABLE_CAPABILITY_CHECK, False)
        or car.features.get(config[scf.CAPABILITIES_LIST.value], False)
    ):
        device_class = MercedesMESensorPoll if should_poll else MercedesMESensor
        device = device_class(
            internal_name=key,
            config=config,
            vin=car.finorvin,
            coordinator=coordinator,
            should_poll=should_poll,
        )

        # Check eligibility
        status = device.device_retrieval_status()
        is_eligible = False

        if should_poll:
            is_eligible = status in ["VALID", "NOT_RECEIVED"] or (
                config[scf.DEFAULT_VALUE_MODE.value] is not None
                and config[scf.DEFAULT_VALUE_MODE.value] != DefaultValueModeType.NONE
                and str(status) not in ["4", "error"]
            )
        else:
            is_eligible = status in ["VALID", "NOT_RECEIVED", "3", 3] or (
                config[scf.DEFAULT_VALUE_MODE.value] is not None
                and config[scf.DEFAULT_VALUE_MODE.value] != DefaultValueModeType.NONE
                and str(status) not in ["4", "error"]
            )

        if is_eligible:
            return device

    return None


async def create_missing_sensors_for_car(car, coordinator, async_add_entities):
    """Create missing sensors for a specific car."""

    missing_sensors = []

    # Helper function to check and add eligible devices
    def _check_and_add_device(device, car, sensor_type="sensor"):
        if device:
            if f"sensor.{device.unique_id}" not in car.sensors:
                missing_sensors.append(device)
                LOGGER.debug("Sensor added: %s, %s", device._name, f"sensor.{device.unique_id}")

    # Process regular sensors
    for key, value in sorted(SENSORS.items()):
        device = _create_sensor_if_eligible(key, value, car, coordinator, False)
        _check_and_add_device(device, car)

    # Process polling sensors
    for key, value in sorted(SENSORS_POLL.items()):
        device = _create_sensor_if_eligible(key, value, car, coordinator, True)
        _check_and_add_device(device, car)

    for device in _create_charging_sensors(car, coordinator):
        _check_and_add_device(device, car)

    if missing_sensors:
        await async_add_entities(missing_sensors, True)
        return len(missing_sensors)
    return 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Setups sensor platform."""

    coordinator: MBAPI2020DataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    if not coordinator.client.cars:
        LOGGER.info("No Cars found.")
        return

    sensor_list = []
    for car in coordinator.client.cars.values():
        for key, value in sorted(SENSORS.items()):
            device = _create_sensor_if_eligible(key, value, car, coordinator, False, initial_setup=True)
            if device:
                sensor_list.append(device)

        for key, value in sorted(SENSORS_POLL.items()):
            device = _create_sensor_if_eligible(key, value, car, coordinator, True, initial_setup=True)
            if device:
                sensor_list.append(device)

        sensor_list.extend(_create_charging_sensors(car, coordinator))

    async_add_entities(sensor_list, True)


class MercedesMESensor(MercedesMeEntity, RestoreSensor):
    """Representation of a Sensor."""

    @property
    def native_value(self) -> str | int | float | datetime | None:
        """Return the state."""
        return self.state

    @property
    def state(self):
        """Return the state of the sensor."""

        if self.device_retrieval_status() in ("NOT_RECEIVED", "4", 4):
            if self._sensor_config[scf.DEFAULT_VALUE_MODE.value]:
                if self._sensor_config[scf.DEFAULT_VALUE_MODE.value] == "Zero":
                    return 0
            return STATE_UNKNOWN

        if self.device_retrieval_status() == 3:
            if self._sensor_config[scf.DEFAULT_VALUE_MODE.value]:
                if self._sensor_config[scf.DEFAULT_VALUE_MODE.value] == "Zero":
                    return 0
                return STATE_UNKNOWN
            return STATE_UNKNOWN

        if self._internal_name == "lastParkEvent":
            if self._state:
                return datetime.fromtimestamp(int(self._state))
        elif self._internal_name == "chargingpowerecolimit":
            if self._state and int(self._state) <= 0:
                return None
            return self._state
        elif self._internal_name == "chargingpowerkw":
            if self._state and isinstance(self._state, (int, float)):
                return round(float(self._state), 1)
            if self._state and self._state == "error":
                return STATE_UNKNOWN

        return self._state

    async def async_added_to_hass(self):
        """Add callback after being added to hass."""

        self._car.add_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""

        self._car.remove_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_will_remove_from_hass()


class MercedesMESensorPoll(MercedesMeEntity, RestoreSensor):
    """Representation of a Sensor."""

    @property
    def native_value(self) -> str | int | float | datetime | None:
        """Return the state."""
        return self.state

    @property
    def state(self):
        """Return the state of the sensor."""

        if self.device_retrieval_status() == "NOT_RECEIVED":
            return STATE_UNKNOWN

        if self.device_retrieval_status() == 3:
            return STATE_UNKNOWN

        return self._state

    async def async_added_to_hass(self):
        """Add callback after being added to hass."""

        self._car.add_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""

        self._car.remove_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_will_remove_from_hass()


@dataclass(frozen=True, kw_only=True)
class MercedesMEChargingSensorDescription(SensorEntityDescription):
    """Configuration class for the sensors built from the charging sessions."""

    attributes: list[str] | None = None


CHARGING_LAST_SESSION = MercedesMEChargingSensorDescription(
    key="charging_last_session",
    translation_key="charging_last_session",
    name="Last charging session",
    icon="mdi:ev-plug-type2",
    device_class=SensorDeviceClass.TIMESTAMP,
)
CHARGING_ENERGY_TOTAL = MercedesMEChargingSensorDescription(
    key="charging_energy_total",
    translation_key="charging_energy_total",
    name="Charging energy total",
    icon="mdi:battery-charging",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    suggested_display_precision=1,
)
CHARGING_COST_TOTAL = MercedesMEChargingSensorDescription(
    key="charging_cost_total",
    translation_key="charging_cost_total",
    name="Charging cost total",
    icon="mdi:cash",
    device_class=SensorDeviceClass.MONETARY,
    state_class=SensorStateClass.TOTAL,
    suggested_display_precision=2,
)


def _create_charging_sensors(car, coordinator) -> list[MercedesMEChargingSensor]:
    """Return the charging session sensors a car should have.

    They are created once the backend lists a session for the car. A sensor
    that existed before is created right away, so its counter does not stay
    unavailable through a month without charging.
    """
    has_sessions = coordinator.client.charging_transactions.has_sessions(car.finorvin)
    registry = er.async_get(coordinator.hass)

    sensors: list[MercedesMEChargingSensor] = []
    for sensor_class, description in (
        (MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION),
        (MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL),
        (MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL),
    ):
        unique_id = slugify(f"{car.finorvin}_{description.key}")
        if has_sessions or registry.async_get_entity_id("sensor", DOMAIN, unique_id):
            sensors.append(sensor_class(description, car.finorvin, coordinator))
    return sensors


class MercedesMEChargingSensor(MercedesMeEntity, RestoreSensor):
    """Base of the sensors built from the charging sessions of a car."""

    def __init__(self, description: MercedesMEChargingSensorDescription, vin: str, coordinator) -> None:
        """Initialize."""
        super().__init__(description.key, description, vin, coordinator)
        self._name = f"{self._car.licenseplate} {description.name}"

    @property
    def unit_of_measurement(self) -> str | None:
        """Return the unit the sensor platform derives, not the one of the car attributes."""
        return SensorEntity.unit_of_measurement.fget(self)  # type: ignore[attr-defined]

    def _sessions(self) -> list[ChargingSession]:
        """Return the charging sessions of this car, oldest first."""
        return self._coordinator.client.charging_transactions.sessions_for(self._vin)

    def _refresh(self) -> bool:
        """Take over the current sessions, True when the state changed."""
        raise NotImplementedError

    async def async_update(self) -> None:
        """Refresh from the sessions; the caller writes the state."""
        self._refresh()

    def _mercedes_me_update(self) -> None:
        """Write the state when the sessions changed it.

        This runs for every message the car pushes, so an unchanged state is
        not written again.
        """
        if self._refresh() and self.hass is not None:
            self.async_write_ha_state()

    async def async_added_to_hass(self):
        """Add callback after being added to hass."""
        self._car.add_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self):
        """Entity being removed from hass."""
        self._car.remove_sensor(f"sensor.{self._attr_unique_id}")
        await super().async_will_remove_from_hass()


class MercedesMEChargingLastSessionSensor(MercedesMEChargingSensor):
    """The most recent charging session: its end as state, the rest as attributes."""

    _session: ChargingSession | None = None

    def _refresh(self) -> bool:
        """Pick the session that ended last."""
        sessions = self._sessions()
        session = sessions[-1] if sessions else self._session
        changed = session != self._session
        self._session = session
        return changed

    @property
    def native_value(self) -> datetime | None:
        """Return the end of the session."""
        return self._session.stop if self._session else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details of the session."""
        state: dict[str, Any] = {"car": self._car.licenseplate, "vin": self._vin}
        if (session := self._session) is None:
            return state

        state["start"] = session.start
        state["end"] = session.stop
        state["energy"] = session.energy_kwh
        state["energy_unit"] = UnitOfEnergy.KILO_WATT_HOUR
        optional = {
            "cost": session.cost,
            "currency": session.currency,
            "type": session.session_type,
            "location": session.location_name,
            "address": session.location_address,
            "city": session.location_city,
        }
        state.update({key: value for key, value in optional.items() if value is not None})
        return state


@dataclass
class ChargingCounterStoredData(ExtraStoredData):
    """What a charging counter needs to continue after a restart."""

    total: float
    last_session_end: str | None
    native_unit_of_measurement: str | None

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the counter."""
        return {
            "total": self.total,
            "last_session_end": self.last_session_end,
            "native_unit_of_measurement": self.native_unit_of_measurement,
        }


class MercedesMEChargingCounterSensor(MercedesMEChargingSensor):
    """Counter over the charging sessions: energy, or cost.

    The backend reports sessions, not a meter reading. The counter adds every
    session that ended after the last one it counted and never resets, which
    is what a utility meter helper or the statistics need. It starts at zero
    when the sensor is created; sessions from before that are not counted.
    """

    def __init__(self, description: MercedesMEChargingSensorDescription, vin: str, coordinator) -> None:
        """Initialize."""
        super().__init__(description, vin, coordinator)
        self._is_cost = description.device_class == SensorDeviceClass.MONETARY
        self._total: float = 0.0
        self._last_session_end: datetime | None = None
        self._initialized = False

    async def async_added_to_hass(self):
        """Restore the counter before the first sessions are taken over."""
        if (stored := await self.async_get_last_extra_data()) is not None:
            self._restore(stored.as_dict())
        await super().async_added_to_hass()

    def _restore(self, stored: dict[str, Any]) -> None:
        """Take over the stored counter."""
        total = stored.get("total")
        if isinstance(total, (int, float)):
            self._total = float(total)
        if isinstance(last_end := stored.get("last_session_end"), str):
            self._last_session_end = dt_util.parse_datetime(last_end)
        if self._is_cost and isinstance(unit := stored.get("native_unit_of_measurement"), str):
            self._attr_native_unit_of_measurement = unit

    @property
    def extra_restore_state_data(self) -> ChargingCounterStoredData:
        """Return the counter to store."""
        return ChargingCounterStoredData(
            total=self._total,
            last_session_end=self._last_session_end.isoformat() if self._last_session_end else None,
            native_unit_of_measurement=self.native_unit_of_measurement,
        )

    def _refresh(self) -> bool:
        """Add the sessions that ended after the last counted one."""
        sessions = self._sessions()
        changed = not self._initialized
        self._initialized = True

        if self._last_session_end is None:
            # Nothing counted so far: start behind the sessions that are already there
            self._last_session_end = sessions[-1].stop if sessions else dt_util.utcnow()
            self._set_currency(sessions)
            return True

        for session in sessions:
            if session.stop <= self._last_session_end:
                continue
            self._last_session_end = session.stop
            changed = True
            if not self._is_cost:
                self._total = round(self._total + session.energy_kwh, 3)
                continue
            self._set_currency([session])
            if session.cost is None:
                continue
            if session.currency != self.native_unit_of_measurement:
                LOGGER.debug("Charging session in %s not added to a total in another currency", session.currency)
                continue
            self._total = round(self._total + session.cost, 2)
        return changed

    def _set_currency(self, sessions: list[ChargingSession]) -> None:
        """Take the currency of the cost counter from the first session that names one."""
        if not self._is_cost or self.native_unit_of_measurement:
            return
        for session in reversed(sessions):
            if session.currency:
                self._attr_native_unit_of_measurement = session.currency
                return

    @property
    def native_value(self) -> float:
        """Return the counter."""
        return self._total

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the end of the last counted session."""
        state: dict[str, Any] = {"car": self._car.licenseplate, "vin": self._vin}
        if self._last_session_end is not None:
            state["last_session_end"] = self._last_session_end
        return state
