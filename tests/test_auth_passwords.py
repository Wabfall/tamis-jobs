"""Password hashing: argon2id, random salt, never an exception on an unreadable
hash — a refusal, that is all."""
import pytest

from src.auth import passwords
from src.auth.passwords import (MIN_PASSWORD_LENGTH, hash_password,
                                is_argon2_hash, verify_password)


def test_a_hash_is_argon2id_and_salted():
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")

    assert first.startswith("$argon2id$")
    assert first != second            # sel aleatoire
    assert is_argon2_hash(first)


def test_the_right_password_verifies_and_a_wrong_one_does_not():
    hashed = hash_password("correct horse battery staple")

    assert verify_password(hashed, "correct horse battery staple") is True
    assert verify_password(hashed, "Correct horse battery staple") is False


def test_a_malformed_hash_is_a_refusal_not_an_exception():
    """Account #1 is born with the hash "!": it must refuse, not crash."""
    assert verify_password("!", "n'importe quoi") is False
    assert verify_password("", "n'importe quoi") is False
    assert is_argon2_hash("!") is False


def test_an_untyped_hash_or_password_is_a_refusal_not_an_exception():
    """A hash read from the database or a missing form field can arrive
    non-str: it must stay a refusal, not an AttributeError."""
    assert verify_password(None, "n'importe quoi") is False
    assert verify_password(12345, "n'importe quoi") is False
    assert verify_password(hash_password("un mot de passe long"), None) is False


def test_an_empty_password_is_refused_before_hashing():
    with pytest.raises(ValueError):
        hash_password("")


def test_the_minimum_length_is_twelve():
    assert MIN_PASSWORD_LENGTH == 12


def test_the_cli_prints_a_hash(monkeypatch, capsys):
    monkeypatch.setattr(passwords.getpass, "getpass",
                        lambda prompt="": "un mot de passe assez long")

    passwords.main()

    assert capsys.readouterr().out.strip().startswith("$argon2id$")


def test_the_cli_refuses_two_different_entries(monkeypatch):
    entries = iter(["un mot de passe assez long", "un autre mot de passe"])
    monkeypatch.setattr(passwords.getpass, "getpass",
                        lambda prompt="": next(entries))

    with pytest.raises(SystemExit):
        passwords.main()


def test_the_cli_refuses_a_short_password(monkeypatch):
    monkeypatch.setattr(passwords.getpass, "getpass", lambda prompt="": "court")

    with pytest.raises(SystemExit):
        passwords.main()
