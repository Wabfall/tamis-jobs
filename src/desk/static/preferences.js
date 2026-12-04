"use strict";

// The "My expectations" page. No framework: the page reads
// /board/api/preferences, fills the fields marked `data-field`, and sends the
// whole object back on PUT. The server is the only authority: it validates,
// and its message is shown as is, next to the field it names.
//
// Simple fields live in the DOM (`data-kind`: int, text, words...). The
// editors — jobs, custom jobs, zones, sectors, companies — keep their state
// here (`state`): the DOM is only its rendering, and `collect` reads the
// state. Every change restarts the preview (`changed`), which sends the
// current form to /preview without saving anything.

var API = "/board/api/preferences";
var PREVIEW_API = "/board/api/preferences/preview";
var PLACES_API = "/board/api/places";
var COMPANIES_API = "/board/api/companies";
var LOGIN = "/board/login?next=/board/preferences";
// The fields with no control on the page, copied from the loaded document:
// PUT replaces everything, and a missing field would fall back to its
// default.
var CARRIED = ["schema_version", "companies_watch"];
var STEPS = ["jobs", "profile", "places", "terms", "passions", "notify"];
var PREVIEW_DELAY_MS = 600;

var options = null;
var loaded = null;
var dirty = false;
var saving = false;
var hasSavedPreferences = false;
var snapshot = null;
var tokenEditors = {};
var zoneCombo = null;
var placeKind = "";
var current = "jobs";
var state = {
  families: {},     // code -> wanted | tolerated | excluded
  jobs: [],         // catalogue ids
  custom: [],       // {label, keywords, family}
  zones: [],        // {place, radius_km, bonus, excluded}
  sectors: {},      // code -> importance 0..5
  liked: [],        // {name, bonus}
  blocked: [],      // names
  skillLevels: {},
  profile: {},
  remoteCountries: []
};
// The places the page knows, by id: those of the loaded zones
// (`zone_places`) and those the autocompletion offered.
var placeInfo = {};
var companySuggestions = [];

function $(id) { return document.getElementById(id); }

var el = {
  form: $("prefs-form"),
  ceiling: $("ceiling"),
  essentials: $("essentials"),
  error: $("error"),
  save: $("save"),
  families: $("families"),
  jobs: $("jobs"),
  jobsEmpty: $("jobs-empty"),
  custom: $("custom-jobs"),
  zones: $("zones"),
  sectors: $("sectors"),
  sectorPicks: $("sector-picks"),
  liked: $("companies-liked"),
  blocked: $("companies-blocked"),
  preview: $("preview"),
  previewBody: $("preview-body"),
  fields: $("preferences-fields"),
  dirty: $("dirty-status"),
  reset: $("reset")
};

function all(selector, root) {
  return Array.prototype.slice.call((root || el.form).querySelectorAll(selector));
}

function make(tag, attrs, text) {
  var node = document.createElement(tag);
  Object.keys(attrs || {}).forEach(function (name) {
    if (name === "className") { node.className = attrs[name]; }
    else { node.setAttribute(name, attrs[name]); }
  });
  if (text != null) { node.textContent = text; }
  return node;
}

function button(text, className, onClick) {
  var b = make("button", { type: "button", className: className || "" }, text);
  b.addEventListener("click", onClick);
  return b;
}

function words(text) {
  return String(text || "").split(",")
    .map(function (w) { return w.trim(); })
    .filter(function (w) { return w.length > 0; });
}

// Lowercase, no accents: the same form as `taxonomy.fold`.
function fold(text) {
  return String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .toLowerCase().replace(/\s+/g, " ").trim();
}

// --- autocompletion ------------------------------------------------------------
// One field, one list. `source(q, done)` returns {label, hint, group} items,
// `pick` receives the chosen one. Arrows, Enter and Escape on the keyboard;
// the mouse picks on `mousedown`, before the field loses focus.

function combo(input, list, source, pick, commit) {
  var items = [], active = -1, timer = null, asked = 0;
  function close() {
    ++asked;
    clearTimeout(timer);
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  }
  function highlight(index) {
    active = index;
    input.removeAttribute("aria-activedescendant");
    all('[role="option"]', list).forEach(function (option, i) {
      option.setAttribute("aria-selected", i === index ? "true" : "false");
      if (i === index) {
        input.setAttribute("aria-activedescendant", option.id);
        option.scrollIntoView({ block: "nearest" });
      }
    });
  }
  function choose(item) {
    close();
    input.value = "";
    items = [];
    pick(item);
  }
  function message(text) {
    list.replaceChildren(make("li", { className: "none", role: "presentation" }, text));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }
  function render(found, error) {
    items = found;
    list.innerHTML = "";
    var group = null;
    if (error) { list.appendChild(make("li", { className: "none", role: "presentation" }, error)); }
    if (!items.length && !error) {
      list.appendChild(make("li", { className: "none", role: "presentation" }, t("No result. Try another term or a wider area.")));
    }
    items.forEach(function (item, i) {
      if (item.group && item.group !== group) {
        group = item.group;
        list.appendChild(make("li", { className: "group", role: "presentation" }, group));
      }
      var option = make("li", { role: "option", id: list.id + "-" + i, "aria-selected": "false" });
      var text = make("span", { className: "option-label" }, item.label);
      if (item.hint) { text.appendChild(make("small", null, item.hint)); }
      option.appendChild(text);
      option.appendChild(make("span", { className: "option-add", "aria-hidden": "true" }, "+"));
      option.addEventListener("mousedown", function (event) { event.preventDefault(); });
      option.addEventListener("click", function () { choose(item); input.focus(); });
      list.appendChild(option);
    });
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    highlight(-1);
  }
  function ask() {
    if (!options || el.fields.disabled || document.activeElement !== input) { return; }
    var q = input.value.trim(), ticket = ++asked;
    items = []; active = -1;
    input.removeAttribute("aria-activedescendant");
    message(t("Searching…"));
    source(q, function (found, error) {
      if (ticket === asked && document.activeElement === input && input.value.trim() === q) { render(found, error); }
    });
  }
  input.addEventListener("input", function () {
    close();
    timer = setTimeout(ask, 120);
  });
  input.addEventListener("focus", ask);
  input.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) { ask(); return; }
      var step = event.key === "ArrowDown" ? 1 : -1;
      highlight(Math.max(0, Math.min(items.length - 1, active + step)));
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (commit && active < 0) { commit(); }
      else if (!list.hidden && items.length) {
        // A free entry is preferred until the user highlights a suggestion.
        var free = items.filter(function (item) { return item.free; })[0];
        choose(active >= 0 ? items[active] : (free || items[0]));
      }
    } else if (event.key === "Escape") { event.preventDefault(); close(); }
  });
  input.addEventListener("blur", close);
  return { refresh: ask, close: close };
}

function fetchJson(url, done, empty) {
  fetch(url, { headers: { Accept: "application/json" } })
    .then(function (response) {
      if (response.status === 401) { window.location = LOGIN; throw new Error(t("Session expired.")); }
      if (!response.ok) { throw new Error(t("Suggestions unavailable. Try again in a moment.")); }
      return response.json();
    }).then(function (body) { done(body); })
    .catch(function (error) { done(empty, error.message); });
}

// Editors keep persisted values verbatim on load. Aliases are used only
// for display and to prevent adding the same technology twice.
function technology(value) {
  return (options.technologies || []).filter(function (item) {
    return [item.value, item.label].concat(item.aliases).some(function (name) { return fold(name) === fold(value); });
  })[0];
}
function tokenKey(field, value) {
  var tech = field.indexOf("stack_") === 0 && technology(value);
  return tech ? tech.value : fold(value);
}
function tokenLabel(field, value) {
  if (field === "languages") {
    if (options.languages[value]) { return options.languages[value]; }
    try { return new Intl.DisplayNames([window.I18N.lang], { type: "language" }).of(value) || value; } catch (_) { return value; }
  }
  var tech = field.indexOf("stack_") === 0 && technology(value);
  return tech ? tech.label : value;
}
function stackCategories() {
  var families = state.jobs.map(function (id) { return (catalogJob(id) || {}).family; });
  var categories = [];
  // Category ids are the English names of `preferences_catalog`.
  if (families.some(function (f) { return ["data_eng", "analyse", "gouvernance"].indexOf(f) >= 0; })) { categories.push("Data", "Databases"); }
  if (families.some(function (f) { return ["science", "ml_eng", "ia_llm"].indexOf(f) >= 0; })) { categories.push("ML & AI", "Data"); }
  if (families.some(function (f) { return ["backend", "frontend", "fullstack", "mobile", "embarque", "architecture"].indexOf(f) >= 0; })) { categories.push("Languages", "Frameworks"); }
  if (families.indexOf("ops") >= 0) { categories.push("Cloud & infrastructure"); }
  if (families.some(function (f) { return ["qa_test", "securite"].indexOf(f) >= 0; })) { categories.push("Quality & security"); }
  if (families.some(function (f) { return ["produit", "design"].indexOf(f) >= 0; })) { categories.push("Product & design"); }
  return categories.length ? categories : ["Languages", "Data", "Cloud & infrastructure"];
}
function tokenSource(editor, q, done) {
  var field = editor.field, key = fold(q), found = [];
  function available(value) { return !editor.values.some(function (other) { return tokenKey(field, other) === tokenKey(field, value); }); }
  if (field.indexOf("stack_") === 0) {
    var category = $("stack-category").value, preferred = stackCategories();
    found = (options.technologies || []).filter(function (item) {
      return available(item.value) && (!category || category === item.category)
        && (!key || [item.label, item.value].concat(item.aliases).some(function (name) { return fold(name).indexOf(key) >= 0; }));
    }).sort(function (a, b) {
      var pa = preferred.indexOf(a.category), pb = preferred.indexOf(b.category);
      return (pa < 0 ? 99 : pa) - (pb < 0 ? 99 : pb) || t(a.category).localeCompare(t(b.category), window.I18N.locale());
    }).slice(0, 24).map(function (item) { return { label: item.label, value: item.value, group: t(item.category) }; });
  } else if (field === "languages") {
    found = Object.keys(options.languages).filter(function (code) {
      return available(code) && (!key || fold(options.languages[code]).indexOf(key) >= 0 || code === key);
    }).map(function (code) { return { label: options.languages[code], value: code }; });
  }
  if (q.trim() && available(q.trim()) && (field !== "languages" || /^[a-z]{2}$/i.test(q.trim()))) {
    var exact = field.indexOf("stack_") === 0 && technology(q.trim());
    if (!exact || !found.some(function (item) { return item.value === exact.value; })) {
      found.push({ label: t("Add “{value}”", { value: q.trim() }), value: exact ? exact.value : q.trim(), group: t("Custom entry"), free: true });
    }
  }
  done(found);
}
function renderTokens(editor) {
  var values = $(editor.id + "-values"), suggestions = $(editor.id + "-suggestions");
  values.innerHTML = "";
  editor.values.forEach(function (value, index) {
    var isSkill = editor.field.indexOf("stack_") === 0;
    var chip = make(isSkill ? "div" : "span", { className: isSkill ? "skill-row" : "token" });
    chip.appendChild(make("span", { className: "skill-name" }, tokenLabel(editor.field, value)));
    if (isSkill) {
      var levels = state.skillLevels[editor.field] || Object.create(null);
      var select = make("select", { "aria-label": t(editor.field === "stack_known" ? "Current level in {name}" : "Target level in {name}", { name: tokenLabel(editor.field, value) }) });
      select.appendChild(make("option", { value: "" }, t("Level not specified")));
      Object.keys(options.skill_levels).forEach(function (key) { select.appendChild(make("option", { value: key }, options.skill_levels[key])); });
      select.value = levels[value] || "";
      select.addEventListener("change", function () {
        state.skillLevels[editor.field] = state.skillLevels[editor.field] || Object.create(null);
        if (select.value) { state.skillLevels[editor.field][value] = select.value; }
        else { delete state.skillLevels[editor.field][value]; }
        changed();
      });
      chip.appendChild(select);
    }
    var remove = button("×", "token-remove", function () {
      editor.values.splice(index, 1);
      if (state.skillLevels[editor.field]) { delete state.skillLevels[editor.field][value]; }
      renderTokens(editor); editorChange(editor); $(editor.id).focus();
    });
    remove.setAttribute("aria-label", t("Remove {name}", { name: tokenLabel(editor.field, value) }));
    chip.appendChild(remove); values.appendChild(chip);
  });
  suggestions.innerHTML = "";
  var choices = editor.field.indexOf("stack_") === 0 ? [] :
    editor.field === "title_exclude" ? [] :
    editor.field === "languages" ? ["fr", "en", "es"] : [];
  if (editor.field.indexOf("stack_") === 0) {
    var categories = stackCategories(), category = $("stack-category").value;
    choices = (options.technologies || []).filter(function (item) {
      return category ? item.category === category : categories.indexOf(item.category) >= 0;
    }).map(function (item) { return item.value; });
  }
  choices = choices.filter(function (value) {
    return !editor.values.some(function (other) { return tokenKey(editor.field, other) === tokenKey(editor.field, value); });
  }).slice(0, 4);
  if (choices.length) { suggestions.appendChild(make("small", null, t("Suggestions"))); }
  choices.forEach(function (value) { suggestions.appendChild(button("+ " + tokenLabel(editor.field, value), "", function () { addToken(editor, value); })); });
}
function editorChange(editor) {
  if (editor.field === "_custom_keywords") { updateCustomPreview(); } else { if (editor.field === "title_exclude") { syncExclusionImport(); } changed(); }
}
function addToken(editor, value) {
  value = String(value || "").trim();
  if (!value || editor.values.some(function (other) { return tokenKey(editor.field, other) === tokenKey(editor.field, value); })) { return; }
  editor.values.push(value); renderTokens(editor); editorChange(editor);
}
function tokenDraft(editor) {
  var input = $(editor.id), text = input.value.trim();
  if (!text) { return; }
  words(text.replace(/\n/g, ",")).forEach(function (value) {
    var tech = editor.field.indexOf("stack_") === 0 && technology(value);
    if (editor.field === "languages") {
      var code = Object.keys(options.languages).filter(function (key) { return fold(options.languages[key]) === fold(value) || key === fold(value); })[0];
      value = code || value.toLowerCase();
    }
    addToken(editor, tech ? tech.value : value);
  });
  input.value = ""; editor.combo.close();
}
function buildTokenEditors() {
  all("[data-editor]").forEach(function (node) {
    var id = node.getAttribute("data-editor"), editor = { id: id, field: node.getAttribute("data-field") || node.getAttribute("data-token-field"), values: [] };
    tokenEditors[id] = editor;
    editor.combo = combo($(id), $(id + "-results"), function (q, done) { tokenSource(editor, q, done); }, function (item) { addToken(editor, item.value); }, function () { tokenDraft(editor); });
    $(id).addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.defaultPrevented) { event.preventDefault(); tokenDraft(editor); }
      if (event.key === "Backspace" && !$(id).value && editor.values.length) {
        event.preventDefault(); editor.values.pop(); renderTokens(editor); editorChange(editor);
      }
    });
    $(id).addEventListener("input", function () {
      if (/[,\n]/.test($(id).value)) { tokenDraft(editor); }
    });
    $(id).addEventListener("blur", function () { tokenDraft(editor); });
  });
}

