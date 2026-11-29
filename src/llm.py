import json
import logging
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field

from src import llm_usage, taxonomy
from src.models import FeedbackExample, Job
from src.prompts import (
    ANNOTATION_SYSTEM,
    CONTRACT_LABELS,
    MAIL_SYSTEM,
    MAIL_USER,
    MISSION_GUIDANCE,
    PARTIAL_DESCRIPTION_WARNING,
    REFINE_SYSTEM,
    REFINE_USER,
    DEFAULT_PASSION_AXIS,
    SCORING_SYSTEM,
    SCORING_USER,
    output_language,
)

logger = logging.getLogger(__name__)

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class ScoreResult:
    growth: int
    passion: int
    stack: int
    summary: str
    language_required: str
    seniority_fit: str
    risks: list[str] = field(default_factory=list)
    # `summary` and `risks` are French; these are their English versions.
    summary_en: str = ""
    risks_en: list[str] = field(default_factory=list)
    # The model's estimate, filled in only when the ad publishes no salary.
    # It must stay traceable as such all the way to the alert.
    salary_min_eur: int | None = None
    salary_max_eur: int | None = None
    salary_confidence: str | None = None
    # Skills required by the offer and missing from the profile.
    missing_skills: list[str] = field(default_factory=list)
    # The job's family, judged on the stack and the expectations. Default
    # "autre" rather than None: the field is always filled in, and "autre"
    # costs no points.
    role_family: str = "autre"
    # Years required and days on site, None when the ad is silent.
    years_required: int | None = None
    onsite_days_per_week: int | None = None


@dataclass(frozen=True)
class Usage:
    """What a call consumed, and what it cost in euros.

    Returned next to the result rather than kept in the client: a client
    shared between the cycle and the bot would not know which user to charge
    its last call to, and charging is what makes the budget.
    """
    input_tokens: int = 0
    output_tokens: int = 0
    cost_eur: float = 0.0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.input_tokens + other.input_tokens,
                     self.output_tokens + other.output_tokens,
                     self.cost_eur + other.cost_eur)


def _usage_of(response, prices: dict[str, float] | None) -> Usage:
    """The tokens OpenRouter reports, at the configured price.

    A response without `usage` counts zero rather than raising: the budget
    then underestimates a call, which beats a lost score.
    """
    raw = getattr(response, "usage", None)
    tokens_in = int(getattr(raw, "prompt_tokens", 0) or 0)
    tokens_out = int(getattr(raw, "completion_tokens", 0) or 0)
    price = prices or {}
    cost = (tokens_in * price.get("input", 0.0)
            + tokens_out * price.get("output", 0.0)) / 1_000_000
    return Usage(tokens_in, tokens_out, cost)


def _extract_json(text: str) -> dict:
    """Pull a JSON object out of a model response, fence or prose notwithstanding."""
    match = _JSON_RE.search(text or "")
    if not match:
        raise ValueError(f"no JSON object in response: {text[:120]!r}")
    return json.loads(match.group(0))


