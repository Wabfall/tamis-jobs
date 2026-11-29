"use strict";

/* My board — the page knows nothing about the database: it consumes the
   JSON of /board/api and replays every gesture on the API. Filtering and
   sorting are local: 1340 rows filter in one keystroke, a round trip per
   keystroke would be slower for the same result. */

var PAGE = 60;
var API = "/board/api";

/* Offered under ratings 1 to 3 only: the vocabulary is that of refusal, it
   has nothing to say under a 5. The list is the one of `src/desk/api.py`,
   which refuses any code it does not know. */
var REASONS = [
  ["hors_sujet", t("off topic")], ["poste_mou", t("job not interesting enough")],
  ["senior", t("seniority too high")], ["loin", t("too far")],
  ["esn", t("IT consultancy / staffing")], ["argent", t("not paid enough")],
  ["site", t("100 % on site")]
];

var NOTES = [1, 2, 3, 4, 5];

var AXES = [[t("Growth"), "score_growth"], [t("Passion"), "score_passion"],
            [t("Stack"), "score_stack"], [t("Pay"), "score_money"],
            [t("Housing"), "score_housing"]];

// The lines of "Why this score?", by the key `scorer.assemble_lines` gives.
// An unknown key shows as is rather than vanishing: the points must still
// add up under the reader's eyes.
var RECEIPT = {
  base: t("Weighted average of the axes"),
  seniority: t("Seniority"),
  mission_terms: t("Mission terms"),
  work_mode: t("Work mode and days on site"),
  tier: t("Employer tier"),
  mission_bonus: t("Mission bonus"),
  zone: t("Your zones"),
  region: t("Region"),
  city: t("City"),
  liked_company: t("Company you like"),
  title: t("Words in the title"),
  paris_ladder: t("Paris ladder"),
  role: t("Job family"),
  years: t("Years of experience asked"),
  level: t("Level outside your targets"),
  clamp: t("Brought back between 0 and 100"),
  ceiling: t("Western France ceiling")
};
var AXIS_NAMES = { growth: t("Growth"), passion: t("Passion"), stack: t("Stack"),
                   money: t("Pay"), housing: t("Housing") };

// Below these widths the panel sits under the list (see board.css): it then
// opens as a full-screen sheet, or touching an offer would show nothing.
var SHEET = window.matchMedia
  ? window.matchMedia("(max-width: 760px), (min-width: 1001px) and (max-width: 1279px)")
  : { matches: false };

var jobs = [];          // the list as the API returned it
var byId = {};
var details = {};       // id -> detail, cached when opened

// The offers for which an email awaits confirmation. Served apart by the
// API: it is a state of the follow-up, not a property of the offer.
var pendingMail = {};

// The reminder date of each application, served apart for the same reason.
var followUps = {};
// Its rank (1 at J+7, 2 at J+14), the days since sending, whether it is due.
var reminderInfo = {};
// The interviews still ahead: [{job_id, at}], soonest first.
var interviews = [];
var interviewDrafts = {};  // id -> {at, place} being typed in the panel
// The offer whose "Why this score?" to bring into view once its panel opens:
// a gap clicked in the strip above the list.
var whyFocus = null;

// The application of an opened offer — status, history, file — read when the
// panel opens and again after each move. The file being edited lives in
// `dossierDrafts` for the reason `drafts` exists: a repaint must not take
// the text away.
var appInfo = {};
var dossierDrafts = {};
var dossierBusy = {};   // id -> true while the model writes the file

var busy = {};          // id -> true during a write call

// The text being typed, per offer. `paint()` redraws the panel on every
// write — rating an offer while typing would erase the sentence if it lived
// only in the DOM. Cleared when sent successfully, kept otherwise.
var drafts = {};

// Rows a verdict has just pushed out of the current filter, and that stay
// displayed anyway. Without this, judging an offer under "To judge" makes it
// vanish under the finger: its buttons go with it, and changing one's mind —
// from yes to no, or adding "applied" — becomes impossible without changing
// the filter. The next click lands on nothing, which looks like a broken
// button.
//
// Emptied as soon as the view changes on purpose: filter, mode, search, or
// a new read of the database.
var kept = {};
var readAt = null;
var prefsSaved = true;  // false only when the server says the form was never saved
var commentSaved = {};  // id -> true for a few seconds after a comment is stored
var loading = false;    // a read of the database is in flight

// Read back from the address at start (`applyQuery`, under "the list in
// the address").
var state = {
  mode: "tri", filter: "todo", lane: "all", region: "all",
  sort: "score", min: 0, q: "", limit: PAGE, sel: null
};

var el = {
  rows: document.getElementById("rows"),
  panel: document.getElementById("panel"),
  more: document.getElementById("more"),
  tally: document.getElementById("tally"),
  hint: document.getElementById("hint"),
  counts: document.getElementById("counts"),
  readAt: document.getElementById("read-at"),
  flash: document.getElementById("flash")
};

/* ---------- utilities ---------- */

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// An href is not text: esc() protects the content, not the scheme. URLs come
// from harvested ads, and "javascript:..." in an href would run on click,
// with the board's origin and so the right to vote on our behalf. Only
// http(s) opens; the rest becomes a dead link, which gets noticed, unlike a
// silent execution.
function safeHref(url) {
  var s = String(url == null ? "" : url).trim();
  return /^https?:/i.test(s) ? esc(s) : "#";
}

function nf(n) { return window.I18N.number(n); }

function today() { return new Date(); }

function daysOld(job) {
  var seen = new Date(job.last_seen + "T00:00:00Z");
  return Math.max(0, Math.round((today() - seen) / 86400000));
}

function ageLabel(job) {
  var n = daysOld(job);
  if (n <= 0) return t("seen today");
  if (n === 1) return t("seen yesterday");
  return t("seen {n} d ago", { n: n });
}

function payLabel(job) {
  if (job.contract === "contractor") {
    if (job.tjm_min && job.tjm_max && job.tjm_min !== job.tjm_max) {
      return t("{min}–{max} €/d", { min: job.tjm_min, max: job.tjm_max });
    }
    if (job.tjm_max || job.tjm_min) return t("{rate} €/d", { rate: job.tjm_max || job.tjm_min });
    return t("day rate not published");
  }
  var k = function (v) { return Math.round(v / 1000) + " k€"; };
  var pay = null;
  if (job.salary_min && job.salary_max) pay = k(job.salary_min) + "–" + k(job.salary_max);
  else if (job.salary_max || job.salary_min) pay = k(job.salary_max || job.salary_min);
  if (!pay) return t("salary not published");
  return pay + (job.salary_is_estimated ? " " + t("est.") : "");
}

function lane(job) {
  return job.contract === "contractor" ? "var(--mission)" : "var(--cdi)";
}

// Nothing on the page guarantees a score fits in [0, 100], and the gutters
// do not clip: an out-of-range value would overflow its bar.
function pct(n) { return Math.max(0, Math.min(100, Number(n) || 0)); }

// The band of a rating. The 3 has its own word: it is neither a yes nor a
// no, and filing it on one side would count it as a clear-cut case.
function bandOf(n) { return n >= 4 ? "up" : n <= 2 ? "down" : "meh"; }

// The band of a row — that of its rating, or the earlier verdict for rows
// judged before the scale, which were never migrated.
function band(job) {
  return job.rating == null ? (job.vote || null) : bandOf(job.rating);
}

// When the board read the database, said the way people say it: "3 min ago",
// then the local clock time past an hour. Never UTC: nobody here reads it.
function readLabel(iso) {
  var at = new Date(iso);
  if (isNaN(at)) return "";
  var minutes = Math.floor((Date.now() - at.getTime()) / 60000);
  if (minutes < 1) return t("updated just now");
  if (minutes < 60) return t("updated {n} min ago", { n: minutes });
  return t("updated at {time}", {
    time: at.toLocaleTimeString(window.I18N.locale(), { hour: "2-digit", minute: "2-digit" })
  });
}

function paintReadAt() {
  if (!readAt) { el.readAt.textContent = ""; return; }
  el.readAt.textContent = readLabel(readAt);
  el.readAt.title = new Date(readAt).toLocaleString(window.I18N.locale());
}
setInterval(paintReadAt, 30000);

// A salary range wider than one to two says little: 60–180 k€ is a pay
// grid, not an offer. Shown, not hidden, but marked as such.
function wideRange(job) {
  return job.contract !== "contractor" && job.salary_min > 0 &&
    job.salary_max > 2 * job.salary_min;
}

// The middle of the range: sorting on the top alone puts 60–180 above
// 95–105, which is the wrong way round.
function salaryMid(job) {
  if (job.salary_min && job.salary_max) return (job.salary_min + job.salary_max) / 2;
  return job.salary_max || job.salary_min || 0;
}

function flash(message) {
  el.flash.textContent = message;
  el.flash.hidden = false;
  window.clearTimeout(flash._t);
  flash._t = window.setTimeout(function () { el.flash.hidden = true; }, 6000);
}

/* ---------- loading ---------- */

function load() {
  // One read at a time: coming back to a hidden tab fires `visibilitychange`
  // and `focus` back to back, and the periodic refresh can land during a
  // slow read. Without this guard, two responses would repaint over each
  // other for the same state.
  if (loading) return Promise.resolve();
  loading = true;
  return fetch(API + "/jobs", { headers: { Accept: "application/json" } })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then(function (payload) {
      jobs = payload.jobs;
      kept = {};
      byId = {};
      jobs.forEach(function (j) { byId[j.id] = j; });
      readAt = payload.read_at;
      pendingMail = {};
      (payload.pending_mail || []).forEach(function (id) {
        pendingMail[id] = true;
      });
      followUps = payload.follow_ups || {};
      reminderInfo = payload.reminders || {};
      interviews = payload.interviews || [];
      prefsSaved = payload.preferences_saved !== false;
      paintRegions(payload.regions || []);
      paintReadAt();
      paint();
    })
    .catch(function (e) {
      el.readAt.textContent = "";
      flash(t("The board could not read the database: {error}. Reload the page.", { error: e.message }));
    })
    .then(function () { loading = false; });
}

// The Region options come with the list: the reader's zones, then the
// countries outside them. A region that no longer holds any offer (or one
// from a link shared by another account) falls back to "All", or the list
// would stay empty with no option to say why.
function paintRegions(menu) {
  var node = document.getElementById("f-region");
  if (!node) return;
  var known = menu.some(function (m) { return m.value === state.region; });
  if (state.region !== "all" && !known) state.region = "all";
  node.innerHTML = '<option value="all">' + esc(t("region|All")) + "</option>" +
    menu.map(function (m) {
      return '<option value="' + esc(m.value) + '">' + esc(m.label) + " (" + nf(m.count) + ")</option>";
    }).join("");
  node.value = state.region;
}

function loadDetail(id) {
  if (details[id]) return Promise.resolve(details[id]);
  return fetch(API + "/jobs/" + encodeURIComponent(id))
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then(function (d) { details[id] = d; return d; })
    .catch(function () { return null; });
}

/* ---------- optimistic writes ----------

   The verdict shows at once and the call goes out behind it. If it fails,
   the row gets its earlier state back and a banner says what: a verdict
   lost silently is the one defect that would ruin the label set. */

