/* The theme chosen in the account menu, applied before the page paints:
   "dark" or "light" pinned on the root, nothing for Auto (the system's). */
(function () {
  try {
    var theme = window.localStorage.getItem("tj-theme");
    if (theme === "dark" || theme === "light") document.documentElement.setAttribute("data-theme", theme);
  } catch (e) { /* storage refused: Auto */ }
})();

/* The last data each page read, kept for this tab and this account only
   (`tj-who`, written by the server), so a page paints at once with what it
   showed last time instead of popping its blocks in one by one, then
   refreshes. Kept on this device for 7 days at most; signing out, or the
   sign-in page, empties it. */
(function () {
  var meta = document.querySelector('meta[name="tj-who"]');
  var prefix = meta ? "tj:" + meta.getAttribute("content") + ":" : null;
  var MAX_AGE = 7 * 24 * 3600 * 1000;
  function store() { try { return window.localStorage; } catch (e) { return null; } }
  function clear() {
    var s = store();
    if (!s) return;
    try {
      Object.keys(s).forEach(function (k) { if (k.indexOf("tj:") === 0) s.removeItem(k); });
    } catch (e) { /* nothing to clear */ }
  }
  function get(key) {
    var s = store();
    if (!s || !prefix) return null;
    try {
      var raw = s.getItem(prefix + key);
      if (!raw) return null;
      var box = JSON.parse(raw);
      if (!box || typeof box.at !== "number" || Date.now() - box.at > MAX_AGE) return null;
      return box.v === undefined ? null : box.v;
    } catch (e) { return null; }
  }
  function set(key, value) {
    var s = store();
    if (!s || !prefix) return;
    try {
      if (value === null) { s.removeItem(prefix + key); return; }
      var raw = JSON.stringify({ at: Date.now(), v: value });
      if (raw.length < 2000000) s.setItem(prefix + key, raw);
    } catch (e) { /* full or refused: no cache, the page still works */ }
  }
  // Paints the cached copy at once (`fromCache` true), then the network's
  // when it differs. Resolves with the fresh data, or rejects like fetch.
  function fetchJSON(key, url, apply, options) {
    var cached = get(key);
    if (cached !== null) {
      try { apply(cached, true); } catch (e) { /* a stale shape: the network's comes next */ }
    }
    return fetch(url, options || { headers: { Accept: "application/json" } })
      .then(function (r) {
        if (!r.ok) { var err = new Error("HTTP " + r.status); err.status = r.status; throw err; }
        return r.json();
      })
      .then(function (fresh) {
        if (cached === null || JSON.stringify(fresh) !== JSON.stringify(cached)) apply(fresh, false);
        set(key, fresh);
        return fresh;
      });
  }
  window.TJCache = { get: get, set: set, clear: clear, fetchJSON: fetchJSON };
  if (!prefix && !document.querySelector(".app-shell")) clear();   // sign-in pages
  document.addEventListener("submit", function (e) {
    var action = e.target && e.target.getAttribute && e.target.getAttribute("action");
    if (action === "/board/logout") clear();
  }, true);
})();
"use strict";

/* The browser side of src/i18n: the same conventions as the Python module.
   `window.I18N` (lang, languages, messages) is written just above by the
   server. Every script of the board loads after this one. */
(function () {
  var state = window.I18N || { lang: "fr", languages: {}, messages: {} };
  var CONTEXT = /^[a-z0-9_.-]+\|/;

  function fill(text, params) {
    if (!params) return text;
    return text.replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g, function (whole, name) {
      return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : whole;
    });
  }

  function lookup(msgid) {
    return Object.prototype.hasOwnProperty.call(state.messages, msgid) ? state.messages[msgid] : null;
  }

  // t("Retry"), t("Hello {name}", { name: "Ana" }), t("lane|All").
  function t(msgid, params) {
    var found = lookup(msgid);
    if (Array.isArray(found)) found = found[0];
    return fill(found || msgid.replace(CONTEXT, ""), params);
  }

  // tn(3, "{n} offer", "{n} offers"); `{n}` is always filled.
  function tn(n, singular, plural, params) {
    var many = state.lang === "fr" ? n > 1 : n !== 1;
    var found = lookup(singular);
    var text = Array.isArray(found) && found.length === 2 ? found[many ? 1 : 0]
      : (many ? plural : singular).replace(CONTEXT, "");
    var all = { n: n };
    Object.keys(params || {}).forEach(function (key) { all[key] = params[key]; });
    return fill(text, all);
  }

  // The locale for Intl and toLocale*: French stays fr-FR, English reads
  // dates the European way (day before month).
  function locale() { return state.lang === "fr" ? "fr-FR" : "en-GB"; }

  function number(value, digits) {
    return Number(value || 0).toLocaleString(locale(), {
      minimumFractionDigits: digits || 0, maximumFractionDigits: digits || 0
    });
  }

  // Signed in: the choice is stored on the account (web and Telegram);
  // signed out, the server only sets a cookie.
  function setLanguage(lang) {
    return fetch("/board/api/me/language", {
      method: "PUT", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ language: lang })
    }).then(function (response) {
      if (!response.ok) throw new Error(String(response.status));
      window.location.reload();
    });
  }

  window.t = t;
  window.tn = tn;
  window.I18N = {
    lang: state.lang, languages: state.languages, messages: state.messages,
    t: t, tn: tn, locale: locale, number: number, setLanguage: setLanguage
  };
  if (document.documentElement) document.documentElement.lang = state.lang;
})();
