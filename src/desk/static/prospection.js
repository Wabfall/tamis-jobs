"use strict";

var API = "/board/api/outreach";
var accounts = [];
var selected = null;
var view = "today";
var candidates = [];

var statusLabels = {
  a_rechercher: t("To research"), contact_identifie: t("Contact identified"),
  a_contacter: t("To contact"), contacte: t("Contacted"), reponse: t("Reply"),
  echange: t("Conversation"), opportunite: t("Opportunity"), clos: t("Closed")
};
var actionLabels = {
  linkedin_invite: t("LinkedIn invitation"), linkedin_message: t("LinkedIn message"),
  email: t("Email"), intro_request: t("Introduction request"), call: t("Call"),
  event: t("Event"), apply: t("Application"), verify: t("Check")
};

var el = {
  accounts: document.getElementById("accounts"),
  detail: document.getElementById("detail"),
  summary: document.getElementById("summary"),
  readAt: document.getElementById("read-at"),
  metricAccounts: document.getElementById("metric-accounts"),
  metricDue: document.getElementById("metric-due"),
  metricEngaged: document.getElementById("metric-engaged"),
  flash: document.getElementById("flash"),
  lane: document.getElementById("f-lane"),
  priority: document.getElementById("f-priority"),
  status: document.getElementById("f-status"),
  city: document.getElementById("f-city"),
  dialog: document.getElementById("account-dialog"),
  accountForm: document.getElementById("account-form"),
  discoveryDialog: document.getElementById("discovery-dialog"),
  discoveryForm: document.getElementById("discovery-form"),
  discoveryResults: document.getElementById("discovery-results"),
  discoverySubmit: document.getElementById("discover-submit")
};
var emptyDetail = el.detail.innerHTML;

// Same words as the offers board: "3 min ago", then the local clock time.
var readAt = null;
function paintReadAt() {
  if (!el.readAt) return;
  var at = readAt ? new Date(readAt) : null;
  if (!at || isNaN(at)) { el.readAt.textContent = ""; return; }
  var minutes = Math.floor((Date.now() - at.getTime()) / 60000);
  el.readAt.textContent = minutes < 1 ? t("updated just now")
    : minutes < 60 ? t("updated {n} min ago", { n: minutes })
    : t("updated at {time}", { time: at.toLocaleTimeString(window.I18N.locale(), { hour: "2-digit", minute: "2-digit" }) });
  el.readAt.title = at.toLocaleString(window.I18N.locale());
}
setInterval(paintReadAt, 30000);

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function safeHref(value) {
  var url = String(value || "").trim();
  return /^https?:\/\//i.test(url) ? esc(url) : "#";
}

function flash(message) {
  el.flash.textContent = message;
  el.flash.hidden = false;
  window.clearTimeout(flash.timer);
  flash.timer = window.setTimeout(function () { el.flash.hidden = true; }, 6000);
}

function api(path, options) {
  var opts = options || {};
  opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
  return fetch(API + path, opts).then(function (response) {
    if (response.ok) {
      if (response.status === 204) return null;
      return response.json();
    }
    return response.text().then(function (text) {
      throw new Error(text || ("HTTP " + response.status));
    });
  });
}

function jsonOptions(method, body) {
  return {
    method: method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  };
}

function values(form) {
  var payload = {};
  new FormData(form).forEach(function (value, key) {
    value = typeof value === "string" ? value.trim() : value;
    if (value !== "") payload[key] = value;
  });
  return payload;
}

