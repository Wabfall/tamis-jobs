# tests/test_bot.py
from datetime import datetime, timedelta, timezone

import pytest

from src.bot import JobBot
from src.database import Database
from src.notifier import status_label
from src.pause import is_paused
from src.users import OWNER_USER_ID, UserRepository
from tests.conftest import make_job
from tests.telegram_fixtures import FakeScores, member, owner, prefs
from types import SimpleNamespace


class FakeQuery:
    def __init__(self, data, chat_id="42"):
        self.data = data
        self.answers = []
        self.message = type("Msg", (), {"chat_id": chat_id})()

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


class FakeUpdate:
    def __init__(self, data=None, chat_id="42"):
        self.callback_query = FakeQuery(data, chat_id) if data else None
        self.effective_chat = type("Chat", (), {"id": int(chat_id)})()
        self.message = type("Msg", (), {"chat_id": chat_id})()


class FakeNotifier:
    """The bot's notifier: every send takes the chat as first argument."""

    def __init__(self):
        self.texts = []
        self.documents = []
        self.markups = []
        self.chats = []

    async def send_text(self, chat_id, text, reply_markup=None):
        self.chats.append(str(chat_id))
        self.texts.append(text)
        self.markups.append(reply_markup)

    async def send_document(self, chat_id, content, filename, caption):
        self.chats.append(str(chat_id))
        self.documents.append((filename, caption))

    def format_job(self, job, header, language=None):
        """The real notifier renders a full offer; here the header is enough."""
        return f"{header} — {job.title} @ {job.company}"


class FakeLLM:
    def __init__(self, text="## Lettre de motivation\nBonjour."):
        self._text = text
        self.calls = []
        self.profiles = []
        self.user_ids = []

    async def build_application(self, job, profile=None, *, user_id=None, language=None):
        self.calls.append(job.id)
        self.profiles.append(profile)
        self.user_ids.append(user_id)
        return self._text


def _test_profiles(user_id):
    """Account no. 1 saved nothing (it falls back on profile.yaml); the other
    accounts have a profile, otherwise the 📄 button would refuse them."""
    return prefs(profile="" if user_id == OWNER_USER_ID else "Profil libre de test")


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "t.db"))


@pytest.fixture
def finance():
    from src.config import CityCost, FinanceConfig

    return FinanceConfig(
        current_net_monthly=2700,
        baseline_city="barcelona",
        cities={"barcelona": CityCost(rent=1150, living=700, tax_rate=0.22)},
        currency_to_eur={"EUR": 1.0, "USD": 0.92, "GBP": 1.17},
    )


@pytest.fixture
def users(db):
    return UserRepository(db)


@pytest.fixture
def owner_user(users):
    """Account no. 1, admin, linked to chat 42 that every historical test uses
    by default."""
    return owner(users, chat_id="42")


@pytest.fixture
def bot(db, users, owner_user, tmp_path, finance):
    return JobBot(
        db=db,
        notifier=FakeNotifier(),
        llm=FakeLLM(),
        users=users,
        letters_dir=str(tmp_path / "letters"),
        digest_size=5,
        finance=finance,
        prefs_for=_test_profiles,
    )


async def test_thumbs_up_is_recorded(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)

    await bot.on_callback(FakeUpdate(data=f"up:{job.id}"), None)

    liked, _ = db.get_feedback_examples(user_id=1)
    assert [j.id for j in liked] == [job.id]


async def test_thumbs_down_is_recorded(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)

    await bot.on_callback(FakeUpdate(data=f"down:{job.id}"), None)

    _, disliked = db.get_feedback_examples(user_id=1)
    assert [j.id for j in disliked] == [job.id]


@pytest.mark.parametrize("current", ["acknowledged", "interview",
                                     "answered", "rejected"])
