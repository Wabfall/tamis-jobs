"""The Gmail client against a fake Gmail.

aiohttp's TestServer, not `pytest-aiohttp`: `pytest.ini` declares asyncio_mode
= auto with pytest-asyncio, and the two plugins fight over the event loop.

No test touches the real Gmail.
"""
import asyncio
import base64
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.mail.gmail import GmailClient, GmailUnavailable
from src.mail.match import visible_body

PREFIX = "/gmail/v1/users/me"


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _message(message_id="m1", subject="Votre candidature",
             sender="jobs@qonto.com", body="Bonjour, merci de votre interet."):
    return {
        "id": message_id,
        "threadId": "t1",
        "internalDate": "1789812000000",   # 2026-09-19 10:00 UTC, en ms
        "snippet": "extrait",
        "payload": {
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64(body)}},
            ],
        },
    }


@pytest.fixture
async def gmail(request):
    """A fake Gmail, and a client pointed at it."""
    messages = getattr(request, "param", [_message()])
    state = {"token_calls": 0, "queries": [], "max_results": []}

    async def token(req):
        state["token_calls"] += 1
        return web.json_response({"access_token": "jeton", "expires_in": 3599})

    async def listing(req):
        state["queries"].append(req.query.get("q", ""))
        state["max_results"].append(req.query.get("maxResults"))
        return web.json_response({
            "messages": [{"id": m["id"], "threadId": m["threadId"]}
                         for m in messages]
        })

    async def detail(req):
        wanted = req.match_info["message_id"]
        for message in messages:
            if message["id"] == wanted:
                return web.json_response(message)
        return web.json_response({"error": "not found"}, status=404)

    app = web.Application()
    app.router.add_post("/token", token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)

    server = TestServer(app)
    await server.start_server()
    client = GmailClient(
        client_id="id", client_secret="secret", refresh_token="refresh",
        base_url=str(server.make_url(PREFIX)),
        token_url=str(server.make_url("/token")),
    )
    yield client, state
    await server.close()


async def test_a_message_comes_back_whole(gmail):
    client, _ = gmail

    emails = await client.fetch("(\"Qonto\") after:1")

    assert len(emails) == 1
    email = emails[0]
    assert email.message_id == "m1"
    assert email.thread_id == "t1"
    assert email.sender == "jobs@qonto.com"
    assert email.subject == "Votre candidature"
    assert "merci de votre interet" in email.body
    assert email.received_at.year == 2026


async def test_the_query_reaches_gmail(gmail):
    client, state = gmail

    await client.fetch('("Qonto") after:1')

    assert state["queries"] == ['("Qonto") after:1']


async def test_a_refused_token_is_not_an_empty_inbox():
    """The pipeline must tell "no email" from "I could not look": in the second
    case the window must above all not move forward."""
    async def token(req):
        return web.json_response({"error": "invalid_grant"}, status=400)

    app = web.Application()
    app.router.add_post("/token", token)
    server = TestServer(app)
    await server.start_server()
    client = GmailClient(
        client_id="id", client_secret="secret", refresh_token="perime",
        base_url=str(server.make_url(PREFIX)),
        token_url=str(server.make_url("/token")),
    )

    with pytest.raises(GmailUnavailable):
        await client.fetch("(\"Qonto\") after:1")

    await server.close()


@pytest.mark.parametrize("gmail", [[]], indirect=True)
async def test_an_empty_listing_is_not_an_error(gmail):
    client, _ = gmail
    assert await client.fetch('("Qonto") after:1') == []


@pytest.mark.parametrize(
    "gmail",
    [[_message("m1"), _message("m2"), _message("m3")]],
    indirect=True,
)
async def test_a_cycle_is_capped(gmail):
    """After a long outage, the catch-up window can designate hundreds of
    messages: loading them at once would make a cycle of several minutes. The
    rest arrives at the next cycle.

    The cap is told to Gmail (`maxResults`) as much as it is cut on return:
    without the parameter, the whole list would cross the network.
    """
    client, state = gmail

    assert len(await client.fetch('("Qonto") after:1', limit=2)) == 2
    assert state["max_results"] == ["2"]


def test_the_client_says_when_it_is_not_configured():
    """Without the three secrets, the task must not be registered at all."""
    assert GmailClient("", "", "").configured is False
    assert GmailClient("id", "secret", "refresh").configured is True


