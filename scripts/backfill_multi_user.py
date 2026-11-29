"""Run the open stock through the three stages, once.

To run just BEFORE raising `search.multi_user_scoring`, and only if the
fidelity measure passed (see the README). Inside the container:

    docker compose exec -T job-hunter python -m scripts.backfill_multi_user

Expected cost: stage 1 is in the range of the 2026-09-20 backfill, ~1 EUR for
~1,700 jobs (cheaper: the neutral prompt is shorter and carries neither
profile nor examples). Stage 2 (free) runs for every served account; stage 3
(refinement) only for budget-exempt accounts, still within their budget: a
capped account would leave the search plan's drivers, so a newcomer's new jobs
are refined by the cycles, not by the backfill. Allow one to two hours, calls
are sequential.

Restartable: stage 1 resumes on `technologies IS NULL`, stage 3 on
`refined_at IS NULL`.
"""
import asyncio
import logging
import os
import sys

from openai import AsyncOpenAI

from src.backfill import backfill_multi_user
from src.calibration import measure_bias_by_market
from src.config import load_config
from src.database import Database
from src.llm import LLMClient
from src.main import load_profile
from src.scorer import to_eur
from src.users import UserRepository

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backfill_multi_user")


async def main() -> int:
    config = load_config(os.getenv("CONFIG_PATH", "config.yml"))
    db = Database(os.getenv("DB_PATH", "data/jobs.db"),
                  listing_max_days=config.search.listing_max_days)
    llm = LLMClient(
        AsyncOpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.environ["OPENROUTER_API_KEY"],
            default_headers={"X-Title": "job-hunter"},
        ),
        scoring_model=config.llm.scoring_model,
        application_model=config.llm.application_model,
        profile=load_profile(os.getenv("PROFILE_PATH", "config/profile.yaml")),
        prices=config.llm.scoring_price_eur_per_mtok,
    )
    # The same bias as the cycle, so that the stock and the flow estimate
    # salaries the same way.
    salary_bias = measure_bias_by_market([
        (estimate, to_eur(published, currency, config.finance), currency)
        for estimate, published, currency in db.get_salary_observations()
    ])
    users = UserRepository(db).list_active()
    counts = await backfill_multi_user(db, llm, config.finance, config.search,
                                       users, salary_bias=salary_bias)
    logger.info("finished: %s", counts)
    return 0 if counts["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
