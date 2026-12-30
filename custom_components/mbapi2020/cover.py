"""Cover support for Mercedes cars with Mercedes ME."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.cover import CoverDeviceClass, CoverEntity, CoverEntityDescription, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MercedesMeEntity, MercedesMeEntityDescription, async_setup_described_platform
from .car import Car
from .const import CONF_FT_DISABLE_CAPABILITY_CHECK
from .helper import LogHelper as loghelper

# Key of the position in the set_cover_position service call. Home Assistant drops its
# ATTR_POSITION in 2028.2, and its successor CoverServiceArgument only exists since 2026.11
ATTR_POSITION = "position"

# Positions for the individual windows, based on the proto enum Windowstatus:
# 0 INTERMEDIATE, 1 COMPLETELY_OPENED, 2 COMPLETELY_CLOSED, 3 AIRING_POSITION,
# 4 INTERMEDIATE_AIRING_POSITION, 5 RUNNING
# RUNNING is deliberately absent: it means the window is moving and carries no
# direction, so any position would be a guess. The entity reports unknown until
# the car sends the status it settled on.
WINDOW_STATUS_POSITIONS: dict[int, int] = {0: 50, 1: 100, 2: 0, 3: 10, 4: 50}

# Positions for the window summary, based on the proto enum WindowStatusOverall:
# 0 OPEN, 1 CLOSED, 2 COMPLETELY_OPEN, 3 AIRING, 4 RUNNING
# Note the numbering differs from the individual windows above, and RUNNING is
# absent here for the same reason
WINDOW_STATUS_OVERALL_POSITIONS: dict[int, int] = {0: 50, 1: 0, 2: 100, 3: 10}

# Positions for the blinds by the state name of their sensors. The car sends no position,
# only whether a blind is somewhere in between. The blinds of the sunroof also report
# opening and closing, which say nothing about the position
BLIND_STATE_POSITIONS: dict[str, int] = {"intermediate": 50, "completely_opened": 100, "completely_closed": 0}

# Retrieval status values that indicate the car did not report a usable value
WINDOW_STATUS_INVALID_RETRIEVAL_STATUS = {3, "3", 4, "4", "NOT_RECEIVED", "error"}

# Retrieval status NOT_AVAILABLE: the car does not have this window, or it can't be moved
WINDOW_STATUS_NOT_AVAILABLE = {4, "4"}

# Status attribute of each window in the position arguments
WINDOW_STATUS_ATTRIBUTES: dict[str, str] = {
    "front_left": "windowstatusfrontleft",
    "front_right": "windowstatusfrontright",
    "rear_left": "windowstatusrearleft",
    "rear_right": "windowstatusrearright",
}


@dataclass(frozen=True, kw_only=True)
class MercedesMeCoverEntityDescription(MercedesMeEntityDescription, CoverEntityDescription):
    """Configuration class for MercedesMe cover entities."""

    status_attribute: str
    position_args_fn: Callable[[int], dict[str, int | None]]


@dataclass(frozen=True, kw_only=True)
class MercedesMeBlindEntityDescription(MercedesMeEntityDescription, CoverEntityDescription):
    """Configuration class for the blinds of the sunroof and the windows."""

    status_attribute: str
    # Method of the client that moves the blind, and its argument for the position
    move_command: str
    move_argument: str


def _all_windows_position_args(position: int) -> dict[str, int | None]:
    return {
        "front_left": position,
        "front_right": position,
        "rear_left": position,
        "rear_right": position,
    }


WINDOW_COVER_DESCRIPTIONS: list[MercedesMeCoverEntityDescription] = [
    MercedesMeCoverEntityDescription(
        key="windows",
        translation_key="windows",
        name="Windows",
        device_class=CoverDeviceClass.WINDOW,
        status_attribute="windowStatusOverall",
        position_args_fn=_all_windows_position_args,
        check_capability_fn=lambda car: car.check_capabilities(
            ["WINDOWS_OPEN", "WINDOWS_CLOSE", "variableOpenableWindow"]
        ),
    ),
    MercedesMeCoverEntityDescription(
        key="window_front_left",
        translation_key="window_front_left",
        name="Window front left",
        device_class=CoverDeviceClass.WINDOW,
        status_attribute="windowstatusfrontleft",
        position_args_fn=lambda position: {
            "front_left": position,
            "front_right": None,
            "rear_left": None,
            "rear_right": None,
        },
        check_capability_fn=lambda car: car.check_capabilities(["variableOpenableWindow"]),
    ),
    MercedesMeCoverEntityDescription(
        key="window_front_right",
        translation_key="window_front_right",
        name="Window front right",
        device_class=CoverDeviceClass.WINDOW,
        status_attribute="windowstatusfrontright",
        position_args_fn=lambda position: {
            "front_left": None,
            "front_right": position,
            "rear_left": None,
            "rear_right": None,
        },
        check_capability_fn=lambda car: car.check_capabilities(["variableOpenableWindow"]),
    ),
    MercedesMeCoverEntityDescription(
        key="window_rear_left",
        translation_key="window_rear_left",
        name="Window rear left",
        device_class=CoverDeviceClass.WINDOW,
        status_attribute="windowstatusrearleft",
        position_args_fn=lambda position: {
            "front_left": None,
            "front_right": None,
            "rear_left": position,
            "rear_right": None,
        },
        check_capability_fn=lambda car: car.check_capabilities(["variableOpenableWindow"]),
    ),
    MercedesMeCoverEntityDescription(
        key="window_rear_right",
        translation_key="window_rear_right",
        name="Window rear right",
        device_class=CoverDeviceClass.WINDOW,
        status_attribute="windowstatusrearright",
        position_args_fn=lambda position: {
            "front_left": None,
            "front_right": None,
            "rear_left": None,
            "rear_right": position,
        },
        check_capability_fn=lambda car: car.check_capabilities(["variableOpenableWindow"]),
    ),
]


def _blind_description(
    key: str, name: str, status_attribute: str, move_command: str, move_argument: str, capability: str
) -> MercedesMeBlindEntityDescription:
    """Return the description of one blind."""
    return MercedesMeBlindEntityDescription(
        key=key,
        translation_key=key,
        name=name,
        device_class=CoverDeviceClass.SHADE,
        status_attribute=status_attribute,
        move_command=move_command,
        move_argument=move_argument,
        check_capability_fn=lambda car: car.check_capabilities([capability]),
    )


BLIND_COVER_DESCRIPTIONS: list[MercedesMeBlindEntityDescription] = [
    _blind_description(
        "sunroof_blind_front",
        "Sunroof blind front",
        "sunroofStatusFrontBlind",
        "sunroof_blinds_move",
        "front",
        "SUNROOF_BLIND_MOVE",
    ),
    _blind_description(
        "sunroof_blind_rear",
        "Sunroof blind rear",
        "sunroofStatusRearBlind",
        "sunroof_blinds_move",
        "rear",
        "SUNROOF_BLIND_MOVE",
    ),
    _blind_description(
        "window_blind_rear",
        "Window blind rear",
        "windowStatusRearBlind",
        "window_blinds_move",
        "rear",
        "WINDOWS_BLIND_MOVE",
    ),
    _blind_description(
        "window_blind_rear_left",
        "Window blind rear left",
        "windowStatusRearLeftBlind",
        "window_blinds_move",
        "rear_left",
        "WINDOWS_BLIND_MOVE",
    ),
    _blind_description(
        "window_blind_rear_right",
        "Window blind rear right",
        "windowStatusRearRightBlind",
        "window_blinds_move",
        "rear_right",
        "WINDOWS_BLIND_MOVE",
    ),
]


def _has_window(car: Car, status_attribute: str) -> bool:
    """Return False if the car reports that it does not have this window.

    variableOpenableWindow applies to the whole car: a coupé has it for the front
    windows only. A status that is missing or invalid does not rule a window out.
    The client stores NOT_AVAILABLE with timestamp 0 for a status that is missing in
    a full update, so only one with a timestamp comes from the car.
    """
    status = getattr(getattr(car, "windows", None), status_attribute, None)
    return not (
        getattr(status, "retrievalstatus", None) in WINDOW_STATUS_NOT_AVAILABLE and getattr(status, "timestamp", 0)
    )


def _is_cover_present(car: Car, description: MercedesMeCoverEntityDescription) -> bool:
    """Return whether the car has the window of the cover; the summary is always there."""
    return description.key == "windows" or _has_window(car, description.status_attribute)


def _is_blind_present(car: Car, description: MercedesMeBlindEntityDescription) -> bool:
    """Return whether the car reports the blind.

    The capabilities apply to all blinds, also to those the car does not have. Unlike a
    window, a blind is an extra: a car that sends no status at all gets no cover either.
    """
    status = getattr(getattr(car, "windows", None), description.status_attribute, None)
    return status is not None and status.retrievalstatus not in WINDOW_STATUS_NOT_AVAILABLE


def _status_to_position(status: Any, *, overall: bool = False) -> int | None:
    """Translate a reported window status into a cover position."""
    if status is None:
        return None

    # The REST fallback builds a synthetic windowStatusOverall where True means
    # that all windows are closed
    if isinstance(status, bool):
        return 0 if status else 100

    if isinstance(status, str):
        normalized = status.strip().upper()
        if normalized == "CLOSED":
            return 0
        if normalized == "OPEN":
            return 100

    positions = WINDOW_STATUS_OVERALL_POSITIONS if overall else WINDOW_STATUS_POSITIONS
    try:
        return positions.get(int(status))
    except (TypeError, ValueError):
        return None


class MercedesMeCover(MercedesMeEntity, CoverEntity):
    """Representation of a Mercedes Me cover."""

    entity_description: MercedesMeCoverEntityDescription

    def __init__(self, description: MercedesMeCoverEntityDescription, vin: str, coordinator) -> None:
        """Initialize the cover."""
        self._expected_position: int | None = None
        self._skip_capability_check = coordinator.config_entry.options.get(CONF_FT_DISABLE_CAPABILITY_CHECK, False)

        super().__init__(description.key, description, vin, coordinator)

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the supported features."""
        features = CoverEntityFeature(0)
        supports_variable_window = (
            self._skip_capability_check or self._car.features.get("variableOpenableWindow") is True
        )

        if self.entity_description.key == "windows":
            if (
                self._skip_capability_check
                or self._car.features.get("WINDOWS_OPEN") is True
                or supports_variable_window
            ):
                features |= CoverEntityFeature.OPEN
            if (
                self._skip_capability_check
                or self._car.features.get("WINDOWS_CLOSE") is True
                or supports_variable_window
            ):
                features |= CoverEntityFeature.CLOSE
        else:
            features |= CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE

        if supports_variable_window:
            features |= CoverEntityFeature.SET_POSITION

        return features

    @property
    def current_cover_position(self) -> int | None:
        """Return current position of cover."""
        if self._expected_position is not None:
            return self._expected_position

        return self._reported_position

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed."""
        if self._expected_position is not None:
            return self._expected_position == 0

        current_position = self._reported_position
        return None if current_position is None else current_position == 0

    @property
    def is_opening(self) -> bool | None:
        """Return if the cover is opening."""
        if self._expected_position is not None:
            current_position = self._reported_position
            if current_position is not None:
                return self._expected_position > current_position

        return None

    @property
    def is_closing(self) -> bool | None:
        """Return if the cover is closing."""
        if self._expected_position is not None:
            current_position = self._reported_position
            if current_position is not None:
                return self._expected_position < current_position

        return None

    @property
    def _window_status(self) -> Any:
        status_attribute = self.entity_description.status_attribute
        retrieval_status = self._get_car_value("windows", status_attribute, "retrievalstatus", "error")
        if retrieval_status in WINDOW_STATUS_INVALID_RETRIEVAL_STATUS:
            return None

        return self._get_car_value("windows", status_attribute, "value", None)

    @property
    def _reported_position(self) -> int | None:
        """Return the position that belongs to the status the car reported last."""
        return _status_to_position(self._window_status, overall=self._is_overall_cover)

    @property
    def _is_overall_cover(self) -> bool:
        return self.entity_description.status_attribute == "windowStatusOverall"

    @property
    def _has_configured_pin(self) -> bool:
        return bool(self._coordinator.client.pin)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        self._assert_push_mode()
        self._raise_if_pin_required()

        if self.entity_description.key == "windows" and (
            self._skip_capability_check or self._car.features.get("WINDOWS_OPEN") is True
        ):
            await self._coordinator.client.windows_open(self._vin)
            self._set_expected_position(100)
            return

        await self._async_set_position(100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close cover."""
        self._assert_push_mode()
        if self.entity_description.key == "windows" and (
            self._skip_capability_check or self._car.features.get("WINDOWS_CLOSE") is True
        ):
            await self._coordinator.client.windows_close(self._vin)
            self._set_expected_position(0)
            return

        await self._async_set_position(0)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position."""
        self._assert_push_mode()
        await self._async_set_position(kwargs[ATTR_POSITION])

    async def _async_set_position(self, position: int) -> None:
        """Move the configured window or windows to a specific position."""
        self._raise_if_pin_required()

        if not self._skip_capability_check and self._car.features.get("variableOpenableWindow") is not True:
            raise ServiceValidationError(
                f"Can't move windows for car {loghelper.Mask_VIN(self._vin)}. Feature not available for this car"
            )

        # Windows the car does not have are left out of the command
        position_args = {
            window: value if _has_window(self._car, WINDOW_STATUS_ATTRIBUTES[window]) else None
            for window, value in self.entity_description.position_args_fn(position).items()
        }
        await self._coordinator.client.windows_move(
            self._vin,
            position_args["front_left"],
            position_args["front_right"],
            position_args["rear_left"],
            position_args["rear_right"],
        )
        self._set_expected_position(position)

    def _raise_if_pin_required(self) -> None:
        """Raise when the requested window command needs a configured PIN."""
        if self._has_configured_pin:
            return

        raise ServiceValidationError("Security PIN is required to open or move windows")

    def _set_expected_position(self, position: int) -> None:
        """Set expected position until the car reports the new status."""
        self._expected_position = position
        self._schedule_confirmation(self._reset_expected_position)
        self.async_write_ha_state()

    async def _reset_expected_position(self, _):
        """Reset the expected position after confirmation duration."""
        self._expected_position = None
        self._confirmation_handle = None
        self.async_write_ha_state()

    def _mercedes_me_update(self) -> None:
        """Update Mercedes Me entity."""
        if self._expected_position is not None:
            if self._reported_position == self._expected_position:
                self._cancel_confirmation()
                self._expected_position = None

        self.async_write_ha_state()


class MercedesMeBlindCover(MercedesMeCover):
    """Representation of a blind of the sunroof or a window. Moving it needs no PIN."""

    entity_description: MercedesMeBlindEntityDescription

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Return the supported features."""
        return CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.SET_POSITION

    @property
    def is_opening(self) -> bool | None:
        """Return if the blind is opening, as reported by the car or expected after a command."""
        return self._window_status == "opening" or super().is_opening

    @property
    def is_closing(self) -> bool | None:
        """Return if the blind is closing, as reported by the car or expected after a command."""
        return self._window_status == "closing" or super().is_closing

    @property
    def _reported_position(self) -> int | None:
        """Return the position that belongs to the state the car reported last."""
        return BLIND_STATE_POSITIONS.get(self._window_status)

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the blind."""
        self._assert_push_mode()
        await self._async_set_position(100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the blind."""
        self._assert_push_mode()
        await self._async_set_position(0)

    async def _async_set_position(self, position: int) -> None:
        """Move only this blind, the others are left out of the command."""
        description = self.entity_description
        move = getattr(self._coordinator.client, description.move_command)
        await move(self._vin, **{description.move_argument: position})
        self._set_expected_position(position)


async def async_setup_entry(
    hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the cover platform for Mercedes Me."""
    await async_setup_described_platform(
        hass, config_entry, async_add_entities, WINDOW_COVER_DESCRIPTIONS, MercedesMeCover, "cover", _is_cover_present
    )
    await async_setup_described_platform(
        hass,
        config_entry,
        async_add_entities,
        BLIND_COVER_DESCRIPTIONS,
        MercedesMeBlindCover,
        "cover",
        _is_blind_present,
    )