async def test_the_client_cannot_write():
    """Read-only: it is not only a scope promise, it is that no method of this
    module can write, delete or label.

    Checked on the requests really sent and not only on attribute names: a
    `session.post` to `/messages/{id}/modify` written in `fetch` would carry no
    forbidden name.
    """
    seen = []

    async def everything(req):
        seen.append((req.method, req.path))
        if req.path == "/token":
            return web.json_response({"access_token": "jeton"})
        if req.path == f"{PREFIX}/messages":
            return web.json_response({"messages": [{"id": "m1",
                                                    "threadId": "t1"}]})
        return web.json_response(_message())

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", everything)
    async with _client_on(app) as client:
        await client.fetch('("Qonto") after:1')

    # A single POST, the token's; everything touching the mailbox is a GET.
    assert [http_method for http_method, _ in seen] == ["POST", "GET", "GET"]
    writes = ("send", "trash", "delete", "modify", "labels", "import")
    assert not [url_path for _, url_path in seen
                if any(verb in url_path for verb in writes)]

    forbidden = {"send", "delete", "trash", "modify", "label", "archive"}
    names = {n for n in dir(GmailClient) if not n.startswith("__")}
    assert not (names & forbidden)


# --- The safeguards the battery above let through ----------------------------
# Written after a mutation sweep of the module: each of the following tests kills a mutation that survived.


@asynccontextmanager
async def _client_on(app, base_url=None, timeout=30):
    """A client pointed at the given application, closed behind it."""
    server = TestServer(app)
    await server.start_server()
    try:
        yield GmailClient(
            client_id="id", client_secret="secret", refresh_token="refresh",
            base_url=base_url or str(server.make_url(PREFIX)),
            token_url=str(server.make_url("/token")),
            timeout=timeout,
        )
    finally:
        await server.close()


async def _dead_url() -> str:
    """The address of a server that has just closed: nobody listens any more."""
    server = TestServer(web.Application())
    await server.start_server()
    url = str(server.make_url(PREFIX))
    await server.close()
    return url


async def _ok_token(request):
    return web.json_response({"access_token": "jeton", "expires_in": 3599})


async def _one_message_listing(request):
    return web.json_response({"messages": [{"id": "m1", "threadId": "t1"}]})


async def test_a_token_error_page_is_not_a_crash():
    """Google returns HTML when it goes down: without the status check, JSON
    decoding would raise an exception the pipeline does not expect."""
    async def token(req):
        return web.Response(text="<html>503</html>", status=503,
                            content_type="text/html")

    app = web.Application()
    app.router.add_post("/token", token)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_a_token_response_without_a_token_is_a_failure():
    """A 200 without `access_token` is a failure, not an empty mailbox.

    The fake Gmail answers normally behind: it is really the missing token that
    must stop the cycle, not the failure of the next call.
    """
    async def token(req):
        return web.json_response({"expires_in": 3599})

    async def detail(req):
        return web.json_response(_message())

    app = web.Application()
    app.router.add_post("/token", token)
    app.router.add_get(f"{PREFIX}/messages", _one_message_listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_an_unreachable_token_endpoint_is_a_failure():
    """Network down: the window must not move forward for all that."""
    dead = await _dead_url()
    client = GmailClient(
        client_id="id", client_secret="secret", refresh_token="refresh",
        base_url=dead, token_url=dead,
    )

    with pytest.raises(GmailUnavailable):
        await client.fetch('("Qonto") after:1')


async def test_a_refusal_from_gmail_is_not_an_empty_inbox():
    """Quota exceeded, token revoked: Gmail answers, but not with emails."""
    async def listing(req):
        return web.json_response({"error": "rateLimitExceeded"}, status=429)

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_an_unreachable_gmail_is_not_an_empty_inbox():
    """The token goes through, the API does not answer: same verdict."""
    app = web.Application()
    app.router.add_post("/token", _ok_token)
    async with _client_on(app, base_url=await _dead_url()) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_a_silent_token_endpoint_is_a_failure():
    """A connection accepted then silent — the most ordinary failure in a
    container — gives an `asyncio.TimeoutError`, which is not an
    `aiohttp.ClientError`: without it the cycle breaks instead of saying so."""
    async def token(req):
        await asyncio.sleep(2)
        return web.json_response({"access_token": "jeton"})

    app = web.Application()
    app.router.add_post("/token", token)
    async with _client_on(app, timeout=1) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_a_silent_gmail_is_a_failure():
    """The same failure, one step further: the token goes through, the list
    goes silent."""
    async def listing(req):
        await asyncio.sleep(2)
        return web.json_response({"messages": []})

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    async with _client_on(app, timeout=1) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_a_token_that_is_not_json_is_a_failure():
    """A corporate proxy returns its authentication page as a 200: JSON
    decoding fails, and that failure is a failure like any other."""
    async def token(req):
        return web.Response(text="<html>connectez-vous</html>",
                            content_type="text/html")

    app = web.Application()
    app.router.add_post("/token", token)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_a_listing_that_is_not_json_is_a_failure():
    async def listing(req):
        return web.Response(text="<html>connectez-vous</html>",
                            content_type="text/html")

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable):
            await client.fetch('("Qonto") after:1')


