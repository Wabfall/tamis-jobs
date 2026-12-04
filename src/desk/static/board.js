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
            [t("Commute & housing"), "score_housing"]];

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
                   money: t("Pay"), housing: t("Commute & housing") };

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

// The offers this reader means to apply to. Apart from the rating since
// 2026-12-04: a 4 says the offer is good, this says "I am going for it".
// It is what fills the Workbench.
var shortlisted = {};

// The offer whose duplicate the reader is pointing at in the list, while
// they choose it. Null otherwise.
var dupFrom = null;

// The reminder date of each application, served apart for the same reason.
var followUps = {};
// id -> {sources: [...], reposted_at}: the same opening on other boards.
var seenElsewhere = {};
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

// A nugget: what the sieve keeps first. The only use of gold on the page.
var GOLD = 80;
function isGold(job) { return job.score != null && job.score >= GOLD; }

// The row that just got a 1 or a 2 asks why, in place, once.
var askWhy = null;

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
  if (!el.readAt) return;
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
  var read;
  if (firstLoad && window.TJCache) {
    // The first paint replays the list this tab showed last; the network's
    // follows, and repaints only if something changed.
    firstLoad = false;
    read = window.TJCache.fetchJSON("jobs", API + "/jobs", applyJobs);
  } else {
    read = fetch(API + "/jobs", { headers: { Accept: "application/json" } })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (payload) {
        applyJobs(payload);
        if (window.TJCache) window.TJCache.set("jobs", payload);
      });
  }
  return read
    .catch(function (e) {
      if (el.readAt) el.readAt.textContent = "";
      if (!lastPayload) el.rows.innerHTML = '<p class="empty">' + esc(t("The board could not read the database: {error}. Reload the page.", { error: e.message })) + "</p>";
      flash(t("The board could not read the database: {error}. Reload the page.", { error: e.message }));
    })
    .then(function () { loading = false; });
}

var firstLoad = true, lastPayload = null;
function applyJobs(payload) {
  lastPayload = payload;
  jobs = payload.jobs;
  kept = {};
  byId = {};
  jobs.forEach(function (j) { byId[j.id] = j; });
  readAt = payload.read_at;
  pendingMail = {};
  (payload.pending_mail || []).forEach(function (id) {
    pendingMail[id] = true;
  });
  shortlisted = {};
  (payload.shortlist || []).forEach(function (id) {
    shortlisted[id] = true;
  });
  followUps = payload.follow_ups || {};
  roundsOf = payload.rounds || {};
  seenElsewhere = payload.seen_elsewhere || {};
  reminderInfo = payload.reminders || {};
  interviews = payload.interviews || [];
  prefsSaved = payload.preferences_saved !== false;
  paintRegions(payload.regions || []);
  paintReadAt();
  paint();
}

// Leaving the page: what the reader changed here (ratings, "To apply",
// offers set aside) goes into the copy the next page view starts from, or
// that view would first show the old state and then jump.
window.addEventListener("pagehide", function () {
  if (!lastPayload || !window.TJCache) return;
  var copy = {};
  Object.keys(lastPayload).forEach(function (k) { copy[k] = lastPayload[k]; });
  copy.jobs = jobs.filter(function (j) { return !goneNow[j.id]; });
  copy.shortlist = Object.keys(shortlisted);
  copy.rounds = roundsOf;
  window.TJCache.set("jobs", copy);
});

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
  askWhy = n <= 2 ? id : (askWhy === id ? null : askWhy);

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
// The statuses where rounds are worth showing.
var TALKS = { interview: true, answered: true, offer: true };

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
    if (goneNow[j.id]) return false;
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
      // The pipeline: what the reader said they will apply to ("To apply",
      // or 👍 on Telegram), or a file already written, then every
      // application still alive. Not the rating: it judges the offer, it
      // does not decide (2026-12-04). The exits leave it.
      var b = band(j);
      if (EXITS.indexOf(j.status) >= 0) return false;
      // An offer added by hand is a lead its author chose: it stays until
      // rated down or closed, rating or not (« Add an offer », Telegram).
      if (!applied(j) && j.status !== "prepared" && !shortlisted[j.id] &&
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
  if (isGold(job)) out.push('<span class="chip gold">' + esc(t("nugget")) + "</span>");
  // Not seen at its source for days while the collection runs: probably
  // filled. Said on the offers one follows (rated well or in progress).
  var unseen = job.last_seen ? Math.floor((Date.now() - new Date(job.last_seen + "T12:00:00").getTime()) / 864e5) : 0;
  if (unseen >= 4 && (job.status || (job.rating || 0) >= 4)) {
    out.push('<span class="chip warn" title="' + esc(t("Not seen at its source for {n} days: probably filled.", { n: unseen })) + '">' +
      esc(t("withdrawn from its source?")) + "</span>");
  }
  var twins = seenElsewhere[job.id];
  if (twins && twins.sources.length) {
    out.push('<span class="chip" title="' + esc(twins.sources.concat([job.source]).join(", ")) + '">' +
      esc(t("seen on {n} sites", { n: twins.sources.length + 1 })) + "</span>");
  }
  if (twins && twins.reposted_at) {
    out.push('<span class="chip" title="' + esc(t("Put back online: your rating and notes stay.")) + '">' +
      esc(t("reposted {date}", { date: shortDate(twins.reposted_at.slice(0, 10)) })) + "</span>");
  }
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
    (busy[job.id] ? " busy" : "") + (dupFrom === job.id ? " dup-from" : "") +
    '" data-row="' + esc(job.id) +
    '" data-v="' + (band(job) || "") + '" data-post="' + (sent ? "1" : "0") +
    '" style="--lane:' + lane(job) + '">' +
    '<button type="button" class="pick" data-pick="' + esc(job.id) + '">' +
    '<span class="sc' + (isGold(job) ? " gold" : "") + (job.score == null ? " none" : "") + '">' +
    (job.score == null ? "—" : job.score) + "</span>" +
    '<span><span class="ti">' + esc(job.title || t("Untitled")) + "</span>" +
    '<span class="me"><span class="co">' + esc(job.company || t("unknown company")) +
    "</span>" + (job.location ? " · " + esc(job.location) : "") +
    " · " + esc(payLabel(job)) +
    (job.contract === "contractor" && job.duration_months
      ? " · " + esc(tn(job.duration_months, "{n} month", "{n} months")) : "") +
    " · " + esc(ageLabel(job)) + "</span>" + chipsFor(job) + "</span></button>" +
    '<span class="vd"><span class="rate" role="group" aria-label="' + esc(t("My rating of the offer")) + '">' +
    notes + "</span>" + earlier +
    '<span class="acts">' + aimButton(job, "aim") +
    '<button type="button" class="post" data-post-btn="' + esc(job.id) +
    '" aria-pressed="' + sent + '">' + esc(t("Applied")) + "</button></span></span>" + askWhyHTML(job) + "</div>";
}

