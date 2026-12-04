"""Stage 3: refinement, in pre-score order, under each account's budget."""
import pytest

from src import personal_scoring
from src.database import Database
from src.llm import Refinement, Usage
from src.personal_scoring import UserScores, refine, score_cycle
from tests.conftest import make_job
from tests.scoring_fixtures import make_finance, make_sp, saved_user


class StubLLM:
    def __init__(self, result=None, cost=0.001):
        self.result = result or Refinement(growth=90, stack=90, passion=90)
        self.cost = cost
        self.calls = []
        self.examples = []

    async def refine_job(self, job, *, profile_text, liked, disliked, language=None):
        self.calls.append(job.id)
        self.examples.append((profile_text, liked, disliked))
        return self.result, Usage(1000, 100, self.cost)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "refine.db"))


def _scored(db, user, url, prescore, **row):
    job = make_job(url=url, title=url.rsplit("/", 1)[-1])
    db.save(job, filter_reason=None)
    UserScores(db).upsert(user.id, job.id, excluded=row.get("excluded"),
                          prescore=prescore, score=prescore,
                          axes={"growth": 50, "stack": 50, "passion": 0,
                                "money": None, "housing": None,
                                "seniority_fit": "match"},
                          refined_at=row.get("refined_at"))
    return job


def _usage_rows(db):
    with db._conn() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT user_id, purpose FROM llm_usage ORDER BY rowid")]


async def test_only_what_passes_the_threshold_is_refined_best_first(db):
    user = saved_user(db, "a@example.com")
    medium = _scored(db, user, "https://example.com/moyen", 60)
    # 35: below the threshold and its top-up margin (`REFINE_MARGIN`).
    low = _scored(db, user, "https://example.com/bas", 35)
    high = _scored(db, user, "https://example.com/haut", 70)
    llm = StubLLM()

    done = await refine([medium, low, high], user, make_sp(refine_threshold=50),
                        llm, db)

    assert done == 2
    assert llm.calls == [high.id, medium.id]
    lines = UserScores(db).rows(user.id)
    assert lines[high.id]["score"] == 90
    assert lines[high.id]["refined_at"] is not None
    assert lines[low.id]["score"] == 35 and lines[low.id]["refined_at"] is None


async def test_a_thin_cycle_tops_up_with_the_best_just_under_the_threshold(db):
    """Users audit 2026-11-30: relevant offers stuck at 51 under 55."""
    user = saved_user(db, "a@example.com")
    above = _scored(db, user, "https://example.com/au-dessus", 60)
    near = [_scored(db, user, f"https://example.com/proche-{n}", 45 + n)
            for n in range(5)]
    far = _scored(db, user, "https://example.com/loin", 30)
    llm = StubLLM()

    done = await refine([above, *near, far], user,
                        make_sp(refine_threshold=50), llm, db)

    # The floor is 5: the one above, then the four best under it.
    assert done == 5
    assert llm.calls == [above.id, near[4].id, near[3].id, near[2].id, near[1].id]
    assert far.id not in llm.calls


async def test_excluded_and_already_refined_postings_are_skipped(db):
    user = saved_user(db, "a@example.com")
    excluded_job = _scored(db, user, "https://example.com/exclue", 90,
                     excluded="famille:ops")
    done_one = _scored(db, user, "https://example.com/faite", 90,
                    refined_at="2026-09-21T10:00:00+00:00")
    llm = StubLLM()

    assert await refine([excluded_job, done_one], user, make_sp(refine_threshold=0),
                        llm, db) == 0
    assert llm.calls == []


async def test_an_empty_budget_refines_nothing(db):
    user = saved_user(db, "a@example.com", budget=0.0)
    job = _scored(db, user, "https://example.com/haut", 90)
    llm = StubLLM()

    assert await refine([job], user, make_sp(refine_threshold=0), llm, db) == 0
    assert llm.calls == []


async def test_refining_stops_once_the_budget_is_spent(db):
    """0.01 EUR of budget, 0.006 per call: the first goes through (0.004 left),
    the second too (-0.002 left), the third does not. The remaining jobs keep
    their pre-score, as the spec wants."""
    user = saved_user(db, "a@example.com", budget=0.01)
    jobs = [_scored(db, user, f"https://example.com/{n}", 90 - n)
            for n in range(3)]
    llm = StubLLM(cost=0.006)

    assert await refine(jobs, user, make_sp(refine_threshold=0), llm, db) == 2
    assert UserScores(db).rows(user.id)[jobs[2].id]["refined_at"] is None