async def test_the_failure_says_which_http_code():
    """At three in the morning, a 401 calls for a human and a 429 calls for
    nothing: prose alone does not tell them apart."""
    async def refusal(req):
        return web.json_response({"error": "invalid_grant"}, status=400)

    app = web.Application()
    app.router.add_post("/token", refusal)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable) as raised:
            await client.fetch('("Qonto") after:1')
    assert raised.value.status == 400
    assert "400" in str(raised.value)

    async def quota(req):
        return web.json_response({"error": "rateLimitExceeded"}, status=429)

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", quota)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable) as raised:
            await client.fetch('("Qonto") after:1')
    assert raised.value.status == 429
    # The message must name the faulty call: that is the whole diagnosis.
    assert "messages" in str(raised.value)


async def test_an_unreachable_gmail_says_which_call_failed():
    """A network failure too must tell its story: without the address, the log
    does not say whether the token or the mailbox is missing."""
    app = web.Application()
    app.router.add_post("/token", _ok_token)
    async with _client_on(app, base_url=await _dead_url()) as client:
        with pytest.raises(GmailUnavailable) as raised:
            await client.fetch('("Qonto") after:1')

    assert "messages" in str(raised.value)
    assert raised.value.status is None


async def test_the_secrets_never_reach_the_message():
    """`token_url` is injectable: a misconfigured endpoint that echoes the
    request would copy `client_secret` into the logs."""
    async def chatty(req):
        payload_body = await req.text()
        return web.Response(text=payload_body, status=400)

    app = web.Application()
    app.router.add_post("/token", chatty)
    async with _client_on(app) as client:
        with pytest.raises(GmailUnavailable) as raised:
            await client.fetch('("Qonto") after:1')

    assert "secret" not in str(raised.value)
    assert "refresh" not in str(raised.value)


async def test_one_unreadable_message_does_not_lose_the_others(caplog):
    """The user archives an email between the list and its reading: the message
    disappears, the cycle goes on. Throwing everything away would read
    everything again at the next cycle, and forever if the failure repeats."""
    async def listing(req):
        return web.json_response({"messages": [{"id": "m1"}, {"id": "m2"},
                                               {"id": "m3"}]})

    async def detail(req):
        if req.match_info["message_id"] == "m2":
            return web.json_response({"error": "notFound"}, status=404)
        return web.json_response(_message(req.match_info["message_id"]))

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    with caplog.at_level(logging.WARNING, logger="src.mail.gmail"):
        async with _client_on(app) as client:
            emails = await client.fetch('("Qonto") after:1')

    assert [email.message_id for email in emails] == ["m1", "m3"]
    assert "m2" in caplog.text


async def test_a_message_without_a_date_is_skipped(caplog):
    """A missing `internalDate` would give 1970: a wrong but confident date,
    injected as is into the window logic."""
    undated = _message("m2")
    del undated["internalDate"]

    async def listing(req):
        return web.json_response({"messages": [{"id": "m1"}, {"id": "m2"}]})

    async def detail(req):
        if req.match_info["message_id"] == "m2":
            return web.json_response(undated)
        return web.json_response(_message("m1"))

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    with caplog.at_level(logging.WARNING, logger="src.mail.gmail"):
        async with _client_on(app) as client:
            emails = await client.fetch('("Qonto") after:1')

    assert [email.message_id for email in emails] == ["m1"]
    assert "m2" in caplog.text