function candidateCard(candidate, index) {
  var contact = candidate.contact_name ? '<div class="candidate-contact"><strong>' + esc(t("Point of contact:")) + '</strong> ' +
    esc(candidate.contact_name) + (candidate.contact_role ? " · " + esc(candidate.contact_role) : "") +
    (candidate.public_email ? ' · <a href="mailto:' + esc(candidate.public_email) + '">' +
      esc(candidate.public_email) + '</a>' : "") +
    '</div>' : '<div class="candidate-contact">' + esc(t("No public contact checked well enough.")) + '</div>';
  var links = '<a href="' + safeHref(candidate.source_url) +
    '" target="_blank" rel="noopener">' + esc(t("Target source ↗")) + '</a>';
  if (candidate.linkedin_url) links += '<a href="' + safeHref(candidate.linkedin_url) +
    '" target="_blank" rel="noopener">LinkedIn ↗</a>';
  if (candidate.contact_source_url && candidate.contact_source_url !== candidate.source_url) {
    links += '<a href="' + safeHref(candidate.contact_source_url) +
      '" target="_blank" rel="noopener">' + esc(t("Contact source ↗")) + '</a>';
  }
  var already = candidate.existing_account_id;
  return '<article class="card candidate"><div><div class="card-line"><div><h3>' +
    esc(candidate.name) + '</h3><div class="sub">' + esc(candidate.city || t("Location to confirm")) +
    ' · ' + esc(t("tier {tier}", { tier: candidate.tier })) + '</div></div><span class="chip">' +
    esc(t("confidence {level}", { level: candidate.confidence })) + '</span></div><p>' + esc(candidate.reason) + '</p>' + contact +
    '<div class="candidate-links">' + links + '</div></div><div class="candidate-actions">' +
    '<span class="chip ' + esc(candidate.lane) + '">' + esc(candidate.lane.toUpperCase()) + '</span>' +
    '<button type="button" class="primary" data-import-candidate="' + index + '"' +
    (already ? ' disabled' : '') + '>' + esc(already ? t("Already added") : t("Add to the pipeline")) +
    '</button></div></article>';
}

function paintCandidates() {
  if (!candidates.length) {
    el.discoveryResults.innerHTML = '<p class="search-state">' + esc(t("No sourced target found. Widen the area or the keywords.")) + '</p>';
    return;
  }
  el.discoveryResults.innerHTML = candidates.map(candidateCard).join("");
}

function importCandidate(candidate, button) {
  button.disabled = true;
  button.textContent = t("Adding…");
  var now = new Date().toISOString();
  var accountPayload = {
    name: candidate.name, city: candidate.city, lane: candidate.lane,
    segment: candidate.segment, tier: candidate.tier, priority: candidate.priority,
    reason: candidate.reason, source_url: candidate.source_url, verified_at: now
  };
  return api("/accounts", jsonOptions("POST", accountPayload)).then(function (account) {
    candidate.existing_account_id = account.id;
    if (!candidate.contact_name) return account;
    var contactPayload = {
      full_name: candidate.contact_name,
      role: candidate.contact_role,
      contact_kind: candidate.contact_kind || "peer",
      linkedin_url: candidate.linkedin_url,
      public_email: candidate.public_email,
      source_url: candidate.contact_source_url || candidate.source_url,
      verified_at: now
    };
    return api("/accounts/" + account.id + "/contacts",
      jsonOptions("POST", contactPayload)).then(function () { return account; });
  }).then(function (account) {
    selected = account.id;
    paintCandidates();
    flash(t("Target added to the pipeline."));
    return reloadSelected();
  }).catch(function (error) {
    if (candidate.existing_account_id) {
      paintCandidates();
      flash(t("Target added, but the contact could not be saved: {error}", { error: error.message }));
      return reloadSelected();
    }
    button.disabled = false;
    button.textContent = t("Add to the pipeline");
    flash(t("Could not add: {error}", { error: error.message }));
  });
}

function isDue(account) {
  if (account.status === "clos") return false;
  if (!account.next_action_at) return account.priority === "P0";
  var end = new Date();
  end.setHours(23, 59, 59, 999);
  return new Date(account.next_action_at) <= end;
}

function isLate(date) {
  return date && new Date(date) < new Date();
}