async def test_the_sent_button_never_moves_an_application_back(bot, db,
                                                               current):
    """An alert's old "✅ Applied" stays tappable: a press after an email moved
    the application forward must not demote it, and the answer says where it
    stands rather than "marked as sent"."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, current, user_id=1)
    update = FakeUpdate(data=f"sent:{job.id}")

    await bot.on_callback(update, None)

    assert db.get_application_status(job.id, user_id=1) == current
    [reply] = update.callback_query.answers
    assert "envoyée" not in reply
    assert status_label(current) in reply


async def test_the_sent_button_marks_a_fresh_application(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)
    update = FakeUpdate(data=f"sent:{job.id}")

    await bot.on_callback(update, None)

    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert update.callback_query.answers == ["✅ marquée envoyée"]


async def test_callback_from_a_foreign_chat_is_ignored(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)

    await bot.on_callback(FakeUpdate(data=f"up:{job.id}", chat_id="999"), None)

    liked, _ = db.get_feedback_examples(user_id=1)
    assert liked == []










async def test_apply_is_rate_limited_per_hour(bot, db):
    from src import budget, llm_usage

    job = make_job()
    db.save(job, filter_reason=None)
    for _ in range(budget.HOURLY_LIMITS["letter"]):
        llm_usage.record(db, user_id=1, purpose="letter", input_tokens=0,
                         output_tokens=0, cost_eur=0.0)

    await bot.on_callback(FakeUpdate(data=f"apply:{job.id}"), None)

    assert bot._llm.calls == []


async def test_apply_on_an_unknown_job_answers_without_crashing(bot):
    update = FakeUpdate(data="apply:doesnotexist")
    await bot.on_callback(update, None)
    assert any("introuvable" in (a or "") for a in update.callback_query.answers)


async def test_malformed_callback_data_is_ignored(bot):
    update = FakeUpdate(data="garbage")
    await bot.on_callback(update, None)
    assert bot._notifier.documents == []


async def test_top_command_lists_scored_jobs(bot, db):
    db.save(make_job(url="https://a", score=90), filter_reason=None)
    await bot.cmd_top(FakeUpdate(), None)
    assert any("90" in text for text in bot._notifier.texts)




async def test_top_command_reports_emptiness(bot):
    await bot.cmd_top(FakeUpdate(), None)
    assert "aucune" in bot._notifier.texts[0].lower()


async def test_pause_and_resume_toggle_persisted_state(bot, db):
    await bot.cmd_pause(FakeUpdate(), None)
    assert is_paused(db, OWNER_USER_ID) is True

    await bot.cmd_resume(FakeUpdate(), None)
    assert is_paused(db, OWNER_USER_ID) is False

async def test_pause_says_that_mail_reading_stops_too(bot):
    """When paused, Gmail reading does not run: "collection goes on" alone
    would suggest that emails are still read."""
    await bot.cmd_pause(FakeUpdate(), None)

    [reply] = bot._notifier.texts
    assert "mail" in reply.lower()


async def test_stats_reports_filter_reasons(bot, db):
    db.save(make_job(url="https://a"), filter_reason="country:PL")
    await bot.cmd_stats(FakeUpdate(), None)
    assert "country:PL" in bot._notifier.texts[0]


async def test_commands_from_a_foreign_chat_are_ignored(bot):
    await bot.cmd_top(FakeUpdate(chat_id="999"), None)
    assert bot._notifier.texts == []


async def test_stats_reports_the_measured_salary_bias(bot, db):
    for i in range(25):
        job = make_job(url=f"https://p/{i}", salary_min=50000, salary_max=50000,
                       currency="EUR")
        job.salary_estimate_min = job.salary_estimate_max = 60000
        db.save(job, filter_reason=None)

    await bot.cmd_stats(FakeUpdate(), None)

    reply_text = bot._notifier.texts[0]
    assert "salaire" in reply_text.lower()
    assert "eur" in reply_text.lower()
    assert "20" in reply_text  # +20 % measured optimism


async def test_stats_says_when_there_is_nothing_measured_yet(bot, db):
    db.save(make_job(), filter_reason=None)
    await bot.cmd_stats(FakeUpdate(), None)

    assert "aucune annonce avec salaire" in bot._notifier.texts[0].lower()


async def test_stats_refuses_to_correct_from_a_foreign_market(bot, db):
    """The sensitive point: 25 American measurements justify no correction on a
    European offer."""
    for i in range(25):
        job = make_job(url=f"https://us/{i}", country="US", currency="USD",
                       salary_min=150000, salary_max=150000)
        job.salary_estimate_min = job.salary_estimate_max = 110000
        db.save(job, filter_reason="country:US")

    await bot.cmd_stats(FakeUpdate(), None)

    reply_text = bot._notifier.texts[0].lower()
    assert "usd" in reply_text
    assert "aucune correction" in reply_text


# --- /rescore, /skills, /market ----------------------------------------------


@pytest.fixture
def search():
    from src.config import SearchConfig

    return SearchConfig(
        alert_threshold=72, digest_threshold=55, digest_size=5, max_age_days=45,
        countries=["FR"],
        weights={"growth": 30, "stack": 32, "passion": 18, "money": 12,
                 "housing": 8},
        seniority_penalty={"under": 8, "match": 0, "over": 20},
        data_signals=["data"], role_signals=["engineer"],
        titles_exclude=[], company_blacklist=[],
    )


@pytest.fixture
def tuning_bot(db, users, owner_user, tmp_path, finance, search):
    from src.config import CompanyRef

    return JobBot(
        db=db, notifier=FakeNotifier(), llm=FakeLLM(), users=users,
        letters_dir=str(tmp_path / "letters"), digest_size=5,
        finance=finance, search=search,
        companies=[CompanyRef(ats="ashby", board="qonto", theme="data"),
                   CompanyRef(ats="ashby", board="suno", theme="music")],
        prefs_for=_test_profiles,
    )


def _stored_scored_job(db, **kwargs):
    job = make_job(**kwargs)
    job.score_growth = 70
    job.score_passion = 0
    job.score_stack = 80
    job.seniority_fit = "match"
    job.score = 5  # deliberately wrong: /rescore must fix it
    db.save(job, filter_reason=None)
    return job


async def test_rescore_corrects_a_stale_total(tuning_bot, db):
    job = _stored_scored_job(db)

    await tuning_bot.cmd_rescore(FakeUpdate(), None)

    assert db.get_by_id(job.id).score > 5


async def test_rescore_reports_how_many_cross_each_threshold(tuning_bot, db):
    _stored_scored_job(db)

    await tuning_bot.cmd_rescore(FakeUpdate(), None)

    text = tuning_bot._notifier.texts[0]
    assert "Rescore" in text
    assert "seuil d'alerte" in text
    assert "seuil de digest" in text


async def test_rescore_costs_no_llm_call(tuning_bot, db):
    _stored_scored_job(db)

    await tuning_bot.cmd_rescore(FakeUpdate(), None)

    assert tuning_bot._llm.calls == []


async def test_rescore_ignores_a_foreign_chat(tuning_bot, db):
    job = _stored_scored_job(db)

    await tuning_bot.cmd_rescore(FakeUpdate(chat_id="999"), None)

    assert db.get_by_id(job.id).score == 5


async def test_skills_ranks_by_share_of_postings(tuning_bot, db):
    for i, skills in enumerate([["Airflow"], ["Airflow"], ["Scala"]]):
        job = make_job(url=f"https://x/{i}")
        job.missing_skills = skills
        db.save(job, filter_reason=None)

    await tuning_bot.cmd_skills(FakeUpdate(), None)

    text = tuning_bot._notifier.texts[0]
    assert "Airflow" in text
    assert "67 %" in text
    assert text.index("Airflow") < text.index("Scala")


async def test_skills_says_so_when_there_is_nothing_to_measure(tuning_bot):
    await tuning_bot.cmd_skills(FakeUpdate(), None)
    assert "rien à mesurer" in tuning_bot._notifier.texts[0]


async def test_market_separates_boards_that_hire_from_silent_ones(tuning_bot, db):
    db.save(make_job(url="https://a", board="qonto"), filter_reason=None)
    db.save(make_job(url="https://b", board="qonto"), filter_reason=None)

    await tuning_bot.cmd_market(FakeUpdate(), None)

    text = tuning_bot._notifier.texts[0]
    assert "qonto" in text
    assert "Silencieux" in text
    assert "suno" in text


async def test_market_does_not_count_a_filtered_posting_as_hiring(tuning_bot, db):
    db.save(make_job(url="https://a", board="qonto"),
            filter_reason="title:out_of_scope")

    await tuning_bot.cmd_market(FakeUpdate(), None)

    text = tuning_bot._notifier.texts[0]
    assert "Silencieux (2/2)" in text


async def test_reconsider_forgets_rule_rejections(tuning_bot, db):
    db.save(make_job(url="https://a"), filter_reason="title:out_of_scope")

    await tuning_bot.cmd_reconsider(FakeUpdate(), None)

    assert db.get_recent(hours=24) == []
    assert "1 offre(s) oubliée(s)" in tuning_bot._notifier.texts[0]


async def test_reconsider_accepts_a_single_motive(tuning_bot, db):
    db.save(make_job(url="https://a"), filter_reason="title:out_of_scope")
    hors_zone = make_job(url="https://b")
    db.save(hors_zone, filter_reason="country:US")

    ctx = type("Ctx", (), {"args": ["title"]})()
    await tuning_bot.cmd_reconsider(FakeUpdate(), ctx)

    assert db.exists(hors_zone.id) is True


async def test_reconsider_refuses_an_unknown_motive(tuning_bot, db):
    job = make_job(url="https://a")
    db.save(job, filter_reason="title:out_of_scope")

    ctx = type("Ctx", (), {"args": ["nimportequoi"]})()
    await tuning_bot.cmd_reconsider(FakeUpdate(), ctx)

    assert db.exists(job.id) is True
    assert "Motif inconnu" in tuning_bot._notifier.texts[0]


async def test_reconsider_ignores_a_foreign_chat(tuning_bot, db):
    job = make_job(url="https://a")
    db.save(job, filter_reason="title:out_of_scope")

    await tuning_bot.cmd_reconsider(FakeUpdate(chat_id="999"), None)

    assert db.exists(job.id) is True


def _proposal(db, job, intent="interview"):
    """A pending proposal, as the cycle would have recorded it."""
    db.record_email_event(
        message_id="m1", thread_id="t1",
        received_at=datetime.now(timezone.utc), sender="rh@qonto.com",
        subject="Un echange la semaine prochaine ?", job_id=job.id,
        intent=intent, confidence="low",
     user_id=1)


async def test_confirming_a_mail_proposal_posts_the_status(bot, db):
    """A proposal's ✅ button: the same rule as the automatic cycle, because the
    same code sets the status."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    await bot.on_callback(FakeUpdate(data="mailok:m1"), None)

    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert db.get_pending_mail_ids(user_id=1) == []


