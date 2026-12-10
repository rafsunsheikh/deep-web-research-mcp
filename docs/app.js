(function () {
  "use strict";
  document.documentElement.classList.add("js");

  /* The URL checker: a browser copy of ensure_url_is_public() in server.py.
     IP literals are judged here exactly; names need a DNS lookup, which the
     server does and this page cannot. */
  var input = document.getElementById("url-input");
  var readout = document.getElementById("readout");
  var verdict = document.getElementById("verdict");
  var reason = document.getElementById("reason");

  function ipv4Parts(host) {
    var m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
    if (!m) return null;
    var p = m.slice(1).map(Number);
    return p.every(function (n) { return n <= 255; }) ? p : null;
  }

  function ipv4IsPublic(p) {
    var a = p[0], b = p[1], c = p[2];
    if (a === 0 || a === 10 || a === 127) return false;
    if (a === 100 && b >= 64 && b <= 127) return false;
    if (a === 169 && b === 254) return false;
    if (a === 172 && b >= 16 && b <= 31) return false;
    if (a === 192 && b === 168) return false;
    if (a === 192 && b === 0 && (c === 0 || c === 2)) return false;
    if (a === 198 && (b === 18 || b === 19)) return false;
    if (a === 198 && b === 51 && c === 100) return false;
    if (a === 203 && b === 0 && c === 113) return false;
    if (a >= 224) return false;
    return true;
  }

  function parseGroups(list) {
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var v4 = ipv4Parts(list[i]);
      if (v4 && i === list.length - 1) { out.push((v4[0] << 8) | v4[1], (v4[2] << 8) | v4[3]); continue; }
      if (!/^[0-9a-f]{1,4}$/i.test(list[i])) return null;
      out.push(parseInt(list[i], 16));
    }
    return out;
  }

  function expandIpv6(host) {
    var halves = host.split("::");
    if (halves.length > 2) return null;
    var head = parseGroups(halves[0] ? halves[0].split(":") : []);
    var tail = parseGroups(halves.length === 2 && halves[1] ? halves[1].split(":") : []);
    if (!head || !tail) return null;
    var fill = 8 - head.length - tail.length;
    if (fill < 0 || (halves.length === 1 && fill !== 0)) return null;
    var zeros = [];
    for (var i = 0; i < fill; i++) zeros.push(0);
    return head.concat(zeros, tail);
  }

  function ipv6IsPublic(g) {
    var zeroTo5 = g.slice(0, 5).every(function (x) { return x === 0; });
    if (zeroTo5 && g[5] === 0xffff) {
      return ipv4IsPublic([g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255]);
    }
    var first = g[0];
    if (first < 0x2000 || first > 0x3fff) return false;
    if (first === 0x2001 && g[1] === 0x0db8) return false;
    if (first === 0x2001 && g[1] < 0x0200) return false;
    return true;
  }

  function judge(raw) {
    var text = raw.trim();
    if (!text) return { kind: "maybe", verdict: "Type a URL", reason: "Paste any link a search engine might return." };
    var url;
    try { url = new URL(text); } catch (e) {
      return { kind: "bad", verdict: "Refused", reason: "not a valid URL" };
    }
    var scheme = url.protocol.replace(/:$/, "");
    if (scheme !== "http" && scheme !== "https") {
      return { kind: "bad", verdict: "Refused", reason: "scheme '" + scheme + "' is not allowed, only http and https" };
    }
    var host = url.hostname.replace(/^\[|\]$/g, "").replace(/\.$/, "").toLowerCase();
    if (!host) return { kind: "bad", verdict: "Refused", reason: "URL has no host" };
    if (host === "localhost" || host === "localhost.localdomain" || /\.localhost$/.test(host)) {
      return { kind: "bad", verdict: "Refused", reason: "host '" + host + "' is a local address" };
    }
    var v4 = ipv4Parts(host);
    if (v4) {
      return ipv4IsPublic(v4)
        ? { kind: "ok", verdict: "Allowed", reason: host + " is a public address. robots.txt is checked next." }
        : { kind: "bad", verdict: "Refused", reason: "host '" + host + "' points to a non-public address " + host };
    }
    if (host.indexOf(":") !== -1) {
      var g = expandIpv6(host);
      if (!g) return { kind: "bad", verdict: "Refused", reason: "not a valid URL" };
      return ipv6IsPublic(g)
        ? { kind: "ok", verdict: "Allowed", reason: host + " is a public address. robots.txt is checked next." }
        : { kind: "bad", verdict: "Refused", reason: "host '" + host + "' points to a non-public address " + host };
    }
    return {
      kind: "maybe",
      verdict: "Allowed if public",
      reason: "The server looks up '" + host + "' in DNS and refuses it if any address it gets back is private."
    };
  }

  function update() {
    var r = judge(input.value);
    readout.className = "readout" + (r.kind === "ok" ? " ok" : r.kind === "maybe" ? " maybe" : "");
    verdict.textContent = r.verdict;
    reason.textContent = r.reason;
  }

  if (input) {
    input.addEventListener("input", update);
    document.getElementById("checker").addEventListener("submit", function (e) { e.preventDefault(); update(); });
    Array.prototype.forEach.call(document.querySelectorAll(".presets button"), function (b) {
      b.addEventListener("click", function () { input.value = b.getAttribute("data-url"); update(); });
    });
    update();
  }

  /* Tabs with arrow-key support */
  var tabs = Array.prototype.slice.call(document.querySelectorAll('[role="tab"]'));
  function select(tab, focus) {
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (focus) tab.focus();
  }
  tabs.forEach(function (t, i) {
    t.addEventListener("click", function () { select(t, false); });
    t.addEventListener("keydown", function (e) {
      var next = null;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") next = tabs[(i + 1) % tabs.length];
      if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = tabs[(i - 1 + tabs.length) % tabs.length];
      if (e.key === "Home") next = tabs[0];
      if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) { e.preventDefault(); select(next, true); }
    });
  });

  /* Section entrances: heading, then text, then picture */
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!reduce && "IntersectionObserver" in window) {
    var groups = document.querySelectorAll("main section, .foot");
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) return;
        var parts = en.target.querySelectorAll(".enter");
        Array.prototype.forEach.call(parts, function (el, k) {
          el.style.transitionDelay = (k * 80) + "ms";
          el.classList.add("in");
        });
        io.unobserve(en.target);
      });
    }, { rootMargin: "0px 0px -10% 0px" });
    Array.prototype.forEach.call(groups, function (g) {
      var parts = g.querySelectorAll("h2, h3, .rcard, .clause, pre, .result-panel, .show-note, .big, .statement-foot p, .run-head .button, .tabs, .bands li, figure, .safety-text p, .tile");
      Array.prototype.forEach.call(parts, function (el) { el.classList.add("enter"); });
      io.observe(g);
    });
  }
})();