// --- families and jobs -------------------------------------------------------------

var FAMILY_STATES = [["wanted", t("Wanted")], ["tolerated", t("Open to, with a penalty")], ["excluded", t("Excluded")]];

function familyLabel(code) { return options.family_labels[code] || code; }

function familySelect(code, onChange) {
  var select = make("select", { "data-family": code, "aria-label": t("Family {name}", { name: familyLabel(code) }) });
  FAMILY_STATES.forEach(function (choice) {
    select.appendChild(make("option", { value: choice[0] }, choice[1]));
  });
  select.value = state.families[code] || "tolerated";
  select.addEventListener("change", function () {
    state.families[code] = select.value;
    onChange();
  });
  return select;
}

function renderFamilies() {
  el.families.innerHTML = "";
  options.role_families.filter(function (code) { return fold(familyLabel(code)).indexOf(fold($("family-search").value)) >= 0; }).forEach(function (code) {
    var row = make("label", { className: "family" });
    row.appendChild(make("span", null, familyLabel(code)));
    row.appendChild(familySelect(code, function () { renderJobs(); renderCustom(); changed(); }));
    el.families.appendChild(row);
  });
}

function catalogJob(id) {
  return (options.jobs || []).filter(function (job) { return job.id === id; })[0];
}

// A job unfolds: its family and its status, what will be searched, what will
// be recognised in a title.
function pill(label, className, onRemove, fillBody) {
  var node = make("div", { className: "pill " + (className || "") });
  var head = make("div", { className: "pill-head" });
  var open = make("button", { type: "button", className: "open", "aria-expanded": "false" }, label);
  var body = make("div", { className: "pill-body" });
  body.hidden = true;
  open.addEventListener("click", function () {
    body.hidden = !body.hidden;
    open.setAttribute("aria-expanded", body.hidden ? "false" : "true");
  });
  head.appendChild(open);
  var remove = button("×", "remove", onRemove);
  remove.setAttribute("aria-label", t("Remove {name}", { name: label }));
  head.appendChild(remove);
  node.appendChild(head);
  fillBody(body);
  node.appendChild(body);
  return node;
}

function renderJobs() {
  el.jobs.innerHTML = "";
  state.jobs.forEach(function (id) {
    var job = catalogJob(id) || { id: id, label: id, family: "autre", search: [], match: [] };
    var node = pill(job.label, state.families[job.family] || "tolerated", function () {
      state.jobs = state.jobs.filter(function (other) { return other !== id; });
      renderJobs();
      changed();
    }, function (body) {
      var row = make("label", { className: "family" });
      row.appendChild(make("span", null, t("Family {name}", { name: familyLabel(job.family) })));
      row.appendChild(familySelect(job.family, function () {
        renderFamilies(); renderJobs(); changed();
      }));
      body.appendChild(row);
      body.appendChild(make("span", { className: "kw" }, t("Searched: {terms}", { terms: job.search.join(", ") || "—" })));
      body.appendChild(make("span", { className: "kw" }, t("Recognised in a title: {terms}", { terms: job.match.join(", ") || "—" })));
    });
    node.setAttribute("data-job", id);
    el.jobs.appendChild(node);
  });
  el.jobsEmpty.hidden = state.jobs.length + state.custom.length > 0;
  renderJobSuggestions();
  renderEssentials();
}

// Choosing a job says one wants its family: it becomes wanted.
function addJob(id) {
  var job = catalogJob(id);
  if (!job || state.jobs.indexOf(id) >= 0) { return; }
  state.jobs.push(id);
  state.families[job.family] = "wanted";
  renderFamilies();
  renderJobs();
  changed();
}

function searchJobs(q, done) {
  var key = fold(q);
  var order = {};
  options.role_families.forEach(function (code, i) { order[code] = i; });
  var found = (options.jobs || []).filter(function (job) {
    if (state.jobs.indexOf(job.id) >= 0) { return false; }
    return [job.label, familyLabel(job.family)].concat(job.search, job.match)
      .some(function (text) { return fold(text).indexOf(key) >= 0; });
  }).sort(function (a, b) { return order[a.family] - order[b.family]; })
    .slice(0, 30)
    .map(function (job) {
      return { label: job.label, group: familyLabel(job.family), id: job.id };
    });
  found.push({ label: t("Custom job: “{name}”", { name: q.trim() }), group: t("Not in the list?"),
               custom: q.trim() });
  done(found);
}

function renderCustom() {
  el.custom.innerHTML = "";
  state.custom.forEach(function (job, index) {
    var node = pill(job.label, "custom " + (state.families[job.family] || "tolerated"), function () {
      state.custom.splice(index, 1);
      renderCustom();
      renderJobs();
      changed();
    }, function (body) {
      var label = make("input", { "aria-label": t("Title") });
      label.value = job.label;
      label.addEventListener("input", function () {
        job.label = label.value; changed();
        node.querySelector(".open").textContent = label.value || t("(untitled)");
      });
      var keywords = make("div", { className: "custom-keyword-editor" });
      function renderKeywords() {
        keywords.innerHTML = "";
        job.keywords.forEach(function (keyword, i) {
          var chip = make("span", { className: "token" }, keyword);
          var remove = button("×", "token-remove", function () { job.keywords.splice(i, 1); renderKeywords(); changed(); });
          remove.setAttribute("aria-label", t("Remove the keyword {keyword}", { keyword: keyword })); chip.appendChild(remove); keywords.appendChild(chip);
        });
        var input = make("input", { "aria-label": t("Add a keyword to the job {name}", { name: job.label }), placeholder: t("Add a keyword…") });
        function commit() {
          var additions = words(input.value); if (!additions.length) { return; }
          additions.forEach(function (word) { if (!job.keywords.some(function (other) { return sameName(word, other); })) { job.keywords.push(word); } });
          input.value = ""; renderKeywords(); changed();
        }
        input.addEventListener("keydown", function (event) { if (event.key === "Enter") { event.preventDefault(); commit(); } });
        input.addEventListener("blur", commit); keywords.appendChild(input);
      }
      renderKeywords();
      var family = make("select", { "aria-label": t("Family") });
      options.role_families.forEach(function (code) {
        family.appendChild(make("option", { value: code }, familyLabel(code)));
      });
      family.value = job.family;
      family.addEventListener("change", function () { job.family = family.value; changed(); });
      body.appendChild(make("span", { className: "kw" }, t("Title")));
      body.appendChild(label);
      body.appendChild(make("span", { className: "kw" }, t("Keywords")));
      body.appendChild(keywords);
      body.appendChild(make("span", { className: "kw" }, t("Family")));
      body.appendChild(family);
    });
    node.setAttribute("data-custom", String(index));
    el.custom.appendChild(node);
  });
  el.jobsEmpty.hidden = state.jobs.length + state.custom.length > 0;
}

function openCustom(label) {
  $("custom-form").hidden = false;
  $("custom-label").value = label || "";
  tokenEditors["custom-keywords"].values = label ? [fold(label)] : [];
  renderTokens(tokenEditors["custom-keywords"]);
  $("custom-family").value = "autre";
  $("custom-family-search").value = familyLabel("autre");
  updateCustomPreview();
  $("custom-label").focus();
}

function addCustom() {
  var label = $("custom-label").value.trim();
  tokenDraft(tokenEditors["custom-keywords"]);
  var keywords = tokenEditors["custom-keywords"].values.slice();
  if (!label) { $("custom-label").focus(); return; }
  state.custom.push({ label: label, keywords: keywords.length ? keywords : [fold(label)],
                      family: $("custom-family").value });
  state.families[$("custom-family").value] = "wanted";
  $("custom-form").hidden = true;
  renderFamilies();
  renderCustom();
  changed();
}

// --- zones ---------------------------------------------------------------------------
// One row per zone: the place, a radius (for a city only), the preference in
// points, "exclude", and a button to remove it.

var KIND_LABELS = { city: t("City"), dept: t("Department"), region: t("Region"), country: t("Country") };
var DEFAULT_ZONE_BONUS = 10;

