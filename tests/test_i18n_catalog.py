"""The French catalog against the sources.

Every English msgid the code shows must have its French entry: a forgotten
one would show up in English to a French reader, silently. And every entry
must still be used somewhere, or the catalog rots.

Recognised call sites:
- HTML pages: `{{msgid}}`;
- JavaScript: `t("msgid"…)` and `tn(n, "singular", "plural"…)`;
- Python: `t(request, "msgid")`, `tr("msgid")`, `gettext(lang, "msgid")`,
  `ngettext(lang, n, "singular", "plural")`, `lazy("msgid")`, and
  `N_("msgid")`, the marker for a text translated later from a table.
"""
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CATALOG = json.loads((SRC / "i18n" / "fr.json").read_text(encoding="utf-8"))
# This instance's extensions speak through the same catalogue: their texts
# are checked, and count as uses, like the core's.
ROOTS = [path for path in (SRC, ROOT / "perso" / "job_hunter_perso",
                           ROOT / "pro" / "tamis_jobs_pro") if path.is_dir()]


def _files(pattern: str):
    for root in ROOTS:
        yield from sorted(root.rglob(pattern))

_HTML = re.compile(r"\{\{([^{}<>]+?)\}\}")
_JS_STRING = r'"((?:[^"\\\n]|\\.)*)"'
_JS_T = re.compile(r"(?<![\w.$])t\(\s*" + _JS_STRING)
_JS_TN = re.compile(r"(?<![\w.$])tn\([^,()]+(?:\([^()]*\))?[^,()]*,\s*"
                    + _JS_STRING + r"\s*,\s*" + _JS_STRING)
_PY_CALLS = {"t": 1, "tr": 0, "gettext": 1, "ngettext": 2, "lazy": 0,
             "N_": 0}


def _js_unescape(text: str) -> str:
    return json.loads('"' + text + '"')


def _html_msgids():
    for path in _files("*.html"):
        for match in _HTML.finditer(path.read_text(encoding="utf-8")):
            yield path, match.group(1).strip()


def _js_msgids():
    for path in _files("*.js"):
        if path.name == "runtime.js":
            continue
        source = path.read_text(encoding="utf-8")
        for match in _JS_T.finditer(source):
            yield path, _js_unescape(match.group(1))
        for match in _JS_TN.finditer(source):
            yield path, _js_unescape(match.group(1))


def _py_msgids():
    for path in _files("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.id if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute) else None)
            if name not in _PY_CALLS:
                continue
            index = _PY_CALLS[name]
            if len(node.args) > index:
                arg = node.args[index]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    yield path, arg.value


def _all_msgids():
    yield from _html_msgids()
    yield from _js_msgids()
    yield from _py_msgids()


def test_every_shown_text_has_its_french_entry():
    missing = sorted({(str(path.relative_to(ROOT)), msgid)
                      for path, msgid in _all_msgids() if msgid not in CATALOG})
    assert not missing, "\n".join(f"{p}: {m!r}" for p, m in missing)


def test_every_french_entry_is_still_used():
    """An entry counts as used when its msgid appears verbatim in a source
    file: tables translated later (`N_`) and data catalogs count too."""
    sources = "\n".join(
        p.read_text(encoding="utf-8") for p in _files("*")
        if p.suffix in {".py", ".js", ".html", ".yaml"})
    sources += (ROOT / "config" / "taxonomy.yaml").read_text(encoding="utf-8")
    # Python joins adjacent literals: a msgid split over several lines only
    # exists whole in the syntax tree.
    sources += "\n".join(
        node.value for path in _files("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str))
    unused = [msgid for msgid in CATALOG
              if msgid not in sources
              and json.dumps(msgid, ensure_ascii=False)[1:-1] not in sources]
    assert not unused, "\n".join(map(repr, unused))
