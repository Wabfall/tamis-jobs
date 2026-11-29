"""The Gmail transport: a token, a list, an email. Nothing else.

Plain aiohttp rather than `google-api-python-client`: the latter is blocking —
it would freeze the bot's loop for each call — and would pull `google-auth` and
its dependencies into an image that does not need them. The required flow fits
in one POST and two GETs.

Read-only, and not only through the scope: no method of this module can send,
delete, archive or label. That is the guarantee one can check by reading the
file.

The module runs in an hourly task nobody watches: a failure must be expressed
as `GmailUnavailable`, never break the cycle.
"""
import asyncio
import base64
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import aiohttp

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_URL = "https://gmail.googleapis.com/gmail/v1/users/me"

# Network failures come in two families. aiohttp raises its `ClientError`, but
# a server that accepts the connection then goes silent — the most ordinary
# failure in a container — gives an `asyncio.TimeoutError`, which is not one.
# Both say the same thing: we could not look.
_FAILURES = (aiohttp.ClientError, asyncio.TimeoutError)

_TAGS = re.compile(r"<[^>]+>")
# `<style>` and `<script>`: their content is not text. Left as is, an ATS's CSS
# arrives at the top of the body and eats the first thousands of characters,
# the very ones sent to the model.
_SCRIPTS = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>",
                      re.IGNORECASE | re.DOTALL)
# The tags worth a line break. `match.visible_body` reasons in lines — "From:",
# chevrons, rules — and HTML flattened on a single line takes away any way for
# it to separate a forward from what it quotes.
_BREAKS = re.compile(r"<br\s*/?>|</p\s*>|</div\s*>|</tr\s*>|</li\s*>",
                    re.IGNORECASE)
_CHARSET = re.compile(r"charset\s*=\s*\"?([\w.:+-]+)\"?", re.IGNORECASE)


@dataclass(frozen=True)
class Email:
    message_id: str
    thread_id: str
    sender: str
    subject: str
    body: str
    received_at: datetime


class GmailUnavailable(RuntimeError):
    """Gmail did not answer, or refused the token.

    An exception of its own: the pipeline must tell "no email" from "I could
    not look". In the second case the synchronisation window must above all not
    move forward, at the risk of silently losing everything that arrived during
    the outage.

    `status` carries the HTTP code when there is one, and `None` for a network
    failure: at three in the morning, a 401 (revoked token) calls for a human
    where a 429 will clear by itself at the next cycle, and prose alone does
    not tell them apart. `Retry-After` is ignored on purpose: the cycle is
    hourly, there is nothing shorter to wait for.
    """

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _Unreadable(ValueError):
    """A message nothing sure can be drawn from: it is skipped.

    Internal to the module: seen from the caller, an unreadable message is not
    a Gmail failure, it is one message less.
    """


def _decode(data: str, charset: str = "utf-8") -> str:
    """A base64url body, whose padding Google omits."""
    try:
        gross = base64.urlsafe_b64decode(data + "===")
    except Exception:
        logger.warning("corps en base64 indecodable, ignore")
        return ""
    try:
        return gross.decode(charset, "replace")
    except LookupError:
        logger.warning("unknown charset %r, body read as utf-8", charset)
        return gross.decode("utf-8", "replace")


def _charset_of(payload: dict) -> str:
    """The charset the part announces, UTF-8 failing that.

    French ATSs still send latin-1: forcing it to UTF-8 would turn "réponse
    négative" into mojibake, all the way into what is given to the model.
    """
    charset_match = _CHARSET.search(_header(payload, "Content-Type"))
    return charset_match.group(1) if charset_match else "utf-8"


def _entities(text: str) -> str:
    """HTML entities rendered as characters.

    A double pass, like `sources.base.clean_html`: some senders escape already
    escaped text. Its whitespace squashing is not taken up — lines carry the
    structure of a forward.
    """
    return html.unescape(html.unescape(text))


