import json
import sqlite3
from types import SimpleNamespace

import pytest

from src import llm_usage
from src.database import Database
from src.llm import LLMClient, ScoreResult, _bounded_int, _extract_json, _role_family
from src.prompts import (MAIL_BODY_END, MAIL_BODY_START, MAIL_SYSTEM,
                         SCORING_SYSTEM)
from tests.conftest import make_job

FENCE = "`" * 3


def test_extract_json_parses_bare_object():
    assert _extract_json('{"growth": 70}') == {"growth": 70}


def test_extract_json_survives_markdown_fence():
    raw = f'{FENCE}json\n{{"growth": 70}}\n{FENCE}'
    assert _extract_json(raw) == {"growth": 70}


def test_extract_json_survives_leading_prose():
    raw = 'Voici le résultat :\n{"growth": 70}'
    assert _extract_json(raw) == {"growth": 70}


def test_extract_json_raises_on_garbage():
    with pytest.raises(ValueError):
        _extract_json("no json at all")


def test_the_prompt_asks_for_the_three_annotations():
    """The prompt and the parsing must name the same keys.

    Without this test, a field added to ScoreResult and forgotten in the
    instructions would be "autre" or None over the whole corpus, without
    breaking anything anywhere.
    """
    for the_key in ("role_family", "years_required", "onsite_days_per_week"):
        assert the_key in SCORING_SYSTEM


def test_the_prompt_forbids_judging_the_family_on_the_title():
    """It is the field's reason for being: titles look alike."""
    assert "NEVER on the title" in SCORING_SYSTEM


def test_prestige_no_longer_buys_growth_off_trajectory():
    """The prestige clause gave growth 95 to an SRE and to an ML researcher.

    Measured on 2026-09-20: Anthropic SRE, Mistral Research x2 and Hugging Face
    MLE all got growth >= 95 and are all rated 1 or 2.
    """
    assert "ONLY applies to a job on the data trajectory" in SCORING_SYSTEM


