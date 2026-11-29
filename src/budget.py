# src/budget.py
"""The enforced budget: who can still spend, who pays, whom to warn.

`llm_usage` counts; this module decides. Three rules:

- an account can spend as long as its monthly cap (monthly budget plus
  top-ups) is not reached, unless it is exempt, and as long as the
  installation's global cap holds — that one stops everyone, exempt
  accounts included: it is a safety net, not a price;
- an annotation (stage 1) is paid by the accounts that want the offer and
  can still spend, in equal shares (`charge_annotation`);
- at 80 % then at 100 %, the account is warned once a month
  (`pending_notices`), by Telegram and by the pages' banner, in its
  language.

What an account at the cap loses: refining, and its say in the decision to
annotate (batch 5: its place in the search plan). It keeps the board, the
stock already annotated and the pre-score, which cost nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from src import llm_usage
from src.i18n import LazyText, gettext, user_language

if TYPE_CHECKING:
    from src.users import User

WARN_RATIO = 0.8
OK, WARNING, EXHAUSTED = "ok", "warning", "exhausted"
_RANK = {OK: 0, WARNING: 1, EXHAUSTED: 2}
# One `state` key per account: "2026-10:warning". The month in the value
# restarts the warnings from zero on the 1st, with no scheduled task.
NOTICE_KEY = "budget_notice"
GLOBAL_NOTICE_KEY = "budget:global_notice"


@dataclass(frozen=True)
class Status:
    spent_eur: float
    budget_eur: float          # the month's cap: monthly + top-ups
    credits_eur: float
    exempt: bool
    level: str

    @property
    def remaining_eur(self) -> float:
        return self.budget_eur - self.spent_eur

    def as_dict(self) -> dict:
        return {"spent_eur": round(self.spent_eur, 4),
                "budget_eur": round(self.budget_eur, 4),
                "credits_eur": round(self.credits_eur, 4),
                "remaining_eur": round(self.remaining_eur, 4),
                "exempt": self.exempt, "level": self.level}


def level_for(spent: float, budget: float, *, exempt: bool = False) -> str:
    """An exempt account is never warned. A zero budget is a cut account."""
    if exempt:
        return OK
    if spent >= budget:
        return EXHAUSTED
    if spent >= WARN_RATIO * budget:
        return WARNING
    return OK


def status(db, user: "User", *, now: datetime | None = None) -> Status:
    spent = llm_usage.month_cost(db, user.id, now=now)
    credits = llm_usage.month_credits(db, user.id, now=now)
    budget = user.llm_budget_eur_month + credits
    return Status(spent, budget, credits, user.budget_exempt,
                  level_for(spent, budget, exempt=user.budget_exempt))


def global_cap_reached(db, *, now: datetime | None = None) -> bool:
    cap = llm_usage.global_cap(db)
    return cap is not None and llm_usage.month_total(db, now=now) >= cap


def can_spend(db, user: "User", *, now: datetime | None = None) -> bool:
    """True if a paid call can still go out in this account's name.

    Checked BEFORE the call: the last call may exceed the cap by its own
    cost, a few tenths of a cent, rather than estimating in advance what only
    the response knows.
    """
    if global_cap_reached(db, now=now):
        return False
    if user.budget_exempt:
        return True
    return llm_usage.budget_remaining(db, user, now=now) > 0


# The calls a person triggers by hand, at most this many per hour and per
# account. The monthly cap bounds the bill; this bounds a loop, a script or an
# impatient double click, which would otherwise spend the month in minutes.
# The email classification is not triggered by hand, but a backlog (a newly
# connected inbox, a long Gmail outage) can ask for hundreds at once: the
# hourly sync then takes it 100 by 100 (audit, "spending not all capped").
HOURLY_LIMITS = {"prospect": 10, "letter": 10, "mail": 100, "cv": 5}
BUDGET, RATE = "budget", "rate"


def refusal(db, user: "User", purpose: str, *,
            now: datetime | None = None) -> str | None:
    """Why a hand-triggered paid call must not go out: BUDGET (monthly or
    global cap reached), RATE (too many in the last hour), or None.

    The rate holds for exempt accounts too: it protects against a runaway,
    not against a price.
    """
    if not can_spend(db, user, now=now):
        return BUDGET
    limit = HOURLY_LIMITS.get(purpose)
    if limit is not None:
        since = (now or datetime.now(timezone.utc)) - timedelta(hours=1)
        if llm_usage.calls_since(db, user.id, purpose, since) >= limit:
            return RATE
    return None


def charge_annotation(db, usage, payers: list["User"]) -> None:
    """Charges an annotation to those who benefit from it, in equal shares.

    With no payer — nobody has criteria wanting the offer yet —, the cost
    goes to the common pot (`user_id` NULL), as before batch 3. Tokens are
    split too, rounded: they only serve display.
    """
    if not payers:
        llm_usage.record(db, user_id=None, purpose="annotate",
                         input_tokens=usage.input_tokens,
                         output_tokens=usage.output_tokens,
                         cost_eur=usage.cost_eur)
        return
    share = len(payers)
    for user in payers:
        llm_usage.record(db, user_id=user.id, purpose="annotate",
                         input_tokens=round(usage.input_tokens / share),
                         output_tokens=round(usage.output_tokens / share),
                         cost_eur=usage.cost_eur / share)


def _euros(value: float, language: str | None = None) -> str:
    amount = f"{value:.2f}"
    if language != "en":
        amount = amount.replace(".", ",")
    return amount + " €"


def notice_text(level: str, st: Status, language: str | None = None) -> str:
    amount = gettext(language, "{spent} of {budget}",
                     spent=_euros(st.spent_eur, language),
                     budget=_euros(st.budget_eur, language))
    if level == EXHAUSTED:
        return gettext(
            language,
            "This month's LLM budget is used up ({amount}). Refining your "
            "offers is paused until the 1st of next month; they stay on your "
            "board with their pre-score. For a top-up, ask the admin.",
            amount=amount)
    return gettext(
        language,
        "You have used {percent} % of this month's LLM budget ({amount}). At "
        "the cap, refining stops; your board and the pre-scores stay.",
        percent=round(100 * st.spent_eur / st.budget_eur), amount=amount)


def pending_notices(db, users, *, now: datetime | None = None) -> list[tuple["User", str]]:
    """The accounts to warn now, and the message in their language, once per
    threshold and per month. The threshold is recorded as sent right here: a
    Telegram outage must not make the same message go out again every cycle,
    and the pages' banner says the same thing anyway."""
    from src.users import user_state_key  # late import: users imports llm_usage

    month = llm_usage.month_key(now)
    due = []
    for user in users:
        if not user.is_active or user.budget_exempt:
            continue
        st = status(db, user, now=now)
        if st.level == OK:
            continue
        key = user_state_key(user.id, NOTICE_KEY)
        sent_month, _, sent_level = db.get_state(key, "").partition(":")
        already = _RANK.get(sent_level, 0) if sent_month == month else 0
        if _RANK[st.level] <= already:
            continue
        db.set_state(key, f"{month}:{st.level}")
        due.append((user, notice_text(st.level, st, user_language(user))))
    return due


def global_notice(db, *, now: datetime | None = None) -> str | None:
    """The message to the admins when the global cap is hit, once a month.

    A `lazy` text: each admin reads it in their own language
    (`i18n.localise`); as a plain string it reads in English.
    """
    if not global_cap_reached(db, now=now):
        return None
    month = llm_usage.month_key(now)
    if db.get_state(GLOBAL_NOTICE_KEY, "") == month:
        return None
    db.set_state(GLOBAL_NOTICE_KEY, month)
    return _GlobalNotice(_GLOBAL_NOTICE,
                         total=llm_usage.month_total(db, now=now),
                         cap=llm_usage.global_cap(db))


_GLOBAL_NOTICE = ("This month's global LLM cap is reached ({total} of {cap}): "
                  "no more annotation or refining until the 1st, or until you "
                  "raise it in the admin page.")


class _GlobalNotice(LazyText):
    """The global cap message: the amounts are formatted per language."""

    def translate(self, language: str | None) -> str:
        return gettext(language, self.msgid,
                       total=_euros(self.params["total"], language),
                       cap=_euros(self.params["cap"], language))
