"""An email's intent: a closed list, and nothing else.

The same principle as the verdict reasons of `src/desk/api.py`: an unknown
value is refused rather than stored. An intent invented by the model would
produce a ghost category in `email_events` — invisible until the day rejections
are counted, and wrong all along.

The model only sees an email if attachment produced at least one candidate. It
decides nothing: it labels, and the pipeline decides.
"""
import logging
from dataclasses import dataclass

from src.mail.match import visible_body

logger = logging.getLogger(__name__)

# The intent, and the status it aims at. `other` aims at nothing: it is
# recorded and touches no application.
INTENT_STATUS = {
    "acknowledgement": "acknowledged",
    "interview": "interview",
    "rejection": "rejected",
    "other": None,
}

CONFIDENCES = ("high", "low")

# Size of the body sent to the model. A recruitment email says what it has to
# say in its first screen; beyond come the signature, the legal notices and the
# copied attachments, which cost tokens and blur the judgement. The quoted
# thread is removed before: it could fit in that first screen, since it starts
# two lines below the sender's text.
BODY_CHARS = 1500

# Length beyond which a refused intent is cut in the log: it is a string
# supplied by the model, and nothing bounds it at the source.
LOGGED_CHARS = 40


@dataclass(frozen=True)
class Classification:
    intent: str
    confidence: str

    @property
    def status(self) -> str | None:
        """The status aimed at, or None when the email announces nothing
        trackable.

        `get` and not `[]`: a row written by an earlier vocabulary reads back
        without blowing up the cycle, far from where it was built.
        """
        return INTENT_STATUS.get(self.intent)


async def classify(llm, sender: str, subject: str, body: str, *,
                   user_id: int | None = None) -> Classification | None:
    """What this email announces, or None if the model returned nothing usable.

    None is not `other`. An unclassified email is recorded again without an
    intent and will be taken up at the next cycle; an `other` is a decision,
    and will not be read again.

    The model reads the email attachment read: the quoted thread is removed
    from it first. A rejection a friend forwards announces the fate of their
    application, not the candidate's.
    """
    # The account whose inbox it is pays for it: without `user_id`, every
    # classification went to the common pot and no cap could see it.
    data = await llm.classify_email(sender, subject,
                                    visible_body(body)[:BODY_CHARS],
                                    user_id=user_id)
    if not isinstance(data, dict):
        return None

    intent = str(data.get("intent") or "").strip().lower()
    # A missing or empty field is not an off-list word: the model answered
    # nothing for this field. Making it an `other`, which is terminal, would
    # bury the email; None hands it back to the next cycle.
    if not intent:
        logger.warning("intent missing for %r / %r", sender, subject)
        return None

    if intent not in INTENT_STATUS:
        logger.warning("unknown intent %r — treated as 'other'",
                       intent[:LOGGED_CHARS])
        intent = "other"

    confidence = str(data.get("confidence") or "").strip().lower()
    if confidence not in CONFIDENCES:
        confidence = "low"

    return Classification(intent=intent, confidence=confidence)