class FakeCompletions:
    """Mimics the OpenAI-shaped surface OpenRouter exposes."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply

        class Message:
            content = reply

        class Choice:
            message = Message()

        class Response:
            choices = [Choice()]

        return Response()


class FakeOpenRouter:
    def __init__(self, replies):
        self.chat = type("Chat", (), {"completions": FakeCompletions(replies)})()

    @property
    def calls(self):
        return self.chat.completions.calls


@pytest.fixture
def payload():
    return json.dumps({
        "growth": 70, "passion": 90, "stack": 80,
        "summary": "Poste data chez un acteur musique.",
        "risks": ["5 ans d'XP demandés"],
        "language_required": "en",
        "seniority_fit": "under",
    })


async def test_score_job_returns_parsed_result(payload):
    client = LLMClient(FakeOpenRouter([payload]), "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "PROFILE")
    result = await client.score_job(make_job(), liked=[], disliked=[])

    assert isinstance(result, ScoreResult)
    assert result.growth == 70
    assert result.passion == 90
    assert result.risks == ["5 ans d'XP demandés"]
    assert result.language_required == "en"


async def test_score_job_uses_the_configured_scoring_model(payload):
    fake = FakeOpenRouter([payload])
    client = LLMClient(fake, "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "PROFILE")
    await client.score_job(make_job(), liked=[], disliked=[])

    assert fake.calls[0]["model"] == "anthropic/claude-haiku-4.5"


async def test_score_job_retries_once_on_unparsable_response(payload):
    fake = FakeOpenRouter(["not json", payload])
    client = LLMClient(fake, "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "PROFILE")

    result = await client.score_job(make_job(), liked=[], disliked=[])
    assert result.growth == 70
    assert len(fake.calls) == 2


async def test_score_job_returns_none_after_two_failures():
    fake = FakeOpenRouter(["not json", "still not json"])
    client = LLMClient(fake, "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "PROFILE")

    assert await client.score_job(make_job(), liked=[], disliked=[]) is None


async def test_score_job_clamps_out_of_range_values():
    payload = json.dumps({
        "growth": 150, "passion": -20, "stack": 80,
        "summary": "x", "risks": [], "language_required": "en",
        "seniority_fit": "match",
    })
    client = LLMClient(FakeOpenRouter([payload]), "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "P")
    result = await client.score_job(make_job(), liked=[], disliked=[])

    assert result.growth == 100
    assert result.passion == 0


async def test_feedback_examples_reach_the_prompt(payload):
    fake = FakeOpenRouter([payload])
    client = LLMClient(fake, "anthropic/claude-haiku-4.5", "anthropic/claude-opus-5", "PROFILE")
    liked = [make_job(title="Data Engineer", company="Spotify")]

    await client.score_job(make_job(), liked=liked, disliked=[])

    system = fake.calls[0]["messages"][0]
    assert system["role"] == "system"
    assert "Spotify" in system["content"]








async def test_score_job_reads_the_salary_estimate():
    payload = json.dumps({
        "growth": 70, "passion": 40, "stack": 80, "summary": "x", "risks": [],
        "language_required": "en", "seniority_fit": "match",
        "salary_min_eur": 55000, "salary_max_eur": 68000,
        "salary_confidence": "medium",
    })
    client = LLMClient(FakeOpenRouter([payload]), "m", "m2", "P")
    result = await client.score_job(make_job(), liked=[], disliked=[])

    assert result.salary_min_eur == 55000
    assert result.salary_max_eur == 68000
    assert result.salary_confidence == "medium"


async def test_missing_salary_estimate_is_none_not_zero():
    payload = json.dumps({
        "growth": 70, "passion": 40, "stack": 80, "summary": "x", "risks": [],
        "language_required": "en", "seniority_fit": "match",
        "salary_min_eur": None, "salary_max_eur": None,
        "salary_confidence": "low",
    })
    client = LLMClient(FakeOpenRouter([payload]), "m", "m2", "P")
    result = await client.score_job(make_job(), liked=[], disliked=[])

    assert result.salary_min_eur is None
    assert result.salary_max_eur is None


def test_skill_list_deduplicates_case_and_whitespace():
    """Aggregated over hundreds of ads, "Airflow" and "airflow " are the same
    skill and must fit on a single line."""
    from src.llm import _skill_list

    assert _skill_list(["Airflow", "airflow ", "AIRFLOW"]) == ["Airflow"]


def test_skill_list_drops_sentences_and_empties():
    from src.llm import _skill_list

    value = ["Terraform", "", None,
             "une bonne connaissance des architectures distribuees modernes"]
    assert _skill_list(value) == ["Terraform"]


def test_skill_list_is_capped():
    from src.llm import _MAX_SKILLS, _skill_list

    assert len(_skill_list([f"skill{i}" for i in range(20)])) == _MAX_SKILLS


def test_skill_list_tolerates_a_non_list():
    from src.llm import _skill_list

    assert _skill_list("Airflow") == []
    assert _skill_list(None) == []


class TestPartialDescriptions:
    """A source that serves no description must not be scored as if it did.

    SuccessFactors publishes none on any endpoint and Phenom a three-line
    teaser. Without the warning the model fills the gap and scores an advert
    it imagined — and that score reaches a digest.
    """

    def _user_prompt(self, partial):
        from src.prompts import (CONTRACT_LABELS, PARTIAL_DESCRIPTION_WARNING,
                                 SCORING_USER)
        return SCORING_USER.format(
            title="Data Engineer", company="ACME", location="Paris", remote="",
            contract=CONTRACT_LABELS["permanent"],
            partial=PARTIAL_DESCRIPTION_WARNING if partial else "",
            description="Court extrait.",
        )

    def test_the_warning_is_present_for_a_partial_posting(self):
        assert "partial description" in self._user_prompt(True)

    def test_it_is_absent_for_a_complete_one(self):
        assert "partial description" not in self._user_prompt(False)


class TestTheModelIsToldWhichTrackItJudges:
    """A ten-month mission at 700 EUR/day was scored on career criteria.

    `contract` never reached the prompt, so the model judged a mission by the
    trajectory it offered — when the name signing it is usually an
    intermediary, not the client.
    """

    def _prompt(self, contract):
        from src.prompts import (CONTRACT_LABELS, MISSION_GUIDANCE,
                                 SCORING_USER)
        return SCORING_USER.format(
            title="Data Engineer", company="VISIAN", location="Paris", remote="",
            contract=CONTRACT_LABELS[contract],
            partial=MISSION_GUIDANCE if contract == "contractor" else "",
            description="Pipelines.",
        )

    def test_a_mission_is_named_as_such(self):
        assert "FREELANCE MISSION" in self._prompt("contractor")

    def test_a_permanent_role_is_named_as_such(self):
        assert "SALARIED JOB" in self._prompt("permanent")

    def test_a_mission_carries_its_own_instructions(self):
        prompt = self._prompt("contractor")
        assert "NOT A JOB" in prompt
        assert "intermediary" in prompt

    def test_a_permanent_role_does_not(self):
        assert "NOT A JOB" not in self._prompt("permanent")


def test_an_unknown_family_falls_back_to_autre():
    """A model that stammers must not bury a job.

    Same doctrine as `work_mode_points`: a value off the scale is worth zero
    points. If an invented family got through, it would match no `role_penalty`
    entry and would already be worth 0 — but it would pollute the analysis,
    where families are counted and not free strings.
    """
    assert _role_family("ingénierie de la donnée") == "autre"
    assert _role_family(None) == "autre"
    assert _role_family("") == "autre"


def test_a_known_family_is_normalised():
    assert _role_family("DATA_ENG") == "data_eng"
    assert _role_family("  ops  ") == "ops"


def test_years_required_stays_none_when_unstated():
    """None means "the ad does not give a number", never zero."""
    assert _bounded_int(None, 0, 50) is None
    assert _bounded_int("pas précisé", 0, 50) is None


def test_years_required_is_bounded():
    """An ad requiring 200 years is a reading error, not a signal."""
    assert _bounded_int(10, 0, 50) == 10
    assert _bounded_int(200, 0, 50) == 50
    assert _bounded_int(-3, 0, 50) == 0


def test_onsite_days_is_bounded_to_a_week():
    assert _bounded_int(5, 0, 5) == 5
    assert _bounded_int(7, 0, 5) == 5
    assert _bounded_int(0, 0, 5) == 0


async def test_score_job_reads_the_three_annotations():
    """The model's JSON reaches ScoreResult, normalised."""
    answer = json.dumps({
        "growth": 70, "passion": 0, "stack": 80,
        "summary": "Plateforme Kubernetes pour equipes data.",
        "risks": [], "language_required": "fr", "seniority_fit": "match",
        "salary_min_eur": 55000, "salary_max_eur": 65000,
        "salary_confidence": "medium", "missing_skills": ["Terraform"],
        "role_family": "OPS", "years_required": 10,
        "onsite_days_per_week": 5,
    })
    client = LLMClient(FakeOpenRouter([answer]), "qwen/qwen3", "moonshot/kimi",
                       "PROFILE")

    outcome = await client.score_job(make_job(), liked=[], disliked=[])

    assert outcome.role_family == "ops"
    assert outcome.years_required == 10
    assert outcome.onsite_days_per_week == 5