def _optional_int(value) -> int | None:
    """None stays None: an absent estimate must not become a zero salary."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clamp(value, low: int = 0, high: int = 100) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return low


# The job families, closed. Measured on 2026-09-20 over 88 board ratings:
# ops, gouvernance, analyse, science and produit are 30 % of the stock, 30
# ratings out of 32 at 1-2, and one application out of 32. A closed list
# because families are counted: a free string would produce a ghost
# category, invisible until the next analysis.
#
# Since 2026-10-09 the list lives in `config/taxonomy.yaml`: it grows there
# without touching the code, and the seven original codes stay in it.
ROLE_FAMILIES = taxonomy.ROLE_FAMILIES


def _role_family(value) -> str:
    """The family returned by the model, or "autre" if it is off the list."""
    name = str(value or "").strip().lower()
    return name if name in ROLE_FAMILIES else "autre"


def _bounded_int(value, low: int, high: int) -> int | None:
    """An integer within its bounds, or None — and None is not zero.

    Zero days on site is a promise of remote, zero years required an offer
    open to beginners. Both are information; the ad's silence is not, and
    must be told apart from them.
    """
    if value is None:
        return None
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return None


# Beyond this, the model has stopped naming skills and lists the ad.
_MAX_SKILLS = 6


def _skill_list(value) -> list[str]:
    """Normalise the skills list: short names, deduplicated, capped.

    Aggregated over hundreds of postings, "Airflow" and "airflow " must be
    one line and not two, and a model that answers with a sentence must not
    turn into a spurious skill.
    """
    if not isinstance(value, list):
        return []
    seen: dict[str, str] = {}
    for item in value:
        name = str(item or "").strip(" .,;:-")
        if not name or len(name) > 30:
            continue
        seen.setdefault(name.lower(), name)
    return list(seen.values())[:_MAX_SKILLS]


# The sectors, closed for the same reason as the families: they are counted
# and compared with everyone's declared passion. "media" was added to the
# spec's list: press, broadcasting and video streaming had no box, and data
# profiles ask for them. The list lives in `config/taxonomy.yaml` since
# 2026-10-09.
SECTORS = taxonomy.SECTORS


def _fold_label(value) -> str:
    """Folds "Jeu vidéo" into "jeu_video": lowercase, no accents, underscores."""
    plain = unicodedata.normalize("NFKD", str(value or ""))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return "_".join(plain.lower().replace("-", " ").split())


def _sector_list(value) -> list[str]:
    """The sectors in the closed vocabulary, deduplicated, in order.

    `football` brings `sport`: a declared "sport" passion must catch a
    football club without everyone thinking of ticking both.
    """
    if not isinstance(value, list):
        return []
    found: list[str] = []
    for item in value:
        name = _fold_label(item)
        if name in SECTORS and name not in found:
            found.append(name)
    if "football" in found and "sport" not in found:
        found.append("sport")
    return found


# The spellings of one technology, brought back to a canonical name. Keys
# are lowercase without extra spaces. A technology missing from the table
# keeps its name as the model wrote it: the table only merges frequent
# duplicates, it does not close the vocabulary — a new stack must be able to
# appear without a commit.
_TECH_ALIASES = {
    "python": "Python", "python3": "Python", "sql": "SQL",
    "dbt": "dbt", "dbt core": "dbt", "dbt cloud": "dbt",
    "bigquery": "BigQuery", "google bigquery": "BigQuery",
    "gcp": "GCP", "google cloud": "GCP", "google cloud platform": "GCP",
    "aws": "AWS", "amazon web services": "AWS", "azure": "Azure",
    "airflow": "Airflow", "apache airflow": "Airflow",
    "dagster": "Dagster", "prefect": "Prefect",
    "spark": "Spark", "apache spark": "Spark", "pyspark": "Spark",
    "kafka": "Kafka", "apache kafka": "Kafka",
    "flink": "Flink", "apache flink": "Flink",
    "snowflake": "Snowflake", "databricks": "Databricks",
    "redshift": "Redshift", "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB",
    "kubernetes": "Kubernetes", "k8s": "Kubernetes", "docker": "Docker",
    "terraform": "Terraform", "scala": "Scala", "java": "Java",
    "go": "Go", "golang": "Go", "typescript": "TypeScript",
    "javascript": "JavaScript", "power bi": "Power BI", "powerbi": "Power BI",
    "tableau": "Tableau", "looker": "Looker", "pandas": "pandas",
}

# Beyond this, the model copies the ad instead of naming its stack.
_MAX_TECHNOLOGIES = 15
_MAX_TECH_LENGTH = 30


def normalize_technology(name) -> str | None:
    """A technology's canonical name, or None if it is not one."""
    raw = " ".join(str(name or "").strip(" .,;:-").split())
    if not raw or len(raw) > _MAX_TECH_LENGTH:
        return None
    return _TECH_ALIASES.get(raw.lower(), raw)


def tech_key(name) -> str:
    """The comparison key: "Apache Airflow" and "airflow" are equal."""
    canonical = normalize_technology(name)
    return canonical.lower() if canonical else ""


def _technology_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    seen: dict[str, str] = {}
    for item in value:
        canonical = normalize_technology(item)
        if canonical:
            seen.setdefault(canonical.lower(), canonical)
    return list(seen.values())[:_MAX_TECHNOLOGIES]


@dataclass
class Annotation:
    """Stage 1's facts: what the offer says, for everyone.

    No axis here. Growth, stack and passion are judgements relative to a
    person; producing them once and for all would make everyone carry one
    person's tastes. Summary and risks come in French and in English.
    """
    summary: str
    language_required: str
    role_family: str = "autre"
    years_required: int | None = None
    onsite_days_per_week: int | None = None
    salary_min_eur: int | None = None
    salary_max_eur: int | None = None
    salary_confidence: str | None = None
    sectors: list[str] = field(default_factory=list)
    technologies: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    summary_en: str = ""
    risks_en: list[str] = field(default_factory=list)


_SENIORITY_FITS = ("match", "under", "over")


