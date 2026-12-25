"""A refresh token rejected at runtime asks for a login and is not sent over and over.

A single rejection can be a glitch of the token endpoint, so nothing changes
until the token was rejected several times over some minutes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020 import oauth as oauth_module
from custom_components.mbapi2020.app_version import AppVersionManager
from custom_components.mbapi2020.const import REGION_EUROPE
from custom_components.mbapi2020.errors import MBAuthError, MBAuthTemporaryError
from custom_components.mbapi2020.oauth import Oauth

EXPIRED_TOKEN = {"access_token": "expired", "refresh_token": "refresh", "expires_at": 0}
NEW_TOKEN = {"access_token": "new", "refresh_token": "refresh", "expires_in": 3600}


class Backend:
    """Answers the requests of a real Oauth object and moves its clock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Build the Oauth object with an expired token."""
        self.now = 1000.0
        self.preflight_error: Exception | None = None
        self.token_error: Exception | None = MBAuthError("invalid_grant")
        self.token_requests = 0
        self.entry = MagicMock(data={"token": EXPIRED_TOKEN.copy()})
        manager = AppVersionManager(REGION_EUROPE)
        manager.async_refresh = AsyncMock()
        self.oauth = Oauth(MagicMock(), MagicMock(), REGION_EUROPE, self.entry, manager)
        self.oauth._async_request = self._request  # noqa: SLF001
        monkeypatch.setattr(oauth_module, "time", SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.now))

    async def _request(self, method: str, url: str, **_kwargs) -> dict:
        if url.endswith("/v1/config"):
            if self.preflight_error:
                raise self.preflight_error
            return {}
        self.token_requests += 1
        if self.token_error:
            raise self.token_error
        return NEW_TOKEN.copy()

    def get_token(self, after: float = 0) -> dict | None:
        """Ask for the token after the given number of seconds."""
        self.now += after
        return asyncio.run(self.oauth.async_get_cached_token())

    def reject_for_good(self) -> None:
        """Let the token be rejected until it counts as invalid."""
        for after in (0, 150, 150):
            assert self.get_token(after) is None


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Backend:
    """Return a backend that rejects the refresh token."""
    return Backend(monkeypatch)


@pytest.mark.parametrize("delays", [(0,), (0, 299), (0, 600), (0, 0, 0, 0, 0), (0, 10, 20, 40, 80)])
def test_glitch_starts_no_reauth(backend: Backend, delays: tuple[int, ...]) -> None:
    """Too few rejections, or many within a short time, keep today's retries."""
    for after in delays:
        assert backend.get_token(after) is None

    backend.entry.async_start_reauth.assert_not_called()
    assert backend.token_requests == len(delays)

    backend.token_error = None
    assert backend.get_token(10)["access_token"] == "new"


def test_lasting_rejection_starts_reauth_and_stops_requests(backend: Backend) -> None:
    """The user is asked to log in, and the token is only sent once an hour."""
    backend.reject_for_good()

    backend.entry.async_start_reauth.assert_called_once_with(backend.oauth._hass)  # noqa: SLF001
    assert backend.token_requests == 3

    for _ in range(29):
        assert backend.get_token(120) is None
    assert backend.token_requests == 3

    assert backend.get_token(120) is None
    assert backend.token_requests == 4


def test_recovers_without_login(backend: Backend) -> None:
    """If the endpoint was wrong, the hourly attempt brings the token back and resets the count."""
    backend.reject_for_good()
    backend.token_error = None
    assert backend.get_token(3600)["access_token"] == "new"

    backend.token_error = MBAuthError("invalid_grant")
    assert backend.get_token(4000) is None
    backend.entry.async_start_reauth.assert_called_once()


def test_valid_token_between_rejections_resets_the_count(backend: Backend) -> None:
    """Only rejections in a row count."""
    backend.get_token()
    backend.get_token(400)
    backend.token_error = None
    backend.get_token(10)
    backend.token_error = MBAuthError("invalid_grant")
    backend.get_token(4000)

    backend.entry.async_start_reauth.assert_not_called()


@pytest.mark.parametrize(
    ("preflight_error", "token_error"),
    [(MBAuthError("HTTP 403"), None), (None, MBAuthTemporaryError("HTTP 429")), (None, TimeoutError())],
)
def test_other_failures_never_count(
    backend: Backend, preflight_error: Exception | None, token_error: Exception | None
) -> None:
    """The preflight goes out without the token; outages and throttling say nothing about it."""
    backend.preflight_error = preflight_error
    backend.token_error = token_error

    for _ in range(10):
        with pytest.raises((MBAuthError, MBAuthTemporaryError, TimeoutError)):
            backend.get_token(120)

    backend.entry.async_start_reauth.assert_not_called()
