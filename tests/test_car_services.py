"""Services of a car: loaded at the start, kept in the car and listed in the diagnostics report."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from aiohttp import ClientError
import pytest

from custom_components.mbapi2020 import _setup_car
from custom_components.mbapi2020.car import Car, parse_services
from custom_components.mbapi2020.const import DOMAIN
from custom_components.mbapi2020.diagnostics import async_get_config_entry_diagnostics

from .conftest import SYNTH_VIN

ANSWER = {
    "groups": [
        {
            "group": "Safety",
            "images": [{"url": "https://example.com/banner.png"}],
            "services": [
                {
                    "id": 883,
                    "name": "Exterior pictures",
                    "description": "example text",
                    "activationStatus": "ACTIVE",
                    "rights": ["EXECUTE"],
                    "licenseInformation": {"expiresSoon": False, "expiryDate": "2029-09-05T10:31:29.832Z"},
                    "bannerUrl": "https://example.com/service.png",
                },
                {"name": "without an ID", "activationStatus": "ACTIVE"},
            ],
        },
        {
            "group": "Comfort",
            "services": [{"id": 669, "name": "Lock", "activationStatus": "INACTIVE", "licenseInformation": {}}],
        },
    ],
    "prerequisites": [],
}
SERVICES = {
    669: {
        "name": "Lock",
        "group": "Comfort",
        "status": "INACTIVE",
        "rights": [],
        "license_expiry": None,
        "license_expires_soon": None,
    },
    883: {
        "name": "Exterior pictures",
        "group": "Safety",
        "status": "ACTIVE",
        "rights": ["EXECUTE"],
        "license_expiry": "2029-09-05T10:31:29.832Z",
        "license_expires_soon": False,
    },
}


def set_up_car(answer: Any) -> Car:
    """Return the car after its setup, with this answer of the services endpoint."""

    async def _empty(vin: str) -> dict:
        return {}

    async def _services(vin: str) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    webapi = SimpleNamespace(
        get_car_capabilities=_empty, get_car_capabilities_commands=_empty, get_car_services=_services
    )
    client = SimpleNamespace(webapi=webapi, cars={}, write_debug_json_output=None)
    hass = SimpleNamespace(async_add_executor_job=lambda *args: None)
    asyncio.run(_setup_car(hass, SimpleNamespace(client=client), SimpleNamespace(options={}), {"vin": SYNTH_VIN}, {}))
    return client.cars[SYNTH_VIN]


def test_services_are_kept_by_id() -> None:
    """Only what tells the state of a service is kept, sorted by the ID."""
    services = set_up_car(ANSWER).services

    assert services == SERVICES
    assert list(services) == [669, 883]


@pytest.mark.parametrize(
    "answer", [ClientError("down"), None, [], {}, {"code": 403, "errors": ["denied"]}, {"groups": None}]
)
def test_car_is_set_up_without_services(answer: Any) -> None:
    """A region without the endpoint must not lose the car."""
    assert set_up_car(answer).services == {}


def test_services_are_in_the_diagnostics_report() -> None:
    """The report lists the services without the texts and links for the app."""
    car = Car(SYNTH_VIN)
    car.services = parse_services(ANSWER)
    entry = SimpleNamespace(entry_id="entry", as_dict=lambda: {"options": {}}, options={}, data={})
    hass = SimpleNamespace(data={DOMAIN: {"entry": SimpleNamespace(client=SimpleNamespace(cars={SYNTH_VIN: car}))}})

    report = asyncio.run(async_get_config_entry_diagnostics(hass, entry))

    services = next(iter(report["cars"][0].values()))["services"]
    assert services == {str(service_id): service for service_id, service in SERVICES.items()}
    assert "example" not in str(services)