function slider(text, attrs, value, unit, onInput) {
  var wrap = make("label", { className: "slider" });
  wrap.appendChild(make("span", null, text));
  var input = make("input", attrs);
  input.type = "range";
  input.value = value;
  var out = make("output", null, value + unit);
  input.addEventListener("input", function () {
    out.textContent = input.value + unit;
    onInput(Number(input.value));
  });
  wrap.appendChild(input);
  wrap.appendChild(out);
  return wrap;
}

function preferenceSelect(value, excluded, onChange) {
  var select = make("select", { className: "preference-select" });
  [["0", t("zone|Accepted")], ["10", t("zone|Preferred")], ["20", t("Top priority")], ["excluded", t("Excluded")]].forEach(function (item) {
    select.appendChild(make("option", { value: item[0] }, item[1]));
  });
  if ([0, 10, 20].indexOf(value) < 0) { select.appendChild(make("option", { value: "custom" }, t("Custom · {points} pts", { points: value }))); }
  select.value = excluded ? "excluded" : ([0, 10, 20].indexOf(value) >= 0 ? String(value) : "custom");
  select.addEventListener("change", function () { onChange(select.value); });
  return select;
}
function placeContext(info) {
  return [KIND_LABELS[info.kind], info.region_label, info.country_label || info.country].filter(Boolean).join(" · ");
}
var ZONE_MODES = [["onsite", t("On site")], ["hybrid", t("Hybrid")], ["remote", t("Full remote")]];
function zoneRow(zone) {
  var info = placeInfo[zone.place] || { label: zone.place, kind: "" };
  var row = make("div", { className: "line zone" + (zone.excluded ? " is-excluded" : ""), "data-place": zone.place });
  var name = make("span", { className: "name" }, info.label);
  name.appendChild(make("small", null, placeContext(info))); row.appendChild(name);
  var controls = make("div", { className: "controls" });
  var preference = preferenceSelect(zone.bonus, zone.excluded, function (value) {
    zone.excluded = value === "excluded";
    if (value !== "custom" && value !== "excluded") { zone.bonus = Number(value); }
    renderZones(); changed();
  });
  preference.setAttribute("aria-label", t("Preference for {name}", { name: info.label }));
  preference.setAttribute("data-zone", "excluded"); controls.appendChild(preference);
  if (info.kind === "city") {
    var radius = make("label", { className: "radius" });
    radius.appendChild(make("span", null, t("Radius")));
    var input = make("input", { type: "number", min: "0", max: "200", step: "1", "data-zone": "radius_km", "aria-label": t("Radius around {name}", { name: info.label }) });
    input.value = zone.radius_km || 0;
    input.addEventListener("input", function () { zone.radius_km = Number(input.value); changed(); });
    radius.appendChild(input); radius.appendChild(make("span", null, "km")); controls.appendChild(radius);
    var quick = make("div", { className: "radius-presets", role: "group", "aria-label": t("Suggested radii around {name}", { name: info.label }) });
    [0, 10, 25, 50, 100].forEach(function (km) {
      var choice = button(km + " km", "", function () { zone.radius_km = km; renderZones(); changed(); });
      choice.setAttribute("aria-pressed", km === zone.radius_km ? "true" : "false"); quick.appendChild(choice);
    }); controls.appendChild(quick);
  }
  // The work modes accepted here ("Paris, full remote only"): all three by
  // default, which the document leaves out.
  if (!zone.excluded) {
    var modes = make("div", { className: "radius-presets zone-modes", role: "group", "aria-label": t("Work modes accepted in {name}", { name: info.label }) });
    ZONE_MODES.forEach(function (m) {
      var on = !zone.modes || zone.modes.indexOf(m[0]) >= 0;
      var toggle = button(m[1], "", function () {
        var now = (zone.modes || ZONE_MODES.map(function (x) { return x[0]; })).slice();
        var at = now.indexOf(m[0]);
        if (at >= 0) { if (now.length === 1) { return; } now.splice(at, 1); } else { now.push(m[0]); }
        if (now.length === ZONE_MODES.length) { delete zone.modes; } else { zone.modes = ZONE_MODES.map(function (x) { return x[0]; }).filter(function (x) { return now.indexOf(x) >= 0; }); }
        renderZones(); changed();
      });
      toggle.setAttribute("aria-pressed", on ? "true" : "false"); modes.appendChild(toggle);
    });
    controls.appendChild(modes);
  }
  var exact = make("details", { className: "zone-exact" });
  exact.appendChild(make("summary", null, t("Adjust the points")));
  var bonus = make("input", { type: "number", min: "0", max: "100", step: "1", "data-zone": "bonus", "aria-label": t("Points for {name}", { name: info.label }) });
  bonus.value = zone.bonus;
  bonus.addEventListener("input", function () {
    zone.bonus = Number(bonus.value);
    var wanted = zone.excluded ? "excluded" : ([0, 10, 20].indexOf(zone.bonus) >= 0 ? String(zone.bonus) : "custom");
    var custom = preference.querySelector('[value="custom"]');
    if (wanted === "custom" && !custom) { custom = make("option", { value: "custom" }); preference.appendChild(custom); }
    if (custom) { custom.textContent = t("Custom · {points} pts", { points: zone.bonus }); }
    preference.value = wanted; changed();
  }); exact.appendChild(bonus); controls.appendChild(exact); row.appendChild(controls);
  var remove = button("×", "remove", function () { state.zones.splice(state.zones.indexOf(zone), 1); renderZones(); changed(); });
  remove.setAttribute("aria-label", t("Remove {name}", { name: info.label })); row.appendChild(remove);
  return row;
}
function renderZones() {
  el.zones.innerHTML = "";
  state.zones.forEach(function (zone) { el.zones.appendChild(zoneRow(zone)); });
  $("zones-empty").hidden = state.zones.length > 0;
  syncConflicts();
  renderEssentials();
}
function searchPlaces(q, done) {
  if (q.length < 2) { done([]); return; }
  var params = new URLSearchParams({ q: q, limit: "20", kind: placeKind, country: $("place-country").value });
  fetchJson(PLACES_API + "?" + params, function (body, error) {
    done(body.places.filter(function (place) { return !state.zones.some(function (zone) { return zone.place === place.id; }); }).map(function (place) {
      placeInfo[place.id] = place;
      return { label: place.label, hint: placeContext(place), group: KIND_LABELS[place.kind], id: place.id };
    }), error);
  }, { places: [] });
}
function addZone(item) {
  if (state.zones.some(function (zone) { return zone.place === item.id; })) { return; }
  state.zones.push({ place: item.id, radius_km: 0, bonus: DEFAULT_ZONE_BONUS, excluded: false });
  var info = placeInfo[item.id];
  if (info && info.kind === "country") {
    all('[data-field="countries"] input').forEach(function (input) { if (input.value === info.country) { input.checked = true; } });
  }
  renderZones(); changed();
}

// --- passions and companies --------------------------------------------------------

function renderSectors() {
  el.sectors.innerHTML = "";
  el.sectorPicks.innerHTML = "";
  var labels = options.sectors || {};
  Object.keys(state.sectors).forEach(function (code) {
    var row = make("div", { className: "line", "data-sector": code });
    row.appendChild(make("span", { className: "name" }, labels[code] || code));
    var controls = make("div", { className: "controls" });
    controls.appendChild(slider(t("Importance"), { min: "0", max: "5", step: "1",
                                                   "aria-label": t("Importance of {name}", { name: labels[code] || code }) },
      state.sectors[code], " / 5", function (v) { state.sectors[code] = v; changed(); }));
    row.appendChild(controls);
    row.appendChild(button(t("Remove"), "remove", function () {
      delete state.sectors[code];
      renderSectors();
      changed();
    }));
    el.sectors.appendChild(row);
  });
  Object.keys(labels).forEach(function (code) {
    // "autre" is the fallback value of annotation, not a passion.
    if (code === "autre" || code in state.sectors) { return; }
    var add = button("+ " + labels[code], "", function () {
      state.sectors[code] = 3;
      renderSectors();
      changed();
    });
    add.setAttribute("data-add-sector", code);
    el.sectorPicks.appendChild(add);
  });
}

function sameName(a, b) { return fold(a) === fold(b); }

function searchCompanies(q, done) {
  fetchJson(COMPANIES_API + "?q=" + encodeURIComponent(q), function (body, error) {
    var found = body.companies.map(function (name) { return { label: name, name: name }; });
    if (q.trim() && !found.some(function (item) { return sameName(item.name, q); })) {
      found.push({ label: t("Add “{value}”", { value: q }), name: q });
    }
    done(found, error ? t("Suggestions unavailable; you can add any name.") : null);
  }, { companies: [] });
}

function renderLiked() {
  renderCompanySuggestions();
  el.liked.innerHTML = "";
  state.liked.forEach(function (company, index) {
    var row = make("div", { className: "line", "data-company": company.name });
    row.appendChild(make("span", { className: "name" }, company.name));
    var controls = make("div", { className: "controls" });
    var importance = make("select", { "aria-label": t("Importance of {name}", { name: company.name }) });
    [[0, t("No bonus")], [5, t("Liked")], [10, t("Much liked")], [20, t("Favourite")]].forEach(function (choice) { importance.appendChild(make("option", { value: choice[0] }, choice[1])); });
    if ([0, 5, 10, 20].indexOf(company.bonus) < 0) { importance.appendChild(make("option", { value: "custom" }, t("Custom · {points} pts", { points: company.bonus }))); }
    importance.value = [0, 5, 10, 20].indexOf(company.bonus) >= 0 ? String(company.bonus) : "custom";
    importance.addEventListener("change", function () { if (importance.value !== "custom") { company.bonus = Number(importance.value); renderLiked(); changed(); } });
    controls.appendChild(importance);
    var exact = make("details", { className: "zone-exact" }); exact.appendChild(make("summary", null, t("Adjust the points")));
    var points = make("input", { type: "number", min: "0", max: "20", step: "1", "aria-label": t("Bonus for {name}", { name: company.name }) }); points.value = company.bonus;
    points.addEventListener("input", function () {
      company.bonus = Number(points.value);
      var custom = importance.querySelector('[value="custom"]');
      if (!custom) { custom = make("option", { value: "custom" }); importance.appendChild(custom); }
      custom.textContent = t("Custom · {points} pts", { points: company.bonus });
      importance.value = [0, 5, 10, 20].indexOf(company.bonus) >= 0 ? String(company.bonus) : "custom"; changed();
    }); exact.appendChild(points); controls.appendChild(exact);
    row.appendChild(controls);
    row.appendChild(button(t("Remove"), "remove", function () {
      state.liked.splice(index, 1);
      renderLiked();
      changed();
    }));
    el.liked.appendChild(row);
  });
}

function addLiked(item) {
  if (state.liked.some(function (c) { return sameName(c.name, item.name); })) { return; }
  state.liked.push({ name: item.name, bonus: 5 });
  renderLiked();
  changed();
}

function renderBlocked() {
  renderCompanySuggestions();
  el.blocked.innerHTML = "";
  state.blocked.forEach(function (name, index) {
    var node = make("div", { className: "pill excluded", "data-blocked": name });
    var head = make("div", { className: "pill-head" });
    head.appendChild(make("button", { type: "button", tabindex: "-1" }, name));
    var remove = button("×", "remove", function () {
      state.blocked.splice(index, 1);
      renderBlocked();
      changed();
    });
    remove.setAttribute("aria-label", t("Unblock {name}", { name: name }));
    head.appendChild(remove);
    node.appendChild(head);
    el.blocked.appendChild(node);
  });
}

function addBlocked(item) {
  if (state.blocked.some(function (name) { return sameName(name, item.name); })) { return; }
  state.blocked.push(item.name);
  renderBlocked();
  changed();
}