async def test_a_listing_entry_without_an_id_is_skipped(caplog):
    async def listing(req):
        return web.json_response({"messages": [{"threadId": "t1"},
                                               {"id": "m1"}]})

    async def detail(req):
        return web.json_response(_message())

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    with caplog.at_level(logging.WARNING, logger="src.mail.gmail"):
        async with _client_on(app) as client:
            emails = await client.fetch('("Qonto") after:1')

    assert len(emails) == 1
    assert caplog.text


async def test_a_truncated_listing_says_so():
    """Gmail returns the most recent first: what is missing is the oldest.
    Without the flag, "50 emails" cannot be told from "50 out of 300" and the
    window would move forward over what was not read."""
    async def listing(req):
        return web.json_response({
            "messages": [{"id": "m1", "threadId": "t1"}],
            "nextPageToken": "encore",
            "resultSizeEstimate": 300,
        })

    async def detail(req):
        return web.json_response(_message())

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    async with _client_on(app) as client:
        assert client.truncated is False
        await client.fetch('("Qonto") after:1')
        assert client.truncated is True


async def test_a_complete_listing_clears_the_flag(gmail):
    """The flag belongs to the last cycle, not to the client: yesterday's
    failure must not hold back today's window."""
    client, _ = gmail
    client.truncated = True

    await client.fetch('("Qonto") after:1')

    assert client.truncated is False


async def test_the_token_travels_with_every_call():
    """Without the `Authorization` header, production would return 401s."""
    seen = []

    async def listing(req):
        seen.append(req.headers.get("Authorization"))
        return web.json_response({"messages": [{"id": "m1",
                                                "threadId": "t1"}]})

    async def detail(req):
        seen.append(req.headers.get("Authorization"))
        return web.json_response(_message())

    app = web.Application()
    app.router.add_post("/token", _ok_token)
    app.router.add_get(f"{PREFIX}/messages", listing)
    app.router.add_get(f"{PREFIX}/messages/{{message_id}}", detail)
    async with _client_on(app) as client:
        await client.fetch('("Qonto") after:1')

    assert seen == ["Bearer jeton", "Bearer jeton"]


async def test_an_empty_query_never_touches_the_box(gmail):
    """An empty query would designate the whole mailbox: we do not even start.

    And the truncation flag resets with it: kept from the day before, it would
    hold back the window of a cycle that left nothing behind.
    """
    client, state = gmail
    client.truncated = True

    assert await client.fetch("") == []
    assert state["token_calls"] == 0
    assert state["queries"] == []
    assert client.truncated is False


def test_a_half_configured_client_is_not_configured():
    """The three secrets, or nothing: a token without its secret is useless."""
    assert GmailClient("id", "", "").configured is False
    assert GmailClient("", "secret", "").configured is False
    assert GmailClient("", "", "refresh").configured is False
    assert GmailClient("id", "secret", "").configured is False


async def test_the_reception_instant_is_utc(gmail):
    """Without `tz=timezone.utc`, every receipt date would slide by the
    container's offset — and the synchronisation window with them."""
    client, _ = gmail

    email = (await client.fetch('("Qonto") after:1'))[0]

    assert email.received_at == datetime(2026, 9, 19, 10, 0,
                                         tzinfo=timezone.utc)
    assert email.received_at.tzinfo is timezone.utc


def _unpadded_message():
    """Google omits base64url's `=` padding."""
    message = _message()
    part = message["payload"]["parts"][0]
    part["body"]["data"] = part["body"]["data"].rstrip("=")
    return message


def _html_message(html_body):
    message = _message()
    message["payload"]["parts"] = [
        {"mimeType": "text/html", "body": {"data": _b64(html_body)}},
    ]
    return message


def _nested_message():
    """multipart/mixed containing the multipart/alternative: an attachment is
    enough to push the text one level deeper."""
    message = _message()
    message["payload"]["parts"] = [
        {"mimeType": "multipart/alternative",
         "parts": message["payload"]["parts"]},
        {"mimeType": "application/pdf", "body": {"data": _b64("%PDF")}},
    ]
    return message


def _bodiless_message():
    message = _message()
    del message["payload"]["parts"]
    return message


def _lowercase_headers_message():
    message = _message()
    message["payload"]["headers"] = [
        {"name": "from", "value": "jobs@qonto.com"},
        {"name": "subject", "value": "Votre candidature"},
    ]
    return message


