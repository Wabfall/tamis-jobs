from src.geo import city_key, infer_country


def test_infers_country_from_trailing_country_name():
    assert infer_country("Paris, France") == "FR"


def test_infers_country_from_uk_nation_names():
    assert infer_country("London, England") == "GB"


def test_infers_country_from_known_city_alone():
    assert infer_country("Barcelona") == "ES"


def test_returns_none_for_unknown_location():
    assert infer_country("Somewhere, Atlantis") is None


def test_is_case_and_space_insensitive():
    assert infer_country("  BERLIN,  germany ") == "DE"


def test_city_key_strips_country_and_lowercases():
    assert city_key("Barcelona, Spain") == "barcelona"


def test_city_key_normalises_accents():
    assert city_key("Zürich, Switzerland") == "zurich"


def test_city_key_returns_none_when_empty():
    assert city_key("") is None


def test_remote_is_not_a_city():
    assert city_key("Remote") is None


def test_parenthetical_annotation_does_not_hide_the_country():
    assert infer_country("Toulon, France (Hybrid)") == "FR"


def test_dash_separated_region_is_split():
    assert city_key("Remote - Europe") is None


def test_infer_country_handles_empty_string():
    assert infer_country("") is None


def test_multi_level_location_still_resolves():
    assert infer_country("Barcelona, Catalonia, Spain") == "ES"


def test_every_country_code_is_valid_iso2():
    """Guards the hand-maintained tables against typos as they grow."""
    from src.geo import _CITY_COUNTRY, _COUNTRY_NAMES

    for code in list(_COUNTRY_NAMES.values()) + list(_CITY_COUNTRY.values()):
        assert len(code) == 2 and code.isupper(), f"invalid ISO2: {code!r}"


def test_non_european_countries_are_recognised_not_unknown():
    """Unrecognised countries slip past the filter when a job is flagged remote."""
    assert infer_country("Australia") == "AU"
    assert infer_country("Mexico") == "MX"
    assert infer_country("Sydney, Australia") == "AU"


def test_ashby_style_country_prefix_is_recognised():
    """Snowflake publishes 'US-WA-Bellevue', 'GB-London', 'DE-Berlin-Trion':
    without reading the prefix, these jobs passed the country filter."""
    assert infer_country("US-WA-Bellevue") == "US"
    assert infer_country("GB-London") == "GB"
    assert infer_country("DE-Berlin-Trion Court") == "DE"


def test_a_leading_two_letter_word_is_not_mistaken_for_a_country():
    assert infer_country("Le Mans, France") == "FR"
    assert infer_country("SF-Bay Area") is None


def test_major_american_cities_are_recognised_so_they_can_be_rejected():
    for city in ["Mountain View", "New York City", "Palo Alto", "Seattle",
                  "Menlo Park", "San Jose", "Redmond"]:
        assert infer_country(city) == "US", city


class TestFrenchMetroAliases:
    """A Paris business district is Paris, economically.

    Measured on 2026-09-11 over 537 French openings: 215 named a place geo
    recognised but finance.cities did not, and 91 of those were Île-de-France
    under another name. Left unmapped, the disposable-income estimate is
    incomputable and the money axis is silently redistributed.
    """

    def test_paris_communes_and_departments_resolve_to_paris(self):
        from src.geo import city_key
        for place in ("Courbevoie", "Levallois-Perret", "Puteaux",
                      "Issy-les-Moulineaux", "Hauts-de-Seine", "Île-de-France",
                      "Boulogne-Billancourt", "La Défense"):
            assert city_key(place) == "paris", place

    def test_departments_resolve_to_their_main_city(self):
        from src.geo import city_key
        assert city_key("Nord") == "lille"
        assert city_key("Haute-Garonne") == "toulouse"
        assert city_key("Loire-Atlantique") == "nantes"
        assert city_key("Gironde") == "bordeaux"

    def test_suburbs_resolve_to_their_main_city(self):
        from src.geo import city_key
        assert city_key("Villeneuve-d'Ascq") == "lille"
        assert city_key("Balma") == "toulouse"
        assert city_key("Villeurbanne") == "lyon"

    def test_a_city_that_is_its_own_market_is_left_alone(self):
        from src.geo import city_key
        assert city_key("Paris") == "paris"
        assert city_key("Bordeaux") == "bordeaux"
        assert city_key("Barcelona") == "barcelona"
        assert city_key("Berlin") == "berlin"


class TestPlacesWrittenWithoutPunctuation:
    """A place spelled out should not depend on the punctuation around it.

    Splitting on commas alone lost anything glued to the name. Measured on
    2026-09-11 against a France-only target: "Hybrid Paris" was treated as an
    unknown country and reached the digest as a location-less offer, while
    "San Francisco HQ", "New York City Office" and "Strava SF" cleared the
    country filter because they were flagged remote.
    """

    def test_a_french_place_glued_to_another_word_is_france(self):
        from src.geo import infer_country
        assert infer_country("Hybrid Paris") == "FR"

    def test_french_communes_are_france_even_when_only_aliased(self):
        from src.geo import infer_country
        assert infer_country("Courbevoie") == "FR"
        assert infer_country("Levallois-Perret") == "FR"

    def test_american_offices_are_recognised_so_they_can_be_refused(self):
        from src.geo import infer_country
        assert infer_country("San Francisco HQ") == "US"
        assert infer_country("New York City Office") == "US"
        assert infer_country("Strava SF") == "US"
        assert infer_country("Washington, DC") == "US"
        assert infer_country("Remote-Friendly (Travel Required) | San Francisco, CA") == "US"

    def test_canadian_places_too(self):
        from src.geo import infer_country
        assert infer_country("Toronto") == "CA"
        assert infer_country("Ontario - Remote") == "CA"

    def test_a_genuinely_placeless_remote_stays_unknown(self):
        """These are the ones a French resident can actually take."""
        from src.geo import infer_country
        assert infer_country("Remote, Global") is None
        assert infer_country("Remote") is None
        assert infer_country("Europe") is None

    def test_european_inference_is_unchanged(self):
        from src.geo import infer_country
        assert infer_country("Paris, France") == "FR"
        assert infer_country("Barcelona") == "ES"
        assert infer_country("Berlin") == "DE"
        assert infer_country("Amsterdam") == "NL"
        assert infer_country("London") == "GB"


def test_a_country_written_inside_parentheses_is_still_read():
    """`_normalise` drops parenthesised text, which is right for naming a city
    and wrong for guessing a country: "Remote (United States)" became plain
    "remote". filters.py already worked around it with a hardcoded list of
    regions; the inference now reads the raw string as well."""
    from src.geo import infer_country
    assert infer_country("Remote (United States)") == "US"


def test_a_parenthesised_note_does_not_hide_a_french_city():
    from src.geo import infer_country
    assert infer_country("Paris (Remote)") == "FR"
