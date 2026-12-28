"""The dialogs explain themselves, and none of them shows an internal code."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import REPO_ROOT

TRANSLATIONS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in Path(REPO_ROOT, "custom_components", "mbapi2020", "translations").glob("*.json")
}


def texts(content: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Return the texts of a translation by their full key."""
    result: dict[str, str] = {}
    for key, value in content.items():
        result |= texts(value, f"{prefix}{key}.") if isinstance(value, dict) else {f"{prefix}{key}": value}
    return result


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_option_is_explained(language: str) -> None:
    """The name alone does not tell what an option is good for."""
    step = TRANSLATIONS[language]["options"]["step"]["init"]

    assert step["data_description"].keys() == step["data"].keys()


def test_german_is_complete() -> None:
    """A missing text would show up in English."""
    assert texts(TRANSLATIONS["en"]).keys() - texts(TRANSLATIONS["de"]).keys() == set()


@pytest.mark.parametrize("language", sorted(TRANSLATIONS))
def test_errors_are_no_codes(language: str) -> None:
    """Without a translation Home Assistant shows the English text, with the code as text only the code."""
    errors = TRANSLATIONS[language].get("config", {}).get("error", {})

    assert [key for key, text in errors.items() if key == text] == []
