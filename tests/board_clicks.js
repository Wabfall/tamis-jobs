/* The front end's only executable test.

   `board.js` has no suite: the page is a viewer, and the plan accepts that.
   But a defect cost a debugging session — judging a job made it leave the
   current filter, its buttons disappeared with it, and the next click fell
   into the void. Seen from the page, "Non" did not work.

   So we mount a minimal DOM — enough for event delegation and `closest()` —
   then really click and look at what goes out on the network. Run by
   `tests/test_board_clicks.py`, skipped if `node` is missing.

   Usage: node tests/board_clicks.js <static folder>  */
"use strict";

const fs = require("fs");
const path = require("path");

const root = process.argv[2] || path.join(__dirname, "..", "src", "desk", "static");
const html = fs.readFileSync(path.join(root, "board.html"), "utf8");
const js = fs.readFileSync(path.join(root, "board.js"), "utf8");

/* ---------- a just-sufficient DOM ---------- */

function El(tag) {
  return {
    tag, parent: null, children: [], attrs: {}, listeners: {},
    value: "", textContent: "", hidden: false, dataset: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    style: { setProperty() {}, removeProperty() {} },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    hasAttribute(k) { return k in this.attrs; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    appendChild(c) { c.parent = this; this.children.push(c); return c; },
    scrollIntoView() {}, focus() {},
    closest(sel) {
      let n = this;
      while (n) { if (matches(n, sel)) return n; n = n.parent; }
      return null;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      (function walk(n) {
        for (const c of n.children) { if (matches(c, sel)) out.push(c); walk(c); }
      })(this);
      return out;
    },
    get innerHTML() { return this._html || ""; },
    set innerHTML(v) { this._html = v; this.children = parse(v, this); },
  };
}

function matches(node, sel) {
  return sel.split(",").some((one) => {
    const m = one.trim().match(/^([a-z]*)((?:\[[^\]]+\]|\.[\w-]+)*)$/i);
    if (!m) return false;
    if (m[1] && node.tag !== m[1]) return false;
    for (const part of m[2].match(/\[[^\]]+\]|\.[\w-]+/g) || []) {
      if (part[0] === ".") {
        if (!(node.attrs.class || "").split(/\s+/).includes(part.slice(1))) return false;
      } else {
        const a = part.slice(1, -1).split("=");
        if (!(a[0] in node.attrs)) return false;
        if (a.length > 1 && node.attrs[a[0]] !== a[1].replace(/^["']|["']$/g, "")) return false;
      }
    }
    return true;
  });
}

const VOID = ["br", "img", "input", "hr", "meta", "link"];

function parse(str, parent) {
  const top = { children: [] };
  const stack = [{ node: parent, list: top.children }];
  const re = /<(\/?)([a-z0-9]+)([^>]*?)(\/?)>/gi;
  let m;
  while ((m = re.exec(str))) {
    const [, closing, tag, rawAttrs, selfClose] = m;
    if (closing) { if (stack.length > 1) stack.pop(); continue; }
    const el = El(tag.toLowerCase());
    const here = stack[stack.length - 1];
    el.parent = here.node;
    for (const a of rawAttrs.match(/[\w-]+="[^"]*"/g) || []) {
      const i = a.indexOf("=");
      el.attrs[a.slice(0, i)] = a.slice(i + 2, -1);
    }
    here.list.push(el);
    if (!selfClose && VOID.indexOf(el.tag) < 0) stack.push({ node: el, list: el.children });
  }
  return top.children;
}

function click(node) {
  fire(node, "click");
}

// Delegation climbs the tree: we replay the bubbling by hand, for lack of real
// propagation. `focusout` goes through here like the rest — it is what the
// page listens to in order to send a sentence.
function fire(node, type) {
  const ev = { type, target: node, preventDefault() {}, stopPropagation() {} };
  for (let n = node; n; n = n.parent) {
    for (const fn of n.listeners[type] || []) fn.call(n, ev);
  }
}

/* ---------- the document, built from the real shell ---------- */

const registry = new Map();
for (const id of [...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1])) {
  const el = El("div");
  el.attrs.id = id;
  // Segmented groups carry real buttons: segBind reads their data-v.
  const block = html.match(new RegExp('id="' + id + '"([\\s\\S]*?)</div>'));
  for (const b of (block ? block[1].match(/<button[^>]*>/g) : null) || []) {
    const node = El("button");
    for (const a of b.match(/[\w-]+="[^"]*"/g) || []) {
      const i = a.indexOf("=");
      node.attrs[a.slice(0, i)] = a.slice(i + 2, -1);
    }
    el.appendChild(node);
  }
  registry.set(id, el);
}

// Listeners set on `document` and `window` are kept, not thrown away: the page
// rereads the database when focus returns, and it is the only way to replay
// that return without a browser.
const globals = { document: {}, window: {} };
const keep = (where) => function (type, fn) {
  (globals[where][type] = globals[where][type] || []).push(fn);
};

function fireGlobal(where, type) {
  for (const fn of globals[where][type] || []) fn.call(null, { type });
}

// The mode buttons (Sort / Workbench) have no id: the page finds them through
// `.modes button`. We build them from the shell too, to be able to switch to
// the workbench.
const modes = [...html.matchAll(/<button[^>]*data-mode="([^"]+)"[^>]*>/g)]
  .map((m) => {
    const node = El("button");
    node.attrs["data-mode"] = m[1];
    return node;
  });

global.document = {
  getElementById: (id) => registry.get(id) || null,
  querySelector: () => null,
  querySelectorAll: (sel) => (sel === ".modes button" ? modes : []),
  addEventListener: keep("document"), createElement: (t) => El(t),
  body: El("body"), readyState: "complete", hidden: false,
};
// Timers serve the error banner (`flash`): without them, a refusal shown from
// the page would raise instead of displaying.
global.window = { addEventListener: keep("window"), location: { hash: "" },
                  setTimeout: () => 0, clearTimeout() {} };
global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
// `navigator` is read-only since Node 21: assigning it would raise in strict
// mode. We redefine it, and only if it is missing.
if (!global.navigator) {
  Object.defineProperty(global, "navigator", { value: { language: "fr" } });
}

const JOB = {
  id: "abc123", url: "https://exemple/1", title: "Analytics Engineer",
  company: "Decathlon", location: "Nantes", region: "grand_ouest",
  source: "greenhouse", contract: "permanent", tier: "A", theme: "data",
  score: 84, score_growth: 75, score_passion: 70, score_stack: 85,
  score_money: 60, score_housing: 40, salary_min: 50000, salary_max: 62000,
  salary_is_estimated: false, tjm_min: null, tjm_max: null,
  duration_months: null, renewable: null, work_mode: "hybrid", remote: false,
  seniority_fit: "match", posted_at: "2026-09-10", first_seen: "2026-09-11",
  last_seen: "2026-09-18", alerted: false, vote: null, rating: null,
  reasons: [], comment: null, status: null,
};

// What the next database read will return. Mutable: the board rereads on a
// focus return, and we use that reread to check that a question settled
// elsewhere ends up disappearing from the page.
let board = { read_at: "2026-09-19T10:00:00+00:00", count: 1,
                jobs: [JOB], pending_mail: [] };

const network = [];
global.fetch = (url, opts) => {
  const method = (opts && opts.method) || "GET";
  if (method !== "GET") {
    network.push(method + " " + url.replace(/^.*\/api/, "") + " " + ((opts && opts.body) || ""));
  }
  const body = /\/api\/jobs$/.test(url)
    ? board
    : { id: JOB.id, summary: "A summary.", risks: [], missing_skills: [],
        description_partial: false, language_required: null, housing_note: null };
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve(body), text: () => Promise.resolve(""),
  });
};

