# tests/test_notifier.py
import pytest

from src.notifier import (STATUS_LABELS, TELEGRAM_LIMIT, TelegramNotifier,
                          status_label,
                          NoChatLinked, UserChannel, _axes_line,
                          format_mail_applied, format_mail_proposal,
                          format_mail_recap, mail_keyboard, split_for_telegram)
from tests.conftest import make_job


class FakeBot:
    def __init__(self):
        self.sent = []
        self.documents = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)

    async def send_document(self, **kwargs):
        self.documents.append(kwargs)


@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
def notifier(bot):
    # min_interval=0: the sending pace is tested separately, and paying for it
    # in every test would add a second per message.
    return TelegramNotifier(bot=bot, min_interval=0)


async def test_alert_contains_the_essentials(notifier, bot):
    job = make_job(title="Data Engineer", company="Spotify", location="Stockholm, Sweden",
                   score=84, net_delta_eur=410, summary="Pipeline d'écoutes.",
                   risks=["5 ans d'XP demandés"], theme="music")
    await notifier.send_alert("42", job)

    text = bot.sent[0]["text"]
    assert "84" in text
    assert "Spotify" in text
    assert "Stockholm" in text
    assert "+410" in text
    assert "Pipeline d'écoutes." in text
    assert "5 ans d'XP demandés" in text
    assert job.url in text


async def test_alert_shows_negative_delta_with_its_sign(notifier, bot):
    await notifier.send_alert("42", make_job(score=70, net_delta_eur=-250))
    assert "-250" in bot.sent[0]["text"]


async def test_alert_says_unknown_when_no_salary_data(notifier, bot):
    await notifier.send_alert("42", make_job(score=70, net_delta_eur=None))
    assert "non estimable" in bot.sent[0]["text"]


async def test_alert_escapes_html_in_company_names(notifier, bot):
    await notifier.send_alert("42", make_job(company="A & B <Ltd>", score=70))
    text = bot.sent[0]["text"]
    assert "&amp;" in text
    assert "<Ltd>" not in text




async def test_digest_sends_one_message_per_job_after_a_header(notifier, bot):
    """A compact line allowed neither judging nor acting: each job now arrives
    as an alert, with its buttons."""
    jobs = [make_job(url=f"https://x/{i}", score=90 - i) for i in range(8)]
    await notifier.send_digest("42", jobs, limit=5)

    assert len(bot.sent) == 6  # a header + five jobs
    assert "Digest" in bot.sent[0]["text"]




async def test_digest_entries_carry_the_same_detail_as_an_alert(notifier, bot):
    job = make_job(score=70, company="Qonto", location="Paris, France",
                   net_delta_eur=410, summary="Plateforme de données.",
                   salary_min=60000, salary_max=70000, currency="EUR",
                   housing_difficulty=4, housing_note="Cher et compétitif.")
    await notifier.send_digest("42", [job], limit=5)

    text = bot.sent[1]["text"]
    assert "Qonto" in text and "+410" in text
    assert "60k-70k" in text
    assert "Logement" in text
    assert "Plateforme de données." in text


async def test_digest_entry_is_not_dressed_as_an_urgent_alert(notifier, bot):
    await notifier.send_digest("42", [make_job(score=70)], limit=5)
    assert "BELLE OPPORTUNITÉ" not in bot.sent[1]["text"]


async def test_an_empty_digest_still_says_so(notifier, bot):
    """The silence said two things at once.

    "Nothing crosses the threshold" and "the bot is down" reached Telegram in
    the same form — none. One message a day makes real silence abnormal, and
    costs one line.
    """
    await notifier.send_digest("42", [], limit=5)

    assert len(bot.sent) == 1
    assert "rien au-dessus du seuil" in bot.sent[0]["text"]
    assert "/stats" in bot.sent[0]["text"]


async def test_sends_are_paced_apart(bot):
    """Without pacing, a catch-up cycle sends hundreds of alerts in a row and
    Telegram answers 429 — which the caller merely logs."""
    import time as _time
    notifier = TelegramNotifier(bot=bot, min_interval=0.05)
    start = _time.monotonic()

    await notifier.send_text("42", "un")
    await notifier.send_text("42", "deux")
    await notifier.send_text("42", "trois")

    assert _time.monotonic() - start >= 0.10
    assert len(bot.sent) == 3


