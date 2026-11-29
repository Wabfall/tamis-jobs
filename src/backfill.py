"""Rate the stock already in the database once again.

Three fields arrived on 2026-09-20 — `role_family`, `years_required`,
`onsite_days_per_week` — and `growth`'s prestige clause changed. Both only hold
for offers that went through the model since. This module serves to make them
hold for the stock, once, then to be forgotten until the next field.

The selection lives here and not in `Database` because it is dated: it only
makes sense as long as offers without annotation remain.
"""
import logging
from datetime import datetime, timezone

from src import llm_usage, personal_scoring, user_prefs
from src.database import Database
from src.models import Job
from src.personal_scoring import UserScores, apply_annotation
from src.users import OWNER_USER_ID

logger = logging.getLogger(__name__)


def postings_to_annotate(db: Database) -> list[Job]:
    """The kept, rated offers not annotated yet.

    Resuming where it stopped is the property that counts: the backfill makes
    one model call per offer, and an interruption must not force paying for
    everything again.
    """
    return [j for j in db.get_scored_jobs() if j.role_family is None]


def postings_to_annotate_neutrally(db: Database) -> list[Job]:
    """The open stock the neutral annotation has not read yet.

    `technologies` None, not an empty list: an offer annotated without
    technologies must not be paid for again on every rerun.
    """
    return [j for j in db.get_open_retained_jobs() if j.technologies is None]


async def backfill_multi_user(db: Database, llm, finance, search, users, *,
                              salary_bias=None) -> dict:
    """The three stages on the open stock, once. Rerunnable.

    1. Stage 1 on what is not annotated, charged to the common pot.
    2. Stage 2 for each served user: free, on the whole stock.
    3. Stage 3 (refinement, charged to each account) ONLY for budget-exempt
       accounts, by decreasing pre-score: what is already refined is not paid
       for again. A capped account leaves the search plan's drivers
       (`search_plan.wishes` -> `budget.can_spend`), so refining a newcomer's
       whole stock at onboarding would stop their collection for the rest of
       the month; their new jobs are refined by the cycles as usual.
    4. The owner's mirror, only if the flag is up: with the flag down,
       `jobs.score` stays the old path's.
    """
    # Only the accounts that saved their preferences (`user_prefs.served`).
    users = user_prefs.served(db, users)
    account = {"annotated": 0, "failed": 0, "rescored": 0, "refined": 0}
    remaining = postings_to_annotate_neutrally(db)
    logger.info("%s offer(s) to annotate", len(remaining))
    for number, job in enumerate(remaining, start=1):
        try:
            annotation, usage = await llm.annotate_job(job)
        except Exception:
            logger.exception("annotation failed on %s", job.url)
            account["failed"] += 1
            continue
        llm_usage.record(db, user_id=None, purpose="annotate",
                         input_tokens=usage.input_tokens,
                         output_tokens=usage.output_tokens,
                         cost_eur=usage.cost_eur)
        if annotation is None:
            account["failed"] += 1
            continue
        apply_annotation(job, annotation, finance, salary_bias,
                         esn_names=getattr(search, "esn", []))
        db.update_facts(job)
        account["annotated"] += 1
        if number % 50 == 0:
            logger.info("%s/%s annotated", number, len(remaining))

    for user in users:
        account["rescored"] += personal_scoring.rescore_user(db, user.id, finance)

    stock = db.get_open_retained_jobs()
    for user in users:
        if not user.budget_exempt:
            continue
        sp = personal_scoring.load_scoring_prefs(db, user.id)
        account["refined"] += await personal_scoring.refine(stock, user, sp, llm, db)

    if search.multi_user_scoring:
        UserScores(db).mirror_to_jobs(OWNER_USER_ID)
    return account


# Set once the owner-only filter's rejections have been handed back to
# everyone's criteria. Stored in `state`: a restart must not forget them again.
SWITCH_STATE_KEY = "multi_user_switched_at"


def release_owner_rejections(db: Database) -> int:
    """Once, at the switch: forgets the rejections of the old path's filter.

    With the flag down, `passes_mandatory_filters` judged every offer on
    account no. 1's rules alone (`title:out_of_scope`, `country:`...). A
    product manager offer collected then stays rejected as long as it is
    online, whatever another account wants. Forgetting the rows lets the next
    cycle judge them again through the per-account gate. Free: the rules are
    local, only what now passes reaches the model. Returns the number of rows
    forgotten, 0 when already done.
    """
    if db.get_state(SWITCH_STATE_KEY):
        return 0
    forgotten = db.forget_rule_rejections()
    db.set_state(SWITCH_STATE_KEY,
                 datetime.now(timezone.utc).isoformat(timespec="seconds"))
    logger.info("multi-user switch: %d rejection(s) of the owner-only filter "
                "forgotten, judged again at the next cycle", forgotten)
    return forgotten


async def catch_up_multi_user(db: Database, llm, finance, search, users, *,
                              salary_bias=None) -> dict:
    """What startup runs when the flag is up, so that nobody types anything.

    The switch used to need a manual backfill: raising the flag alone left
    `user_job_scores` empty, so every board was empty until the next offers.
    Here, the owner-only rejections are released once, then the three stages
    run on the stock. Rerunnable and nearly free after the first time: stage 1
    resumes on `technologies IS NULL`, stage 3 on `refined_at IS NULL` and
    within each budget; stage 2 is local.
    """
    released = release_owner_rejections(db)
    counts = await backfill_multi_user(db, llm, finance, search, users,
                                       salary_bias=salary_bias)
    counts["released"] = released
    logger.info("multi-user catch-up: %s", counts)
    return counts
