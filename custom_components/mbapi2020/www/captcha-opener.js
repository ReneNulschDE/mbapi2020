/*
 * MercedesME / mercedes_cn - open the captcha page in a new tab.
 * Injected via frontend.add_extra_js_url(); both integrations share this file.
 *
 * Why this is needed:
 *   1. The Home Assistant frontend intercepts clicks on same-origin <a>
 *      elements and routes them through pushState. `/api/xxx/captcha/...` is
 *      not a panel, so the user simply lands back on the dashboard.
 *      The check in the frontend bundle is `if (a.target) return;` - a link
 *      that carries a target attribute is not hijacked.
 *   2. Calling window.open() from a server-side event has no user gesture and
 *      is therefore blocked as a popup. So the tab is opened from a real click
 *      in the capture phase instead.
 */
(function () {
  "use strict";

  // Idempotent: even if the file is injected twice, run only once so a single
  // click cannot open two tabs.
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
    // Fallback for when the event target is not inside a shadow root.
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
      try { win.opener = null; } catch (e) { /* not writable cross-origin, ignore */ }
      try { win.focus(); } catch (e) { /* ignore */ }
    }
    return win;
  }

  // ---- 1. Click interception (real user gesture, so not popup-blocked) ----
  window.addEventListener(
    "click",
    function (ev) {
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
      var a = findCaptchaAnchor(ev);
      if (!a) { return; }
      var win = openTab(a.href);
      if (win) {
        // The tab is already open: stop HA's SPA routing and the browser
        // default action, otherwise it opens twice.
        ev.preventDefault();
        ev.stopPropagation();
      }
      // If window.open returned null (rare), let the default action run; the
      // target=_blank added below makes the browser open the tab natively.
    },
    true
  );

  // ---- 2. Add target/rel to the links: HA ignores links that have target ----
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
    try { patchAnchors(); } catch (e) { /* ignore, must never break HA itself */ }
  }

  patchSoon();
  window.setInterval(patchSoon, 1000);

  // ---- 3. Server event: highlight the link only, never call window.open ----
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
        try { a.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) { /* ignore */ }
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
        } catch (e) { /* ignore */ }
      });
    })
    .catch(function () { /* ignore */ });
})();
