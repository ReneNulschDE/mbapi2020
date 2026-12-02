"""Coverage for how request_pin reports a rejected account name."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.mbapi2020.errors import MBAuthError, MBInvalidUsernameError

from .test_oauth_timeout import make_context, make_oauth, make_session


def make_error_context(status: int, body: dict) -> MagicMock:
    """Return an error response with a JSON body, without network I/O."""
    response = MagicMock()
    response.status = status
    response.headers = {}
    response.text = AsyncMock(return_value=json.dumps(body))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=False)
    return context


INVALID_USERNAME_BODY = {
    "code": ["3008"],
    "errors": [{"description": "Please enter a valid email address or telephone number.", "fieldName": "x"}],
}


def test_invalid_username_raises_dedicated_error() -> None:
    """BFF code 3008 becomes MBInvalidUsernameError, still an MBAuthError."""
    session = make_session()
    session.request.side_effect = [make_context({}), make_error_context(400, INVALID_USERNAME_BODY)]
    oauth, _, _ = make_oauth(session)

    with pytest.raises(MBInvalidUsernameError) as exc_info:
        asyncio.run(oauth.request_pin("not-an-account", "test-nonce"))

    assert isinstance(exc_info.value, MBAuthError)
    assert exc_info.value.error_codes == ("3008",)


@pytest.mark.parametrize(
    "body",
    [
        {"code": ["1001"], "errors": [{"description": "other"}]},
        {"code": "3009", "errors": []},
        {"unexpected": True},
    ],
)
def test_other_rejections_stay_generic(body: dict) -> None:
    """Any other 400 stays a plain MBAuthError and keeps the parsed codes."""
    session = make_session()
    session.request.side_effect = [make_context({}), make_error_context(400, body)]
    oauth, _, _ = make_oauth(session)

    with pytest.raises(MBAuthError) as exc_info:
        asyncio.run(oauth.request_pin("test@example.invalid", "test-nonce"))

    assert not isinstance(exc_info.value, MBInvalidUsernameError)
    assert "3008" not in exc_info.value.error_codes
