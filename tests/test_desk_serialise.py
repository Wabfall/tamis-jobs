"""The shape of the JSON is the only contract between the server and the page.

Tested here, a forgotten field shows up in a three-line test rather than in an
empty browser column.
"""
from datetime import datetime, timezone

from src.desk.serialise import board_row, job_detail, region_menu
from src.models import Verdict
from tests.conftest import make_job


def test_a_row_carries_what_the_list_shows():
    job = make_job(
        title="Analytics Engineer", company="Decathlon",
        location="Villeneuve-d'Ascq", score=84, tier="A",
        salary_min=50000, salary_max=62000,
    )
    job.score_growth, job.score_stack = 75, 85
    job.work_mode = "hybrid"
    job.seniority_fit = "match"

    row = board_row(job, Verdict(None, "up", ["boite"], None), None)

    assert row["id"] == job.id
    assert row["title"] == "Analytics Engineer"
    assert row["company"] == "Decathlon"
    assert row["score"] == 84
    assert row["tier"] == "A"
    assert row["salary_min"] == 50000
    assert row["work_mode"] == "hybrid"
    assert row["seniority_fit"] == "match"
    assert row["vote"] == "up"
    assert row["reasons"] == ["boite"]
    assert row["status"] is None


ANGERS_50 = {"place": "fr:city:angers", "radius_km": 50, "bonus": 10,
             "excluded": False}
BRETAGNE = {"place": "fr:region:bretagne", "radius_km": 0, "bonus": 5,
            "excluded": False}


def test_a_row_says_which_of_the_readers_zones_holds_it():
    """The Region filter speaks the reader's geography: their zones, then the
    countries outside them. It used to be the owner's four classes, which
    filed a Madrid offer under "rest of France" for every account."""
    nothing = Verdict(None, None, [], None)
    zones = [ANGERS_50, BRETAGNE]

    def region(**kwargs):
        return board_row(make_job(score=60, **kwargs), nothing, None,
                         zones)["region"]

    assert region(location="Angers") == "zone:fr:city:angers"
    assert region(location="Rennes") == "zone:fr:region:bretagne"
    assert region(location="Lyon") == "country:fr"
    assert region(location="Madrid", country="ES") == "country:es"


def test_without_zones_an_offer_falls_in_its_country():
    nothing = Verdict(None, None, [], None)
    assert board_row(make_job(location="Nantes", score=60),
                     nothing, None)["region"] == "country:fr"


def test_the_region_menu_lists_zones_then_countries_then_no_place():
    keys = ["zone:fr:city:angers", "zone:fr:city:angers", "country:fr",
            "country:es", "country:es", "remote"]
    menu = region_menu(keys, [ANGERS_50, BRETAGNE], "fr")
    assert [m["value"] for m in menu] == [
        "zone:fr:city:angers", "country:es", "country:fr", "remote"]
    labels = {m["value"]: m["label"] for m in menu}
    assert labels["zone:fr:city:angers"] == "Angers (49) + 50 km"
    assert labels["country:fr"] == "France, hors de tes zones"
    assert labels["country:es"] == "Espagne"
    assert [m["count"] for m in menu] == [2, 2, 1, 1]


def test_a_row_carries_the_mission_terms():
    job = make_job(score=67, contract="contractor")
    job.tjm_min, job.tjm_max = 400, 500
    job.duration_months, job.renewable = 12, True

    row = board_row(job, Verdict(None, None, [], None), None)

    assert row["contract"] == "contractor"
    assert (row["tjm_min"], row["tjm_max"]) == (400, 500)
    assert row["duration_months"] == 12
    assert row["renewable"] is True


def test_dates_are_plain_days_not_timestamps():
    job = make_job(score=60, posted_at=datetime(2026, 8, 25, 14, 30,
                                                tzinfo=timezone.utc))
    job.first_seen = datetime(2026, 9, 9, 8, 0, tzinfo=timezone.utc)
    job.last_seen = datetime(2026, 9, 18, 6, 0, tzinfo=timezone.utc)

    row = board_row(job, Verdict(None, None, [], None), None)

    assert row["posted_at"] == "2026-08-25"
    assert row["first_seen"] == "2026-09-09"
    assert row["last_seen"] == "2026-09-18"


def test_a_missing_date_stays_null():
    row = board_row(make_job(score=60, posted_at=None),
                    Verdict(None, None, [], None), None)
    assert row["posted_at"] is None


def test_a_row_stays_light():
    """250 KB for 1340 rows: the summary and the risks arrive when a row is
    opened, not in the list."""
    job = make_job(score=60)
    job.summary = "x" * 400
    job.risks = ["une reserve"]
    job.missing_skills = ["dbt"]

    row = board_row(job, Verdict(None, None, [], None), None)

    assert "summary" not in row
    assert "risks" not in row
    assert "missing_skills" not in row


def test_the_detail_carries_what_the_panel_shows():
    job = make_job(score=60)
    job.summary = "Un resume."
    job.risks = ["stack a moitie legacy"]
    job.missing_skills = ["Databricks", "Airflow"]

    detail = job_detail(job)

    assert detail["id"] == job.id
    assert detail["summary"] == "Un resume."
    assert detail["risks"] == ["stack a moitie legacy"]
    assert detail["missing_skills"] == ["Databricks", "Airflow"]
    assert detail["description_partial"] is False


def test_a_posting_that_names_no_place_is_remote():
    """The one value that does not come from a place."""
    assert board_row(make_job(location="", remote=True, score=60),
                     Verdict(None, None, [], None), None)["region"] == "remote"


def test_the_row_keys_are_the_contract_and_do_not_drift():
    """The page reads these keys by name. A rename, an omission or an extra key
    passes all the other tests and only shows in an empty browser column: it is
    here, and nowhere else, that the list is settled."""
    assert set(board_row(make_job(score=60),
                         Verdict(None, None, [], None), None)) == {
        "id", "url", "title", "company", "location", "region", "source",
        "contract", "tier", "theme", "score", "score_growth", "score_passion",
        "score_stack", "score_money", "score_housing", "salary_min",
        "salary_max", "salary_is_estimated", "tjm_min", "tjm_max",
        "duration_months", "renewable", "work_mode", "remote",
        "seniority_fit", "posted_at", "first_seen", "last_seen", "alerted",
        "vote", "rating", "reasons", "comment", "status",
    }


def test_the_detail_keys_are_the_contract_too():
    assert set(job_detail(make_job(score=60))) == {
        "id", "summary", "risks", "missing_skills", "description_partial",
        "language_required", "housing_note",
    }


def test_an_offer_the_model_has_not_enriched_still_serialises():
    """A job without a summary or risks is not an exception: it is the state of
    every job before it goes through the model. The panel must open on it
    without anything missing."""
    detail = job_detail(make_job(score=60))

    assert detail["summary"] is None
    assert detail["risks"] == []
    assert detail["missing_skills"] == []
    assert detail["language_required"] is None
    assert detail["housing_note"] is None


def test_a_row_carries_its_rating_and_its_sentence():
    job = make_job(score=84)

    row = board_row(job, Verdict(2, "down", ["esn"], "Regie."), None)

    assert row["rating"] == 2
    assert row["comment"] == "Regie."
    assert row["vote"] == "down"
    assert row["reasons"] == ["esn"]


def test_a_row_judged_before_the_scale_has_no_rating():
    """Earlier verdicts were not migrated: the page must be able to display
    them for what they are."""
    job = make_job(score=84)

    row = board_row(job, Verdict(None, "up", [], None), None)

    assert row["rating"] is None
    assert row["vote"] == "up"