// The page's strings come from the language runtime, in French here: the
// assertions below read the French interface.
const i18nDir = path.join(root, "..", "..", "i18n");
global.window.I18N = { lang: "fr", languages: { fr: "Français", en: "English" },
  messages: JSON.parse(fs.readFileSync(path.join(i18nDir, "fr.json"), "utf8")) };
new Function(fs.readFileSync(path.join(i18nDir, "runtime.js"), "utf8"))();
global.t = global.window.t;
global.tn = global.window.tn;

new Function(js)();

/* ---------- what we check ---------- */

const rows = registry.get("rows");
let failures = 0;

function check(label, condition, detail) {
  console.log((condition ? "  OK    " : "  FAIL  ") + label + (detail ? " — " + detail : ""));
  if (!condition) failures++;
}

function clickOn(attr) {
  const b = rows.querySelectorAll("button[" + attr + "]")[0];
  if (b) click(b);
  return !!b;
}

const after = (ms) => new Promise((r) => setTimeout(r, ms));

function clickRating(n) {
  const b = rows.querySelectorAll('button[data-n="' + n + '"]')[0];
  if (b) click(b);
  return !!b;
}

(async () => {
  await after(150);
  check("the row is rendered", rows.querySelectorAll("div[data-row]").length === 1);

  // The default filter is "To judge". Each rating takes the row out of it: if
  // it disappears, the next buttons no longer exist and the click falls into
  // the void, with no request or message. That is the defect kept closed.
  check("click on 5: the button exists", clickRating(5));
  await after(60);
  check("the rated row stays at hand", clickOn("data-post-btn"),
          "otherwise \"Postulé\" disappeared with it");
  await after(60);
  check("one can change one's mind to 2", clickRating(2),
          "otherwise the rating strip disappeared with it");
  await after(60);

  check("the 5 was sent", network.some((r) => /"rating":5/.test(r)));
  check("the Postulé was sent", network.some((r) => /"status":"sent"/.test(r)));
  check("the 2 was sent", network.some((r) => /"rating":2/.test(r)),
          network.join(" | ") || "nothing was sent");

  // A second click on the rating already set removes it: it is the only path
  // to the DELETE from the page.
  clickRating(2);
  await after(60);
  check("the removal was sent", network.some((r) => /^DELETE .*verdict/.test(r)),
          network.join(" | "));

  // U puts back what the last rating changed: the 2 has just been removed,
  // so undoing writes the 2 again.
  const press = (key) => {
    for (const fn of globals.document.keydown || []) {
      fn.call(null, { type: "keydown", key, target: { tagName: "BODY" }, preventDefault() {} });
    }
  };
  const sentBefore = network.length;
  press("u");
  await after(60);
  check("U undoes the last rating", network.slice(sentBefore).some((r) => /^POST .*verdict .*"rating":2/.test(r)),
          network.slice(sentBefore).join(" | ") || "nothing was sent");
  const sentAgain = network.length;
  press("u");
  await after(60);
  check("a second U has nothing left to undo", network.length === sentAgain,
          network.slice(sentAgain).join(" | "));
  // Back to no rating, as the next steps expect.
  clickRating(2);
  await after(60);

  // The sentence goes out on focusout, not on typing. The panel only opens on a
  // chosen row: without this click, it shows "pick an ad" and the field exists
  // nowhere.
  clickOn("data-pick");
  await after(60);
  clickRating(1);
  await after(60);
  const field = registry.get("panel").querySelectorAll("textarea[data-say]")[0];
  check("the text field is there", !!field);
  if (field) {
    field.value = "Boite en plan social depuis mars.";
    fire(field, "input");
    check("typing alone sends nothing",
            !network.some((r) => /plan social/.test(r)));
    fire(field, "focusout");
    await after(60);
    check("the sentence goes out on focusout",
            network.some((r) => /plan social/.test(r)), network.join(" | "));
  }

  // Changing filter starts from a clean view. The job is now judged and
  // applied to: it no longer belongs under "To judge", and the hold must not
  // keep it there — otherwise the list would fill with rows the filter
  // excludes.
  const seg = registry.get("f-state");
  click(seg.querySelectorAll('button[data-v=todo]')[0]);
  await after(60);
  check("a filter change releases the held row",
          rows.querySelectorAll("div[data-row]").length === 0,
          rows.querySelectorAll("div[data-row]").length + " row(s) left");

  /* ---------- the "email to confirm" badge ---------- */

  // The filter stayed on "To judge", and that is the whole point of the case:
  // an email question almost always lands on an application already sent,
  // which this filter discards. If the row does not survive it, the badge
  // appears nowhere and is useless.
  // `JOB` was rated and applied to by the clicks above — the optimistic write
  // works on the object itself. So we start again from a blank verdict,
  // otherwise the neighbour would be "applied" too, would leave the filter,
  // and the pending row would end up alone: the ordering would then pass for
  // correct without having ordered anything.
  const fresh = (extra) => Object.assign({}, JOB, {
    vote: null, rating: null, reasons: [], comment: null, status: null,
  }, extra);
  const TOP = fresh({ id: "haut", score: 99 });
  const PENDING = fresh({ id: "attente", score: 12, status: "sent" });
  const lines = () => rows.querySelectorAll("div[data-row]");
  const badges = () => rows.querySelectorAll("span.chip.q");
  const names = () => lines().map((l) => l.attrs["data-row"]).join(",") || "none";

  board = { read_at: "2026-09-19T11:00:00+00:00", count: 2,
              jobs: [TOP, PENDING], pending_mail: ["attente"] };
  fireGlobal("window", "focus");
  await after(80);

  check("a focus return rereads the database", lines().length > 0,
          "no row: the reread was not sent");
  check("the pending application survives the default filter",
          lines().some((l) => l.attrs["data-row"] === "attente"), names());
  // Both, otherwise the ordering tested below would have nothing to order.
  check("the neighbour stays displayed with it", lines().length === 2, names());
  check("it carries the badge, and it alone", badges().length === 1,
          badges().length + " badge(s)");
  check("it goes first despite a lower score",
          lines()[0] && lines()[0].attrs["data-row"] === "attente", names());
  check("the count announces it before one looks",
          /à confirmer/.test(registry.get("counts").innerHTML),
          registry.get("counts").innerHTML);

  // Settled from Telegram, or from the phone: the list comes back empty and the
  // row, which only held through it, goes back under its filter.
  board = { read_at: "2026-09-19T11:05:00+00:00", count: 2,
              jobs: [TOP, PENDING], pending_mail: [] };
  fireGlobal("window", "focus");
  await after(80);

  check("the badge leaves with the question", badges().length === 0,
          badges().length + " badge(s) left");
  check("and the row falls back under the filter",
          !lines().some((l) => l.attrs["data-row"] === "attente"), names());

  /* ---------- an application the email moved forward ---------- */

  // The email sets "acknowledged" or "interview" on its own. For the board,
  // these are applications sent like the others: treating them as not applied
  // would send them back to the workbench, and a "Postulé" clicked on them
  // would move them back to "sent". A rejection, though, is not filed as
  // applied: the row falls back under its rating.
  const ACKED = fresh({ id: "accuse", score: 90, rating: 5, vote: "up",
                        status: "acknowledged" });
  const INTERVIEW = fresh({ id: "entretien", score: 80, rating: 4, vote: "up",
                           status: "interview" });
  const REJECTED = fresh({ id: "refus", score: 75, rating: 5, vote: "up",
                       status: "rejected" });
  const FREE = fresh({ id: "libre", score: 70, rating: 5, vote: "up" });
  // Rated 5 and not marked "To apply": a good offer one is not going for
  // (2026-12-04). The rating no longer decides the workbench.
  const LIKED = fresh({ id: "aimee", score: 65, rating: 5, vote: "up" });
  board = { read_at: "2026-09-19T11:10:00+00:00", count: 5,
              jobs: [ACKED, INTERVIEW, REJECTED, FREE, LIKED], pending_mail: [],
              shortlist: ["libre"] };
  fireGlobal("window", "focus");
  await after(80);

  click(seg.querySelectorAll("button[data-v=sent]")[0]);
  await after(60);
  check("\"Postulé\" shows what the email moved forward",
          names() === "accuse,entretien", names());
  check("and the button is pressed there",
          lines().length === 2 &&
          lines().every((l) => l.attrs["data-post"] === "1"), names());
  check("the count files them as applied",
          /2 postulé/.test(registry.get("counts").innerHTML),
          registry.get("counts").innerHTML);

  const before = network.length;
  const clicked = clickOn("data-post-btn");
  await after(60);
  check("a \"Postulé\" on a more advanced application sends nothing",
          clicked && network.length === before,
          clicked ? network.slice(before).join(" | ") : "no button");
  check("and the banner says where to move it instead",
          /sous « Candidature »/.test(registry.get("flash").textContent),
          registry.get("flash").textContent || "nothing shown");

  click(modes.find((b) => b.attrs["data-mode"] === "etabli"));
  await after(60);
  // The workbench is the pipeline: what is left to prepare, then the
  // applications under way by stage. The refusal is an exit and leaves it.
  check("the workbench reads as the pipeline, exits left out",
          names() === "libre,accuse,entretien", names());
  check("a 5 without “To apply” stays out of the workbench",
          names().indexOf("aimee") < 0, names());

  // "To apply" from the keyboard puts it in, and says so to the server.
  click(modes.find((b) => b.attrs["data-mode"] === "tri"));
  await after(60);
  const sent = network.length;
  const aimed = clickOn("data-aim");
  await after(60);
  check("“To apply” is sent on its own route",
          aimed && network.slice(sent).some((l) => /POST \/jobs\/.+\/shortlist/.test(l)),
          aimed ? network.slice(sent).join(" | ") : "no button");

  console.log(failures ? "\n" + failures + " CHECK(S) FAILED" : "\nALL PASSED");
  process.exit(failures ? 1 : 0);
})();