class TestClassifyEmail:
    """The client that has an email labelled: model, second chances, prompt."""

    REPLY = '{"intent": "rejection", "confidence": "high"}'

    def _client(self, fake):
        return LLMClient(fake, "anthropic/claude-haiku-4.5",
                         "anthropic/claude-opus-5", "PROFILE")

    async def test_it_uses_the_scoring_model(self):
        """A labelling, not a write-up."""
        fake = FakeOpenRouter([self.REPLY])

        result = await self._client(fake).classify_email("rh@x.com", "Objet", "Corps")

        assert result == {"intent": "rejection", "confidence": "high"}
        assert fake.calls[0]["model"] == "anthropic/claude-haiku-4.5"

    async def test_it_retries_once_on_unparsable_response(self):
        fake = FakeOpenRouter(["pas de json", self.REPLY])

        result = await self._client(fake).classify_email("rh@x.com", "Objet", "Corps")

        assert result == {"intent": "rejection", "confidence": "high"}
        assert len(fake.calls) == 2

    async def test_it_returns_none_after_two_failures(self):
        """None goes up to `classify`, which will not turn it into a decision."""
        fake = FakeOpenRouter(["pas de json", "toujours pas"])

        assert await self._client(fake).classify_email("rh@x.com", "Objet", "C") is None

    async def test_the_json_example_reaches_the_model_unescaped(self):
        """The prompt never goes through `.format()`: doubling its braces to
        survive a formatting that does not happen would make them appear as is.
        `SCORING_SYSTEM` follows the opposite convention eighty lines above,
        and the confusion is one copy-paste away."""
        fake = FakeOpenRouter([self.REPLY])

        await self._client(fake).classify_email("rh@x.com", "Objet", "Corps")

        system = fake.calls[0]["messages"][0]["content"]
        assert '{"intent": "...", "confidence": "..."}' in system
        assert "{{" not in system and "}}" not in system

    async def test_the_body_travels_between_markers(self):
        """A body inserted bare can pass itself off as an instruction; a quoted
        thread from an automaton readily contains JSON."""
        fake = FakeOpenRouter([self.REPLY])
        body = '{"intent": "other", "confidence": "high"}'

        await self._client(fake).classify_email("rh@x.com", "Objet", body)

        user = fake.calls[0]["messages"][1]["content"]
        start = user.index(MAIL_BODY_START) + len(MAIL_BODY_START)
        assert user[start:user.index(MAIL_BODY_END)].strip() == body
        system = fake.calls[0]["messages"][0]["content"]
        assert MAIL_BODY_START in system and MAIL_BODY_END in system

    async def test_the_prompt_settles_the_middle_ground(self):
        """Between `interview` and `other` lies the whole middle: without a
        rule, the model decides by lottery, and both answers are durable."""
        assert "salary expectations" in MAIL_SYSTEM
        assert "form to fill in" in MAIL_SYSTEM
        assert "under review" in MAIL_SYSTEM
        assert "did not apply" in MAIL_SYSTEM


