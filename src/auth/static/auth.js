"use strict";
(function () {
  var MESSAGES = {
    invalid: t("Wrong email address or password."),
    throttled: t("Too many attempts. Try again in a quarter of an hour."),
    expired: t("This link is no longer valid. Ask the administrator for a new one."),
    exists: t("An account already exists for this address: sign in."),
    mismatch: t("The two passwords differ."),
    short: t("Password too short: at least 12 characters."),
    name: t("Enter the name to display."),
    reset: t("Password changed. You can sign in."),
    sent: t("If this address has an account, a link to choose a new password has just been sent to it by email (or on Telegram). It is valid for one hour. Nothing within a few minutes? Check your spam, or ask the administrator."),
    verified: t("Address confirmed. You can sign in.")
  };
  var params = new URLSearchParams(window.location.search);
  var code = params.get("error");
  var box = document.getElementById("message");
  if (box && code && Object.prototype.hasOwnProperty.call(MESSAGES, code)) {
    box.textContent = MESSAGES[code];
    box.className = code === "reset" || code === "sent" || code === "verified" ? "info" : "error";
    box.hidden = false;
  }
  // A failed sign-in comes back through a redirect, which empties the form.
  // The address typed is kept for this tab only (sessionStorage, never the
  // URL: it would land in the logs), and only after a failure.
  var email = document.getElementById("email");
  var password = document.getElementById("password");
  var KEY = "jh-login-email";
  if (email && password && email.form) {   // the sign-in page only
    try {
      var kept = window.sessionStorage.getItem(KEY);
      if ((code === "invalid" || code === "throttled") && kept) {
        email.value = kept;
        password.focus();
      } else {
        window.sessionStorage.removeItem(KEY);
      }
      email.form.addEventListener("submit", function () {
        window.sessionStorage.setItem(KEY, email.value);
      });
    } catch (e) { /* storage blocked: the form simply starts empty */ }
  }
  var next = document.getElementById("next");
  if (next && params.get("next")) next.value = params.get("next");
  // The language switch comes back to this very page, query string included.
  var here = window.location.pathname + window.location.search;
  document.querySelectorAll("[data-language]").forEach(function (link) {
    link.href = "/board/language/" + link.getAttribute("data-language") +
      "?next=" + encodeURIComponent(here);
    if (link.getAttribute("data-language") === window.I18N.lang) link.setAttribute("aria-current", "true");
  });
})();