def _latin1_message():
    """French ATSs still send latin-1, and announce it."""
    message = _message()
    raw = "Réponse négative à votre candidature.".encode("latin-1")
    message["payload"]["parts"] = [
        {"mimeType": "text/plain",
         "headers": [{"name": "Content-Type",
                      "value": 'text/plain; charset="ISO-8859-1"'}],
         "body": {"data": base64.urlsafe_b64encode(raw).decode("ascii")}},
    ]
    return message


_FORWARD = (
    "<div>Regarde ce qu'ils m'ont repondu.</div>"
    "<div>---------- Forwarded message ----------</div>"
    "<div>De : jobs@qonto.com</div>"
    "<div>Nous ne donnons pas suite a votre candidature.</div>"
)


@pytest.mark.parametrize("gmail", [[_unpadded_message()]], indirect=True)
async def test_a_body_without_its_padding_still_decodes(gmail):
    client, _ = gmail

    emails = await client.fetch('("Qonto") after:1')

    assert "merci de votre interet" in emails[0].body


@pytest.mark.parametrize(
    "gmail", [[_html_message("<p>Bonjour</p><p>Nous vous recevons.</p>")]],
    indirect=True)
async def test_an_html_only_body_loses_its_tags(gmail):
    """Some ATSs only send HTML: classification would otherwise read tags."""
    client, _ = gmail

    body = (await client.fetch('("Qonto") after:1'))[0].body

    assert "recevons" in body
    assert "<" not in body


@pytest.mark.parametrize("gmail", [[_html_message(_FORWARD)]], indirect=True)
async def test_an_html_body_keeps_its_lines(gmail):
    """Flattened on a single line, HTML disarms `match.visible_body`, which
    reasons in lines: a forward would keep the original intact and the
    classifier would read it as a first-hand answer."""
    client, _ = gmail

    body = (await client.fetch('("Qonto") after:1'))[0].body

    assert "\n" in body
    assert visible_body(body).strip() == "Regarde ce qu'ils m'ont repondu."


@pytest.mark.parametrize(
    "gmail",
    [[_html_message("<style>.entete{color:#ff0000}</style>"
                    "<p>Nous vous recevons.</p>")]],
    indirect=True)
async def test_a_style_block_never_reaches_the_body(gmail):
    """CSS arrives at the top of the body and would eat the beginning of the
    characters sent to the model."""
    client, _ = gmail

    body = (await client.fetch('("Qonto") after:1'))[0].body

    assert "color" not in body
    assert "Nous vous recevons." in body


@pytest.mark.parametrize(
    "gmail",
    [[_html_message("<p>Merci &agrave; vous&nbsp;: r&eacute;ponse</p>")]],
    indirect=True)
async def test_html_entities_are_decoded(gmail):
    """Otherwise `Merci &agrave; vous` goes to the model as is."""
    client, _ = gmail

    body = (await client.fetch('("Qonto") after:1'))[0].body

    assert "Merci à vous : réponse" in body


@pytest.mark.parametrize("gmail", [[_latin1_message()]], indirect=True)
async def test_a_body_is_read_in_its_own_charset(gmail):
    """With the charset forced to UTF-8, "réponse négative" becomes mojibake."""
    client, _ = gmail

    body = (await client.fetch('("Qonto") after:1'))[0].body

    assert "Réponse négative" in body


@pytest.mark.parametrize("gmail", [[_nested_message()]], indirect=True)
async def test_a_twice_nested_body_is_found(gmail):
    client, _ = gmail

    emails = await client.fetch('("Qonto") after:1')

    assert "merci de votre interet" in emails[0].body


@pytest.mark.parametrize("gmail", [[_bodiless_message()]], indirect=True)
async def test_a_message_without_a_body_falls_back_to_the_snippet(gmail):
    """The excerpt beats nothing: classification has something to work with."""
    client, _ = gmail

    assert (await client.fetch('("Qonto") after:1'))[0].body == "extrait"


@pytest.mark.parametrize("gmail", [[_lowercase_headers_message()]],
                         indirect=True)
async def test_headers_are_read_whatever_their_case(gmail):
    client, _ = gmail

    email = (await client.fetch('("Qonto") after:1'))[0]

    assert email.sender == "jobs@qonto.com"
    assert email.subject == "Votre candidature"
