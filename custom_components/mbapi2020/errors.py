"""Define package errors."""

from __future__ import annotations

from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError


class MbapiError(HomeAssistantError):
    """Define a base error."""


class WebsocketError(MbapiError):
    """Define an error related to generic websocket errors."""


class RequestError(MbapiError):
    """Define an error related to generic websocket errors."""


class MBAuthError(ConfigEntryAuthFailed):
    """Define an error related to authentication."""


class MBAuthTemporaryError(MbapiError):
    """Define an auth server failure that says nothing about the credentials."""


class MBRateLimitedError(MBAuthTemporaryError):
    """The auth server throttled us (HTTP 429).

    Mercedes-Benz China applies an IP/account sliding window on
    ``POST /v1/login``. Retrying immediately only extends the block, so the
    config flow surfaces a "wait, then retry" message instead of "wrong PIN".
    """

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        """Store the optional Retry-After hint from the server."""
        super().__init__(message)
        self.retry_after = retry_after


class MBAuth2FAError(ConfigEntryAuthFailed):
    """Define an error related to two-factor authentication (2FA)."""


class MBLegalTermsError(ConfigEntryAuthFailed):
    """Define an error related to acceptance of legal terms."""