def _from_html(raw: str) -> str:
    """Roughly cleaned HTML, its lines kept."""
    text = _SCRIPTS.sub(" ", raw)
    text = _BREAKS.sub("\n", text)
    text = _TAGS.sub(" ", text)
    # Entities last: `&lt;p&gt;` was text, not a tag.
    text = _entities(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    # ATS HTML leaves bundles of empty lines behind.
    tight = [line for rank, line in enumerate(lines)
               if line or (rank and lines[rank - 1])]
    return "\n".join(tight).strip()


def _body_of(payload: dict) -> str:
    """The text of a message, plain text first, roughly cleaned HTML failing
    that.

    Recursive walk: a recruitment email almost always arrives as
    multipart/alternative, sometimes nested once more when it carries an
    attachment.
    """
    if not isinstance(payload, dict):
        return ""

    mime = payload.get("mimeType") or ""
    data = (payload.get("body") or {}).get("data")
    if data and mime == "text/plain":
        return _entities(_decode(data, _charset_of(payload)))

    parts = payload.get("parts") or []
    for part in parts:
        found = _body_of(part)
        if found:
            return found

    if data and mime == "text/html":
        return _from_html(_decode(data, _charset_of(payload)))
    if data:
        return _entities(_decode(data, _charset_of(payload)))
    return ""


def _header(payload: dict, name: str) -> str:
    for header in (payload.get("headers") or []):
        if (header.get("name") or "").lower() == name.lower():
            return header.get("value") or ""
    return ""


class GmailClient:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str,
                 base_url: str = API_URL, token_url: str = TOKEN_URL,
                 timeout: int = 30):
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        # Injectable so that the test suite builds a fake Gmail. The production
        # value stays the default.
        self._base_url = base_url.rstrip("/")
        self._token_url = token_url
        self._timeout = timeout
        # True when the last cycle left emails behind. Public: the hourly task
        # uses it not to move the window beyond the oldest email really read.
        self.truncated = False

    @property
    def configured(self) -> bool:
        """True when the three secrets are there.

        False, the task is not registered at all — exactly like
        `calibration_fn=None`: the bot starts without it and nothing else
        changes. That is what allows running the repository locally and in CI
        without a Google account.
        """
        return bool(self._client_id and self._client_secret
                    and self._refresh_token)

    async def fetch(self, query: str, limit: int = 50) -> list[Email]:
        """The emails the query designates, body included.

        `limit` bounds the number of calls in a cycle, not its duration: after
        a long outage, the catch-up window can designate hundreds of messages,
        and loading them at once would make as many round trips. The rest will
        arrive at the next cycle — the window only moves forward on what was
        read, and `truncated` says some remained.

        An email that slips away only costs itself: only the token and the list
        stop the cycle.
        """
        self.truncated = False
        if not query:
            # An empty query would designate the whole mailbox. It is the `q`
            # string that bounds what goes through, not the scope: we do not
            # even start.
            return []

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self._timeout)
        ) as session:
            token = await self._access_token(session)
            headers = {"Authorization": f"Bearer {token}"}
            listing = await self._get(
                session, f"{self._base_url}/messages", headers,
                {"q": query, "maxResults": str(limit)},
            )
            stubs = listing.get("messages") or []
            # Gmail returns the most recent first: what is missing is therefore
            # the oldest. Without this flag, "50 emails" cannot be told from
            # "50 out of 300" and the window would move forward over what was
            # not read.
            self.truncated = bool(listing.get("nextPageToken")) or \
                len(stubs) > limit
            if self.truncated:
                logger.warning(
                    "more than %s emails match (estimate: %s); the rest at "
                    "the next cycle", limit,
                    listing.get("resultSizeEstimate", "?"),
                )

            emails = []
            for stub in stubs[:limit]:
                message_id = stub.get("id")
                if not message_id:
                    logger.warning("entry without an id in the list, ignored: "
                                   "%s", stub)
                    continue
                try:
                    raw = await self._get(
                        session, f"{self._base_url}/messages/{message_id}",
                        headers, {"format": "full"},
                    )
                    emails.append(self._parse(raw))
                except (GmailUnavailable, _Unreadable) as e:
                    # The user archives an email in the seconds between the
                    # list and its reading: ordinary behaviour. Bringing the
                    # whole cycle down for it would throw away the emails
                    # already read, and a repeated failure would block tracking
                    # forever under an apparent outage.
                    logger.warning("email %s unreadable, skipped: %s",
                                   message_id, e)
            return emails

    async def _access_token(self, session) -> str:
        """An access token, asked for again every cycle.

        It lives an hour against a one-hour cycle: refreshing it every time
        costs one call and removes a whole class of expiry bugs. The same
        reasoning as for France Travail.
        """
        body = {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "refresh_token": self._refresh_token,
            "grant_type": "refresh_token",
        }
        try:
            async with session.post(self._token_url, data=body) as response:
                if response.status != 200:
                    # No excerpt of the body here, unlike the API: `token_url`
                    # is injectable, and a misconfigured endpoint that echoes
                    # the request would copy `client_secret` and
                    # `refresh_token` into the logs.
                    raise GmailUnavailable(
                        f"token refused: HTTP {response.status}",
                        status=response.status,
                    )
                payload = await response.json(content_type=None)
        except _FAILURES as e:
            raise GmailUnavailable(f"token unreachable: {e}") from e
        except ValueError as e:
            # A 200 that carries no JSON: corporate proxy, Google interstitial
            # page. It is a failure, not an answer.
            raise GmailUnavailable(f"token unreadable: {e}") from e

        token = (payload or {}).get("access_token")
        if not token:
            raise GmailUnavailable("response without access_token")
        return token

    async def _get(self, session, url: str, headers: dict,
                   params: dict) -> dict:
        try:
            async with session.get(url, headers=headers,
                                   params=params) as response:
                if response.status != 200:
                    detail = (await response.text())[:200]
                    raise GmailUnavailable(
                        f"HTTP {response.status} on {url} — {detail}",
                        status=response.status,
                    )
                return await response.json(content_type=None) or {}
        except _FAILURES as e:
            raise GmailUnavailable(f"{url} unreachable: {e}") from e
        except ValueError as e:
            raise GmailUnavailable(f"{url}: unreadable response — {e}") from e

    def _parse(self, raw: dict) -> Email:
        payload = raw.get("payload") or {}
        # `internalDate` and not the `Date` header: it is the time Google
        # received it, in milliseconds, and it depends neither on the sender's
        # clock nor their time zone.
        gross = raw.get("internalDate")
        try:
            received = datetime.fromtimestamp(int(gross) / 1000,
                                              tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            # Missing or unreadable, it would give 1970: a wrong but confident
            # date, injected as is into the window logic. Better one email
            # less.
            raise _Unreadable(f"unusable internalDate: {gross!r}") from None

        body = _body_of(payload)
        if not body:
            logger.info("email %s without a readable body, falling back on the snippet",
                        raw.get("id"))
            body = raw.get("snippet") or ""

        return Email(
            message_id=raw.get("id") or "",
            thread_id=raw.get("threadId") or "",
            sender=_header(payload, "From"),
            subject=_header(payload, "Subject"),
            body=body,
            received_at=received,
        )
