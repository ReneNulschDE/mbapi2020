"""The widget vehicleattributes request: error responses and the alternating OS profile.

A request with a full URL used to hand the body of an error response to the
parser. The widget endpoint answered 400 with an empty body for weeks and the
only trace was "No VIN in the vehicleattributes response" at debug level.

The endpoint returns a different attribute set depending on ris-os-name, so
the pull path alternates between the iOS and the Android profile per car.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.const import REGION_EUROPE
from custom_components.mbapi2020.webapi import WebApi

from .conftest import make_client
from .fixtures.build import SYNTH_VIN, build_rest_vehicleattributes

OTHER_VIN = "W1K0000000000OTHR"
BODY = build_rest_vehicleattributes().SerializeToString()


def _webapi(responses: list) -> WebApi:
    """WebApi whose _request answers from the list, one item per call."""
    webapi = WebApi.__new__(WebApi)
    webapi._region = REGION_EUROPE
    webapi._widget_next_android = {}
    webapi._widget_android_supported = True
    webapi._widget_failing = set()
    webapi._request = AsyncMock(side_effect=responses)
    return webapi


def _profiles(webapi: WebApi) -> list[str]:
    """Return the OS profile of every request made so far."""
    return ["android" if call.kwargs.get("os_profile") else "ios" for call in webapi._request.await_args_list]


# --- alternating profile ------------------------------------------------------------------


def test_the_profile_alternates_per_car() -> None:
    """Start with iOS, then Android, then iOS again - counted for each car on its own."""
    webapi = _webapi([BODY] * 6)

    for vin in (SYNTH_VIN, OTHER_VIN, SYNTH_VIN, OTHER_VIN, SYNTH_VIN, OTHER_VIN):
        asyncio.run(webapi.get_car_p2b_data_via_rest(vin))

    assert _profiles(webapi) == ["ios", "ios", "android", "android", "ios", "ios"]


def test_the_android_profile_sends_android_as_os_name() -> None:
    """Only the OS name and version change; usecase stays."""
    webapi = _webapi([BODY, BODY])

    asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN))
    asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN))

    kwargs = webapi._request.await_args.kwargs
    assert kwargs["os_profile"] == ("android", "14")
    assert kwargs["params"] == {"usecase": "widget_tank"}


def test_android_is_dropped_when_only_ios_works() -> None:
    """Android rejected, iOS accepted: the poll still gets data and Android is not tried again."""
    webapi = _webapi([BODY, None, BODY, BODY, BODY])

    for _ in range(4):
        assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is not None

    assert _profiles(webapi) == ["ios", "android", "ios", "ios", "ios"]
    assert webapi._widget_android_supported is False


def test_android_stays_when_both_profiles_fail() -> None:
    """Both failing is an outage, not a rejected profile - Android is kept."""
    webapi = _webapi([BODY, None, None])

    asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN))
    assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is None

    assert webapi._widget_android_supported is True


# --- failure logging ----------------------------------------------------------------------


def test_a_failing_request_warns_once_and_reports_recovery(caplog: pytest.LogCaptureFixture) -> None:
    """One warning when it starts failing, none on the following polls, one info when it works again."""
    webapi = _webapi([None, None, None, BODY])
    webapi._widget_android_supported = False  # one request per poll keeps the side effects readable

    with caplog.at_level(logging.INFO, logger="custom_components.mbapi2020.webapi"):
        assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is None
        assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is None
        assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is None
        assert asyncio.run(webapi.get_car_p2b_data_via_rest(SYNTH_VIN)) is not None

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "failed" in warnings[0].getMessage()
    assert any("works again" in r.getMessage() for r in caplog.records)


# --- _request with a full URL -------------------------------------------------------------


class _Response:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body.decode()

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None


def _webapi_with_session(response: _Response) -> tuple[WebApi, MagicMock]:
    webapi = WebApi.__new__(WebApi)
    webapi._region = REGION_EUROPE
    webapi.session_id = "SESSION"
    webapi.hass = None
    webapi._oauth = SimpleNamespace(async_get_cached_token=AsyncMock(return_value={"access_token": "t"}))
    webapi._app_version = SimpleNamespace(async_refresh=AsyncMock(), apply_webapi_headers=lambda headers: headers)
    session = MagicMock()
    session.closed = False
    session.request = MagicMock(return_value=response)
    webapi._session = session
    return webapi, session


@pytest.mark.parametrize("status", [400, 403, 500])
def test_an_error_response_is_not_returned_as_data(status: int, caplog: pytest.LogCaptureFixture) -> None:
    """The status reaches the log and the caller gets None, not the error body."""
    webapi, _ = _webapi_with_session(_Response(status, b""))

    with caplog.at_level(logging.INFO, logger="custom_components.mbapi2020.webapi"):
        data = asyncio.run(
            webapi._request("get", "", url="https://widget.example/x", return_as_json=False, ignore_errors=True)
        )

    assert data is None
    assert any(f"- {status} -" in r.getMessage() for r in caplog.records)


def test_a_success_response_is_returned() -> None:
    """200 still hands the body through."""
    webapi, _ = _webapi_with_session(_Response(200, BODY))

    data = asyncio.run(webapi._request("get", "", url="https://widget.example/x", return_as_json=False))

    assert data == BODY


def test_os_profile_overrides_the_os_headers() -> None:
    """os_profile replaces ris-os-name and ris-os-version and nothing else."""
    webapi, session = _webapi_with_session(_Response(200, BODY))

    asyncio.run(
        webapi._request("get", "", url="https://widget.example/x", return_as_json=False, os_profile=("android", "14"))
    )

    headers = session.request.call_args.kwargs["headers"]
    assert headers["ris-os-name"] == "android"
    assert headers["ris-os-version"] == "14"
    assert headers["Authorization"] == "Bearer t"


# --- client -------------------------------------------------------------------------------


def test_a_failed_request_is_not_processed() -> None:
    """None from the widget request must not reach the parser."""
    client = make_client()
    client.cars[SYNTH_VIN] = Car(SYNTH_VIN)
    client._update_geofencing_events = AsyncMock()
    client.websocket = SimpleNamespace(account_blocked=True)
    client.webapi = SimpleNamespace(get_car_p2b_data_via_rest=AsyncMock(return_value=None))
    client._process_rest_vep_update = MagicMock()

    asyncio.run(client.update_poll_states(SYNTH_VIN))

    client._process_rest_vep_update.assert_not_called()