async def test_pacing_is_off_when_the_interval_is_zero(bot):
    import time as _time
    notifier = TelegramNotifier(bot=bot, min_interval=0)
    start = _time.monotonic()

    for _ in range(5):
        await notifier.send_text("42", "x")

    assert _time.monotonic() - start < 0.05


async def test_health_report_names_only_the_failures(notifier, bot):
    """Forty sources make forty lines: only failures deserve to be named, the
    rest fits in a count."""
    stats = [
        {"name": f"greenhouse:board{i}", "ok": True, "count": 12,
         "error": None, "last_ok": "08:00"}
        for i in range(38)
    ]
    stats.append({"name": "jobspy", "ok": False, "count": 0,
                  "error": "429 blocked", "last_ok": "06:00"})

    await notifier.send_health("42", stats)

    text = bot.sent[0]["text"]
    assert "jobspy" in text and "429 blocked" in text
    assert "greenhouse:board0" not in text, "les sources saines ne sont pas listees"
    assert text.count("\n") <= 6, "le rapport doit tenir en quelques lignes"


async def test_health_report_is_a_single_line_when_all_is_well(notifier, bot):
    stats = [{"name": f"s{i}", "ok": True, "count": 10, "error": None,
              "last_ok": "08:00"} for i in range(40)]

    await notifier.send_health("42", stats)

    text = bot.sent[0]["text"]
    assert "40" in text
    assert "❌" not in text


async def test_error_messages_are_escaped(notifier, bot):
    await notifier.send_error("42", "boom <script>")
    assert "<script>" not in bot.sent[0]["text"]


async def test_document_is_sent_with_a_caption(notifier, bot):
    await notifier.send_document("42", b"# Lettre", "dossier.md", "Dossier prêt")
    assert bot.documents[0]["filename"] == "dossier.md"
    assert bot.documents[0]["caption"] == "Dossier prêt"


async def test_alert_mentions_the_other_cities(notifier, bot):
    job = make_job(score=90, location="Paris", also_in=["Berlin", "Madrid"])
    await notifier.send_alert("42", job)

    assert "+ 2 autres villes" in bot.sent[0]["text"]


async def test_alert_says_nothing_when_the_role_is_single_city(notifier, bot):
    await notifier.send_alert("42", make_job(score=90, location="Paris"))
    assert "autres villes" not in bot.sent[0]["text"]


async def test_alert_marks_an_estimated_salary_as_such(notifier, bot):
    job = make_job(score=90, salary_min=55000, salary_max=68000, currency="EUR",
                   salary_is_estimated=True, salary_confidence="medium")
    await notifier.send_alert("42", job)

    text = bot.sent[0]["text"]
    assert "estimé" in text
    assert "55" in text and "68" in text


async def test_alert_does_not_call_a_published_salary_an_estimate(notifier, bot):
    job = make_job(score=90, salary_min=55000, salary_max=68000, currency="EUR")
    await notifier.send_alert("42", job)

    assert "estimé" not in bot.sent[0]["text"]


async def test_alert_warns_about_a_brutal_housing_market(notifier, bot):
    job = make_job(score=90, location="Barcelona, Spain", housing_difficulty=5,
                   housing_note="Agences opaques, visites de groupe.")
    await notifier.send_alert("42", job)

    text = bot.sent[0]["text"]
    assert "Logement" in text
    assert "Agences opaques" in text


async def test_alert_stays_quiet_when_housing_is_unknown(notifier, bot):
    await notifier.send_alert("42", make_job(score=90))
    assert "Logement" not in bot.sent[0]["text"]


async def test_alert_header_keeps_its_accent(notifier, bot):
    await notifier.send_alert("42", make_job(score=90))
    assert "BELLE OPPORTUNITÉ" in bot.sent[0]["text"]


async def test_the_disposable_income_says_when_it_rests_on_an_estimate(notifier, bot):
    """It is the number that decides: it must not read as a fact."""
    job = make_job(score=70, net_delta_eur=340, salary_min=58000,
                   salary_max=68000, currency="EUR")
    job.salary_is_estimated = True
    await notifier.send_alert("42", job)

    text = bot.sent[0]["text"]
    assert "+340" in text
    assert "estimé" in text.split("Reste-à-vivre")[1].split("\n")[0]


async def test_an_announced_salary_carries_no_estimation_marker(notifier, bot):
    job = make_job(score=70, net_delta_eur=340, salary_min=58000,
                   salary_max=68000, currency="EUR")
    await notifier.send_alert("42", job)

    text_line = bot.sent[0]["text"].split("Reste-à-vivre")[1].split("\n")[0]
    assert "estimé" not in text_line


