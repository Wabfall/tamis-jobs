"use strict";

/* My account: the page knows nothing of the database, it replays each
   gesture on /board/api/account. */

(function () {
  var API = "/board/api/account";
  var $ = function (id) { return document.getElementById(id); };

  function say(id, text, ok) {
    var node = $(id);
    node.textContent = text || "";
    node.className = "status" + (text ? (ok ? " ok" : " error") : "");
  }

  function send(path, body) {
    return fetch(API + path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (b) {
        if (!r.ok) throw new Error(b.error || ("HTTP " + r.status));
        return b;
      });
    });
  }

  var GMAIL_RETURNS = {
    connected: [t("Gmail connected. The first reading happens within the hour."), true],
    refused: [t("Connection cancelled on Google's side."), false],
    expired: [t("The connection took too long: start again."), false],
    failed: [t("Google did not give access. Start again, and tick the Gmail box on the consent screen."), false],
    unavailable: [t("Email follow-up is not available on this server."), false]
  };

  function paintGmail(info) {
    var connect = $("gmail-connect"), disconnect = $("gmail-disconnect");
    var back = new URLSearchParams(window.location.search).get("gmail");
    if (!info.available) {
      connect.hidden = disconnect.hidden = true;
      say("gmail-status", t("Email follow-up is not available on this server."), false);
      return;
    }
    var c = info.connection;
    connect.hidden = !!c && c.last_error !== "revoked";
    disconnect.hidden = !c;
    if (back && GMAIL_RETURNS[back]) {
      say("gmail-status", GMAIL_RETURNS[back][0], GMAIL_RETURNS[back][1]);
    } else if (!c) {
      say("gmail-status", t("Not connected."), true);
    } else if (c.last_error === "revoked") {
      say("gmail-status", t("Google no longer gives access to {address}: connect it again.", { address: c.address || "Gmail" }), false);
    } else {
      say("gmail-status", c.last_ok_at
        ? t("Connected: {address}. Last reading on {when}.", { address: c.address || "Gmail", when: c.last_ok_at.slice(0, 16).replace("T", " ") })
        : t("Connected: {address}. Waiting for the first reading.", { address: c.address || "Gmail" }), true);
    }
  }

  function paintEmail(me) {
    var button = $("email-verify");
    var back = new URLSearchParams(window.location.search).get("email");
    if (me.email_verified_at) {
      button.hidden = true;
      say("email-status", back === "verified"
        ? t("Address confirmed. Thank you!")
        : t("{email}, confirmed on {when}.", { email: me.email, when: me.email_verified_at.slice(0, 10) }), true);
    } else if (!me.mail_available) {
      button.hidden = true;
      say("email-status", t("{email}, not confirmed yet. Email is not available on this server.", { email: me.email }), false);
    } else {
      button.hidden = false;
      say("email-status", t("{email}, not confirmed yet.", { email: me.email }), false);
    }
  }

  $("email-verify").addEventListener("click", function () {
    $("email-verify").disabled = true;
    send("/verify-email").then(function (b) {
      say("email-status", b.already ? t("Address already confirmed.")
        : t("Link sent: open it from your inbox within two days (check your spam)."), true);
    }).catch(function (e) {
      say("email-status", e.message, false);
    }).then(function () { $("email-verify").disabled = false; });
  });

  fetch(API).then(function (r) { return r.json(); }).then(function (me) {
    $("who").textContent = t("Signed in as {email}.", { email: me.email });
    paintEmail(me);
    paintGmail(me.gmail);
    var word = window.I18N.lang === "en" ? "DELETE" : "SUPPRIMER";
    $("d-confirm-label").textContent = t("Type {word} to confirm", { word: word });
    if (me.is_owner) {
      $("delete-form").hidden = true;
      $("delete-card").querySelector("p").textContent = t("Account no. 1 holds the board's history: it cannot be deleted.");
    }
  });

  $("gmail-disconnect").addEventListener("click", function () {
    if (!window.confirm(t("Disconnect Gmail? Applications will no longer move on their own."))) return;
    send("/gmail/disconnect").then(function () {
      window.location.replace("/board/account");
    }).catch(function (e) { say("gmail-status", e.message, false); });
  });

  $("password-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = e.target.elements;
    send("/password", { current: f.current.value, password: f.password.value, password2: f.password2.value })
      .then(function () {
        e.target.reset();
        say("password-status", t("Password changed. Your other sessions are closed."), true);
      })
      .catch(function (err) { say("password-status", err.message, false); });
  });

  $("delete-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = e.target.elements;
    send("/delete", { password: f.password.value, confirm: f.confirm.value })
      .then(function () { window.location.replace("/board/login"); })
      .catch(function (err) { say("delete-status", err.message, false); });
  });
})();