async def test_refusing_a_mail_proposal_writes_nothing(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    await bot.on_callback(FakeUpdate(data="mailno:m1"), None)

    assert db.get_application_status(job.id, user_id=1) == "sent"
    assert db.get_pending_mail_ids(user_id=1) == []


async def test_a_confirmation_from_a_foreign_chat_is_ignored(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    await bot.on_callback(FakeUpdate(data="mailok:m1", chat_id="999"), None)

    assert db.get_application_status(job.id, user_id=1) == "sent"


async def test_tracking_names_the_senders_it_could_not_place(bot, db):
    """The only way to discover the domain `mail.senders` is missing: without
    this list, missed emails stay missed forever."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    db.record_email_event(
        message_id="m2", thread_id="t2",
        received_at=datetime.now(timezone.utc),
        sender="recrutement@inconnu.fr", subject="Votre profil",
     user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    assert "inconnu.fr" in "\n".join(bot._notifier.texts)


async def test_a_display_name_never_passes_for_a_domain(bot, db):
    """A `From` is not an address: `Name <address>` at best, a `Mail Delivery
    System <MAILER-DAEMON>` with no at sign at worst. Cutting on the last at
    sign then returns the whole header, and the line that promises domains
    serves a display name — which teaches nothing and blurs the real ones."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    moment = datetime.now(timezone.utc)
    db.record_email_event(
        message_id="m2", thread_id="t2", received_at=moment,
        sender="Mail Delivery System <MAILER-DAEMON>", subject="Echec",
     user_id=1)
    # An at sign in the display name, none in the address: without removing the
    # chevrons, the name would supply the "domain".
    db.record_email_event(
        message_id="m3", thread_id="t3", received_at=moment,
        sender='"ancien@service" <MAILER-DAEMON>', subject="Echec",
     user_id=1)
    db.record_email_event(
        message_id="m4", thread_id="t4", received_at=moment,
        sender="Jean Dupont <jean@inconnu.fr>", subject="Votre profil",
     user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    sent = "\n".join(bot._notifier.texts).lower()
    assert "inconnu.fr" in sent
    assert "mailer-daemon" not in sent
    assert "service" not in sent
    assert "jean dupont" not in sent


async def test_a_confirmation_announces_the_status_it_posted(bot, db):
    """The button's answer must name what was just written: a fixed phrase
    would let a crookedly set status through without saying anything."""

    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    update = FakeUpdate(data="mailok:m1")
    await bot.on_callback(update, None)

    posed = db.get_application_status(job.id, user_id=1)
    assert update.callback_query.answers == [f"✅ {status_label(posed)}"]


async def test_a_refusal_answers_once_and_announces_nothing_posted(bot, db):
    """A no closes on the spot: going on to the setting would announce two
    contradictory things for a single press."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    update = FakeUpdate(data="mailno:m1")
    await bot.on_callback(update, None)

    assert update.callback_query.answers == ["✖️ ignoré"]


async def test_tracking_shows_every_status(bot, db):
    """`acknowledged` and `interview` were silent: the pipeline carried them,
    the display did not name them, and an application disappeared from /suivi
    as it moved forward."""

    for rank, status_value in enumerate(Database.APPLICATION_STATUSES):
        job = make_job(url=f"https://exemple.test/{rank}")
        db.save(job, filter_reason=None)
        db.set_application_status(job.id, status_value, user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    reply_text = "\n".join(bot._notifier.texts)
    for status_value in Database.APPLICATION_STATUSES:
        assert status_label(status_value) in reply_text


async def test_refusing_after_a_confirmation_does_not_claim_to_have_ignored(bot, db):
    """The Telegram keyboard stays tappable forever: one confirms, changes
    one's mind ten minutes later and taps ✖️ on the same message. Nothing is
    undone — so the bot must not answer that it ignored something, or it
    announces the opposite of what is in the database."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)
    await bot.on_callback(FakeUpdate(data="mailok:m1"), None)

    update = FakeUpdate(data="mailno:m1")
    await bot.on_callback(update, None)

    assert db.get_application_status(job.id, user_id=1) == "interview"
    assert "ignoré" not in update.callback_query.answers[0]


async def test_a_confirmation_on_a_vanished_offer_invents_no_cause(bot, db):
    """Five refusals lead to this message and only one is "the tracking moved":
    it must only assert what is known, that is, that nothing was set."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)
    db.forget(job.id)

    update = FakeUpdate(data="mailok:m1")
    await bot.on_callback(update, None)

    assert "bougé" not in update.callback_query.answers[0]


async def test_tracking_splits_rather_than_dying_on_a_long_pipeline(bot, db):
    """Telegram refuses beyond 4096 characters and the whole command dies with
    the message: whoever has the most to track would get nothing any more.
    Rejected applications are never purged from the pipeline, so a few months
    of searching are enough."""
    from src.notifier import TELEGRAM_LIMIT

    for rank in range(60):
        job = make_job(url=f"https://exemple.test/{rank}",
                       title=f"Data Engineer {rank}")
        db.save(job, filter_reason=None)
        db.set_application_status(job.id, "sent", user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    assert len(bot._notifier.texts) > 1
    assert all(len(reply_text) <= TELEGRAM_LIMIT for reply_text in bot._notifier.texts)
    assert "Data Engineer 59" in "\n".join(bot._notifier.texts)


async def test_tracking_does_not_understate_the_pile_of_unmatched_mails(bot, db):
    """Reading "10 unmatched emails" when there are three hundred hides exactly
    what this line exists to show."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    for rank in range(15):
        db.record_email_event(
            message_id=f"o{rank}", thread_id=f"t{rank}",
            received_at=datetime.now(timezone.utc),
            sender=f"rh@inconnu{rank}.fr", subject="Votre profil",
         user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    assert "Plus de" in "\n".join(bot._notifier.texts)


async def test_tracking_gives_the_exact_count_when_it_shows_them_all(bot, db):
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    for rank in range(3):
        db.record_email_event(
            message_id=f"o{rank}", thread_id=f"t{rank}",
            received_at=datetime.now(timezone.utc),
            sender=f"rh@inconnu{rank}.fr", subject="Votre profil",
         user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    reply_text = "\n".join(bot._notifier.texts)
    assert "3 mail(s)" in reply_text
    assert "Plus de" not in reply_text


async def test_tracking_forgets_unmatched_mails_older_than_a_week(bot, db):
    """A domain already added to `mail.senders` must not keep claiming a fix
    made long ago."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    db.record_email_event(
        message_id="vieux", thread_id="t9",
        received_at=datetime.now(timezone.utc) - timedelta(days=30),
        sender="rh@corrige.fr", subject="Votre profil",
     user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    assert "corrige.fr" not in "\n".join(bot._notifier.texts)


async def test_tracking_lists_domains_and_not_display_names(bot, db):
    """A `From` without an at sign — an internal relay, a non-delivery report —
    would pour a display name into a list that promises domains."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    db.record_email_event(
        message_id="daemon", thread_id="t8",
        received_at=datetime.now(timezone.utc),
        sender="Mail Delivery System <MAILER-DAEMON>", subject="Non remis",
     user_id=1)
    db.record_email_event(
        message_id="propre", thread_id="t7",
        received_at=datetime.now(timezone.utc),
        sender="Qonto RH <rh@qonto.com>", subject="Votre profil",
     user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    reply_text = "\n".join(bot._notifier.texts)
    assert "qonto.com" in reply_text
    assert "Mail Delivery System" not in reply_text
    assert "MAILER-DAEMON" not in reply_text


async def test_tracking_asks_the_pending_questions_again(bot, db):
    """A proposal's keyboard is the only place where it is answered.

    When the notification got lost — Telegram unreachable at the time of the
    cycle — the board's chip signalled a question that nothing allowed
    answering any more. /suivi asks it again, message and buttons included.
    """
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    await bot.cmd_tracking(FakeUpdate(), None)

    messages = "\n".join(bot._notifier.texts)
    assert "Un echange la semaine prochaine ?" in messages
    buttons = [
        button.callback_data
        for markup in bot._notifier.markups if markup is not None
        for line in markup.inline_keyboard for button in line
    ]
    assert "mailok:m1" in buttons and "mailno:m1" in buttons


async def test_a_reasked_question_says_where_the_yes_would_lead(bot, db):
    """Confirming without knowing what one confirms is not confirming. The
    recorded intent is not the status — `rejection` sets `rejected` — and the
    question must name the status, as on the first send."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job, intent="rejection")

    await bot.cmd_tracking(FakeUpdate(), None)

    (question,) = [t for t in bot._notifier.texts
                   if "Un echange la semaine prochaine ?" in t]
    assert status_label("rejected") in question
    assert "rejection" not in question


async def test_tracking_does_not_question_what_the_cycle_already_posted(bot, db):
    """A status set on its own waits for nothing: offering it again would
    invite confirming an already advanced application."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    db.record_email_event(
        message_id="m1", thread_id="t1",
        received_at=datetime.now(timezone.utc), sender="rh@qonto.com",
        subject="Un echange la semaine prochaine ?", job_id=job.id,
        intent="interview", confidence="high", applied=True,
        decided_at=datetime.now(timezone.utc),
     user_id=1)

    await bot.cmd_tracking(FakeUpdate(), None)

    assert "Un echange la semaine prochaine ?" not in "\n".join(
        bot._notifier.texts)


async def test_tracking_names_the_application_the_question_is_about(bot, db):
    """A question without a title or an employer cannot be settled: that is
    what the cycle's message said, and the reminder must say as much."""
    job = make_job(title="Data Engineer", company="Qonto")
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)

    await bot.cmd_tracking(FakeUpdate(), None)

    question = [t for t in bot._notifier.texts
                if "Un echange la semaine prochaine ?" in t]
    assert len(question) == 1
    assert "Data Engineer" in question[0] and "Qonto" in question[0]


async def test_tracking_does_not_reopen_a_settled_question(bot, db):
    """Answered is answered: asking the question again would cast doubt on the
    answer already given."""
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=1)
    _proposal(db, job)
    await bot.on_callback(FakeUpdate(data="mailno:m1"), None)
    bot._notifier.texts.clear()
    bot._notifier.markups.clear()

    await bot.cmd_tracking(FakeUpdate(), None)

    assert "Un echange la semaine prochaine ?" not in "\n".join(
        bot._notifier.texts)


# --- multi-user: resolution by chat_id ---------------------------------------


@pytest.fixture
def bob(users):
    return member(users, "bob@example.com", chat_id="77")


async def test_the_answer_goes_back_to_the_chat_that_asked(bot, bob):
    await bot.cmd_top(FakeUpdate(chat_id="77"), None)

    assert bot._notifier.chats == ["77"]


async def test_a_deactivated_account_is_ignored_like_a_stranger(bot, users, bob):
    users.set_active(bob.id, False)

    await bot.cmd_top(FakeUpdate(chat_id="77"), None)

    assert bot._notifier.texts == []


async def test_a_vote_counts_for_the_user_who_cast_it(bot, db, bob):
    job = make_job()
    db.save(job, filter_reason=None)

    await bot.on_callback(FakeUpdate(data=f"up:{job.id}", chat_id="77"), None)

    liked_bob, _ = db.get_feedback_examples(user_id=bob.id)
    liked_owner, _ = db.get_feedback_examples(user_id=OWNER_USER_ID)
    assert [j.id for j in liked_bob] == [job.id]
    assert liked_owner == []


async def test_the_sent_button_moves_only_the_user_s_own_application(bot, db, bob):
    job = make_job()
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "interview", user_id=OWNER_USER_ID)

    await bot.on_callback(FakeUpdate(data=f"sent:{job.id}", chat_id="77"), None)

    assert db.get_application_status(job.id, user_id=bob.id) == "sent"
    assert db.get_application_status(job.id, user_id=OWNER_USER_ID) == "interview"


async def test_tracking_shows_only_the_user_s_own_applications(bot, db, bob):
    job = make_job(title="Poste du proprietaire")
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=OWNER_USER_ID)

    await bot.cmd_tracking(FakeUpdate(chat_id="77"), None)

    reply_text = "\n".join(bot._notifier.texts)
    assert "Poste du proprietaire" not in reply_text
    assert "Aucune candidature" in reply_text