// --- guided profile and contextual choices ------------------------------------
function renderCompanySuggestions() {
  ["liked", "blocked"].forEach(function (kind) {
    var node = $(kind + "-suggestions"); node.replaceChildren();
    var names = companySuggestions.filter(function (name) {
      return !state.liked.some(function (item) { return sameName(item.name, name); }) && !state.blocked.some(function (item) { return sameName(item, name); });
    }).slice(0, 5);
    names.forEach(function (name) { node.appendChild(button("+ " + name, "", function () { (kind === "liked" ? addLiked : addBlocked)({ name: name }); })); });
  });
}
function renderCountryModes() {
  var container = $("country-modes"); container.replaceChildren();
  all('[data-field="countries"] input:checked').forEach(function (box) {
    var row = make("label", { className: "country-mode" });
    row.appendChild(make("span", null, options.countries[box.value].label));
    var select = make("select", { "aria-label": t("Work mode in {country}", { country: options.countries[box.value].label }) });
    select.appendChild(make("option", { value: "flexible" }, t("On-site, hybrid or remote")));
    select.appendChild(make("option", { value: "remote" }, t("Full remote only")));
    select.value = state.remoteCountries.indexOf(box.value) >= 0 ? "remote" : "flexible";
    select.addEventListener("change", function () {
      state.remoteCountries = state.remoteCountries.filter(function (code) { return code !== box.value; });
      if (select.value === "remote") { state.remoteCountries.push(box.value); }
      changed();
    });
    row.appendChild(select); container.appendChild(row);
  });
}
function renderExperiences() {
  var container = $("profile-experiences"); container.replaceChildren();
  var rows = state.profile.experiences || [];
  $("experiences-empty").hidden = rows.length > 0;
  $("experience-add").disabled = rows.length >= 20;
  rows.forEach(function (experience, index) {
    var card = make("article", { className: "experience-card", "data-experience": index });
    var head = make("div", { className: "experience-heading" });
    head.appendChild(make("h3", null, t("Experience {n}", { n: index + 1 })));
    var remove = button(t("Remove"), "text-action", function () {
      rows.splice(index, 1); renderExperiences(); changed(); $("experience-add").focus();
    }); remove.setAttribute("aria-label", t("Remove experience {n}", { n: index + 1 })); head.appendChild(remove); card.appendChild(head);
    var grid = make("div", { className: "grid" });
    [["role", "Role or project", "text"], ["company", "Company or context", "text"], ["start", "Start month", "month"], ["end", "End month · empty if current", "month"], ["highlights", "Your contribution and results", "textarea"]].forEach(function (entry) {
      var id = "experience-" + index + "-" + entry[0];
      var field = make("div", { className: "field" + (entry[0] === "highlights" ? " experience-results" : "") });
      field.appendChild(make("label", { for: id }, t(entry[1])));
      var input = make(entry[2] === "textarea" ? "textarea" : "input", { id: id, "data-experience-key": entry[0] });
      if (entry[2] === "textarea") { input.rows = 3; input.placeholder = t("What did you do? What changed thanks to your work?"); }
      else { input.type = entry[2]; }
      input.value = experience[entry[0]] || "";
      input.addEventListener("input", function () { experience[entry[0]] = input.value; });
      field.appendChild(input); grid.appendChild(field);
    });
    card.appendChild(grid); container.appendChild(card);
  });
}
var EXCLUSION_LEVEL_WORDS = {
  internship: ["internship", "intern", "stage", "stagiaire", "praktikum", "praktikant"],
  apprenticeship: ["alternance", "alternant", "alternante", "apprenticeship", "apprentice", "apprenti", "apprentie", "apprentissage", "working student", "werkstudent"],
  junior: ["junior", "graduate", "trainee", "entry level", "entry-level"],
  lead: ["lead", "head of"],
  staff: ["staff", "principal"]
};
function exclusionLevel(word) {
  return Object.keys(EXCLUSION_LEVEL_WORDS).filter(function (level) { return EXCLUSION_LEVEL_WORDS[level].indexOf(fold(word)) >= 0; })[0];
}
function syncExclusionImport() {
  var values = tokenEditors["title-exclude"].values;
  var possible = values.some(function (word) { return !!exclusionLevel(word); });
  $("simplify-exclusions").hidden = !possible; $("simplify-hint").hidden = !possible;
  $("keyword-count").textContent = String(values.length);
}

// --- simple fields ------------------------------------------------------------------

function buildPicks() {
  all('[data-kind="picks"]').forEach(function (group) {
    var source = options[group.getAttribute("data-options")] || {};
    group.innerHTML = "";
    Object.keys(source).forEach(function (code) {
      var entry = source[code];
      var label = make("label", { className: "pick" });
      var box = make("input", { type: "checkbox", value: code });
      var text = make("span", null, typeof entry === "string" ? entry : entry.label);
      if (typeof entry === "object" && entry.collect === false) {
        text.appendChild(make("span", { className: "badge" }, t("collection soon")));
      }
      label.appendChild(box);
      label.appendChild(text);
      group.appendChild(label);
    });
  });
}

function weightInput(axis) {
  return all('[data-field="weights"]').filter(function (input) {
    return input.getAttribute("data-key") === axis;
  })[0];
}

// The slider follows the weight, never the other way round on opening: the
// saved weights (32/34/18/12/4) are not multiples of the step, and rounding
// them on load would change the scores without anything being touched.
function syncImportances() {
  var total = all('[data-field="weights"]').reduce(function (sum, input) { return sum + Number(input.value || 0); }, 0);
  all("[data-importance]").forEach(function (range) {
    var axis = range.getAttribute("data-importance");
    range.value = Math.min(5, Math.round(Number(weightInput(axis).value || 0) / options.importance_step));
    el.form.querySelector('[data-importance-out="' + axis + '"]').textContent = range.value + " / 5";
    el.form.querySelector('[data-weight-out="' + axis + '"]').textContent = t("{points} pts · {percent} %", { points: Number(weightInput(axis).value), percent: total ? Math.round(Number(weightInput(axis).value) / total * 100) : 0 });
  });
  $("weight-total").textContent = t("Total: {total} points. The ranking uses their relative split.", { total: total });
}

function syncRemote() {
  $("remote-bonus-field").hidden = $("remote").value !== "preferred";
}

function fill(prefs) {
  state.skillLevels = { stack_known: Object.assign(Object.create(null), prefs.stack_known_levels || {}), stack_wanted: Object.assign(Object.create(null), prefs.stack_wanted_levels || {}) };
  state.profile = JSON.parse(JSON.stringify(prefs.profile_details || {}));
  state.remoteCountries = (prefs.remote_countries || []).slice();
  all("[data-profile-key]").forEach(function (input) { input.value = state.profile[input.getAttribute("data-profile-key")] || ""; });
  all("[data-field]").forEach(function (input) {
    var name = input.getAttribute("data-field");
    var key = input.getAttribute("data-key");
    var kind = input.getAttribute("data-kind");
    var value = prefs[name];
    if (kind === "tokens") {
      var editor = tokenEditors[input.getAttribute("data-editor")];
      editor.values = (value || []).slice(); renderTokens(editor);
      $(editor.id).value = "";
    } else if (kind === "points") {
      input.value = value && value[key] != null ? value[key] : 0;
    } else if (kind === "choice") {
      input.checked = value.indexOf(input.value) >= 0;
    } else if (kind === "picks") {
      all("input", input).forEach(function (box) { box.checked = value.indexOf(box.value) >= 0; });
    } else if (kind === "bool") {
      input.checked = !!value;
    } else if (kind === "words") {
      input.value = value.join(", ");
    } else if (kind === "int-zero") {
      // 0 means "not filled in": an empty field says so, a 0 looked like
      // an answer.
      input.value = value ? value : "";
    } else if (kind === "int-null" || kind === "text-null") {
      input.value = value == null ? "" : value;
    } else if (kind === "int" || kind === "text") {
      input.value = value;
    }
  });
  state.families = {};
  options.role_families.forEach(function (code) {
    state.families[code] = prefs.wanted_families.indexOf(code) >= 0 ? "wanted"
      : prefs.excluded_families.indexOf(code) >= 0 ? "excluded" : "tolerated";
  });
  state.jobs = (prefs.jobs || []).slice();
  state.custom = (prefs.custom_jobs || []).map(function (job) {
    return { label: job.label, keywords: job.keywords.slice(), family: job.family };
  });
  state.zones = (prefs.zones || []).map(function (zone) {
    return { place: zone.place, radius_km: zone.radius_km, bonus: zone.bonus, excluded: !!zone.excluded };
  });
  state.sectors = Object.assign({}, prefs.passion_sectors || {});
  state.liked = Object.keys(prefs.companies_liked || {}).map(function (name) {
    return { name: name, bonus: prefs.companies_liked[name] };
  });
  state.blocked = (prefs.companies_blocked || []).slice();
  renderExperiences();
  renderCountryModes();
  syncExclusionImport();
  renderFamilies();
  renderJobs();
  renderCustom();
  renderZones();
  renderSectors();
  renderLiked();
  renderBlocked();
  syncImportances();
  syncRemote();
  syncConditions();
  syncThresholds();
  syncCities();
  syncConflicts();
}

function collect() {
  var out = {};
  all("[data-field]").forEach(function (input) {
    var name = input.getAttribute("data-field");
    var key = input.getAttribute("data-key");
    var kind = input.getAttribute("data-kind");
    if (kind === "points") {
      out[name] = out[name] || {};
      var value = Number(input.value || 0);
      // Empty optional scales must remain empty until a value is changed.
      if (!loaded || !loaded[name] || key in loaded[name] || value !== 0) { out[name][key] = value; }
    } else if (kind === "choice") {
      out[name] = out[name] || [];
      if (input.checked) { out[name].push(input.value); }
    } else if (kind === "picks") {
      out[name] = all("input", input).filter(function (box) { return box.checked; })
        .map(function (box) { return box.value; });
    } else if (kind === "bool") {
      out[name] = input.checked;
    } else if (kind === "words") {
      out[name] = words(input.value);
    } else if (kind === "int-zero") {
      out[name] = input.value === "" ? 0 : Number(input.value);
    } else if (kind === "int-null") {
      out[name] = input.value === "" ? null : Number(input.value);
    } else if (kind === "text-null") {
      // Empty means "not chosen yet", not "a city named ''".
      out[name] = input.value.trim() === "" ? null : input.value.trim();
    } else if (kind === "int") {
      out[name] = Number(input.value);
    } else if (kind === "text") {
      out[name] = input.value;
    }
  });
  Object.keys(tokenEditors).forEach(function (id) {
    var editor = tokenEditors[id];
    if (editor.field.charAt(0) !== "_") { out[editor.field] = editor.values.slice(); }
  });
  delete out._custom_keywords;
  // Keep the order of already selected families when editing other fields.
  out.wanted_families = (loaded.wanted_families || []).filter(function (code) { return state.families[code] === "wanted"; });
  out.excluded_families = (loaded.excluded_families || []).filter(function (code) { return state.families[code] === "excluded"; });
  options.role_families.forEach(function (code) {
    if (state.families[code] === "wanted" && out.wanted_families.indexOf(code) < 0) { out.wanted_families.push(code); }
    if (state.families[code] === "excluded" && out.excluded_families.indexOf(code) < 0) { out.excluded_families.push(code); }
  });
  out.jobs = state.jobs.slice();
  out.custom_jobs = state.custom.map(function (job) {
    return { label: job.label, keywords: job.keywords, family: job.family };
  });
  out.zones = state.zones.map(function (zone) {
    return { place: zone.place, radius_km: zone.radius_km, bonus: zone.bonus, excluded: zone.excluded };
  });
  out.passion_sectors = Object.assign({}, state.sectors);
  out.companies_liked = Object.create(null);
  state.liked.forEach(function (company) { out.companies_liked[company.name] = company.bonus; });
  out.companies_blocked = state.blocked.slice();
  ["stack_known", "stack_wanted"].forEach(function (stack) {
    out[stack + "_levels"] = Object.create(null);
    (out[stack] || []).forEach(function (value) { var level = (state.skillLevels[stack] || Object.create(null))[value]; if (level) { out[stack + "_levels"][value] = level; } });
  });
  out.profile_details = JSON.parse(JSON.stringify(state.profile));
  if (out.profile_details.experiences) { out.profile_details.experiences = out.profile_details.experiences.filter(function (row) { return Object.keys(row).some(function (key) { return row[key].trim(); }); }); }
  out.remote_countries = state.remoteCountries.filter(function (code) { return out.countries.indexOf(code) >= 0; });
  CARRIED.forEach(function (name) {
    if (loaded && name in loaded) { out[name] = loaded[name]; }
  });
  return out;
}

