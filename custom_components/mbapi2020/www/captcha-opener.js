/*
 * MercedesME / mercedes_cn 滑块验证页「新标签页打开」助手
 * 通过 frontend.add_extra_js_url() 注入，两个集成共用同一份逻辑。
 *
 * 为什么要这么写：
 *   1. Home Assistant 前端会拦截同源 <a> 的点击，用 pushState 走 SPA 路由，
 *      `/api/xxx/captcha/...` 不是任何 panel，结果就是"点一下回到首页"。
 *      前端源码里的判断：if (a.target) return;  —— 带 target 的链接它不接管。
 *   2. 服务端事件里调 window.open() 没有用户手势，会被浏览器当弹窗拦截，
 *      必然失败。所以改成在真实点击的捕获阶段自己开标签页。
 */
(function () {
  "use strict";

  // 幂等：万一 index.html 里被注入了两次，也只跑一遍，避免一点开两个标签页
  if (window.__mbCaptchaOpenerLoaded) { return; }
  window.__mbCaptchaOpenerLoaded = true;

  var HREF_RE = /\/api\/(?:mbapi2020|mercedes_cn)\/captcha\/[A-Za-z0-9_-]+/;
  var EVENTS = ["mbapi2020_open_captcha", "mercedes_cn_open_captcha"];
  var STYLE_ID = "mb-captcha-link-style";

  function isCaptchaLink(node) {
    return !!(node && node.tagName === "A" && node.href && HREF_RE.test(node.href));
  }

  function findCaptchaAnchor(ev) {
    var path = ev && ev.composedPath ? ev.composedPath() : [];
    var i;
    for (i = 0; i < path.length; i++) {
      if (isCaptchaLink(path[i])) { return path[i]; }
    }
    // 兜底：事件目标不是 Shadow DOM 内的元素时
    var t = ev && ev.target;
    if (t && t.closest) {
      var a = t.closest("a[href]");
      if (isCaptchaLink(a)) { return a; }
    }
    return null;
  }

  function openTab(url) {
    var win = null;
    try { win = window.open(url, "_blank"); } catch (e) { win = null; }
    if (win) {
      try { win.opener = null; } catch (e) { /* 跨源时不允许写，忽略 */ }
      try { win.focus(); } catch (e) { /* 忽略 */ }
    }
    return win;
  }

  // ---- 1. 点击拦截（真实手势，不会被弹窗拦截） ----------------------------
  window.addEventListener(
    "click",
    function (ev) {
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
      var a = findCaptchaAnchor(ev);
      if (!a) { return; }
      var win = openTab(a.href);
      if (win) {
        // 已自己开了新标签页，阻止 HA 的 SPA 路由和浏览器默认行为，避免双开
        ev.preventDefault();
        ev.stopPropagation();
      }
      // window.open 返回 null（极少见）时不阻止默认行为，
      // 下面补的 target=_blank 会让浏览器原生开新标签页。
    },
    true
  );

  // ---- 2. 给链接补 target/rel：HA 看到 target 就放弃接管 -------------------
  function patchAnchors() {
    var roots = [document];
    var budget = 6000;
    var patched = 0;
    while (roots.length && budget > 0) {
      var root = roots.pop();
      var list;
      try { list = root.querySelectorAll("a[href]"); } catch (e) { list = []; }
      budget -= list.length + 1;
      for (var i = 0; i < list.length; i++) {
        var a = list[i];
        if (HREF_RE.test(a.href) && a.getAttribute("target") !== "_blank") {
          a.setAttribute("target", "_blank");
          a.setAttribute("rel", "external noopener noreferrer");
          patched += 1;
        }
      }
      var all;
      try { all = root.querySelectorAll("*"); } catch (e) { all = []; }
      budget -= all.length + 1;
      for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) { roots.push(all[j].shadowRoot); }
      }
    }
    return patched;
  }

  function patchSoon() {
    try { patchAnchors(); } catch (e) { /* 忽略，绝不影响 HA 本身 */ }
  }

  patchSoon();
  window.setInterval(patchSoon, 1000);

  // ---- 3. 服务端事件：只做高亮提醒，不再尝试 window.open -------------------
  function addStyle() {
    if (document.getElementById(STYLE_ID)) { return; }
    var s = document.createElement("style");
    s.id = STYLE_ID;
    s.textContent =
      "@keyframes mbCaptchaPulse{0%,100%{box-shadow:0 0 0 0 rgba(21,122,77,.55)}" +
      "50%{box-shadow:0 0 0 6px rgba(21,122,77,0)}}" +
      "a.mb-captcha-hint{border-radius:6px;padding:2px 4px;" +
      "animation:mbCaptchaPulse 1.6s ease-in-out 4;font-weight:600}";
    (document.head || document.documentElement).appendChild(s);
  }

  function highlight() {
    addStyle();
    var roots = [document];
    var budget = 6000;
    while (roots.length && budget > 0) {
      var root = roots.pop();
      var list;
      try { list = root.querySelectorAll("a[href]"); } catch (e) { list = []; }
      budget -= list.length + 1;
      for (var i = 0; i < list.length; i++) {
        var a = list[i];
        if (!HREF_RE.test(a.href)) { continue; }
        a.classList.add("mb-captcha-hint");
        try { a.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) { /* 忽略 */ }
      }
      var all;
      try { all = root.querySelectorAll("*"); } catch (e) { all = []; }
      budget -= all.length + 1;
      for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) { roots.push(all[j].shadowRoot); }
      }
    }
  }

  function waitForHass() {
    return new Promise(function (resolve) {
      function poll() {
        var root = document.querySelector("home-assistant");
        if (root && root.hass && root.hass.connection) {
          resolve(root.hass);
          return;
        }
        window.setTimeout(poll, 250);
      }
      poll();
    });
  }

  waitForHass()
    .then(function (hass) {
      EVENTS.forEach(function (name) {
        try {
          hass.connection.subscribeEvents(function () {
            highlight();
          }, name);
        } catch (e) { /* 忽略 */ }
      });
    })
    .catch(function () { /* 忽略 */ });
})();