function shortDate(date) {
  if (!date) return t("no action");
  return new Intl.DateTimeFormat(window.I18N.locale(), {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit"
  }).format(new Date(date));
}

function visibleAccounts() {
  return view === "today" ? accounts.filter(isDue) : accounts;
}

function filtersQuery() {
  var query = new URLSearchParams();
  if (el.lane.value) query.set("lane", el.lane.value);
  if (el.priority.value) query.set("priority", el.priority.value);
  if (el.status.value) query.set("status", el.status.value);
  if (el.city.value.trim()) query.set("city", el.city.value.trim());
  var text = query.toString();
  return text ? "?" + text : "";
}

function loadAccounts(keepSelection) {
  return api("/accounts" + filtersQuery()).then(function (payload) {
    accounts = payload.accounts;
    readAt = payload.read_at;
    paintReadAt();
    if (!keepSelection || !accounts.some(function (a) { return a.id === selected; })) {
      selected = null;
      el.detail.innerHTML = emptyDetail;
    }
    paintAccounts();
    if (selected) return loadDetail(selected);
  }).catch(function (error) {
    flash(t("Could not read the prospecting data: {error}", { error: error.message }));
  });
}

function paintAccounts() {
  var rows = visibleAccounts();
  el.metricAccounts.textContent = accounts.length;
  el.metricDue.textContent = accounts.filter(isDue).length;
  el.metricEngaged.textContent = accounts.filter(function (account) {
    return ["reponse", "echange", "opportunite"].indexOf(account.status) !== -1;
  }).length;
  var overdue = rows.filter(function (a) { return isLate(a.next_action_at); }).length;
  el.summary.innerHTML = tn(rows.length, "{count} target", "{count} targets", { count: "<b>" + rows.length + "</b>" }) +
    (overdue ? " · " + t("{count} overdue", { count: "<b>" + overdue + "</b>" }) : "");
  if (!rows.length) {
    el.accounts.innerHTML = '<p class="empty">' + esc(t("No target in this view.")) + '</p>';
    return;
  }
  el.accounts.innerHTML = rows.map(function (account) {
    var late = isLate(account.next_action_at);
    return '<button type="button" class="account' +
      (account.id === selected ? " selected" : "") + '" aria-pressed="' +
      (account.id === selected ? "true" : "false") + '" data-account="' + account.id + '">' +
      '<span class="prio">' + esc(account.priority) + '</span><span>' +
      '<span class="name">' + esc(account.name) + '</span>' +
      '<span class="meta">' + esc(account.city || t("Location to specify")) +
      (account.tier ? " · " + esc(t("tier {tier}", { tier: account.tier })) : "") + '</span>' +
      '<span class="chips"><span class="chip ' + esc(account.lane) + '">' +
      esc(account.lane.toUpperCase()) + '</span><span class="chip' +
      (["reponse", "echange", "opportunite"].indexOf(account.status) !== -1 ? ' engaged' : '') + '">' +
      esc(statusLabels[account.status] || account.status) + '</span></span></span>' +
      '<span class="due' + (late ? ' chip late' : '') + '">' +
      esc(shortDate(account.next_action_at)) + '</span></button>';
  }).join("");
}

function statusOptions(current) {
  return Object.keys(statusLabels).map(function (value) {
    return '<option value="' + value + '"' + (value === current ? " selected" : "") + '>' +
      esc(statusLabels[value]) + '</option>';
  }).join("");
}

function contactOptions(contacts) {
  return '<option value="">' + esc(t("No contact")) + '</option>' + contacts.map(function (contact) {
    return '<option value="' + contact.id + '">' + esc(contact.full_name) + '</option>';
  }).join("");
}

