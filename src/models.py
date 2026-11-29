import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import NamedTuple, Optional


@dataclass
class Job:
    source: str
    url: str
    title: str
    company: str
    location: str
    country: Optional[str]
    description: str
    posted_at: Optional[datetime]
    theme: str = "data"
    # The origin board's id ("qonto", "splice"). Distinct from `source`, which
    # names the ATS: without it, impossible to say which board of config.yml
    # really produces offers and which one never gave anything.
    board: str = ""
    # The employer's rating on the CV axis, copied from config.yml. It was
    # entered by hand for 156 companies, guarded by a test, documented in the
    # README — and read by nobody. It now reaches the scorer, failing which the
    # rating only served to give the impression of choosing.
    tier: str = "C"
    # "permanent" or "contractor". The two tracks do not count the same way: a
    # mission is paid per day and does not put the employer on the CV.
    contract: str = "permanent"
    remote: bool = False
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    currency: Optional[str] = None

    id: str = field(init=False)
    # compare=False: two Jobs describing the same opening must not differ just
    # because they were constructed microseconds apart.
    first_seen: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc), compare=False
    )
    last_seen: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc), compare=False
    )

    score: Optional[int] = None
    score_growth: Optional[int] = None
    score_passion: Optional[int] = None
    score_stack: Optional[int] = None
    score_money: Optional[int] = None
    summary: Optional[str] = None
    risks: list[str] = field(default_factory=list)
    # The same two, in English. `summary` and `risks` are the French ones,
    # as they always were; an offer annotated before the English column
    # existed has none, and shows its French text.
    summary_en: Optional[str] = None
    risks_en: list[str] = field(default_factory=list)
    # Other cities where the same offer is published, when a company opens the
    # same job in several countries at once.
    also_in: list[str] = field(default_factory=list)
    language_required: Optional[str] = None
    net_delta_eur: Optional[int] = None
    score_housing: Optional[int] = None
    # True when the salary comes from a model estimate and not from the ad: the
    # alert must say so, otherwise the figure lies by omission.
    salary_is_estimated: bool = False
    salary_confidence: Optional[str] = None
    # The model's raw estimate, kept even when the ad publishes a salary: it is
    # the raw material of the bias measurement bench.
    salary_estimate_min: Optional[int] = None
    salary_estimate_max: Optional[int] = None
    seniority_fit: Optional[str] = None
    # Skills the offer requires and the profile lacks. Aggregated over the
    # corpus, they say what to learn — the only action available between two
    # applications.
    missing_skills: list[str] = field(default_factory=list)
    housing_difficulty: Optional[int] = None
    housing_note: Optional[str] = None
    alerted: bool = False

    # --- freelance mission ---------------------------------------------------
    # Day rate and duration, published as structured fields by Free-Work and Welcome to the Jungle. They are collected and stored from now on: a source that threw them away for lack of a field would lose exactly what justifies querying it, and nothing would get them back afterwards. `None` means "not published", never zero.
    tjm_min: Optional[int] = None
    tjm_max: Optional[int] = None
    duration_months: Optional[int] = None
    renewable: Optional[bool] = None
    # True when the source only returns a truncated description. The model must
    # know it to rate what it sees instead of inventing the rest.
    description_partial: bool = False
    # "remote", "hybrid" or "onsite" when the source publishes it as a
    # structured field; None otherwise, and `workmode.detect_work_mode` then
    # reads the text.
    work_mode: Optional[str] = None

    # --- what the model reads from the ad, beyond the three axes -------------
    # The job's family, judged on the stack and the expectations and not on the title: "Analytics Engineer" and "Data Analyst" look alike in title and not in trade. Measured on 2026-09-20: non-data families are 30 % of the stock, 30 ratings out of 32 at 1-2, and one application out of 32.
    role_family: Optional[str] = None
    # Years of experience required by the ad. None means "the ad gives no
    # number", never zero: a "Senior" with no year cited is None.
    years_required: Optional[int] = None
    # Days per week on site, from 0 to 5. None when the ad is silent — and a
    # silence is not a promise of remote work.
    onsite_days_per_week: Optional[int] = None
    sectors: Optional[list[str]] = None
    technologies: Optional[list[str]] = None
    esn: Optional[bool] = None
    # The search plan query that brought the offer (`search_plan.Query.key`),
    # for one cycle: never stored, it serves to count what each query brings.
    query: Optional[str] = field(default=None, compare=False)

    def summary_in(self, language: Optional[str]) -> Optional[str]:
        """The summary in `language`, the French one failing that."""
        if language == "en" and self.summary_en:
            return self.summary_en
        return self.summary

    def risks_in(self, language: Optional[str]) -> list[str]:
        """The risks in `language`, the French ones failing that."""
        if language == "en" and self.risks_en:
            return self.risks_en
        return self.risks

    def __post_init__(self):
        self.id = hashlib.sha256(
            f"{self.source}{self.url}".encode()
        ).hexdigest()[:16]


class Verdict(NamedTuple):
    """What was said of an offer: the rating, its band, the reasons, the
    sentence.

    A named tuple rather than a tuple: `get_board` returned four values, would
    return six, and its callers unpack them by position. A swap between
    `reasons` and `comment` would show nowhere.

    `rating` is None for a verdict given before the scale, or by Telegram's
    buttons, which only know the thumb.
    """
    rating: Optional[int]
    vote: Optional[str]
    reasons: list[str]
    comment: Optional[str]


class FeedbackExample(NamedTuple):
    job: Job
    verdict: Verdict
