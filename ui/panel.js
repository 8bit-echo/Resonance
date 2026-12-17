// Resonance panel for the DroppedNeedle plugin page.
//
// DroppedNeedle inlines this script into a sandboxed iframe (no session, no
// network of its own, 192px tall). The page answers a few methods over
// postMessage; "search.preview" calls this plugin's GET /search route, which
// returns Resonance._status(). Refreshes every 10 seconds while visible.
//
// Styled with DroppedNeedle's own dark palette (its default theme; midnight is
// near-identical). The sandbox cannot see which theme the page uses, nor load
// the page's fonts, so the font stacks fall back to system faces.

(function () {
  "use strict";

  var REFRESH_MS = 10000;
  // A trial with this many days or fewer left shows its meter as running low.
  var LOW_DAYS = 3;

  var CSS = [
    ":root{color-scheme:dark;",
    "--base-100:#090e0b;--base-200:#121913;--base-300:#192219;--content:#f3f5ef;--muted:#bac9b8;",
    "--line:#4d604d;--edge:#627662;--primary:#b8ef64;--primary-content:#121a12;",
    "--info:#b6ddf5;--success:#5fd3a8;--warning:#f4bc65;--error:#ff837a;",
    "--sans:'Inter',system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;",
    "--mono:'IBM Plex Mono',ui-monospace,'SF Mono',Menlo,monospace}",
    "html,body{height:100%}",
    "body{margin:0;padding:0;background:var(--base-200);color:var(--content);font:13px/1.45 var(--sans);",
    "-webkit-font-smoothing:antialiased;overflow:hidden}",
    "#panel-root{height:100%;min-height:0}",
    ".wrap{height:100%;display:flex;flex-direction:column;gap:8px;padding:10px 12px;box-sizing:border-box}",
    ".top{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;min-width:0}",
    ".when{flex:1 1 120px;color:var(--muted);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}",
    ".counts{margin-left:auto;display:flex;gap:14px;flex:none}",
    ".count{display:flex;align-items:baseline;gap:5px;font-size:11px;color:var(--muted);white-space:nowrap}",
    ".count b{font:600 14px/1 var(--mono);color:var(--content)}",
    ".count.hot b{color:var(--primary)}",
    ".badge{display:inline-flex;align-items:center;gap:5px;height:20px;padding:0 8px;border-radius:.5rem;",
    "font-size:11px;font-weight:600;white-space:nowrap;flex:none;",
    "background:color-mix(in oklab,var(--tone) 14%,var(--base-200));color:var(--tone)}",
    ".badge .dot{width:6px;height:6px;border-radius:50%;background:currentColor}",
    ".badge.live .dot{animation:pulse 1.2s ease-in-out infinite}",
    "@keyframes pulse{50%{opacity:.25}}",
    ".note{font-size:12px;color:var(--warning)}",
    ".bar{display:flex;align-items:center;gap:4px}",
    ".tab{font:600 12px/1 var(--sans);height:24px;padding:0 10px;border-radius:.5rem;border:0;cursor:pointer;",
    "background:transparent;color:var(--muted)}",
    ".tab:hover{background:var(--base-300);color:var(--content)}",
    ".tab.on{background:var(--primary);color:var(--primary-content)}",
    ".tab .n{font-family:var(--mono);font-weight:500;margin-left:4px;opacity:.75}",
    ".sub{margin-left:auto;font-size:11px;color:var(--muted)}",
    ".list{flex:1;min-height:0;overflow:auto;border-top:1px solid color-mix(in oklab,var(--line) 60%,transparent);",
    "scrollbar-width:thin;scrollbar-color:var(--line) transparent}",
    ".row{display:flex;align-items:center;gap:10px;padding:4px 2px;font-size:12px;",
    "border-bottom:1px solid color-mix(in oklab,var(--line) 35%,transparent)}",
    ".row:last-child{border-bottom:0}",
    ".time{flex:none;width:64px;font:11px/1.45 var(--mono);color:var(--muted)}",
    ".msg{min-width:0;word-break:break-word}",
    ".msg.warning{color:var(--warning)}.msg.error,.msg.critical{color:var(--error)}",
    ".track{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    ".track b{font-weight:600}.track span{color:var(--muted)}",
    ".left{flex:none;display:flex;align-items:center;gap:8px;font:11px var(--mono);color:var(--muted)}",
    ".meter{width:56px;height:4px;border-radius:2px;background:var(--base-300);overflow:hidden}",
    ".meter i{display:block;height:100%;background:var(--primary)}",
    ".meter.low i{background:var(--warning)}",
    ".empty{padding:10px 2px;color:var(--muted);font-size:12px}",
  ].join("");

  var root = document.getElementById("panel-root");
  var pending = {};
  var nextId = 1;
  var tab = "activity";
  var latest = null;
  var problem = "";

  var style = document.createElement("style");
  style.textContent = CSS;
  (document.head || document.documentElement).appendChild(style);

  // -- talking to the page -------------------------------------------------

  window.addEventListener("message", function (event) {
    var data = event.data;
    if (!data || typeof data !== "object" || !(data.id in pending)) return;
    var done = pending[data.id];
    delete pending[data.id];
    if (data.error) done.reject(new Error(data.error.message || data.error.code || "request failed"));
    else done.resolve(data.result);
  });

  function call(method, params) {
    return new Promise(function (resolve, reject) {
      var id = "r" + nextId++;
      pending[id] = { resolve: resolve, reject: reject };
      parent.postMessage({ id: id, method: method, params: params || {} }, "*");
      setTimeout(function () {
        if (id in pending) {
          delete pending[id];
          reject(new Error("no answer from the page"));
        }
      }, 15000);
    });
  }

  function refresh() {
    if (document.hidden) return;
    call("search.preview", {}).then(
      function (status) {
        latest = status && status.data !== undefined ? status.data : status;
        problem = "";
        render();
      },
      function (error) {
        problem = error.message;
        render();
      }
    );
  }

  // -- helpers ---------------------------------------------------------------

  function el(tag, cls, children, attrs) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "onclick") node.onclick = attrs[key];
      else if (key === "style") node.style.cssText = attrs[key];
      else node.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) {
      if (child == null) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  function ago(iso) {
    var then = Date.parse(iso);
    if (isNaN(then)) return "";
    var seconds = Math.max(0, (Date.now() - then) / 1000);
    if (seconds < 60) return "just now";
    if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.round(seconds / 3600) + " h ago";
    return Math.round(seconds / 86400) + " d ago";
  }

  function clock(iso) {
    var then = new Date(iso);
    if (isNaN(then.getTime())) return "";
    var time = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
    if (then.toDateString() === new Date().toDateString()) return time;
    return then.toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function badge(tone, label, live) {
    return el("span", "badge" + (live ? " live" : ""), [el("span", "dot"), label], { style: "--tone:var(--" + tone + ")" });
  }

  // -- drawing ---------------------------------------------------------------

  function top(s) {
    var state, when;
    if (s.running) {
      state = badge("info", s.running === "running" ? "Running" : "Settling", true);
      when = s.running === "running" ? "checking ratings and ListenBrainz" : "looking at fresh imports";
    } else if (s.last && s.last.at) {
      state = s.last.ok ? (s.dry_run ? badge("warning", "Dry run") : badge("success", "Idle")) : badge("error", "Last run failed");
      when = "Last run " + ago(s.last.at) + (s.last.ok ? "" : ": " + (s.last.summary || ""));
    } else {
      state = badge("info", "Starting");
      when = "No run yet since loading";
    }
    var c = s.counts || {};
    var counts = el("div", "counts", [
      count(c.active || 0, "on trial", true),
      count(c.pending || 0, "downloading"),
      count(c.graduated || 0, "kept"),
      count(c.expired || 0, "removed"),
    ]);
    return el("div", "top", [state, el("span", "when", [when], { title: (s.last && s.last.summary) || "" }), counts]);
  }

  function count(n, label, hot) {
    return el("span", "count" + (hot && n ? " hot" : ""), [el("b", "", [String(n)]), label]);
  }

  function notes(s) {
    var lines = [];
    if (s.dry_run) lines.push("Dry run is on: nothing is requested, removed, sent to ListenBrainz or written to Plex.");
    if (s.missing_settings && s.missing_settings.length) lines.push("Missing settings: " + s.missing_settings.join(", "));
    return lines.map(function (line) { return el("div", "note", [line]); });
  }

  function bar(s) {
    function button(id, label, n) {
      return el("button", "tab" + (tab === id ? " on" : ""), [label, n == null ? null : el("span", "n", [String(n)])], {
        onclick: function () { tab = id; render(true); },
      });
    }
    var sub = tab === "trial" ? trialRule(s) : "newest first";
    return el("div", "bar", [
      button("activity", "Activity"),
      button("trial", "On trial", (s.trial || []).length),
      el("span", "sub", [sub]),
    ]);
  }

  // "14-day trial, rate 3★+ to keep", from the settings: Plex rates 0-10, two to a star.
  function trialRule(s) {
    if (!s.grace_days || !s.keep_rating) return "";
    var whole = Math.floor(s.keep_rating / 2);
    var stars = (whole || "") + (s.keep_rating % 2 ? "½" : "");
    return s.grace_days + "-day trial, rate " + stars + "★+ to keep";
  }

  function activity(s) {
    var lines = (s.activity || []).slice().reverse();
    if (!lines.length) return [el("div", "empty", ["Nothing logged yet."])];
    return lines.map(function (line) {
      return el("div", "row", [
        el("span", "time", [clock(line.at)], { title: new Date(line.at).toLocaleString() }),
        el("span", "msg " + line.level, [line.text]),
      ]);
    });
  }

  function trial(s) {
    var items = s.trial || [];
    if (!items.length) return [el("div", "empty", ["Nothing on trial. New picks arrive after ListenBrainz's Monday playlists."])];
    var grace = s.grace_days;
    return items.map(function (item) {
      var right;
      if (item.status === "pending") {
        right = badge("info", "downloading");
      } else if (item.days_left == null) {
        right = el("span", "", [""]);
      } else {
        var share = grace ? Math.max(0, Math.min(1, item.days_left / grace)) : 0;
        right = el("span", "left", [
          el("span", "meter" + (item.days_left <= LOW_DAYS ? " low" : ""), [el("i", "", [], { style: "width:" + Math.round(share * 100) + "%" })]),
          item.days_left <= 0 ? "due" : Math.ceil(item.days_left) + "d",
        ]);
      }
      return el("div", "row", [
        el("span", "track", [el("b", "", [item.artist]), el("span", "", [" — " + item.title])], {
          title: item.artist + " — " + item.title + (item.patch ? " (" + item.patch + ")" : ""),
        }),
        el("span", "left", [right]),
      ]);
    });
  }

  function render(resetScroll) {
    var old = root.querySelector && root.querySelector(".list");
    var scroll = old && !resetScroll ? old.scrollTop : 0;
    root.textContent = "";
    var parts;
    if (!latest) {
      parts = [el("div", "empty", [problem ? "Could not load status: " + problem : "Loading…"])];
    } else if (latest.error) {
      parts = [el("div", "note", ["Status unavailable: " + latest.error])];
    } else {
      var list = el("div", "list", tab === "trial" ? trial(latest) : activity(latest));
      parts = [top(latest)].concat(notes(latest), [bar(latest), list]);
      if (problem) parts.push(el("div", "note", ["Refresh failed: " + problem]));
    }
    var wrap = el("div", "wrap", parts);
    root.appendChild(wrap);
    var list2 = root.querySelector && root.querySelector(".list");
    if (list2) list2.scrollTop = scroll;
  }

  render();
  refresh();
  setInterval(refresh, REFRESH_MS);
  document.addEventListener("visibilitychange", refresh);
})();
