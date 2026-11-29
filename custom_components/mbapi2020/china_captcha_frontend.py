"""Frontend helper that pops the China captcha page open in a new tab.

HA renders config-flow descriptions as markdown, and an anchor inside the
"Add integration" dialog replaces the SPA view instead of opening a new tab -
which loses the half finished flow.  This registers a ~30 line script that
listens for ``mbapi2020_open_captcha`` and calls ``window.open(url, "_blank")``.

Best effort: the browser may classify the call as a popup (no user gesture at
that moment). The markdown link in the dialog and the "back to HA" button on
the captcha page remain as fallbacks.
"""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

EVENT_OPEN_CAPTCHA = f"{DOMAIN}_open_captcha"
STATIC_URL = f"/{DOMAIN}_frontend"
OPENER_JS = f"{STATIC_URL}/captcha-opener.js?v=4"

_REGISTERED_KEY = f"{DOMAIN}_captcha_frontend_registered"


async def async_setup_captcha_frontend(hass: HomeAssistant) -> None:
    """Register the static path and inject the opener script (idempotent)."""
    if hass.data.get(_REGISTERED_KEY):
        return
    hass.data[_REGISTERED_KEY] = True

    try:
        from homeassistant.components import frontend
        from homeassistant.components.http import StaticPathConfig
    except ImportError:  # pragma: no cover - very old HA
        _LOGGER.debug("frontend/http helpers unavailable, skipping opener script")
        return

    www_dir = Path(__file__).parent / "www"
    try:
        await hass.http.async_register_static_paths([StaticPathConfig(STATIC_URL, str(www_dir), True)])
        frontend.add_extra_js_url(hass, OPENER_JS)
        _LOGGER.debug("captcha opener script registered at %s", OPENER_JS)
    except Exception as err:  # noqa: BLE001 - never break the config flow
        _LOGGER.warning("Could not register the captcha opener script: %s", err)


def fire_open_captcha(hass: HomeAssistant, flow_id: str, url: str) -> None:
    """Ask the browser to open ``url`` in a new tab (best effort)."""
    try:
        hass.bus.async_fire(EVENT_OPEN_CAPTCHA, {"flow_id": flow_id, "url": url})
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Could not fire %s: %s", EVENT_OPEN_CAPTCHA, err)
