"""Image support for the pictures of the interior and the exterior monitoring."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.image import ImageEntity, ImageEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MercedesMeEntity, MercedesMeEntityDescription, async_setup_described_platform
from .const import DOMAIN
from .coordinator import MBAPI2020DataUpdateCoordinator
from .pictures import Picture, PictureFetcher, PictureType


@dataclass(frozen=True, kw_only=True)
class MercedesMeImageEntityDescription(MercedesMeEntityDescription, ImageEntityDescription):
    """Configuration class for MercedesMe image entities."""

    picture_type: PictureType
    # File of the camera, None for the only one in the interior
    file: str | None = None


IMAGE_DESCRIPTIONS: list[MercedesMeImageEntityDescription] = [
    MercedesMeImageEntityDescription(
        key="interior_picture",
        translation_key="interior_picture",
        name="Interior picture",
        picture_type=PictureType.INTERIOR,
        check_capability_fn=lambda car: car.check_capabilities(["INTERIOR_MONITORING_TAKE_PICTURE"]),
    ),
    *(
        MercedesMeImageEntityDescription(
            key=f"exterior_picture_{side}",
            translation_key=f"exterior_picture_{side}",
            name=f"Exterior picture {side}",
            picture_type=PictureType.EXTERIOR,
            file=f"{side}.jpg",
            check_capability_fn=lambda car: car.check_capabilities(["EXTERIOR_MONITORING_TAKE_PICTURE"]),
        )
        for side in ("front", "right", "rear", "left")
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the images, which only exist while the pictures are switched on."""
    if hass.data[DOMAIN][config_entry.entry_id].client.pictures is None:
        return
    await async_setup_described_platform(
        hass, config_entry, async_add_entities, IMAGE_DESCRIPTIONS, MercedesMEImage, "image"
    )


class MercedesMEImage(MercedesMeEntity, ImageEntity):
    """Picture of a camera of the car."""

    entity_description: MercedesMeImageEntityDescription

    def __init__(
        self,
        config: MercedesMeImageEntityDescription,
        vin: str,
        coordinator: MBAPI2020DataUpdateCoordinator,
    ) -> None:
        """Initialize the image."""
        MercedesMeEntity.__init__(self, config.key, config, vin, coordinator)
        ImageEntity.__init__(self, coordinator.hass)
        assert coordinator.client.pictures
        self._fetcher: PictureFetcher = coordinator.client.pictures
        self._mercedes_me_update()

    @property
    def _picture(self) -> Picture | None:
        """Return the latest picture of this camera."""
        pictures = self._fetcher.pictures(self._vin, self.entity_description.picture_type)
        file = self.entity_description.file
        return next((picture for picture in pictures if file in (None, picture.name.lower())), None)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes, with the name the car gave the picture."""
        attributes = super().extra_state_attributes
        if picture := self._picture:
            attributes["file"] = picture.name
        return attributes

    async def async_image(self) -> bytes | None:
        """Return the image."""
        picture = self._picture
        return picture.content if picture else None

    async def async_added_to_hass(self) -> None:
        """Listen to new pictures."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._fetcher.async_add_listener(self._vin, self.entity_description.picture_type, self._handle_new_picture)
        )

    @callback
    def _handle_new_picture(self) -> None:
        """Show a new picture."""
        self._mercedes_me_update()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Take over the availability, the pictures have a listener of their own."""
        self.async_write_ha_state()

    def _mercedes_me_update(self) -> None:
        """Take over the time and the type, a new time makes the frontend load the image."""
        if picture := self._picture:
            self._attr_content_type = picture.content_type
            self._attr_image_last_updated = picture.taken_at
