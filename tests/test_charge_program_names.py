"""Every charge program a car can report has a name."""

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


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_charge_program_has_a_name(language: str) -> None:
    """The names cover the enum of the attribute."""
    field = vehicle_events_pb2.VehicleStatusUpdate.DESCRIPTOR.fields_by_name["selected_charge_program"]
    programs = field.message_type.fields_by_name["value"].enum_type.values

    assert set(program_names(language)) == {str(program.number) for program in programs}


@pytest.mark.parametrize("language", sorted(path.stem for path in TRANSLATIONS.glob("*.json")))
def test_ac_dc_standard_is_not_called_unsupported(language: str) -> None:
    """Number 4 is AC/DC standard; a language without a name for it falls back to English."""
    assert program_names(language).get("4", program_names("en")["4"]) in ("AC/DC standard", "AC/DC Standard")
