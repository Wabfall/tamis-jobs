// src/desk/static/admin.js
"use strict";

// Administration. Same build as the other board pages: no framework, one
// call per action, and the list read again after each write rather than
// patched by hand — there are five accounts, not five thousand.

var API = "/board/api/admin";
var users = [];
var me = null;     // the admin's own id: no deactivate, demote or delete on it
var $ = function (id) { return document.getElementById(id); };
var esc = function (value) {
  return String(value == null ? "" : value).replace(/&/g, "&amp;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
};

var ACTION_LABELS = {
  invite: t("invitation"), reset_link: t("reset link"),
  activate: t("reactivation"), deactivate: t("deactivation"),
  promote: t("admin promotion"), demote: t("demotion"),
  budget: t("budget"), "delete": t("deletion"),
  budget_exempt: t("budget exemption"), credit: t("monthly top-up"),
  budget_settings: t("budget settings"), view: t("consultation"),
  impersonate: t("view as"), impersonate_end: t("end of “view as”")
};

function call(path, method, body) {
  return fetch(API + path, {
    method: method || "GET",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: body == null ? undefined : JSON.stringify(body)
  }).then(function (response) {
    if (!response.ok) {
      return response.text().then(function (text) {
        throw new Error(text || response.status + " " + response.statusText);
      });
    }
    return response.status === 204 ? null : response.json();
  });
}
function flash(message) {
  $("flash").textContent = message; $("flash").hidden = false;
  clearTimeout(flash.timer);
  flash.timer = setTimeout(function () { $("flash").hidden = true; }, 6000);
}
function euros(value) { return window.I18N.number(value, 2) + " €"; }
function when(iso) {
  return iso ? new Date(iso).toLocaleString(window.I18N.locale(), { dateStyle: "short", timeStyle: "short" }) : t("never");
}
function mark(flag) { return flag ? t("yes") : "—"; }
function byId(id) { return users.filter(function (u) { return u.id === id; })[0]; }
function button(action, id, label, danger) {
  return '<button type="button" data-action="' + action + '" data-id="' + id + '"' +
    (danger ? ' class="danger"' : "") + ">" + esc(label) + "</button>";
}
function table(headers, rows) {
  if (!rows.length) return '<p class="empty">' + esc(t("Nothing.")) + "</p>";
  return '<div class="scroll"><table><thead><tr>' +
    headers.map(function (h) { return "<th>" + esc(h) + "</th>"; }).join("") +
    "</tr></thead><tbody>" + rows.map(function (row) {
      return "<tr>" + row.map(function (cell) { return "<td>" + esc(cell) + "</td>"; }).join("") + "</tr>";
    }).join("") + "</tbody></table></div>";
}
function jobLabel(row) { return row.company ? row.company + " — " + row.title : row.job_id; }

var LEVELS = { warning: ["warn", t("80 % reached")], exhausted: ["concern", t("cap reached")] };
var PURPOSES = [["annotate", t("annotation")], ["refine", t("refining")], ["letter", t("letters")], ["mail", t("emails")], ["prospect", t("web searches")], ["cv", t("CV reading")]];

function field(name, id) { return document.querySelector('input[data-field="' + name + '"][data-id="' + id + '"]'); }
function amount(input) {
  var raw = (input && input.value || "").trim().replace(",", ".");
  var value = Number(raw);
  return raw === "" || !isFinite(value) ? null : value;
}

function spentCell(u) {
  var level = u.budget_exempt ? null : LEVELS[u.budget_level];
  var credit = u.credits_eur > 0 ? '<span class="split">' + esc(t("including top-up {amount}", { amount: euros(u.credits_eur) })) + "</span>" : "";
  var badge = u.budget_exempt ? '<span class="split">' + esc(t("exempt")) + "</span>"
    : level ? '<span class="split ' + level[0] + '">' + esc(level[1]) + "</span>" : "";
  return "<td" + (level ? ' class="' + level[0] + '"' : "") + ">" + euros(u.month_cost_eur) + " / " +
    euros(u.month_budget_eur) + credit + badge + "</td>";
}

function budgetCell(u) {
  return '<td><div class="budget">' +
    '<div class="row"><input type="number" min="0" max="100" step="0.5" data-field="budget" data-id="' + u.id +
    '" value="' + esc(u.budget_eur_month) + '" aria-label="' + esc(t("Monthly budget of {name} (€)", { name: u.display_name })) + '">' +
    button("budget", u.id, t("€/month")) + "</div>" +
    '<div class="row"><input type="number" min="0.5" max="100" step="0.5" data-field="credit" data-id="' + u.id +
    '" placeholder="+ €" aria-label="' + esc(t("Top-up for this month (€)")) + '">' + button("credit", u.id, t("this month")) + "</div>" +
    button("exempt", u.id, u.budget_exempt ? t("Cap") : t("Exempt")) + "</div></td>";
}

function paintUsers() {
  $("users").innerHTML = users.map(function (u) {
    // On one's own row the server refuses deactivate, demote and delete
    // (`_not_yourself`), and "view as" oneself shows nothing new: the page
    // no longer offers them (audit bug 14).
    var self = u.id === me;
    return "<tr><td><strong>" + esc(u.display_name) + '</strong><br><span class="muted">' + esc(u.email) + "</span></td>" +
      "<td>" + (u.is_active ? esc(t("active")) : '<span class="concern">' + esc(t("deactivated")) + "</span>") + "</td>" +
      "<td>" + mark(u.is_admin) + "</td><td>" + mark(u.telegram_linked) + "</td><td>" + mark(u.mail_linked) + "</td>" +
      "<td>" + esc(when(u.last_login_at)) + "</td>" +
      spentCell(u) + budgetCell(u) +
      // "Consult" in view; the rare actions in a menu, and "Delete" alone at
      // its foot, apart from "Reset link" (they used to sit side by side).
      '<td class="actions">' +
      button("detail", u.id, t("Consult")) +
      '<details class="row-menu"><summary aria-label="' + esc(t("More actions for {name}", { name: u.display_name })) + '">' +
      esc(t("More")) + ' ▾</summary><div class="menu">' +
      (self ? "" : button("impersonate", u.id, t("View as")) +
        button("active", u.id, u.is_active ? t("Deactivate") : t("Reactivate")) +
        button("admin", u.id, u.is_admin ? t("Demote") : t("Promote to admin"))) +
      button("reset", u.id, t("Reset link")) +
      (self ? "" : "<hr>" + button("delete", u.id, t("Delete"), true)) +
      "</div></details></td></tr>";
  }).join("") || '<tr><td colspan="9" class="empty">' + esc(t("No account.")) + "</td></tr>";
}

function usageCell(month) {
  var parts = PURPOSES.filter(function (p) { return month.by_purpose[p[0]] > 0; })
    .map(function (p) { return p[1] + " " + euros(month.by_purpose[p[0]]); });
  return "<td><strong>" + euros(month.total_eur) + "</strong>" +
    (parts.length ? '<span class="split">' + esc(parts.join(" · ")) + "</span>" : "") + "</td>";
}

function paintUsage(data) {
  var months = data.common_usage.map(function (m) { return m.month; });
  $("usage-head").innerHTML = "<tr><th>" + esc(t("Account")) + "</th>" + months.map(function (m) {
    return "<th>" + esc(m) + "</th>";
  }).join("") + "</tr>";
  var rows = users.map(function (u) {
    return "<tr><td>" + esc(u.display_name) + "</td>" + u.usage.map(usageCell).join("") + "</tr>";
  });
  rows.push('<tr><td class="muted">' + esc(t("Common pot (nobody pays)")) + "</td>" + data.common_usage.map(usageCell).join("") + "</tr>");
  $("usage").innerHTML = rows.join("");
}

function paintSettings(data) {
  var cap = data.settings.global_cap_eur_month;
  $("common").innerHTML = esc(t("Month {month}:", { month: data.month })) + " " +
    t("{amount} spent in total", { amount: "<strong>" + esc(euros(data.month_total_eur)) + "</strong>" }) +
    (cap == null ? esc(t(", no global cap")) : esc(t(" out of a global cap of {cap}", { cap: euros(cap) })) +
    (data.month_total_eur >= cap ? ' — <span class="concern">' + esc(t("reached: no more annotation or refining")) + "</span>" : "")) +
    ". " + esc(t("Common pot: {amount}.", { amount: euros(data.common_cost_eur) }));
  // Do not overwrite an entry in progress: only on first load or after a
  // save, when the field does not have focus.
  if (document.activeElement !== $("default-budget")) $("default-budget").value = data.settings.default_eur_month;
  if (document.activeElement !== $("global-cap")) $("global-cap").value = cap == null ? "" : cap;
}

function loadUsers() {
  return call("/users").then(function (data) {
    users = data.users;
    me = data.me;
    paintSettings(data);
    paintUsers();
    paintUsage(data);
  });
}
function loadAudit() {
  return call("/audit").then(function (data) {
    $("audit").innerHTML = data.entries.map(function (e) {
      return "<tr><td>" + esc(when(e.at)) + "</td><td>" + esc(e.actor_name || t("deleted account")) +
        "</td><td>" + esc(ACTION_LABELS[e.action] || e.action) + "</td><td>" + esc(e.target_email || "") +
        "</td><td>" + esc(e.detail || "") + "</td></tr>";
    }).join("") || '<tr><td colspan="5" class="empty">' + esc(t("Nothing yet.")) + "</td></tr>";
  });
}
// The search plan (batch 5): what the next cycle will ask the sources. A
// query that fetches a lot without getting anything through the gate is a
// signal to touch up the taxonomy: the server puts those first.
function loadPlan() {
  return call("/search-plan").then(function (data) {
    if (!data.enabled) {
      $("plan-summary").textContent = t("Search plan unavailable on this server.");
      return;
    }
    var capped = data.capped.map(function (id) {
      var u = byId(id); return u ? u.email : "#" + id;
    });
    $("plan-summary").textContent = tn(data.accounts, "{total} queries for {n} account", "{total} queries for {n} accounts", { total: data.total }) +
      t("; keyword boards: {terms}.", { terms: data.board_terms.join(", ") || t("no term") }) +
      (capped.length ? " " + t("At the cap, out of the plan: {accounts}.", { accounts: capped.join(", ") }) : "");
    $("plan-sources").innerHTML = data.sources.map(function (s) {
      return "<tr><td>" + esc(s.source) + "</td><td>" + s.queries + "</td><td>" + s.quota +
        "</td><td>" + s.cycles + "</td></tr>";
    }).join("") || '<tr><td colspan="4" class="empty">' + esc(t("No query: no account drives the collection.")) + "</td></tr>";
    $("plan-queries").innerHTML = data.queries.map(function (q) {
      return "<tr><td>" + esc(q.source) + "</td><td>" + esc(q.term) + "</td><td>" + esc(q.where) +
        "</td><td>" + q.users + "</td><td>" + mark(q.next) + "</td><td>" +
        esc(q.last_run_at ? when(q.last_run_at) : t("never")) + "</td><td>" + q.fetched +
        "</td><td>" + q.new + "</td><td>" + q.passed + "</td></tr>";
    }).join("");
  });
}
// Monitoring: each job board's state, and the career pages as a count per
// state. The server sorts the rows, the most worrying first.
var STATES = {
  active: ["ok", t("active")], slowed: ["ok", t("slowed down")],
  idle: ["off", t("not asked")], unknown: ["off", t("not read yet")],
  stale: ["warn", t("no recent read")], blocked: ["warn", t("blocked")],
  failing: ["bad", t("failing")], dead: ["bad", t("set aside")],
  unconfigured: ["bad", t("secrets missing")], off: ["off", t("switched off")]
};
function stateBadge(code) {
  var s = STATES[code] || ["off", code];
  return '<span class="state ' + s[0] + '">' + esc(s[1]) + "</span>";
}
function monitorDetail(r) {
  var parts = [];
  if (r.state === "idle") parts.push(t("no account wants it this cycle"));
  if (r.state === "slowed" && r.interval_h) parts.push(t("quiet: read every {hours} h", { hours: r.interval_h }));
  if (r.state === "unconfigured") parts.push(t("switched on in config.yml, but its API keys are missing"));
  if (r.failures > 0) parts.push(tn(r.failures, "{n} failed read in a row", "{n} failed reads in a row"));
  var error = r.error && r.state !== "active" && r.state !== "slowed"
    ? '<span class="split error">' + esc(r.error.length > 220 ? r.error.slice(0, 220) + "…" : r.error) + "</span>" : "";
  return "<td>" + esc(parts.join(" · ")) + error + "</td>";
}
function monitorRow(r) {
  return "<tr><td><strong>" + esc(r.label) + "</strong>" +
    (r.label !== r.name ? '<span class="split">' + esc(r.name) + "</span>" : "") + "</td>" +
    "<td>" + stateBadge(r.state) + "</td>" +
    "<td>" + esc(r.last_ok_at ? when(r.last_ok_at) : t("never")) + "</td>" +
    "<td>" + (r.last_count == null ? "—" : r.last_count) + "</td>" +
    "<td>" + r.new_7d + "</td><td>" + r.seen_24h + "</td>" + monitorDetail(r) + "</tr>";
}
function loadSources() {
  return call("/sources").then(function (data) {
    var active = data.boards.filter(function (b) { return b.state === "active" || b.state === "slowed"; }).length;
    var on = data.boards.filter(function (b) { return b.state !== "off"; }).length;
    $("monitor-summary").textContent = (data.cycle_at
      ? t("Last cycle: {date}.", { date: when(data.cycle_at) })
      : t("No cycle recorded since monitoring was installed.")) + " " +
      t("{active} job boards collecting out of {on} switched on.", { active: active, on: on });
    $("monitor-boards").innerHTML = data.boards.map(monitorRow).join("") ||
      '<tr><td colspan="7" class="empty">' + esc(t("No job board configured.")) + "</td></tr>";
    var counts = data.pages.counts;
    $("monitor-counts").innerHTML = Object.keys(STATES).filter(function (code) { return counts[code]; })
      .map(function (code) { return stateBadge(code).replace("</span>", " · " + counts[code] + "</span>"); }).join("") ||
      '<span class="muted">' + esc(t("No career page configured.")) + "</span>";
    $("monitor-pages").innerHTML = data.pages.rows.map(monitorRow).join("");
  });
}
function refresh() { return Promise.all([loadUsers().then(loadPlan), loadAudit(), loadSources()]); }

function showLink(title, data) {
  $("link-title").textContent = title;
  $("link-url").value = data.url;
  $("link-expiry").textContent = t("Valid until {date}, once. The tool sends nothing: pass it on yourself.", { date: when(data.expires_at) });
  $("link").hidden = false;
  $("link-url").select();
}

function paintDetail(d) {
  var a = d.account;
  var prefs = d.preferences
    ? "<pre>" + esc(JSON.stringify(d.preferences, null, 2)) + '</pre><p class="muted">' +
      esc(t("Updated: {date}", { date: when(d.preferences_updated_at) })) + "</p>"
    : '<p class="empty">' + esc(t("No criteria saved yet.")) + "</p>";
  $("detail").innerHTML = "<h2>" + esc(a.display_name) + ' <span class="muted">' + esc(a.email) + "</span></h2>" +
    "<h3>" + esc(t("Criteria (read-only)")) + "</h3>" + prefs +
    "<h3>" + esc(t("Ratings ({n})", { n: d.feedback.length })) + "</h3>" +
    table([t("Offer"), t("Rating"), t("Reasons"), t("Comment"), t("On")], d.feedback.map(function (f) {
      return [jobLabel(f), f.rating == null ? f.vote : f.rating + "/5", f.reasons.join(", "), f.comment || "", when(f.created_at)];
    })) +
    "<h3>" + esc(t("Applications ({n})", { n: d.applications.length })) + "</h3>" +
    table([t("Offer"), t("Status"), t("File generated"), t("Status since")], d.applications.map(function (x) {
      return [jobLabel(x), x.status, when(x.generated_at), when(x.status_at)];
    })) +
    "<h3>" + esc(t("Opportunities — stages ({n})", { n: d.opportunities.events.length })) + "</h3>" +
    table([t("Target"), t("Stage"), t("Channel"), t("Note"), t("On")], d.opportunities.events.map(function (e) {
      return [e.kind + " " + e.target_id, e.stage, e.channel, e.note, e.occurred_on];
    })) +
    "<h3>" + esc(t("Opportunities — observations ({n})", { n: d.opportunities.notes.length })) + "</h3>" +
    table([t("Target"), t("Criterion"), t("Verdict"), t("Note"), t("Updated")], d.opportunities.notes.map(function (n) {
      return [n.kind + " " + n.target_id, n.criterion, n.verdict, n.note, when(n.updated_at)];
    }));
  $("detail").hidden = false;
  $("detail").scrollIntoView({ behavior: "smooth", block: "start" });
}

var ACTIONS = {
  detail: function (u) { return call("/users/" + u.id).then(paintDetail); },
  impersonate: function (u) {
    if (!confirm(t("Open the account of {name} read-only? Your admin session is replaced until you click “Back”.", { name: u.display_name })))
      return null;
    return call("/users/" + u.id + "/impersonate", "POST", {}).then(function (d) {
      location.assign(d.redirect);
    });
  },
  active: function (u) {
    return call("/users/" + u.id + "/active", "POST", { active: !u.is_active }).then(refresh);
  },
  admin: function (u) {
    return call("/users/" + u.id + "/admin", "POST", { admin: !u.is_admin }).then(refresh);
  },
  budget: function (u) {
    var value = amount(field("budget", u.id));
    if (value == null) { flash(t("Unreadable monthly budget.")); return null; }
    return call("/users/" + u.id + "/budget", "PUT", { eur_month: value }).then(function () {
      flash(t("Budget of {name}: {amount} per month.", { name: u.display_name, amount: euros(value) }));
      return refresh();
    });
  },
  credit: function (u) {
    var value = amount(field("credit", u.id));
    if (value == null || value <= 0) { flash(t("Unreadable top-up: a positive amount.")); return null; }
    return call("/users/" + u.id + "/credits", "POST", { eur: value }).then(function () {
      flash(t("+{amount} for {name}, this month.", { amount: euros(value), name: u.display_name }));
      return refresh();
    });
  },
  exempt: function (u) {
    return call("/users/" + u.id + "/budget-exempt", "PUT", { exempt: !u.budget_exempt }).then(refresh);
  },
  reset: function (u) {
    return call("/users/" + u.id + "/reset-link", "POST", {}).then(function (d) {
      showLink(t("Reset link for {email}", { email: d.email }), d);
      return loadAudit();
    });
  },
  "delete": function (u) {
    var typed = prompt(t("Deleting {name} erases their ratings, applications and opportunities, with no way back. Type their email to confirm:", { name: u.display_name }));
    if (typed == null) return null;
    return call("/users/" + u.id, "DELETE", { confirm_email: typed }).then(function () {
      flash(t("Account deleted."));
      $("detail").hidden = true;
      return refresh();
    });
  }
};

document.addEventListener("click", function (event) {
  // A click elsewhere folds the open row menus.
  document.querySelectorAll(".row-menu[open]").forEach(function (menu) {
    if (!menu.contains(event.target)) menu.open = false;
  });
  var target = event.target.closest("button[data-action]");
  if (!target) return;
  var menu = target.closest(".row-menu");
  if (menu) menu.open = false;
  var user = byId(Number(target.dataset.id));
  var action = ACTIONS[target.dataset.action];
  if (!user || !action) return;
  target.disabled = true;
  // The button is often replaced by the following render: re-enabling it
  // costs nothing if it is already detached.
  Promise.resolve(action(user))
    .catch(function (error) { flash(error.message); })
    .then(function () { target.disabled = false; });
});

$("invite").addEventListener("submit", function (event) {
  event.preventDefault();
  call("/invitations", "POST", { email: $("invite-email").value.trim() })
    .then(function (d) {
      $("invite-email").value = "";
      showLink(t("Invitation for {email}", { email: d.email }), d);
      return loadAudit();
    })
    .catch(function (error) { flash(error.message); });
});

$("budget-settings").addEventListener("submit", function (event) {
  event.preventDefault();
  var fallback = amount($("default-budget"));
  var cap = $("global-cap").value.trim() === "" ? null : amount($("global-cap"));
  if (fallback == null || ($("global-cap").value.trim() !== "" && cap == null)) {
    flash(t("Unreadable amount.")); return;
  }
  $("default-budget").blur(); $("global-cap").blur();
  call("/budget-settings", "PUT", { default_eur_month: fallback, global_cap_eur_month: cap })
    .then(function () { flash(t("Budget settings saved.")); return refresh(); })
    .catch(function (error) { flash(error.message); });
});

$("link-copy").addEventListener("click", function () {
  var url = $("link-url").value;
  var copy = navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject(new Error());
  copy.then(function () { flash(t("Link copied.")); }, function () {
    $("link-url").select();
    flash(t("Copy refused by the browser: the link is selected, Ctrl+C."));
  });
});

refresh().catch(function (error) { flash(t("Loading failed: {error}", { error: error.message })); });
