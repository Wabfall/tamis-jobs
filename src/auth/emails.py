"""The two account emails: a password reset link, an address confirmation.

Plain text, in the account's language. The links are built on the board's
public origin (`link_base`), never on what a request claims to be.
"""
import logging
from datetime import timedelta

from aiohttp import web

from src.i18n import gettext, user_language

logger = logging.getLogger(__name__)

# The outgoing mailer (`src.mailer.Mailer`), set by `main`; absent or not
# configured, nothing is sent by email.
MAILER = web.AppKey("mailer", object)
VERIFY_TTL = timedelta(days=2)


def mailer_of(app):
    mailer = app.get(MAILER)
    return mailer if mailer is not None and mailer.configured else None


def link_base(request) -> str:
    """`BOARD_PUBLIC_URL` when set; otherwise https on the host the request
    reached (Caddy only routes the board's own name). Plain http only for a
    local board."""
    from src.desk.account_api import PUBLIC_ORIGIN

    configured = request.app.get(PUBLIC_ORIGIN)
    if configured:
        return configured.rstrip("/")
    host = request.host
    local = host.split(":")[0] in {"localhost", "127.0.0.1", "::1"}
    return f"{'http' if local else 'https'}://{host}"


def reset_message(user, url: str) -> tuple[str, str]:
    language = user_language(user)
    subject = gettext(language, "Choose a new password")
    body = gettext(
        language,
        "Hello {name},\n\nSomeone, probably you, asked to choose a new password "
        "for your account. Open this link within the hour:\n\n{url}\n\n"
        "Not you? Ignore this email: your password stays as it is.",
        name=user.display_name or user.email, url=url)
    return subject, body


def verify_message(user, url: str) -> tuple[str, str]:
    language = user_language(user)
    subject = gettext(language, "Confirm your email address")
    body = gettext(
        language,
        "Hello {name},\n\nTo confirm that {email} is your address, open this "
        "link within two days:\n\n{url}\n\nNot you? Ignore this email.",
        name=user.display_name or user.email, email=user.email, url=url)
    return subject, body


async def send_verification(app, tokens, user, base: str) -> bool:
    """Issues a confirmation link and mails it. False when no mailer is
    configured or sending failed (logged)."""
    mailer = mailer_of(app)
    if mailer is None:
        return False
    token = tokens.issue("verify", email=user.email, user_id=user.id,
                         ttl=VERIFY_TTL)
    subject, body = verify_message(user, f"{base}/board/verify/{token}")
    try:
        await mailer.send(user.email, subject, body)
    except Exception as e:
        logger.warning("confirmation email not sent to account %s: %s", user.id, e)
        return False
    logger.info("confirmation email sent to account %s", user.id)
    return True
