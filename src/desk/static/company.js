"use strict";

/* The company page: everything this account knows about one employer —
   offers open or past, its ratings and comments, its applications, its
   prospecting contacts. Read once from /board/api/company?name=…; nothing
   is edited here, every line links to where it is edited. */

var $ = function (id) { return document.getElementById(id); };

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// Only http(s) opens: the addresses come from harvested ads.
function safeHref(url) {
  var s = String(url == null ? "" : url).trim();
  return /^https?:/i.test(s) ? esc(s) : "#";
}

function shortDate(day) {
  if (!day) return "";
  return new Date(String(day).slice(0, 10) + "T12:00:00").toLocaleDateString(
    window.I18N.locale(), { day: "numeric", month: "short", year: "numeric" });
}

function whenLabel(iso) {
  var at = new Date(iso);
  if (isNaN(at)) return "";
  return at.toLocaleString(window.I18N.locale(), {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

// Same words as the board's application panel.
var STATUS_WORDS = {
  prepared: t("File ready"), sent: t("Sent"), acknowledged: t("Acknowledged"),
  interview: t("Interview"), answered: t("Reply received"),
  offer: t("Job offer"), accepted: t("status|Accepted"), rejected: t("status|Refused"),
  withdrawn: t("Withdrawn")
};
var PROSPECT_WORDS = {
  a_rechercher: t("To research"), contact_identifie: t("Contact identified"),
  a_contacter: t("To contact"), contacte: t("Contacted"), reponse: t("Reply"),
  echange: t("Conversation"), opportunite: t("Opportunity"), clos: t("Closed")
};

function offerLink(id) { return "/board?job=" + encodeURIComponent(id); }

function card(title, body, wide) {
  return '<section class="company-card' + (wide ? " wide" : "") + '"><h2>' + esc(title) + "</h2>" + body + "</section>";
}

function offersCard(d) {
  if (!d.offers.length) return card(t("Offers"), '<p class="empty">' + esc(t("No offer from this company on your board.")) + "</p>", true);
  var rows = d.offers.map(function (o) {
    return '<tr class="' + (o.open ? "" : "closed") + '"><td><a href="' + offerLink(o.id) + '">' + esc(o.title || t("Untitled")) + "</a>" +
      (o.url ? ' <a href="' + safeHref(o.url) + '" target="_blank" rel="noopener noreferrer" aria-label="' + esc(t("Open the ad")) + '">↗</a>' : "") +
      '</td><td class="hide-narrow">' + esc(o.location || "") + "</td>" +
      '<td class="num">' + (o.score == null ? "—" : esc(o.score)) + "</td>" +
      '<td class="num">' + (o.rating == null ? "—" : esc(o.rating) + "/5") + "</td>" +
      "<td>" + (o.status ? '<span class="tag status">' + esc(STATUS_WORDS[o.status] || o.status) + "</span> " : "") +
      (o.open ? '<span class="tag open">' + esc(t("open")) + "</span>"
              : '<span class="tag">' + esc(t("closed, seen {date}", { date: shortDate(o.last_seen) })) + "</span>") + "</td></tr>";
  }).join("");
  return card(t("Offers"), '<div class="table-scroll"><table><thead><tr><th scope="col">' + esc(t("Job")) +
    '</th><th scope="col" class="hide-narrow">' + esc(t("Location")) + '</th><th scope="col" class="num">' + esc(t("Score")) +
    '</th><th scope="col" class="num">' + esc(t("Your rating")) + '</th><th scope="col">' + esc(t("State")) +
    "</th></tr></thead><tbody>" + rows + "</tbody></table></div>", true);
}

function notesCard(d) {
  if (!d.notes.length) return card(t("Your ratings"), '<p class="empty">' + esc(t("Nothing rated at this company yet.")) + "</p>");
  return card(t("Your ratings"),
    (d.mean_rating != null ? '<p class="muted">' + esc(t("Average {mean}/5 over {n} ratings.", { mean: window.I18N.number(d.mean_rating), n: d.counts.rated })) + "</p>" : "") +
    '<ul class="list">' + d.notes.map(function (n) {
      return '<li><div class="note-head"><span class="note-rating">' + (n.rating == null ? "—" : esc(n.rating) + "/5") +
        '</span><a href="' + offerLink(n.id) + '">' + esc(n.title || t("Untitled")) + "</a>" +
        (n.score != null ? '<span class="muted">' + esc(t("score {score}", { score: n.score })) + "</span>" : "") + "</div>" +
        (n.comment ? "<blockquote>" + esc(n.comment) + "</blockquote>" : "") + "</li>";
    }).join("") + "</ul>");
}

function applicationsCard(d) {
  if (!d.applications.length) return card(t("Applications"), '<p class="empty">' + esc(t("No application at this company.")) + "</p>");
  return card(t("Applications"), '<ul class="list">' + d.applications.map(function (a) {
    return '<li><div class="note-head"><span class="tag status">' + esc(STATUS_WORDS[a.status] || a.status) + '</span><a href="' +
      offerLink(a.id) + '">' + esc(a.title || t("Untitled")) + "</a></div>" +
      (a.interview_at ? "<p>" + esc(t("Interview {when}", { when: whenLabel(a.interview_at) })) + "</p>" : "") +
      (a.events.length ? '<ol class="history">' + a.events.slice().reverse().map(function (e) {
        return "<li>" + esc(shortDate(e.at)) + " · " + esc(STATUS_WORDS[e.status] || e.status) + "</li>";
      }).join("") + "</ol>" : "") + "</li>";
  }).join("") + "</ul>");
}

function prospectingCard(d) {
  if (!d.prospecting.length) {
    return card(t("Prospecting"), '<p class="empty">' + esc(t("No prospecting account for this company.")) +
      ' <a href="/board/prospection">' + esc(t("Add a target →")) + "</a></p>");
  }
  return card(t("Prospecting"), d.prospecting.map(function (p) {
    var contacts = p.contacts.length
      ? '<ul class="list">' + p.contacts.map(function (c) {
          var link = c.linkedin_url ? ' <a href="' + safeHref(c.linkedin_url) + '" target="_blank" rel="noopener noreferrer">LinkedIn ↗</a>' : "";
          return "<li><strong>" + esc(c.name) + "</strong>" + (c.role ? " · " + esc(c.role) : "") + link +
            (c.email ? '<br><span class="muted">' + esc(c.email) + "</span>" : "") + "</li>";
        }).join("") + "</ul>"
      : '<p class="muted">' + esc(t("No contact yet.")) + "</p>";
    var actions = p.actions.length
      ? "<h3>" + esc(t("Latest actions")) + '</h3><ol class="history">' + p.actions.map(function (x) {
          return "<li>" + esc(x.at ? shortDate(x.at) : "") + " · " + esc(x.type || "") + " · " + esc(x.state || "") +
            (x.note ? " — " + esc(x.note) : "") + "</li>";
        }).join("") + "</ol>"
      : "";
    return "<h3>" + esc(p.name) + "</h3><p class=\"muted\">" +
      esc([PROSPECT_WORDS[p.status] || p.status, p.priority, p.city].filter(Boolean).join(" · ")) + "</p>" +
      (p.reason ? "<p>" + esc(p.reason) + "</p>" : "") + contacts + actions +
      '<p><a href="/board/opportunities?kind=account&id=' + encodeURIComponent(p.id) + '">' + esc(t("Qualify and prepare an interview →")) + "</a></p>";
  }).join(""));
}

function paint(d) {
  document.title = d.name + " — " + t("My board");
  $("company-name").textContent = d.name;
  $("crumb").textContent = d.name;
  var facts = [tn(d.counts.offers, "{n} offer", "{n} offers"),
               tn(d.counts.open, "{n} open", "{n} open"),
               tn(d.counts.applications, "{n} application", "{n} applications")];
  if (d.tier && d.tier !== "C") facts.unshift(t("tier {tier}", { tier: d.tier }));
  $("company-facts").textContent = facts.join(" · ");
  $("company").innerHTML = offersCard(d) + notesCard(d) + applicationsCard(d) + prospectingCard(d);
}

(function () {
  var name = new URLSearchParams(window.location.search).get("name") || "";
  if (!name.trim()) {
    $("company-name").textContent = t("Company");
    $("company").innerHTML = '<p class="empty">' + esc(t("No company given: open one from an offer.")) + "</p>";
    return;
  }
  fetch("/board/api/company?name=" + encodeURIComponent(name), { headers: { Accept: "application/json" } })
    .then(function (r) {
      if (r.status === 404) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then(function (d) {
      if (!d) {
        $("company-name").textContent = name;
        $("company").innerHTML = '<p class="empty">' + esc(t("Nothing known about this company on your board.")) + "</p>";
        return;
      }
      paint(d);
    })
    .catch(function (e) {
      $("company-name").textContent = name;
      $("company").innerHTML = '<p class="empty">' + esc(t("Could not read the company: {error}", { error: e.message })) + "</p>";
    });
})();
