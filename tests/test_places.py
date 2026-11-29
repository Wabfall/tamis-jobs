"""The geographic reference data and the zones (preferences schema 3)."""
import pytest

from src import places
from src.places import (PLACES, area, covers, haversine_km, job_place, locate,
                        search, zone_match)
from src.preferences import zone_points
from tests.conftest import make_job


# --- the reference data ------------------------------------------------------

def test_every_place_points_to_known_parents():
    """A town whose department or region is missing would be covered by no
    department or region zone."""
    for place in PLACES.values():
        if place.kind in ("city", "dept") and place.country == "FR":
            assert f"fr:dept:{place.dept.lower()}" in PLACES, place.id
        if place.kind != "country":
            assert place.region in PLACES, place.id
        if place.kind == "city":
            assert place.lat is not None and place.lon is not None, place.id


def test_france_spain_and_italy_are_described():
    assert {"fr:country:fr", "es:country:es", "it:country:it"} <= set(PLACES)
    assert PLACES["fr:city:angers"].dept == "49"
    assert PLACES["es:city:madrid"].region == "es:region:comunidad-de-madrid"
    assert sum(1 for p in PLACES.values() if p.kind == "city" and p.country == "FR") > 5000


def test_labels_say_where():
    assert PLACES["fr:city:angers"].label == "Angers (49)"
    assert PLACES["fr:dept:44"].label == "Loire-Atlantique (44)"
    assert PLACES["fr:region:bretagne"].label == "Bretagne"
    assert PLACES["it:city:milano"].label == "Milano (Italie)"


# --- locate ------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("Nantes, Pays de la Loire, France", "fr:city:nantes"),
    ("Saint-Herblain", "fr:city:saint-herblain"),
    ("Orvault, B5, FR", "fr:city:orvault"),
    ("Paris, A8, FR", "fr:city:paris"),
    ("75008 Paris", "fr:city:paris"),
    ("Télétravail partiel - Nantes (44)", "fr:city:nantes"),
    ("Finistère", "fr:dept:29"),
    ("(35)", "fr:dept:35"),
    ("Bretagne", "fr:region:bretagne"),
    ("Île-de-France", "fr:region:ile-de-france"),
    ("Rhône-Alpes", "fr:region:auvergne-rhone-alpes"),
    ("Sotteville", "fr:city:sotteville-les-rouen"),       # nom court derive
    ("Paris La Défense", "fr:city:puteaux"),
    ("Sophia Antipolis", "fr:city:valbonne"),
    ("St-Malo", "fr:city:saint-malo"),
    ("Milan, Italy", "it:city:milano"),
    ("Barcelone", "es:city:barcelona"),
])
def test_locate_finds_the_most_precise_place(text, expected):
    assert locate(text).id == expected


def test_homonyms_prefer_the_context_then_mainland_then_size():
    assert locate("Saint-Denis").id == "fr:city:saint-denis-93"
    assert locate("Saint-Denis, La Réunion").id == "fr:city:saint-denis-974"
    assert locate("Boulogne").id == "fr:city:boulogne-billancourt"
    assert locate("Boulogne-sur-Mer").id == "fr:city:boulogne-sur-mer"


def test_a_foreign_country_wins_over_a_french_homonym():
    assert locate("Paris, Texas, United States").kind == "country"
    assert locate("New Orleans, Louisiana, United States").country == "US"


def test_short_or_common_words_are_not_places():
    """"EU" is a town in Seine-Maritime, "centre" a region."""
    assert locate("Remote, EU") is None
    assert locate("Centre-ville") is None
    assert locate("New Orleans") is None


def test_job_place_follows_region_of_on_what_is_not_a_place():
    assert job_place(make_job(location="Remote")) is None
    assert job_place(make_job(location="")) is None
    assert job_place(make_job(location="France")) is None
    # An unknown place is taken as the job's country: it only touches "country"
    # zones, as it only touched the "provinces" bonus.
    assert job_place(make_job(location="Quelque part")).id == "fr:country:fr"
    # Only the first city of a multi-site ad counts.
    assert job_place(make_job(location="Lyon, France; Nantes, France")).id == \
        "fr:city:lyon"


def test_the_country_of_the_job_beats_a_homonym():
    job = make_job(location="Valencia", country="ES")
    assert job_place(job).id == "es:city:valencia"
    assert job_place(make_job(location="Valencia", country="FR")).id == \
        "fr:country:fr"


# --- zones -------------------------------------------------------------------

def test_haversine_nantes_rennes():
    nantes, rennes = PLACES["fr:city:nantes"], PLACES["fr:city:rennes"]
    assert 95 < haversine_km(nantes.lat, nantes.lon, rennes.lat, rennes.lon) < 110