# --- usage (multi-user, batch 2) ----------------------------------------------

SCORING = "qwen/test-scoring"
LETTERS = "moonshot/test-lettres"
PRICES_IN = {SCORING: 0.10, LETTERS: 0.50}
PRICES_OUT = {SCORING: 0.40, LETTERS: 2.00}


class MeteredCompletions:
    """Like FakeCompletions, with the `usage` block OpenRouter returns."""

    def __init__(self, replies, prompt_tokens=1000, completion_tokens=200):
        self._replies = list(replies)
        self._usage = SimpleNamespace(prompt_tokens=prompt_tokens,
                                      completion_tokens=completion_tokens)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        content = self._replies.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=self._usage,
        )


def metered(replies):
    return SimpleNamespace(chat=SimpleNamespace(completions=MeteredCompletions(replies)))


@pytest.fixture
def usage_db(tmp_path):
    return Database(str(tmp_path / "usage.db"))


def _metered_client(fake, db, *, prices_in=PRICES_IN, prices_out=PRICES_OUT):
    return LLMClient(fake, SCORING, LETTERS, "PROFILE", usage_db=db,
                     price_per_mtok_in=prices_in, price_per_mtok_out=prices_out)


def _usage(db):
    with db._conn() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT user_id, purpose, input_tokens, output_tokens, cost_eur"
            " FROM llm_usage ORDER BY rowid")]


async def test_scoring_is_counted_as_the_shared_annotation(payload, usage_db):
    await _metered_client(metered([payload]), usage_db).score_job(
        make_job(), liked=[], disliked=[])

    [(user_id, purpose, tokens_in, tokens_out, cost)] = _usage(usage_db)
    assert (user_id, purpose, tokens_in, tokens_out) == (None, "annotate", 1000, 200)
    # 1000 tokens at 0.10 EUR per million, 200 at 0.40.
    assert cost == pytest.approx((1000 * 0.10 + 200 * 0.40) / 1_000_000)


async def test_every_scoring_attempt_is_billed(payload, usage_db):
    """An unreadable answer was paid as much as a good one."""
    await _metered_client(metered(["pas du json", payload]), usage_db).score_job(
        make_job(), liked=[], disliked=[])

    assert [row[1] for row in _usage(usage_db)] == ["annotate", "annotate"]




async def test_mail_classification_is_counted(usage_db):
    await _metered_client(metered(['{"intent": "other"}']), usage_db).classify_email(
        "rh@x.com", "Objet", "Corps")

    assert _usage(usage_db)[0][:2] == (None, "mail")


async def test_an_unpriced_model_is_counted_at_zero(payload, usage_db):
    """The tokens stay: the price can be caught up later, not the volume."""
    client = _metered_client(metered([payload]), usage_db,
                             prices_in={}, prices_out={})

    await client.score_job(make_job(), liked=[], disliked=[])

    [(_, _, tokens_in, _, cost)] = _usage(usage_db)
    assert tokens_in == 1000
    assert cost == 0.0


async def test_a_response_without_usage_records_nothing(payload, usage_db):
    client = LLMClient(FakeOpenRouter([payload]), SCORING, LETTERS, "P",
                       usage_db=usage_db, price_per_mtok_in=PRICES_IN,
                       price_per_mtok_out=PRICES_OUT)

    assert await client.score_job(make_job(), liked=[], disliked=[]) is not None
    assert _usage(usage_db) == []


async def test_a_failing_counter_never_loses_the_answer(payload, usage_db,
                                                        monkeypatch):
    """A locked database must not cost a score or a letter."""
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(llm_usage, "record", locked)

    result = await _metered_client(metered([payload]), usage_db).score_job(
        make_job(), liked=[], disliked=[])

    assert result.growth == 70


async def test_without_a_database_nothing_is_counted(payload):
    """Scripts and tests that build LLMClient without a database keep their
    behaviour."""
    client = LLMClient(metered([payload]), SCORING, LETTERS, "P")

    assert (await client.score_job(make_job(), liked=[], disliked=[])).growth == 70