// "To apply": the decision, apart from the rating.
function aimButton(job, cls) {
  var on = shortlisted[job.id] === true;
  return '<button type="button" class="' + cls + '" data-aim="' + esc(job.id) +
    '" aria-pressed="' + on + '" title="' +
    esc(t("Puts the offer in the Workbench. The rating stays your opinion of the offer.")) + '">' +
    esc(on ? t("★ To apply") : t("☆ To apply")) + "</button>";
}

// What the reader can say of the ad itself: it is gone, or it is another
// one published twice. Both act for every reader.
function offerToolsHTML(job) {
  var id = esc(job.id);
  return '<div class="offer-tools" role="group" aria-label="' + esc(t("This ad")) + '"><div class="actions">' +
    (job.url ? '<a class="button primary" href="' + safeHref(job.url) +
      '" target="_blank" rel="noopener noreferrer">' + esc(t("Open the ad ↗")) + "</a>" : "") +
    aimButton(job, "button") +
    '<button type="button" data-closed="' + id + '">' + esc(t("Expired, remove it")) + "</button>" +
    '<button type="button" data-dup="' + id + '">' + esc(t("Duplicate of another offer…")) + "</button></div></div>";
}

// Asked right after a 1 or a 2: the reasons are the best signal the sieve
// learns from, and buried in the panel they were rarely given.
function askWhyHTML(job) {
  if (askWhy !== job.id || job.rating == null || job.rating > 2) return "";
  var chosen = job.reasons || [];
  return '<div class="ask-why" role="group" aria-label="' + esc(t("Why this rating?")) + '">' +
    '<span class="muted">' + esc(t("Rated {n}. Why?", { n: job.rating })) + "</span>" +
    REASONS.map(function (r) {
      return '<button type="button" data-why="' + r[0] + '" data-id="' + esc(job.id) +
        '" aria-pressed="' + (chosen.indexOf(r[0]) >= 0) + '">' + esc(r[1]) + "</button>";
    }).join("") +
    '<button type="button" class="ask-skip" data-why-skip>' + esc(t(chosen.length ? "Done" : "Skip")) + "</button></div>";
}

// The panel's three tabs. The workbench opens on the application, the
// triage on the offer; a tab chosen stays chosen from one offer to the next.
var panelTab = null;
var TABS = [["offer", t("The offer")], ["app", t("Application")], ["prep", t("Prepare")]];
function currentTab() { return panelTab || (state.mode === "etabli" ? "app" : "offer"); }

// What the Prepare tab shows, read from the opportunity workspace once per
// offer: null while loading, false when the offer has no preparation.
var prepData = {};
function loadPrep(id) {
  if (prepData[id] !== undefined) return;
  prepData[id] = null;
  fetch("/board/api/opportunities/job/" + encodeURIComponent(id), { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : false; })
    .catch(function () { return false; })
    .then(function (d) { prepData[id] = d; if (state.sel === id) paint(); });
}

