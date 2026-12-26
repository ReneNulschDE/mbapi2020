"""The login form only blames the credentials when they were rejected."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError
import pytest

from custom_components.mbapi2020.config_flow import ConfigFlow
from custom_components.mbapi2020.const import REGION_EUROPE
from custom_components.mbapi2020.errors import MBAuthError, MBAuthTemporaryError, MBRateLimitedError
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

from .test_oauth_timeout import make_error_context, make_oauth, make_session

USERNAME = "driver@example.invalid"

STATUS_ERRORS = [
    (400, MBAuthError),
    (401, MBAuthError),
    (403, MBAuthError),
    (429, MBRateLimitedError),
    (500, MBAuthTemporaryError),
    (503, MBAuthTemporaryError),
]


def login(session: MagicMock) -> None:
    """Run the real login on a stubbed session, without waiting between the attempts."""
    oauth, _, _ = make_oauth(make_session())
    with (
        patch("custom_components.mbapi2020.oauth.async_create_clientsession", return_value=session),
        patch("custom_components.mbapi2020.oauth.aiohttp.CookieJar"),
        patch("custom_components.mbapi2020.oauth.asyncio.sleep", AsyncMock()),
    ):
        asyncio.run(oauth.async_login_new(USERNAME, "test-password"))


@pytest.mark.parametrize(("status", "expected"), STATUS_ERRORS)
def test_login_status(status: int, expected: type[Exception]) -> None:
    """Throttling and server errors are not reported as rejected credentials."""
    session = make_session()
    session.request.return_value = make_error_context(status, "error")

    with pytest.raises(expected) as raised:
        login(session)

    assert type(raised.value) is expected
    # Only gateway errors are retried, as before; a 429 never is
    assert session.request.call_count == (3 if status == 503 else 1)


@pytest.mark.parametrize(("status", "expected"), STATUS_ERRORS)
@pytest.mark.parametrize(
    ("step", "args"),
    [
        ("_submit_legal_consent", ("DE", "DE")),
        ("_resume_authorization", ("/resume", "token")),
        ("_exchange_code_for_tokens", ("code",)),
    ],
)
def test_later_login_steps(step: str, args: tuple, status: int, expected: type[Exception]) -> None:
    """The steps after the password tell the errors apart too."""
    session = make_session()
    session.post.return_value = make_error_context(status, "error")
    oauth, _, _ = make_oauth(session)
    oauth.code_verifier = "verifier"

    with pytest.raises(expected) as raised:
        asyncio.run(getattr(oauth, step)(*args))

    assert type(raised.value) is expected


@pytest.mark.parametrize("error", [ClientConnectionError(), TimeoutError()])
def test_login_without_connection(error: Exception) -> None:
    """A connection problem says nothing about the credentials."""
    session = make_session()
    session.request.side_effect = error

    with pytest.raises(MBAuthTemporaryError):
        login(session)


@pytest.mark.parametrize("reauth", [False, True])
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (MBRateLimitedError("HTTP 429"), "login_rate_limited"),
        (MBAuthTemporaryError("HTTP 503"), "cannot_connect"),
        (MBAuthError("rejected"), "invalid_auth"),
    ],
)
def test_form_error(error: Exception, expected: str, reauth: bool) -> None:
    """The form names the reason and stays open."""
    flow = ConfigFlow()
    flow.hass = MagicMock()
    flow.context = {}
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()  # noqa: SLF001
    flow._region = REGION_EUROPE  # noqa: SLF001
    flow._reauth_mode = reauth  # noqa: SLF001
    client = SimpleNamespace(oauth=SimpleNamespace(async_login_new=AsyncMock(side_effect=error)))

    with (
        patch("custom_components.mbapi2020.config_flow.Client", return_value=client),
        patch("custom_components.mbapi2020.config_flow.async_get_clientsession"),
    ):
        result = asyncio.run(flow.async_step_credentials({CONF_USERNAME: USERNAME, CONF_PASSWORD: "test-password"}))

    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": expected}