def test_a_radius_covers_the_suburbs_and_not_further():
    nantes = {"place": "fr:city:nantes", "radius_km": 20}
    assert covers(nantes, PLACES["fr:city:saint-herblain"])
    assert not covers(nantes, PLACES["fr:city:angers"])
    assert not covers({"place": "fr:city:nantes"}, PLACES["fr:city:saint-herblain"])
    # A place less precise than the circle is not in it.
    assert not covers(nantes, PLACES["fr:dept:44"])


def test_departments_and_regions_cover_what_they_contain():
    assert covers({"place": "fr:dept:44"}, PLACES["fr:city:saint-herblain"])
    assert covers({"place": "fr:region:pays-de-la-loire"}, PLACES["fr:dept:44"])
    assert not covers({"place": "fr:dept:44"}, PLACES["fr:region:pays-de-la-loire"])
    assert covers({"place": "fr:country:fr"}, places.country_place("FR"))


def test_precision_orders_city_dept_region_country():
    zones = [{"place": "fr:country:fr"}, {"place": "fr:region:bretagne"},
             {"place": "fr:dept:35"}, {"place": "fr:city:rennes"}]
    assert [area(z) for z in zones] == sorted(area(z) for z in zones)[::-1]
    assert area({"place": "fr:city:rennes", "radius_km": 40}) < area({"place": "fr:dept:35"})
    assert area({"place": "fr:city:rennes", "radius_km": 160}) > \
        area({"place": "fr:region:bretagne"})


def test_the_most_precise_zone_decides():
    zones = [{"place": "fr:country:fr", "bonus": 5},
             {"place": "fr:region:pays-de-la-loire", "bonus": 18},
             {"place": "fr:region:ile-de-france", "bonus": 0},
             {"place": "fr:city:angers", "bonus": 22}]

    assert zone_points(make_job(location="Angers"), zones) == 22
    assert zone_points(make_job(location="Cholet"), zones) == 18
    assert zone_points(make_job(location="Paris"), zones) == 0
    assert zone_points(make_job(location="Lyon"), zones) == 5
    assert zone_match(make_job(location="Paris"), zones)["place"] == \
        "fr:region:ile-de-france"


def test_a_job_without_a_place_gets_the_remote_bonus():
    zones = [{"place": "fr:country:fr", "bonus": 5}]

    assert zone_points(make_job(location="Remote"), zones, 3) == 3
    assert zone_points(make_job(location="France"), zones) == 0


def test_an_excluded_zone_gives_no_points():
    zones = [{"place": "fr:region:bretagne", "bonus": 10, "excluded": True}]
    assert zone_points(make_job(location="Brest"), zones) == 0


def test_equal_precision_prefers_the_wanted_zone():
    """Two overlapping circles of the same radius: the one that wants the job
    wins over the one that excludes it."""
    zones = [{"place": "fr:city:nantes", "radius_km": 60, "excluded": True},
             {"place": "fr:city:angers", "radius_km": 60, "bonus": 7}]
    assert zone_match(make_job(location="Ancenis"), zones)["place"] == "fr:city:angers"


# --- autocomplete ------------------------------------------------------------

def test_search_puts_exact_names_and_areas_first():
    assert search("bretagne")[0].id == "fr:region:bretagne"
    assert search("Angers")[0].id == "fr:city:angers"
    assert search("loire")[0].id == "fr:dept:42"            # "Loire", exact
    assert [p.id for p in search("madrid")][:2] == \
        ["es:city:madrid", "es:region:comunidad-de-madrid"]


def test_search_needs_two_letters_and_is_bounded():
    assert search("a") == []
    assert len(search("sa", limit=7)) == 7
    assert all(p.country == "FR" for p in search("san", countries={"FR"}))


def test_a_short_name_that_aliases_a_bigger_city_goes_to_the_bigger_city():
    """Measured on 2026-10-09: "Saint-Ouen" went to Loir-et-Cher and took the
    greater-west bonus."""
    from src.places import locate
    assert locate("Saint-Ouen").id == "fr:city:saint-ouen-sur-seine"
    assert locate("Saint-Ouen, Centre-Val de Loire").id == "fr:city:saint-ouen"
    assert locate("Loire").kind == "dept"


def test_search_filters_type_before_applying_result_limit():
    cities = search("bretagne", limit=3, kinds={"city"})
    assert cities and all(p.kind == "city" for p in cities)
    assert len(cities) <= 3
    assert search("bretagne", limit=1, kinds={"region"})[0].id == "fr:region:bretagne"


def test_search_accepts_department_codes_and_country_codes():
    assert search("44", kinds={"dept"})[0].id == "fr:dept:44"
    assert search("FR", kinds={"country"})[0].id == "fr:country:fr"