async def test_a_pause_belongs_to_the_user_who_asked(bot, db, bob):
    await bot.cmd_pause(FakeUpdate(chat_id="77"), None)

    assert is_paused(db, bob.id) is True
    assert is_paused(db, OWNER_USER_ID) is False




@pytest.mark.parametrize("command", ["cmd_rescore", "cmd_recheck",
                                      "cmd_reconsider", "cmd_market",
                                      "cmd_skills"])
async def test_operating_commands_are_for_admins_only(tuning_bot, db, users,
                                                      command):
    member(users, "bob@example.com", chat_id="77")
    job = _stored_scored_job(db)

    await getattr(tuning_bot, command)(FakeUpdate(chat_id="77"), None)

    assert tuning_bot._notifier.texts == ["🔒 Commande réservée aux administrateurs."]
    assert tuning_bot._notifier.chats == ["77"]
    assert db.get_by_id(job.id).score == 5


async def test_an_admin_other_than_the_owner_may_rescore(tuning_bot, db, users):
    member(users, "admin2@example.com", chat_id="88", admin=True)
    job = _stored_scored_job(db)

    await tuning_bot.cmd_rescore(FakeUpdate(chat_id="88"), None)

    assert db.get_by_id(job.id).score > 5


async def test_everyday_commands_stay_open_to_members(bot, users):
    member(users, "bob@example.com", chat_id="77")

    await bot.cmd_stats(FakeUpdate(chat_id="77"), None)

    assert "Stats" in bot._notifier.texts[0]