function prepHTML(job) {
  var d = prepData[job.id];
  if (d === undefined) { loadPrep(job.id); d = null; }
  if (d === null) return skelLines(3);
  var full = "/board/opportunities?kind=job&id=" + encodeURIComponent(job.id);
  if (d === false) {
    return '<p class="hint">' + esc(t("Rate this offer 4 or 5 to prepare it: questions to ask, proofs to show, what to watch.")) + "</p>";
  }
  var list = function (items) { return "<ul>" + items.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>"; };
  var iv = interviewOf(job.id);
  var f = d.fit || {};
  return '<div class="prep">' +
    (iv ? '<div class="prep-next"><h3>' + esc(t("The next meeting")) + '</h3><p class="num">' + esc(whenLabel(iv.at)) + "</p>" +
      (iv.place ? '<p class="hint">' + esc(iv.place) + "</p>" : "") +
      '<p class="quick"><a class="go ghost" href="/board/api/jobs/' + encodeURIComponent(job.id) + '/interview.ics">' + esc(t("Add to my calendar")) + "</a></p></div>" : "") +
    (d.preparation && d.preparation.pitch ? "<div><h3>" + esc(t("Positioning")) + "</h3><p>" + esc(d.preparation.pitch) + "</p></div>" : "") +
    ((f.missing_skills || []).length ? "<div><h3>" + esc(t("To qualify")) + '</h3><span class="chips">' +
      f.missing_skills.map(function (x) { return '<span class="chip warn">' + esc(x) + "</span>"; }).join("") + "</span></div>" : "") +
    ((d.proofs || []).length ? "<div><h3>" + esc(t("Two proofs to open the discussion")) + "</h3>" +
      d.proofs.slice(0, 2).map(function (p) {
        return '<div class="prep-proof"><strong>' + esc(p.titre) + "</strong>" + (p.resultat ? "<span>" + esc(p.resultat) + "</span>" : "") + "</div>";
      }).join("") + "</div>" : "") +
    ((d.unknowns || []).length ? "<div><h3>" + esc(t("Questions for the next conversation")) + "</h3>" + list(d.unknowns) + "</div>" : "") +
    ((f.risks || []).length ? "<div><h3>" + esc(t("Reservations from the ad's analysis")) + "</h3>" + list(f.risks) + "</div>" : "") +
    '<p class="quick"><a class="go" href="/board/api/opportunities/job/' + encodeURIComponent(job.id) + '/preparation.md">' + esc(t("Download the interview preparation")) + "</a>" +
    '<a class="go ghost" href="' + full + '">' + esc(t("The full preparation notebook →")) + "</a></p>" +
    "</div>";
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

  var tab = currentTab();
  var tabs = '<div class="tabs" role="tablist" aria-label="' + esc(t("Offer details")) + '">' + TABS.map(function (x) {
    return '<button type="button" role="tab" data-tab="' + x[0] + '" aria-selected="' + (tab === x[0]) + '">' + esc(x[1]) + "</button>";
  }).join("") + "</div>";
  var body;
  if (tab === "app") body = applicationHTML(job);
  else if (tab === "prep") body = prepHTML(job);
  else body = '<p class="sum">' + (detail ? esc(detail.summary || t("No summary.")) : skelLines(3)) + "</p>" +
    '<div class="axes"><h3>' + esc(t("The five axes of the score")) + "</h3>" + axes + "</div>" +
    '<div class="notes">' + notes.join("") + "</div>" +
    '<a class="go ghost" href="' + safeHref(job.url) + '" target="_blank" rel="noopener noreferrer">' + esc(t("Open the ad on {source} ↗", { source: job.source })) + "</a>";
  return '<button type="button" class="sheet-close" data-close>' + esc(t("← Back to the list")) + "</button>" +
    "<h2>" + (job.company
      ? '<a class="co-link" data-feature="company_sheet" href="/board/company?name=' + encodeURIComponent(job.company) + '" title="' +
        esc(t("Everything about {company}", { company: job.company })) + '">' + esc(job.company) + "</a>"
      : "") + " — " + esc(job.title || "") + "</h2>" +
    followHTML(job) +
    '<p class="sub">' + esc(job.location || t("location not published")) +
    (job.tier && job.tier !== "C" ? " · " + esc(t("tier {tier}", { tier: job.tier })) : "") +
    " · " + esc(job.contract === "contractor" ? t("mission") : t("Permanent")) +
    " · " + esc(payLabel(job)) + " · " + esc(ageLabel(job)) + "</p>" +
    // The ad and what to do with it, within reach without scrolling.
    offerToolsHTML(job) +
    tabs + body;
}

/* ---------- the application ---------- */

function applicationHTML(job) {
  var info = appInfo[job.id];
  var head = '<div class="app"><h3>' + esc(t("Application")) + "</h3>";
  if (!info) return head + skelLines(2) + "</div>";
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
      (TALKS[current] || (roundsOf[job.id] || []).length ? roundsHTML(job.id) : "") +
      interviewHTML(job.id, app)
    : "";

  var history = app && app.events.length
    ? '<ol class="history">' + app.events.slice().reverse().map(function (e) {
        return "<li><time>" + esc(shortDate(e.at)) + "</time> " +
          esc(STATUS_WORDS[e.status] || e.status) +
          " <small>" + esc(SOURCE_WORDS[e.source] || e.source) + "</small></li>";
      }).join("") + "</ol>"
    : "";

  // The file as it went, one copy per sending day (kept when the status
  // moves to "sent").
  var sentCopies = (info.sent || []).length
    ? '<div class="sent-copies"><h3>' + esc(t("What you sent")) + "</h3>" + info.sent.map(function (c) {
        return '<a class="go ghost" href="/board/api/jobs/' + encodeURIComponent(job.id) + "/sent/" + esc(c.day) + '">' +
          esc(t("Application file sent on {date}", { date: shortDate(c.day) })) + "</a>";
      }).join("") + "</div>"
    : "";
  return head + '<div class="why steps" role="group" aria-label="' + esc(t("Status")) + '">' +
    steps + "</div>" + follow + sentCopies + history + dossierHTML(job, info, current) + "</div>";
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

function moveApplication(id, status, dragged) {
  var job = byId[id];
  if (!job) return;
  var info = appInfo[id];
  var current = info && info.application ? info.application.status : job.status;
  if (current === status) return;
  var force = isBackward(current, status);
  if (force && !dragged && !window.confirm(t("Move this application back to “{status}”? It is a correction: the history keeps both.",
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
  if (state.mode === "etabli") return t("Nothing in the workbench: in Sorting, press “To apply” on an offer you are going for.");
  if (state.filter === "todo") return t("All judged: new offers arrive with the next collection.");
  if (state.filter === "gaps") return t("No gap left: your ratings and the score agree.");
  return t("No offer in this state yet.");
}

// The workbench reads as the pipeline: a heading each time the stage changes.
// The workbench as columns, one per stage: where each application stands
// reads at a glance, as on a wall of cards.
function withStages(rows) {
  return STAGE_ORDER.map(function (stage) {
    var inStage = rows.filter(function (job) { return stageOf(job) === stage; });
    return '<section class="stage-col" data-stage="' + stage + '" aria-label="' + esc(STAGES[stage]) + '"><h3 class="lane-head">' + esc(STAGES[stage]) +
      '<span class="num">' + inStage.length + "</span></h3>" +
      (inStage.length ? inStage.map(tileHTML).join("") : '<p class="lane-empty">' + esc(t("Nothing here yet.")) + "</p>") +
      "</section>";
  }).join("") +
    // Shown while a card is dragged: the two ways out.
    '<div class="stage-exits" aria-hidden="true"><div class="stage-exit" data-stage="rejected">' + esc(STATUS_WORDS.rejected) +
    '</div><div class="stage-exit" data-stage="withdrawn">' + esc(STATUS_WORDS.withdrawn) + "</div></div>";
}

function tileHTML(job) {
  return '<div class="tile' + (state.sel === job.id ? " on" : "") + (busy[job.id] ? " busy" : "") +
    '" data-row="' + esc(job.id) + '" draggable="true" style="--lane:' + lane(job) + '">' +
    '<button type="button" class="pick" data-pick="' + esc(job.id) + '">' +
    '<span class="tile-top"><span class="ti">' + esc(job.title || t("Untitled")) + "</span>" +
    '<span class="sc sm' + (isGold(job) ? " gold" : "") + (job.score == null ? " none" : "") + '">' + (job.score == null ? "—" : job.score) + "</span></span>" +
    '<span class="me"><span class="co">' + esc(job.company || t("unknown company")) + "</span>" +
    (job.location ? " · " + esc(job.location) : "") + "</span>" + roundLine(job) + chipsFor(job) + "</button></div>";
}

/* ---------- interview rounds (2026-12-04) ----------

   Each application in talks keeps its own process: a first call, a
   technical interview, a case study… edited in the "Application" tab, and
   added by an invitation read in the mailbox. */
var roundsOf = {};
var ROUND_WORDS = {
  hr: t("First call (HR)"), manager: t("Manager interview"), technical: t("Technical interview"),
  "case": t("Test / case study"), team: t("Team"), "final": t("Final interview"), interview: t("Interview")
};
var ROUND_PRESETS = ["hr", "manager", "technical", "case", "team", "final"];
function roundLabel(r) { return r.kind === "custom" ? r.label : (r.label || ROUND_WORDS[r.kind] || t("Interview")); }
function roundLine(job) {
  var list = roundsOf[job.id] || [];
  if (!list.length) return "";
  var at = 0;
  while (at < list.length - 1 && list[at].done) at++;
  var r = list[at], done = list.filter(function (x) { return x.done; }).length;
  return '<span class="round-line"><span class="round-dots" aria-hidden="true">' + list.map(function (x, i) {
      return '<i class="' + (x.done ? "done" : i === at ? "now" : "") + '"></i>';
    }).join("") + "</span>" + esc(roundLabel(r)) + (r.at ? " · " + esc(shortDate(r.at)) : "") +
    '<span class="sr-only"> — ' + esc(t("{done} of {count} rounds done", { done: done, count: list.length })) + "</span></span>";
}
function roundsHTML(id) {
  var list = roundsOf[id] || [];
  var items = list.map(function (r, i) {
    return '<li class="round' + (r.done ? " done" : "") + '">' +
      '<button type="button" class="round-check" data-round-done="' + i + '" data-id="' + esc(id) + '" aria-pressed="' + !!r.done + '" title="' + esc(t("Done")) + '">✓</button>' +
      '<span class="round-name">' + esc(roundLabel(r)) + (r.source === "mail" ? ' <small class="muted">' + esc(t("from an email")) + "</small>" : "") + "</span>" +
      '<input type="datetime-local" data-round-at="' + i + '" data-id="' + esc(id) + '" value="' + esc(localInput(r.at)) + '" aria-label="' + esc(t("Date and time")) + '">' +
      '<button type="button" class="round-del" data-round-del="' + i + '" data-id="' + esc(id) + '" aria-label="' + esc(t("Remove")) + '">×</button></li>';
  }).join("");
  return '<div class="rounds"><h3>' + esc(t("The process")) + "</h3>" +
    (items ? '<ol class="round-list">' + items + "</ol>"
           : '<p class="hint">' + esc(t("Add the steps as they come: an invitation read in your mailbox adds them by itself.")) + "</p>") +
    '<div class="round-add">' + ROUND_PRESETS.map(function (k) {
      return '<button type="button" class="chip-btn" data-round-add="' + k + '" data-id="' + esc(id) + '">+ ' + esc(ROUND_WORDS[k]) + "</button>";
    }).join("") +
    '<span class="round-custom"><input type="text" maxlength="60" data-round-custom="' + esc(id) + '" placeholder="' + esc(t("Another step…")) + '">' +
    '<button type="button" class="chip-btn" data-round-add="custom" data-id="' + esc(id) + '">' + esc(t("Add")) + "</button></span></div></div>";
}
function saveRounds(id, list) {
  var before = roundsOf[id];
  roundsOf[id] = list;
  paint();
  post("/jobs/" + encodeURIComponent(id) + "/rounds", { rounds: list })
    .then(answer)
    .then(function (d) {
      roundsOf[id] = d.rounds;
      interviews = interviews.filter(function (i) { return i.job_id !== id; });
      if (d.interview_at) {
        interviews.push({ job_id: id, at: d.interview_at });
        interviews.sort(function (a, b) { return a.at < b.at ? -1 : 1; });
      }
      if (appInfo[id] && appInfo[id].application && d.interview_at !== undefined && list.some(function (r) { return r.at; })) {
        appInfo[id].application.interview_at = d.interview_at;
      }
    })
    .catch(function (e) {
      roundsOf[id] = before;
      flash(t("The process was not saved ({error}).", { error: e.message }));
    })
    .then(paint);
}
function roundAction(b) {
  var id = b.getAttribute("data-id"), list = (roundsOf[id] || []).map(function (r) { return Object.assign({}, r); });
  if (b.hasAttribute("data-round-add")) {
    var kind = b.getAttribute("data-round-add"), label = "";
    if (kind === "custom") {
      var input = el.panel.querySelector('[data-round-custom="' + CSS.escape(id) + '"]');
      label = input ? input.value.trim() : "";
      if (!label) { if (input) input.focus(); return; }
    }
    list.push({ kind: kind, label: label, at: null, done: false, source: "web" });
  } else if (b.hasAttribute("data-round-done")) {
    var i = Number(b.getAttribute("data-round-done"));
    list[i].done = !list[i].done;
  } else if (b.hasAttribute("data-round-del")) {
    list.splice(Number(b.getAttribute("data-round-del")), 1);
  } else return false;
  saveRounds(id, list);
  return true;
}
document.addEventListener("change", function (e) {
  var input = e.target.closest && e.target.closest("[data-round-at]");
  if (!input) return;
  var id = input.getAttribute("data-id"), list = (roundsOf[id] || []).map(function (r) { return Object.assign({}, r); });
  var i = Number(input.getAttribute("data-round-at"));
  if (!list[i]) return;
  var parsed = input.value ? new Date(input.value) : null;
  list[i].at = parsed && !isNaN(parsed) ? parsed.toISOString() : null;
  saveRounds(id, list);
});

/* ---------- drag a card to another column ---------- */
var STAGE_STATUS = { todo: "prepared", sent: "sent", talks: "interview", offer: "offer",
                     rejected: "rejected", withdrawn: "withdrawn" };
var dragged = null;
el.rows.addEventListener("dragstart", function (e) {
  var tile = e.target.closest && e.target.closest(".tile[data-row]");
  if (!tile) return;
  dragged = tile.getAttribute("data-row");
  e.dataTransfer.effectAllowed = "move";
  try { e.dataTransfer.setData("text/plain", dragged); } catch (err) { /* old browsers */ }
  document.body.classList.add("dragging");
  tile.classList.add("lifted");
});
function endDrag() {
  dragged = null;
  document.body.classList.remove("dragging");
  el.rows.querySelectorAll(".lifted, .drop-on").forEach(function (n) { n.classList.remove("lifted", "drop-on"); });
}
el.rows.addEventListener("dragend", endDrag);
el.rows.addEventListener("dragover", function (e) {
  var zone = dragged && e.target.closest && e.target.closest("[data-stage]");
  if (!zone) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  el.rows.querySelectorAll(".drop-on").forEach(function (n) { if (n !== zone) n.classList.remove("drop-on"); });
  zone.classList.add("drop-on");
});
el.rows.addEventListener("drop", function (e) {
  var zone = dragged && e.target.closest && e.target.closest("[data-stage]");
  if (!zone) return;
  e.preventDefault();
  var id = dragged, stage = zone.getAttribute("data-stage"), job = byId[id];
  endDrag();
  if (!job || (STAGE_ORDER.indexOf(stage) >= 0 && stageOf(job) === stage)) return;
  // A drag is a deliberate gesture: moving back needs no extra question.
  moveApplication(id, STAGE_STATUS[stage], true);
});

// The shape of a text not read yet: a few grey lines, no "Loading…".
function skelLines(n) {
  var widths = ["92%", "78%", "85%", "60%"], out = "";
  for (var i = 0; i < n; i++) out += '<span class="skel skel-line" aria-hidden="true" style="width:' + widths[i % widths.length] + '"></span>';
  return out;
}

function paint() {
  // Before the first list (cached or not), the placeholders stay: an
  // "no offers yet" here would show for a split second, then jump.
  if (!lastPayload) return;
  el.rows.removeAttribute("aria-busy");
  document.body.classList.toggle("has-sel", !!state.sel);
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
    el.rows.classList.remove("pipeline");
    el.rows.innerHTML = '<p class="empty">' + esc(emptyMessage()) + "</p>" +
      (filtered() ? '<button type="button" class="more" data-reset>' + esc(t("Clear the filters")) + "</button>" : "");
  } else {
    el.rows.innerHTML = state.mode === "etabli" ? withStages(shown) : shown.map(rowHTML).join("");
    el.rows.classList.toggle("pipeline", state.mode === "etabli");
  }

  el.tally.innerHTML = esc(tn(rows.length, "{count} ad", "{count} ads", { count: "\u0000" }))
      .replace("\u0000", '<span class="n">' + nf(rows.length) + "</span>") +
    (shown.length < rows.length ? " — " + esc(t("{count} shown", { count: nf(shown.length) })) : "");
  el.hint.innerHTML = rows.length
    ? "<kbd>J</kbd> <kbd>K</kbd> " + esc(t("move")) + " · <kbd>1</kbd>…<kbd>5</kbd> " + esc(t("rate")) + " · " +
      "<kbd>S</kbd> " + esc(t("to apply")) + " · " +
      "<kbd>P</kbd> " + esc(t("applied")) + " · <kbd>O</kbd> " + esc(t("open the ad")) + " · " +
      "<kbd>U</kbd> " + esc(t("undo")) + " · <kbd>?</kbd> " + esc(t("all keys"))
    : "";

  paintCuts(rows.length);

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

/* ---------- a followed company ----------

   One star on the company: its offers come up (liked, +10; favourite,
   +20), its new offers are worth an alert whatever their score, and it can
   become a prospecting target. It writes into the lists that already exist
   (`companies_liked`, `companies_watch`, the prospecting accounts). */
var followDoc = null, followTargets = null, followOpen = false, followBusy = false, followAsked = false;
function followKey(map, company) {
  var name = (company || "").toLowerCase();
  return Object.keys(map).filter(function (k) { return k && (name === k || name.indexOf(k + " ") === 0); })[0];
}
function loadFollow(again) {
  // Once per page (or after a failed save): a server without these routes
  // must not be asked again at every repaint.
  if (followDoc || followBusy || (followAsked && !again)) return;
  followAsked = true;
  followBusy = true;
  Promise.all([
    fetch("/board/api/preferences", { headers: { Accept: "application/json" } }).then(function (r) { return r.ok ? r.json() : null; }),
    fetch("/board/api/outreach/accounts", { headers: { Accept: "application/json" } }).then(function (r) { return r.ok ? r.json() : null; })
  ]).then(function (got) {
    followDoc = got[0] && got[0].preferences;
    var accounts = got[1] && (got[1].accounts || got[1]);
    followTargets = Array.isArray(accounts) ? accounts.map(function (a) { return (a.name || "").toLowerCase(); }) : [];
    followBusy = false;
    paint();
  }).catch(function () { followBusy = false; });
}
function followState(company) {
  if (!followDoc) return null;
  var liked = followKey(followDoc.companies_liked || {}, company);
  var watch = followKey((followDoc.companies_watch || []).reduce(function (m, k) { m[k] = 1; return m; }, {}), company);
  return { liked: liked, points: liked ? followDoc.companies_liked[liked] : 0, watch: watch,
           target: (followTargets || []).indexOf((company || "").toLowerCase()) >= 0 };
}
function followHTML(job) {
  if (!job.company) return "";
  var st = followState(job.company);
  if (!st) { loadFollow(); return ""; }
  var on = !!(st.liked || st.watch || st.target);
  return '<div class="follow-co"><button type="button" class="follow-star" data-follow-toggle aria-expanded="' + followOpen + '" aria-pressed="' + on + '">' +
    (on ? "★ " + esc(t("Followed")) : "☆ " + esc(t("Follow {company}", { company: job.company }))) + "</button>" +
    (followOpen ? '<div class="follow-pop" role="group" aria-label="' + esc(t("What following does")) + '">' +
      '<label><input type="checkbox" data-follow-co="liked"' + (st.liked ? " checked" : "") + "> " + esc(t("Bring its offers up")) +
        ' <small>' + esc(st.points >= 20 ? t("favourite, +20") : t("+10 to the score")) + "</small></label>" +
      '<label><input type="checkbox" data-follow-co="watch"' + (st.watch ? " checked" : "") + "> " + esc(t("Alert me as soon as it publishes")) +
        " <small>" + esc(t("even below your alert threshold")) + "</small></label>" +
      '<label><input type="checkbox" data-follow-co="target"' + (st.target ? " checked disabled" : "") + "> " + esc(t("Prospect it")) +
        " <small>" + esc(st.target ? t("already in Prospecting") : t("contacts and next action, without waiting for an offer")) + "</small></label>" +
      "</div>" : "") + "</div>";
}
function savePrefsDoc() {
  return fetch("/board/api/preferences", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(followDoc) })
    .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then(function (d) { followDoc = d.preferences; });
}
function followChange(job, what, checked) {
  var name = (job.company || "").toLowerCase();
  var st = followState(job.company);
  var done;
  if (what === "liked") {
    followDoc.companies_liked = followDoc.companies_liked || {};
    if (checked) followDoc.companies_liked[name] = 10; else delete followDoc.companies_liked[st.liked];
    done = savePrefsDoc();
  } else if (what === "watch") {
    followDoc.companies_watch = (followDoc.companies_watch || []).filter(function (k) { return k !== st.watch; });
    if (checked) followDoc.companies_watch.push(name);
    done = savePrefsDoc();
  } else {
    done = post("/outreach/accounts", { name: job.company, city: job.location || null,
      lane: job.contract === "contractor" ? "freelance" : "cdi", segment: "data_tech", priority: "P1",
      status: "a_rechercher", reason: t("Followed from an offer.") })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); followTargets.push(name); });
  }
  done.then(function () { flash(t("Saved.")); paint(); })
      .catch(function (e) { flash(t("Not saved ({error}).", { error: e.message })); followDoc = null; loadFollow(true); });
}

/* "Why so few?": with fewer than five offers to sort, the preview of the
   saved expectations says what sets the most aside. Asked once per page. */
var cutsData = window.TJCache ? window.TJCache.get("cuts") : null, cutsAsked = false;
var CUT_WORDS = { famille: t("excluded family"), pays: t("country"), titre: t("excluded word in the title"),
  entreprise: t("blocked company"), contrat: t("contract"), esn: t("IT consultancy"), zone: t("location"),
  langue: t("language"), niveau: t("excluded level"), remote: t("full remote required") };
function loadCuts() {
  if (cutsAsked) return;
  cutsAsked = true;
  fetch("/board/api/preferences", { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (d) {
      if (!d) return null;
      return fetch("/board/api/preferences/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d.preferences) });
    })
    .then(function (r) { return r && r.ok ? r.json() : null; })
    .then(function (p) { cutsData = p; if (window.TJCache) window.TJCache.set("cuts", p); paint(); })
    .catch(function () { /* a bonus */ });
}
function paintCuts(count) {
  var box = document.getElementById("cuts");
  if (!box) return;
  var wanted = state.mode !== "etabli" && prefsSaved && count < 5 && !filtered();
  if (!wanted) { box.hidden = true; return; }
  loadCuts();
  var reasons = cutsData ? Object.keys(cutsData.excluded || {}).sort(function (a, b) { return cutsData.excluded[b] - cutsData.excluded[a]; }) : [];
  if (!reasons.length) { box.hidden = true; return; }
  box.innerHTML = "<h3>" + esc(t("Why so few?")) + '</h3><p class="hint">' + esc(t("Of the offers read lately, here is what sets the most aside. Nothing changes without your click.")) + "</p>" +
    reasons.slice(0, 4).map(function (kind) {
      return '<div class="cut"><span>' + esc(CUT_WORDS[kind] || kind) + '</span><span class="num">−' + esc(cutsData.excluded[kind]) + "</span></div>";
    }).join("") + '<p><a class="go ghost" href="/board/preferences">' + esc(t("Widen in My expectations")) + "</a></p>";
  box.hidden = false;
}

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
  if (e.target.closest("[data-why-skip]")) { askWhy = null; paint(); return; }
  var why = e.target.closest("button[data-why]");
  if (why) { toggleReason(why.getAttribute("data-id"), why.getAttribute("data-why")); return; }
  var target = e.target.closest("button[data-rate],button[data-post-btn]," +
                                "button[data-pick],button[data-aim]");
  if (!target) return;
  if (dupFrom && target.hasAttribute("data-pick")) {
    reportDuplicate(dupFrom, target.getAttribute("data-pick"));
    return;
  }
  if (target.hasAttribute("data-aim")) {
    toggleShortlist(target.getAttribute("data-aim"));
  } else if (target.hasAttribute("data-rate")) {
    setRating(target.getAttribute("data-rate"), Number(target.getAttribute("data-n")));
  } else if (target.hasAttribute("data-post-btn")) {
    toggleApplied(target.getAttribute("data-post-btn"));
  } else {
    pick(target.getAttribute("data-pick"), true);
  }
});

el.panel.addEventListener("click", function (e) {
  if (e.target.closest("button[data-close]")) {
    closeSheet();
    // On the Workbench, closing the card gives the board its width back.
    if (state.mode === "etabli") { state.sel = null; paint(); }
    return;
  }
  var b = e.target.closest("button");
  if (!b) return;
  if (b.hasAttribute("data-tab")) { panelTab = b.getAttribute("data-tab"); paint(); return; }
  if (b.hasAttribute("data-follow-toggle")) {
    var fj = byId[state.sel], fs = fj && followState(fj.company);
    // A first star follows at once (bonus and alert); after that it opens the detail.
    if (fs && !fs.liked && !fs.watch && !fs.target) {
      followDoc.companies_liked = followDoc.companies_liked || {};
      followDoc.companies_liked[(fj.company || "").toLowerCase()] = 10;
      followDoc.companies_watch = (followDoc.companies_watch || []).concat([(fj.company || "").toLowerCase()]);
      savePrefsDoc().then(function () { flash(t("Followed: its offers come up and alert you.")); followOpen = true; paint(); })
        .catch(function (e) { flash(t("Not saved ({error}).", { error: e.message })); followDoc = null; loadFollow(true); });
      return;
    }
    followOpen = !followOpen; paint(); return;
  }
  if (b.closest(".rounds") && roundAction(b)) return;
  if (b.hasAttribute("data-aim")) toggleShortlist(b.getAttribute("data-aim"));
  else if (b.hasAttribute("data-closed")) markClosed(b.getAttribute("data-closed"));
  else if (b.hasAttribute("data-dup")) startDuplicate(b.getAttribute("data-dup"));
  else if (b.hasAttribute("data-why")) toggleReason(b.getAttribute("data-id"), b.getAttribute("data-why"));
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
  var fbox = e.target.closest("input[data-follow-co]");
  if (fbox && byId[state.sel]) { followChange(byId[state.sel], fbox.getAttribute("data-follow-co"), fbox.checked); return; }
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
  var show = function (d) { funnelData = d && d.available === false ? null : d; paintFunnel(); };
  if (!window.TJCache) {
    return fetch(API + "/funnel").then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(show).catch(function () { show(null); });
  }
  return window.TJCache.fetchJSON("funnel", API + "/funnel", show).catch(function () { show(null); });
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

// Drawn again only when its figures change: every repaint used to rebuild
// it, closing what the reader had just opened. Open or closed is kept.
var funnelDrawn = "";
var funnelBox = document.getElementById("funnel");
if (funnelBox) {
  try { funnelBox.open = window.localStorage.getItem("tj-funnel-open") === "1"; } catch (e) { /* closed */ }
  funnelBox.addEventListener("toggle", function () {
    try { window.localStorage.setItem("tj-funnel-open", funnelBox.open ? "1" : "0"); } catch (e) { /* this page only */ }
  });
}
function paintFunnel() {
  var box = funnelBox;
  if (!box) return;
  box.hidden = state.mode !== "etabli" || !funnelData;
  if (box.hidden) return;
  var d = funnelData, weeks = d.weeks;
  var head = d.goal
    ? t("This week: {sent} of {goal} applications.", { sent: d.this_week, goal: d.goal })
    : t("This week: {sent} applications sent. Set a weekly goal under My expectations.", { sent: d.this_week });
  var drawn = JSON.stringify(d);
  if (drawn === funnelDrawn) return;
  funnelDrawn = drawn;
  document.getElementById("funnel-sum").textContent = d.goal
    ? t("{sent} of {goal} this week", { sent: d.this_week, goal: d.goal })
    : t("{sent} sent this week", { sent: d.this_week });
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
  // The Workbench takes a lighter filter bar (board.css).
  document.body.setAttribute("data-board-mode", state.mode);
  if (state.mode === "etabli" && !funnelData) loadFunnel(); else paintFunnel();
}

document.querySelectorAll(".modes button").forEach(function (btn) {
  btn.addEventListener("click", function () {
    state.mode = btn.getAttribute("data-mode");
    panelTab = null;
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
  if (focusDialog && focusDialog.open) return;
  var tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "select" || tag === "textarea") return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  var k = e.key.toLowerCase();
  if (k === "escape" && document.body.classList.contains("sheet-open")) {
    e.preventDefault(); closeSheet(); return;
  }
  if (e.key === "?") { e.preventDefault(); openKeys(); return; }
  if (k === "escape" && dupFrom) { e.preventDefault(); stopDuplicate(true); return; }
  if (k === "u") { e.preventDefault(); undoRating(); return; }
  if (k === "t") { e.preventDefault(); openFocus(); return; }
  if (["j", "k", "p", "o", "s", "d", "1", "2", "3", "4", "5"].indexOf(k) < 0) return;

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
  else if (k === "s") toggleShortlist(rows[at].id);
  else if (k === "d") {
    if (dupFrom && dupFrom !== rows[at].id) reportDuplicate(dupFrom, rows[at].id);
    else startDuplicate(rows[at].id);
  }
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
  flashAction(message, t("Undo"), undoRating);
}

// A banner with one button. `sticky`: it stays until something replaces it
// (choosing a duplicate takes longer than six seconds).
function flashAction(message, label, action, sticky) {
  flash(message);
  if (sticky) window.clearTimeout(flash._t);
  var button = document.createElement("button");
  button.type = "button";
  button.className = "flash-undo";
  button.textContent = label;
  button.addEventListener("click", function () {
    el.flash.hidden = true;
    action();
  });
  el.flash.appendChild(document.createTextNode(" "));
  el.flash.appendChild(button);
}

/* ---------- to apply, expired, duplicates (2026-12-04) ---------- */

function toggleShortlist(id) {
  if (!byId[id] || busy[id]) return;
  var on = !shortlisted[id];
  if (on) shortlisted[id] = true; else delete shortlisted[id];
  kept[id] = true;
  busy[id] = true;
  paint();
  fetch(API + "/jobs/" + encodeURIComponent(id) + "/shortlist", { method: on ? "POST" : "DELETE" })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      flash(on ? t("In the Workbench, under “To prepare”.") : t("Out of the Workbench."));
    })
    .catch(function (e) {
      if (on) delete shortlisted[id]; else shortlisted[id] = true;
      flash(t("“{what}” was not saved ({error}). The row is back as it was.", { what: t("to apply"), error: e.message }));
    })
    .then(function () { delete busy[id]; paint(); });
}

// Offers the reader just set aside (expired, duplicate): gone from the list
// at once, before the server answers; back if it refuses.
var goneNow = {};

function markClosed(id, reopen) {
  if (!reopen) {
    goneNow[id] = true;
    if (state.sel === id) { state.sel = null; closeSheet(); }
    paint();
  }
  fetch(API + "/jobs/" + encodeURIComponent(id) + "/closed", { method: reopen ? "DELETE" : "POST" })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      if (reopen) delete goneNow[id];
      return load();
    })
    .then(function () {
      if (reopen) { flash(t("The offer is back on the board.")); return; }
      flashAction(t("Marked as expired: it leaves the board, for every reader."),
                  t("Undo"), function () { markClosed(id, true); });
    })
    .catch(function (e) {
      delete goneNow[id];
      paint();
      flash(t("The offer was not updated ({error}).", { error: e.message }));
    });
}

function startDuplicate(id) {
  if (!byId[id]) return;
  dupFrom = id;
  document.body.classList.add("dup-picking");
  closeSheet();
  flashAction(t("Now pick, in the list, the offer that “{title}” duplicates.",
                { title: byId[id].title || t("Untitled") }),
              t("Cancel"), function () { stopDuplicate(false); }, true);
  paint();
}

function stopDuplicate(say) {
  dupFrom = null;
  document.body.classList.remove("dup-picking");
  if (say) flash(t("No duplicate reported."));
  paint();
}

function reportDuplicate(from, other) {
  if (from === other) { flash(t("Pick another offer than the first one.")); return; }
  stopDuplicate(false);
  // The one pointed at first is the copy, most of the time: it leaves now;
  // the server's answer says which one it really kept.
  goneNow[from] = true;
  if (state.sel === from) state.sel = other;
  paint();
  post("/jobs/" + encodeURIComponent(from) + "/duplicate", { of: other })
    .then(function (r) {
      if (!r.ok) return r.text().then(function (text) { throw new Error(text || "HTTP " + r.status); });
      return r.json();
    })
    .then(function (body) {
      delete goneNow[from];
      goneNow[body.hidden] = true;
      state.sel = body.kept;
      return load().then(function () {
        flashAction(t("One offer kept, the other hidden. The detection learns from it."),
                    t("Undo"), function () { undoDuplicate(body.hidden); });
      });
    })
    .catch(function (e) {
      delete goneNow[from];
      paint();
      flash(t("The duplicate was not saved ({error}).", { error: e.message }));
    });
}

function undoDuplicate(hidden) {
  delete goneNow[hidden];
  fetch(API + "/jobs/" + encodeURIComponent(hidden) + "/duplicate", { method: "DELETE" })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return load();
    })
    .then(function () { flash(t("Both offers are back.")); })
    .catch(function (e) { flash(t("The duplicate was not undone ({error}).", { error: e.message })); });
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

