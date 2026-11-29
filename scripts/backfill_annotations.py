"""Re-score the open stock to give it the three annotations.

To run ONCE after deploying the 2026-09-20 batch, inside the container:

    docker compose exec -T job-hunter python -m scripts.backfill_annotations

Cost measured on 2026-09-20: 1,728 jobs, 2,880 characters of description on
average, i.e. ~1.2 M input tokens on qwen3-235b — about 1 euro. Allow one to
two hours: calls are sequential, as in the cycle.

Restartable: it only picks up jobs whose `role_family` is still null.
"""
import asyncio
import logging
import os
import sys

from openai import AsyncOpenAI

from src.backfill import postings_to_annotate
from src.calibration import measure_bias_by_market
from src.config import load_config
from src.database import Database
from src.llm import LLMClient
from src.main import load_profile
from src.scorer import apply_score, to_eur

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backfill")


async def main() -> int:
    config = load_config(os.getenv("CONFIG_PATH", "config.yml"))
    db = Database(os.getenv("DB_PATH", "data/jobs.db"))

    # Wired exactly like `src.main`: OpenRouter exposes an OpenAI-shaped API,
    # and the profile comes from a separate file, not from the config.
    llm = LLMClient(
        AsyncOpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.environ["OPENROUTER_API_KEY"],
            default_headers={"X-Title": "job-hunter"},
        ),
        scoring_model=config.llm.scoring_model,
        application_model=config.llm.application_model,
        profile=load_profile(os.getenv("PROFILE_PATH", "config/profile.yaml")),
        # A backfill costs money: it must show in the month's shared cost.
        usage_db=db,
        price_per_mtok_in=config.llm.price_per_mtok_in,
        price_per_mtok_out=config.llm.price_per_mtok_out,
    )

    remaining = postings_to_annotate(db)
    logger.info("%s job(s) to annotate", len(remaining))

    # Measured exactly like the cycle (src.main): without this bias, the
    # scores written here for a job without a published salary would not be
    # those the cycle would produce on the same job, and the re-scored stock
    # would diverge from the flow.
    observations = [
        (estimate, to_eur(published, currency, config.finance), currency)
        for estimate, published, currency in db.get_salary_observations()
    ]
    salary_bias = measure_bias_by_market(observations)
    if salary_bias:
        logger.info("salary bias measured per market: %s", salary_bias)

    done = failures = 0
    for number, job in enumerate(remaining, start=1):
        try:
            result = await llm.score_job(job, liked=[], disliked=[])
        except Exception:
            logger.exception("call failed on %s", job.url)
            failures += 1
            continue
        if result is None:
            logger.warning("the model returned nothing for %s", job.url)
            failures += 1
            continue

        apply_score(job, result, config.finance, config.search.weights,
                    salary_bias=salary_bias,
                    seniority_penalty=config.search.seniority_penalty,
                    tier_bonus=config.search.tier_bonus,
                    mission_terms=config.search.mission_terms,
                    work_mode_penalty=config.search.work_mode_penalty,
                    prefs=config.search.preferences)
        db.update_annotations(job)
        done += 1
        if number % 50 == 0:
            logger.info("%s/%s — %s annotated, %s failure(s)",
                        number, len(remaining), done, failures)

    logger.info("finished: %s annotated, %s failure(s)", done, failures)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