class FakeContext:
    def __init__(self, *args):
        self.args = list(args)


def _link_token(db, user):
    from src.auth.tokens import OneTimeTokens
    from src.telegram_link import LINK_TTL

    return OneTimeTokens(db).issue("telegram", user_id=user.id,
                                   created_by=user.id, ttl=LINK_TTL)


async def test_start_with_a_token_links_the_chat(bot, db, users):
    alice = member(users, "alice@example.com")

    await bot.cmd_start(FakeUpdate(chat_id="77"), FakeContext(_link_token(db, alice)))

    assert users.get(alice.id).telegram_chat_id == "77"
    assert bot._notifier.chats == ["77"]
    assert "lié" in bot._notifier.texts[0]


async def test_start_with_an_expired_token_links_nothing(bot, db, users):
    from tests.telegram_fixtures import expire_token

    alice = member(users, "alice@example.com")
    token = _link_token(db, alice)
    expire_token(db, token)

    await bot.cmd_start(FakeUpdate(chat_id="77"), FakeContext(token))

    assert users.get(alice.id).telegram_chat_id is None
    assert "expiré" in bot._notifier.texts[0]


async def test_start_from_a_chat_linked_elsewhere_is_refused(bot, db, users):
    """Chat 42 is account no. 1's: a token of Alice's does not take it from it."""
    alice = member(users, "alice@example.com")

    await bot.cmd_start(FakeUpdate(chat_id="42"), FakeContext(_link_token(db, alice)))

    assert users.get(alice.id).telegram_chat_id is None
    assert users.get(OWNER_USER_ID).telegram_chat_id == "42"
    assert "autre compte" in bot._notifier.texts[0]


