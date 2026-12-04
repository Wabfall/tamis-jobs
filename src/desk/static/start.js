"use strict";

/* The first-run questionnaire. It edits the same document as My
   expectations (GET then PUT /board/api/preferences), one choice per screen;
   a CV, when the instance reads them (the Pro `cv_import` feature), fills
   the screens first and the reader only adjusts. Each change asks the
   preview how many offers the choices keep. */
(function () {
  var API = "/board/api/preferences";
  var box = document.getElementById("step");
  var doc = null, opts = null, zonePlaces = {}, canReadCv = false, mailWays = {};
  var guessed = { jobs: [], levels: [], stack: [] };
  var cvRead = null;           // what the CV said, for the screens' notes
  var step = 0, saving = false;
  var preview = null, previewTimer = null, previewSerial = 0, previewOff = false;
  var STEPS = 6;

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function pressed(on) { return ' aria-pressed="' + (on ? "true" : "false") + '"'; }
  function has(list, x) { return (list || []).indexOf(x) >= 0; }
  function toggle(list, x) {
    var i = list.indexOf(x);
    if (i >= 0) list.splice(i, 1); else list.push(x);
  }
  var sparkle = '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m12 4 2.2 5.8L20 12l-5.8 2.2L12 20l-2.2-5.8L4 12l5.8-2.2L12 4Z"/></svg>';
  function flash(message) {
    var el = document.getElementById("flash");
    el.textContent = message; el.hidden = false;
    clearTimeout(flash.timer);
    flash.timer = setTimeout(function () { el.hidden = true; }, 6000);
  }

  /* ---------- the preview ---------- */

  function askPreview() {
    if (previewOff) return;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(function () {
      var serial = ++previewSerial;
      fetch(API + "/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(doc) })
        .then(function (r) {
          if (r.status === 503) { previewOff = true; return null; }
          return r.ok ? r.json() : null;
        })
        .then(function (p) {
          if (serial !== previewSerial || !p) return;
          preview = p;
          paintYield();
        })
        .catch(function () { /* the count is a bonus */ });
    }, 350);
  }
  function yieldText() {
    if (!preview) return "";
    return t("With these choices: {kept} offers · {nuggets} nuggets", { kept: "\u0001", nuggets: "\u0002" })
      .replace("\u0001", "<b>" + esc(preview.kept) + "</b>")
      .replace("\u0002", '<b class="gold">' + esc(preview.alert) + "</b>");
  }
  function paintYield() {
    var line = document.getElementById("yield-line");
    if (line) line.innerHTML = yieldText();
    var big = document.getElementById("yield-big");
    if (big && preview) {
      big.innerHTML = "<span>" + esc(t("Of the offers read lately,")) + "</span><b>" + esc(preview.kept) + "</b><span>" +
        esc(t("go through your sieve, of which")) + '</span><b class="gold">' + esc(preview.alert) + "</b><span>" + esc(t("nuggets.")) + "</span>";
    }
  }

  /* ---------- the screens ---------- */

  function head(eyebrow, title, lead) {
    return '<div><p class="eyebrow">' + esc(eyebrow) + "</p><h1>" + esc(title) + "</h1></div>" +
      (lead ? '<p class="ob-lead">' + esc(lead) + "</p>" : "");
  }
  function read(text) { return '<p class="ob-read">' + sparkle + "<span>" + esc(text) + "</span></p>"; }
  function foot(next, nextLabel) {
    return '<div class="ob-foot">' +
      (step > 0 ? '<button type="button" class="ghost" data-go="' + (step - 1) + '">' + esc(t("← Back")) + "</button>" : "<span></span>") +
      '<span class="yield-line" id="yield-line" role="status">' + yieldText() + "</span>" +
      '<button type="button" class="primary" data-go="' + next + '">' + esc(nextLabel || t("That's it, continue")) + "</button></div>";
  }

  function screenCv() {
    var html = head(t("Welcome"), canReadCv ? t("Let's start with your CV.") : t("Five questions, two minutes."),
      canReadCv ? t("Drop it: we draw a first idea of what you look for, your experience and your places. The next screens come filled in; you only adjust.")
                : t("Answer roughly: everything can be refined later in My expectations, and your ratings teach the sieve the rest."));
    if (canReadCv) {
      html += '<label class="drop" for="cv-file" id="drop">' +
        '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="5" y="3" width="14" height="18" rx="2.5"/><path d="M9 8h6M9 12h6M9 16h3M16.5 15.5v5m-2.5-2.5 2.5-2.5 2.5 2.5"/></svg>' +
        "<strong>" + esc(cvRead ? t("CV read: the next screens are filled in") : t("Drop your CV here")) + "</strong>" +
        "<span>" + esc(t("PDF or LinkedIn export, 5 MB at most")) + "</span>" +
        '<span class="button primary" id="cv-button">' + esc(t("Choose a file")) + "</span>" +
        '<input id="cv-file" type="file" accept="application/pdf,.pdf,.zip" class="vh" hidden></label>' +
        '<p class="muted" style="margin:0;font-size:13px">' + esc(t("The model reads your CV to fill these screens. Nothing is saved before you have checked everything.")) + "</p>";
    }
    return html + foot(1, canReadCv && !cvRead ? t("No CV at hand? Answer by hand") : null);
  }

  function screenJobs() {
    var suggested = guessed.jobs.length ? guessed.jobs : doc.jobs.slice();
    var shown = suggested.slice();
    doc.jobs.forEach(function (id) { if (!has(shown, id)) shown.push(id); });
    var byId = {};
    opts.jobs.forEach(function (j) { byId[j.id] = j; });
    var html = head(t("The job"), t("Which job are you aiming for?"));
    if (guessed.jobs.length) html += read(t("Read in your CV: we ticked what fits best; untick what does not tempt you."));
    html += '<div class="choice-grid" role="group" aria-label="' + esc(t("Jobs")) + '">' + shown.filter(function (id) { return byId[id]; }).map(function (id) {
      return '<button type="button" class="choice" data-job="' + esc(id) + '"' + pressed(has(doc.jobs, id)) + '><span class="tick" aria-hidden="true">✓</span><span><b>' +
        esc(byId[id].label) + "</b>" + (has(guessed.jobs, id) ? "<small>" + esc(t("guessed from your CV")) + "</small>" : "") + "</span></button>";
    }).join("") + "</div>" +
      '<div class="ob-block"><label class="lab" for="job-search">' + esc(t("Another job?")) + '</label><input id="job-search" type="search" placeholder="' + esc(t("Data analyst, product manager…")) + '" autocomplete="off">' +
      '<div class="results" id="job-results"></div></div>';
    return html + foot(2);
  }

  function screenLevel() {
    var html = head(t("Your experience"), t("Where are you at?"));
    if (doc.years_experience) html += read(t("We count about {n} years of experience. The levels below follow; the others will not go through.", { n: doc.years_experience }));
    html += '<div class="ob-block"><span class="lab">' + esc(t("The job levels that suit you")) + ' <span class="muted">' + esc(t("several possible")) + "</span></span>" +
      '<div class="picks" role="group" aria-label="' + esc(t("Levels")) + '">' + Object.keys(opts.levels).map(function (code) {
        return '<button type="button" class="pick" data-level="' + code + '"' + pressed(has(doc.levels, code)) + ">" +
          (has(guessed.levels, code) ? '<span class="g" aria-hidden="true"></span>' : "") + esc(opts.levels[code]) + "</button>";
      }).join("") + "</div></div>";
    html += '<div class="ob-block"><span class="lab">' + esc(t("Your stack")) + (guessed.stack.length ? ' <span class="muted">' + esc(t("found in your CV, tap to remove")) + "</span>" : "") + "</span>" +
      '<div class="token-list">' + doc.stack_known.map(function (s) {
        return '<span class="token">' + esc(s) + '<button type="button" data-unstack="' + esc(s) + '" aria-label="' + esc(t("Remove {name}", { name: s })) + '">×</button></span>';
      }).join("") + "</div>" +
      '<form class="add-row" id="stack-form"><label class="vh" for="stack-add">' + esc(t("Add a technology")) + '</label><input id="stack-add" placeholder="' + esc(t("Python, SQL, dbt…")) + '"><button type="submit">' + esc(t("Add")) + "</button></form></div>";
    var cdi = has(doc.contracts, "cdi");
    html += '<div class="ob-block"><span class="lab">' + esc(t("Contract")) + "</span>" +
      '<div class="range-row"><div class="picks" role="group" aria-label="' + esc(t("Contract")) + '">' +
      '<button type="button" class="pick" data-contract="cdi"' + pressed(cdi) + ">" + esc(t("Permanent")) + "</button>" +
      '<button type="button" class="pick" data-contract="freelance"' + pressed(has(doc.contracts, "freelance")) + ">" + esc(t("Freelance mission")) + "</button></div>" +
      (cdi ? '<label for="salary" class="muted">' + esc(t("Permanent: at least")) + '</label><input id="salary" inputmode="numeric" value="' +
        (doc.min_salary_cdi ? Math.round(doc.min_salary_cdi / 1000) : "") + '" placeholder="45"><span class="muted">' + esc(t("k€ gross a year")) + "</span>" : "") +
      "</div></div>";
    return html + foot(3);
  }

  var PRIORITIES = [["excluded", t("Excluded")], ["0", t("zone|Possible")], ["10", t("zone|Preferred")], ["20", t("Top priority")]];
  var RADII = [0, 15, 30, 50, 100];
  var ZMODES = [["onsite", t("On site")], ["hybrid", t("Hybrid")], ["remote", t("Full remote")]];
  function zonePriority(z) { return z.excluded ? "excluded" : String(z.bonus >= 20 ? 20 : z.bonus >= 10 ? 10 : 0); }
  function screenPlaces() {
    var html = head(t("Places"), t("Where do you want to work?"));
    html += '<div class="ob-block"><span class="lab">' + esc(t("Countries")) + '</span><div class="picks" role="group" aria-label="' + esc(t("Countries")) + '">' +
      Object.keys(opts.countries).map(function (code) {
        return '<button type="button" class="pick" data-country="' + code + '"' + pressed(has(doc.countries, code)) + ">" + esc(opts.countries[code].label) + "</button>";
      }).join("") + "</div></div>";
    html += '<div class="ob-block"><span class="lab">' + esc(t("Your areas")) + ' <span class="muted">' + esc(t("the most precise wins: a city can be an exception to its region")) + "</span></span>" +
      '<div class="zones">' + doc.zones.map(function (z, i) {
        var place = zonePlaces[z.place] || { label: z.place, kind: "" };
        var prio = zonePriority(z);
        return '<div class="zone' + (z.excluded ? " off" : "") + '"><div class="zone-head"><strong>' + esc(place.label) + "</strong>" +
          '<button type="button" class="remove" data-unzone="' + i + '">' + esc(t("Remove")) + "</button></div>" +
          '<div class="zone-line"><span>' + esc(t("Priority")) + '</span><div class="picks" role="group" aria-label="' + esc(t("Priority for {name}", { name: place.label })) + '">' +
          PRIORITIES.map(function (p) { return '<button type="button" class="pick sm" data-prio="' + i + ":" + p[0] + '"' + pressed(prio === p[0]) + ">" + esc(p[1]) + "</button>"; }).join("") + "</div></div>" +
          (!z.excluded ? '<div class="zone-line"><span>' + esc(t("Accepted here")) + '</span><div class="picks" role="group" aria-label="' + esc(t("Work modes accepted in {name}", { name: place.label })) + '">' +
            ZMODES.map(function (m) { return '<button type="button" class="pick sm" data-zmode="' + i + ":" + m[0] + '"' + pressed(!z.modes || z.modes.indexOf(m[0]) >= 0) + ">" + esc(m[1]) + "</button>"; }).join("") + "</div></div>" : "") +
          (place.kind === "city" && !z.excluded ? '<div class="zone-line"><span>' + esc(t("Around the city")) + '</span><div class="picks" role="group" aria-label="' + esc(t("Radius around {name}", { name: place.label })) + '">' +
            RADII.map(function (km) { return '<button type="button" class="pick sm" data-radius="' + i + ":" + km + '"' + pressed((z.radius_km || 0) === km) + ">" + esc(km ? km + " km" : t("The city only")) + "</button>"; }).join("") + "</div></div>" : "") +
          "</div>";
      }).join("") + "</div>" +
      '<div class="add-row"><label class="vh" for="zone-search">' + esc(t("Add an area")) + '</label><input id="zone-search" type="search" autocomplete="off" placeholder="' + esc(t("City, department, region or country…")) + '"></div>' +
      '<div class="results" id="zone-results"></div></div>';
    var elsewhere = !doc.zones_only ? "yes" : (doc.remote === "refused" ? "never" : "remote");
    html += '<div class="ob-block"><span class="lab">' + esc(t("And elsewhere, outside these areas?")) + '</span><div class="big-seg" role="group" aria-label="' + esc(t("Outside your areas")) + '">' +
      [["never", t("Never"), t("only my areas")], ["remote", t("In full remote"), t("and offers saying only “France” or “remote”")], ["yes", t("Yes, if the offer is good"), t("without an area bonus")]].map(function (o) {
        return '<button type="button" data-elsewhere="' + o[0] + '"' + pressed(elsewhere === o[0]) + "><b>" + esc(o[1]) + "</b><small>" + esc(o[2]) + "</small></button>";
      }).join("") + "</div></div>";
    return html + foot(4);
  }

  function screenLikes() {
    var html = head(t("Optional"), t("What do you like?"), t("A sector or a company you like brings its offers up. Nothing is set aside if you tick nothing."));
    html += '<div class="ob-block"><span class="lab">' + esc(t("Sectors")) + '</span><div class="picks" role="group" aria-label="' + esc(t("Sectors")) + '">' +
      Object.keys(opts.sectors).map(function (code) {
        return '<button type="button" class="pick" data-sector="' + code + '"' + pressed(doc.passion_sectors[code] > 0) + ">" + esc(opts.sectors[code]) + "</button>";
      }).join("") + "</div></div>";
    html += '<div class="ob-block"><span class="lab">' + esc(t("Companies you would like to join?")) + '</span><div class="token-list">' +
      Object.keys(doc.companies_liked).map(function (name) {
        return '<span class="token">' + esc(name) + '<button type="button" data-unlike="' + esc(name) + '" aria-label="' + esc(t("Remove {name}", { name: name })) + '">×</button></span>';
      }).join("") + '</div><form class="add-row" id="like-form"><label class="vh" for="like-add">' + esc(t("Add a company")) + '</label><input id="like-add" placeholder="' + esc(t("A company")) + '"><button type="submit">' + esc(t("Add")) + "</button></form></div>";
    html += '<div class="ob-block"><span class="lab">' + esc(t("A company you would rather avoid?")) + ' <span class="muted">' + esc(t("its offers will not go through")) + '</span></span><div class="token-list">' +
      doc.companies_blocked.map(function (name) {
        return '<span class="token">' + esc(name) + '<button type="button" data-unblock="' + esc(name) + '" aria-label="' + esc(t("Remove {name}", { name: name })) + '">×</button></span>';
      }).join("") + '</div><form class="add-row" id="block-form"><label class="vh" for="block-add">' + esc(t("Add a company to avoid")) + '</label><input id="block-add" placeholder="' + esc(t("Your current employer, for instance")) + '"><button type="submit">' + esc(t("Add")) + "</button></form></div>";
    return html + foot(5, t("See the result"));
  }

  function screenDone() {
    var labels = {};
    opts.jobs.forEach(function (j) { labels[j.id] = j.label; });
    var names = function (list, map) { return list.map(function (x) { return map[x] || x; }).join(", ") || "—"; };
    var zones = doc.zones.filter(function (z) { return !z.excluded; }).map(function (z) { return (zonePlaces[z.place] || { label: z.place }).label; }).join(", ");
    var rows = [
      [t("Job"), names(doc.jobs, labels), 1],
      [t("Level"), names(doc.levels, opts.levels) + (doc.stack_known.length ? " · " + doc.stack_known.slice(0, 6).join(", ") : ""), 2],
      [t("Contract"), doc.contracts.map(function (c) { return c === "cdi" ? t("Permanent") : t("Freelance mission"); }).join(", ") +
        (doc.min_salary_cdi ? " · " + t("from {n} k€", { n: Math.round(doc.min_salary_cdi / 1000) }) : ""), 2],
      [t("Places"), zones || names(doc.countries, Object.fromEntries(Object.keys(opts.countries).map(function (c) { return [c, opts.countries[c].label]; }))), 3],
      [t("What you like"), names(Object.keys(doc.passion_sectors).filter(function (k) { return doc.passion_sectors[k] > 0; }), opts.sectors) +
        (Object.keys(doc.companies_liked).length ? " · " + Object.keys(doc.companies_liked).join(", ") : ""), 4]
    ];
    return head(t("Ready"), t("Your sieve is set.")) +
      '<p class="yield" id="yield-big" role="status">' + esc(t("Counting the offers that go through…")) + "</p>" +
      '<dl class="recap">' + rows.map(function (r) {
        return "<div><dt>" + esc(r[0]) + "</dt><dd>" + esc(r[1]) + '</dd><button type="button" data-go="' + r[2] + '">' + esc(t("edit")) + "</button></div>";
      }).join("") + "</dl>" +
      '<p class="h3" style="margin:0">' + esc(t("Optional, can be set later in My account")) + "</p>" +
      '<div class="option-card"><div><strong>' + esc(t("Get the nuggets on Telegram")) + "</strong><p>" + esc(t("One message a day, to rate from 1 to 5 on your phone.")) + '</p></div><button type="button" data-then="/board/account">' + esc(t("Link Telegram")) + "</button></div>" +
      mailCard() +
      '<p class="muted" style="margin:0;font-size:13px">' + esc(t("Later, My expectations lets you refine the details: weights, words to exclude, a radius per city. And every rating you give teaches the sieve what you like.")) + "</p>" +
      '<p class="ob-error" id="save-error" hidden></p>' +
      '<div class="ob-foot"><button type="button" class="ghost" data-go="4">' + esc(t("← Back")) + '</button><span></span><button type="button" class="primary" id="save">' + esc(t("Save and see my offers")) + "</button></div>";
  }

  var SCREENS = [screenCv, screenJobs, screenLevel, screenPlaces, screenLikes, screenDone];
  function paint(focus) {
    box.innerHTML = SCREENS[step]();
    document.getElementById("dots").innerHTML = Array.from({ length: STEPS - 1 }, function (_, i) { return '<i class="' + (i < Math.min(step + 1, STEPS - 1) ? "on" : "") + '"></i>'; }).join("");
    document.getElementById("step-count").textContent = step < STEPS - 1 ? t("{at} of {total}", { at: step + 1, total: STEPS - 1 }) : t("done");
    paintYield();
    if (focus) { box.focus(); window.scrollTo(0, 0); }
  }
  function go(n) {
    step = Math.max(0, Math.min(STEPS - 1, n));
    paint(true);
    askPreview();
  }

  /* ---------- the CV ---------- */

  function guessLevels(years) {
    if (!years) return [];
    if (years < 2) return ["junior"];
    if (years < 5) return ["junior", "confirme"];
    if (years < 8) return ["confirme", "senior"];
    return ["senior"];
  }
  function readCv(file) {
    if (!file) return;
    var drop = document.getElementById("drop");
    if (drop) drop.querySelector("strong").textContent = t("Reading your CV…");
    var body = new FormData();
    body.append("file", file);
    fetch(API + "/cv", { method: "POST", body: body })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.d.message || t("The CV could not be read."));
        var p = res.d.proposal || {};
        cvRead = p;
        if (p.jobs && p.jobs.length) { guessed.jobs = p.jobs.slice(); doc.jobs = p.jobs.slice(); }
        if (p.stack_known) {
          guessed.stack = p.stack_known.slice();
          p.stack_known.forEach(function (s) { if (!has(doc.stack_known, s)) doc.stack_known.push(s); });
        }
        if (p.years_experience) {
          doc.years_experience = p.years_experience;
          if (!doc.levels.length) { guessed.levels = guessLevels(p.years_experience); doc.levels = guessed.levels.slice(); }
        }
        if (p.languages) doc.languages = p.languages;
        if (p.profile_details) doc.profile_details = Object.assign({}, doc.profile_details || {}, p.profile_details);
        go(1);
      })
      .catch(function (e) {
        flash(e.message + " " + t("You can answer by hand."));
        paint(false);
      });
  }

  /* ---------- events ---------- */

  box.addEventListener("click", function (e) {
    var b = e.target.closest("button, [data-go]");
    if (!b) return;
    var d = b.dataset;
    if (d.go !== undefined) { go(Number(d.go)); return; }
    if (d.job) toggle(doc.jobs, d.job);
    else if (d.level) { toggle(doc.levels, d.level); var at = doc.excluded_levels.indexOf(d.level); if (at >= 0) doc.excluded_levels.splice(at, 1); }
    else if (d.unstack) toggle(doc.stack_known, d.unstack);
    else if (d.contract) { toggle(doc.contracts, d.contract); if (!doc.contracts.length) doc.contracts.push(d.contract === "cdi" ? "freelance" : "cdi"); }
    else if (d.country) { toggle(doc.countries, d.country); if (!doc.countries.length) doc.countries.push(d.country); }
    else if (d.unzone) doc.zones.splice(Number(d.unzone), 1);
    else if (d.prio) {
      var pz = d.prio.split(":"), zone = doc.zones[Number(pz[0])];
      zone.excluded = pz[1] === "excluded";
      if (!zone.excluded) zone.bonus = Number(pz[1]);
    }
    else if (d.radius) { var rz = d.radius.split(":"); doc.zones[Number(rz[0])].radius_km = Number(rz[1]); }
    else if (d.zmode) {
      var mz = d.zmode.split(":"), mzone = doc.zones[Number(mz[0])];
      var all = ZMODES.map(function (m) { return m[0]; });
      var now = (mzone.modes || all).slice(), at = now.indexOf(mz[1]);
      if (at >= 0) { if (now.length > 1) now.splice(at, 1); } else now.push(mz[1]);
      if (now.length === all.length) delete mzone.modes;
      else mzone.modes = all.filter(function (x) { return now.indexOf(x) >= 0; });
    }
    else if (d.elsewhere) {
      doc.zones_only = d.elsewhere !== "yes";
      doc.remote = d.elsewhere === "never" ? "refused" : "accepted";
    }
    else if (d.sector) doc.passion_sectors[d.sector] = doc.passion_sectors[d.sector] > 0 ? 0 : 4;
    else if (d.unlike) delete doc.companies_liked[d.unlike];
    else if (d.unblock) toggle(doc.companies_blocked, d.unblock);
    else if (d.addJob) { if (!has(doc.jobs, d.addJob)) doc.jobs.push(d.addJob); }
    else if (d.addZone) {
      var place = JSON.parse(d.addZone);
      zonePlaces[place.id] = place;
      if (!doc.zones.some(function (z) { return z.place === place.id; })) {
        doc.zones.push({ place: place.id, radius_km: place.kind === "city" ? 30 : 0, bonus: 10, excluded: false });
      }
    }
    else if (b.id === "save") { save(); return; }
    else if (d.then) { save(d.then); return; }
    else return;
    paint(false);
    askPreview();
  });
  box.addEventListener("change", function (e) {
    if (e.target.id === "cv-file") readCv(e.target.files[0]);
    if (e.target.id === "salary") {
      var k = parseInt(e.target.value, 10);
      doc.min_salary_cdi = k > 0 ? k * 1000 : null;
      askPreview();
    }
  });
  box.addEventListener("dragover", function (e) { var drop = e.target.closest(".drop"); if (drop) { e.preventDefault(); drop.classList.add("over"); } });
  box.addEventListener("dragleave", function (e) { var drop = e.target.closest(".drop"); if (drop) drop.classList.remove("over"); });
  box.addEventListener("drop", function (e) {
    var drop = e.target.closest(".drop");
    if (!drop) return;
    e.preventDefault();
    readCv(e.dataTransfer.files[0]);
  });
  box.addEventListener("submit", function (e) {
    e.preventDefault();
    var input = e.target.querySelector("input");
    var value = (input.value || "").trim();
    if (!value) return;
    if (e.target.id === "stack-form" && !has(doc.stack_known, value)) doc.stack_known.push(value);
    if (e.target.id === "like-form") doc.companies_liked[value] = 10;
    if (e.target.id === "block-form" && !has(doc.companies_blocked, value)) doc.companies_blocked.push(value);
    paint(false);
    askPreview();
    var again = document.getElementById(input.id);
    if (again) again.focus();
  });
  var searchTimer = null;
  box.addEventListener("input", function (e) {
    var id = e.target.id;
    if (id === "job-search") {
      var q = e.target.value.trim().toLowerCase();
      var found = q.length < 2 ? [] : opts.jobs.filter(function (j) {
        return !has(doc.jobs, j.id) && (j.label.toLowerCase().indexOf(q) >= 0 || (j.search || []).some(function (s) { return s.indexOf(q) >= 0; }));
      }).slice(0, 8);
      document.getElementById("job-results").innerHTML = found.map(function (j) {
        return '<button type="button" class="pick sm" data-add-job="' + esc(j.id) + '">+ ' + esc(j.label) + "</button>";
      }).join("");
    }
    if (id === "zone-search") {
      var term = e.target.value.trim();
      clearTimeout(searchTimer);
      if (term.length < 2) { document.getElementById("zone-results").innerHTML = ""; return; }
      searchTimer = setTimeout(function () {
        fetch("/board/api/places?limit=8&q=" + encodeURIComponent(term), { headers: { Accept: "application/json" } })
          .then(function (r) { return r.ok ? r.json() : { places: [] }; })
          .then(function (d) {
            var list = document.getElementById("zone-results");
            if (!list) return;
            list.innerHTML = d.places.map(function (p) {
              return "<button type=\"button\" class=\"pick sm\" data-add-zone='" + esc(JSON.stringify(p)) + "'>+ " + esc(p.label) + "</button>";
            }).join("");
          });
      }, 200);
    }
  });

  // Email: one button per provider this server can sign in to; the answers
  // are saved first (`data-then`), then the browser goes to the consent.
  function mailCard() {
    var ways = [];
    if (mailWays.google) ways.push(["/board/account/gmail/connect", t("Sign in with Google")]);
    if (mailWays.microsoft) ways.push(["/board/account/microsoft/connect", t("Sign in with Microsoft")]);
    if (mailWays.other) ways.push(["/board/account#imap-block", t("Another box")]);
    if (!ways.length) return "";
    return '<div class="option-card"><div><strong>' + esc(t("Follow your applications by email")) + "</strong><p>" +
      esc(t("Acknowledgements, interview invitations and refusals move your workbench on their own. Read-only; the emails' text is never kept.")) + "</p></div>" +
      ways.map(function (w, i) {
        return '<button type="button"' + (i === 0 ? ' class="primary"' : "") + ' data-then="' + esc(w[0]) + '">' + esc(w[1]) + "</button>";
      }).join("") + "</div>";
  }

  function save(next) {
    if (saving) return;
    saving = true;
    var button = document.getElementById("save");
    button.disabled = true;
    fetch(API, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(doc) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.d.message || t("Not saved."));
        window.location.href = next || "/board";
      })
      .catch(function (e) {
        var error = document.getElementById("save-error");
        error.textContent = e.message;
        error.hidden = false;
      })
      .then(function () { saving = false; if (button) button.disabled = false; });
  }

  /* ---------- start ---------- */

  Promise.all([
    fetch(API, { headers: { Accept: "application/json" } }).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }),
    fetch("/board/api/me", { headers: { Accept: "application/json" } }).then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; }),
    fetch("/board/api/account", { headers: { Accept: "application/json" } }).then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; })
  ]).then(function (got) {
    var acc = got[2] || {};
    mailWays = { google: !!(acc.gmail && acc.gmail.available), microsoft: !!(acc.imap && acc.imap.microsoft),
                 other: !!(acc.imap && acc.imap.available) };
    doc = got[0].preferences;
    opts = got[0].options;
    zonePlaces = got[0].zone_places || {};
    doc.jobs = doc.jobs || []; doc.levels = doc.levels || []; doc.excluded_levels = doc.excluded_levels || [];
    doc.stack_known = doc.stack_known || []; doc.contracts = doc.contracts || ["cdi"]; doc.countries = doc.countries || ["FR"];
    doc.zones = doc.zones || []; doc.passion_sectors = doc.passion_sectors || {}; doc.companies_liked = doc.companies_liked || {};
    doc.companies_blocked = doc.companies_blocked || [];
    canReadCv = (got[1].features || []).indexOf("cv_import") >= 0;
    paint(false);
    askPreview();
  }).catch(function (e) {
    box.textContent = t("Could not read your expectations: {error}", { error: e.message });
  });
})();
