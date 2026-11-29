"""The two calls of three-stage scoring: annotation and refinement."""
import json

import pytest

from src.llm import LLMClient, Usage
from tests.conftest import make_job


class _Completions:
    """The OpenAI surface OpenRouter exposes, usage included."""

    def __init__(self, replies, usage=(1000, 200)):
        self._replies = list(replies)
        self._usage = usage
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self._replies.pop(0)
        prompt, completion = self._usage

        class Message:
            content = reply

        class Choice:
            message = Message()

        class Tokens:
            prompt_tokens = prompt
            completion_tokens = completion

        class Response:
            choices = [Choice()]
            usage = Tokens()

        return Response()


class FakeOpenRouter:
    def __init__(self, replies, usage=(1000, 200)):
        self.chat = type("Chat", (), {"completions": _Completions(replies, usage)})()

    @property
    def calls(self):
        return self.chat.completions.calls


def _client(fake, prices=None):
    return LLMClient(fake, "qwen/test", "kimi/test", "PROFIL",
                     prices=prices or {"input": 0.1, "output": 0.5})


async def test_complete_usage_reads_the_tokens_and_prices_them():
    client = _client(FakeOpenRouter(["ok"], usage=(2_000_000, 1_000_000)))

    text, usage = await client._complete_usage("qwen/test", "s", "u", 10)

    assert text == "ok"
    assert usage.input_tokens == 2_000_000
    assert usage.output_tokens == 1_000_000
    assert usage.cost_eur == pytest.approx(2 * 0.1 + 1 * 0.5)


async def test_a_response_without_usage_costs_nothing_rather_than_crashing():
    """Existing tests and some providers do not return `usage`."""
    class Bare:
        async def create(self, **kwargs):
            class Message:
                content = "ok"

            class Choice:
                message = Message()

            class Response:
                choices = [Choice()]

            return Response()

    fake = type("Fake", (), {})()
    fake.chat = type("Chat", (), {"completions": Bare()})()

    text, usage = await _client(fake)._complete_usage("m", "s", "u", 10)

    assert text == "ok"
    assert usage == Usage(0, 0, 0.0)


def test_usages_add_up():
    assert Usage(10, 2, 0.5) + Usage(5, 1, 0.25) == Usage(15, 3, 0.75)


from src.llm import (ROLE_FAMILIES, SECTORS, Annotation, normalize_technology,
                     tech_key)
from src.prompts import ANNOTATION_SYSTEM


def test_the_annotation_prompt_never_mentions_a_candidate():
    """It is the condition for sharing: an annotation written for one account would
    bias everyone else's pre-score."""
    low = ANNOTATION_SYSTEM.lower()
    for word in ("candidat", "profil", "maitrise", "il veut"):
        assert word not in low, word


def test_the_annotation_prompt_names_every_closed_value():
    for value in ROLE_FAMILIES + SECTORS:
        assert f'"{value}"' in ANNOTATION_SYSTEM, value
    for the_key in ("sectors", "technologies", "role_family", "years_required",
                 "onsite_days_per_week", "salary_min_eur", "salary_confidence",
                 "language_required", "summary", "risks"):
        assert f'"{the_key}"' in ANNOTATION_SYSTEM, the_key


def test_the_annotation_prompt_is_never_formatted():
    """Its braces are the JSON example's, like MAIL_SYSTEM."""
    assert "{{" not in ANNOTATION_SYSTEM


@pytest.mark.parametrize("raw, expected", [
    ("apache airflow", "Airflow"),
    ("PySpark", "Spark"),
    ("k8s", "Kubernetes"),
    ("Google Cloud", "GCP"),
    ("postgres", "PostgreSQL"),
    ("  dbt core ", "dbt"),
    ("Rust", "Rust"),
])
def test_technologies_are_normalised(raw, expected):
    assert normalize_technology(raw) == expected


def test_tech_key_folds_case_and_aliases():
    assert tech_key("Apache Airflow") == tech_key("airflow") == "airflow"


def _annotation_payload(**overrides):
    data = {
        "summary": "Pipelines dbt pour une plateforme de streaming musical.",
        "risks": ["astreintes"],
        "language_required": "FR",
        "role_family": "data_eng",
        "years_required": 4,
        "onsite_days_per_week": 2,
        "salary_min_eur": 50000,
        "salary_max_eur": 60000,
        "salary_confidence": "Medium",
        "sectors": ["Musique", "jeu vidéo", "bowling"],
        "technologies": ["python", "apache airflow", "Airflow", "dbt",
                         "une phrase beaucoup trop longue pour etre un outil"],
    }
    data.update(overrides)
    return json.dumps(data)


