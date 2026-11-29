"""The measuring bench: Spearman, rejected families, switch verdict."""

import pytest

from src.config import PreferenceConfig
from src.database import Database
from src.fidelity import (FidelityReport, build_report, format_report,
                          load_export, rejected_families, spearman)
from src.llm import Annotation, Refinement, Usage
from tests.conftest import make_job
from tests.scoring_fixtures import (make_sp,
                                    make_user, owner)


def test_spearman_of_a_perfect_order_is_one():
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)


def test_spearman_of_a_reversed_order_is_minus_one():
    assert spearman([1, 2, 3, 4], [40, 30, 20, 10]) == pytest.approx(-1.0)


def test_spearman_averages_the_ranks_of_ties():
    # Rangs [1, 2.5, 2.5, 4] contre [1, 2, 3, 4] : 4,5 / racine(4,5 x 5).
    assert spearman([1, 2, 2, 3], [1, 2, 3, 4]) == pytest.approx(0.9487, abs=1e-4)


def test_spearman_is_undefined_on_a_constant_or_a_tiny_sample():
    assert spearman([5, 5, 5], [1, 2, 3]) is None
    assert spearman([1, 2], [1, 2]) is None


def test_rejected_families_are_the_penalised_and_the_excluded():
    sp = make_sp(preferences=PreferenceConfig(
        role_penalty={"data_eng": 0, "ops": 22, "analyse": 22}),
        excluded_role_families=["produit"])

    assert rejected_families(sp) == {"ops", "analyse", "produit"}


def _report(**scores):
    notes = {"a": 1, "b": 2, "c": 4, "d": 5}
    old = {"a": 80, "b": 70, "c": 60, "d": 50}
    new = scores.get("new", {"a": 20, "b": 30, "c": 70, "d": None})
    families = {"a": "ops", "b": "data_eng", "c": "data_eng", "d": "data_eng"}
    return build_report(notes, old, new, families, families,
                        rejected={"ops"}, old_threshold=74, new_threshold=74)


def test_the_new_path_passes_when_it_ranks_better_and_lifts_no_rejected_family():
    report = _report()

    assert report.rho_old == pytest.approx(-1.0)
    assert report.rho_new > report.rho_old
    assert report.rejected_old == ["a"]
    assert report.rejected_new == []
    assert report.passes


def test_an_excluded_posting_ranks_as_zero():
    """"d" is excluded by the hard filter: it counts as a zero score, which is
    what the user sees (it is not on their board)."""
    report = _report()

    assert report.rated == 4


def test_a_rejected_family_above_the_alert_threshold_blocks_the_switch():
    report = _report(new={"a": 90, "b": 30, "c": 70, "d": 80})

    assert report.rejected_new == ["a"]
    assert not report.passes


def test_a_worse_correlation_blocks_the_switch():
    report = FidelityReport(rated=88, rho_old=0.39, rho_new=0.38,
                             old_threshold=74, new_threshold=74,
                             rejected_old=[], rejected_new=[])

    assert not report.passes


def test_the_report_says_the_verdict():
    text = format_report(_report())

    assert "SWITCH POSSIBLE" in text
    assert "Spearman" in text




def _rated_base(tmp_path):
    db = Database(str(tmp_path / "prod.db"))
    me = owner(db)
    other = make_user(db, "b@example.com")
    notes = {}
    for number, (family, note) in enumerate(
            [("data_eng", 5), ("data_eng", 4), ("ops", 1), ("analyse", 2)]):
        # The first word gives StubLLM the family; "data engineer" passes
        # account #1's pre-LLM gate.
        job = make_job(url=f"https://example.com/{number}",
                       title=f"{family} data engineer {number}")
        job.role_family = family
        job.score, job.score_growth, job.score_stack, job.score_passion = 70, 80, 80, 0
        job.seniority_fit = "match"
        db.save(job, filter_reason=None)
        db.record_rating(job.id, note, user_id=me.id)
        notes[job.id] = family
    rejected_job = make_job(url="https://example.com/rejetee")
    db.save(rejected_job, filter_reason="title:out_of_scope")
    # Another user's ratings do not measure the owner.
    db.record_rating(rejected_job.id, 5, user_id=other.id)
    return str(tmp_path / "prod.db"), notes




def test_load_export_ignores_columns_the_local_schema_lacks(tmp_path):
    db = Database(str(tmp_path / "locale.db"))
    line = {"id": "abc", "source": "greenhouse", "url": "https://x/1",
             "title": "T", "first_seen": "2026-09-21T00:00:00+00:00",
             "last_seen": "2026-09-21T00:00:00+00:00",
             "colonne_d_un_autre_lot": 3}

    load_export(db, [line])

    assert db.get_by_id("abc").title == "T"


class StubLLM:
    def __init__(self):
        self.annotated, self.refined = [], []

    async def annotate_job(self, job):
        self.annotated.append(job.id)
        family = job.title.split()[0]
        return Annotation(summary="s", language_required="en",
                          role_family=family, technologies=["Python"],
                          sectors=[]), Usage()

    async def refine_job(self, job, *, profile_text, liked, disliked, language=None):
        self.refined.append(job.id)
        # No leak of the ratings into the prompt: that is what is being
        # measured.
        assert liked == [] and disliked == []
        good = job.role_family == "data_eng"
        return Refinement(growth=90 if good else 20, stack=80,
                          passion=0), Usage()




