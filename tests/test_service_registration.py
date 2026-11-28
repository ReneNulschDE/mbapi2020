"""Every registered service is described and translated, and removed on unload.

A service registered without a matching services.yaml entry shows no fields
in the UI, and one whose yaml key is misspelled is described under a name
that does not exist (hv_battery_stop_conditioninge_stop did).

The HV battery conditioning services are described but deliberately not
registered yet; DISABLED_SERVICES lists them.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import yaml

from custom_components.mbapi2020.const import DOMAIN
from custom_components.mbapi2020.services import remove_services, setup_services

from .conftest import REPO_ROOT

COMPONENT = REPO_ROOT / "custom_components" / "mbapi2020"

# Described in services.yaml and en.json, registration switched off on purpose.
DISABLED_SERVICES = {"hv_battery_start_conditioning", "hv_battery_stop_conditioning"}


class _FakeServices:
    """Record the service names the integration registers and removes."""

    def __init__(self) -> None:
        self.registered: set[str] = set()
        self.removed: set[str] = set()

    def async_register(self, domain: str, service: str, handler, schema=None) -> None:
        assert domain == DOMAIN
        self.registered.add(service)

    def async_remove(self, domain: str, service: str) -> None:
        assert domain == DOMAIN
        self.removed.add(service)


def _registered_services() -> _FakeServices:
    services = _FakeServices()
    hass = SimpleNamespace(data={DOMAIN: {}}, services=services)
    setup_services(hass)
    remove_services(hass)
    return services


def test_registered_services_match_services_yaml() -> None:
    """services.yaml describes exactly the registered services plus the disabled ones."""
    described = set(yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8")))
    registered = _registered_services().registered
    assert registered | DISABLED_SERVICES == described
    assert not registered & DISABLED_SERVICES


def test_registered_services_are_translated() -> None:
    """Every registered service has an entry in the English translation."""
    translated = set(json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))["services"])
    assert _registered_services().registered <= translated


def test_registered_services_are_removed_on_unload() -> None:
    """Unloading removes every service that setup registered."""
    services = _registered_services()
    assert services.removed == services.registered


def test_disabled_services_are_described_and_translated() -> None:
    """The disabled services keep a valid description, ready to be switched on."""
    described = set(yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8")))
    translated = set(json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))["services"])
    assert described >= DISABLED_SERVICES
    assert translated >= DISABLED_SERVICES