/* ---------- quick sort ----------

   One offer at a time, large, the five ratings under the hand: a rating
   moves on to the next offer by itself. The list it walks is the one on
   screen, as filtered and sorted when the dialog opened. */
var focusDialog = document.getElementById("focus-dialog");
var focusIds = [];
var focusAt = 0;
var FOCUS_WORDS = [t("Not for me"), t("rating|Meh"), t("Why not"), t("Interesting"), t("I'm going for it")];

function openFocus() {
  if (!focusDialog || typeof focusDialog.showModal !== "function") return;
  focusIds = sortRows(select()).map(function (j) { return j.id; });
  if (!focusIds.length) { flash(t("No offer to sort with these filters.")); return; }
  var start = focusIds.indexOf(state.sel);
  focusAt = start < 0 ? 0 : start;
  if (!focusDialog.open) focusDialog.showModal();
  paintFocus();
}

function focusMove(step) {
  focusAt = Math.max(0, Math.min(focusIds.length - 1, focusAt + step));
  paintFocus();
}

function paintFocus() {
  var body = document.getElementById("focus-body");
  var id = focusIds[focusAt];
  var job = byId[id];
  if (!body || !job) return;
  var detail = details[id];
  if (!detail) loadDetail(id).then(function () { if (focusIds[focusAt] === id) paintFocus(); });
  document.getElementById("focus-progress").textContent = t("{at} / {total}", { at: focusAt + 1, total: focusIds.length });
  var meter = document.getElementById("focus-meter");
  if (meter) meter.style.width = Math.round(100 * (focusAt + 1) / focusIds.length) + "%";
  var axes = AXES.filter(function (a) { return job[a[1]] != null; }).map(function (a) {
    return '<div class="ax"><span>' + a[0] + '</span><i><b style="width:' + pct(job[a[1]]) + '%"></b></i><span class="v">' + job[a[1]] + "</span></div>";
  }).join("");
  var risks = detail && detail.risks && detail.risks.length
    ? "<div><h3>" + esc(t("The model's reservations")) + "</h3><ul>" + detail.risks.map(function (r) { return "<li>" + esc(r) + "</li>"; }).join("") + "</ul></div>"
    : "";
  body.innerHTML =
    '<article class="focus-card">' +
    '<header class="focus-head"><span class="sc' + (isGold(job) ? " gold" : "") + (job.score == null ? " none" : "") + '">' + (job.score == null ? "—" : job.score) + "</span>" +
    "<div><p class=\"eyebrow\">" + esc([job.company || t("unknown company"), job.location, payLabel(job)].filter(Boolean).join(" · ")) + "</p>" +
    '<h2 id="focus-title">' + esc(job.title || t("Untitled")) + "</h2></div></header>" +
    chipsFor(job) +
    '<p class="sum">' + (detail ? esc(detail.summary || t("No summary.")) : skelLines(3)) + "</p>" +
    '<div class="focus-facts"><div class="axes"><h3>' + esc(t("The five axes of the score")) + "</h3>" + axes + "</div>" + risks + "</div>" +
    '<div class="focus-rate" role="group" aria-label="' + esc(t("Rate this offer")) + '">' +
    NOTES.map(function (n) {
      return '<button type="button" data-focus-rate="' + n + '" aria-pressed="' + (job.rating === n) + '"><b>' + n + "</b><small>" + esc(FOCUS_WORDS[n - 1]) + "</small><kbd>" + n + "</kbd></button>";
    }).join("") + "</div>" +
    '<p class="focus-keys"><span><kbd>→</kbd> ' + esc(t("next")) + "</span><span><kbd>←</kbd> " + esc(t("previous")) + "</span>" +
    "<span><kbd>O</kbd> " + esc(t("open the ad")) + "</span><span><kbd>U</kbd> " + esc(t("undo")) + "</span>" +
    "<span><kbd>P</kbd> " + esc(t("applied")) + "</span>" +
    (job.url ? '<a class="button" href="' + safeHref(job.url) + '" target="_blank" rel="noopener noreferrer">' + esc(t("Open the ad ↗")) + "</a>" : "") +
    "</p></article>";
}