async def test_every_call_is_charged_to_the_user(db):
    user = saved_user(db, "a@example.com")
    job = _scored(db, user, "https://example.com/haut", 90)

    await refine([job], user, make_sp(refine_threshold=0), StubLLM(), db)

    assert _usage_rows(db) == [(user.id, "refine")]


async def test_a_failed_refinement_is_charged_and_keeps_the_prescore(db):
    user = saved_user(db, "a@example.com")
    job = _scored(db, user, "https://example.com/haut", 90)

    class Fails(StubLLM):
        async def refine_job(self, job, *, profile_text, liked, disliked, language=None):
            self.calls.append(job.id)
            return None, Usage(1000, 0, 0.001)

    assert await refine([job], user, make_sp(refine_threshold=0), Fails(), db) == 0
    assert _usage_rows(db) == [(user.id, "refine")]
    assert UserScores(db).rows(user.id)[job.id]["score"] == 90


async def test_the_prompt_gets_this_user_s_profile_and_feedback_only(db):
    """A's feedback never biases B's refinement."""
    a = saved_user(db, "a@example.com")
    b = saved_user(db, "b@example.com")
    rated = make_job(url="https://example.com/notee")
    db.save(rated, filter_reason=None)
    db.record_rating(rated.id, 5, user_id=a.id)
    job = _scored(db, b, "https://example.com/haut", 90)
    llm = StubLLM()

    await refine([job], b, make_sp(refine_threshold=0, profile_text="PROFIL B"),
                 llm, db)

    profile, liked, disliked = llm.examples[0]
    # B's free text, followed by what its form declares.
    assert profile.startswith("PROFIL B")
    assert liked == [] and disliked == []


def _annotated(db, url, family):
    job = make_job(url=url)
    job.role_family, job.technologies, job.sectors = family, ["Python"], []
    db.save(job, filter_reason=None)
    return job


async def test_each_active_user_gets_their_own_scores(db, monkeypatch):
    a = saved_user(db, "a@example.com")
    b = saved_user(db, "b@example.com")
    job = _annotated(db, "https://example.com/ops", "ops")
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs", lambda base, uid: {
        a.id: make_sp(refine_threshold=101),
        b.id: make_sp(excluded_role_families=["ops"]),
    }[uid])

    await score_cycle(db, [a, b], [job], StubLLM(), make_finance())

    assert UserScores(db).rows(a.id)[job.id]["score"] is not None
    assert UserScores(db).rows(b.id)[job.id]["excluded"] == "famille:ops"


async def test_new_postings_are_born_alertable(db, monkeypatch):
    a = saved_user(db, "a@example.com")
    job = _annotated(db, "https://example.com/data", "data_eng")
    monkeypatch.setattr(personal_scoring, "load_scoring_prefs",
                        lambda base, uid: make_sp(refine_threshold=101))

    await score_cycle(db, [a], [job], StubLLM(), make_finance())

    assert UserScores(db).rows(a.id)[job.id]["notified_at"] is None


async def test_one_user_failing_does_not_stop_the_others(db, monkeypatch):
    a = saved_user(db, "a@example.com")
    b = saved_user(db, "b@example.com")
    job = _annotated(db, "https://example.com/data", "data_eng")

    def prefs(base, uid):
        if uid == a.id:
            raise RuntimeError("prefs illisibles")
        return make_sp(refine_threshold=0)

    monkeypatch.setattr(personal_scoring, "load_scoring_prefs", prefs)
    llm = StubLLM()

    await score_cycle(db, [a, b], [job], llm, make_finance())

    assert UserScores(db).rows(a.id) == {}
    assert UserScores(db).rows(b.id)[job.id]["refined_at"] is not None


async def test_nothing_new_costs_nothing(db, monkeypatch):
    a = saved_user(db, "a@example.com")
    llm = StubLLM()

    await score_cycle(db, [a], [], llm, make_finance())

    assert llm.calls == []