function send(id, apply, request, what, after) {
  var job = byId[id];
  if (!job || busy[id]) return;
  var before = { vote: job.vote, rating: job.rating, reasons: job.reasons,
                 comment: job.comment, status: job.status };

  apply(job);
  kept[id] = true;
  busy[id] = true;
  paint();

  request()
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      // Only on success: this is what lets a comment draft survive a failed
      // send.
      if (after) after();
    })
    .catch(function (e) {
      job.vote = before.vote;
      job.rating = before.rating;
      job.reasons = before.reasons;
      job.comment = before.comment;
      job.status = before.status;
      flash(t("“{what}” was not saved ({error}). The row is back as it was.", { what: what, error: e.message }));
    })
    .then(function () {
      delete busy[id];
      paint();
    });
}

function post(path, body) {
  return fetch(API + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
}

// The verdict as it stood before the last rating, for U to put back. One
// step only: an undo, not a history.
var lastRating = null;

function setRating(id, n) {
  var job = byId[id];
  if (!job || busy[id]) return;
  var prev = { id: id, rating: job.rating, reasons: (job.reasons || []).slice(),
               comment: job.comment };
  var remember = function () { lastRating = prev; };

  if (job.rating === n) {                // second click: remove the rating
    send(id, function (j) {
      j.rating = null; j.vote = null; j.reasons = []; j.comment = null;
    },
      function () {
        return fetch(API + "/jobs/" + encodeURIComponent(id) + "/verdict",
                     { method: "DELETE" });
      },
      t("rating removal"), remember);
    return;
  }

  // Reasons follow the band, not the rating: 1 and 2 say the same thing,
  // 2 and 5 do not. The database applies the same rule; it is replayed here
  // so the display does not lie between the click and the response.
  var keep = band(job) === bandOf(n);

  send(id, function (j) {
    j.rating = n;
    j.vote = bandOf(n);
    if (!keep) j.reasons = [];
  },
    function () {
      return post("/jobs/" + encodeURIComponent(id) + "/verdict", { rating: n });
    },
    t("rating {n}", { n: n }), remember);
}

// U: the last rating given or removed goes back to what it was, reasons and
// sentence included (removing a rating erases its sentence; undoing the
// removal writes it again).
function undoRating() {
  var u = lastRating;
  if (!u || !byId[u.id]) { flash(t("No rating to undo.")); return; }
  lastRating = null;
  var done = function () { flash(t("Rating undone.")); };
  if (u.rating == null) {
    send(u.id, function (j) { j.rating = null; j.vote = null; j.reasons = []; j.comment = null; },
      function () {
        return fetch(API + "/jobs/" + encodeURIComponent(u.id) + "/verdict", { method: "DELETE" });
      }, t("undo"), done);
    return;
  }
  var body = { rating: u.rating };
  if (u.rating <= 3) body.reasons = u.reasons;
  if (u.comment != null) body.comment = u.comment;
  send(u.id, function (j) {
    j.rating = u.rating; j.vote = bandOf(u.rating);
    j.reasons = u.rating <= 3 ? u.reasons : []; j.comment = u.comment;
  }, function () {
    return post("/jobs/" + encodeURIComponent(u.id) + "/verdict", body);
  }, t("undo"), done);
}

function toggleReason(id, code) {
  var job = byId[id];
  if (!job || job.rating == null || job.rating > 3) return;
  var next = (job.reasons || []).slice();
  var at = next.indexOf(code);
  if (at < 0) next.push(code); else next.splice(at, 1);

  send(id, function (j) { j.reasons = next; },
    function () {
      return post("/jobs/" + encodeURIComponent(id) + "/verdict",
                  { rating: job.rating, reasons: next });
    },
    t("reason {code}", { code: code }));
}

function setComment(id, text) {
  var job = byId[id];
  if (!job || job.rating == null) return;
  var clean = text.trim();
  if (clean === (job.comment || "")) {   // nothing changed: say nothing
    delete drafts[id];
    paint();
    return;
  }

  send(id, function (j) { j.comment = clean || null; },
    function () {
      return post("/jobs/" + encodeURIComponent(id) + "/verdict",
                  { rating: job.rating, comment: clean });
    },
    t("comment"),
    // If the call fails, the draft stays and the field keeps what was
    // written. A sentence lost silently is exactly what we do not want.
    function () {
      delete drafts[id];
      commentSaved[id] = true;
      window.setTimeout(function () {
        delete commentSaved[id];
        var say = document.querySelector('[data-saved="' + id + '"]');
        if (say) say.hidden = true;
      }, 4000);
    });
}

// Applied, for the board: everything past the prepared file, except
// rejection. Email sets "acknowledged" or "interview" on its own; treating
// those rows as not applied would send them back to the workbench, and an
// "Applied" pressed on them would move them back to "sent". Rejection is not
// one more step: the row falls back under its rating.
//
// Depends on the order of statuses: see `APPLICATION_STATUSES` in
// `src/database.py`.
var APPLIED = { sent: true, acknowledged: true, interview: true,
                answered: true, offer: true, accepted: true };

// The steps in their order, then the exits. Same lists as
// `APPLICATION_STATUSES` and `APPLICATION_EXITS` in `src/database.py`.
var STEPS = ["prepared", "sent", "acknowledged", "interview", "answered",
             "offer", "accepted"];
var EXITS = ["rejected", "withdrawn"];
var STATUS_WORDS = {
  prepared: t("File ready"), sent: t("Sent"), acknowledged: t("Acknowledged"),
  interview: t("Interview"), answered: t("Reply received"),
  offer: t("Job offer"), accepted: t("status|Accepted"), rejected: t("status|Refused"),
  withdrawn: t("Withdrawn")
};
var SOURCE_WORDS = {
  web: t("on the board"), telegram: t("on Telegram"), gmail: t("from an email"),
  backfill: t("before the history began")
};

// The workbench's stages, in reading order.
var STAGES = { todo: t("To prepare"), sent: t("Sent, awaiting a reply"),
               talks: t("In talks"), offer: t("stage|Offers") };
var STAGE_ORDER = ["todo", "sent", "talks", "offer"];

function stageOf(job) {
  switch (job.status) {
    case "sent": case "acknowledged": return "sent";
    case "interview": case "answered": return "talks";
    case "offer": case "accepted": return "offer";
    default: return "todo";
  }
}

// Moving back is a correction the server only accepts on purpose: from an
// exit to anything, or to an earlier step.
function isBackward(current, target) {
  if (!current || current === target) return false;
  if (EXITS.indexOf(current) >= 0) return true;
  if (EXITS.indexOf(target) >= 0) return false;
  return STEPS.indexOf(target) < STEPS.indexOf(current);
}

function isoToday() {
  var d = today();
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") +
    "-" + String(d.getDate()).padStart(2, "0");
}

function shortDate(day) {
  return new Date(day.slice(0, 10) + "T12:00:00").toLocaleDateString(
    window.I18N.locale(), { day: "numeric", month: "short" });
}

function applied(job) {
  return APPLIED[job.status] === true;
}

function toggleApplied(id) {
  var job = byId[id];
  if (!job) return;

  if (applied(job)) {
    // Moving it on, or back, is done in the panel, where its history shows.
    pick(id, true);
    flash(t("Already sent: change its status under “Application” in the panel."));
    return;
  }

  send(id, function (j) {
    j.status = "sent";
    // No rating set on the way: it was never sent to the server anyway, and
    // inventing a 4 would be worse than a blank. `stateOf` puts "applied"
    // before the band, so the row displays right.
  },
    function () {
      return post("/jobs/" + encodeURIComponent(id) + "/status",
                  { status: "sent" });
    },
    t("applied"));
}

/* ---------- selection ---------- */

function stateOf(job) {
  if (applied(job)) return "sent";
  return band(job) || "todo";
}

// `=== true` and not mere truthiness: `pendingMail` is a plain object, and
// an id named "constructor" or "toString" would find an inherited function
// there, hence a chip on an offer that awaits nothing. Ids are sha256 and
// cannot be those, but the guard costs nothing and does not depend on that
// choice.
function waiting(job) {
  return pendingMail[job.id] === true;
}

function select() {
  var q = state.q.trim().toLowerCase();
  return jobs.filter(function (j) {
    var st = stateOf(j);

    if (waiting(j)) {
      // A question asked by email survives the state filter, whatever the
      // tab. It almost always lands on an application already sent or
      // already rated, which "To judge" leaves out: sticking to the filter
      // would show it nowhere, and send to Telegram the one thing the board
      // was meant to show.
      //
      // The other filters still apply, as for `kept`: a chosen search or
      // region remain questions asked of the list, and answering beside them
      // would be another defect.
    } else if (kept[j.id]) {
      // Kept on screen: the state filter, which it has just left, does not
      // apply to it. The other filters still do.
    } else if (state.mode === "etabli") {
      // The pipeline: what is left to prepare (rated at least 3, or a file
      // already written), then every application still alive. The 3 is there
      // because one may still decide to take it; the earlier "yes" verdicts
      // are there too, they have no rating. The exits leave it.
      var b = band(j);
      if (EXITS.indexOf(j.status) >= 0) return false;
      // An offer added by hand is a lead its author chose: it stays until
      // rated down or closed, rating or not (« Add an offer », Telegram).
      if (!applied(j) && j.status !== "prepared" && b !== "up" && b !== "meh" &&
          !(j.source === "manual" && b !== "down")) return false;
    } else if (state.filter === "gaps") {
      if (!gapOf(j)) return false;
    } else if (state.filter !== "all" && st !== state.filter) {
      return false;
    }

    if (state.lane !== "all" && j.contract !== state.lane) return false;
    if (state.region !== "all" && j.region !== state.region) return false;
    if (state.min && (j.score || 0) < state.min) return false;
    if (q) {
      var hay = ((j.title || "") + " " + (j.company || "") + " " +
                 (j.location || "")).toLowerCase();
      if (hay.indexOf(q) < 0 && !(textHits.q === q && textHits.ids[j.id] === true)) return false;
    }
    return true;
  });
}

function sortRows(rows) {
  var key = {
    score: function (j) { return j.score || 0; },
    salary: salaryMid,
    tjm: function (j) { return j.tjm_max || j.tjm_min || 0; },
    fresh: function (j) { return -daysOld(j); }
  }[state.sort];
  // The gaps read widest first, whatever the sort.
  if (state.filter === "gaps" && state.mode === "tri") key = gapOf;

  return rows.slice().sort(function (a, b) {
    // In the workbench the stage comes first, then the reminder that is due
    // soonest: the list reads as the pipeline, and in each stage what to do
    // today is on top.
    if (state.mode === "etabli") {
      var sa = STAGE_ORDER.indexOf(stageOf(a)), sb = STAGE_ORDER.indexOf(stageOf(b));
      if (sa !== sb) return sa - sb;
      var fa = followUps[a.id] || "9999", fb = followUps[b.id] || "9999";
      if (fa !== fb) return fa < fb ? -1 : 1;
    }
    // What awaits an answer goes first, even before the chosen criterion: a
    // row asking for action must not be paged behind the display limit, or
    // it would only be seen after clicking "Show more".
    var wa = waiting(a) ? 1 : 0;
    var wb = waiting(b) ? 1 : 0;
    if (wa !== wb) return wb - wa;

    var d = key(b) - key(a);
    if (d) return d;
    d = (b.score || 0) - (a.score || 0);
    if (d) return d;
    return (a.title || "").localeCompare(b.title || "", window.I18N.locale());
  });
}

/* ---------- reminders, interviews, gaps ---------- */

// "1st reminder" until one was sent, then "2nd reminder".
function reminderWord(id) {
  var r = reminderInfo[id];
  return r && r.step === 2 ? t("2nd reminder") : t("1st reminder");
}

function interviewOf(id) {
  for (var i = 0; i < interviews.length; i++) if (interviews[i].job_id === id) return interviews[i];
  return null;
}

// An instant in the reader's clock: "Thu 12 Nov, 14:30".
function whenLabel(iso) {
  var at = new Date(iso);
  if (isNaN(at)) return "";
  return at.toLocaleString(window.I18N.locale(), {
    weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

// The value a datetime-local field shows for a stored UTC instant.
function localInput(iso) {
  var at = iso ? new Date(iso) : null;
  if (!at || isNaN(at)) return "";
  var pad = function (n) { return String(n).padStart(2, "0"); };
  return at.getFullYear() + "-" + pad(at.getMonth() + 1) + "-" + pad(at.getDate()) +
    "T" + pad(at.getHours()) + ":" + pad(at.getMinutes());
}

// A rating the score contradicts: a 1 or 2 on an offer scored 70 or more, a
// 4 or 5 under 55 (the bounds of the Opportunities review). The size is the
// distance between the score and the rating brought to its scale (1 -> 0,
// 5 -> 100), as on My expectations; 0 when there is no gap.
function gapOf(job) {
  if (job.rating == null || job.score == null) return 0;
  if ((job.rating <= 2 && job.score >= 70) || (job.rating >= 4 && job.score < 55)) {
    return Math.abs(job.score - (job.rating - 1) * 25);
  }
  return 0;
}

function gapRows() {
  return jobs.filter(gapOf).sort(function (a, b) { return gapOf(b) - gapOf(a); });
}

// The strip above the list: what asks for a gesture today (reminders due,
// interviews ahead), and in Sorting the ratings the score contradicts.
// Silent when there is nothing: no "0 reminder" line.
function paintNotices() {
  var box = document.getElementById("notices");
  if (!box) return;
  var parts = [];
  var day = isoToday();
  var due = jobs.filter(function (j) {
    return followUps[j.id] && followUps[j.id] <= day && reminderInfo[j.id] &&
      (j.status === "sent" || j.status === "acknowledged");
  });
  if (due.length) {
    parts.push('<div class="notice"><strong>' +
      esc(tn(due.length, "{n} reminder due", "{n} reminders due")) + "</strong>" +
      due.slice(0, 3).map(function (j) {
        var r = reminderInfo[j.id];
        return '<button type="button" class="notice-item" data-notice="' + esc(j.id) + '">' +
          esc(j.company || t("unknown company")) + " · " + esc(reminderWord(j.id)) +
          (r.sent_days != null ? " · " + esc(t("sent {n} d ago", { n: r.sent_days })) : "") + "</button>";
      }).join("") +
      (due.length > 3 ? '<span class="notice-more">' + esc(t("+{n} in the workbench", { n: due.length - 3 })) + "</span>" : "") +
      "</div>");
  }
  var ahead = interviews.filter(function (i) { return byId[i.job_id]; });
  if (ahead.length) {
    parts.push('<div class="notice"><strong>' +
      esc(tn(ahead.length, "{n} interview ahead", "{n} interviews ahead")) + "</strong>" +
      ahead.slice(0, 3).map(function (i) {
        return '<button type="button" class="notice-item" data-notice="' + esc(i.job_id) + '">' +
          esc(byId[i.job_id].company || t("unknown company")) + " · " + esc(whenLabel(i.at)) + "</button>";
      }).join("") +
      '<a class="notice-link" href="' + API + '/interviews.ics" download>' + esc(t("Add to my calendar (.ics)")) + "</a></div>");
  }
  if (state.mode === "tri") {
    var gaps = gapRows();
    if (state.filter === "gaps") {
      parts.push('<div class="notice gaps"><strong>' +
        esc(tn(gaps.length, "{n} gap between your rating and the score", "{n} gaps between your rating and the score")) +
        "</strong><span>" + esc(t("Open one to see which lines of the score pulled it up or down.")) + "</span>" +
        '<button type="button" class="notice-link" data-gaps-off>' + esc(t("Back to the list")) + "</button></div>");
    } else if (gaps.length) {
      parts.push('<div class="notice gaps"><strong>' +
        esc(tn(gaps.length, "{n} gap between your rating and the score", "{n} gaps between your rating and the score")) + "</strong>" +
        gaps.slice(0, 2).map(function (j) {
          return '<button type="button" class="notice-item" data-gap="' + esc(j.id) + '" title="' +
            esc((j.company || "") + " — " + (j.title || "")) + '">' +
            esc(t("you gave {rating} to an offer at {score}", { rating: j.rating, score: j.score })) + "</button>";
        }).join("") +
        '<button type="button" class="notice-link" data-gaps-on>' +
        esc(tn(gaps.length, "See it", "See all {n}")) + "</button></div>");
    }
  }
  box.innerHTML = parts.join("");
  box.hidden = !parts.length;
}

/* ---------- rendering ---------- */

function chipsFor(job) {
  var out = [];
  if (waiting(job)) {
    // Neither `warn` nor `lane`: those chips describe the offer and say to
    // beware of it ("100 % on site", "too senior"). This one asks for an
    // action, and blending in with a flaw of the ad would make it read as one
    // more reproach, to ignore with the others.
    //
    // The emoji is hidden from screen readers, which would name it
    // ("mailbox with mail"), and the `title` says where the answer goes: the
    // chip signals, Telegram decides.
    out.push('<span class="chip q" title="' + esc(t("A question awaits your answer in Telegram.")) +
             '"><span aria-hidden="true">📬</span> ' + esc(t("email to confirm")) + '</span>');
  }
  if (job.status && job.status !== "prepared") {
    out.push('<span class="chip st">' + esc(STATUS_WORDS[job.status] || job.status) + "</span>");
  }
  var due = followUps[job.id];
  if (due) {
    var late = due <= isoToday();
    var word = reminderWord(job.id);
    out.push('<span class="chip' + (late ? " warn" : "") + '">' +
      esc(late ? t("{reminder}: now", { reminder: word })
               : t("{reminder} on {date}", { reminder: word, date: shortDate(due) })) + "</span>");
  }
  var iv = interviewOf(job.id);
  if (iv) out.push('<span class="chip good">' + esc(t("interview {when}", { when: whenLabel(iv.at) })) + "</span>");
  if (job.tier && job.tier !== "C") out.push('<span class="chip lane">' + esc(t("tier {tier}", { tier: job.tier })) + "</span>");
  if (job.work_mode === "remote" || (!job.work_mode && job.remote)) out.push('<span class="chip">' + esc(t("remote")) + '</span>');
  if (job.work_mode === "hybrid") out.push('<span class="chip">' + esc(t("hybrid")) + '</span>');
  if (job.work_mode === "onsite") out.push('<span class="chip warn">' + esc(t("100 % on site")) + '</span>');
  if (job.seniority_fit === "over") out.push('<span class="chip warn">' + esc(t("too senior")) + '</span>');
  if (job.seniority_fit === "under") out.push('<span class="chip">' + esc(t("below your level")) + '</span>');
  if (job.contract === "contractor" && (job.tjm_max || 0) >= 400 &&
      (job.duration_months || 0) >= 8) {
    out.push('<span class="chip good">' + esc(t("day rate ≥ 400 · ≥ 8 months")) + '</span>');
  }
  if (wideRange(job)) {
    out.push('<span class="chip warn" title="' + esc(t("The top of the range is more than twice the bottom: a pay grid rather than an offer.")) +
      '">' + esc(t("wide range")) + "</span>");
  }
  if (job.theme && job.theme !== "data") out.push('<span class="chip">' + esc(job.theme) + "</span>");
  return '<span class="chips">' + out.join("") + "</span>";
}

function rowHTML(job) {
  var sent = applied(job);
  var notes = NOTES.map(function (n) {
    return '<button type="button" data-rate="' + esc(job.id) + '" data-n="' + n +
      '" aria-pressed="' + (job.rating === n) + '">' + n + "</button>";
  }).join("");
  // A verdict given before the scale has no rating and was not migrated: say
  // so, rather than inventing one for it.
  var earlier = (job.rating == null && job.vote)
    ? '<span class="was">' + (job.vote === "up" ? t("former yes") : t("former no")) + "</span>"
    : "";

  return '<div class="row' + (state.sel === job.id ? " on" : "") +
    (busy[job.id] ? " busy" : "") + '" data-row="' + esc(job.id) +
    '" data-v="' + (band(job) || "") + '" data-post="' + (sent ? "1" : "0") +
    '" style="--lane:' + lane(job) + '">' +
    '<button type="button" class="pick" data-pick="' + esc(job.id) + '">' +
    '<span class="sc">' + (job.score == null ? "—" : job.score) +
    '<i><b style="width:' + pct(job.score) + '%"></b></i></span>' +
    '<span><span class="ti">' + esc(job.title || t("Untitled")) + "</span>" +
    '<span class="me"><span class="co">' + esc(job.company || t("unknown company")) +
    "</span>" + (job.location ? " · " + esc(job.location) : "") +
    " · " + esc(payLabel(job)) +
    (job.contract === "contractor" && job.duration_months
      ? " · " + esc(tn(job.duration_months, "{n} month", "{n} months")) : "") +
    " · " + esc(ageLabel(job)) + "</span>" + chipsFor(job) + "</span></button>" +
    '<span class="vd"><span class="rate">' + notes + "</span>" + earlier +
    '<button type="button" class="post" data-post-btn="' + esc(job.id) +
    '" aria-pressed="' + sent + '">' + esc(t("Applied")) + '</button></span></div>';
}

function panelHTML(job, detail) {
  var axes = AXES.filter(function (a) { return job[a[1]] != null; })
    .map(function (a) {
      return '<div class="ax"><span>' + a[0] + '</span><i><b style="width:' +
        pct(job[a[1]]) + '%"></b></i><span class="v">' + job[a[1]] + "</span></div>";
    }).join("");

  var notes = [];
  if (detail && detail.risks && detail.risks.length) {
    notes.push("<div><h3>" + esc(t("The model's reservations")) + "</h3><ul>" +
      detail.risks.map(function (r) { return "<li>" + esc(r) + "</li>"; }).join("") +
      "</ul></div>");
  }
  if (detail && detail.missing_skills && detail.missing_skills.length) {
    notes.push("<div><h3>" + esc(t("Skills asked for that you have not listed")) + "</h3>" +
      '<span class="chips">' + detail.missing_skills.map(function (s) {
        return '<span class="chip">' + esc(s) + "</span>";
      }).join("") + "</span></div>");
  }
  var receipt = detail && detail.why;
  if (receipt && receipt.lines && receipt.lines.length) {
    // Each axis with its share of the average: raw weights (32, 34…) say
    // nothing to the reader, percentages of the known axes do.
    var known = Object.keys(receipt.axes || {});
    var sum = known.reduce(function (n, k) { return n + receipt.axes[k].weight; }, 0);
    var weights = known.map(function (k) {
      return esc(t("{axis} {value} ({share} %)", {
        axis: AXIS_NAMES[k] || k, value: receipt.axes[k].value,
        share: Math.round(100 * receipt.axes[k].weight / sum) }));
    }).join(" · ");
    notes.push('<div class="receipt"><h3>' + esc(t("Why this score?")) + "</h3><table>" +
      receipt.lines.map(function (line) {
        var signed = line.key === "base" ? String(line.points)
          : (line.points > 0 ? "+" : "−") + Math.abs(line.points);
        return '<tr data-k="' + esc(line.key) + '"><th scope="row">' + esc(RECEIPT[line.key] || line.key) +
          (line.key === "base" && weights ? '<small>' + weights + "</small>" : "") +
          "</th><td>" + esc(signed) + "</td></tr>";
      }).join("") +
      '<tr class="total"><th scope="row">' + esc(t("Total")) + "</th><td>" + esc(receipt.total) + "</td></tr></table>" +
      (receipt.stored != null && receipt.stored !== receipt.total
        ? '<p class="hint">' + esc(t("Your board still shows {score}: the next rescore will write {total}.",
                                     { score: receipt.stored, total: receipt.total })) + "</p>" : "") +
      (receipt.refined ? "" : '<p class="hint">' + esc(t("Pre-score: the model has not refined this offer for you yet.")) + "</p>") +
      "</div>");
  }
  if (job.rating != null) {
    var block = "<div><h3>" + esc(t("Why this rating? (optional)")) + "</h3>";
    if (job.rating <= 3) {
      var chosen = job.reasons || [];
      block += '<div class="why">' + REASONS.map(function (r) {
        return '<button type="button" data-why="' + r[0] + '" data-id="' +
          esc(job.id) + '" aria-pressed="' + (chosen.indexOf(r[0]) >= 0) +
          '">' + esc(r[1]) + "</button>";
      }).join("") + "</div>";
    }
    var text = drafts[job.id] != null ? drafts[job.id] : (job.comment || "");
    block += '<textarea class="say" data-say="' + esc(job.id) + '" rows="3" ' +
      'maxlength="2000" placeholder="' + esc(t("What the boxes do not say…")) + '">' +
      esc(text) + "</textarea>" +
      '<p class="saved" role="status" data-saved="' + esc(job.id) + '"' + (commentSaved[job.id] ? "" : " hidden") + ">" +
      esc(t("Comment saved.")) + "</p></div>";
    notes.push(block);
  }

  return '<button type="button" class="sheet-close" data-close>' + esc(t("← Back to the list")) + "</button>" +
    "<h2>" + (job.company
      ? '<a class="co-link" data-feature="company_sheet" href="/board/company?name=' + encodeURIComponent(job.company) + '" title="' +
        esc(t("Everything about {company}", { company: job.company })) + '">' + esc(job.company) + "</a>"
      : "") + " — " + esc(job.title || "") + "</h2>" +
    '<p class="sub">' + esc(job.location || t("location not published")) +
    (job.tier && job.tier !== "C" ? " · " + esc(t("tier {tier}", { tier: job.tier })) : "") +
    " · " + esc(job.contract === "contractor" ? t("mission") : t("Permanent")) +
    " · " + esc(payLabel(job)) + " · " + esc(ageLabel(job)) + "</p>" +
    // The ad within reach without scrolling the panel down (2026-11-29).
    (job.url ? '<p class="quick"><a class="go" href="' + safeHref(job.url) +
      '" target="_blank" rel="noopener noreferrer">' + esc(t("Open the ad ↗")) + "</a></p>" : "") +
    '<p class="sum">' + esc(detail ? (detail.summary || t("No summary."))
                                   : t("Loading…")) + "</p>" +
    '<div class="axes"><h3>' + esc(t("The five axes of the score")) + "</h3>" + axes + "</div>" +
    '<div class="notes">' + notes.join("") + "</div>" +
    applicationHTML(job) +
    '<p><a class="go" href="/board/opportunities?kind=job&id=' +
    encodeURIComponent(job.id) + '">' + esc(t("Qualify and prepare an interview →")) + "</a></p>" +
    '<a class="go" href="' + safeHref(job.url) +
    '" target="_blank" rel="noopener noreferrer">' + esc(t("Open the ad on {source} ↗", { source: job.source })) + "</a>";
}

/* ---------- the application ---------- */

function applicationHTML(job) {
  var info = appInfo[job.id];
  var head = '<div class="app"><h3>' + esc(t("Application")) + "</h3>";
  if (!info) return head + '<p class="hint">' + esc(t("Loading…")) + "</p></div>";
  var app = info.application;
  var current = app ? app.status : null;
  var id = esc(job.id);

  var steps = STEPS.concat(EXITS).map(function (s) {
    return '<button type="button" data-status="' + s + '" data-id="' + id +
      '" aria-pressed="' + (current === s) + '">' + esc(STATUS_WORDS[s]) + "</button>";
  }).join("");

  var waitingReply = current === "sent" || current === "acknowledged";
  var follow = app && APPLIED[current]
    ? '<div class="follow-row"><label class="follow">' + esc(t("Follow up on")) +
      ' <input type="date" data-follow="' + id + '" value="' + esc(app.follow_up_at || "") + '"></label>' +
      (waitingReply && app.follow_ups_done < 2
        ? '<button type="button" data-followed="' + id + '">' + esc(t("I followed up")) + "</button>" : "") +
      (waitingReply ? '<p class="hint">' + esc(reminderLine(app)) + "</p>" : "") + "</div>" +
      interviewHTML(job.id, app)
    : "";

  var history = app && app.events.length
    ? '<ol class="history">' + app.events.slice().reverse().map(function (e) {
        return "<li><time>" + esc(shortDate(e.at)) + "</time> " +
          esc(STATUS_WORDS[e.status] || e.status) +
          " <small>" + esc(SOURCE_WORDS[e.source] || e.source) + "</small></li>";
      }).join("") + "</ol>"
    : "";

  return head + '<div class="why steps" role="group" aria-label="' + esc(t("Status")) + '">' +
    steps + "</div>" + follow + history + dossierHTML(job, info, current) + "</div>";
}

// Where the reminders stand, in one sentence.
function reminderLine(app) {
  var done = app.follow_ups_done || 0;
  if (done >= 2) return t("Two reminders sent: the board stops asking. Move on, or keep a date by hand.");
  if (done === 1) {
    return app.follow_up_at
      ? t("One reminder sent; the second is planned on {date}.", { date: shortDate(app.follow_up_at) })
      : t("One reminder sent.");
  }
  return t("A first reminder a week after sending, a second at two weeks.");
}

function interviewHTML(id, app) {
  var draft = interviewDrafts[id] || {};
  var at = draft.at != null ? draft.at : localInput(app.interview_at);
  var place = draft.place != null ? draft.place : (app.interview_place || "");
  var key = esc(id);
  return '<div class="interview"><h3>' + esc(t("Next interview")) + "</h3>" +
    '<div class="interview-fields"><label>' + esc(t("Date and time")) +
    '<input type="datetime-local" data-iv-at="' + key + '" value="' + esc(at) + '"></label>' +
    "<label>" + esc(t("Where")) + '<input type="text" maxlength="300" data-iv-place="' + key + '" value="' + esc(place) +
    '" placeholder="' + esc(t("Address or video link")) + '"></label></div>' +
    '<div class="actions"><button type="button" data-iv-save="' + key + '">' + esc(t("Save the interview")) + "</button>" +
    (app.interview_at
      ? '<a class="button" href="' + API + "/jobs/" + encodeURIComponent(id) + '/interview.ics" download>' +
        esc(t("Add to my calendar (.ics)")) + "</a>" +
        '<button type="button" data-iv-clear="' + key + '">' + esc(t("Remove")) + "</button>"
      : "") + "</div></div>";
}

function followedUp(id) {
  post("/jobs/" + encodeURIComponent(id) + "/follow-up/done", {})
    .then(answer)
    .then(function (body) {
      if (body.follow_up_at) followUps[id] = body.follow_up_at; else delete followUps[id];
      if (reminderInfo[id] || body.follow_up_at) {
        reminderInfo[id] = { due: body.follow_up_at, step: Math.min(2, body.follow_ups_done + 1),
                             sent_days: reminderInfo[id] ? reminderInfo[id].sent_days : null, late: false };
      }
      if (!body.follow_up_at) delete reminderInfo[id];
      var a = appInfo[id] && appInfo[id].application;
      if (a) { a.follow_up_at = body.follow_up_at; a.follow_ups_done = body.follow_ups_done; }
      flash(body.follow_up_at
        ? t("Reminder noted. Next one on {date}.", { date: shortDate(body.follow_up_at) })
        : t("Reminder noted. No more reminders for this one."));
    })
    .catch(function (e) { flash(t("The reminder was not saved ({error}).", { error: e.message })); })
    .then(paint);
}

function saveInterview(id, clear) {
  var draft = interviewDrafts[id] || {};
  var app = appInfo[id] && appInfo[id].application;
  var local = clear ? "" : (draft.at != null ? draft.at : localInput(app && app.interview_at));
  var at = null;
  if (local) {
    var parsed = new Date(local);
    if (isNaN(parsed)) { flash(t("Give a date and a time.")); return; }
    at = parsed.toISOString();
  } else if (!clear) { flash(t("Give a date and a time.")); return; }
  var place = clear ? "" : (draft.place != null ? draft.place : (app && app.interview_place) || "");
  post("/jobs/" + encodeURIComponent(id) + "/interview", { at: at, place: place })
    .then(answer)
    .then(function (d) {
      appInfo[id] = d;
      delete interviewDrafts[id];
      interviews = interviews.filter(function (i) { return i.job_id !== id; });
      var saved = d.application && d.application.interview_at;
      if (saved && new Date(saved) > Date.now() - 12 * 3600000) {
        interviews.push({ job_id: id, at: saved });
        interviews.sort(function (a, b) { return a.at < b.at ? -1 : 1; });
      }
      flash(saved ? t("Interview saved.") : t("Interview removed."));
    })
    .catch(function (e) { flash(t("The interview was not saved ({error}).", { error: e.message })); })
    .then(paint);
}

function dossierHTML(job, info, current) {
  var id = esc(job.id);
  var head = '<div class="dossier"><h3>' + esc(t("Application file")) + "</h3>";
  if (dossierBusy[job.id]) {
    return head + '<p class="hint">' + esc(t("Writing the file… it takes about a minute.")) + "</p></div>";
  }
  var text = dossierDrafts[job.id] != null ? dossierDrafts[job.id] : info.dossier;
  if (text == null) {
    return head + '<p class="hint">' +
      esc(t("A cover letter, CV bullet points and interview questions, written for this offer from your free profile.")) +
      '</p><div class="actions">' +
      '<button type="button" class="primary" data-gen="' + id + '"' +
      (info.can_generate ? "" : " disabled") + ">" + esc(t("Generate the file")) + "</button>" +
      '<button type="button" data-blank="' + id + '">' + esc(t("Write my own")) + "</button></div></div>";
  }
  var notSent = !current || current === "prepared";
  return head +
    '<textarea class="say doc" data-doc="' + id + '" rows="14" maxlength="60000" aria-label="' +
    esc(t("Application file")) + '">' + esc(text) + "</textarea>" +
    '<div class="actions">' +
    '<button type="button" class="primary" data-save="' + id + '">' + esc(t("Save")) + "</button>" +
    '<button type="button" data-copy="' + id + '">' + esc(t("Copy")) + "</button>" +
    '<button type="button" data-print="' + id + '">' + esc(t("Print or save as PDF")) + "</button>" +
    (info.can_generate ? '<button type="button" data-gen="' + id + '">' + esc(t("Regenerate")) + "</button>" : "") +
    (notSent ? '<button type="button" data-status="sent" data-id="' + id + '">' + esc(t("Mark as sent")) + "</button>" : "") +
    "</div></div>";
}

// Just enough Markdown for the printed file: headings, lists, bold, italics,
// paragraphs. Everything is escaped first, so the text cannot inject markup.
function markdownHTML(text) {
  var out = [], list = null, para = [];
  function inline(s) {
    return esc(s).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
                 .replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
  }
  function flushPara() { if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; } }
  function flushList() { if (list) { out.push("<" + list.tag + ">" + list.items.join("") + "</" + list.tag + ">"); list = null; } }
  String(text).split(/\r?\n/).forEach(function (line) {
    var h = /^(#{1,4})\s+(.*)$/.exec(line);
    var ul = /^\s*[-*]\s+(.*)$/.exec(line);
    var ol = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (h) { flushPara(); flushList(); out.push("<h" + (h[1].length + 1) + ">" + inline(h[2]) + "</h" + (h[1].length + 1) + ">"); }
    else if (ul || ol) {
      flushPara();
      var tag = ul ? "ul" : "ol";
      if (!list || list.tag !== tag) { flushList(); list = { tag: tag, items: [] }; }
      list.items.push("<li>" + inline((ul || ol)[1]) + "</li>");
    }
    else if (!line.trim()) { flushPara(); flushList(); }
    else { flushList(); para.push(line); }
  });
  flushPara(); flushList();
  return out.join("\n");
}

function loadApplication(id) {
  return fetch(API + "/jobs/" + encodeURIComponent(id) + "/application")
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then(function (d) {
      appInfo[id] = d;
      var a = d.application;
      if (a && a.follow_up_at) followUps[id] = a.follow_up_at; else delete followUps[id];
      if (byId[id] && "application" in d) byId[id].status = a ? a.status : null;
      return d;
    })
    .catch(function () { return null; });
}

// The JSON of an answer, error or not; the server's words when it refuses.
function answer(r) {
  return r.json().catch(function () { return {}; }).then(function (body) {
    if (!r.ok) throw new Error(body.error || ("HTTP " + r.status));
    return body;
  });
}

function moveApplication(id, status) {
  var job = byId[id];
  if (!job) return;
  var info = appInfo[id];
  var current = info && info.application ? info.application.status : job.status;
  if (current === status) return;
  var force = isBackward(current, status);
  if (force && !window.confirm(t("Move this application back to “{status}”? It is a correction: the history keeps both.",
                                 { status: STATUS_WORDS[status] }))) return;
  send(id, function (j) { j.status = status; },
    function () {
      return post("/jobs/" + encodeURIComponent(id) + "/status",
                  { status: status, force: force });
    },
    STATUS_WORDS[status],
    function () { loadApplication(id).then(paint); });
}

function setFollowUp(id, day) {
  post("/jobs/" + encodeURIComponent(id) + "/follow-up", { date: day || null })
    .then(answer)
    .then(function (body) {
      if (body.follow_up_at) followUps[id] = body.follow_up_at; else delete followUps[id];
      if (appInfo[id] && appInfo[id].application) appInfo[id].application.follow_up_at = body.follow_up_at;
    })
    .catch(function (e) { flash(t("The reminder date was not saved ({error}).", { error: e.message })); })
    .then(paint);
}

function generateDossier(id) {
  var info = appInfo[id];
  if (info && info.dossier && !window.confirm(t("Replace the current file with a new one?"))) return;
  dossierBusy[id] = true;
  paint();
  fetch(API + "/jobs/" + encodeURIComponent(id) + "/dossier", { method: "POST" })
    .then(answer)
    .then(function (d) {
      appInfo[id] = d;
      delete dossierDrafts[id];
      if (byId[id] && d.application) byId[id].status = d.application.status;
    })
    .catch(function (e) { flash(t("No file: {error}", { error: e.message })); })
    .then(function () { delete dossierBusy[id]; paint(); });
}

function saveDossier(id) {
  var text = dossierDrafts[id];
  if (text == null) { flash(t("Nothing changed in the file.")); return; }
  fetch(API + "/jobs/" + encodeURIComponent(id) + "/dossier", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: text })
  })
    .then(answer)
    .then(function (d) {
      appInfo[id] = d;
      delete dossierDrafts[id];
      if (byId[id] && d.application) byId[id].status = d.application.status;
      flash(t("File saved."));
    })
    .catch(function (e) {
      flash(t("The file was not saved ({error}). Your text is still in the field.", { error: e.message }));
    })
    .then(paint);
}

function currentDossier(id) {
  return dossierDrafts[id] != null ? dossierDrafts[id] : (appInfo[id] && appInfo[id].dossier) || "";
}

function copyDossier(id) {
  if (!navigator.clipboard) { flash(t("Copying is not available here: select the text instead.")); return; }
  navigator.clipboard.writeText(currentDossier(id))
    .then(function () { flash(t("File copied.")); },
          function () { flash(t("Copying is not available here: select the text instead.")); });
}

// The browser's print dialog saves as PDF too: no dependency on the server.
function printDossier(id) {
  var job = byId[id];
  var win = window.open("", "_blank");
  if (!win) { flash(t("The print window was blocked by the browser.")); return; }
  win.document.write('<!doctype html><html lang="' + esc(window.I18N.locale()) + '"><head><meta charset="utf-8"><title>' +
    esc((job && job.company ? job.company + " — " : "") + (job && job.title || "")) +
    "</title><style>body{font:15px/1.6 Georgia,serif;max-width:42em;margin:2em auto;padding:0 1em;color:#111}" +
    "h2,h3,h4,h5{font-family:system-ui,sans-serif;line-height:1.3}@media print{body{margin:0}}</style></head><body>" +
    markdownHTML(currentDossier(id)) + "</body></html>");
  win.document.close();
  win.focus();
  win.print();
}

function paintCounts() {
  var up = 0, down = 0, sent = 0, pending = 0;
  jobs.forEach(function (j) {
    if (waiting(j)) pending++;
    var st = stateOf(j);
    if (st === "sent") sent++;
    else if (st === "up") up++;
    else if (st === "down") down++;
  });
  el.counts.innerHTML = t("{count} open", { count: "<b>" + nf(jobs.length) + "</b>" }) + " · " +
    '<span class="y">' + esc(t("{count} yes", { count: nf(up) })) + "</span> · " +
    '<span class="a">' + esc(t("{count} applied", { count: nf(sent) })) + "</span> · " +
    '<span class="n">' + esc(t("{count} no", { count: nf(down) })) + "</span>" +
    // Silent by default: the count only shows when there is something to
    // see, so that a "0 email" does not wear the line when all is handled.
    (pending ? ' · <span class="q">' +
               esc(tn(pending, "{count} email to confirm", "{count} emails to confirm", { count: nf(pending) })) +
               "</span>" : "");
}

// Whether the reader narrowed the list: the search, the lane, the region or
// the minimum score. The state row is not a filter in this sense: "To judge"
// is where the page starts, and an empty one means all is judged.
function filtered() {
  return !!state.q || state.lane !== "all" || state.region !== "all" || state.min > 0;
}

// An empty list says why, and never blames filters nobody set.
function emptyMessage() {
  if (!jobs.length) return t("No offers yet: the next collection will bring the first ones.");
  if (filtered()) return t("Nothing with these filters.");
  if (state.mode === "etabli") return t("Nothing in the workbench: switch to Sorting and say yes to something.");
  if (state.filter === "todo") return t("All judged: new offers arrive with the next collection.");
  if (state.filter === "gaps") return t("No gap left: your ratings and the score agree.");
  return t("No offer in this state yet.");
}

// The workbench reads as the pipeline: a heading each time the stage changes.
function withStages(rows) {
  var out = [], last = null;
  rows.forEach(function (job) {
    var stage = stageOf(job);
    if (stage !== last) {
      out.push('<h3 class="stage">' + esc(STAGES[stage]) + "</h3>");
      last = stage;
    }
    out.push(rowHTML(job));
  });
  return out.join("");
}

function paint() {
  paintCounts();
  paintNotices();
  paintFiltersToggle();
  syncUrl();
  paintViews();

  var rows = sortRows(select());
  var shown = rows.slice(0, state.limit);

  var setup = document.getElementById("setup-card");
  if (setup) setup.hidden = prefsSaved;

  if (!rows.length) {
    el.rows.innerHTML = '<p class="empty">' + esc(emptyMessage()) + "</p>" +
      (filtered() ? '<button type="button" class="more" data-reset>' + esc(t("Clear the filters")) + "</button>" : "");
  } else {
    el.rows.innerHTML = state.mode === "etabli" ? withStages(shown) : shown.map(rowHTML).join("");
  }

  el.tally.innerHTML = esc(tn(rows.length, "{count} ad", "{count} ads", { count: "\u0000" }))
      .replace("\u0000", '<span class="n">' + nf(rows.length) + "</span>") +
    (shown.length < rows.length ? " — " + esc(t("{count} shown", { count: nf(shown.length) })) : "");
  el.hint.innerHTML = rows.length
    ? "<kbd>J</kbd> <kbd>K</kbd> " + esc(t("move")) + " · <kbd>1</kbd>…<kbd>5</kbd> " + esc(t("rate")) + " · " +
      "<kbd>P</kbd> " + esc(t("applied")) + " · <kbd>O</kbd> " + esc(t("open the ad")) + " · " +
      "<kbd>U</kbd> " + esc(t("undo")) + " · <kbd>?</kbd> " + esc(t("all keys"))
    : "";

  var swipeHelp = document.getElementById("swipe-help");
  if (swipeHelp) swipeHelp.hidden = !rows.length || state.mode === "etabli";

  if (rows.length > shown.length) {
    el.more.hidden = false;
    el.more.textContent = t("Show {n} more", { n: Math.min(PAGE, rows.length - shown.length) });
  } else {
    el.more.hidden = true;
  }

  var job = state.sel ? byId[state.sel] : null;
  if (!job) {
    el.panel.innerHTML = '<p class="empty">' + esc(t("Pick an ad to see the details of its score.")) + "</p>";
  } else {
    // --lane only lives on the rows, and the panel is their sibling, not
    // their descendant: without setting it here, the axes bar, the outline
    // of a chosen reason and the open button inherit a transparent
    // background and vanish into the page.
    el.panel.style.setProperty("--lane", lane(job));
    el.panel.innerHTML = panelHTML(job, details[job.id]);
  }
  // The panel scrolls on its own on a wide screen: a new offer starts at its
  // top, a refresh of the same one (details loaded, a rating) keeps the place.
  var shown = job ? job.id : null;
  if (shown !== panelShown) {
    panelShown = shown;
    if (el.panel.parentElement) el.panel.parentElement.scrollTop = 0;
  }
}
var panelShown = null;

// The sheet: on a narrow screen the panel covers the list while an offer is
// open, and the page behind it stops scrolling. Closing gives the focus back
// to the row, so that the reader finds their place in a list of sixty.
function openSheet() {
  if (!SHEET.matches || document.body.classList.contains("sheet-open")) return;
  document.body.classList.add("sheet-open");
  var close = el.panel.querySelector("[data-close]");
  if (close) close.focus();
}

function closeSheet() {
  if (!document.body.classList.contains("sheet-open")) return;
  document.body.classList.remove("sheet-open");
  var id = state.sel;
  if (!id) return;
  var row = el.rows.querySelector('[data-row="' + id + '"] .pick');
  if (row) row.focus();
}

function pick(id, fromList) {
  state.sel = id;
  paint();
  if (fromList) openSheet();
  Promise.all([loadDetail(id), loadApplication(id)]).then(function () {
    if (state.sel !== id) return;
    // The repaint replaces the panel, close button included: keep the
    // focus inside the sheet rather than dropping it on the page behind.
    var inSheet = document.body.classList.contains("sheet-open") &&
                  el.panel.contains(document.activeElement);
    paint();
    var close = inSheet && el.panel.querySelector("[data-close]");
    if (close) close.focus();
    if (whyFocus === id) {
      whyFocus = null;
      // The receipt when this reader has one, else the five axes.
      var receipt = el.panel.querySelector(".receipt") || el.panel.querySelector(".axes");
      if (receipt) {
        receipt.classList.add("focus");
        receipt.scrollIntoView({ block: "start", behavior: "smooth" });
      }
    }
  });
}

// The strip above the list: a reminder or an interview opens its offer, a
// gap opens its offer at "Why this score?", "See all" filters the gaps.
var noticesBox = document.getElementById("notices");
if (noticesBox) noticesBox.addEventListener("click", function (e) {
  var b = e.target.closest("button");
  if (!b) return;
  if (b.hasAttribute("data-notice")) {
    var nid = b.getAttribute("data-notice");
    if (!select().some(function (j) { return j.id === nid; })) { kept[nid] = true; }
    pick(nid, true);
  } else if (b.hasAttribute("data-gap")) {
    whyFocus = b.getAttribute("data-gap");
    kept[whyFocus] = true;
    pick(whyFocus, true);
  } else if (b.hasAttribute("data-gaps-on") || b.hasAttribute("data-gaps-off")) {
    state.filter = b.hasAttribute("data-gaps-on") ? "gaps" : "todo";
    state.limit = PAGE;
    kept = {};
    paintControls();
    paint();
  }
});

/* ---------- events ---------- */

el.rows.addEventListener("click", function (e) {
  if (e.target.closest("[data-reset]")) { resetFilters(); return; }
  var target = e.target.closest("button[data-rate],button[data-post-btn]," +
                                "button[data-pick]");
  if (!target) return;
  if (target.hasAttribute("data-rate")) {
    setRating(target.getAttribute("data-rate"), Number(target.getAttribute("data-n")));
  } else if (target.hasAttribute("data-post-btn")) {
    toggleApplied(target.getAttribute("data-post-btn"));
  } else {
    pick(target.getAttribute("data-pick"), true);
  }
});

el.panel.addEventListener("click", function (e) {
  if (e.target.closest("button[data-close]")) { closeSheet(); return; }
  var b = e.target.closest("button");
  if (!b) return;
  if (b.hasAttribute("data-why")) toggleReason(b.getAttribute("data-id"), b.getAttribute("data-why"));
  else if (b.hasAttribute("data-status")) moveApplication(b.getAttribute("data-id"), b.getAttribute("data-status"));
  else if (b.hasAttribute("data-gen")) generateDossier(b.getAttribute("data-gen"));
  else if (b.hasAttribute("data-blank")) { dossierDrafts[b.getAttribute("data-blank")] = ""; paint(); }
  else if (b.hasAttribute("data-save")) saveDossier(b.getAttribute("data-save"));
  else if (b.hasAttribute("data-copy")) copyDossier(b.getAttribute("data-copy"));
  else if (b.hasAttribute("data-print")) printDossier(b.getAttribute("data-print"));
  else if (b.hasAttribute("data-followed")) followedUp(b.getAttribute("data-followed"));
  else if (b.hasAttribute("data-iv-save")) saveInterview(b.getAttribute("data-iv-save"), false);
  else if (b.hasAttribute("data-iv-clear")) saveInterview(b.getAttribute("data-iv-clear"), true);
});

el.panel.addEventListener("input", function (e) {
  var ivAt = e.target.closest("input[data-iv-at]"), ivPlace = e.target.closest("input[data-iv-place]");
  if (ivAt || ivPlace) {
    var ivId = (ivAt || ivPlace).getAttribute(ivAt ? "data-iv-at" : "data-iv-place");
    interviewDrafts[ivId] = interviewDrafts[ivId] || {};
    interviewDrafts[ivId][ivAt ? "at" : "place"] = e.target.value;
    return;
  }
  var doc = e.target.closest("textarea[data-doc]");
  if (doc) { dossierDrafts[doc.getAttribute("data-doc")] = doc.value; return; }
  var target = e.target.closest("textarea[data-say]");
  if (!target) return;
  drafts[target.getAttribute("data-say")] = target.value;
});

el.panel.addEventListener("change", function (e) {
  var target = e.target.closest("input[data-follow]");
  if (target) setFollowUp(target.getAttribute("data-follow"), target.value);
});

// `focusout` and not `blur`: blur does not bubble, and the panel is redrawn
// on every write — a listener set on the field itself would vanish with it.
// On focusout and not on keystroke: one request per character would swamp
// the database for a text not finished yet.
el.panel.addEventListener("focusout", function (e) {
  var target = e.target.closest("textarea[data-say]");
  if (!target) return;
  setComment(target.getAttribute("data-say"), target.value);
});

el.more.addEventListener("click", function () { state.limit += PAGE; paint(); });

function segBind(id, key) {
  var group = document.getElementById(id);
  group.addEventListener("click", function (e) {
    var btn = e.target.closest("button");
    if (!btn) return;
    state[key] = btn.getAttribute("data-v");
    state.limit = PAGE;
    kept = {};
    Array.prototype.forEach.call(group.querySelectorAll("button"), function (b) {
      b.setAttribute("aria-pressed", String(b === btn));
    });
    paint();
  });
}

segBind("f-state", "filter");
segBind("f-lane", "lane");

function bind(id, key, cast) {
  var node = document.getElementById(id);
  node.addEventListener("input", function () {
    state[key] = cast ? cast(node.value) : node.value;
    state.limit = PAGE;
    kept = {};
    paint();
  });
}

bind("f-q", "q");

/* The search also reads the summary and the technologies, which stay on the
   server (they would triple the list). The rows filter at once on title,
   company and place; the server's answer, a list of ids, joins them a
   moment later. One request per pause in the typing, and an answer that
   comes back for an older query is dropped. */
var textHits = { q: "", ids: {} };
var searchTimer = null;
function searchText() {
  var q = state.q.trim().toLowerCase();
  window.clearTimeout(searchTimer);
  if (q.length < 2 || textHits.q === q) return;
  searchTimer = window.setTimeout(function () {
    fetch(API + "/search?q=" + encodeURIComponent(q), { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body || state.q.trim().toLowerCase() !== q) return;
        var ids = {};
        body.ids.forEach(function (id) { ids[id] = true; });
        textHits = { q: q, ids: ids };
        paint();
      })
      .catch(function () { /* the local half of the search still answers */ });
  }, 250);
}
document.getElementById("f-q").addEventListener("input", searchText);
bind("f-sort", "sort");
bind("f-region", "region");
bind("f-min", "min", Number);