class TestTheMessageSaysWhichTrackItIs:
    """Reported: impossible to tell a mission from a permanent role.

    `contract` was collected by Free-Work, WTTJ, Phenom and SuccessFactors and
    stored in its own column, then shown nowhere. Only a line in EUR/day hinted
    at a mission, and a third of missions publish no rate at all — so a CDI and
    a six-month mission arrived in the same digest looking alike.
    """

    def _job(self, contract, **kw):
        job = make_job(score=74)
        job.contract = contract
        for k, v in kw.items():
            setattr(job, k, v)
        return job

    def test_a_mission_says_so(self, notifier):
        text = notifier._format_job(self._job("contractor"), "en-tête")
        assert "Mission freelance" in text

    def test_a_permanent_role_says_so(self, notifier):
        text = notifier._format_job(self._job("permanent"), "en-tête")
        assert "CDI" in text

    def test_it_comes_right_under_the_header(self, notifier):
        """First thing to know before deciding whether to read on."""
        lines = notifier._format_job(self._job("contractor"), "en-tête").split("\n")
        assert lines[0] == "en-tête"
        assert "Mission freelance" in lines[1]

    def test_a_mission_without_a_published_rate_is_still_labelled(self, notifier):
        """The rate line used to be the only clue, and it is often absent."""
        text = notifier._format_job(self._job("contractor", tjm_min=None, tjm_max=None),
                                    "en-tête")
        assert "Mission freelance" in text
        assert "€/j" not in text


def _noted(**kwargs):
    job = make_job(**kwargs)
    job.score_growth = 70
    job.score_stack = 70
    job.score_passion = 0
    job.seniority_fit = "match"
    return job


def test_the_employer_rank_shows_on_every_offer():
    """It only appeared for S/A and non-freelance, i.e. 4 % of messages: the
    direct cause of "I never see whether it is prestigious"."""
    line = _axes_line(_noted(company="Orus", tier="C"))

    assert "rang C" in line


def test_a_prestigious_rank_shows_too():
    line = _axes_line(_noted(company="Mistral AI", tier="S"))

    assert "rang S" in line


def test_a_mission_shows_its_track_and_no_rank():
    """On a contract the tier is the intermediary's: showing it would lie."""
    job = _noted(company="HOXTON PARTNERS", tier="C", contract="contractor",
                 tjm_min=500, tjm_max=500)

    line = _axes_line(job)

    assert "freelance" in line
    assert "rang" not in line


PROPOSAL = {
    "message_id": "m1", "job_id": "j1", "status": "interview",
    "intent": "interview", "title": "Data Engineer", "company": "Qonto",
    "subject": "Un echange la semaine prochaine ?",
    "sender": "rh@qonto.com",
}


def test_every_status_has_a_label():
    """Three places show them — /tracking, the recap, the proposals — and three
    vocabularies for six statuses would end up diverging."""
    from src.database import Database
    assert set(STATUS_LABELS) == set(Database.APPLICATION_STATUSES)


def test_a_proposal_can_be_answered_without_opening_the_mailbox():
    message = format_mail_proposal(PROPOSAL)
    assert "Qonto" in message
    assert "Data Engineer" in message
    assert "Un echange la semaine prochaine ?" in message
    assert "rh@qonto.com" in message


def test_a_proposal_carries_its_two_buttons():
    buttons = mail_keyboard("m1").inline_keyboard[0]
    assert [b.callback_data for b in buttons] == ["mailok:m1", "mailno:m1"]


def test_the_callback_data_fits_telegram_s_limit():
    """Telegram caps callback_data at 64 bytes; a Gmail id takes about twenty,
    but nothing guarantees it on Google's side."""
    for button in mail_keyboard("1" * 40).inline_keyboard[0]:
        assert len(button.callback_data.encode("utf-8")) <= 64


def test_an_automatic_move_says_which_mail_moved_it():
    """"Why did this application move to rejected?" must be answerable from the
    message itself."""
    message = format_mail_applied({**PROPOSAL, "status": "interview"})
    assert "Qonto" in message
    assert "rh@qonto.com" in message


def test_the_recap_keeps_quiet_when_nothing_moved():
    """A tracker that sends a message to say it has nothing to say becomes a
    source of noise, and a source of noise ends up muted."""
    assert format_mail_recap([]) is None


