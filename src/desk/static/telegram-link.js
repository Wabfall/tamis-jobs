// Telegram linking on /preferences (batch 5).
//
// Self-contained: this script only touches #telegram-link and assumes
// nothing about the rest of the page, which batch 3 writes. The server is the
// only source of truth on the linked / unlinked state; the page only asks
// for it again.
(function () {
  "use strict";

  var API = "/board/api/telegram/link";
  // Short enough for the page to switch to "linked" a few seconds after
  // /start, long enough not to hammer the server for 15 minutes.
  var POLL_MS = 4000;

  var root = document.getElementById("telegram-link");
  if (!root) return;
  var timer = null;

  function node(tag, text) {
    var n = document.createElement(tag);
    if (text) n.textContent = text;
    return n;
  }

  function button(label, onClick) {
    var b = node("button", label);
    // The block lives in batch 3's <form>: a default button would submit
    // it.
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function stopPolling() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function clear() {
    while (root.firstChild) root.removeChild(root.firstChild);
  }

  function request(method) {
    return fetch(API, {
      method: method,
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) {
        if (!r.ok) throw new Error(body.error || t("Error {status}", { status: r.status }));
        return body;
      });
    });
  }

  function showError(message) {
    var p = node("p", message);
    p.setAttribute("role", "alert");
    root.appendChild(p);
  }

  function renderState(state) {
    stopPolling();
    clear();
    root.appendChild(node("h3", "Telegram"));
    if (state.linked) {
      root.appendChild(node("p", t("✅ Linked: alerts and digest arrive on Telegram.")));
      root.appendChild(button(t("Unlink"), function () {
        if (!window.confirm(t("Unlink Telegram? No alert will go there any more."))) return;
        request("DELETE").then(renderState, function (e) { showError(e.message); });
      }));
      return;
    }
    root.appendChild(node("p", t("Not linked: no alert goes to Telegram.")));
    var link = button(t("Link Telegram"), function () {
      link.disabled = true;
      request("POST").then(renderLink, function (e) {
        link.disabled = false;
        showError(e.message);
      });
    });
    root.appendChild(link);
  }

  function renderLink(payload) {
    clear();
    root.appendChild(node("h3", "Telegram"));
    var a = node("a", t("Open Telegram and link this account"));
    a.href = payload.url;
    a.target = "_blank";
    a.rel = "noopener";
    root.appendChild(a);
    var expires = new Date(payload.expires_at);
    var hour = expires.toLocaleTimeString(window.I18N.locale(), { hour: "2-digit", minute: "2-digit" });
    root.appendChild(node("p",
      t("Single-use link, valid until {time}. In Telegram, press “Start”.", { time: hour })));
    timer = setInterval(function () {
      if (Date.now() > expires.getTime()) { load(); return; }
      request("GET").then(function (state) {
        if (state.linked) renderState(state);
      }, function () { /* try again next round */ });
    }, POLL_MS);
  }

  function load() {
    request("GET").then(renderState, function (e) {
      stopPolling();
      clear();
      showError(e.message);
    });
  }

  load();
})();