// Phones fold the secondary filters; the button says how many are set, so a
// filter hidden in the fold never narrows the list without a trace.
var filtersToggle = document.getElementById("filters-toggle");
function paintFiltersToggle() {
  if (!filtersToggle) return;
  var n = (state.lane !== "all") + (state.region !== "all") + (state.min > 0) + (state.sort !== "score");
  filtersToggle.textContent = n ? t("Filters · {n}", { n: n }) : t("Filters");
}
if (filtersToggle) filtersToggle.addEventListener("click", function () {
  var bar = filtersToggle.closest(".bar");
  var open = filtersToggle.getAttribute("aria-expanded") !== "true";
  filtersToggle.setAttribute("aria-expanded", String(open));
  if (bar) bar.classList.toggle("open", open);
});

// "Clear the filters", offered by an empty list that filters emptied.
function resetFilters() {
  state.q = ""; state.lane = "all"; state.region = "all"; state.min = 0;
  state.limit = PAGE;
  kept = {};
  paintControls();
  paint();
}

/* ---------- the list in the address ----------

   The filters and the sort live in the query string, so that a reload or a
   link sent to oneself reopens the same list: ?f=up&lane=contractor&sort=fresh.
   Only what differs from the defaults is written, and `job` (the link from
   Telegram) is left alone. */