function focusRate(n) {
  var id = focusIds[focusAt];
  if (!id) return;
  setRating(id, n);
  // The next offer comes after a short beat, so the pressed rating is seen.
  window.setTimeout(function () {
    if (focusAt < focusIds.length - 1) focusMove(1); else paintFocus();
  }, 220);
}

if (focusDialog && typeof focusDialog.showModal === "function") {
  focusDialog.querySelector("[data-close]").addEventListener("click", function () { focusDialog.close(); });
  focusDialog.addEventListener("close", function () {
    var id = focusIds[focusAt];
    if (id && byId[id]) { kept[id] = true; pick(id); }
  });
  focusDialog.addEventListener("click", function (e) {
    var b = e.target.closest("button[data-focus-rate]");
    if (b) focusRate(Number(b.getAttribute("data-focus-rate")));
  });
  focusDialog.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    var k = e.key.toLowerCase();
    if (["1", "2", "3", "4", "5"].indexOf(k) >= 0) { e.preventDefault(); focusRate(Number(k)); }
    else if (k === "arrowright" || k === "j") { e.preventDefault(); focusMove(1); }
    else if (k === "arrowleft" || k === "k") { e.preventDefault(); focusMove(-1); }
    else if (k === "u") { e.preventDefault(); undoRating(); window.setTimeout(paintFocus, 300); }
    else if (k === "p") { e.preventDefault(); toggleApplied(focusIds[focusAt]); }
    else if (k === "o") {
      e.preventDefault();
      var job = byId[focusIds[focusAt]];
      if (job && safeHref(job.url) !== "#") window.open(job.url, "_blank", "noopener");
    }
  });
}
var quickSort = document.getElementById("quick-sort");
if (quickSort) quickSort.addEventListener("click", openFocus);