// --- Sections, contextual suggestions and draft --------------------------------
function showStep(name, focus) {
  current = name;
  all("[data-step-panel]").forEach(function (panel) { panel.hidden = panel.getAttribute("data-step-panel") !== name; });
  all("[data-step]", document).forEach(function (tab) {
    var selected = tab.getAttribute("data-step") === name;
    tab.setAttribute("aria-selected", selected ? "true" : "false"); tab.tabIndex = selected ? 0 : -1;
  });
  if (focus) { $("tab-" + name).focus(); }
}
function renderJobSuggestions() {
  var container = $("job-suggestions"); container.innerHTML = "";
  var families = state.jobs.map(function (id) { return (catalogJob(id) || {}).family; });
  var choices = (options.jobs || []).filter(function (job) {
    return state.jobs.indexOf(job.id) < 0 && (!families.length || families.indexOf(job.family) >= 0);
  }).slice(0, 3);
  if (choices.length) { container.appendChild(make("small", null, t("Suggestions"))); }
  choices.forEach(function (job) { container.appendChild(button("+ " + job.label, "", function () { addJob(job.id); })); });
  Object.keys(tokenEditors).forEach(function (id) { if (tokenEditors[id].field.indexOf("stack_") === 0) { renderTokens(tokenEditors[id]); } });
}
function updateCustomPreview() {
  if (!options) { return; }
  var label = $("custom-label").value.trim(), keywords = tokenEditors["custom-keywords"].values;
  $("custom-preview").textContent = label ? label + " · " + familyLabel($("custom-family").value) + " · " + (keywords.join(", ") || t("the title will be used as a keyword")) : t("Enter a title to see your job.");
}
function syncConditions() {
  ["cdi", "freelance"].forEach(function (contract) {
    $(contract + "-conditions").hidden = !el.form.querySelector('[data-field="contracts"][value="' + contract + '"]').checked;
  });
}
function syncThresholds() {
  all("[data-threshold]").forEach(function (range) { range.value = $(range.getAttribute("data-threshold")).value; });
  all("[data-digest-size]").forEach(function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-digest-size") === $("digest-size").value ? "true" : "false"); });
}
function syncConflicts() {
  if (!options) { return; }
  var countries = all('[data-field="countries"] input:checked').map(function (input) { return input.value; });
  var outside = state.zones.filter(function (zone) { var info = placeInfo[zone.place]; return !zone.excluded && info && countries.indexOf(info.country) < 0; });
  $("zone-conflict").hidden = outside.length === 0;
  $("zone-conflict").textContent = outside.length ? t("Some areas are in a country you do not target: {places}. Turn that country on to search for offers there.", { places: outside.map(function (zone) { return placeInfo[zone.place].label; }).join(", ") }) : "";
  var conflicts = state.liked.filter(function (company) { return state.blocked.some(function (name) { return sameName(name, company.name); }); });
  $("company-conflict").hidden = conflicts.length === 0;
  $("company-conflict").textContent = conflicts.length ? t("Both liked and blocked: {companies}. Blocking sets their offers aside; remove one of the choices to resolve this conflict.", { companies: conflicts.map(function (company) { return company.name; }).join(", ") }) : "";
  var jobs = state.jobs.filter(function (id) { var job = catalogJob(id); return job && state.families[job.family] === "excluded"; });
  $("family-conflict").hidden = jobs.length === 0;
  $("family-conflict").textContent = jobs.length ? t("These jobs belong to an excluded family: {jobs}.", { jobs: jobs.map(function (id) { return catalogJob(id).label; }).join(", ") }) : "";
}
// Under "view as" every write is refused (403): the save buttons are disabled
// and say why, instead of failing after the click (audit bug 14). The mark
// comes from session-banner.js, which may answer before or after `show`.
function readOnly() { return document.documentElement.hasAttribute("data-read-only"); }
function lockReadOnly() {
  if (!readOnly()) { return; }
  all("[data-save]", document).forEach(function (b) {
    b.disabled = true;
    b.title = t("Read-only: you are viewing another account.");
  });
  el.reset.disabled = true;
}
document.addEventListener("jobboard:read-only", lockReadOnly);
function syncDirty() {
  if (!loaded || !snapshot) { return; }
  dirty = JSON.stringify(collect()) !== snapshot;
  el.reset.disabled = !dirty || saving || readOnly();
  el.dirty.textContent = saving ? t("Saving…") : dirty ? t("Unsaved changes") : hasSavedPreferences ? t("All changes are saved") : t("Default profile · to be saved");
}
function summary() {
  var container = $("search-summary"); container.innerHTML = "";
  container.appendChild(make("h3", null, t("Your search, at a glance")));
  var prefs = collect();
  [[t("Jobs"), tn(state.jobs.length + state.custom.length, "{n} role", "{n} roles")], [t("Contracts"), prefs.contracts.map(function (c) { return c === "cdi" ? t("Permanent") : t("Freelance"); }).join(" + ") || t("To choose")], [t("Places"), prefs.countries.map(function (code) { return options.countries[code] ? options.countries[code].label : code; }).join(", ") + " · " + tn(state.zones.length, "{n} zone", "{n} zones")]].forEach(function (entry) {
    var row = make("div", { className: "summary-line" }); row.appendChild(make("span", null, entry[0])); row.appendChild(make("strong", null, entry[1])); container.appendChild(row);
  });
}

// --- the preview ---------------------------------------------------------------------

var REASONS = {
  famille: t("excluded family"), pays: t("country"), titre: t("excluded word in the title"),
  entreprise: t("blocked company"), contrat: t("contract"), esn: t("IT consultancy"),
  zone: t("location"), langue: t("language"), niveau: t("excluded level"), remote: t("full remote required"),
  aucun_metier: t("no job chosen"), aucun_pays: t("no country chosen")
};
// The section where each reason for setting offers aside is set.
var CUT_TABS = { famille: "jobs", titre: "jobs", niveau: "jobs", aucun_metier: "jobs", pays: "places", zone: "places",
                 remote: "places", aucun_pays: "places", contrat: "terms", esn: "terms", entreprise: "passions", langue: "profile" };
var previewTimer = null;
var previewTicket = 0;

function changed() {
  if (!loaded) { return; }
  ++previewTicket;
  syncDirty(); syncConflicts(); summary();
  syncThresholds();
  el.preview.classList.add("stale");
  metricsBusy(true);
  clearTimeout(previewTimer);
  previewTimer = setTimeout(runPreview, PREVIEW_DELAY_MS);
}

// What the chosen mode means today, in points: a rank is abstract until it
// says "that is 68 right now".
function renderThresholdMode(applied) {
  var node = $("threshold-effective");
  if (!node || !applied) return;
  if (applied.mode === "relative") {
    node.textContent = t("Alert: your best 5 %, that is {alert} or more right now. Digest: drawn from your best 25 % ({digest} or more). At most 3 alerts a day.",
                         { alert: applied.alert, digest: applied.digest });
  } else if (applied.mode === "cold") {
    node.textContent = t("Too few offers rated for you yet ({n} of 50): the points below apply, lowered to what your weights can reach ({alert} and {digest}).",
                         { n: applied.sample, alert: applied.alert, digest: applied.digest });
  } else {
    node.textContent = t("The exact points below apply, whatever your weights.");
  }
  ["alert", "digest"].forEach(function (id) {
    var input = $(id);
    if (input) input.closest(".field").classList.toggle("muted-field", applied.mode === "relative");
  });
}

function fidelityWord(rho) {
  if (rho < 0.2) return t("weak");
  if (rho < 0.4) return t("fair");
  return t("good");
}

function renderFidelity(f) {
  if (!f) return;
  var box = make("div", { className: "fidelity" });
  box.appendChild(make("h3", null, t("Does your score predict your ratings?")));
  if (f.rho == null) {
    box.appendChild(make("p", { className: "hint" }, f.needed > 0
      ? tn(f.needed, "{n} more rating before a measure.", "{n} more ratings before a measure.", { n: f.needed })
      : t("Your ratings do not vary enough to measure anything yet.")));
  } else {
    var line = t("Your score predicts your ratings at {rho} ({word}), over {n} ratings.",
                 { rho: window.I18N.number(f.rho), word: fidelityWord(f.rho), n: f.n });
    if (f.after != null && Math.abs(f.after - f.rho) >= 0.01) {
      line += " " + t("With these settings: {after}.", { after: window.I18N.number(Math.round(f.after * 100) / 100) });
    }
    box.appendChild(make("p", { className: "fidelity-line" }, line));
    var trend = (f.history || []).filter(function (h) { return h.rho != null; });
    if (trend.length >= 2) {
      box.appendChild(make("p", { className: "hint" }, t("Measured on {day}: {rho}.",
        { day: trend[0].day, rho: window.I18N.number(Math.round(trend[0].rho * 100) / 100) })));
    }
  }
  if (f.disagreements && f.disagreements.length) {
    box.appendChild(make("p", { className: "hint" }, t("The biggest gaps between your rating and the score:")));
    var list = make("ul", { className: "fidelity-gaps" });
    f.disagreements.forEach(function (d) {
      var item = make("li");
      var link = make("a", { href: "/board?job=" + encodeURIComponent(d.id) },
        t("{rating}/5 for an offer at {score}", { rating: d.rating, score: d.score }));
      item.appendChild(link);
      item.appendChild(document.createTextNode(" — " + [d.company, d.title].filter(Boolean).join(" · ")));
      list.appendChild(item);
    });
    box.appendChild(list);
  }
  box.appendChild(make("div", { className: "suggestions", id: "suggestions-box", hidden: "" }));
  el.previewBody.appendChild(box);
  paintSuggestions();
}

/* Settings the ratings argue for (UX phase 3): read on the saved
   expectations, once per load and after each save, and applied only on a
   click — which saves that one setting. */
var suggestions = null;

function loadSuggestions() {
  fetch(API + "/suggestions", { headers: { Accept: "application/json" } })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (body) { suggestions = body; paintSuggestions(); })
    .catch(function () { suggestions = null; paintSuggestions(); });
}

function paintSuggestions() {
  var box = $("suggestions-box");
  if (!box) return;
  box.replaceChildren();
  var list = suggestions && suggestions.suggestions;
  if (!list || !list.length) { box.hidden = true; return; }
  box.hidden = false;
  box.appendChild(make("h3", null, t("What your ratings suggest")));
  box.appendChild(make("p", { className: "hint" },
    t("Each one makes the score predict your ratings better. Nothing changes until you apply it.")));
  var items = make("ul", { className: "suggestion-list" });
  list.forEach(function (s) {
    var item = make("li");
    item.appendChild(make("p", null, s.text));
    item.appendChild(make("p", { className: "hint" }, t("Fidelity {before} → {after}", {
      before: window.I18N.number(suggestions.rho), after: window.I18N.number(s.rho_after) })));
    item.appendChild(button(t("Apply"), "", function (event) { applySuggestion(s.change, event.target); }));
    items.appendChild(item);
  });
  box.appendChild(items);
}