var URL_KEYS = [["filter", "f", "todo"], ["lane", "lane", "all"], ["region", "region", "all"],
                ["sort", "sort", "score"], ["min", "min", 0], ["q", "q", ""], ["mode", "mode", "tri"]];
var FILTERS = ["todo", "up", "meh", "down", "sent", "all", "gaps"];
var LANES = ["all", "permanent", "contractor"];
var SORTS = ["score", "fresh", "tjm", "salary"];

// Reads a query string into `state`. A value the page does not offer falls
// back to the default rather than emptying the list for no visible reason.
function applyQuery(search) {
  var params = new URLSearchParams(search || "");
  URL_KEYS.forEach(function (k) {
    var v = params.get(k[1]);
    state[k[0]] = v == null ? k[2] : (k[0] === "min" ? (Number(v) || 0) : v);
  });
  if (FILTERS.indexOf(state.filter) < 0) state.filter = "todo";
  if (LANES.indexOf(state.lane) < 0) state.lane = "all";
  if (SORTS.indexOf(state.sort) < 0) state.sort = "score";
  if (state.mode !== "etabli") state.mode = "tri";
  if ([0, 55, 65, 70].indexOf(state.min) < 0) state.min = 0;
  state.limit = PAGE;
}

// The list's own query string, in a fixed order: the key of a saved view.
function stateQuery() {
  var params = new URLSearchParams();
  URL_KEYS.forEach(function (k) {
    var v = state[k[0]];
    if (k[0] === "q") v = String(v || "").trim();
    if (v !== k[2] && v !== "") params.set(k[1], String(v));
  });
  return params.toString();
}