async def test_a_bare_start_from_a_stranger_gets_no_answer(bot):
    await bot.cmd_start(FakeUpdate(chat_id="999"), FakeContext())

    assert bot._notifier.texts == []


async def test_a_bare_start_from_a_linked_chat_says_hello(bot):
    await bot.cmd_start(FakeUpdate(), FakeContext())

    assert bot._notifier.chats == ["42"]


def test_the_start_command_is_wired(bot):
    from telegram.ext import CommandHandler

    app = bot.build_application_handler("123456:ABCDEF")
    command_names = {c for h in app.handlers[0] if isinstance(h, CommandHandler)
                 for c in h.commands}

    assert "start" in command_names








def _multi_bot(db, users, tmp_path, finance, scores):
    return JobBot(db=db, notifier=FakeNotifier(), llm=FakeLLM(), users=users,
                  letters_dir=str(tmp_path / "letters"), finance=finance,
                  search=SimpleNamespace(multi_user_scoring=True, top_size=15),
                  prefs_for=lambda user_id: prefs(), user_scores=scores)


def _personal_score(db, user_id, job_id, score):
    with db._conn() as conn:
        conn.execute(
            "INSERT INTO user_job_scores (user_id, job_id, prescore, score)"
            " VALUES (?, ?, ?, ?)", (user_id, job_id, score, score))


