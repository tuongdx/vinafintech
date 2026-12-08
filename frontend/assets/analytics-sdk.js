/*
 * VinaFintech Analytics SDK — nhẹ, không phụ thuộc thư viện ngoài.
 *
 * - Tự ghi page view (kể cả điều hướng SPA qua history.pushState/replaceState).
 * - Gộp event vào batch, gửi bằng sendBeacon (fallback fetch keepalive).
 * - Heartbeat 30s để đo thời gian tương tác thực (không gửi khi tab ẩn).
 * - Tôn trọng Do Not Track / Global Privacy Control / cookie vnf_consent=denied.
 * - Không chạy trong iframe (trang nhúng) để tránh đếm trùng page view.
 *
 * API: window.vnfTrack(eventName, properties) · window.VinaFintechAnalytics
 */
(function () {
  "use strict";
  if (window.self !== window.top) return; // chỉ track tài liệu top-level

  var ENDPOINT = "/api/analytics";
  var HEARTBEAT_MS = 30000;
  var FLUSH_MS = 5000;
  var MAX_QUEUE = 10;
  var MAX_ENGAGEMENT_STEP = 60;

  var queue = [];
  var sending = false;
  var lastPath = null;
  var lastTrackAt = 0;
  var lastBeatAt = Date.now();
  var lastInteractionAt = Date.now();
  var stopped = false;

  function token() {
    try {
      return localStorage.getItem("vinafintech_access_token") || "";
    } catch (e) {
      return "";
    }
  }

  function optOut() {
    if (navigator.doNotTrack === "1" || navigator.globalPrivacyControl) return true;
    return document.cookie.indexOf("vnf_consent=denied") !== -1;
  }

  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      var r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  }

  function headers() {
    var h = { "Content-Type": "application/json" };
    var t = token();
    if (t) h.Authorization = "Bearer " + t;
    return h;
  }

  function post(path, body, useBeacon) {
    var url = ENDPOINT + path;
    var payload = JSON.stringify(body);
    if (useBeacon && navigator.sendBeacon) {
      try {
        return navigator.sendBeacon(url, new Blob([payload], { type: "application/json" }));
      } catch (e) {
        /* fallback fetch */
      }
    }
    try {
      fetch(url, { method: "POST", headers: headers(), body: payload, keepalive: true, credentials: "same-origin" })
        .then(function (res) {
          return res.ok ? res.json() : null;
        })
        .then(function (data) {
          if (data && (data.reason === "consent" || data.reason === "disabled")) stopped = true;
        })
        .catch(function () {});
    } catch (e) {
      /* ignore */
    }
    return true;
  }

  function utm() {
    var out = { utm_source: "", utm_medium: "", utm_campaign: "" };
    try {
      var params = new URLSearchParams(window.location.search);
      out.utm_source = (params.get("utm_source") || "").slice(0, 120);
      out.utm_medium = (params.get("utm_medium") || "").slice(0, 120);
      out.utm_campaign = (params.get("utm_campaign") || "").slice(0, 120);
    } catch (e) {}
    return out;
  }

  function pageView(force) {
    if (stopped) return;
    var now = Date.now();
    var path = window.location.pathname || "/";
    if (!force && path === lastPath && now - lastTrackAt < 1000) return; // chống đếm trùng
    lastPath = path;
    lastTrackAt = now;
    var payload = {
      page_path: path,
      page_title: (document.title || "").slice(0, 300),
      referrer: document.referrer || "",
      event_uuid: uuid(),
    };
    var u = utm();
    payload.utm_source = u.utm_source;
    payload.utm_medium = u.utm_medium;
    payload.utm_campaign = u.utm_campaign;
    post("/track/pageview", payload, false);
  }

  function enqueue(body) {
    if (stopped) return;
    queue.push(body);
    if (queue.length >= MAX_QUEUE) flush();
  }

  function flush(useBeacon) {
    if (stopped || sending || !queue.length) return;
    var batch = queue.splice(0, MAX_QUEUE);
    sending = true;
    var url = ENDPOINT + "/track/batch";
    var payload = JSON.stringify({ events: batch });
    function done() {
      sending = false;
      if (queue.length) setTimeout(flush, 200);
    }
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon(url, new Blob([payload], { type: "application/json" }));
        done();
        return;
      } catch (e) {
        /* fallback fetch */
      }
    }
    try {
      fetch(url, { method: "POST", headers: headers(), body: payload, keepalive: true, credentials: "same-origin" })
        .then(done)
        .catch(done);
    } catch (e) {
      done();
    }
  }

  function track(name, properties) {
    if (stopped || !name) return;
    enqueue({
      type: "event",
      event_name: String(name).slice(0, 80),
      properties: properties && typeof properties === "object" ? properties : {},
      page_path: window.location.pathname || "/",
      event_uuid: uuid(),
    });
  }

  function heartbeat(final) {
    if (stopped) return;
    var now = Date.now();
    var step = Math.min(MAX_ENGAGEMENT_STEP, Math.max(0, Math.round((now - lastBeatAt) / 1000)));
    lastBeatAt = now;
    if (step <= 0) return;
    post(
      "/track/pageview",
      { heartbeat: true, engagement_seconds: step, page_path: window.location.pathname || "/" },
      !!final
    );
  }

  function onInteraction() {
    lastInteractionAt = Date.now();
  }

  function hookHistory() {
    function wrap(kind) {
      var original = history[kind];
      if (typeof original !== "function") return;
      history[kind] = function () {
        var result = original.apply(this, arguments);
        setTimeout(function () {
          if (window.location.pathname !== lastPath) pageView();
        }, 250);
        return result;
      };
    }
    wrap("pushState");
    wrap("replaceState");
    window.addEventListener("popstate", function () {
      setTimeout(pageView, 250);
    });
  }

  function start() {
    if (window.__vnfAnalyticsStarted) return;
    window.__vnfAnalyticsStarted = true;
    if (optOut()) {
      stopped = true;
      return;
    }
    pageView();
    hookHistory();
    ["click", "keydown", "scroll", "touchstart"].forEach(function (evt) {
      window.addEventListener(evt, onInteraction, { passive: true });
    });
    setInterval(function () {
      if (document.visibilityState === "visible" && Date.now() - lastInteractionAt < 90000) heartbeat(false);
    }, HEARTBEAT_MS);
    setInterval(function () {
      flush(false);
    }, FLUSH_MS);

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "hidden") {
        heartbeat(true);
        flush(true);
      } else {
        lastBeatAt = Date.now();
      }
    });
    window.addEventListener("pagehide", function () {
      heartbeat(true);
      flush(true);
    });
  }

  function setConsent(status) {
    var value = status === "denied" ? "denied" : "granted";
    post("/consent", { status: value }, false);
    if (value === "denied") stopped = true;
    return value;
  }

  window.vnfTrack = track;
  window.VinaFintechAnalytics = {
    track: track,
    pageView: function () {
      return pageView(true);
    },
    setConsent: setConsent,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      setTimeout(start, 0);
    });
  } else {
    start();
  }
})();
