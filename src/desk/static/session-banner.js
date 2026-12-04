// src/desk/static/session-banner.js
"use strict";

// Loaded by every page. Two roles, and nothing else (the admin link lives in the account menu):
// - under "view as", a permanent banner saying whose account this is, that
//   everything is read-only, and a button to go back;
//   the page is marked `data-read-only` for the forms that write;
// - at 80 % then 100 % of the month's LLM budget, a banner saying so.
// A 401 (sign-in page, expired session) keeps it silent: redirecting is not
// its job, the batch 1 middleware handles it.
(function () {
  var EXIT = "/board/api/admin/impersonation/exit";

  function esc(value) {
    return String(value == null ? "" : value).replace(/&/g, "&amp;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function leave(button) {
    button.disabled = true;
    fetch(EXIT, { method: "POST", credentials: "same-origin",
                  headers: { Accept: "application/json" } })
      .then(function (response) { return response.json(); })
      .then(function (data) { location.assign(data.redirect || "/board/admin"); })
      .catch(function () {
        button.disabled = false;
        button.textContent = t("Failed — try again");
      });
  }

  function showBanner(me) {
    if (document.querySelector("[data-view-as-banner]")) return;
    var bar = document.createElement("div");
    bar.setAttribute("data-view-as-banner", "");
    bar.setAttribute("role", "status");
    bar.style.cssText = "position:sticky;top:0;z-index:50;display:flex;gap:12px;" +
      "align-items:center;justify-content:center;flex-wrap:wrap;padding:8px 16px;" +
      "background:#7a2e1f;color:#fff;font:14px/1.4 system-ui,sans-serif";
    bar.innerHTML = "<span>" + t("You are viewing the account of {name}, read-only — opened by {admin}.", {
      name: "<strong>" + esc(me.display_name) + "</strong>",
      admin: esc(me.impersonator.display_name)
    }) + "</span>" +
      '<button type="button" style="font:inherit;cursor:pointer;padding:4px 10px;' +
      'border:1px solid #fff;border-radius:4px;background:#fff;color:#7a2e1f">' +
      esc(t("Back to my account")) + "</button>";
    bar.querySelector("button").addEventListener("click", function (event) {
      leave(event.currentTarget);
    });
    document.body.insertBefore(bar, document.body.firstChild);
  }

  function euros(value) { return window.I18N.number(value, 2) + " €"; }

  function showBudget(budget) {
    var old = document.querySelector("[data-budget-banner]");
    if (old) old.remove();
    var full = budget.level === "exhausted";
    var bar = document.createElement("div");
    bar.setAttribute("role", "status");
    bar.setAttribute("data-budget-banner", budget.level);
    bar.style.cssText = "padding:8px 16px;text-align:center;font:14px/1.4 system-ui,sans-serif;" +
      (full ? "background:#923b2e;color:#fff" : "background:#fbe9c6;color:#4a3410");
    var amount = t("{spent} of {budget}", { spent: euros(budget.spent_eur), budget: euros(budget.budget_eur) });
    bar.textContent = full
      ? t("This month's LLM budget is used up ({amount}): refining your offers is paused until the 1st. They stay here with their pre-score. For a top-up, ask the admin.", { amount: amount })
      : t("You have used {percent} % of this month's LLM budget ({amount}).", {
        percent: Math.round(100 * budget.spent_eur / budget.budget_eur), amount: amount
      });
    document.body.insertBefore(bar, document.body.firstChild);
  }


  // The cached copy first (shell.js keeps it), so the bars are there from
  // the first paint instead of pushing the page down a moment later.
  function apply(me) {
      if (!me) return;
      var old = document.querySelector("[data-budget-banner]");
      if (me.budget && me.budget.level && me.budget.level !== "ok") showBudget(me.budget);
      else if (old) old.remove();
      if (me.impersonator) {
        showBanner(me);
        // The pages that write disable their buttons rather than fail in 403
        // (audit bug 14): the mark stays, the event reaches those already
        // loaded.
        document.documentElement.setAttribute("data-read-only", "");
        document.dispatchEvent(new CustomEvent("jobboard:read-only"));
      }
  }
  var cached = window.TJCache ? window.TJCache.get("me") : null;
  if (cached) apply(cached);
  fetch("/board/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (response) { return response.ok ? response.json() : null; })
    .then(function (me) {
      if (me && window.TJCache) window.TJCache.set("me", me);
      if (!cached || JSON.stringify(me) !== JSON.stringify(cached)) apply(me);
    })
    .catch(function () { /* network down: the page works without a banner */ });
})();
