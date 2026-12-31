"""A failed request is logged without the full VIN, users post their logs in public."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientResponseError
import pytest

from custom_components.mbapi2020.helper import LogHelper
from custom_components.mbapi2020.webapi import WebApi

from .conftest import SYNTH_VIN

MASKED_VIN = "W1NKM5BB6VUXXXXXX"


def make_api(status: int, body: str = "") -> WebApi:
    """Return the API with a server that answers every request with this status."""

    def raise_for_status() -> None:
        # aiohttp puts the URL into the message, and with it into the traceback
        url = f"https://server/v1/vehicle/{SYNTH_VIN}/capabilities"
        raise ClientResponseError(SimpleNamespace(real_url=url), (), status=status, message="Bad Gateway")

    response = SimpleNamespace(
        status=status,
        text=AsyncMock(return_value=body),
        json=AsyncMock(return_value=None),
        raise_for_status=raise_for_status,
    )
    session = MagicMock(closed=False)
    session.request.return_value.__aenter__ = AsyncMock(return_value=response)
    session.request.return_value.__aexit__ = AsyncMock(return_value=False)
    oauth = SimpleNamespace(async_get_cached_token=AsyncMock(return_value={"access_token": "token"}))
    app_version = SimpleNamespace(async_refresh=AsyncMock(), apply_webapi_headers=lambda headers: None)
    api = WebApi(None, oauth, session, "Europe", app_version)
    api.session_id = "session"
    return api


@pytest.mark.parametrize(
    ("status", "body"),
    [(403, ""), (403, f'{{"code": "403", "errors": ["{SYNTH_VIN}"]}}'), (403, f"no access to {SYNTH_VIN}"), (502, "")],
)
def test_failed_request(caplog: pytest.LogCaptureFixture, status: int, body: str) -> None:
    """Neither the URL, the answer of the server nor the traceback shows the serial number."""
    caplog.set_level(logging.DEBUG)

    asyncio.run(make_api(status, body).get_car_geofencing_violations(SYNTH_VIN))

    assert MASKED_VIN in caplog.text
    assert SYNTH_VIN not in caplog.text


def test_rcp_request(caplog: pytest.LogCaptureFixture) -> None:
    """The debug line of a request without an error is masked as well."""
    caplog.set_level(logging.DEBUG)
    api = make_api(200)
    api._request = AsyncMock()  # noqa: SLF001

    asyncio.run(api.get_car_rcp_supported_settings(SYNTH_VIN))
    asyncio.run(api.get_car_rcp_settings(SYNTH_VIN, "setting"))

    assert caplog.text.count(MASKED_VIN) == 2
    assert SYNTH_VIN not in caplog.text


def test_other_text_stays() -> None:
    """Only a VIN is masked, the rest of a line is needed to find the cause."""
    text = "https://server/v2/transactions/charging?year=2026&month=12 - 502 - 6f1c2b1e-0c1d-4a53-9b43-1d1b2f6f7a10"

    assert LogHelper.Mask_VINs_in_text(text) == text