function syncUrl() {
  if (!window.history || !window.history.replaceState) return;
  try {
    var url = new URL(window.location.href);
    URL_KEYS.forEach(function (k) { url.searchParams.delete(k[1]); });
    new URLSearchParams(stateQuery()).forEach(function (v, key) { url.searchParams.set(key, v); });
    if (url.href !== window.location.href) window.history.replaceState(null, "", url);
  } catch (e) { /* an address the browser will not rewrite: the list still works */ }
}

// The controls follow `state`, after a link or a view rewrote it.
function paintControls() {
  [["f-state", "filter"], ["f-lane", "lane"]].forEach(function (pair) {
    Array.prototype.forEach.call(document.querySelectorAll("#" + pair[0] + " button"), function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-v") === state[pair[1]]));
    });
  });
  document.getElementById("f-q").value = state.q;
  document.getElementById("f-region").value = state.region;
  document.getElementById("f-sort").value = state.sort;
  document.getElementById("f-min").value = String(state.min);
}

/* ---------- saved views ----------

   A name on a query string, kept per account by the server so that a view
   saved on the laptop is there on the phone. The menu applies one; the
   button saves the current list, or deletes it when it already is a view. */

var views = [];
var viewSelect = document.getElementById("f-view");
var viewButton = document.getElementById("view-save");

