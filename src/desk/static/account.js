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
        // Something changed on the account: its copy is stale.
        if (window.TJCache) window.TJCache.set("account", null);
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

  // One status line per connected box; the buttons are what is left to do.
  function when(c) { return c.last_ok_at.slice(0, 16).replace("T", " "); }
  function paintGmail(info) {
    var c = info.connection, back = new URLSearchParams(window.location.search).get("gmail");
    // Gmail needs Google's client on the server; without it the button stays shut.
    if (!info.available) return;
    var alive = !!c && c.last_error !== "revoked";
    $("gmail-connect").hidden = alive;
    $("gmail-disconnect").hidden = !c;
    if (back && GMAIL_RETURNS[back]) { show("gmail-status", GMAIL_RETURNS[back][0], GMAIL_RETURNS[back][1]); return; }
    if (!c) return;
    if (!alive) show("gmail-status", t("Google no longer gives access to {address}: connect it again.", { address: c.address || "Gmail" }), false);
    else show("gmail-status", c.last_ok_at
      ? t("Connected: {address}. Last reading on {when}.", { address: c.address || "Gmail", when: when(c) })
      : t("Connected: {address}. Waiting for the first reading.", { address: c.address || "Gmail" }), true);
  }
  function show(id, text, ok) { $(id).hidden = !text; say(id, text, ok); }

  var MAIL_RETURNS = {
    connected: [t("Box connected. The first reading happens within the hour."), true],
    refused: [t("Connection cancelled on Microsoft's side."), false],
    expired: [t("The connection took too long: start again."), false],
    failed: [t("Microsoft did not give access. Start again."), false],
    unavailable: [t("Email follow-up is not available on this server."), false]
  };
  var microsoftOn = false;
  function paintImap(info) {
    if (!info || !info.available) return;
    microsoftOn = !!info.microsoft;
    var c = info.connection, viaMs = !!c && c.auth === "microsoft";
    var alive = !!c && c.last_error !== "revoked";
    $("ms-connect").hidden = !microsoftOn || (alive && viaMs);
    $("imap-block").hidden = alive && !viaMs;
    $("imap-disconnect").hidden = !c;
    var back = new URLSearchParams(window.location.search).get("mail");
    if (back && MAIL_RETURNS[back]) { show("imap-status", MAIL_RETURNS[back][0], MAIL_RETURNS[back][1]); return; }
    if (!c) return;
    if (!alive) {
      show("imap-status", viaMs
        ? t("{address} no longer gives access: sign in with Microsoft again.", { address: c.username })
        : t("{address} refused the password: save a new one.", { address: c.username }), false);
      if (!viaMs) { $("imap-block").open = true; $("imap-user").value = c.username; $("imap-host").value = c.host; }
      return;
    }
    show("imap-status", c.last_ok_at
      ? t("Connected: {address}. Last reading on {when}.", { address: c.username, when: when(c) })
      : t("Connected: {address}. Waiting for the first reading.", { address: c.username }), true);
  }

  // From the address: the server, and what this box asks for.
  var guessed = "";
  function explain(address) {
    if (!address || address.indexOf("@") < 0 || address === guessed) return;
    guessed = address;
    fetch(API + "/imap/guess?address=" + encodeURIComponent(address))
      .then(function (r) { return r.ok ? r.json() : {}; })
      .then(function (b) {
        var help = $("imap-help"), label = $("imap-pass-label"), host = $("imap-host");
        if (b.host) host.value = b.host;
        label.textContent = b.kind === "regular" ? t("Your mailbox password") : t("Application password");
        help.textContent = "";
        if (b.kind === "oauth-microsoft" && microsoftOn) {
          help.textContent = t("A Microsoft address: use “Sign in with Microsoft” above, nothing to type.");
        } else if (b.kind === "oauth-google" && !$("gmail-connect").hidden) {
          help.textContent = t("A Google address: use “Sign in with Google” above, nothing to type.");
        } else if (b.kind === "regular") {
          help.textContent = t("{provider} takes your usual mail password.", { provider: b.provider });
        } else if (b.help_url) {
          help.appendChild(document.createTextNode(t("{provider} asks for an application password, made for this use only.", { provider: b.provider }) + " "));
          var link = document.createElement("a");
          link.href = b.help_url; link.target = "_blank"; link.rel = "noopener noreferrer";
          link.textContent = t("Create it here ↗");
          help.appendChild(link);
          help.appendChild(document.createTextNode(" " + t("then paste it below.")));
        } else {
          help.textContent = t("Your provider may ask for an application password (in its security settings) rather than your usual one.");
        }
      });
  }
  $("imap-user").addEventListener("change", function () { explain(this.value.trim()); });
  $("imap-user").addEventListener("blur", function () { explain(this.value.trim()); });

  $("imap-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var f = e.target.elements, button = e.target.querySelector("button");
    button.disabled = true;
    say("imap-status", t("Trying the connection…"), true);
    send("/imap/connect", { username: f.username.value, host: f.host.value, password: f.password.value })
      .then(function () { window.location.replace("/board/account?imap=connected"); })
      .catch(function (err) { say("imap-status", err.message, false); })
      .then(function () { button.disabled = false; });
  });
  $("imap-disconnect").addEventListener("click", function () {
    if (!window.confirm(t("Disconnect this box? Applications will no longer move on their own."))) return;
    send("/imap/disconnect").then(function () { window.location.replace("/board/account"); })
      .catch(function (e) { say("imap-status", e.message, false); });
  });

  // The reader's own spending on the model; an exempt account has no cap
  // to show, and the card stays shut.
  var USES = { annotate: t("Reading the offers (your share)"), refine: t("Refining the score"),
               letter: t("Application files"), mail: t("Reading your emails"),
               prospect: t("Prospect search"), cv: t("CV import") };
  function euros(n) { return window.I18N.number(Math.round(n * 100) / 100) + " €"; }
  function paintLlm(llm) {
    if (!llm || !llm.budget || llm.budget.exempt || !(llm.budget.budget_eur > 0)) return;
    var b = llm.budget, share = Math.min(100, Math.round(100 * b.spent_eur / b.budget_eur));
    $("llm-spent").textContent = euros(b.spent_eur);
    $("llm-of").textContent = t("of {budget} this month · {share} %", { budget: euros(b.budget_eur), share: share });
    $("llm-bar").style.width = share + "%";
    $("llm-bar").parentElement.classList.toggle("near", b.level !== "ok");
    var rows = Object.keys(USES).filter(function (k) { return (llm.by_purpose[k] || 0) > 0; }).map(function (k) {
      return "<tr><th scope=\"row\">" + USES[k] + "</th><td>" + euros(llm.by_purpose[k]) + "</td></tr>";
    });
    $("llm-rows").innerHTML = rows.join("");
    var past = (llm.previous || []).filter(function (m) { return m.eur > 0; }).map(function (m) { return m.month + " " + euros(m.eur); });
    $("llm-note").textContent = t("At 80 % you are warned. At 100 %, refining stops until the 1st: your offers stay sorted by their pre-score, nothing is lost.") +
      (past.length ? " " + t("Previous months: {list}.", { list: past.join(" · ") }) : "");
    $("llm-card").hidden = false;
  }
  // Sunday's recap: one field of the expectations, saved with the rest of
  // the document so nothing else moves.
  function paintRecap() {
    var box = $("weekly-recap");
    fetch("/board/api/preferences", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        box.checked = !!d.preferences.weekly_recap;
        $("recap-card").hidden = false;
        box.addEventListener("change", function () {
          box.disabled = true;
          d.preferences.weekly_recap = box.checked;
          fetch("/board/api/preferences", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d.preferences) })
            .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); say("recap-status", box.checked ? t("Recap on: next Sunday.") : t("Recap off."), true); })
            .catch(function (e) { box.checked = !box.checked; say("recap-status", e.message, false); })
            .then(function () { box.disabled = false; });
        });
      });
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

  var recapAsked = false;
  function applyAccount(me) {
    $("who").textContent = t("Signed in as {email}.", { email: me.email });
    paintEmail(me);
    paintGmail(me.gmail);
    paintImap(me.imap);
    if (!me.gmail.available && !(me.imap && me.imap.available)) {
      $("mail-off").hidden = false;
      say("mail-off", t("Email follow-up is not available on this server."), false);
    }
    if (new URLSearchParams(window.location.search).get("imap") === "connected") show("imap-status", t("Box connected. The first reading happens within the hour."), true);
    paintLlm(me.llm);
    if (me.telegram_linked && !recapAsked) { recapAsked = true; paintRecap(); }
    var word = window.I18N.lang === "en" ? "DELETE" : "SUPPRIMER";
    $("d-confirm-label").textContent = t("Type {word} to confirm", { word: word });
    if (me.is_owner) {
      $("delete-form").hidden = true;
      $("delete-card").querySelector("p").textContent = t("Account no. 1 holds the board's history: it cannot be deleted.");
    }
  }
  // The last copy first, so the cards do not fill in one after the other.
  // Back from Google or a link (?gmail=…): the account just changed, no copy.
  if (window.TJCache && !window.location.search) window.TJCache.fetchJSON("account", API, applyAccount).catch(function () {});
  else fetch(API).then(function (r) { return r.json(); }).then(applyAccount);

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