async def test_annotate_job_parses_and_normalises():
    fake = FakeOpenRouter([_annotation_payload()])
    annotation, usage = await _client(fake).annotate_job(make_job())

    assert isinstance(annotation, Annotation)
    assert annotation.role_family == "data_eng"
    assert annotation.years_required == 4
    assert annotation.onsite_days_per_week == 2
    assert annotation.salary_min_eur == 50000
    assert annotation.salary_confidence == "medium"
    assert annotation.language_required == "fr"
    # Off vocabulary: "bowling" disappears; "jeu vidéo" is folded.
    assert annotation.sectors == ["musique", "jeu_video"]
    # Doublons fusionnes, phrase ecartee, noms canoniques.
    assert annotation.technologies == ["Python", "Airflow", "dbt"]
    assert usage.input_tokens == 1000


async def test_annotate_job_uses_the_neutral_prompt_and_the_scoring_model():
    fake = FakeOpenRouter([_annotation_payload()])
    await _client(fake).annotate_job(make_job())

    call = fake.calls[0]
    assert call["model"] == "qwen/test"
    assert call["messages"][0]["content"] == ANNOTATION_SYSTEM
    # The profile travels nowhere in the annotation.
    assert "PROFIL" not in json.dumps(call["messages"])


async def test_football_implies_sport():
    fake = FakeOpenRouter([_annotation_payload(sectors=["football"])])
    annotation, _ = await _client(fake).annotate_job(make_job())

    assert annotation.sectors == ["football", "sport"]


async def test_annotate_job_retries_once_and_sums_the_usage():
    fake = FakeOpenRouter(["pas du json", _annotation_payload()])
    annotation, usage = await _client(fake).annotate_job(make_job())

    assert annotation is not None
    assert len(fake.calls) == 2
    # The first call was paid for even though it gave nothing.
    assert usage.input_tokens == 2000


async def test_annotate_job_gives_up_after_two_failures():
    fake = FakeOpenRouter(["non", "toujours pas"])
    annotation, usage = await _client(fake).annotate_job(make_job())

    assert annotation is None
    assert usage.input_tokens == 2000


from src.llm import Refinement
from src.models import FeedbackExample, Verdict
from src.prompts import REFINE_SYSTEM


def test_the_refine_prompt_formats_and_asks_for_the_six_keys():
    prompt_text = REFINE_SYSTEM.format(profile="P", likes="[]", dislikes="[]",
                                 output_language="French")
    for the_key in ("growth", "stack", "passion", "seniority_fit",
                 "missing_skills", "risks"):
        assert f'"{the_key}"' in prompt_text, the_key


def test_the_refine_prompt_keeps_the_prestige_guard():
    """The clause that gave growth 95 to an SRE at Anthropic must not come back
    through the refinement door."""
    assert "only worth growth" in REFINE_SYSTEM


def _refine_payload(**overrides):
    data = {"growth": 120, "stack": 70, "passion": 0,
            "seniority_fit": "sideways", "missing_skills": ["Airflow"],
            "risks": ["5 ans de Scala"]}
    data.update(overrides)
    return json.dumps(data)


async def test_refine_job_parses_and_clamps():
    fake = FakeOpenRouter([_refine_payload()])
    job = make_job()
    job.role_family, job.technologies, job.sectors = "data_eng", ["dbt"], ["musique"]

    result, usage = await _client(fake).refine_job(
        job, profile_text="Data engineer dbt", liked=[], disliked=[])

    assert isinstance(result, Refinement)
    assert result.growth == 100
    assert result.stack == 70
    # An off-vocabulary value falls back to "match", which costs nothing.
    assert result.seniority_fit == "match"
    assert result.missing_skills == ["Airflow"]
    assert result.risks == ["5 ans de Scala"]
    assert usage.output_tokens == 200


async def test_refine_job_carries_the_profile_the_feedback_and_the_facts():
    fake = FakeOpenRouter([_refine_payload()])
    job = make_job(title="Analytics Engineer")
    job.role_family, job.technologies, job.sectors = "data_eng", ["dbt"], ["musique"]
    liked_one = make_job(url="https://example.com/aimee", title="Offre aimee")
    example = FeedbackExample(liked_one, Verdict(5, "up", [], "top"))

    await _client(fake).refine_job(
        job, profile_text="PROFIL LIBRE DE B", liked=[example], disliked=[])

    system = fake.calls[0]["messages"][0]["content"]
    message = fake.calls[0]["messages"][1]["content"]
    assert "PROFIL LIBRE DE B" in system
    assert "Offre aimee" in system
    # The constructor's profile (the owner's) does not leak.
    assert "PROFIL\n" not in system.replace("PROFIL LIBRE DE B", "")
    assert "data_eng" in message and "dbt" in message and "musique" in message


async def test_refine_job_gives_up_after_two_failures():
    fake = FakeOpenRouter(["non", "non plus"])
    result, usage = await _client(fake).refine_job(
        make_job(), profile_text="P", liked=[], disliked=[])

    assert result is None
    assert usage.input_tokens == 2000