function currentView() {
  var q = stateQuery();
  for (var i = 0; i < views.length; i++) if (views[i].query === q) return i;
  return -1;
}

function paintViews() {
  if (!viewSelect || !viewButton) return;
  var at = currentView();
  viewSelect.innerHTML = '<option value="">' + esc(views.length ? t("Choose a view") : t("No saved view")) + "</option>" +
    views.map(function (v, i) {
      return '<option value="' + i + '">' + esc(v.name) + "</option>";
    }).join("");
  viewSelect.value = at < 0 ? "" : String(at);
  viewSelect.disabled = !views.length;
  viewButton.textContent = at < 0 ? t("Save this view") : t("Delete this view");
}

function storeViews(next) {
  return fetch(API + "/views", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ views: next })
  }).then(answer).then(function (body) { views = body.views; paintViews(); })
    .catch(function (err) { flash(err.message); });
}

function loadViews() {
  return fetch(API + "/views", { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : { views: [] }; })
    .then(function (body) { views = body.views || []; paintViews(); })
    .catch(function () { views = []; });
}

if (viewSelect && viewButton) {
  viewSelect.addEventListener("change", function () {
    var v = views[Number(viewSelect.value)];
    if (!viewSelect.value || !v) return;
    applyQuery(v.query);
    kept = {};
    paintControls();
    searchText();
    paintMode();
    paint();
  });
  viewButton.addEventListener("click", function () {
    var at = currentView();
    if (at >= 0) {
      if (!window.confirm(t("Delete the view “{name}”?", { name: views[at].name }))) return;
      storeViews(views.filter(function (_, i) { return i !== at; }));
      return;
    }
    if (views.length >= 12) { flash(t("12 saved views at most: delete one first.")); return; }
    var name = (window.prompt(t("Name of this view"), "") || "").trim().slice(0, 40);
    if (!name) return;
    storeViews(views.concat([{ name: name, query: stateQuery() }]));
  });
}