function contactCard(contact) {
  var links = [];
  if (contact.linkedin_url) links.push('<a href="' + safeHref(contact.linkedin_url) +
    '" target="_blank" rel="noopener">LinkedIn</a>');
  if (contact.public_email) links.push('<a href="mailto:' + esc(contact.public_email) + '">' +
    esc(contact.public_email) + '</a>');
  return '<article class="card"><div class="card-line"><div><strong>' +
    esc(contact.full_name) + '</strong><div class="sub">' + esc(contact.role || contact.contact_kind) +
    '</div></div><span class="chip">' + esc(contact.contact_kind) + '</span></div>' +
    (links.length ? '<div class="sub">' + links.join(" · ") + '</div>' : "") + '</article>';
}

function actionCard(action, contactsById) {
  var person = action.contact_id && contactsById[action.contact_id];
  var when = action.state === "planned" ? action.due_at : action.occurred_at;
  return '<article class="card action" data-state="' + esc(action.state) + '">' +
    '<div class="card-line"><div><strong>' + esc(actionLabels[action.action_type] || action.action_type) +
    '</strong><div class="sub">' + esc(person ? person.full_name : t("No contact")) +
    (action.note ? " · " + esc(action.note) : "") + '</div></div><div>' +
    '<div class="action-time">' + esc(shortDate(when)) + '</div>' +
    (action.state === "planned" ? '<button type="button" data-done="' + action.id +
      '">' + esc(t("Done")) + '</button>' : '<span class="chip">' + esc(action.state) + '</span>') +
    '</div></div></article>';
}

function paintDetail(account) {
  var contactsById = {};
  account.contacts.forEach(function (contact) { contactsById[contact.id] = contact; });
  var source = account.source_url ? '<a class="source" href="' + safeHref(account.source_url) +
    '" target="_blank" rel="noopener">' + esc(t("See the source ↗")) + '</a>' : "";
  el.detail.innerHTML =
    '<div class="detail-head"><div><h2>' + esc(account.name) + '</h2><p class="lead">' +
    esc(account.reason || t("Targeting reason to specify.")) + '</p>' + source + '</div>' +
    '<div class="field"><label for="account-status">' + esc(t("Stage")) + '</label><select id="account-status">' +
    statusOptions(account.status) + '</select></div></div>' +
    '<a class="source" href="/board/opportunities?kind=account&id=' +
    encodeURIComponent(account.id) + '">' + esc(t("Qualify this team and prepare a conversation →")) + '</a>' +
    '<section class="section"><h3>' + esc(t("Next action")) + '</h3><div class="card"><strong>' +
    esc(shortDate(account.next_action_at)) + '</strong><div class="sub">' +
    esc(account.next_action_at ? t("A single priority: finish it or postpone it.") :
      t("Plan an action before moving the target to “contacted”.")) + '</div></div></section>' +
    '<section class="section"><h3>' + esc(t("Contacts · {n}", { n: account.contacts.length })) + '</h3>' +
    (account.contacts.length ? account.contacts.map(contactCard).join("") :
      '<p class="sub">' + esc(t("No contact identified.")) + '</p>') +
    '<details class="editor"><summary>' + esc(t("Add a contact")) + '</summary>' + contactForm() + '</details></section>' +
    '<section class="section"><h3>' + esc(t("Actions · {n}", { n: account.actions.length })) + '</h3>' +
    (account.actions.length ? account.actions.map(function (action) {
      return actionCard(action, contactsById);
    }).join("") : '<p class="sub">' + esc(t("No action recorded.")) + '</p>') +
    '<details class="editor"><summary>' + esc(t("Plan an action")) + '</summary>' +
    actionForm(account.contacts) + '</details></section>';
}

