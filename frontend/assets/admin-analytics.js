/* VinaFintech Analytics — điều khiển Dashboard quản trị (/QuanTri/Analytics) */
(function () {
  "use strict";

  var API = "/api";
  var state = {
    tab: "overview",
    preset: "last_7_days",
    from: "",
    to: "",
    pagesPage: 1,
    pagesQuery: "",
    pagesSort: "page_views",
    eventsPage: 1,
    eventsQuery: "",
    eventsCategory: "",
    featureSort: "events",
    loaded: false,
  };

  function token() {
    try {
      return localStorage.getItem("vinafintech_access_token") || "";
    } catch (e) {
      return "";
    }
  }

  function api(path) {
    return fetch(API + path, {
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token() },
    }).then(function (res) {
      if (!res.ok) {
        return res
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            var err = new Error((data && data.detail) || "Không tải được dữ liệu Analytics.");
            err.status = res.status;
            throw err;
          });
      }
      return res.json();
    });
  }

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmt(value) {
    var n = Number(value || 0);
    return n.toLocaleString("vi-VN", { maximumFractionDigits: 1 });
  }

  function duration(seconds) {
    var total = Math.round(Number(seconds || 0));
    var m = Math.floor(total / 60);
    var s = total % 60;
    if (m >= 60) {
      var h = Math.floor(m / 60);
      return h + "h " + (m % 60) + "m";
    }
    return m + ":" + (s < 10 ? "0" : "") + s;
  }

  function el(id) {
    return document.getElementById(id);
  }

  function rangeQuery() {
    var query = "preset=" + encodeURIComponent(state.preset);
    if (state.preset === "custom") {
      query += "&from=" + encodeURIComponent(state.from) + "&to=" + encodeURIComponent(state.to);
    }
    return query;
  }

  function setError(container, message) {
    if (container) container.innerHTML = '<div class="av-empty" style="color:#dc2626;">' + esc(message) + "</div>";
  }

  // ============================================================
  // Charts (SVG nhẹ, không cần thư viện)
  // ============================================================
  function lineChart(target, labels, series) {
    var node = typeof target === "string" ? el(target) : target;
    if (!node) return;
    if (!labels.length) {
      node.innerHTML = '<div class="av-empty">Chưa có dữ liệu</div>';
      return;
    }
    var dark = document.body.classList.contains("dark-mode");
    var gridColor = dark ? "#26303c" : "#e8eef6";
    var textColor = "#9aa8bb";
    var W = Math.max(320, node.clientWidth || 560);
    var H = 220;
    var padL = 46, padR = 14, padT = 14, padB = 28;
    var max = 1;
    series.forEach(function (s) {
      s.values.forEach(function (v) {
        if (Number(v) > max) max = Number(v);
      });
    });
    max = Math.ceil(max * 1.1);
    var count = Math.max(1, labels.length - 1);
    function x(i) {
      return labels.length === 1 ? padL + (W - padL - padR) / 2 : padL + ((W - padL - padR) * i) / count;
    }
    function y(v) {
      return padT + (H - padT - padB) * (1 - Number(v || 0) / max);
    }
    var parts = ['<svg width="' + W + '" height="' + H + '" role="img" aria-label="Biểu đồ">'];
    for (var g = 0; g <= 4; g++) {
      var gy = padT + ((H - padT - padB) * g) / 4;
      var gv = Math.round(max * (1 - g / 4));
      parts.push('<line x1="' + padL + '" y1="' + gy + '" x2="' + (W - padR) + '" y2="' + gy + '" stroke="' + gridColor + '" stroke-width="1"/>');
      parts.push('<text x="' + (padL - 8) + '" y="' + (gy + 3.5) + '" text-anchor="end" font-size="10" fill="' + textColor + '">' + fmt(gv) + "</text>");
    }
    var step = Math.max(1, Math.ceil(labels.length / 6));
    labels.forEach(function (label, i) {
      if (i % step !== 0 && i !== labels.length - 1) return;
      var short = String(label).slice(5);
      parts.push('<text x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="10" fill="' + textColor + '">' + esc(short) + "</text>");
    });
    series.forEach(function (s) {
      var color = s.color || "#2563eb";
      var points = s.values
        .map(function (v, i) {
          return x(i) + "," + y(v);
        })
        .join(" ");
      if (labels.length > 1) {
        parts.push('<polyline fill="none" stroke="' + color + '" stroke-width="2" stroke-linejoin="round" points="' + points + '"/>');
      }
      s.values.forEach(function (v, i) {
        parts.push(
          '<circle cx="' + x(i) + '" cy="' + y(v) + '" r="2.5" fill="' + color + '"><title>' +
            esc(labels[i] + ": " + fmt(v)) +
            "</title></circle>"
        );
      });
    });
    parts.push("</svg>");
    node.innerHTML = parts.join("");
  }

  function barList(target, items, labelKey, valueKey) {
    var node = typeof target === "string" ? el(target) : target;
    if (!node) return;
    if (!items || !items.length) {
      node.innerHTML = '<div class="av-empty">Chưa có dữ liệu</div>';
      return;
    }
    var max = 1;
    items.forEach(function (item) {
      max = Math.max(max, Number(item[valueKey] || 0));
    });
    node.innerHTML =
      '<div class="av-bars">' +
      items
        .map(function (item) {
          var share = item.share !== undefined ? " · " + item.share + "%" : "";
          return (
            '<div class="av-bar-row"><div class="top"><span>' +
            esc(item[labelKey]) +
            "</span><span>" +
            fmt(item[valueKey]) +
            share +
            '</span></div><div class="av-bar-track"><div class="av-bar-fill" style="width:' +
            Math.round((Number(item[valueKey] || 0) / max) * 100) +
            '%"></div></div></div>'
          );
        })
        .join("") +
      "</div>";
  }

  function table(headers, rows) {
    if (!rows.length) return '<div class="av-empty">Chưa có dữ liệu trong khoảng thời gian này.</div>';
    return (
      '<div class="av-table-wrapper"><table><thead><tr>' +
      headers
        .map(function (h) {
          return "<th>" + esc(h) + "</th>";
        })
        .join("") +
      "</tr></thead><tbody>" +
      rows
        .map(function (row) {
          return "<tr>" + row.map(function (cell) { return "<td>" + cell + "</td>"; }).join("") + "</tr>";
        })
        .join("") +
      "</tbody></table></div>"
    );
  }

  function kpis(target, items) {
    var node = el(target);
    if (!node) return;
    node.innerHTML = items
      .map(function (item) {
        return (
          '<div class="av-kpi' + (item.accent ? " accent" : "") + '"><div class="label">' + esc(item.label) +
          '</div><div class="value">' + esc(item.value) + "</div>" +
          (item.hint ? '<div class="hint">' + esc(item.hint) + "</div>" : "") +
          "</div>"
        );
      })
      .join("");
  }

  // ============================================================
  // Tab loaders
  // ============================================================
  function loadOverview() {
    var wrap = el("avOverviewKpis");
    if (wrap) wrap.innerHTML = '<div class="av-empty">Đang tải…</div>';
    api("/admin/analytics/overview?" + rangeQuery())
      .then(function (data) {
        var k = data.kpis;
        kpis("avOverviewKpis", [
          { label: "Tổng visitor", value: fmt(k.total_visitors), hint: "Theo cookie visitor_id" },
          { label: "Unique visitor", value: fmt(k.unique_visitors), hint: "Định danh đã hợp nhất" },
          { label: "Visitor mới", value: fmt(k.new_visitors) },
          { label: "Visitor quay lại", value: fmt(k.returning_visitors) },
          { label: "Người dùng đăng ký", value: fmt(k.registered_users) },
          { label: "Khách ẩn danh", value: fmt(k.anonymous_visitors) },
          { label: "DAU", value: fmt(k.dau), hint: "Ngày cuối kỳ" },
          { label: "WAU", value: fmt(k.wau), hint: "7 ngày tính đến cuối kỳ" },
          { label: "MAU", value: fmt(k.mau), hint: "30 ngày tính đến cuối kỳ" },
          { label: "Session", value: fmt(k.total_sessions), accent: true },
          { label: "Page view", value: fmt(k.page_views), accent: true },
          { label: "Event", value: fmt(k.total_events), accent: true },
          { label: "Thời lượng phiên TB", value: duration(k.avg_session_duration_seconds) },
          { label: "Thời gian tương tác TB", value: duration(k.avg_engagement_seconds) },
          { label: "Bounce rate", value: k.bounce_rate + "%" },
          { label: "Trang / phiên", value: fmt(k.pages_per_session) },
          { label: "Phiên / người dùng", value: fmt(k.sessions_per_user) },
        ]);
        var labels = data.series.map(function (row) { return row.date; });
        lineChart("avChartUsers", labels, [
          { name: "Visitor", color: "#2563eb", values: data.series.map(function (r) { return r.visitors; }) },
        ]);
        lineChart("avChartSessions", labels, [
          { name: "Session", color: "#0ea5e9", values: data.series.map(function (r) { return r.sessions; }) },
        ]);
        lineChart("avChartPageviews", labels, [
          { name: "Page view", color: "#8b5cf6", values: data.series.map(function (r) { return r.page_views; }) },
        ]);
        lineChart("avChartNewReturning", labels, [
          { name: "Mới", color: "#16a34a", values: data.series.map(function (r) { return r.new_visitors; }) },
          { name: "Quay lại", color: "#f59e0b", values: data.series.map(function (r) { return r.returning_visitors; }) },
        ]);
        var legend = el("avLegendNewReturning");
        if (legend) {
          legend.innerHTML =
            '<span><i style="background:#16a34a"></i>Visitor mới</span>' +
            '<span><i style="background:#f59e0b"></i>Visitor quay lại</span>';
        }
        setUpdated(data.range);
      })
      .catch(function (err) { setError(wrap, err.message); });
  }

  function loadUsers() {
    api("/admin/analytics/users?" + rangeQuery())
      .then(function (data) {
        var k = data.kpis;
        kpis("avUsersKpis", [
          { label: "Visitor mới", value: fmt(k.new_visitors) },
          { label: "Visitor quay lại", value: fmt(k.returning_visitors) },
          { label: "Khách ẩn danh", value: fmt(k.anonymous_visitors) },
          { label: "Thành viên đăng ký", value: fmt(k.registered_visitors) },
          { label: "DAU", value: fmt(k.dau) },
          { label: "WAU", value: fmt(k.wau) },
          { label: "MAU", value: fmt(k.mau) },
          { label: "Tăng trưởng", value: (k.user_growth_rate > 0 ? "+" : "") + k.user_growth_rate + "%", accent: true },
        ]);
        var labels = data.series.map(function (row) { return row.date; });
        lineChart("avChartUserGrowth", labels, [
          { name: "Visitor", color: "#2563eb", values: data.series.map(function (r) { return r.visitors; }) },
          { name: "Mới", color: "#16a34a", values: data.series.map(function (r) { return r.new_visitors; }) },
        ]);
        el("avUsersTable").innerHTML = table(
          ["Ngày", "Visitor", "Mới", "Quay lại", "Session", "Page view"],
          data.series.map(function (r) {
            return [esc(r.date), fmt(r.visitors), fmt(r.new_visitors), fmt(r.returning_visitors), fmt(r.sessions), fmt(r.page_views)];
          })
        );
      })
      .catch(function (err) { setError(el("avUsersKpis"), err.message); });
  }

  function loadPages() {
    var q = rangeQuery() + "&q=" + encodeURIComponent(state.pagesQuery) + "&sort=" + encodeURIComponent(state.pagesSort) +
      "&page=" + state.pagesPage + "&page_size=25";
    api("/admin/analytics/pages?" + q)
      .then(function (data) {
        el("avPagesBody").innerHTML = table(
          ["Trang", "Tiêu đề", "Page view", "Visitor", "Session", "TG tương tác TB", "Entry", "Exit"],
          data.items.map(function (row) {
            return [
              '<span class="av-mono">' + esc(row.page_path) + "</span>",
              '<span class="wrap">' + esc(row.page_title) + "</span>",
              fmt(row.page_views),
              fmt(row.unique_visitors),
              fmt(row.sessions),
              duration(row.avg_engagement_seconds),
              fmt(row.entry_count),
              fmt(row.exit_count),
            ];
          })
        );
        var pages = Math.max(1, Math.ceil(data.total / data.page_size));
        el("avPagesInfo").textContent = "Trang " + data.page + "/" + pages + " · " + fmt(data.total) + " đường dẫn";
        el("avPagesPrev").disabled = data.page <= 1;
        el("avPagesNext").disabled = data.page >= pages;
      })
      .catch(function (err) { setError(el("avPagesBody"), err.message); });
  }

  function loadFeatures() {
    api("/admin/analytics/features?" + rangeQuery() + "&sort=" + encodeURIComponent(state.featureSort))
      .then(function (data) {
        el("avFeaturesBody").innerHTML = table(
          ["Tính năng", "Tổng event", "Visitor", "Người dùng", "Session", "Adoption", "Tăng trưởng"],
          data.items.map(function (row) {
            return [
              '<span class="av-pill">' + esc(row.feature_name) + "</span>",
              fmt(row.total_events),
              fmt(row.unique_visitors),
              fmt(row.unique_users),
              fmt(row.total_sessions),
              row.adoption_rate + "%",
              (row.growth_rate > 0 ? "+" : "") + row.growth_rate + "%",
            ];
          })
        );
        el("avFeaturesNote").textContent =
          data.denominator_note + " Mẫu số hiện tại: " + fmt(data.denominator_visitors) + " visitor.";
      })
      .catch(function (err) { setError(el("avFeaturesBody"), err.message); });
  }

  function loadEvents() {
    var q = rangeQuery() + "&event_name=" + encodeURIComponent(state.eventsQuery) +
      "&category=" + encodeURIComponent(state.eventsCategory) + "&page=" + state.eventsPage + "&page_size=25";
    api("/admin/analytics/events?" + q)
      .then(function (data) {
        el("avEventsBody").innerHTML = table(
          ["Event", "Danh mục", "Số lần", "Visitor", "Người dùng", "Lần cuối", "Thuộc tính"],
          data.items.map(function (row) {
            return [
              '<span class="av-mono">' + esc(row.event_name) + "</span>",
              '<span class="av-pill muted">' + esc(row.event_category) + "</span>",
              fmt(row.total_count),
              fmt(row.unique_visitors),
              fmt(row.unique_users),
              esc(row.last_triggered),
              '<span class="av-mono wrap">' + esc(row.properties_sample) + "</span>",
            ];
          })
        );
        var pages = Math.max(1, Math.ceil(data.total / data.page_size));
        el("avEventsInfo").textContent = "Trang " + data.page + "/" + pages + " · " + fmt(data.total) + " event";
        el("avEventsPrev").disabled = data.page <= 1;
        el("avEventsNext").disabled = data.page >= pages;
        var select = el("avEventCategory");
        if (select) {
          var current = state.eventsCategory;
          select.innerHTML = '<option value="">Tất cả</option>' +
            (data.categories || []).map(function (cat) {
              return '<option value="' + esc(cat) + '"' + (cat === current ? " selected" : "") + ">" + esc(cat) + "</option>";
            }).join("");
        }
      })
      .catch(function (err) { setError(el("avEventsBody"), err.message); });
  }

  function loadSources() {
    api("/admin/analytics/sources?" + rangeQuery())
      .then(function (data) {
        el("avSourcesBody").innerHTML = table(
          ["Nguồn", "Visitor", "Visitor mới", "Session", "Page view", "Tỷ trọng"],
          data.items.map(function (row) {
            return [esc(row.source), fmt(row.visitors), fmt(row.new_visitors), fmt(row.sessions), fmt(row.page_views), row.share + "%"];
          })
        );
        el("avReferrersBody").innerHTML = table(
          ["Tên miền giới thiệu", "Page view"],
          (data.top_referrers || []).map(function (row) { return [esc(row.domain), fmt(row.page_views)]; })
        );
        barList("avSourceBars", data.items, "source", "visitors");
      })
      .catch(function (err) { setError(el("avSourcesBody"), err.message); });
  }

  function loadDevices() {
    api("/admin/analytics/devices?" + rangeQuery())
      .then(function (data) {
        barList("avDeviceBars", data.device_type, "label", "visitors");
        barList("avBrowserBars", data.browser, "label", "visitors");
        barList("avOsBars", data.operating_system, "label", "visitors");
      })
      .catch(function (err) { setError(el("avDeviceBars"), err.message); });
  }

  function loadSettings() {
    api("/admin/analytics/settings")
      .then(function (data) {
        var s = data.settings;
        el("avSettingsStatus").innerHTML =
          '<div><span>Tracking</span><strong>' + (s.enabled ? "Đang bật" : "Đang tắt") + "</strong></div>" +
          '<div><span>Tổng hợp gần nhất</span><strong>' + esc(data.status.last_aggregated_at || "Chưa chạy") + "</strong></div>" +
          '<div><span>Ngày đã tổng hợp</span><strong>' + esc(data.status.last_aggregated_date || "—") + "</strong></div>" +
          '<div><span>Visitor / Session</span><strong>' + fmt(data.storage.visitors) + " / " + fmt(data.storage.sessions) + "</strong></div>" +
          '<div><span>Page view / Event</span><strong>' + fmt(data.storage.page_views) + " / " + fmt(data.storage.events) + "</strong></div>" +
          '<div><span>Bản ghi tổng hợp</span><strong>' + fmt(data.storage.daily_stats) + "</strong></div>";
        el("setEnabled").checked = !!s.enabled;
        el("setExcludeAdmin").checked = !!s.exclude_admin;
        el("setEventTracking").checked = !!s.event_tracking_enabled;
        el("setBotFilter").checked = !!s.bot_filter_enabled;
        el("setConsentRequired").checked = !!s.consent_required;
        el("setSessionTimeout").value = s.session_timeout_minutes;
        el("setRetention").value = s.retention_days;
        el("setEngagedSeconds").value = s.engaged_min_seconds;
        el("setEngagedPageviews").value = s.engaged_min_pageviews;
        el("setInternalIps").value = s.exclude_internal_ips || "";
      })
      .catch(function (err) { setError(el("avSettingsStatus"), err.message); });
    loadRegistry();
  }

  function loadRegistry() {
    api("/admin/analytics/registry")
      .then(function (rows) {
        el("avRegistryBody").innerHTML = table(
          ["Event", "Danh mục", "Mô tả", "Bật"],
          rows.map(function (row) {
            return [
              '<span class="av-mono">' + esc(row.event_name) + "</span>",
              '<span class="av-pill muted">' + esc(row.event_category) + "</span>",
              '<span class="wrap">' + esc(row.description) + "</span>",
              '<input type="checkbox" ' + (row.is_enabled ? "checked" : "") + ' onchange="avToggleEvent(' +
                row.id + ', this)" data-name="' + esc(row.event_name) + '" data-category="' + esc(row.event_category) +
                '" data-description="' + esc(row.description) + '" />',
            ];
          })
        );
      })
      .catch(function (err) { setError(el("avRegistryBody"), err.message); });
  }

  function setUpdated(range) {
    var node = el("avUpdatedAt");
    if (!node || !range) return;
    node.textContent = "Số liệu " + range.start + " → " + range.end + " (giờ VN) · cập nhật " +
      new Date().toLocaleTimeString("vi-VN");
  }

  // ============================================================
  // Public handlers
  // ============================================================
  function syncStateFromInputs() {
    var preset = el("avPreset");
    if (preset) state.preset = preset.value;
    var from = el("avFrom");
    var to = el("avTo");
    if (from && from.value) state.from = from.value;
    if (to && to.value) state.to = to.value;
    var custom = state.preset === "custom";
    if (el("avCustomFromWrap")) el("avCustomFromWrap").style.display = custom ? "" : "none";
    if (el("avCustomToWrap")) el("avCustomToWrap").style.display = custom ? "" : "none";
  }

  function avLoad() {
    syncStateFromInputs();
    if (state.tab === "overview") loadOverview();
    else if (state.tab === "users") loadUsers();
    else if (state.tab === "pages") { state.pagesPage = 1; loadPages(); }
    else if (state.tab === "features") loadFeatures();
    else if (state.tab === "events") { state.eventsPage = 1; loadEvents(); }
    else if (state.tab === "sources") loadSources();
    else if (state.tab === "devices") loadDevices();
    else if (state.tab === "settings") loadSettings();
  }

  function avSetTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".av-tabs button").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-av-tab") === tab);
    });
    document.querySelectorAll(".av-tab-panel").forEach(function (panel) {
      panel.classList.toggle("active", panel.id === "avTab" + tab.charAt(0).toUpperCase() + tab.slice(1));
    });
    avLoad();
  }

  function avOnPresetChange() {
    syncStateFromInputs();
    avLoad();
  }

  function avPagesSearch() {
    state.pagesQuery = (el("avPagesSearch") || {}).value || "";
    state.pagesSort = (el("avPagesSort") || {}).value || "page_views";
    state.pagesPage = 1;
    loadPages();
  }

  function avPagesGoto(delta) {
    state.pagesPage = Math.max(1, state.pagesPage + delta);
    loadPages();
  }

  function avEventsFilter() {
    state.eventsQuery = (el("avEventName") || {}).value || "";
    state.eventsCategory = (el("avEventCategory") || {}).value || "";
    state.eventsPage = 1;
    loadEvents();
  }

  function avEventsGoto(delta) {
    state.eventsPage = Math.max(1, state.eventsPage + delta);
    loadEvents();
  }

  function avFeatureSortChange() {
    state.featureSort = (el("avFeatureSort") || {}).value || "events";
    loadFeatures();
  }

  function avSaveSettings() {
    var msg = el("avSettingsMsg");
    var payload = {
      enabled: el("setEnabled").checked,
      exclude_admin: el("setExcludeAdmin").checked,
      event_tracking_enabled: el("setEventTracking").checked,
      bot_filter_enabled: el("setBotFilter").checked,
      consent_required: el("setConsentRequired").checked,
      session_timeout_minutes: Number(el("setSessionTimeout").value || 30),
      retention_days: Number(el("setRetention").value || 365),
      engaged_min_seconds: Number(el("setEngagedSeconds").value || 10),
      engaged_min_pageviews: Number(el("setEngagedPageviews").value || 2),
      exclude_internal_ips: el("setInternalIps").value || "",
    };
    fetch(API + "/admin/analytics/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token() },
      body: JSON.stringify(payload),
    })
      .then(function (res) {
        if (!res.ok) throw new Error("Không lưu được cấu hình.");
        return res.json();
      })
      .then(function () {
        if (msg) { msg.className = "av-msg"; msg.textContent = "Đã lưu cấu hình Analytics."; }
        loadSettings();
      })
      .catch(function (err) {
        if (msg) { msg.className = "av-msg error"; msg.textContent = err.message; }
      });
  }

  function avRunAggregation() {
    var msg = el("avSettingsMsg");
    fetch(API + "/admin/analytics/aggregate?days_back=7", {
      method: "POST",
      headers: { Authorization: "Bearer " + token() },
    })
      .then(function (res) {
        if (!res.ok) throw new Error("Tổng hợp thất bại.");
        return res.json();
      })
      .then(function (data) {
        if (msg) { msg.className = "av-msg"; msg.textContent = "Đã tổng hợp " + data.aggregated_from + " → " + data.aggregated_to + "."; }
        loadSettings();
      })
      .catch(function (err) {
        if (msg) { msg.className = "av-msg error"; msg.textContent = err.message; }
      });
  }

  function avToggleEvent(id, input) {
    var enabled = !!(input && input.checked);
    var name = input ? input.getAttribute("data-name") : "";
    var category = input ? input.getAttribute("data-category") : "other";
    var description = input ? input.getAttribute("data-description") : "";
    if (!name) return;
    fetch(API + "/admin/analytics/registry/" + id, {
      method: "PUT",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token() },
      body: JSON.stringify({ event_name: name, event_category: category, description: description, is_enabled: !!enabled }),
    }).catch(function () {});
  }

  function avExport() {
    var kind = state.tab === "settings" ? "overview" : state.tab;
    var url = API + "/admin/analytics/export?kind=" + encodeURIComponent(kind) + "&" + rangeQuery();
    fetch(url, { headers: { Authorization: "Bearer " + token() } })
      .then(function (res) {
        if (!res.ok) throw new Error("Không xuất được dữ liệu.");
        return res.blob();
      })
      .then(function (blob) {
        var link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = "vinafintech-analytics-" + kind + ".csv";
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(link.href); }, 2000);
      })
      .catch(function (err) {
        var node = el("avUpdatedAt");
        if (node) { node.textContent = err.message; node.style.color = "#dc2626"; }
      });
  }

  function avInit() {
    var today = new Date();
    if (el("avTo") && !el("avTo").value) el("avTo").value = today.toISOString().slice(0, 10);
    var weekAgo = new Date(today.getTime() - 6 * 86400000);
    if (el("avFrom") && !el("avFrom").value) el("avFrom").value = weekAgo.toISOString().slice(0, 10);
    state.loaded = true;
    avLoad();
  }

  window.avLoad = avLoad;
  window.avSetTab = avSetTab;
  window.avOnPresetChange = avOnPresetChange;
  window.avPagesSearch = avPagesSearch;
  window.avPagesGoto = avPagesGoto;
  window.avEventsFilter = avEventsFilter;
  window.avEventsGoto = avEventsGoto;
  window.avFeatureSortChange = avFeatureSortChange;
  window.avSaveSettings = avSaveSettings;
  window.avRunAggregation = avRunAggregation;
  window.avToggleEvent = avToggleEvent;
  window.avExport = avExport;
  window.avInit = avInit;

  // Mở trực tiếp /QuanTri/Analytics (F5 / bookmark): inline script đã active panel
  // trước khi file này tải xong → tự nạp số liệu.
  function autoInitIfActive() {
    var panel = document.getElementById("panelAnalytics");
    if (panel && panel.classList.contains("active")) avInit();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      setTimeout(autoInitIfActive, 0);
    });
  } else {
    setTimeout(autoInitIfActive, 0);
  }
})();
