"""Names of the entities come from the translations, their entity IDs do not."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from custom_components.mbapi2020 import const, cover, image, number, sensor, switch
from custom_components.mbapi2020.sensor import MercedesMESensor
from homeassistant.components.sensor import SensorDeviceClass

from .conftest import REPO_ROOT, SYNTH_VIN, make_client

TRANSLATIONS = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations")
CONFIGS = {
    "binary_sensor": const.BinarySensors,
    "button": const.BUTTONS,
    "device_tracker": const.DEVICE_TRACKER,
    "lock": const.LOCKS,
    "sensor": const.SENSORS | const.SENSORS_POLL,
}
DESCRIPTIONS = {
    "cover": cover.WINDOW_COVER_DESCRIPTIONS + cover.BLIND_COVER_DESCRIPTIONS,
    "image": image.IMAGE_DESCRIPTIONS,
    "number": number.NUMBER_DESCRIPTIONS,
    "sensor": [sensor.CHARGING_LAST_SESSION, sensor.CHARGING_ENERGY_TOTAL, sensor.CHARGING_COST_TOTAL],
    "switch": switch.SWITCH_DESCRIPTIONS,
}


def entities(language: str) -> dict[str, dict]:
    """Return the translated entities of a language."""
    return json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))["entity"]


def names_in_code() -> dict[tuple[str, str], str]:
    """Return the names of all entities in the code, by platform and translation key."""
    names = {
        (platform, key.lower()): config[const.SensorConfigFields.DISPLAY_NAME.value]
        for platform, configs in CONFIGS.items()
        for key, config in configs.items()
    }
    for platform, descriptions in DESCRIPTIONS.items():
        names |= {(platform, description.translation_key): description.name for description in descriptions}
    return names


def test_english_names_match_the_code() -> None:
    """An entity without an English name would show up without a name in every language."""
    translated = {
        (platform, key): entity.get("name") for platform, keys in entities("en").items() for key, entity in keys.items()
    }
    code = names_in_code()

    assert {key: translated.get(key) for key in code} == code


def test_every_entity_has_a_german_name() -> None:
    """A missing or misspelled key would silently leave the English name."""
    german = {
        (platform, key) for platform, keys in entities("de").items() for key, entity in keys.items() if "name" in entity
    }

    assert german == set(names_in_code())


def test_german_names_are_unique() -> None:
    """Two entities of a car with the same name could not be told apart, also on different platforms."""
    names = [entity["name"] for keys in entities("de").values() for entity in keys.values() if "name" in entity]

    assert len(names) == len(set(names))


def test_entity_id_is_english() -> None:
    """The entity ID is suggested in English, the name is left to the translation."""
    client = make_client()
    client.cars[SYNTH_VIN] = SimpleNamespace(finorvin=SYNTH_VIN, licenseplate="T")
    coordinator = SimpleNamespace(
        hass=None, client=client, config_entry=SimpleNamespace(options={}), last_update_success=True
    )
    odometer = MercedesMESensor("odometer", const.SENSORS["odometer"], SYNTH_VIN, coordinator)

    assert odometer.suggested_object_id == "Odometer"
    assert not hasattr(odometer, "_attr_name")
    assert odometer.translation_key == "odometer"


def test_translated_states_are_no_dates() -> None:
    """The frontend formats the state of a date sensor as a date and never looks up its translation."""
    sensors = const.SENSORS | const.SENSORS_POLL
    dates = {
        key.lower()
        for key, config in sensors.items()
        if config[const.SensorConfigFields.DEVICE_CLASS.value] in (SensorDeviceClass.DATE, SensorDeviceClass.TIMESTAMP)
    }

    assert {key for key, entity in entities("en")["sensor"].items() if "state" in entity} & dates == set()