def test_the_recap_gathers_acknowledgements_and_rejections():
    rows = [
        {"intent": "acknowledgement", "subject": "Bien recu",
         "sender": "jobs@qonto.com", "applied": 1},
        {"intent": "rejection", "subject": "Votre candidature",
         "sender": "rh@doctolib.com", "applied": 1},
    ]
    message = format_mail_recap(rows)
    assert "jobs@qonto.com" in message
    assert "rh@doctolib.com" in message


def test_the_recap_ignores_what_did_not_move():
    """Proposals are notified right away; the recap only tells what moved on
    its own."""
    rows = [{"intent": "interview", "subject": "Entretien ?",
             "sender": "rh@qonto.com", "applied": 0}]
    assert format_mail_recap(rows) is None


def test_two_applications_at_the_same_employer_do_not_look_alike():
    """Two applications at the same employer: without the title, both messages
    would be indistinguishable and nobody would know which one moved."""
    data = format_mail_applied({**PROPOSAL, "title": "Data Engineer"})
    analyse = format_mail_applied({**PROPOSAL, "title": "Analytics Engineer"})

    assert "Data Engineer" in data
    assert "Analytics Engineer" in analyse
    assert data != analyse


def test_a_proposal_says_where_the_application_would_go():
    """Confirming without knowing what one confirms is not confirming: the
    question must name the status a yes would set."""
    assert status_label("interview") in format_mail_proposal(PROPOSAL)


def test_the_recap_leaves_out_a_rejection_still_awaiting_an_answer():
    """A rejection that is only proposed has set nothing. Announcing it as a
    move would suggest a status that does not exist in the database."""
    rows = [{"intent": "rejection", "subject": "Votre candidature",
             "sender": "rh@doctolib.com", "applied": 0}]
    assert format_mail_recap(rows) is None


def test_the_recap_repeats_an_interview_as_a_reminder():
    """A recorded invitation already sent its message as it came — except when
    that send failed, and it is the most valuable message the tracker produces.
    A line read twice costs less than an interview announced zero times: it
    comes back in the morning, worded as a reminder."""
    rows = [{"intent": "interview", "subject": "Entretien ?",
             "sender": "rh@qonto.com", "applied": 1}]

    message = format_mail_recap(rows)

    assert message is not None
    assert "rh@qonto.com" in message
    assert "rappel" in message.lower()


def test_the_recap_counts_only_what_it_lists():
    """Announcing three moves and listing only two would cast doubt on the
    rest: the count is that of the lines that follow, not of the emails read."""
    rows = [
        {"intent": "rejection", "subject": "Votre candidature",
         "sender": "rh@doctolib.com", "applied": 1},
        {"intent": "interview", "subject": "Entretien ?",
         "sender": "rh@qonto.com", "applied": 0},
    ]
    message = format_mail_recap(rows)

    assert "1 candidature(s)" in message
    assert "rh@qonto.com" not in message


# --- what a third party writes, and what Telegram refuses --------------------

HOSTILE = {
    "message_id": "m1", "job_id": "j1", "status": "interview",
    "intent": "interview", "title": "Data <Engineer>",
    "company": "Foo & <b>Bar", "subject": "Re: <Data Engineer>",
    "sender": "rh@<qonto>.com",
}


def test_a_proposal_escapes_what_a_stranger_wrote():
    """The subject, the sender and the employer name are the only third-party
    text in the whole notifier. Unescaped, Telegram rejects the whole message
    and the question never arrives — so the application does not move, with
    nothing saying so."""
    message = format_mail_proposal(HOSTILE)

    assert "&amp;" in message
    assert "<Data Engineer>" not in message
    assert "<Engineer>" not in message
    assert "<b>Bar" not in message
    assert "<qonto>" not in message


def test_an_automatic_move_escapes_what_a_stranger_wrote():
    message = format_mail_applied(HOSTILE)

    assert "&amp;" in message
    assert "<Data Engineer>" not in message
    assert "<Engineer>" not in message
    assert "<b>Bar" not in message
    assert "<qonto>" not in message


def test_the_recap_escapes_what_a_stranger_wrote():
    rows = [{"intent": "rejection", "subject": "Re: <Data Engineer>",
             "sender": "Foo & <b>Bar <rh@qonto.com>", "applied": 1}]

    message = format_mail_recap(rows)

    assert "&amp;" in message
    assert "<Data Engineer>" not in message
    assert "<b>Bar" not in message