function applySuggestion(change, node) {
  if (readOnly()) return;
  if (dirty && !window.confirm(t("Applying saves this one setting and drops your unsaved changes. Continue?"))) return;
  node.disabled = true;
  fetch(API + "/suggestions/apply", {
    method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ change: change })
  }).then(function (response) {
    return response.json().then(function (body) { return { ok: response.ok, body: body }; });
  }).then(function (result) {
    if (!result.ok) { showError(result.body.field || null, result.body.message || t("Could not apply this suggestion.")); node.disabled = false; return; }
    clearError();
    show(result.body);
  }).catch(function () {
    showError(null, t("Could not apply this suggestion."));
    node.disabled = false;
  });
}

function renderPreview(data) {
  el.previewBody.innerHTML = "";
  var lead = make("p", { className: "preview-lead", id: "preview-lead" },
    tn(data.kept, "{n} offer passes out of {stock}, {digest} of them above the digest threshold.",
       "{n} offers pass out of {stock}, {digest} of them above the digest threshold.",
       { stock: data.stock, digest: data.digest }));
  el.previewBody.appendChild(lead);
  // Least privilege: with no job or no country, nothing is searched, rated
  // nor sent. Said before anything else, or the zeros below look like a bug.
  var empty = (data.excluded || {});
  if (empty.aucun_metier || empty.aucun_pays) {
    el.previewBody.appendChild(make("p", { className: "preview-warning", role: "status" },
      empty.aucun_metier
        ? t("Choose at least one job: without one, nothing is searched, rated or sent to you.")
        : t("Tick at least one country: without one, nothing is searched, rated or sent to you.")));
  }
  $("metric-kept").textContent = data.kept;
  $("metric-digest").textContent = data.digest;
  $("metric-alert").textContent = data.alert;
  $("metric-digest-hint").textContent = t("score ≥ {threshold}", { threshold: data.digest_threshold });
  $("metric-alert-hint").textContent = t("score ≥ {threshold}", { threshold: data.alert_threshold });
  renderThresholdMode(data.thresholds);
  renderFidelity(data.fidelity);
  el.ceiling.textContent = t("The thresholds apply to your current weights. {digest} offers in the digest, {alert} above the immediate threshold.", { digest: data.digest, alert: data.alert });
  if (data.top.length) {
    el.previewBody.appendChild(make("h3", null, t("The {n} best", { n: data.top.length })));
    var list = make("ol", { className: "preview-top" });
    data.top.forEach(function (job) {
      var item = make("li");
      item.appendChild(make("span", { className: "score" }, String(job.score)));
      var text = make("span", { className: "title" }, job.title);
      text.appendChild(make("span", { className: "meta" },
        [job.company, job.location].filter(Boolean).join(" · ")));
      item.appendChild(text);
      list.appendChild(item);
    });
    el.previewBody.appendChild(list);
  }
  // What cuts the most, largest first, each with the section that widens it.
  var reasons = Object.keys(data.excluded).sort(function (a, b) { return data.excluded[b] - data.excluded[a]; });
  if (reasons.length) {
    var cuts = make("div", { className: "preview-cuts" });
    cuts.appendChild(make("h3", null, t("What cuts the most")));
    reasons.slice(0, 4).forEach(function (kind) {
      var row = make("div", { className: "cut" });
      row.appendChild(make("span", null, REASONS[kind] || kind));
      row.appendChild(make("span", { className: "num" }, "−" + data.excluded[kind]));
      var tab = CUT_TABS[kind];
      if (tab) { row.appendChild(button(t("Widen"), "cut-open", function () { showStep(tab, true); })); }
      cuts.appendChild(row);
    });
    el.previewBody.appendChild(cuts);
  }
  if (data.collect) {
    var details = make("details", { className: "collect-disclosure" });
    details.appendChild(make("summary", null, t("See the collection estimate")));
    var body = make("div", { className: "disclosure-body" }); details.appendChild(body); el.previewBody.appendChild(details);
    renderCollect(data.collect, body);
  }
}

function euros(value) { return window.I18N.number(value, 2) + " €"; }

// What these expectations would ask of the collection (batch 5): the
// queries of the search plan, those shared with other accounts, and the
// estimated monthly cost of their annotations, against the account's budget.
function renderCollect(c, container) {
  var text = c.queries
    ? tn(c.queries, "Your criteria ask the sources {n} query", "Your criteria ask the sources {n} queries")
      + (c.shared ? " " + tn(c.shared, "({n} shared with other accounts)", "({n} shared with other accounts)") : "")
      + t(": about {offers} per month for you, ~{cost}/month", {
        offers: tn(c.offers_month, "{n} annotated offer", "{n} annotated offers"), cost: euros(c.cost_eur_month) })
      + (c.exempt ? " " + t("(budget not capped).") : " " + t("out of {budget}.", { budget: euros(c.budget_eur_month) }))
    : t("Your criteria ask nothing of the sources yet: choose at least one job.");
  var node = make("p", { className: "preview-collect", id: "preview-collect" }, text);
  if (!c.exempt && c.cost_eur_month > c.budget_eur_month) {
    node.classList.add("over");
    node.appendChild(make("strong", null,
      " " + t("Beyond your budget: annotation will stop at the cap.")));
  }
  container.appendChild(node);
  if (c.countries_pending && c.countries_pending.length) {
    container.appendChild(make("p", { className: "preview-excluded" },
      t("Not collected yet: {countries}.", { countries: c.countries_pending.map(function (code) { return options.countries[code] ? options.countries[code].label : code; }).join(", ") })));
  }
}

function metricsBusy(busy) {
  $("preferences-metrics").setAttribute("aria-busy", busy ? "true" : "false");
  $("preview-state").textContent = busy ? t("Refreshing the preview…") : "";
  $("preview-state").hidden = !busy;
  el.preview.setAttribute("aria-busy", busy ? "true" : "false");
}
function previewMessage(text) {
  ["metric-kept", "metric-digest", "metric-alert"].forEach(function (id) { $(id).textContent = "—"; });
  el.ceiling.textContent = text;
  el.previewBody.innerHTML = "";
  el.previewBody.appendChild(make("p", { className: "muted" }, text));
}

function runPreview() {
  metricsBusy(true);
  var ticket = ++previewTicket;
  fetch(PREVIEW_API, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(collect())
  }).then(function (response) {
    return response.json().then(function (body) { return { status: response.status, body: body }; });
  }).then(function (result) {
    if (ticket !== previewTicket) { return; }
    el.preview.classList.remove("stale");
    metricsBusy(false);
    if (result.status === 200) { renderPreview(result.body); }
    else if (result.status === 400) {
      previewMessage(t("The preview needs a valid form: {message}", { message: result.body.message }));
    } else { previewMessage(result.body.message || t("Preview unavailable.")); }
  }).catch(function () {
    if (ticket === previewTicket) { el.preview.classList.remove("stale"); metricsBusy(false); previewMessage(t("Preview unavailable for now.")); }
  });
}

// --- loading, errors, saving ---------------------------------------------------------

function syncCities() {
  ["baseline", "remote-city"].forEach(function (id) {
    var choice = (options.city_options || []).filter(function (item) { return item.value === $(id).value; })[0];
    $(id + "-search").value = choice ? choice.label : $(id).value;
    $(id + "-selection").textContent = choice ? t("Selected: {city}", { city: choice.label }) : $(id).value ? t("Saved city: {city}", { city: $(id).value }) : t("No city selected.");
  });
}
function searchCities(q, done) {
  done((options.city_options || []).filter(function (item) { return fold(item.label + " " + item.value).indexOf(fold(q)) >= 0; }).slice(0, 20));
}
function buildOptions() {
  buildPicks();
  $("place-country").replaceChildren(make("option", { value: "" }, t("All available countries")));
  Object.keys(options.countries).forEach(function (code) { $("place-country").appendChild(make("option", { value: code }, options.countries[code].label)); });
  $("stack-category").replaceChildren(make("option", { value: "" }, t("All technologies")));
  var categories = [];
  (options.technologies || []).forEach(function (item) { if (categories.indexOf(item.category) < 0) { categories.push(item.category); } });
  categories.forEach(function (category) { $("stack-category").appendChild(make("option", { value: category }, t(category))); });
}

function show(payload) {
  options = payload.options;
  hasSavedPreferences = payload.updated_at != null;
  loaded = payload.preferences;
  Object.keys(payload.zone_places || {}).forEach(function (id) {
    placeInfo[id] = payload.zone_places[id];
  });
  buildOptions();
  homeLabel = payload.home_place ? payload.home_place.label : "";
  fill(payload.preferences);
  syncHome();
  fetchJson(COMPANIES_API + "?limit=15", function (body) { companySuggestions = body.companies; renderCompanySuggestions(); }, { companies: [] });
  el.ceiling.textContent = t("With these weights, an excellent job with no passion link tops out at {ceiling}, and a good ordinary job reaches {floor}. The thresholds must stay below.", {
    ceiling: payload.alert_ceiling, floor: payload.digest_floor });
  if (payload.updated_at != null) { closeEssentials(); } else if (!essentialsLeft) { openEssentials(); }
  el.fields.disabled = false;
  snapshot = JSON.stringify(collect()); dirty = false;
  all("[data-save]", document).forEach(function (b) { b.disabled = false; });
  lockReadOnly();
  syncDirty(); summary();
  clearTimeout(previewTimer); ++previewTicket;
  runPreview();
  loadSuggestions();
}

function clearError() {
  el.error.hidden = true;
  el.error.textContent = "";
  all(".invalid", document).forEach(function (node) { node.classList.remove("invalid"); node.removeAttribute("aria-invalid"); node.removeAttribute("aria-describedby"); });
  all(".field-error", document).forEach(function (node) { node.remove(); });
}

// `field` is "weights", "mission_terms.min_tjm", "zones.2.bonus",
// "custom_jobs.0" or null. Attributes are compared rather than building a
// selector: a key may contain any character.
function fieldNode(field) {
  if (!field) { return null; }
  if (field === "baseline_city") { return $("baseline-search"); }
  if (field === "remote_residence_city") { return $("remote-city-search"); }
  var parts = field.split(".");
  if (parts[0] === "profile_details") {
    if (parts[1] === "experiences") {
      var row = $("profile-experiences").querySelector('[data-experience="' + Number(parts[2]) + '"]');
      return row && parts[3] ? row.querySelector('[data-experience-key="' + parts[3] + '"]') : row || $("profile-experiences");
    }
    return parts[1] ? $("profile-" + parts[1]) || $("profile-details") : $("profile-details");
  }
  if (parts[0] === "wanted_families" || parts[0] === "excluded_families") {
    return el.families;
  }
  if (parts[0] === "zones" && parts.length > 1) {
    var row = el.zones.querySelectorAll(".zone")[Number(parts[1])];
    var input = row && parts[2] ? row.querySelector('[data-zone="' + parts[2] + '"]') : null;
    return input || row || el.zones;
  }
  if (parts[0] === "custom_jobs" && parts.length > 1) {
    return el.custom.querySelectorAll(".pill")[Number(parts[1])] || el.custom;
  }
  if (parts[0] === "jobs") { return state.jobs.length ? el.jobs : $("job-search"); }
  var same = all("[data-field]").filter(function (input) {
    return input.getAttribute("data-field") === parts[0];
  });
  var exact = same.filter(function (input) {
    return parts.length > 1 && input.getAttribute("data-key") === parts[1];
  });
  return exact[0] || same[0] || null;
}