async def test_top_ranks_by_the_user_s_own_score(db, users, owner_user,
                                                 tmp_path, finance):
    bob = member(users, "bob@example.com", chat_id="77")
    job = make_job(score=40)
    db.save(job, filter_reason=None)
    scores = FakeScores(top={bob.id: [(job, {"score": 91})]})
    bot = _multi_bot(db, users, tmp_path, finance, scores)

    await bot.cmd_top(FakeUpdate(chat_id="77"), None)

    reply_text = "\n".join(bot._notifier.texts)
    assert "Score : 91/100" in reply_text
    assert "Score : 40/100" not in reply_text


async def test_top_stays_on_the_shared_score_on_the_historical_path(bot, db):
    db.save(make_job(url="https://a", score=90), filter_reason=None)

    await bot.cmd_top(FakeUpdate(), None)

    assert any("Score : 90/100" in t for t in bot._notifier.texts)


async def test_search_shows_the_user_s_own_score(db, users, owner_user,
                                                 tmp_path, finance):
    bob = member(users, "bob@example.com", chat_id="77")
    job = make_job(score=40)
    db.save(job, filter_reason=None)
    _personal_score(db, bob.id, job.id, 77)
    bot = _multi_bot(db, users, tmp_path, finance, FakeScores())

    await bot.cmd_search(FakeUpdate(chat_id="77"), FakeContext("Data"))

    reply_text = "\n".join(bot._notifier.texts)
    assert "<b>77/100</b>" in reply_text
    assert "<b>40/100</b>" not in reply_text


