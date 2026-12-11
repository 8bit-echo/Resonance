// Resonance panel for the DroppedNeedle plugin page.
//
// DroppedNeedle inlines this script into a sandboxed iframe (no session, no
// network of its own, about 190px tall). The page answers a few methods over
// postMessage; "search.preview" calls this plugin's GET /search route, which
// returns Resonance._status(). Refreshes every 10 seconds while visible.

(function () {
  "use strict";

  var REFRESH_MS = 10000;
  var root = document.getElementById("panel-root");
  var pending = {};
  var nextId = 1;
  var tab = "activity";
  var latest = null;
  var problem = "";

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

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "style") node.style.cssText = attrs[key];
      else if (key === "onclick") node.onclick = attrs[key];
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
    var sameDay = then.toDateString() === new Date().toDateString();
    var time = then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return sameDay ? time : then.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + time;
  }

  var COLORS = { info: "#444", warning: "#a15c00", error: "#b42318", critical: "#b42318" };

  // -- drawing ---------------------------------------------------------------

  function header(s) {
    var dot, text;
    if (s.running) {
      dot = "#2563eb";
      text = s.running.charAt(0).toUpperCase() + s.running.slice(1) + "…";
    } else if (s.last && s.last.at) {
      dot = s.last.ok ? "#16a34a" : "#b42318";
      text = "Last run " + ago(s.last.at) + (s.last.dry_run ? " (dry run)" : "") + ": " + (s.last.summary || "");
    } else {
      dot = "#9ca3af";
      text = "No run yet since loading";
    }
    var line = el("div", { style: "display:flex;gap:6px;align-items:baseline" }, [
      el("span", { style: "flex:none;width:8px;height:8px;border-radius:50%;background:" + dot }),
      el("span", { style: "font-weight:600" }, [text]),
    ]);
    var notes = [];
    if (s.dry_run) notes.push("Dry run is on: nothing is requested or deleted.");
    if (s.missing_settings && s.missing_settings.length) notes.push("Missing settings: " + s.missing_settings.join(", "));
    return el("div", {}, [line].concat(notes.map(function (note) {
      return el("div", { style: "color:#a15c00;font-size:12px" }, [note]);
    })));
  }

  function counts(s) {
    var c = s.counts || {};
    var parts = [
      ["on trial", c.active || 0],
      ["downloading", c.pending || 0],
      ["kept", c.graduated || 0],
      ["removed", c.expired || 0],
    ];
    return el("div", { style: "display:flex;gap:12px;color:#555;font-size:12px;margin:4px 0" }, parts.map(function (part) {
      return el("span", {}, [el("b", { style: "color:#111" }, [String(part[1])]), " " + part[0]]);
    }));
  }

  function tabs() {
    function button(id, label) {
      var on = tab === id;
      return el("button", {
        style: "font:inherit;font-size:12px;padding:1px 8px;border-radius:10px;cursor:pointer;border:1px solid " +
          (on ? "#111;background:#111;color:#fff" : "#ccc;background:#fff;color:#333"),
        onclick: function () { tab = id; render(); },
      }, [label]);
    }
    return el("div", { style: "display:flex;gap:6px;margin:4px 0" }, [
      button("activity", "Activity"),
      button("trial", "On trial (" + ((latest && latest.trial) || []).length + ")"),
    ]);
  }

  function activity(s) {
    var lines = (s.activity || []).slice().reverse();
    if (!lines.length) return el("div", { style: "color:#777" }, ["Nothing logged yet."]);
    return el("div", {}, lines.map(function (line) {
      return el("div", { style: "display:flex;gap:8px;font-size:12px;line-height:1.45" }, [
        el("span", { style: "flex:none;color:#888;font-variant-numeric:tabular-nums" }, [clock(line.at)]),
        el("span", { style: "color:" + (COLORS[line.level] || "#444") + ";word-break:break-word" }, [line.text]),
      ]);
    }));
  }

  function trial(s) {
    var items = s.trial || [];
    if (!items.length) return el("div", { style: "color:#777" }, ["Nothing on trial."]);
    return el("div", {}, items.map(function (item) {
      var right = item.status === "pending" ? "downloading"
        : item.days_left == null ? "" : item.days_left <= 0 ? "due" : Math.ceil(item.days_left) + "d left";
      return el("div", { style: "display:flex;gap:8px;font-size:12px;line-height:1.45" }, [
        el("span", { style: "flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" }, [
          el("b", {}, [item.artist]), " – " + item.title,
        ]),
        el("span", { style: "flex:none;color:" + (item.status === "pending" ? "#2563eb" : "#666") }, [right]),
      ]);
    }));
  }

  function render() {
    var scroll = document.scrollingElement ? document.scrollingElement.scrollTop : 0;
    root.textContent = "";
    if (!latest) {
      root.appendChild(el("div", { style: "color:#777" }, [problem ? "Could not load status: " + problem : "Loading…"]));
      return;
    }
    if (latest.error) {
      root.appendChild(el("div", { style: "color:#b42318" }, ["Status unavailable: " + latest.error]));
      return;
    }
    root.appendChild(header(latest));
    root.appendChild(counts(latest));
    root.appendChild(tabs());
    root.appendChild(tab === "trial" ? trial(latest) : activity(latest));
    if (problem) root.appendChild(el("div", { style: "color:#a15c00;font-size:11px;margin-top:4px" }, ["Refresh failed: " + problem]));
    if (document.scrollingElement) document.scrollingElement.scrollTop = scroll;
  }

  render();
  refresh();
  setInterval(refresh, REFRESH_MS);
  document.addEventListener("visibilitychange", refresh);
})();