/* ---------- what the sieve learned ----------

   The Pro weight suggestions, one at a time, above the list: what the
   reader's ratings argue for, applied in one click or set aside for good.
   Without the extension the call answers an empty list and nothing shows. */
var learnBox = document.getElementById("learn");
var learnShown = null;
function learnKey(change) { return "tj-learn-" + JSON.stringify(change); }
function loadLearning() {
  if (!learnBox) return;
  var show = function (d) {
      var next = (d.suggestions || []).filter(function (x) {
        try { return !window.localStorage.getItem(learnKey(x.change)); } catch (e) { return true; }
      })[0];
      learnShown = next || null;
      if (!next) { learnBox.hidden = true; return; }
      learnBox.innerHTML = '<span><b>' + esc(t("The sieve learned from your ratings:")) + "</b> " + esc(next.text) + "</span>" +
        '<span class="learn-actions"><button type="button" class="primary" data-learn="apply">' + esc(t("Apply")) + "</button>" +
        '<a class="button" href="/board/preferences">' + esc(t("See the detail")) + "</a>" +
        '<button type="button" data-learn="dismiss">' + esc(t("No thanks")) + "</button></span>";
      learnBox.hidden = false;
  };
  if (window.TJCache) {
    window.TJCache.fetchJSON("learn", "/board/api/preferences/suggestions", show)
      .catch(function () { show({ suggestions: [] }); });
    return;
  }
  fetch("/board/api/preferences/suggestions", { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : { suggestions: [] }; })
    .then(show)
    .catch(function () { learnBox.hidden = true; });
}
if (learnBox) {
  learnBox.addEventListener("click", function (e) {
    var b = e.target.closest("[data-learn]");
    if (!b || !learnShown) return;
    if (b.getAttribute("data-learn") === "dismiss") {
      try { window.localStorage.setItem(learnKey(learnShown.change), "1"); } catch (err) { /* this page only */ }
      learnBox.hidden = true;
      return;
    }
    b.disabled = true;
    post("/preferences/suggestions/apply", { change: learnShown.change })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        flash(t("Applied: the scores follow tonight."));
        loadLearning();
      })
      .catch(function (err) { b.disabled = false; flash(t("Not applied ({error}).", { error: err.message })); });
  });
  loadLearning();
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