/* ---------- the funnel (workbench only) ----------

   Read once per visit to the workbench: it moves with the week, not with
   each click. The sent applications per week are the chart (one measure,
   one axis, the goal as a reference line); the five stages, whose sizes
   differ tenfold, are a table. */

var funnelData = null;
var STAGE_WORDS = [["proposed", t("Proposed")], ["rated", t("Rated")], ["sent", t("Sent")],
                   ["interview", t("Interviews")], ["offer", t("stage|Offers")]];

function loadFunnel() {
  return fetch(API + "/funnel").then(function (r) {
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }).then(function (d) { funnelData = d && d.available === false ? null : d; paintFunnel(); })
    .catch(function () { funnelData = null; paintFunnel(); });
}

function weekLabel(monday) { return shortDate(monday); }

function funnelChart(weeks, goal) {
  var W = 560, H = 170, left = 28, right = 12, top = 18, bottom = 26;
  var max = Math.max(goal || 0, 1);
  weeks.forEach(function (w) { max = Math.max(max, w.sent); });
  var step = max <= 5 ? 1 : max <= 10 ? 2 : 5;
  max = Math.ceil(max / step) * step;
  var plotW = W - left - right, plotH = H - top - bottom;
  var band = plotW / weeks.length, bar = Math.min(28, band * 0.5);
  var y = function (v) { return top + plotH - (v / max) * plotH; };
  var grid = [];
  for (var v = 0; v <= max; v += step) {
    grid.push('<line x1="' + left + '" x2="' + (W - right) + '" y1="' + y(v) + '" y2="' + y(v) + '" class="grid"/>' +
      '<text x="' + (left - 6) + '" y="' + (y(v) + 4) + '" class="tick" text-anchor="end">' + v + "</text>");
  }
  var bars = weeks.map(function (w, i) {
    var x = left + band * i + (band - bar) / 2, h = Math.max(0, y(0) - y(w.sent));
    var last = i === weeks.length - 1;
    var path = h > 0
      ? '<path class="bar' + (last ? " now" : "") + '" d="M' + x + " " + y(0) + "V" + (y(w.sent) + Math.min(4, h)) +
        "q0 -4 4 -4h" + (bar - 8) + "q4 0 4 4V" + y(0) + 'Z"/>'
      : "";
    return '<g class="col"><rect class="hit" x="' + (left + band * i) + '" y="' + top + '" width="' + band + '" height="' + plotH + '"/>' +
      path + "<title>" + esc(t("Week of {date}: {n} sent", { date: weekLabel(w.week), n: w.sent })) + "</title>" +
      '<text x="' + (x + bar / 2) + '" y="' + (H - 8) + '" class="tick" text-anchor="middle">' + esc(weekLabel(w.week)) + "</text>" +
      (last && w.sent ? '<text x="' + (x + bar / 2) + '" y="' + (y(w.sent) - 6) + '" class="val" text-anchor="middle">' + w.sent + "</text>" : "") +
      "</g>";
  }).join("");
  var goalLine = goal ? '<line class="goal" x1="' + left + '" x2="' + (W - right) + '" y1="' + y(goal) + '" y2="' + y(goal) + '"/>' +
    '<text class="goal-label" x="' + (W - right) + '" y="' + (y(goal) - 5) + '" text-anchor="end">' + esc(t("goal {n}", { n: goal })) + "</text>" : "";
  return '<svg class="funnel-chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' +
    esc(t("Applications sent per week, last {n} weeks", { n: weeks.length })) + '">' +
    grid.join("") + bars + goalLine + "</svg>";
}

function paintFunnel() {
  var box = document.getElementById("funnel");
  if (!box) return;
  box.hidden = state.mode !== "etabli" || !funnelData;
  if (box.hidden) return;
  var d = funnelData, weeks = d.weeks;
  var head = d.goal
    ? t("This week: {sent} of {goal} applications.", { sent: d.this_week, goal: d.goal })
    : t("This week: {sent} applications sent. Set a weekly goal under My expectations.", { sent: d.this_week });
  var table = '<table class="funnel-table"><thead><tr><th scope="col">' + esc(t("Week of")) + "</th>" +
    STAGE_WORDS.map(function (s) { return '<th scope="col">' + esc(s[1]) + "</th>"; }).join("") +
    "</tr></thead><tbody>" + weeks.slice().reverse().map(function (w) {
      return '<tr><th scope="row">' + esc(weekLabel(w.week)) + "</th>" +
        STAGE_WORDS.map(function (s) { return "<td>" + nf(w[s[0]]) + "</td>"; }).join("") + "</tr>";
    }).join("") + "</tbody></table>";
  var words = {};
  CHANNELS.forEach(function (c) { words[c[0]] = c[1]; });
  var channels = d.channels.length
    ? '<table class="funnel-table"><thead><tr><th scope="col">' + esc(t("Channel")) + '</th><th scope="col">' + esc(t("Sent")) +
      '</th><th scope="col">' + esc(t("Interviews")) + '</th><th scope="col">' + esc(t("Rate")) + "</th></tr></thead><tbody>" +
      d.channels.map(function (c) {
        return '<tr><th scope="row">' + esc(words[c.channel] || c.channel) + "</th><td>" + nf(c.sent) + "</td><td>" + nf(c.interview) +
          "</td><td>" + (c.interview_rate == null ? '<span class="muted">' + esc(t("too few")) + "</span>"
                                                  : nf(Math.round(c.interview_rate * 100)) + " %") + "</td></tr>";
      }).join("") + "</tbody></table>"
    : '<p class="hint">' + esc(t("No application sent in the last {n} weeks.", { n: d.cohort_weeks })) + "</p>";
  document.getElementById("funnel-body").innerHTML =
    '<p class="funnel-head">' + esc(head) + "</p>" +
    '<div class="funnel-grid"><div><h3>' + esc(t("Applications sent per week")) + "</h3>" + funnelChart(weeks, d.goal) + "</div>" +
    "<div><h3>" + esc(t("Interview within {days} days, by channel", { days: d.interview_within_days })) + "</h3>" + channels + "</div></div>" +
    "<details><summary>" + esc(t("Every stage, week by week")) + "</summary>" + table + "</details>";
}

function paintMode() {
  document.querySelectorAll(".modes button").forEach(function (button) {
    button.setAttribute("aria-pressed", String(button.getAttribute("data-mode") === state.mode));
  });
  var title = document.getElementById("page-title");
  if (title) title.textContent = state.mode === "etabli" ? t("My workbench") : t("Offers");
  document.title = (state.mode === "etabli" ? t("My workbench") : t("Offers")) + " — " + t("My board");
  if (window.JobboardShell) window.JobboardShell.setMode(state.mode);
  if (state.mode === "etabli" && !funnelData) loadFunnel(); else paintFunnel();
}

document.querySelectorAll(".modes button").forEach(function (btn) {
  btn.addEventListener("click", function () {
    state.mode = btn.getAttribute("data-mode");
    state.limit = PAGE;
    kept = {};
    paintMode();
    paint();
  });
});

applyQuery(window.location.search);
paintControls();
searchText();
paintMode();

document.addEventListener("keydown", function (e) {
  if (document.body.classList.contains("menu-open")) return;
  if (keysDialog && keysDialog.open) return;
  var tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "select" || tag === "textarea") return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  var k = e.key.toLowerCase();
  if (k === "escape" && document.body.classList.contains("sheet-open")) {
    e.preventDefault(); closeSheet(); return;
  }
  if (e.key === "?") { e.preventDefault(); openKeys(); return; }
  if (k === "u") { e.preventDefault(); undoRating(); return; }
  if (["j", "k", "p", "o", "1", "2", "3", "4", "5"].indexOf(k) < 0) return;

  var rows = sortRows(select()).slice(0, state.limit);
  if (!rows.length) return;

  var at = -1;
  for (var i = 0; i < rows.length; i++) {
    if (rows[i].id === state.sel) { at = i; break; }
  }

  e.preventDefault();

  if (k === "j" || k === "k") {
    at = at < 0 ? 0 : at + (k === "j" ? 1 : -1);
    at = Math.max(0, Math.min(rows.length - 1, at));
    pick(rows[at].id);
    var node = el.rows.querySelector('[data-row="' + rows[at].id + '"]');
    if (node) node.scrollIntoView({ block: "nearest" });
    return;
  }

  if (at < 0) return;
  if (k === "o") {
    var href = safeHref(rows[at].url);
    if (href !== "#") window.open(rows[at].url, "_blank", "noopener");
    return;
  }
  if (k === "p") toggleApplied(rows[at].id);
  else setRating(rows[at].id, Number(k));
});

