"use strict";

var API = "/board/api/opportunities";
var data = null, selected = null, current = null, serial = 0;
var $ = function (id) { return document.getElementById(id); };
var esc = function (value) {
  return String(value == null ? "" : value).replace(/&/g, "&amp;")
    .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
};
// The follow-up is stored as a code ("sent", "a_rechercher"): shown raw,
// the reader saw "Existing follow-up: sent". Same words as Telegram's
// /tracking and the Prospecting page.
var FOLLOW_UP_LABELS = {
  prepared: t("📄 File ready, not sent yet"), sent: t("✅ Application sent"),
  acknowledged: t("📨 Acknowledgement of receipt"), interview: t("🗣 Interview ahead"),
  answered: t("💬 Reply received"), rejected: t("🚫 Rejected or dropped"),
  a_rechercher: t("To research"), contact_identifie: t("Contact identified"),
  a_contacter: t("To contact"), contacte: t("Contacted"), reponse: t("Reply"),
  echange: t("Conversation"), opportunite: t("Opportunity"), clos: t("Closed")
};
function followUpLabel(code) { return FOLLOW_UP_LABELS[code] || code; }
function href(value) { return /^https?:\/\//i.test(value || "") ? esc(value) : "#"; }
function call(path, method, body) {
  return fetch(API + path, {
    method: method || "GET",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: body == null ? undefined : JSON.stringify(body)
  }).then(function (response) {
    if (!response.ok) return response.text().then(function (text) { throw new Error(text); });
    return response.status === 204 ? null : response.json();
  });
}
function flash(message) {
  $("flash").textContent = message; $("flash").hidden = false;
  clearTimeout(flash.timer);
  flash.timer = setTimeout(function () { $("flash").hidden = true; }, 6000);
}
function path(target) { return "/" + target.kind + "/" + encodeURIComponent(target.id); }
function list(items) { return "<ul>" + items.map(function (s) { return "<li>" + esc(s) + "</li>"; }).join("") + "</ul>"; }
function today() {
  return data.today;
}
function options(values, value) {
  return Object.keys(values).map(function (key) {
    return '<option value="' + esc(key) + '"' + (key === value ? " selected" : "") + ">" + esc(values[key]) + "</option>";
  }).join("");
}
// A proof from the portfolio has all its fields; one drawn from an
// experience of the guided profile has no result, no "to prepare" and no
// source: nothing empty is shown.
function proofHTML(proof) {
  return '<article class="card opportunity-proof"><h3>' + esc(proof.titre) + "</h3>" +
    (proof.contexte ? "<p>" + esc(proof.contexte) + "</p>" : "") +
    (proof.contribution ? "<p>" + esc(proof.contribution) + "</p>" : "") +
    (proof.resultat ? "<p><strong>" + esc(proof.resultat) + "</strong></p>" : "") +
    (proof.a_preparer ? '<p class="muted">' + esc(t("To prepare: {what}", { what: proof.a_preparer })) + "</p>" : "") +
    (proof.source ? '<a href="' + href(proof.source) + '" target="_blank" rel="noopener noreferrer">' + esc(t("Source: portfolio ↗")) + "</a>" : "") +
    "</article>";
}
function paintTargets() {
  var q = $("search").value.toLocaleLowerCase();
  var targets = data.targets.filter(function (target) {
    return (target.label + " " + (target.location || "")).toLocaleLowerCase().includes(q);
  });
  $("count").textContent = tn(targets.length, "{n} opportunity", "{n} opportunities");
  $("targets").innerHTML = targets.map(function (target) {
    var key = target.kind + ":" + target.id;
    return '<button class="target" data-kind="' + esc(target.kind) + '" data-id="' + esc(target.id) +
      '" aria-pressed="' + (selected && key === selected.kind + ":" + selected.id ? "true" : "false") +
      '">' + esc(target.label) + "<small>" + esc(target.location || t("Location to specify")) +
      " · " + esc(target.kind === "job" ? t("Offer") : t("Prospecting")) + "</small></button>";
  }).join("") || '<p class="empty">' + esc(t("Rate an offer 4 or 5 on the board, or add a prospecting target.")) + "</p>";
}
function paintReview() {
  var r = data.review;
  var columns = ["contact", "conversation", "qualified", "applied", "interview", "offer", "closed"];
  var html = '<p class="muted">' + esc(t("Targets followed since {date}.", { date: r.since })) + " " + esc(r.note) + "</p>";
  if (r.channels.length) {
    html += '<div class="scroll"><table><thead><tr><th>' + esc(t("Original channel")) + "</th><th>" + esc(t("Targets")) + "</th>" +
      columns.map(function (c) { return "<th>" + esc(data.stages[c]) + "</th>"; }).join("") +
      "</tr></thead><tbody>" + r.channels.map(function (row) {
        return "<tr><td>" + esc(data.channels[row.channel]) + "</td><td>" + row.targets + "</td>" +
          columns.map(function (c) { return "<td>" + (row[c] || 0) + "</td>"; }).join("") + "</tr>";
      }).join("") + "</tbody></table></div>";
  } else html += "<p>" + esc(t("No stage recorded in this period. Add the outcome of a conversation from a sheet.")) + "</p>";
  html += "<h3>" + esc(t("Skills cited in your favourite offers")) + "</h3><p class='muted'>" +
    esc(t("{n} offers rated 4 or 5. A cited skill is still to be qualified: it is not necessarily a blocker.", { n: r.favourite_count })) + "</p>";
  html += list(r.skills.map(function (s) { return s.name + " — " + tn(s.opportunities, "{n} offer", "{n} offers"); }));
  html += "<h3>" + esc(t("Gaps between the ranking and your choices")) + "</h3><p>" +
    esc(t("{n} personal ratings. Offers ≥ 70 turned down or offers < 55 liked:", { n: r.feedback_count })) + "</p>" +
    list(r.disagreements.map(function (d) {
      return t("{label} — your rating {rating}/5, score {score}/100", { label: d.label, rating: d.rating, score: d.score });
    }));
  if (!r.disagreements.length) html += '<p class="muted">' + esc(t("No gap of this kind observed.")) + "</p>";
  $("review").innerHTML = html;
}
var VERDICTS = { unknown: t("To check"), good: t("Favourable"), concern: t("Point of caution") };
function criterionHTML(c) {
  return '<details class="criterion" data-criterion="' + c.key + '"><summary>' + esc(c.label) +
    '<span class="tag ' + c.verdict + '">' + esc(VERDICTS[c.verdict]) + '</span></summary><p>' + esc(c.question) +
    '</p><form class="form" data-observation="' + c.key + '"><label>' + esc(t("My view")) + '<select name="verdict">' +
    options(VERDICTS, c.verdict) + '</select></label><label>' + esc(t("What I learned")) + '<textarea name="note" maxlength="2000">' +
    esc(c.note) + '</textarea></label><div class="two"><label>' + esc(t("Source or person")) + '<input name="source" maxlength="500" value="' +
    esc(c.source) + '" placeholder="' + esc(t("Conversation with the manager, job ad…")) + '"></label><label>' + esc(t("Date of the observation")) + '<input name="observed_on" type="date" max="' +
    today() + '" value="' + esc(c.observed_on || "") + '"></label></div><div><button class="primary">' + esc(t("Save this observation")) + "</button></div></form></details>";
}
function paintDetail(d) {
  var a = d.attraction, f = d.fit;
  var attraction = a.rating == null ? t("Your interest is still to be rated on the board.") : t("Your interest: {rating}/5", { rating: a.rating });
  if (d.kind === "account") attraction = t("Priority {priority}", { priority: a.priority || t("to define") }) + " · " + (a.reason || t("Motivation to specify"));
  var fit = f.stack == null ? t("Technical fit to qualify.") : t("Estimated stack proximity: {stack}/100", { stack: f.stack });
  var existing = d.existing.application || d.existing.status;
  var html = '<div class="opportunity-detail-heading"><p class="eyebrow">' + esc(t("THE NEXT MEETING")) + "</p><h2>" + esc(d.label) + '</h2><div class="actions"><a href="' + href(d.url) +
    '" target="_blank" rel="noopener noreferrer">' + esc(t("See the source ↗")) + "</a>" +
    (d.company ? '<a data-feature="company_sheet" href="/board/company?name=' + encodeURIComponent(d.company) + '">' + esc(t("Everything about {company}", { company: d.company })) + "</a>" : "") +
    '<a class="opportunity-download" href="' + API + path(d) +
    '/preparation.md">' + esc(t("Download the interview preparation")) + "</a></div>" +
    (existing ? '<p class="muted">' + esc(t("Existing follow-up: {status}", { status: followUpLabel(existing) })) + "</p>" : "") + "</div>" +
    '<div class="three"><article class="card opportunity-summary-primary"><h3>' + esc(t("Interest")) + "</h3><p>" + esc(attraction) +
    '</p></article><article class="card"><h3>' + esc(t("Fit")) + "</h3><p>" + esc(fit) +
    "</p>" + list(f.missing_skills.map(function (s) { return t("To qualify: {skill}", { skill: s }); })) +
    '</article><article class="card"><h3>' + esc(t("Missing information")) + '</h3><p id="unknown-count">' +
    esc(tn(d.unknowns.length, "{n} point to clarify", "{n} points to clarify")) + '</p><p class="muted">' + esc(t("A missing piece of information stays unknown.")) + "</p></article></div>" +
    // Two columns on a wide screen: what is learned and recorded on the
    // left, what to prepare on the right. One column was 3,200 px long.
    '<div class="opportunity-columns"><div class="opportunity-column">' +
    '<section class="card"><h2>' + esc(t("Day-to-day life in this team")) + "</h2>" +
    d.criteria.map(criterionHTML).join("") + "</section>" + "\u0001" +
    '</div><div class="opportunity-column">' +
    '<section class="card"><h2>' + esc(t("Questions for the next conversation")) + '</h2><div id="questions">' + list(d.unknowns) +
    "</div>" + (f.risks.length ? "<h3>" + esc(t("Reservations from the ad's analysis")) + "</h3>" + list(f.risks) : "") + "</section>" +
    '<section class="card"><h2>' + esc(t("Two proofs to open the discussion")) + '</h2><p class="muted">' + esc(t("Picked by keywords from the description. Choose the ones you can explain concretely.")) + "</p>" +
    (d.proofs.map(proofHTML).join("") || "<p>" + esc(t("No explicit match. See the library at the top of the page.")) + "</p>") +
    "<h3>" + esc(t("Positioning")) + "</h3><p>" + esc(d.preparation.pitch || t("Profile not configured.")) +
    "</p><h3>" + esc(t("Availability")) + "</h3><p>" + esc(d.preparation.availability || t("To specify.")) +
    "</p><h3>" + esc(t("Suggested practice")) + "</h3>" + list(d.preparation.exercises) +
    '<p class="muted">' + esc(t("Preparation suggestions, not questions announced by the employer.")) + "</p></section></div></div>";
  var steps = '<section class="card"><h2>' + esc(t("Outcomes of the steps taken")) + '</h2><p class="muted">' + esc(t("Record the stages actually reached. The automatic tracking of applications stays separate.")) + "</p>";
  steps += d.events.map(function (e) {
    return '<div class="event"><div><strong>' + esc(data.stages[e.stage]) + "</strong> · " + esc(e.occurred_on) +
      " · " + esc(data.channels[e.channel]) + "<br>" + esc(e.note) +
      '</div><button type="button" data-delete="' + e.id + '">' + esc(t("Remove")) + "</button></div>";
  }).join("");
  steps += '<form id="event-form" class="form"><div class="two"><label>' + esc(t("Stage")) + '<select name="stage">' +
    options(data.stages, "conversation") + '</select></label><label>' + esc(t("Original channel")) + '<select name="channel">' +
    options(data.channels, d.events.length ? d.events[d.events.length - 1].channel : "unknown") +
    '</select></label></div><label>' + esc(t("Date")) + '<input type="date" name="occurred_on" value="' + today() + '" max="' + today() +
    '" required></label><label>' + esc(t("Outcome or reason for stopping")) + '<textarea name="note" maxlength="2000"></textarea></label>' +
    '<div><button class="primary">' + esc(t("Record this stage")) + "</button></div></form></section>";
  if (d.existing.actions && d.existing.actions.length) {
    steps += '<details class="card"><summary>' + esc(t("Existing prospecting history")) + "</summary>" +
      list(d.existing.actions.map(function (x) {
        return (x.occurred_at || x.due_at || "").slice(0, 10) + " · " + x.action_type +
          " · " + x.state + " · " + (x.note || "");
      })) + "</details>";
  }
  $("detail").innerHTML = html.replace("\u0001", function () { return steps; });
}
function select(target) {
  selected = target;
  var request = ++serial;
  paintTargets();
  $("detail").innerHTML = '<p class="empty">' + esc(t("Loading the sheet…")) + "</p>";
  return call(path(target)).then(function (d) {
    if (request !== serial) return;
    current = d; paintDetail(d);
    history.replaceState(null, "", "?kind=" + d.kind + "&id=" + encodeURIComponent(d.id));
  }).catch(function (error) {
    if (request !== serial) return;
    $("detail").textContent = t("Could not read the sheet: {error}", { error: error.message });
  });
}
function refreshOverview() {
  return call("").then(function (payload) {
    data = payload; paintTargets(); paintReview();
    $("profile").innerHTML = "<p>" + esc(data.profile.positioning || t("Profile not configured.")) +
      "</p><p>" + esc(data.profile.mobility) + "</p><p>" + esc(data.profile.availability) + "</p>";
    $("library").innerHTML = data.proof_library.map(proofHTML).join("") ||
      '<p class="muted">' + esc(t("No proof yet: describe an experience and what it changed in My expectations, under Profile.")) +
      ' <a href="/board/preferences">' + esc(t("Fill in my profile →")) + "</a></p>";
  });
}
$("targets").addEventListener("click", function (event) {
  var button = event.target.closest("[data-id]");
  if (button) select({ kind: button.dataset.kind, id: button.dataset.id });
});
$("search").addEventListener("input", paintTargets);
$("detail").addEventListener("submit", function (event) {
  event.preventDefault();
  var form = event.target, target = selected, button = form.querySelector("button");
  var body = Object.fromEntries(new FormData(form));
  var criterion = form.dataset.observation;
  if (!target || button.disabled) return;
  button.disabled = true;
  var endpoint = path(target) + (criterion ? "/criteria/" + criterion : "/events");
  call(endpoint, criterion ? "PUT" : "POST", body).then(function (response) {
    flash(t("Saved."));
    if (selected !== target) return;
    if (criterion) {
      // Do not redraw the other forms: they may hold a draft.
      current = response;
      var tag = form.parentElement.querySelector(".tag");
      tag.textContent = VERDICTS[body.verdict];
      tag.className = "tag " + body.verdict;
      $("unknown-count").textContent = tn(response.unknowns.length, "{n} point to clarify", "{n} points to clarify");
      $("questions").innerHTML = list(response.unknowns);
    } else {
      return select(target).then(refreshOverview);
    }
  }).catch(function (error) { flash(t("Could not save: {error}", { error: error.message })); })
    .finally(function () { button.disabled = false; });
});
$("detail").addEventListener("click", function (event) {
  var button = event.target.closest("[data-delete]");
  if (!button || !selected || button.disabled) return;
  var target = selected;
  button.disabled = true;
  call(path(target) + "/events/" + button.dataset.delete, "DELETE").then(function () {
    if (selected === target) return select(target);
  }).then(refreshOverview).catch(function (error) { flash(error.message); })
    .finally(function () { button.disabled = false; });
});
refreshOverview().then(function () {
  var params = new URLSearchParams(location.search);
  if (["job", "account"].includes(params.get("kind")) && params.get("id"))
    return select({ kind: params.get("kind"), id: params.get("id") });
}).catch(function (error) {
  $("targets").textContent = t("Loading failed.");
  flash(t("Could not read the opportunities: {error}", { error: error.message }));
});
