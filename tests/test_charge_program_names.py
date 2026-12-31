"""Every charge program a car can report has a name in every language."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.mbapi2020.proto import vehicle_events_pb2

from .conftest import REPO_ROOT

TRANSLATIONS = Path(REPO_ROOT, "custom_components", "mbapi2020", "translations")


def program_names(language: str) -> dict[str, str]:
    """Return the names of the charge programs in a language, by number."""
    entities = json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8")).get("entity", {})
    return entities.get("sensor", {}).get("selectedchargeprogram", {}).get("state", {})


# zh-Hans has no entity names at all and shows the English ones
LANGUAGES = sorted({path.stem for path in TRANSLATIONS.glob("*.json")} - {"zh-Hans"})


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_charge_program_has_a_name(language: str) -> None:
    """The names cover the enum of the attribute, each with a name of its own."""
    field = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["selected_charge_program"]
    programs = field.message_type.fields_by_name["value"].enum_type.values
    names = program_names(language)

    assert set(names) == {str(program.number) for program in programs}
    assert len(set(names.values())) == len(names)
