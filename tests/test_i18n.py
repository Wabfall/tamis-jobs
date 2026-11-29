"""The language core: lookup, plurals, context, negotiation, lazy texts."""
import json

import pytest

from src import i18n
from src.i18n import (gettext, lazy, localise, negotiate, ngettext,
                      normalise)


@pytest.fixture
def french(monkeypatch):
    messages = {
        "Offers": "Offres",
        "Hello {name}": "Bonjour {name}",
        "lane|All": "Toutes",
        "state|All": "Tout",
        "{n} offer": ["{n} offre", "{n} offres"],
    }
    i18n.catalog.cache_clear()
    monkeypatch.setattr(i18n, "catalog",
                        lambda lang: messages if lang == "fr" else {})
    yield


def test_english_is_the_source(french):
    assert gettext("en", "Offers") == "Offers"
    assert gettext("en", "Hello {name}", name="Ana") == "Hello Ana"


def test_french_comes_from_the_catalog(french):
    assert gettext("fr", "Offers") == "Offres"
    assert gettext("fr", "Hello {name}", name="Ana") == "Bonjour Ana"


def test_a_missing_entry_falls_back_to_english(french):
    assert gettext("fr", "Not translated yet") == "Not translated yet"


def test_context_tells_identical_words_apart(french):
    assert gettext("fr", "lane|All") == "Toutes"
    assert gettext("fr", "state|All") == "Tout"
    assert gettext("en", "lane|All") == "All"


def test_plurals_follow_each_language(french):
    assert ngettext("fr", 0, "{n} offer", "{n} offers") == "0 offre"
    assert ngettext("fr", 2, "{n} offer", "{n} offers") == "2 offres"
    assert ngettext("en", 0, "{n} offer", "{n} offers") == "0 offers"
    assert ngettext("en", 1, "{n} offer", "{n} offers") == "1 offer"


def test_unknown_placeholders_are_left_alone(french):
    assert gettext("en", "{a} and {b}", a=1) == "1 and {b}"


def test_a_lazy_text_reads_as_english_and_translates_later(french):
    error = ValueError(lazy("Hello {name}", name="Ana"))

    assert str(error) == "Hello Ana"
    assert localise("fr", error) == "Bonjour Ana"
    assert localise("fr", ValueError("plain")) == "plain"


@pytest.mark.parametrize("header, expected", [
    ("en-GB,en;q=0.9,fr;q=0.8", "en"),
    ("fr-FR,fr;q=0.9,en;q=0.8", "fr"),
    ("de-DE,en;q=0.5", "en"),
    ("de-DE", "fr"),
    ("", "fr"),
    (None, "fr"),
    ("en;q=0, fr", "fr"),
])
def test_negotiation(header, expected):
    assert negotiate(header) == expected


def test_normalise():
    assert normalise(" EN-us ") == "en"
    assert normalise("xx") is None
    assert normalise(None) is None


def test_every_french_entry_is_well_formed():
    """A `[singular, plural]` pair or a non-empty string, placeholders kept."""
    i18n.catalog.cache_clear()
    for msgid, value in i18n.catalog("fr").items():
        forms = value if isinstance(value, list) else [value]
        assert forms and all(isinstance(f, str) and f for f in forms), msgid
        assert len(forms) in (1, 2), msgid
        wanted = set(i18n._PLACEHOLDER.findall(msgid))
        for form in forms:
            assert set(i18n._PLACEHOLDER.findall(form)) <= wanted | {"n"}, (
                msgid, form)


def test_localise_tree_translates_nested_lazy_texts(french):
    data = {"a": lazy("Offers"), "b": [lazy("Hello {name}", name="Ana"), 3],
            "c": ("plain",)}

    assert i18n.localise_tree("fr", data) == {
        "a": "Offres", "b": ["Bonjour Ana", 3], "c": ["plain"]}
    assert json.dumps(data["a"]) == '"Offers"'