# --- the 4096-character limit ------------------------------------------------

def test_a_short_text_stays_one_message():
    assert split_for_telegram("une ligne\net une autre") == [
        "une ligne\net une autre"
    ]


def test_a_long_text_is_cut_on_line_breaks():
    """Splitting, not truncating: what is tracked must stay readable in full,
    and an application cut in the middle can be reread nowhere."""
    text_lines = [f"ligne {n} " + "x" * 90 for n in range(100)]

    chunks = split_for_telegram("\n".join(text_lines))

    assert len(chunks) > 1
    assert all(len(m) <= TELEGRAM_LIMIT for m in chunks)
    # Nothing lost and nothing reordered: the lines read end to end.
    assert "\n".join(chunks).split("\n") == text_lines


def test_a_single_line_longer_than_the_limit_is_still_sent():
    """A case no line break can save. Cutting it flush beats returning a chunk
    Telegram will refuse."""
    chunks = split_for_telegram("y" * (TELEGRAM_LIMIT * 2 + 7))

    assert all(len(m) <= TELEGRAM_LIMIT for m in chunks)
    assert "".join(chunks) == "y" * (TELEGRAM_LIMIT * 2 + 7)


# --- multi-user: the chat travels with each send -----------------------------


async def test_each_send_goes_to_the_chat_it_names(bot):
    notifier = TelegramNotifier(bot=bot, min_interval=0)

    await notifier.send_text("42", "pour A")
    await notifier.send_text("77", "pour B")

    assert [(m["chat_id"], m["text"]) for m in bot.sent] == [
        ("42", "pour A"), ("77", "pour B"),
    ]


async def test_a_digest_goes_entirely_to_its_chat(bot):
    notifier = TelegramNotifier(bot=bot, min_interval=0)

    await notifier.send_digest("77", [make_job(score=80)], limit=5)

    assert {m["chat_id"] for m in bot.sent} == {"77"}


async def test_a_document_goes_to_the_chat_it_names(notifier, bot):
    await notifier.send_document("77", b"# Lettre", "dossier.md", "Dossier prêt")

    assert bot.documents[0]["chat_id"] == "77"


def test_the_notifier_no_longer_pins_a_chat(bot):
    """A chat fixed in the constructor means a single recipient for the whole
    process: exactly what multi-user removes."""
    with pytest.raises(TypeError):
        TelegramNotifier(bot=bot, chat_id="42")


def _mail_entry() -> dict:
    return {"message_id": "m1", "intent": "interview", "status": "interview",
            "title": "Data Engineer", "company": "ACME", "subject": "Suite",
            "sender": "rh@acme.com"}


async def test_a_channel_binds_its_chat_to_every_send(bot):
    """The cycle functions still talk to a notifier without a chat: the channel
    provides it, and fixes it once and for all."""
    channel = UserChannel(TelegramNotifier(bot=bot, min_interval=0), "77")
    job = make_job(score=80)

    await channel.send_alert(job)
    shown = await channel.send_digest([job], limit=5)
    await channel.send_text("x")
    await channel.send_document(b"# L", "l.md", "Dossier")

    assert shown == [job]
    assert {m["chat_id"] for m in bot.sent} == {"77"}
    assert bot.documents[0]["chat_id"] == "77"


async def test_a_channel_passes_the_mail_messages_through(bot):
    channel = UserChannel(TelegramNotifier(bot=bot, min_interval=0), "77")

    await channel.send_mail_proposal(_mail_entry())
    await channel.send_mail_applied(_mail_entry())
    recap = await channel.send_mail_recap([])

    assert recap is False
    assert [m["chat_id"] for m in bot.sent] == ["77", "77"]


async def test_a_channel_without_a_chat_refuses_to_send(bot):
    """Raise rather than stay silent: `run_collect_cycle` only marks a job as
    alerted after a successful send. A mute channel would mark it without
    anyone having seen it."""
    channel = UserChannel(TelegramNotifier(bot=bot, min_interval=0), None)

    with pytest.raises(NoChatLinked):
        await channel.send_text("x")
    assert bot.sent == []


def test_a_channel_formats_like_the_notifier(bot):
    notifier = TelegramNotifier(bot=bot, min_interval=0)
    job = make_job(score=80)

    assert UserChannel(notifier, "77").format_job(job, "h") == \
        notifier.format_job(job, "h")