/* ---------- swipe to rate (UX phase 4) ----------

   On a touch screen, a row slides sideways: to the right says yes (4, or 5
   when pushed past half the row), to the left says no (2, or 1). The scale
   stays the same as the buttons', so a swipe and a tap are the same label.
   Vertical moves stay the browser's: the row declares `touch-action:
   pan-y`, and a gesture is only taken once it is clearly horizontal. */
var swipe = null;
var swallowClick = false;

function swipeRating(dx, width) {
  var far = Math.abs(dx) >= width * 0.5;
  return dx > 0 ? (far ? 5 : 4) : (far ? 1 : 2);
}

function swipeReset() {
  if (!swipe) return;
  swipe.row.classList.remove("swiping");
  swipe.row.style.transform = "";
  if (swipe.hint && swipe.hint.parentNode) swipe.hint.parentNode.removeChild(swipe.hint);
  swipe = null;
}

if (el.rows) {
  el.rows.addEventListener("pointerdown", function (e) {
    if (e.pointerType !== "touch" || !e.isPrimary || swipe) return;
    var target = e.target;
    if (!target.closest || target.closest(".rate, .post, a, input, textarea, select")) return;
    var row = target.closest("[data-row]");
    if (!row || state.mode === "etabli") return;
    var id = row.getAttribute("data-row");
    if (!byId[id] || busy[id]) return;
    swipe = { id: id, row: row, x: e.clientX, y: e.clientY, dx: 0, on: false,
              width: row.offsetWidth || 320, hint: null };
  });

  el.rows.addEventListener("pointermove", function (e) {
    if (!swipe || e.pointerType !== "touch") return;
    var dx = e.clientX - swipe.x, dy = e.clientY - swipe.y;
    if (!swipe.on) {
      if (Math.abs(dy) > 12 && Math.abs(dy) >= Math.abs(dx)) { swipeReset(); return; }
      if (Math.abs(dx) < 12 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
      swipe.on = true;
      swipe.row.classList.add("swiping");
      var hint = document.createElement("div");
      hint.className = "swipe-hint";
      hint.setAttribute("aria-hidden", "true");
      hint.style.top = swipe.row.offsetTop + "px";
      hint.style.height = swipe.row.offsetHeight + "px";
      el.rows.insertBefore(hint, swipe.row);
      swipe.hint = hint;
    }
    swipe.dx = dx;
    swipe.row.style.transform = "translateX(" + Math.round(dx) + "px)";
    var n = swipeRating(dx, swipe.width);
    var armed = Math.abs(dx) >= Math.max(72, swipe.width * 0.25);
    swipe.hint.setAttribute("data-dir", dx > 0 ? "up" : "down");
    swipe.hint.setAttribute("data-armed", armed ? "1" : "0");
    swipe.hint.textContent = n + " · " + (dx > 0 ? t("verdict|Yes") : t("verdict|No"));
  });

  var swipeEnd = function (e) {
    if (!swipe || e.pointerType !== "touch") return;
    var s = swipe;
    swipeReset();
    if (!s.on) return;
    // The click that follows a drag would open the offer.
    swallowClick = true;
    window.setTimeout(function () { swallowClick = false; }, 400);
    if (e.type === "pointercancel" || Math.abs(s.dx) < Math.max(72, s.width * 0.25)) return;
    var n = swipeRating(s.dx, s.width);
    var job = byId[s.id];
    if (!job) return;
    if (job.rating === n) { flash(t("Already rated {n}.", { n: n })); return; }
    setRating(s.id, n);
    flashUndo(t("Rated {n}: {title}", { n: n, title: job.title || t("Untitled") }));
  };
  el.rows.addEventListener("pointerup", swipeEnd);
  el.rows.addEventListener("pointercancel", swipeEnd);
  el.rows.addEventListener("click", function (e) {
    if (!swallowClick) return;
    swallowClick = false;
    e.preventDefault();
    e.stopPropagation();
  }, true);
}

// No U key on a phone: the confirmation carries its own undo.
function flashUndo(message) {
  flash(message);
  var undo = document.createElement("button");
  undo.type = "button";
  undo.className = "flash-undo";
  undo.textContent = t("Undo");
  undo.addEventListener("click", function () {
    el.flash.hidden = true;
    undoRating();
  });
  el.flash.appendChild(document.createTextNode(" "));
  el.flash.appendChild(undo);
}

// "?": every key in one dialog, rather than a hint line that cannot hold
// them all.
var keysDialog = document.getElementById("keys-dialog");
function openKeys() {
  if (keysDialog && typeof keysDialog.showModal === "function" && !keysDialog.open) keysDialog.showModal();
}
if (keysDialog && typeof keysDialog.showModal === "function") {
  keysDialog.querySelector("[data-close]").addEventListener("click", function () { keysDialog.close(); });
}

/* The stock moves while we look elsewhere: the bot collects every six hours.
   Back on the tab, read again. */
document.addEventListener("visibilitychange", function () {
  if (!document.hidden) load();
});

/* `visibilitychange` is not enough for a chip that asks a question. A board
   left open on a second screen is never hidden: one answers from the phone,
   the question is settled, and the page would keep showing the chip of a
   closed conversation — one then goes back to Telegram to find nothing.
   Focus coming back covers that case, the periodic refresh covers the
   screen nobody touches at all. */
window.addEventListener("focus", function () {
  if (!document.hidden) load();
});

var REFRESH = 5 * 60 * 1000;

/* Modest and above all guarded: reading again repaints, and repainting
   under the fingers of someone reading a panel or writing a sentence would
   take their work away. So it holds back as soon as something is going on —
   hidden tab, open panel, write in flight — and waits for the next round, or
   for focus, which is asked for. */
setInterval(function () {
  if (document.hidden || state.sel) return;
  for (var id in busy) if (busy[id]) return;
  load();
}, REFRESH);

/* A link from Telegram lands on one offer: /board?job=<id>. It is opened
   once, under "All" so that a verdict already given does not hide it. */
function openFromLink() {
  var id = new URLSearchParams(window.location.search || "").get("job");
  if (!id) return;
  if (!byId[id]) { flash(t("This offer is no longer on your board.")); return; }
  state.filter = "all";
  Array.prototype.forEach.call(document.querySelectorAll("#f-state button"), function (b) {
    b.setAttribute("aria-pressed", String(b.getAttribute("data-v") === "all"));
  });
  pick(id, true);
  var node = el.rows.querySelector('[data-row="' + id + '"]');
  if (node) node.scrollIntoView({ block: "center" });
}

/* ---------- adding an offer by hand ----------

   Two steps: reading the address only drafts (nothing is saved, nothing is
   paid), then the form, corrected if needed, saves the offer. It belongs to
   this account alone and lands in the workbench. */

// The vocabulary of `opportunities.CHANNELS`.
var CHANNELS = [["direct", t("Direct application")], ["referral", t("Introduction / referral")],
                ["manager", t("Peer / manager")], ["recruiter", t("Recruiter")],
                ["intermediary", t("Freelance intermediary")], ["event", t("Event")],
                ["unknown", t("Not specified")]];

var add = {
  dialog: document.getElementById("add-dialog"),
  read: document.getElementById("add-read"),
  form: document.getElementById("add-form"),
  found: document.getElementById("m-found"),
  url: ""
};

function openAdd() {
  if (!add.dialog || !add.dialog.showModal) return;
  add.read.reset();
  add.form.reset();
  add.form.hidden = true;
  add.found.textContent = t("Paste the link of an ad found elsewhere: it joins your workbench, visible to you alone.");
  add.form.elements.channel.innerHTML = CHANNELS.map(function (c) {
    return '<option value="' + c[0] + '">' + esc(c[1]) + "</option>";
  }).join("");
  add.form.elements.sent_on.value = isoToday();
  add.form.elements.sent_on.max = isoToday();
  toggleSent();
  add.dialog.showModal();
  add.read.elements.url.focus();
}

function toggleSent() {
  var sent = add.form.elements.status.value === "sent";
  Array.prototype.forEach.call(add.form.querySelectorAll("[data-sent]"), function (n) {
    n.hidden = !sent;
  });
}

var FOUND_WORDS = {
  ats: t("Read from the employer's job site. Check, then add."),
  jsonld: t("Read from the ad. Check, then add."),
  page: t("Only the title could be read: complete the fields."),
  none: t("Nothing could be read on this page: fill in the fields.")
};

// Only where the page has a real <dialog>: an old browser (or a test DOM)
// keeps the board without the button's behaviour.
if (add.dialog && typeof add.dialog.showModal === "function") {
  document.getElementById("add-offer").addEventListener("click", openAdd);
  add.dialog.querySelector("[data-close]").addEventListener("click", function () { add.dialog.close(); });
  add.form.addEventListener("change", function (e) { if (e.target.name === "status") toggleSent(); });

  add.read.addEventListener("submit", function (e) {
    e.preventDefault();
    var button = add.read.querySelector("button[type=submit]");
    button.disabled = true;
    add.found.textContent = t("Reading the page…");
    post("/manual/read", { url: add.read.elements.url.value })
      .then(answer)
      .then(function (body) {
        if (body.existing && byId[body.existing]) {
          add.dialog.close();
          state.mode = "etabli";
          pick(body.existing, true);
          flash(t("This offer is already on your board."));
          return;
        }
        var d = body.draft;
        add.url = d.url;
        add.form.elements.title.value = d.title || "";
        add.form.elements.company.value = d.company || "";
        add.form.elements.location.value = d.location || "";
        add.form.elements.description.value = d.description || "";
        add.form.elements.contract.value = d.contract || "permanent";
        add.found.textContent = FOUND_WORDS[d.found] || "";
        add.form.hidden = false;
        add.form.elements[d.title ? "description" : "title"].focus();
      })
      .catch(function (err) { add.found.textContent = err.message; })
      .then(function () { button.disabled = false; });
  });

  add.form.addEventListener("submit", function (e) {
    e.preventDefault();
    var f = add.form.elements;
    var submit = document.getElementById("m-submit");
    submit.disabled = true;
    var body = { url: add.url, title: f.title.value, company: f.company.value,
                 location: f.location.value, description: f.description.value,
                 contract: f.contract.value, status: f.status.value };
    if (body.status === "sent") {
      body.sent_on = f.sent_on.value || null;
      body.channel = f.channel.value;
    }
    add.found.textContent = t("Saving and rating the offer…");
    post("/manual", body)
      .then(answer)
      .then(function (res) {
        add.dialog.close();
        if (state.mode !== "etabli") document.querySelector('.modes button[data-mode="etabli"]').click();
        return load().then(function () {
          if (byId[res.id]) pick(res.id, true);
          flash(res.created ? t("Offer added to your workbench.") : t("This offer was already known: here it is."));
        });
      })
      .catch(function (err) { add.found.textContent = err.message; })
      .then(function () { submit.disabled = false; });
  });
}

load().then(openFromLink);
loadViews();