// Shows the field: its step, and the advanced settings or the families if
// it is folded in there.
function reveal(node) {
  var panel = node.closest("[data-step-panel]");
  if (panel) {
    var name = panel.getAttribute("data-step-panel");
    showStep(name);
  }
  var parent = node.parentElement;
  while (parent && parent !== el.form) { if (parent.tagName === "DETAILS") { parent.open = true; } parent = parent.parentElement; }
  var contract = node.closest("#cdi-conditions, #freelance-conditions"); if (contract) { contract.hidden = false; }
}

function showError(field, message) {
  el.error.textContent = message;
  el.error.hidden = false;
  var node = fieldNode(field);
  if (node) {
    reveal(node);
    node.classList.add("invalid");
    node.setAttribute("aria-invalid", "true");
    node.setAttribute("aria-describedby", "field-error");
    var inline = make("p", { className: "field-error", id: "field-error", role: "alert" }, message);
    node.insertAdjacentElement("afterend", inline);
    node.scrollIntoView({ block: "center" });
    if (node.focus) { node.focus(); }
  }
}

// --- the essentials ---------------------------------------------------------------
// Until the form is saved once, the page opens on three questions — job,
// place, contract — instead of six tabs. They write into the same `state`
// and the same contract boxes as the full form, so "Fine-tune everything"
// shows the answers already in place.

var essentialsLeft = false;   // the reader chose the full form
var goToBoard = false;        // the save came from the essentials

function openEssentials() {
  el.essentials.hidden = false;
  document.querySelector(".preferences-tabs").hidden = true;
  document.querySelector(".prefs-layout").hidden = true;
  renderEssentials();
}

function closeEssentials() {
  el.essentials.hidden = true;
  document.querySelector(".preferences-tabs").hidden = false;
  document.querySelector(".prefs-layout").hidden = false;
}

function essentialsChip(label, onRemove) {
  var chip = make("span", { className: "essentials-chip" }, label);
  var remove = button("×", "remove", onRemove);
  remove.setAttribute("aria-label", t("Remove {name}", { name: label }));
  chip.appendChild(remove);
  return chip;
}

function renderEssentials() {
  if (!el.essentials || el.essentials.hidden || !options) { return; }
  var jobs = $("ess-jobs"); jobs.innerHTML = "";
  state.jobs.forEach(function (id) {
    var job = catalogJob(id) || { label: id };
    jobs.appendChild(essentialsChip(job.label, function () {
      state.jobs = state.jobs.filter(function (other) { return other !== id; });
      renderJobs(); changed();
    }));
  });
  var zones = $("ess-places"); zones.innerHTML = "";
  state.zones.filter(function (zone) { return !zone.excluded; }).forEach(function (zone) {
    var info = placeInfo[zone.place] || { label: zone.place };
    var label = zone.radius_km ? t("{place} + {km} km", { place: info.label, km: zone.radius_km }) : info.label;
    zones.appendChild(essentialsChip(label, function () {
      state.zones.splice(state.zones.indexOf(zone), 1); renderZones(); changed();
    }));
  });
  all("[data-ess-contract]", document).forEach(function (box) {
    var twin = el.form.querySelector('[data-field="contracts"][value="' + box.value + '"]');
    box.checked = !!(twin && twin.checked);
  });
}

function saveEssentials() {
  var contracts = all("[data-ess-contract]", document).some(function (box) { return box.checked; });
  var places = state.zones.some(function (zone) { return !zone.excluded; });
  if (!state.jobs.length || !places || !contracts) {
    $("ess-status").textContent = t("Pick at least one job, one place and one contract.");
    return;
  }
  $("ess-status").textContent = "";
  goToBoard = true;
  save({ preventDefault: function () {} });
}

function save(event) {
  event.preventDefault();
  clearError();
  if (!loaded || saving || readOnly()) { return; }
  Object.keys(tokenEditors).forEach(function (id) { if (tokenEditors[id].field.charAt(0) !== "_") { tokenDraft(tokenEditors[id]); } });
  saving = true;
  el.fields.disabled = true;
  all("[data-save]", document).forEach(function (b) { b.disabled = true; });
  syncDirty();
  fetch(API, {
    method: "PUT",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(collect())
  }).then(function (response) {
    if (response.status === 401) { window.location = LOGIN; return null; }
    return response.json().then(function (body) {
      return { ok: response.ok, status: response.status, body: body };
    }, function () {
      return { ok: false, status: response.status,
               body: { field: null, message: t("Unreadable response ({status}).", { status: response.status }) } };
    });
  }).then(function (result) {
    if (!result) { return; }
    if (result.ok) {
      show(result.body);
      if (window.TJCache) { window.TJCache.set("prefs", result.body); }
      // The offers will be scored again: their copies would show the old order.
      if (window.TJCache) ["jobs", "cuts", "learn", "funnel"].forEach(function (k) { window.TJCache.set(k, null); });
      if (goToBoard) { $("ess-status").textContent = t("Saved. Opening your offers…"); window.location = "/board"; }
      return;
    }
    el.fields.disabled = false;
    if (goToBoard) { goToBoard = false; essentialsLeft = true; closeEssentials(); }
    showError(result.body.field, result.body.message || t("Error {status}.", { status: result.status }));
  }).catch(function () {
    el.fields.disabled = false;
    goToBoard = false;
    showError(null, t("Server unreachable: nothing was saved."));
  }).then(function () {
    saving = false; el.fields.disabled = false;
    all("[data-save]", document).forEach(function (b) { b.disabled = false; });
    lockReadOnly();
    syncDirty();
  });
}

// The search fields and the draft of a custom job are not the form: typing
// in them does not restart the preview.
function isDraft(target) {
  return !!target.closest(".combo, #custom-form, .custom-keyword-editor") || target.id === "family-search" || target.id === "stack-category" || target.id === "place-country";
}

el.form.addEventListener("input", function (event) {
  var target = event.target;
  if (isDraft(target)) { return; }
  if (target.hasAttribute("data-profile-key")) { state.profile[target.getAttribute("data-profile-key")] = target.value; }
  if (target.closest('[data-field="countries"]')) { renderCountryModes(); }
  if (target.hasAttribute("data-threshold")) {
    $(target.getAttribute("data-threshold")).value = target.value;
  } else if (target.hasAttribute("data-importance")) {
    var axis = target.getAttribute("data-importance");
    weightInput(axis).value = Number(target.value) * options.importance_step;
    syncImportances();
  } else if (target.getAttribute("data-field") === "weights") {
    syncImportances();
  }
  // The editors call `changed` themselves.
  if (!target.closest("#zones, #sectors, #companies-liked, #custom-jobs, #families, #jobs")) {
    changed();
  }
});
el.form.addEventListener("change", function (event) {
  var group = event.target.closest('[data-field="levels"], [data-field="excluded_levels"]');
  if (group && event.target.checked) {
    var other = group.getAttribute("data-field") === "levels" ? "excluded_levels" : "levels";
    all('[data-field="' + other + '"] input').forEach(function (box) { if (box.value === event.target.value) { box.checked = false; } });
    changed();
  }
  if (event.target.id === "remote") { syncRemote(); }
  if (event.target.getAttribute("data-field") === "contracts") { syncConditions(); }
});
el.form.addEventListener("submit", save);
all("[data-step]", document).forEach(function (tab) {
  tab.addEventListener("click", function () { showStep(tab.getAttribute("data-step"), true); });
  tab.addEventListener("keydown", function (event) {
    var delta = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (delta || event.key === "Home" || event.key === "End") {
      event.preventDefault();
      var index = event.key === "Home" ? 0 : event.key === "End" ? STEPS.length - 1 : (STEPS.indexOf(tab.getAttribute("data-step")) + delta + STEPS.length) % STEPS.length;
      showStep(STEPS[index], true);
    }
  });
});
$("ess-more").addEventListener("click", function () { essentialsLeft = true; closeEssentials(); });
$("ess-save").addEventListener("click", saveEssentials);
all("[data-ess-contract]", document).forEach(function (box) {
  box.addEventListener("change", function () {
    var twin = el.form.querySelector('[data-field="contracts"][value="' + box.value + '"]');
    if (twin) { twin.checked = box.checked; syncConditions(); changed(); }
  });
});
combo($("ess-job"), $("ess-job-results"), function (q, done) {
  // The catalogue only: a custom job needs the full editor.
  searchJobs(q, function (items, error) { done(items.filter(function (item) { return !item.custom; }), error); });
}, function (item) { addJob(item.id); });
combo($("ess-place"), $("ess-place-results"), searchPlaces, function (item) {
  addZone(item);
  // A city alone is a dot: the first answer takes in its surroundings.
  var info = placeInfo[item.id];
  var zone = state.zones.filter(function (z) { return z.place === item.id; })[0];
  if (zone && info && info.kind === "city" && !zone.radius_km) { zone.radius_km = 25; renderZones(); changed(); }
});
$("custom-open").addEventListener("click", function () { openCustom(""); });
$("custom-add").addEventListener("click", addCustom);
$("custom-cancel").addEventListener("click", function () { $("custom-form").hidden = true; });
$("custom-form").addEventListener("keydown", function (event) {
  if (event.key === "Enter" && event.target.id === "custom-label") { event.preventDefault(); addCustom(); }
});

combo($("job-search"), $("job-results"), searchJobs, function (item) {
  if (item.custom) { openCustom(item.custom); } else { addJob(item.id); }
});
zoneCombo = combo($("zone-search"), $("zone-results"), searchPlaces, addZone);
combo($("liked-search"), $("liked-results"), searchCompanies, addLiked);
combo($("blocked-search"), $("blocked-results"), searchCompanies, addBlocked);

