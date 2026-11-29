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