async def test_search_escapes_titles_companies_links_and_the_term(bot, db):
    """A title with "<" or "&" made Telegram refuse the whole message."""
    job = make_job(url='https://x.example/?a=1&b="2"',
                   title="Data <Engineer> & ML", company="R&D <Lab>")
    db.save(job, filter_reason=None)

    await bot.cmd_search(FakeUpdate(), FakeContext("Data"))

    reply = "\n".join(bot._notifier.texts)
    assert "Data &lt;Engineer&gt; &amp; ML @ R&amp;D &lt;Lab&gt;" in reply
    assert 'href="https://x.example/?a=1&amp;b=&quot;2&quot;"' in reply
    assert "<Engineer>" not in reply


async def test_search_escapes_the_term_it_echoes(bot):
    await bot.cmd_search(FakeUpdate(), FakeContext("<b>rien</b>"))

    assert any("&lt;b&gt;rien&lt;/b&gt;" in t for t in bot._notifier.texts)


async def test_tracking_shows_the_user_s_own_score(db, users, owner_user,
                                                tmp_path, finance):
    bob = member(users, "bob@example.com", chat_id="77")
    job = make_job(score=40)
    db.save(job, filter_reason=None)
    db.set_application_status(job.id, "sent", user_id=bob.id)
    _personal_score(db, bob.id, job.id, 83)
    bot = _multi_bot(db, users, tmp_path, finance, FakeScores())

    await bot.cmd_tracking(FakeUpdate(chat_id="77"), None)

    assert "<b>83</b>" in "\n".join(bot._notifier.texts)




async def test_recheck_on_the_multi_user_path_spares_account_rules_and_rescores(
        tuning_bot, db, monkeypatch):
    """The title rule is each account's: /recheck must not apply account
    no. 1's to everyone (2026-11-30)."""
    import dataclasses
    from src import personal_scoring

    tuning_bot._search = dataclasses.replace(
        tuning_bot._search, multi_user_scoring=True, esn=["nicholson"])
    kept = make_job(url="https://example.com/rpa", title="RPA Developer",
                    company="Nicholson SAS")
    db.save(kept, filter_reason=None)
    rescored = []
    monkeypatch.setattr(personal_scoring, "rescore_user",
                        lambda db_, user_id, finance: rescored.append(user_id) or 1)
    monkeypatch.setattr("src.bot.user_prefs.served",
                        lambda db_, users: list(users))

    await tuning_bot.cmd_recheck(FakeUpdate(chat_id="42"), None)

    assert db.get_filter_reason(kept.id) is None
    assert db.get_by_id(kept.id).esn is True
    assert rescored
    assert any("ESN" in text for text in tuning_bot._notifier.texts)
