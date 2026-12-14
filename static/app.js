/* Storage Report front end. Builds all DOM with textContent; no innerHTML with data. */
(function () {
  "use strict";

  // Inside the dashboard (embedded in place of the Module Browser), the dashboard
  // already provides the top navigation: drop our own bar.
  if (window.self !== window.top) document.documentElement.className += " embedded";

  var WARN_AT = 0.90;   // >= 90% of quota: nearly full
  // Tiers whose "quota" records the amount stored rather than a limit
  // (RCRM sets used == quota for every Tier 3 allocation): no full/over warnings.
  var NO_STATUS_TIERS = ["Tier 3"];
  var AREA_LABELS = { home: "Home", scratch: "Scratch" };
  var AREA_NOTES = {
    home: "Backed up. For code, configuration and small files.",
    scratch: "Not backed up. For temporary job data."
  };

  var base = document.body.getAttribute("data-base") || "";
  var filesUrl = document.body.getAttribute("data-files-url") || "";
  var state = { allocations: [], sortKey: "project", sortDir: 1 };   // default: project name, A to Z

  function $(id) { return document.getElementById(id); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (k === "text") node.textContent = attrs[k];
        else if (k === "className") node.className = attrs[k];
        else node.setAttribute(k, attrs[k]);
      });
    }
    (children || []).forEach(function (c) { if (c) node.appendChild(c); });
    return node;
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || isNaN(bytes)) return "—";
    var units = ["B", "KB", "MB", "GB", "TB", "PB"];
    var i = 0, v = Math.abs(bytes);
    while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
    var digits = v >= 100 || i === 0 ? 0 : v >= 10 ? 1 : 2;
    return (bytes < 0 ? "-" : "") + v.toFixed(digits) + " " + units[i];
  }

  function ratio(used, quota) {
    if (typeof used !== "number" || typeof quota !== "number" || quota <= 0) return null;
    return used / quota;
  }

  function level(r) {
    if (r === null) return "none";
    if (r > 1) return "crit";
    if (r >= WARN_AT) return "warn";
    return "ok";
  }

  function pctText(r) {
    if (r === null) return "—";
    var p = r * 100;
    // Round down so "100%" only ever means at or over quota.
    var shown = p < 10 ? Math.floor(p * 10) / 10 : Math.floor(p);
    return (p > 0 && p < 1 ? "<1" : String(shown)) + "%";
  }

  function statusLabel(r) {
    var lv = level(r);  // callers only pass ratios that warrant a label
    var text = { ok: "OK", warn: "Nearly full", crit: "Over quota", none: "No quota set" }[lv];
    return el("span", { className: "status " + lv, text: text });
  }

  function meter(used, quota, label, lvOverride) {
    var r = ratio(used, quota);
    var lv = lvOverride || level(r);
    var fill = el("span");
    fill.style.width = (r === null ? 0 : Math.min(r, 1) * 100) + "%";
    var desc = label + ": " + formatBytes(used) + " of " + formatBytes(quota) +
      (r === null ? "" : " (" + pctText(r) + ")");
    var m = el("div", {
      className: "meter " + lv, role: "meter", title: desc, "aria-label": desc,
      "aria-valuemin": "0", "aria-valuemax": "100",
      "aria-valuenow": r === null ? "0" : String(Math.round(r * 100))
    }, [fill]);
    return m;
  }

  function pathNode(path, kind) {
    if (!path) return document.createTextNode("—");
    if (path.charAt(0) === "/" && filesUrl) {
      return el("a", { href: filesUrl + encodeURI(path), target: "_blank", rel: "noopener",
        title: "Open in Files", text: path });
    }
    return el("span", { title: kind || "", text: path });
  }

  /* ---------- Personal areas ---------- */

  // An area the user does not have: RCRM answers 404 (the backend then omits it),
  // or it comes back with no limit and nothing stored.
  function hasArea(a) {
    return !!a && (a.limit_bytes > 0 || a.used_bytes > 0);
  }

  function renderAreas(areas, errors) {
    var box = $("areas");
    box.textContent = "";
    // Show an area if the user has it, or if fetching it failed (so the failure is visible).
    var shown = Object.keys(AREA_LABELS).filter(function (key) {
      return hasArea(areas[key]) || errors[key];
    });
    $("personal-h").textContent = shown.length
      ? shown.map(function (key) { return AREA_LABELS[key]; }).join(" and ")
      : "Home";
    if (!shown.length) {
      box.appendChild(el("p", { className: "muted", text: "No home or scratch storage was found for your account." }));
      return;
    }
    shown.forEach(function (key) {
      var a = areas[key];
      var title = el("span", { className: "card-title", text: AREA_LABELS[key] });
      if (!hasArea(a)) {
        box.appendChild(el("div", { className: "card" }, [
          el("div", { className: "card-head" }, [title]),
          el("p", { className: "muted", text: "Usage unavailable" + (errors[key] ? " (" + errors[key] + ")" : "") + "." })
        ]));
        return;
      }
      var r = ratio(a.used_bytes, a.limit_bytes);
      var measured = a.measured_at ? "Measured " + relTime(a.measured_at) : "";
      box.appendChild(el("div", { className: "card" }, [
        el("div", { className: "card-head" }, [title, statusLabel(r)]),
        el("div", { className: "card-path" }, [pathNode(a.path)]),
        el("div", { className: "card-figure" }, [
          el("span", { className: "big", text: formatBytes(a.used_bytes) }),
          el("span", { className: "of", text: "of " + formatBytes(a.limit_bytes) + " used" })
        ]),
        meter(a.used_bytes, a.limit_bytes, AREA_LABELS[key]),
        el("div", { className: "card-foot" }, [
          el("span", { text: pctText(r) + " · " + formatBytes(Math.max(0, a.limit_bytes - a.used_bytes)) + " free" }),
          el("span", { text: measured, title: a.measured_at || "" })
        ]),
        el("p", { className: "muted card-note", text: AREA_NOTES[key] })
      ]));
    });
  }

  /* ---------- Allocations table ---------- */

  function sortValue(a, key) {
    if (key === "pct") {
      if (!showsLimit(tierOf(a))) return a.used_bytes || 0;
      var r = ratio(a.used_bytes, a.quota_bytes);
      return r === null ? -1 : r;
    }
    var v = a[key];
    return v === null || v === undefined ? "" : (typeof v === "string" ? v.toLowerCase() : v);
  }

  var TIERS = ["Tier 1", "Tier 2", "Tier 3"];   // always shown, even when empty

  function allocLevel(a) {
    var r = ratio(a.used_bytes, a.quota_bytes);
    if (r !== null && !showsLimit(tierOf(a))) return "ok";
    return level(r);
  }

  // Tiers whose table shows a Path column (Tier 2/3 paths are Globus endpoints or empty).
  var PATH_TIERS = ["Tier 1", "Other"];
  var SIDE_BY_SIDE = ["Tier 2", "Tier 3"];

  function showsLimit(name) { return NO_STATUS_TIERS.indexOf(name) === -1; }
  function showsPath(name) { return PATH_TIERS.indexOf(name) !== -1; }

  function columnsFor(name) {
    var cols = [["project", "Project", "col-project"]];
    if (showsPath(name)) cols.push(["path", "Path", "col-path"]);
    cols.push(["pct", "Usage", "meter-col"]);
    return cols;
  }

  function tierOf(a) {
    var m = /tier\s*(\d+)/i.exec(a.resource || "");
    return m ? "Tier " + m[1] : "Other";
  }

  function tierRank(name) {
    var m = /(\d+)/.exec(name);
    return m ? +m[1] : 99;
  }

  function matches(a) {
    var q = $("q").value.trim().toLowerCase();
    if (!q) return true;
    return [a.project, showsPath(tierOf(a)) ? a.path : null].some(function (s) {
      return s && s.toLowerCase().indexOf(q) !== -1;
    });
  }

  function byName(x, y) {
    return String(x || "").localeCompare(String(y || ""), undefined, { numeric: true, sensitivity: "base" });
  }

  function compare(x, y) {
    var a = sortValue(x, state.sortKey), b = sortValue(y, state.sortKey);
    var d = typeof a === "string" && typeof b === "string" ? byName(a, b) : (a < b ? -1 : a > b ? 1 : 0);
    if (d) return d * state.sortDir;
    return byName(x.project, y.project) || byName(x.path, y.path);
  }

  function tableHead(cols) {
    return el("thead", null, [el("tr", null, cols.map(function (c) {
      var th = el("th", { scope: "col", className: c[2] || "" }, [
        el("button", { type: "button", "data-sort": c[0], text: c[1] })
      ]);
      if (c[0] === state.sortKey) th.setAttribute("aria-sort", state.sortDir > 0 ? "ascending" : "descending");
      return th;
    }))]);
  }

  function usageCell(a) {
    if (!showsLimit(tierOf(a))) {
      // Quota just records what is stored: show the amount only.
      return el("div", { className: "usage" }, [
        el("div", { className: "usage-line" }, [
          el("span", null, [el("strong", { text: formatBytes(a.used_bytes) }), document.createTextNode(" stored")])
        ])
      ]);
    }
    var r = ratio(a.used_bytes, a.quota_bytes);
    var lv = allocLevel(a);
    return el("div", { className: "usage" }, [
      el("div", { className: "usage-line" }, [
        el("span", null, [
          el("strong", { text: formatBytes(a.used_bytes) }),
          el("span", { className: "of", text: " of " + formatBytes(a.quota_bytes) })
        ]),
        el("span", { className: "usage-right" }, [
          lv === "warn" || lv === "crit" ? statusLabel(r) : null,
          el("span", { className: "pct", text: pctText(r) })
        ])
      ]),
      meter(a.used_bytes, a.quota_bytes, a.project || "Allocation", lv)
    ]);
  }

  function allocationRow(a, name) {
    return el("tr", null, [
      el("td", { className: "project", text: a.project || "—" }),
      showsPath(name) ? el("td", { className: "path" }, [pathNode(a.path, a.path_kind)]) : null,
      el("td", { className: "meter-col" }, [usageCell(a)])
    ]);
  }

  function renderTiers() {
    var box = $("tiers");
    box.textContent = "";
    var groups = {};
    TIERS.forEach(function (t) { groups[t] = []; });
    state.allocations.forEach(function (a) { (groups[tierOf(a)] = groups[tierOf(a)] || []).push(a); });
    var shown = 0;
    // Tier 2 and Tier 3 share one row (side by side); other tiers take a full row.
    var pair = el("div", { className: "tier-pair" });
    Object.keys(groups).sort(function (a, b) { return tierRank(a) - tierRank(b); }).forEach(function (name, i) {
      var all = groups[name];
      var rows = all.filter(matches).sort(compare);
      shown += rows.length;
      var id = "tier-h-" + i;
      var title = name === "Other" ? "Other storage" : name + " storage";
      var cols = columnsFor(name);
      var body = el("tbody", null, rows.map(function (a) { return allocationRow(a, name); }));
      if (!rows.length) {
        body.appendChild(el("tr", null, [el("td", { colspan: String(cols.length), className: "empty",
          text: all.length ? "No " + name + " allocations match the filters." : "You have no active " + name + " allocations." })]));
      }
      var section = el("section", { "aria-labelledby": id, "data-tier": name }, [
        el("div", { className: "section-head" }, [el("h2", { id: id, text: title })]),
        el("div", { className: "table-wrap" }, [el("table", null, [tableHead(cols), body])])
      ]);
      if (SIDE_BY_SIDE.indexOf(name) !== -1) {
        if (!pair.parentNode) box.appendChild(pair);
        pair.appendChild(section);
      } else {
        box.appendChild(section);
      }
    });
    var total = state.allocations.length;
    $("alloc-summary").textContent = shown === total
      ? total + " active allocation" + (total === 1 ? "" : "s")
      : "Showing " + shown + " of " + total + " allocations";
  }

  /* ---------- Load ---------- */

  function relTime(iso) {
    var t = Date.parse(iso);
    if (isNaN(t)) return iso;
    var s = Math.round((Date.now() - t) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return new Date(t).toLocaleString();
  }

  function showAlert(message, details) {
    var box = $("alert");
    box.textContent = "";
    box.appendChild(el("strong", { text: message }));
    if (details && details.length) {
      box.appendChild(el("ul", null, details.map(function (d) { return el("li", { text: d }); })));
    }
    box.hidden = false;
  }

  function load(refresh) {
    var btn = $("refresh");
    btn.disabled = true;
    btn.textContent = "Loading…";
    $("alert").hidden = true;
    fetch(base + "/api/report" + (refresh ? "?refresh=1" : ""), { credentials: "same-origin", cache: "no-store" })
      .then(function (res) {
        return res.json().catch(function () { return { error: "Unexpected response (HTTP " + res.status + ")" }; })
          .then(function (body) { if (!res.ok || body.error) throw new Error(body.error || "HTTP " + res.status); return body; });
      })
      .then(function (body) {
        var rep = body.report || {};
        var errors = rep.errors || {};
        // Allocations without a quota are not shown at all.
        state.allocations = (rep.allocations || []).filter(function (a) { return a.quota_bytes > 0; });
        $("subtitle").textContent = (rep.username ? "Storage for " + rep.username : "Your storage") +
          (rep.updated_at ? " · updated " + relTime(rep.updated_at) : "");
        renderAreas(rep.areas || {}, errors);
        renderTiers();
        var errList = Object.keys(errors).map(function (k) { return k + ": " + errors[k]; });
        if (errList.length) showAlert("Some storage information could not be loaded.", errList);
      })
      .catch(function (err) {
        showAlert("Unable to load your storage report.", [err.message]);
        $("areas").textContent = "";
        $("tiers").textContent = "";
      })
      .then(function () { btn.disabled = false; btn.textContent = "Refresh"; });
  }

  document.addEventListener("DOMContentLoaded", function () {
    $("refresh").addEventListener("click", function () { load(true); });
    $("q").addEventListener("input", renderTiers);
    // Sort buttons are rebuilt on every render: delegate. One sort applies to every tier.
    $("tiers").addEventListener("click", function (e) {
      var b = e.target.closest("button[data-sort]");
      if (!b) return;
      var key = b.getAttribute("data-sort");
      var tier = b.closest("section").getAttribute("data-tier");
      if (state.sortKey === key) state.sortDir = -state.sortDir;
      else { state.sortKey = key; state.sortDir = (key === "pct" || /bytes$/.test(key)) ? -1 : 1; }
      renderTiers();
      var section = $("tiers").querySelector('section[data-tier="' + tier + '"]');
      var again = section && section.querySelector('button[data-sort="' + key + '"]');
      if (again) again.focus();
    });
    load(false);
  });
})();
