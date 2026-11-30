"""China YiDun slide-captcha callback for the mobile-connect login flow.

Mercedes-Benz China protects ``POST /v1/login`` (the "send me a 6-digit PIN"
call) with a YiDun slider captcha.  The official app renders it inside a
WKWebView; there is no referrer allow-list, so the same captcha can be solved
in a normal browser.

The page that renders it must *not* live on the Home Assistant origin: the
YiDun SDK is a third-party script and would be able to read the HA auth tokens
stored in ``localStorage``.  The page is therefore a small static file served
from this repository's GitHub Pages (``docs/captcha/index.html``), and this
module only provides the callback.

Flow:
  * the config flow returns an external step pointing at the static page, with
    the HA base URL, the flow id and the captcha id as query parameters,
  * the user solves the slide; the page navigates back here with ``?token=``,
  * the token is stored and the flow is resumed with the ``captcha_done`` step.

The token travels as a query parameter on purpose: the page is served over
https while Home Assistant is often plain http, and an XHR or form POST from
https to http is blocked as mixed content - a top-level navigation is not.  The
token is single use, expires after ten minutes and is worthless without the
account password and the TAN.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from aiohttp import web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import UnknownFlow

from .const import DOMAIN, YIDUN_TOKEN_PREFIX

_LOGGER = logging.getLogger(__name__)

# How long a submitted token stays usable (seconds).  The BFF rejects old
# tokens; ten minutes is plenty to click through the resumed flow.
TOKEN_TTL = 600

STORE_KEY = "china_captcha_tokens"
_VIEW_REGISTERED = f"{DOMAIN}_china_captcha_view_registered"


def ensure_captcha_view(hass: HomeAssistant) -> None:
    """Register the captcha callback view exactly once (idempotent)."""
    if hass.data.get(_VIEW_REGISTERED):
        return
    hass.http.register_view(MbapiChinaCaptchaView())
    hass.data[_VIEW_REGISTERED] = True
    _LOGGER.debug("%s china captcha view registered", DOMAIN)


def consume_captcha_token(hass: HomeAssistant, flow_id: str) -> str | None:
    """Pop the token stored for ``flow_id``; return None if missing/expired."""
    store: dict[str, dict[str, Any]] = hass.data.get(DOMAIN, {}).get(STORE_KEY, {})
    entry = store.pop(flow_id, None)
    if not entry:
        return None
    if time.time() - float(entry.get("ts", 0)) > TOKEN_TTL:
        return None
    token = str(entry.get("token", ""))
    return token or None


async def _resume_flow(hass: HomeAssistant, flow_id: str) -> None:
    """Let the waiting flow continue with the stored token."""
    try:
        await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "captcha_done"})
    except (UnknownFlow, ValueError) as err:
        # The dialog was closed or a second callback arrived first.
        _LOGGER.debug("Could not resume flow %s: %s", flow_id, err)


class MbapiChinaCaptchaView(HomeAssistantView):
    """Accept the token that the static captcha page navigates back with."""

    url = f"/api/{DOMAIN}/captcha/{{flow_id}}"
    name = f"api:{DOMAIN}:captcha"
    # The flow id is a random, single-use id and acts as the capability: the
    # page is opened in a browser tab, which cannot carry a bearer token.
    requires_auth = False

    async def get(self, request: web.Request, flow_id: str) -> web.Response:
        """Store the token from the query string and resume the flow."""
        hass: HomeAssistant = request.app[KEY_HASS]
        if self._get_flow(hass, flow_id) is None:
            return web.Response(
                text=_message_page("链接无效", "This captcha link is unknown or has already been used."),
                status=404,
                content_type="text/html",
            )

        token = (request.query.get("token") or "").strip()
        if not token:
            return web.Response(
                text=_message_page("缺少验证结果", "No captcha result was received. Open the flow again."),
                status=400,
                content_type="text/html",
            )
        if YIDUN_TOKEN_PREFIX and not token.startswith(YIDUN_TOKEN_PREFIX):
            _LOGGER.warning("Captcha token has unexpected prefix: %s...", token[:12])

        domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
        store: dict[str, dict[str, Any]] = domain_data.setdefault(STORE_KEY, {})
        # One token per flow id; expired entries are dropped on every request,
        # so the store never grows beyond the number of running flows.
        self._prune(store)
        if flow_id in store:
            return web.Response(text=_done_page(), content_type="text/html")
        store[flow_id] = {"token": token, "ts": time.time()}
        _LOGGER.debug("China captcha token received for flow %s (len=%d)", flow_id, len(token))

        # Resuming needs an event loop turn of its own: the flow step calls
        # back into HA and must not run inside this request handler.
        hass.async_create_task(_resume_flow(hass, flow_id))
        return web.Response(text=_done_page(), content_type="text/html")

    @staticmethod
    def _prune(store: dict[str, dict[str, Any]]) -> None:
        """Drop expired tokens."""
        now = time.time()
        for key in [k for k, v in store.items() if now - float(v.get("ts", 0)) > TOKEN_TTL]:
            store.pop(key, None)

    @staticmethod
    def _get_flow(hass: HomeAssistant, flow_id: str) -> dict[str, Any] | None:
        """Return the progress entry of a running flow of this domain, or None."""
        try:
            flow = hass.config_entries.flow.async_get(flow_id)
        except UnknownFlow:
            return None
        return flow if flow.get("handler") == DOMAIN else None


_STYLE = """
  body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         margin:0; padding:24px; background:#f5f6f8; color:#1a1a1a; }
  .card { max-width:460px; margin:0 auto; background:#fff; border-radius:14px;
          padding:28px; box-shadow:0 4px 20px rgba(0,0,0,.08); }
  h1 { font-size:19px; margin:0 0 8px; }
  p { font-size:14px; line-height:1.7; color:#444; margin:0; }
"""


def _done_page() -> str:
    """Build the page shown after the token has been accepted."""
    return (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>验证成功</title><style>" + _STYLE + "</style></head>"
        '<body><div class="card"><h1>✓ 验证成功</h1>'
        "<p>可以关闭此页面，回到 Home Assistant 窗口，流程会自动继续。</p>"
        "</div></body></html>"
    )


def _message_page(title: str, text: str) -> str:
    """Build a small page for the error cases."""
    return (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{title}</title><style>" + _STYLE + "</style></head>"
        f'<body><div class="card"><h1>{title}</h1><p>{text}</p></div></body></html>'
    )
