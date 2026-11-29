"""An email's intent: four values, and nothing else.

Same principle as the verdict reasons in `src/desk/api.py`: an unknown value is
refused rather than stored. An intent invented by the model would produce a
ghost category in `email_events`, invisible until the day refusals are counted.
"""
import logging

import pytest

from src.mail.classify import Classification, classify


class FakeLLM:
    """Returns what it was told to return, and records what it was sent."""

    def __init__(self, reply):
        self._reply = reply
        self.calls = []

    async def classify_email(self, sender, subject, body, *, user_id=None):
        self.calls.append({"sender": sender, "subject": subject, "body": body})
        return self._reply


async def test_a_clear_rejection_is_classified_and_aimed():
    llm = FakeLLM({"intent": "rejection", "confidence": "high"})

    result = await classify(llm, "rh@qonto.com", "Votre candidature", "Desole.")

    assert result.intent == "rejection"
    assert result.confidence == "high"
    assert result.status == "rejected"


async def test_the_status_follows_the_intent():
    """What matters is not the table, but the aim it gives."""
    assert Classification("acknowledgement", "high").status == "acknowledged"
    assert Classification("interview", "high").status == "interview"
    assert Classification("rejection", "high").status == "rejected"
    assert Classification("other", "high").status is None


async def test_a_status_outside_the_list_is_none_not_an_error():
    """A row written by an earlier vocabulary reads back without blowing up,
    far from where it was built."""
    assert Classification("peut_etre", "high").status is None


async def test_an_unknown_intent_becomes_other():
    """Refused, and treated as `other`: it will touch no status."""
    llm = FakeLLM({"intent": "peut_etre", "confidence": "high"})

    result = await classify(llm, "rh@qonto.com", "Objet", "Corps")

    assert result.intent == "other"
    assert result.status is None


@pytest.mark.parametrize("reply", [
    {},
    {"confidence": "high"},
    {"intent": ""},
    {"intent": "   "},
    {"intent": None},
])
async def test_an_absent_intent_is_not_a_decision(reply):
    """A missing field is not an off-list word.

    `other` is terminal: the pipeline never rereads an email so classified and
    never turns it into a question. An interview invitation would disappear
    because the model forgot a key. None, on the other hand, comes back at the
    next cycle.
    """
    assert await classify(FakeLLM(reply), "rh@qonto.com", "Objet", "Corps") is None


async def test_an_unknown_confidence_falls_back_to_low():
    """When in doubt, the value that makes us ask rather than write."""
    llm = FakeLLM({"intent": "interview", "confidence": "moyenne"})

    assert (await classify(llm, "a@b.c", "o", "c")).confidence == "low"


async def test_case_and_whitespace_are_normalised():
    """Models readily capitalise enumeration values; taking them at their word
    would make `Rejection` an unknown intent, hence an `other`."""
    llm = FakeLLM({"intent": " Rejection ", "confidence": " HIGH "})

    result = await classify(llm, "a@b.c", "o", "c")

    assert result.intent == "rejection"
    assert result.confidence == "high"


async def test_the_refused_intent_is_logged_without_its_whole_string(caplog):
    """The refused word comes from the model, and nothing bounds it at the
    source."""
    llm = FakeLLM({"intent": "z" * 300, "confidence": "high"})

    with caplog.at_level(logging.WARNING, logger="src.mail.classify"):
        result = await classify(llm, "a@b.c", "o", "c")

    assert result.intent == "other"
    journal = "".join(caplog.messages)
    assert "z" * 40 in journal
    assert "z" * 41 not in journal


@pytest.mark.parametrize("reply", [None, "rejection", ["rejection"], 42])
async def test_a_reply_that_is_not_an_object_classifies_nothing(reply):
    """None, a list, a string: none of these can be queried like an object. The
    email comes back at the next cycle rather than raising in the middle."""
    assert await classify(FakeLLM(reply), "a@b.c", "o", "c") is None


async def test_a_silent_model_classifies_nothing():
    """None is not `other`: the email will be picked up at the next cycle,
    whereas an `other` is a decision."""
    assert await classify(FakeLLM(None), "a@b.c", "o", "c") is None


async def test_the_body_is_truncated_before_it_reaches_the_model():
    """A recruitment email says what it has to say in its first screen; beyond
    come signature, legal notices and copied attachments."""
    llm = FakeLLM({"intent": "other", "confidence": "low"})

    await classify(llm, "a@b.c", "objet", "x" * 9000)

    assert len(llm.calls[0]["body"]) == 1500


async def test_a_forwarded_thread_never_reaches_the_model():
    """Matching already discards the quoted thread; classification must read
    the same email as it does.

    A friend forwards the rejection they received: the subject is enough to
    match, and the forwarded rejection would write `rejected` on the
    candidate's application without anything being asked.
    """
    llm = FakeLLM({"intent": "other", "confidence": "low"})
    body = (
        "Salut, regarde ce que j'ai recu.\n"
        "\n"
        "---------- Forwarded message ----------\n"
        "De : rh@qonto.com\n"
        "Objet : Votre candidature Data Engineer chez Qonto\n"
        "\n"
        "Nous ne donnerons pas suite a votre candidature.\n"
    )

    await classify(llm, "ami@gmail.com", "Fwd: Votre candidature", body)

    sent = llm.calls[0]["body"]
    assert "regarde ce que j'ai recu" in sent
    assert "ne donnerons pas suite" not in sent