function contactForm() {
  return '<form id="contact-form" class="form">' +
    '<div class="field"><label for="contact-name">' + esc(t("Name *")) + '</label><input id="contact-name" name="full_name" required></div>' +
    '<div class="field"><label for="contact-role">' + esc(t("Role")) + '</label><input id="contact-role" name="role"></div>' +
    '<div class="field"><label for="contact-kind">' + esc(t("Type *")) + '</label><select id="contact-kind" name="contact_kind">' +
    '<option value="peer">' + esc(t("Peer")) + '</option><option value="manager">' + esc(t("Manager")) + '</option>' +
    '<option value="recruiter">' + esc(t("Recruiter")) + '</option><option value="intermediary">' + esc(t("Intermediary")) + '</option>' +
    '<option value="warm_intro">' + esc(t("Warm introduction")) + '</option></select></div>' +
    '<div class="field"><label for="contact-linkedin">LinkedIn</label><input id="contact-linkedin" name="linkedin_url" type="url" placeholder="https://…"></div>' +
    '<div class="field"><label for="contact-email">' + esc(t("Public email")) + '</label><input id="contact-email" name="public_email" type="email"></div>' +
    '<div class="field"><label for="contact-source">' + esc(t("Source of the email")) + '</label><input id="contact-source" name="source_url" type="url" placeholder="https://…"></div>' +
    '<button class="primary wide" type="submit">' + esc(t("Add the contact")) + '</button></form>';
}

function actionForm(contacts) {
  return '<form id="action-form" class="form">' +
    '<div class="field"><label for="action-type">' + esc(t("Action *")) + '</label><select id="action-type" name="action_type">' +
    Object.keys(actionLabels).map(function (value) {
      return '<option value="' + value + '">' + esc(actionLabels[value]) + '</option>';
    }).join("") + '</select></div>' +
    '<div class="field"><label for="action-contact">' + esc(t("Contact")) + '</label><select id="action-contact" name="contact_id">' +
    contactOptions(contacts) + '</select></div>' +
    '<div class="field"><label for="action-due">' + esc(t("Due date *")) + '</label><input id="action-due" name="due_local" type="datetime-local" required></div>' +
    '<div class="field"><label for="action-note">' + esc(t("Note")) + '</label><input id="action-note" name="note" placeholder="' + esc(t("Purpose of the conversation")) + '"></div>' +
    '<div class="field wide"><label for="action-draft">' + esc(t("Optional draft")) + '</label><textarea id="action-draft" name="draft"></textarea></div>' +
    '<button class="primary wide" type="submit">' + esc(t("Plan")) + '</button></form>';
}

function loadDetail(id) {
  return api("/accounts/" + encodeURIComponent(id)).then(function (account) {
    if (selected !== id) return;
    paintDetail(account);
    paintAccounts();
  }).catch(function (error) {
    flash(t("Could not open the target: {error}", { error: error.message }));
  });
}

function reloadSelected() {
  return loadAccounts(true);
}

el.accounts.addEventListener("click", function (event) {
  var button = event.target.closest("[data-account]");
  if (!button) return;
  selected = Number(button.dataset.account);
  paintAccounts();
  loadDetail(selected);
});

el.detail.addEventListener("change", function (event) {
  if (event.target.id !== "account-status" || !selected) return;
  api("/accounts/" + selected, jsonOptions("PATCH", { status: event.target.value }))
    .then(reloadSelected).catch(function (error) {
      flash(error.message); loadDetail(selected);
    });
});

el.detail.addEventListener("submit", function (event) {
  event.preventDefault();
  if (!selected) return;
  if (event.target.id === "contact-form") {
    api("/accounts/" + selected + "/contacts", jsonOptions("POST", values(event.target)))
      .then(reloadSelected).catch(function (error) { flash(error.message); });
  }
  if (event.target.id === "action-form") {
    var payload = values(event.target);
    payload.state = "planned";
    payload.due_at = new Date(payload.due_local).toISOString();
    delete payload.due_local;
    if (payload.contact_id) payload.contact_id = Number(payload.contact_id);
    api("/accounts/" + selected + "/actions", jsonOptions("POST", payload))
      .then(reloadSelected).catch(function (error) { flash(error.message); });
  }
});

