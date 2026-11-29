"""In-HA YiDun (NetEase) slide-captcha page for the China login flow.

Mercedes-Benz China protects ``POST /v1/login`` (the "send me a 6-digit PIN"
call) with a YiDun slider captcha.  The official app renders it inside a
WKWebView; there is no referrer allow-list, so the very same captcha can be
rendered in a plain browser — which is what this module does.

Flow:
  * the config flow asks :func:`ensure_captcha_view` to register the view
    (HA only loads ``config_flow.py`` during "Add Integration", so the
    integration's ``async_setup`` has not run yet),
  * the user opens ``/api/mbapi2020/captcha/<flow_id>`` — the page is served
    by HA, no external file needed,
  * the page POSTs the resulting ``validate`` token back to the same URL and it
    is stored in ``hass.data`` keyed by the config-flow id,
  * the config flow pops it with :func:`consume_captcha_token` and forwards it
    to the BFF as ``captchaToken``.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import (
    DOMAIN,
    YIDUN_CAPTCHA_ID,
    YIDUN_SDK_URL,
    YIDUN_TOKEN_PREFIX,
)

_LOGGER = logging.getLogger(__name__)

# How long a submitted captcha token stays valid in memory (seconds).
# The BFF rejects a token that is too old; 10 minutes is plenty for the user to
# click "Submit" after finishing the slide.
TOKEN_TTL = 600

STORE_KEY = "china_captcha_tokens"
LATEST_KEY = "china_captcha_latest"
_VIEW_REGISTERED = f"{DOMAIN}_china_captcha_view_registered"


def ensure_captcha_view(hass: HomeAssistant) -> None:
    """Register the captcha HTTP view exactly once (idempotent)."""
    if hass.data.get(_VIEW_REGISTERED):
        return
    hass.http.register_view(MbapiChinaCaptchaView())
    hass.data[_VIEW_REGISTERED] = True
    _LOGGER.debug("%s china captcha view registered", DOMAIN)


def _captcha_html() -> str:
    """Build the captcha page with the app's real captchaId/SDK injected."""
    return CAPTCHA_HTML.replace("__CAPTCHA_ID__", YIDUN_CAPTCHA_ID).replace("__SDK_URL__", YIDUN_SDK_URL)


class MbapiChinaCaptchaView(HomeAssistantView):
    """Serve the captcha page and accept the token posted back by it."""

    url = f"/api/{DOMAIN}/captcha/{{flow_id}}"
    name = f"api:{DOMAIN}:captcha"
    # The flow_id is a random HA-generated id and acts as a capability token,
    # so no bearer auth is required (the user opens this in a new browser tab).
    requires_auth = False

    async def get(self, request: web.Request, flow_id: str) -> web.Response:  # noqa: ARG002
        """Render the captcha page for this config flow."""
        return web.Response(text=_captcha_html(), content_type="text/html")

    async def post(self, request: web.Request, flow_id: str) -> web.Response:
        """Receive the validate token from the page and stash it for the flow."""
        try:
            payload: dict[str, Any] = await request.json()
        except Exception:  # noqa: BLE001 - malformed client body
            return web.json_response({"ok": False, "error": "invalid_body"}, status=400)

        validate = _normalise(payload.get("validate", ""))
        if not validate:
            return web.json_response({"ok": False, "error": "empty_token"}, status=400)
        if YIDUN_TOKEN_PREFIX and not validate.startswith(YIDUN_TOKEN_PREFIX):
            _LOGGER.warning("Captcha token has unexpected prefix: %s...", validate[:12])

        hass: HomeAssistant = request.app["hass"]
        domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
        store: dict[str, dict[str, Any]] = domain_data.setdefault(STORE_KEY, {})
        store[flow_id] = {"token": validate, "ts": time.time()}
        # Keep the newest token too: if the browser replaced the HA tab instead
        # of opening a new one, the user returns and starts a *new* flow (new
        # flow_id) - this lets that flow pick the token up without a second
        # slider round.
        domain_data[LATEST_KEY] = {"token": validate, "ts": time.time()}
        _LOGGER.debug("China captcha token received for flow %s (len=%d)", flow_id, len(validate))
        return web.json_response({"ok": True})


# How long the "most recent token" fallback stays usable (seconds).
LATEST_TTL = 300


def _normalise(raw: Any) -> str:
    """Return a plain token string from possibly nested/odd client payloads.

    Different YiDun SDK builds hand the ``validate`` value to ``onVerify`` as a
    bare string or as an object ``{validate: "CN31_..."}``; older cached pages
    may even POST that object's stringified form.
    """
    if isinstance(raw, dict):
        raw = raw.get("validate") or raw.get("token") or ""
    validate = str(raw).strip()
    if validate.startswith("{") or validate.startswith("{'"):
        try:
            import ast

            parsed = ast.literal_eval(validate)
            if isinstance(parsed, dict):
                validate = str(parsed.get("validate") or parsed.get("token") or "")
        except Exception:  # noqa: BLE001 - leave as-is when unparseable
            pass
    return validate.strip()