buildTokenEditors();
["baseline", "remote-city"].forEach(function (id) {
  combo($(id + "-search"), $(id + "-search-results"), searchCities, function (item) {
    $(id).value = item.value; syncCities(); changed();
  });
  $(id + "-search").addEventListener("input", function () {
    $(id).value = "";
    $(id + "-selection").textContent = t("Pick a city from the results.");
    changed();
  });
  $(id + "-search").addEventListener("blur", function () {
    if (!$(id + "-search").value.trim()) { $(id).value = ""; syncCities(); changed(); }
  });
});
// Where the reader lives: a city of the gazetteer, for the commute axis.
var homeLabel = "";
function syncHome() {
  $("home-search").value = homeLabel;
  $("home-selection").textContent = $("home-place").value
    ? t("Selected: {city}", { city: homeLabel || $("home-place").value }) : t("No city selected.");
}
combo($("home-search"), $("home-search-results"), function (q, done) {
  if (q.length < 2) { done([]); return; }
  fetchJson(PLACES_API + "?" + new URLSearchParams({ q: q, limit: "10", kind: "city" }), function (body, error) {
    done(body.places.map(function (place) { return { label: place.label, hint: placeContext(place), id: place.id }; }), error);
  }, { places: [] });
}, function (item) { $("home-place").value = item.id; homeLabel = item.label; syncHome(); changed(); });
$("home-search").addEventListener("blur", function () {
  if (!$("home-search").value.trim()) { $("home-place").value = ""; homeLabel = ""; syncHome(); changed(); }
});
combo($("custom-family-search"), $("custom-family-search-results"), function (q, done) {
  done(options.role_families.filter(function (code) { return fold(familyLabel(code)).indexOf(fold(q)) >= 0; }).map(function (code) { return { label: familyLabel(code), value: code }; }));
}, function (item) { $("custom-family").value = item.value; $("custom-family-search").value = item.label; updateCustomPreview(); });
$("custom-label").addEventListener("input", updateCustomPreview);
$("family-search").addEventListener("input", renderFamilies);
$("stack-category").addEventListener("change", function () {
  ["stack-known", "stack-wanted"].forEach(function (id) { renderTokens(tokenEditors[id]); });
});
all("[data-place-kind]").forEach(function (b) {
  b.addEventListener("click", function () {
    placeKind = b.getAttribute("data-place-kind");
    all("[data-place-kind]").forEach(function (other) { other.setAttribute("aria-pressed", other === b ? "true" : "false"); });
    $("zone-search").focus(); zoneCombo.refresh();
  });
});
$("place-country").addEventListener("change", function () { $("zone-search").focus(); zoneCombo.refresh(); });
$("levels-clear").addEventListener("click", function () { all('[data-field="levels"] input').forEach(function (input) { input.checked = false; }); changed(); });
all("[data-digest-size]").forEach(function (b) { b.addEventListener("click", function () { $("digest-size").value = b.getAttribute("data-digest-size"); changed(); }); });
$("experience-add").addEventListener("click", function () {
  state.profile.experiences = state.profile.experiences || [];
  if (state.profile.experiences.length >= 20) { return; }
  state.profile.experiences.push({}); renderExperiences();
  $("profile-experiences").lastElementChild.querySelector("input").focus();
});
$("simplify-exclusions").addEventListener("click", function () {
  var editor = tokenEditors["title-exclude"];
  editor.values = editor.values.filter(function (word) {
    var level = exclusionLevel(word); if (!level) { return true; }
    all('[data-field="excluded_levels"] input').forEach(function (box) { if (box.value === level) { box.checked = true; } });
    all('[data-field="levels"] input').forEach(function (box) { if (box.value === level) { box.checked = false; } });
    return false;
  });
  renderTokens(editor); syncExclusionImport(); changed();
});
combo($("sector-search"), $("sector-search-results"), function (q, done) {
  done(Object.keys(options.sectors).filter(function (code) { return code !== "autre" && !(code in state.sectors) && fold(options.sectors[code]).indexOf(fold(q)) >= 0; }).map(function (code) { return { label: options.sectors[code], value: code }; }));
}, function (item) { state.sectors[item.value] = 3; renderSectors(); changed(); });
el.reset.addEventListener("click", function () {
  clearError(); fill(loaded);
  $("custom-form").hidden = true;
  all(".combo input").forEach(function (input) { if (input.id.indexOf("-search") < 0 || ["baseline-search", "remote-city-search"].indexOf(input.id) < 0) { input.value = ""; } });
  all(".listbox").forEach(function (list) { list.hidden = true; });
  syncCities(); changed();
});
window.addEventListener("beforeunload", function (event) { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
var mobilePreview = window.matchMedia("(max-width: 760px)");
function adaptPreview() { $("preview-disclosure").open = !mobilePreview.matches; }
adaptPreview(); mobilePreview.addEventListener("change", adaptPreview);

// --- CV import (UX phase 4) ----------------------------------------------------
// The server reads the CV and proposes fields; nothing is saved. Each field is
// a checkbox: ticked when the form's field is empty, or when it only adds
// (jobs, skills, languages, experiences); unticked when it would replace what
// the reader wrote. "Fill the form" puts the ticked ones in, and the usual
// save does the rest.
var CV_API = "/board/api/preferences/cv";
var cvDialog = $("cv-dialog");
var cvProposal = null;
var CV_TEXTS = { headline: t("Headline"), positioning: t("Positioning"), education: t("Education") };

function cvStatus(text) { $("cv-status").textContent = text || ""; }

function cvOpen() {
  if (!cvDialog || typeof cvDialog.showModal !== "function" || readOnly()) { return; }
  $("cv-read").hidden = false; $("cv-review").hidden = true; cvStatus("");
  cvDialog.showModal();
}

function cvClip(text, n) { text = String(text || ""); return text.length > n ? text.slice(0, n - 1) + "…" : text; }

function cvExperienceKey(row) { return fold((row.role || "") + "|" + (row.company || "")); }

// One choice: {key, label, detail, checked, apply}.
function cvChoices(found) {
  var out = [];
  var details = found.profile_details || {};
  Object.keys(CV_TEXTS).forEach(function (key) {
    if (!details[key]) { return; }
    var mine = (state.profile[key] || "").trim();
    if (mine === details[key].trim()) { return; }
    out.push({ key: key, label: CV_TEXTS[key], detail: cvClip(details[key], 160),
      note: mine ? t("Replaces what you wrote") : "", checked: !mine,
      apply: function () { state.profile[key] = details[key]; } });
  });
  var known = (state.profile.experiences || []).map(cvExperienceKey);
  var fresh = (details.experiences || []).filter(function (row) { return known.indexOf(cvExperienceKey(row)) < 0; });
  var room = 20 - (state.profile.experiences || []).length;
  fresh = fresh.slice(0, Math.max(0, room));
  if (fresh.length) {
    out.push({ key: "experiences", label: tn(fresh.length, "{n} experience", "{n} experiences"),
      detail: fresh.slice(0, 3).map(function (row) { return [row.role, row.company].filter(Boolean).join(" · "); }).join(" ; ") + (fresh.length > 3 ? " ; …" : ""),
      note: known.length ? t("Added after yours") : "", checked: true,
      apply: function () { state.profile.experiences = (state.profile.experiences || []).concat(fresh.map(function (row) { return Object.assign({}, row); })); } });
  }
  var jobs = (found.jobs || []).filter(function (id) { return catalogJob(id) && state.jobs.indexOf(id) < 0; });
  if (jobs.length) {
    out.push({ key: "jobs", label: t("Jobs searched"), detail: jobs.map(function (id) { return catalogJob(id).label; }).join(", "),
      note: state.jobs.length ? t("Added to yours") : "", checked: true,
      apply: function () { jobs.forEach(function (id) { state.jobs.push(id); state.families[catalogJob(id).family] = "wanted"; }); } });
  }
  [["stack_known", "stack-known", t("Skills")], ["languages", "languages", t("Working languages")]].forEach(function (entry) {
    var editor = tokenEditors[entry[1]];
    if (!editor || !found[entry[0]]) { return; }
    var keys = editor.values.map(function (v) { return tokenKey(editor.field, v); });
    var add = found[entry[0]].filter(function (v) { return keys.indexOf(tokenKey(editor.field, v)) < 0; });
    if (!add.length) { return; }
    out.push({ key: entry[0], label: entry[2], detail: add.map(function (v) { return tokenLabel(editor.field, v); }).join(", "),
      note: editor.values.length ? t("Added to yours") : "", checked: true,
      apply: function () { editor.values = editor.values.concat(add); renderTokens(editor); } });
  });
  if (found.years_experience) {
    var years = $("years");
    var mine = years && years.value ? Number(years.value) : 0;
    if (years && mine !== found.years_experience) {
      out.push({ key: "years_experience", label: t("Years of experience"), detail: String(found.years_experience),
        note: mine ? t("Replaces {n}", { n: mine }) : "", checked: !mine,
        apply: function () { years.value = found.years_experience; } });
    }
  }
  return out;
}

function cvReview(body) {
  cvProposal = cvChoices(body.proposal || {});
  var box = $("cv-choices"); box.replaceChildren();
  var words = { pdf: t("PDF read"), linkedin: t("LinkedIn profile read"), text: t("Text read") };
  if (!cvProposal.length) {
    $("cv-found").textContent = t("{source}, but nothing new for your form: it already says what this CV says.", { source: words[body.source] || words.text });
    $("cv-apply").hidden = true;
  } else {
    $("cv-found").textContent = t("{source}. Untick what you do not want; you can still edit everything before saving.", { source: words[body.source] || words.text });
    $("cv-apply").hidden = false;
  }
  cvProposal.forEach(function (choice, index) {
    var label = make("label", { className: "cv-choice" });
    var box2 = make("input", { type: "checkbox", "data-cv-choice": index });
    box2.checked = choice.checked;
    label.appendChild(box2);
    var text = make("span");
    text.appendChild(make("strong", null, choice.label));
    if (choice.note) { text.appendChild(make("span", { className: "cv-note" }, choice.note)); }
    text.appendChild(make("span", { className: "cv-detail" }, choice.detail));
    label.appendChild(text);
    box.appendChild(label);
  });
  $("cv-read").hidden = true; $("cv-review").hidden = false; cvStatus("");
  var first = box.querySelector("input") || $("cv-back");
  first.focus();
}

function cvSubmit(event) {
  event.preventDefault();
  var file = $("cv-file").files && $("cv-file").files[0];
  var text = $("cv-text").value.trim();
  if (!file && !text) { cvStatus(t("Choose a file or paste the text of your CV.")); return; }
  var request;
  if (file) {
    if (file.size > 5 * 1024 * 1024) { cvStatus(t("This file is over 5 MB: export a lighter PDF.")); return; }
    var data = new FormData(); data.append("file", file, file.name);
    request = { method: "POST", body: data };
  } else {
    request = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text }) };
  }
  $("cv-submit").disabled = true;
  cvStatus(t("Reading your CV… about twenty seconds."));
  fetch(CV_API, request).then(function (response) {
    return response.json().catch(function () { return {}; }).then(function (body) {
      if (!response.ok) { throw new Error(body.message || t("The CV could not be read this time: try again in a moment.")); }
      return body;
    });
  }).then(cvReview).catch(function (error) {
    cvStatus(error.message);
  }).then(function () { $("cv-submit").disabled = false; });
}

function cvApply(event) {
  event.preventDefault();
  var used = 0;
  all("[data-cv-choice]", $("cv-choices")).forEach(function (box) {
    if (box.checked) { cvProposal[Number(box.getAttribute("data-cv-choice"))].apply(); used++; }
  });
  if (!used) { cvStatus(t("Tick at least one line, or close.")); return; }
  all("[data-profile-key]").forEach(function (input) { input.value = state.profile[input.getAttribute("data-profile-key")] || ""; });
  renderExperiences(); renderFamilies(); renderJobs(); renderEssentials();
  changed();
  cvDialog.close();
  $("cv-file").value = ""; $("cv-text").value = "";
  el.dirty.textContent = t("Form filled from your CV: check it, then save.");
}

if (cvDialog && typeof cvDialog.showModal === "function") {
  all("[data-cv-open]", document).forEach(function (b) { b.addEventListener("click", cvOpen); });
  cvDialog.querySelector("[data-close]").addEventListener("click", function () { cvDialog.close(); });
  $("cv-read").addEventListener("submit", cvSubmit);
  $("cv-review").addEventListener("submit", cvApply);
  $("cv-back").addEventListener("click", function () { $("cv-read").hidden = false; $("cv-review").hidden = true; cvStatus(""); $("cv-file").focus(); });
} else {
  all("[data-cv-open]", document).forEach(function (b) { b.hidden = true; });
}

// The last copy first (same tab, same account): the form is there at once,
// then the server's, unless the reader has started editing.
var cachedPrefs = window.TJCache ? window.TJCache.get("prefs") : null;
if (cachedPrefs) { try { show(cachedPrefs); } catch (e) { cachedPrefs = null; } }
fetch(API, { headers: { Accept: "application/json" } }).then(function (response) {
  if (response.status === 401) { window.location = LOGIN; return null; }
  if (!response.ok) { throw new Error(String(response.status)); }
  return response.json();
}).then(function (payload) {
  if (!payload) { return; }
  if (window.TJCache) { window.TJCache.set("prefs", payload); }
  if (!cachedPrefs || (!dirty && JSON.stringify(payload) !== JSON.stringify(cachedPrefs))) { show(payload); }
}).catch(function () {
  el.dirty.textContent = t("Loading failed");
  showError(null, t("Could not load your expectations. Reload the page."));
});