el.detail.addEventListener("click", function (event) {
  var button = event.target.closest("[data-done]");
  if (!button) return;
  button.disabled = true;
  api("/actions/" + button.dataset.done, jsonOptions("PATCH", {
    state: "done", occurred_at: new Date().toISOString()
  })).then(reloadSelected).catch(function (error) {
    button.disabled = false; flash(error.message);
  });
});

document.querySelectorAll("[data-view]").forEach(function (button) {
  button.addEventListener("click", function () {
    view = button.dataset.view;
    document.querySelectorAll("[data-view]").forEach(function (item) {
      item.setAttribute("aria-pressed", item === button ? "true" : "false");
    });
    paintAccounts();
  });
});

[el.lane, el.priority, el.status].forEach(function (control) {
  control.addEventListener("change", function () { loadAccounts(false); });
});
var cityTimer;
el.city.addEventListener("input", function () {
  window.clearTimeout(cityTimer);
  cityTimer = window.setTimeout(function () { loadAccounts(false); }, 250);
});

document.getElementById("open-account").addEventListener("click", function () {
  el.dialog.showModal();
});
el.dialog.querySelector("[data-close]").addEventListener("click", function () {
  el.dialog.close();
});
el.accountForm.addEventListener("submit", function (event) {
  event.preventDefault();
  var payload = values(el.accountForm);
  payload.verified_at = new Date().toISOString();
  api("/accounts", jsonOptions("POST", payload)).then(function (account) {
    selected = account.id;
    el.accountForm.reset();
    el.dialog.close();
    return reloadSelected();
  }).catch(function (error) { flash(error.message); });
});

// The form starts from the reader's own expectations: their zones as the
// area, their passions as the field and the keywords. Read at the first
// opening only: what the reader then types stays theirs.
var discoveryPrefilled = false;
function prefillDiscovery() {
  if (discoveryPrefilled) return;
  discoveryPrefilled = true;
  api("/discover/defaults").then(function (d) {
    var f = el.discoveryForm.elements;
    if (d.lane) f.lane.value = d.lane;
    var select = f.segment;
    (d.segments || []).slice().reverse().forEach(function (code) {
      var option = select.querySelector('option[value="' + code + '"]');
      if (!option) return;
      option.textContent = option.textContent + " · " + t("your passion");
      select.insertBefore(option, select.firstChild);
    });
    if (d.segment) select.value = d.segment;
    if (d.locations && !f.locations.value) f.locations.value = d.locations;
    if (d.keywords && !f.keywords.value) f.keywords.value = d.keywords;
  }).catch(function () { discoveryPrefilled = false; });
}

document.getElementById("open-discovery").addEventListener("click", function () {
  prefillDiscovery();
  el.discoveryDialog.showModal();
});
el.discoveryDialog.querySelector("[data-close]").addEventListener("click", function () {
  el.discoveryDialog.close();
});
el.discoveryForm.addEventListener("submit", function (event) {
  event.preventDefault();
  var payload = values(el.discoveryForm);
  payload.limit = Number(payload.limit || 8);
  candidates = [];
  el.discoverySubmit.disabled = true;
  el.discoverySubmit.textContent = t("Searching…");
  el.discoveryResults.innerHTML = '<p class="search-state">' + esc(t("Searching and checking the sources…")) + '</p>';
  api("/discover", jsonOptions("POST", payload)).then(function (result) {
    candidates = result.candidates;
    paintCandidates();
  }).catch(function (error) {
    el.discoveryResults.innerHTML = "";
    flash(t("Search failed: {error}", { error: error.message }));
  }).finally(function () {
    el.discoverySubmit.disabled = false;
    el.discoverySubmit.textContent = t("Run the search");
  });
});
el.discoveryResults.addEventListener("click", function (event) {
  var button = event.target.closest("[data-import-candidate]");
  if (!button) return;
  var candidate = candidates[Number(button.dataset.importCandidate)];
  if (candidate && !candidate.existing_account_id) importCandidate(candidate, button);
});

loadAccounts(false);