def consume_captcha_token(hass: HomeAssistant, flow_id: str) -> str | None:
    """Pop a fresh captcha token for ``flow_id``; return None if missing/expired."""
    domain_data: dict[str, Any] = hass.data.get(DOMAIN, {})
    store: dict[str, dict[str, Any]] = domain_data.get(STORE_KEY, {})
    entry = store.pop(flow_id, None)
    if entry:
        if time.time() - float(entry.get("ts", 0)) <= TOKEN_TTL:
            domain_data.pop(LATEST_KEY, None)
            return str(entry.get("token", ""))
        return None

    # Fallback: the flow id changed (page reloaded / tab replaced), but a token
    # was solved a moment ago.
    latest = domain_data.pop(LATEST_KEY, None)
    if latest and time.time() - float(latest.get("ts", 0)) <= LATEST_TTL:
        _LOGGER.debug("Using most recent captcha token for flow %s", flow_id)
        return str(latest.get("token", ""))
    return None


# The page text is intentionally Chinese: this page is only reachable from the
# China login flow, and the accounts that need it are Chinese. Markup is kept
# plain so it stays reviewable without reading the copy.
CAPTCHA_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MercedesME 2020 · 滑块验证</title>
<style>
  :root { --mb:#00adef; --ok:#157a4d; --err:#c62828; }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         margin:0; padding:24px; color:#1a1a1a; background:#f5f6f8; }
  .card { max-width:460px; margin:0 auto; background:#fff; border-radius:14px;
          padding:28px; box-shadow:0 4px 20px rgba(0,0,0,.08); }
  h1 { font-size:19px; margin:0 0 6px; }
  .sub { font-size:13px; color:#666; margin:0 0 20px; line-height:1.6; }
  #captcha { min-height:180px; }
  .status { margin-top:14px; font-size:14px; font-weight:600; }
  .ok { color:var(--ok); } .err { color:var(--err); }
  .steps { font-size:13px; color:#555; background:#eef6fd; border-radius:8px;
           padding:12px 14px; margin-top:20px; line-height:1.8; }
  .steps b { color:#0a6ea8; }
  .done { display:none; margin-top:16px; padding:14px; border-radius:8px;
          background:#e8f5ee; border:1px solid #b7dfc8; font-size:14px; line-height:1.7; }
  .back { margin-top:10px; padding:9px 16px; border:0; border-radius:8px;
          background:var(--ok); color:#fff; font-size:14px; cursor:pointer; }
</style>
</head>
<body>
<div class="card">
  <h1>奔驰中国 · 滑块验证</h1>
  <p class="sub">添加集成的第一步。完成滑块后，验证结果会<strong>自动回传</strong>给 Home Assistant，无需复制任何内容。</p>

  <div id="captcha"></div>
  <div id="status" class="status"></div>

  <div class="done" id="done">
    ✓ 验证成功，结果已自动回传！<br>
    请<strong>回到 Home Assistant 的添加集成窗口</strong>，点击「提交」继续。<br>
    <button class="back" onclick="backToHa()">返回 Home Assistant</button>
  </div>

  <div class="steps">
    <b>操作步骤</b><br>
    1. 在下方完成滑块（向右拖动填充拼图）<br>
    2. 看到「验证成功」提示后，回到 HA 添加集成窗口（本页可关闭）<br>
    3. 点「提交」→ 收 6 位验证码 → 完成<br>
    4. 之后用 refresh_token 自动续期，<b>无需再次滑块</b>
  </div>
</div>

<script src="__SDK_URL__"></script>
<script>
(function () {
  var CAPTCHA_ID = '__CAPTCHA_ID__';
  var statusEl = document.getElementById('status');
  var doneEl   = document.getElementById('done');

  function setStatus(msg, ok) {
    statusEl.textContent = msg || '';
    statusEl.className = 'status ' + (ok ? 'ok' : 'err');
  }

  // Close this tab when we opened it, otherwise go back to the HA page the
  // user came from (the flow dialog usually survives in the bfcache).
  function backToHa() {
    try { window.close(); } catch (e) {}
    setTimeout(function () { if (!window.closed) { history.back(); } }, 150);
  }
  window.backToHa = backToHa;

  function onVerify(err, validate) {
    if (err || !validate) {
      setStatus('验证未通过，请重试：' + (err && err.msg ? err.msg : '无结果'), false);
      return;
    }
    // Some YiDun SDK builds pass {validate: "CN31_..."} instead of the bare
    // token; normalise here so the backend always receives a string.
    if (typeof validate === 'object') {
      validate = validate.validate || validate.token || '';
    }
    if (typeof validate !== 'string' || validate.indexOf('CN31_') !== 0) {
      setStatus('验证结果格式异常，请重试', false);
      return;
    }
    setStatus('验证成功，正在回传…', true);
    fetch(location.pathname, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({validate: validate})
    })
    .then(function (r) { return r.json(); })
    .then(function (j) {
      if (j && j.ok) {
        setStatus('', true);
        doneEl.style.display = 'block';
      } else {
        setStatus('回传失败，请刷新页面重试', false);
      }
    })
    .catch(function () { setStatus('回传失败，请确认 HA 网络后重试', false); });
  }

  if (typeof initNECaptcha !== 'function') {
    setStatus('易盾 SDK 加载失败，请刷新页面', false);
    return;
  }
  initNECaptcha({
    captchaId: CAPTCHA_ID,
    element: '#captcha',
    mode: 'embed',
    width: '320px',
    onVerify: onVerify
  }, function () {
    setStatus('请完成滑块验证（向右拖动）', true);
  }, function (e) {
    setStatus('滑块初始化失败：' + JSON.stringify(e), false);
  });
})();
</script>
</body>
</html>
"""
