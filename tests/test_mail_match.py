"""Matching — the only place in the chain where an error is silent.

Writing into the wrong row produces no error message and is only discovered by
rereading the tracking, long afterwards. That is why the model is kept out of
it: everything here is pure code, coverable.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.employers import tokens
from src.mail.match import Candidate, match_email

NOW = datetime(2026, 9, 19, 10, tzinfo=timezone.utc)


def _candidat(job_id="j1", company="Qonto", title="Data Engineer",
              status_at=None) -> Candidate:
    return Candidate(job_id=job_id, company=company, title=title,
                     status_at=status_at)


def test_two_agreeing_signals_make_a_high_confidence_match():
    """The company name and the job title, both present: we can write without
    asking."""
    matches = match_email(
        sender="recrutement@exemple.fr",
        subject="Votre candidature Data Engineer chez Qonto",
        body="Bonjour, nous avons bien recu votre dossier.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert [(m.job_id, m.confidence) for m in matches] == [("j1", "high")]


def test_the_sender_domain_counts_as_a_signal():
    matches = match_email(
        sender="Recrutement Qonto <jobs@qonto.com>",
        subject="Data Engineer — suite",
        body="Merci de votre interet.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert matches[0].confidence == "high"
    assert "domain" in matches[0].signals


def test_punctuation_in_the_domain_does_not_break_it():
    """"saint-gobain.com" must find "Saint-Gobain", whose joined words give
    "saintgobain"."""
    matches = match_email(
        sender="rh@saint-gobain.com", subject="Data Engineer — suite",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(company="Saint-Gobain")],
    )
    assert matches[0].confidence == "high"
    assert "domain" in matches[0].signals


def test_one_signal_alone_stays_low_confidence():
    matches = match_email(
        sender="contact@ailleurs.fr", subject="Qonto",
        body="Un message qui ne dit pas de quel poste il parle.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert matches[0].confidence == "low"


def test_accents_and_legal_forms_do_not_break_the_name():
    """"Societe Generale" in an email must find "Société Générale SA" in the
    database, and the other way round."""
    matches = match_email(
        sender="rh@exemple.fr",
        subject="Societe Generale — Data Engineer",
        body="Suite a votre candidature.",
        received_at=NOW,
        candidates=[_candidat(company="Société Générale SA")],
    )
    assert matches[0].confidence == "high"


def test_an_intermediary_publishing_under_its_own_name_stays_low():
    """Free-Work publishes under the intermediary's name: matching by company
    fails. Requiring two signals does not fix that hole, it makes it visible —
    this email becomes a proposal, not a mismatch."""
    matches = match_email(
        sender="no-reply@free-work.com",
        subject="Data Engineer — votre candidature",
        body="Notre client recherche un profil comme le votre.",
        received_at=NOW, candidates=[_candidat(company="Qonto")],
    )
    assert [m.confidence for m in matches] == ["low"]


def test_two_applications_at_the_same_employer_give_two_candidates():
    """Zero certain match: the pipeline will have to propose, never choose."""
    matches = match_email(
        sender="jobs@qonto.com", subject="Data Engineer chez Qonto",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(job_id="j1"), _candidat(job_id="j2")],
    )
    assert {m.job_id for m in matches} == {"j1", "j2"}


def test_a_mail_older_than_the_last_move_is_not_a_candidate():
    """It speaks of a state already passed: taking it would move the tracking
    backwards."""
    matches = match_email(
        sender="jobs@qonto.com", subject="Data Engineer chez Qonto",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(status_at=NOW + timedelta(days=1))],
    )
    assert matches == []


def test_an_unrelated_mail_matches_nothing():
    matches = match_email(
        sender="newsletter@presse.fr", subject="Votre revue du matin",
        body="Les titres du jour.", received_at=NOW,
        candidates=[_candidat()],
    )
    assert matches == []


def test_a_one_word_title_is_not_a_signal_on_its_own():
    """"Data" in an email proves nothing: a title that is too short cannot
    serve as a second signal."""
    matches = match_email(
        sender="contact@ailleurs.fr", subject="Data",
        body="Un mot, et rien d'autre.", received_at=NOW,
        candidates=[_candidat(title="Data")],
    )
    assert matches == []


def test_title_words_scattered_apart_are_not_a_title_signal():
    """"Data" here and "Engineer" thirty lines further down do not say that the
    email is about a Data Engineer position."""
    matches = match_email(
        sender="rh@ailleurs.fr", subject="Data chez Qonto",
        body="Nous cherchons aussi un Engineer pour une autre equipe.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert [m.confidence for m in matches] == ["low"]
    assert "title" not in matches[0].signals


@pytest.mark.parametrize("in_db, in_email", [
    ("Data Engineer (H/F)", "Data Engineer"),
    ("Senior Data Engineer (F/H)", "Senior Data Engineer"),
    ("Data Engineer - CDI - Paris", "Data Engineer"),
    ("Data Engineer H/F", "Data Engineer"),
])
def test_a_decorated_title_still_reaches_high(in_db, in_email):
    """The database stores titles as the sources publish them, with their
    gender mention and their contract suffixes.

    Requiring the full run of tokens would leave every France Travail
    application at `low` forever, silently: the email says "Data Engineer",
    never "Data Engineer H F".
    """
    matches = match_email(
        sender="rh@exemple.fr",
        subject=f"Votre candidature {in_email}",
        body="Nous revenons vers vous au sujet du poste chez Back Market.",
        received_at=NOW,
        candidates=[_candidat(company="Back Market", title=in_db)],
    )
    assert [m.confidence for m in matches] == ["high"]


def test_two_candidates_at_the_same_employer_never_reach_high():
    """A shorter title must not steal the match of a longer one.

    The email is about the senior position; "Data Engineer" is nevertheless
    contained in it word for word. Deciding is not this module's job: as soon
    as two applications at the same employer answer, all of them drop and the
    pipeline will ask.
    """
    matches = match_email(
        sender="jobs@back-market.com",
        subject="Senior Data Engineer chez Back Market",
        body="Bonjour.", received_at=NOW,
        candidates=[
            _candidat(job_id="j1", company="Back Market", title="Data Engineer"),
            _candidat(job_id="j2", company="Back Market",
                      title="Senior Data Engineer (H/F)"),
        ],
    )
    assert {m.job_id for m in matches} == {"j1", "j2"}
    assert {m.confidence for m in matches} == {"low"}


@pytest.mark.parametrize("employer, phrase", [
    ("Free", "Feel free to contact us about this role."),
    ("France Travail", "Bonne continuation dans votre recherche de travail."),
])
def test_a_one_token_name_in_lower_case_does_not_name_the_company(
        employer, phrase):
    """A single-token company name occurs as is in an ordinary sentence.

    It is not the number of tokens that separates the proper noun from the
    common word, it is the capital letter: "free" in the middle of a sentence
    names nobody.
    """
    matches = match_email(
        sender="rh@exemple.fr", subject="Data Engineer", body=phrase,
        received_at=NOW, candidates=[_candidat(company=employer)],
    )
    assert all("company" not in m.signals for m in matches)


def test_a_one_token_name_properly_capitalised_keeps_its_high():
    """72 of the 96 employers in `config.yml` fit in one token.

    Forbidding them `high` without a corroborating domain would condemn them to
    the perpetual question: ATSs write from greenhouse.io, never from the
    employer's domain.
    """
    matches = match_email(
        sender="no-reply@greenhouse.io", subject="Data Engineer",
        body="Votre candidature chez Qonto a retenu notre attention.",
        received_at=NOW, candidates=[_candidat(company="Qonto")],
    )
    assert "company" in matches[0].signals
    assert matches[0].confidence == "high"


def test_a_quoted_thread_is_not_the_mail():
    """A friend forwarding the thread does not move the application forward.

    The quoted body contains the original email word for word: reading it as
    the message would write into the tracking on the strength of a forward.
    """
    matches = match_email(
        sender="ami@exemple.fr", subject="Tu as vu ca ?",
        body="Le 3 septembre, Qonto a ecrit :\n"
             "> Votre candidature Data Engineer chez Qonto\n"
             "> a bien ete recue.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert matches == []


def test_a_quoted_line_without_its_attribution_is_still_quoted():
    """An inline reply quotes without always announcing what it quotes.

    The chevron is then the only mark: without it, the original email reads as
    if the sender had written it.
    """
    matches = match_email(
        sender="ami@exemple.fr", subject="Re: ta recherche",
        body="Oui, je confirme.\n"
             "> Votre candidature Data Engineer chez Qonto a bien ete recue.",
        received_at=NOW, candidates=[_candidat()],
    )
    assert matches == []


def test_a_personal_mailbox_domain_is_not_an_employer():
    """"orange.fr" is a personal mailbox, not Orange's recruiter.

    Orange's recruiters write from orange.com. Taking orange.fr as a
    corroboration would turn a friend's email into company evidence. What
    remains here comes from the subject, not the address.
    """
    matches = match_email(
        sender="un.ami@orange.fr", subject="Data Engineer chez Orange",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(company="Orange")],
    )
    assert "domain" not in matches[0].signals


def test_match_relies_on_the_shared_normalisation():
    """`match.py` tokenises names and titles with `employers.tokens`.

    This test pins what it really depends on. Adding "engineering" to the
    `employers` noise list — as `src/esn.py` already did — would drop the title
    signal without any other test flinching.
    """
    assert tokens("Société Générale") == ["societe", "generale"]
    assert tokens("Back-Market") == ["back", "market"]
    for word in ("data", "engineer", "engineering", "senior", "developpeur"):
        assert tokens(word) == [word], f"« {word} » est devenu du bruit"


def test_a_naive_status_at_is_read_as_utc():
    """Same hourly task as `build_query`, same assumption about the time zone.

    Raising here would stop a cycle that runs alone, whereas `query.py` already
    treats a naive datetime as UTC.
    """
    naive = (NOW + timedelta(days=1)).replace(tzinfo=None)
    matches = match_email(
        sender="jobs@qonto.com", subject="Data Engineer chez Qonto",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(status_at=naive)],
    )
    assert matches == []


def test_a_slash_inside_a_real_title_is_not_decoration():
    """The `/` names the position as much as it dresses it: "Data Science/ML
    Engineer" does not reduce to "Data Science".

    Cutting would make the title so vague it would just as well designate the
    neighbouring application — and both would drop, for lack of a way to tell
    them apart. Dropping one-letter tokens already neutralises "H/F".
    """
    matches = match_email(
        sender="rh@exemple.fr",
        subject="Votre candidature Data Science/ML Engineer chez Back Market",
        body="Bonjour.", received_at=NOW,
        candidates=[
            _candidat(job_id="j1", company="Back Market",
                      title="Data Science/ML Engineer"),
            _candidat(job_id="j2", company="Back Market",
                      title="Data Science/Analytics Engineer"),
        ],
    )
    par_id = {m.job_id: m for m in matches}
    assert "title" in par_id["j1"].signals
    assert "title" not in par_id["j2"].signals
    assert par_id["j1"].confidence == "high"


@pytest.mark.parametrize("in_db, in_email", [
    ("Ingénieur R&D Data", "Ingénieur R&D Data"),
    ("Data R Engineer", "Data R Engineer"),
    ("Développeur C Embarqué", "Développeur C Embarqué"),
    ("Engineer, Data Platform", "Engineer, Data Platform"),
    ("(H/F) Data Engineer", "Data Engineer"),
])
def test_a_title_quoted_word_for_word_always_matches(in_db, in_email):
    """Dropping one-letter tokens from the title without dropping them from the
    body breaks the comparison as soon as the lost token sits in the middle.

    "Ingenieur R&D Data" quoted word for word was no longer found: the title
    was ['ingenieur','data'], the body ['ingenieur','r','d','data']. Two
    passes, the exact one and the normalised one, and it is enough that one
    succeeds.
    """
    matches = match_email(
        sender="rh@exemple.fr",
        subject=f"Votre candidature {in_email}",
        body="Nous revenons vers vous au sujet du poste chez Back Market.",
        received_at=NOW,
        candidates=[_candidat(company="Back Market", title=in_db)],
    )
    assert "title" in matches[0].signals
    assert [m.confidence for m in matches] == ["high"]


def test_an_unrelated_second_application_does_not_demote_the_first():
    """Two applications at the same employer is the normal state of a search,
    not the corner case — and the Gmail query selects precisely by company
    name, so the neighbour always shows up.

    A neighbour that only has the `company` signal is noise, not an ambiguity:
    it must not cost its `high` to the row the email names unequivocally.
    """
    matches = match_email(
        sender="rh@exemple.fr",
        subject="Votre candidature Data Engineer chez Back Market",
        body="Bonjour.", received_at=NOW,
        candidates=[
            _candidat(job_id="j1", company="Back Market", title="Data Engineer"),
            _candidat(job_id="j2", company="Back Market", title="Office Manager"),
        ],
    )
    par_id = {m.job_id: m for m in matches}
    assert par_id["j1"].confidence == "high"
    assert "title" not in par_id["j2"].signals


@pytest.mark.parametrize("copied", [
    # Gmail: the separator line names the forward.
    "---------- Forwarded message ---------\n"
    "Votre candidature Data Engineer chez Qonto a bien ete recue.",
    # Outlook: a plain rule of underscores.
    "________________________________\n"
    "Votre candidature Data Engineer chez Qonto a bien ete recue.",
    # The copied header, when no rule announces it.
    "De : Qonto <jobs@qonto.com>\n"
    "Objet : Votre candidature Data Engineer chez Qonto",
])
def test_a_forward_without_chevrons_is_not_the_mail(copied):
    """Gmail and Outlook copy the original without prefixing it with chevrons.

    Each form alone stops the reading in its case: the rule, the forward
    mention, or the copied header.
    """
    matches = match_email(
        sender="ami@exemple.fr", subject="Tu as vu ?",
        body=f"Regarde ce que j'ai recu.\n{copied}\n",
        received_at=NOW, candidates=[_candidat()],
    )
    assert matches == []


@pytest.mark.parametrize("name, domain", [
    ("Groupe Adeo", "groupe-adeo.com"),
    ("Le Bon Coin", "leboncoin.fr"),
])
def test_the_domain_is_compared_to_both_forms_of_the_name(name, domain):
    """`tokens` removes "groupe", "le", "france"; a domain keeps them joined.

    "Groupe Adeo" reduces to ['adeo'] when groupe-adeo.com gives "groupeadeo":
    without comparing both forms, the domain never corroborates those names.
    """
    matches = match_email(
        sender=f"recrutement@{domain}", subject="Data Engineer — suite",
        body="Bonjour.", received_at=NOW,
        candidates=[_candidat(company=name)],
    )
    assert "domain" in matches[0].signals
    assert matches[0].confidence == "high"


def test_a_title_made_mostly_of_initials_needs_the_exact_pass():
    """"R&D Data" keeps only one token once the initials are dropped.

    The normalised pass can no longer say anything about it — a single token is
    not a signal — and it is the exact pass, on the whole title, that finds the
    word-for-word quote.
    """
    matches = match_email(
        sender="rh@exemple.fr", subject="Votre candidature R&D Data",
        body="Nous revenons vers vous au sujet du poste chez Back Market.",
        received_at=NOW,
        candidates=[_candidat(company="Back Market", title="R&D Data")],
    )
    assert "title" in matches[0].signals


def test_the_body_loses_its_initials_too_or_the_comparison_breaks():
    """"Développeur C Embarqué (H/F)" in the database, "Développeur C Embarqué"
    in the email.

    The decorated title loses its gender mention *and* its "C"; if the body
    keeps its own, the two remaining tokens are no longer consecutive there and
    the match falls. Initials go on both sides, or on neither.
    """
    matches = match_email(
        sender="rh@exemple.fr",
        subject="Votre candidature Développeur C Embarqué",
        body="Nous revenons vers vous au sujet du poste chez Back Market.",
        received_at=NOW,
        candidates=[_candidat(company="Back Market",
                              title="Développeur C Embarqué (H/F)")],
    )
    assert "title" in matches[0].signals
