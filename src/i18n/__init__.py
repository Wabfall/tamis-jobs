"""Interface languages.

The source text is English: every user-facing string is written in English in
the code, the HTML and the JavaScript, and serves as its own message id. Each
other language has a catalog, `<lang>.json`, mapping those English ids to
their translation. A missing entry falls back to the English text, so an
untranslated string shows up in English rather than breaking the page.

Two conventions shared with the browser runtime (`runtime.js`):

- context: a msgid may start with `context|` (lowercase letters, digits,
  `_`, `.` or `-`) when the same English word needs two translations, e.g.
  `lane|All` versus `state|All`. The English rendering drops the prefix;
- plurals: `ngettext` is keyed by the singular msgid, and the catalog stores
  a `[singular, plural]` pair. French uses the singular for 0 and 1.

Placeholders are `{name}` and are filled with `str.format`-like substitution
that leaves unknown placeholders untouched.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

LANGUAGES = ("fr", "en")
DEFAULT_LANGUAGE = "fr"
LANGUAGE_NAMES = {"fr": "Français", "en": "English"}

_DIR = Path(__file__).parent
_CONTEXT = re.compile(r"^[a-z0-9_.-]+\|")
_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def normalise(language) -> str | None:
    """A supported language code, or None. Accepts `en-GB`, `EN`, ` fr `."""
    if not isinstance(language, str):
        return None
    code = language.strip().lower().replace("_", "-").split("-")[0]
    return code if code in LANGUAGES else None


def negotiate(accept_language: str | None) -> str:
    """The best supported language for an `Accept-Language` header."""
    choices = []
    for index, part in enumerate((accept_language or "").split(",")):
        tag, _, params = part.strip().partition(";")
        quality = 1.0
        for param in params.split(";"):
            key, _, value = param.strip().partition("=")
            if key == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        code = normalise(tag)
        if code and quality > 0:
            choices.append((-quality, index, code))
    return min(choices)[2] if choices else DEFAULT_LANGUAGE


@lru_cache(maxsize=None)
def catalog(language: str) -> dict:
    """The translations of one language. English has none: it is the source."""
    path = _DIR / f"{language}.json"
    if language == "en" or not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def strip_context(msgid: str) -> str:
    return _CONTEXT.sub("", msgid, count=1)


def _fill(text: str, params: dict) -> str:
    if not params:
        return text
    return _PLACEHOLDER.sub(
        lambda m: str(params[m.group(1)]) if m.group(1) in params
        else m.group(0), text)


def gettext(language: str | None, msgid: str, **params) -> str:
    """`msgid` in `language`, with its `{placeholders}` filled."""
    found = catalog(normalise(language) or DEFAULT_LANGUAGE).get(msgid)
    if isinstance(found, list):
        found = found[0]
    return _fill(found if found else strip_context(msgid), params)


def ngettext(language: str | None, n: int, singular: str, plural: str,
             **params) -> str:
    """The singular or plural form for `n`; `{n}` is always available."""
    code = normalise(language) or DEFAULT_LANGUAGE
    many = n > 1 if code == "fr" else n != 1
    found = catalog(code).get(singular)
    if isinstance(found, list) and len(found) == 2:
        text = found[1] if many else found[0]
    else:
        text = strip_context(plural if many else singular)
    return _fill(text, {"n": n, **params})


class LazyText(str):
    """An English message that remembers how to translate itself.

    Domain code has no request and no user: it raises
    `ValueError(lazy("..."))`, which reads as plain English in logs and tests,
    and the web or Telegram layer calls `localise(language, error)` to show it
    in the reader's language.
    """

    msgid: str
    params: dict

    def __new__(cls, msgid: str, **params):
        text = super().__new__(cls, _fill(strip_context(msgid), params))
        text.msgid = msgid
        text.params = params
        return text

    def translate(self, language: str | None) -> str:
        # A parameter may itself be lazy (a label inside a sentence).
        params = {key: value.translate(language)
                  if isinstance(value, LazyText) else value
                  for key, value in self.params.items()}
        return gettext(language, self.msgid, **params)


def lazy(msgid: str, **params) -> LazyText:
    return LazyText(msgid, **params)


def localise(language: str | None, value) -> str:
    """Translate a `LazyText`, an exception carrying one, or return text."""
    if isinstance(value, BaseException):
        value = value.args[0] if len(value.args) == 1 else str(value)
    if isinstance(value, LazyText):
        return value.translate(language)
    return str(value)


def localise_tree(language: str | None, value):
    """A copy of `value` (dicts, lists, tuples) with every `LazyText`
    translated: domain code returns lazy labels, the API translates the
    whole response once it knows who reads it."""
    if isinstance(value, LazyText):
        return value.translate(language)
    if isinstance(value, dict):
        return {key: localise_tree(language, item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [localise_tree(language, item) for item in value]
    return value


def N_(msgid: str) -> str:
    """Marks a text translated later (a table looked up at display time).
    Returns it unchanged."""
    return msgid


def user_language(user) -> str:
    """The language to use for a user outside any web request (Telegram)."""
    return normalise(getattr(user, "language", None)) or DEFAULT_LANGUAGE