def _seniority(value) -> str:
    """The seniority verdict, or "match" — which costs no points."""
    fit = str(value or "").strip().lower()
    return fit if fit in _SENIORITY_FITS else "match"


@dataclass
class Refinement:
    """Stage 3's judgements, for ONE user. The risks are in their language."""
    growth: int
    stack: int
    passion: int
    seniority_fit: str = "match"
    missing_skills: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)


def _or_unknown(value) -> str:
    return "not specified" if value is None else str(value)


def _texts(value) -> list[str]:
    return [str(item) for item in (value or [])]


def _format_examples(jobs: list[Job | FeedbackExample]) -> str:
    if not jobs:
        return "(no example yet)"
    examples = []
    for item in jobs:
        job = item.job if isinstance(item, FeedbackExample) else item
        example = dict(title=job.title, company=job.company,
                       summary=job.summary, location=job.location,
                       work_mode=job.work_mode)
        if isinstance(item, FeedbackExample):
            example.update(rating=item.verdict.rating,
                           reasons=item.verdict.reasons,
                           comment=item.verdict.comment)
        examples.append(example)
    return json.dumps(examples, ensure_ascii=False)


class LLMClient:
    def __init__(
        self,
        client,
        scoring_model: str,
        application_model: str,
        profile: str,
        *,
        usage_db=None,
        price_per_mtok_in: dict[str, float] | None = None,
        price_per_mtok_out: dict[str, float] | None = None,
        prices: dict[str, float] | None = None,
        passion_axis: str = "",
    ):
        self._client = client
        self._scoring_model = scoring_model
        self._application_model = application_model
        self._profile = profile
        self._passion_axis = passion_axis or DEFAULT_PASSION_AXIS
        # Without a database, nothing is counted: the scripts and tests that
        # build a bare client keep their behaviour.
        self._usage_db = usage_db
        self._price_in = dict(price_per_mtok_in or {})
        self._price_out = dict(price_per_mtok_out or {})
        self._unpriced: set[str] = set()
        # The scoring model's price, in euros per million tokens, for the
        # multi-user pipeline (`annotate_job`, `refine_job`): only they read
        # it, through `_complete_usage`/`_usage_of`. `score_job`,
        # `classify_email` and `complete` (application files) stay on
        # `_price_in`/`_price_out`, indexed by slug, which cover the scoring
        # model as well as the letters'.
        self._prices = prices

    def cost_eur(self, model: str, input_tokens: int, output_tokens: int) -> float:
        """The configured price of a call, in euros (0 for an unpriced model)."""
        return self._cost_eur(model, input_tokens, output_tokens)

    def _cost_eur(self, model: str, input_tokens: int, output_tokens: int) -> float:
        if model not in self._price_in or model not in self._price_out:
            # Once per model: ~2900 scoring calls a month would drown the log
            # under the same line.
            if model not in self._unpriced:
                self._unpriced.add(model)
                logger.warning("no price for %s in config.yml: its calls "
                               "count 0 EUR", model)
            return 0.0
        return (input_tokens * self._price_in[model]
                + output_tokens * self._price_out[model]) / 1_000_000

    def _record_usage(self, response, model: str, purpose: str,
                      user_id: int | None) -> None:
        if self._usage_db is None:
            return
        usage = getattr(response, "usage", None)
        if usage is None:
            logger.warning("response without a usage block (%s, %s): call "
                           "not counted", model, purpose)
            return
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        try:
            llm_usage.record(
                self._usage_db, user_id=user_id, purpose=purpose,
                input_tokens=input_tokens, output_tokens=output_tokens,
                cost_eur=self._cost_eur(model, input_tokens, output_tokens),
            )
        except sqlite3.Error as e:
            # The counter is a witness, not a condition: losing a cost line
            # beats losing the score or the letter already paid for.
            logger.error("LLM usage not recorded (%s): %s", purpose, e)

    @property
    def scoring_model(self) -> str:
        """The model for short readings and extractions (scoring, a CV)."""
        return self._scoring_model

    @property
    def application_model(self) -> str:
        """The model for long writing (application files)."""
        return self._application_model

    @property
    def default_profile(self) -> str:
        """profile.yaml's text: account no. 1's until it saves its own."""
        return self._profile

    async def complete(self, model: str, system: str, user: str, max_tokens: int,
                       *, purpose: str, user_id: int | None = None) -> str:
        """One completion, metered under `purpose` and charged to `user_id`:
        for the extensions that write with their own prompts."""
        return await self._complete(model, system, user, max_tokens,
                                    purpose=purpose, user_id=user_id)

    async def _complete(self, model: str, system: str, user: str, max_tokens: int,
                        *, purpose: str, user_id: int | None = None) -> str:
        """One completion through OpenRouter, which speaks the OpenAI shape.

        The system prompt travels as the first message rather than a dedicated
        field, and the answer is a plain string instead of content blocks.

        `purpose` and `user_id` say whom to charge the call to in
        `llm_usage`. Every attempt is counted: an unreadable answer was paid
        for.
        """
        response = await self._client.chat.completions.create(
            model=model,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        self._record_usage(response, model, purpose, user_id)
        return response.choices[0].message.content or ""

    async def _complete_usage(self, model: str, system: str, user: str,
                              max_tokens: int) -> tuple[str, Usage]:
        """One completion through OpenRouter, with what it consumed.

        The system prompt travels as the first message rather than a
        dedicated field, and the answer is a plain string instead of content
        blocks.

        Returned instead of recorded: unlike `_complete`, the caller (the
        multi-user pipeline) only knows the right `user_id` afterwards —
        `annotate_job` serves everyone, `refine_job` serves one specific user
        chosen by the calling loop, not by the client.
        """
        response = await self._client.chat.completions.create(
            model=model,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        text = response.choices[0].message.content or ""
        return text, _usage_of(response, self._prices)

    async def score_job(
        self, job: Job, liked: list[Job], disliked: list[Job]
    ) -> ScoreResult | None:
        system = SCORING_SYSTEM.format(
            profile=self._profile,
            passion_axis=self._passion_axis,
            likes=_format_examples(liked),
            dislikes=_format_examples(disliked),
        )
        user = SCORING_USER.format(
            title=job.title,
            company=job.company,
            location=job.location or "not specified",
            remote=" (remote)" if job.remote else "",
            contract=CONTRACT_LABELS.get(job.contract, job.contract),
            partial="".join(filter(None, (
                MISSION_GUIDANCE if job.contract == "contractor" else "",
                PARTIAL_DESCRIPTION_WARNING if job.description_partial else "",
            ))),
            description=job.description[:12000],
        )

        for attempt in (1, 2):
            try:
                raw = await self._complete(self._scoring_model, system, user, 1024,
                                           purpose="annotate")
                data = _extract_json(raw)
                return ScoreResult(
                    growth=_clamp(data.get("growth")),
                    passion=_clamp(data.get("passion")),
                    stack=_clamp(data.get("stack")),
                    summary=str(data.get("summary") or "").strip(),
                    risks=_texts(data.get("risks")),
                    summary_en=str(data.get("summary_en") or "").strip(),
                    risks_en=_texts(data.get("risks_en")),
                    language_required=str(data.get("language_required") or "en").lower(),
                    seniority_fit=str(data.get("seniority_fit") or "match"),
                    salary_min_eur=_optional_int(data.get("salary_min_eur")),
                    salary_max_eur=_optional_int(data.get("salary_max_eur")),
                    salary_confidence=(
                        str(data.get("salary_confidence")).lower()
                        if data.get("salary_confidence") else None
                    ),
                    missing_skills=_skill_list(data.get("missing_skills")),
                    role_family=_role_family(data.get("role_family")),
                    years_required=_bounded_int(
                        data.get("years_required"), 0, 50),
                    onsite_days_per_week=_bounded_int(
                        data.get("onsite_days_per_week"), 0, 5),
                )
            except (ValueError, json.JSONDecodeError) as e:
                logger.warning(
                    "scoring attempt %s failed for %s: %s", attempt, job.title, e
                )

        return None

    async def annotate_job(self, job: Job) -> tuple[Annotation | None, Usage]:
        """Stage 1: the offer's facts, with no candidate, once per offer.

        Also returns the usage summed over both attempts: a call that gave
        nothing was still paid for, and the shared cost must count it.
        """
        user = SCORING_USER.format(
            title=job.title,
            company=job.company,
            location=job.location or "not specified",
            remote=" (remote)" if job.remote else "",
            contract=CONTRACT_LABELS.get(job.contract, job.contract),
            # No MISSION_GUIDANCE: it says how to RATE a mission, and stage 1
            # rates nothing. The partial description warning holds for any
            # reader.
            partial=PARTIAL_DESCRIPTION_WARNING if job.description_partial else "",
            description=job.description[:12000],
        )
        spent = Usage()
        for attempt in (1, 2):
            try:
                raw, usage = await self._complete_usage(
                    self._scoring_model, ANNOTATION_SYSTEM, user, 1024)
                spent = spent + usage
                data = _extract_json(raw)
                return Annotation(
                    summary=str(data.get("summary") or "").strip(),
                    risks=_texts(data.get("risks")),
                    summary_en=str(data.get("summary_en") or "").strip(),
                    risks_en=_texts(data.get("risks_en")),
                    language_required=str(
                        data.get("language_required") or "en").lower(),
                    role_family=_role_family(data.get("role_family")),
                    years_required=_bounded_int(
                        data.get("years_required"), 0, 50),
                    onsite_days_per_week=_bounded_int(
                        data.get("onsite_days_per_week"), 0, 5),
                    salary_min_eur=_optional_int(data.get("salary_min_eur")),
                    salary_max_eur=_optional_int(data.get("salary_max_eur")),
                    salary_confidence=(
                        str(data.get("salary_confidence")).lower()
                        if data.get("salary_confidence") else None
                    ),
                    sectors=_sector_list(data.get("sectors")),
                    technologies=_technology_list(data.get("technologies")),
                ), spent
            except (ValueError, json.JSONDecodeError) as e:
                logger.warning(
                    "annotation attempt %s failed for %s: %s", attempt, job.title, e
                )
        return None, spent

    async def refine_job(self, job: Job, *, profile_text: str,
                         liked: list, disliked: list,
                         language: str | None = None
                         ) -> tuple[Refinement | None, Usage]:
        """Stage 3: growth, stack, passion and seniority, for one user.

        The profile comes from the caller and not from the constructor: one
        client serves every user, and `self._profile` is the owner's,
        reserved for letters and the old path. `language` is the user's: the
        risks are written in it.
        """
        system = REFINE_SYSTEM.format(
            profile=profile_text or "(profile not filled in)",
            likes=_format_examples(liked),
            dislikes=_format_examples(disliked),
            output_language=output_language(language),
        )
        user = REFINE_USER.format(
            title=job.title,
            company=job.company,
            location=job.location or "not specified",
            remote=" (remote)" if job.remote else "",
            contract=CONTRACT_LABELS.get(job.contract, job.contract),
            role_family=job.role_family or "not specified",
            years_required=_or_unknown(job.years_required),
            onsite_days=_or_unknown(job.onsite_days_per_week),
            sectors=", ".join(job.sectors or []) or "none",
            technologies=", ".join(job.technologies or []) or "none",
            summary=job.summary_en or job.summary or "",
            partial="".join(filter(None, (
                MISSION_GUIDANCE if job.contract == "contractor" else "",
                PARTIAL_DESCRIPTION_WARNING if job.description_partial else "",
            ))),
            description=job.description[:12000],
        )
        spent = Usage()
        for attempt in (1, 2):
            try:
                raw, usage = await self._complete_usage(
                    self._scoring_model, system, user, 600)
                spent = spent + usage
                data = _extract_json(raw)
                return Refinement(
                    growth=_clamp(data.get("growth")),
                    stack=_clamp(data.get("stack")),
                    passion=_clamp(data.get("passion")),
                    seniority_fit=_seniority(data.get("seniority_fit")),
                    missing_skills=_skill_list(data.get("missing_skills")),
                    risks=_texts(data.get("risks")),
                ), spent
            except (ValueError, json.JSONDecodeError) as e:
                logger.warning(
                    "refine attempt %s failed for %s: %s", attempt, job.title, e
                )
        return None, spent

    async def classify_email(self, sender: str, subject: str,
                             body: str, *, user_id: int | None = None) -> dict | None:
        """What an email announces, returned as the model wrote it.

        Follows `score_job`: same client, same JSON extraction, same second
        attempt. The scoring model and not the letters' — the task is
        labelling, not writing.

        Returns the raw dictionary: `src/mail/classify.py` decides what is an
        acceptable intent, so that the tracking's vocabulary lives with the
        tracking and not in the client.
        """
        user = MAIL_USER.format(sender=sender, subject=subject, body=body)
        for attempt in (1, 2):
            try:
                raw = await self._complete(
                    self._scoring_model, MAIL_SYSTEM, user, 200,
                    purpose="mail", user_id=user_id,
                )
                return _extract_json(raw)
            except (ValueError, json.JSONDecodeError) as e:
                logger.warning(
                    "mail classification attempt %s failed for %s / %r: %s",
                    attempt, sender, subject, e
                )
        return None


# For the extensions that parse a model's JSON answer the same way.
extract_json = _extract_json
