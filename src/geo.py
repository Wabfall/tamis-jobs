import re
import unicodedata

_COUNTRY_NAMES: dict[str, str] = {
    "france": "FR", "spain": "ES", "españa": "ES", "espagne": "ES",
    "portugal": "PT", "italy": "IT", "italia": "IT",
    "germany": "DE", "deutschland": "DE", "allemagne": "DE",
    "netherlands": "NL", "the netherlands": "NL", "holland": "NL",
    "belgium": "BE", "luxembourg": "LU", "switzerland": "CH", "suisse": "CH",
    "austria": "AT", "ireland": "IE", "denmark": "DK", "sweden": "SE",
    "norway": "NO", "finland": "FI", "estonia": "EE", "poland": "PL",
    "czech republic": "CZ", "czechia": "CZ", "greece": "GR", "croatia": "HR",
    "cyprus": "CY", "romania": "RO", "hungary": "HU", "lithuania": "LT",
    "latvia": "LV", "slovakia": "SK", "slovenia": "SI", "bulgaria": "BG",
    "united kingdom": "GB", "uk": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "northern ireland": "GB", "great britain": "GB",
    "united states": "US", "usa": "US", "us": "US", "u.s.": "US",
    "u.s.a.": "US", "united states of america": "US", "canada": "CA",
    # Outside Europe: present not to be targeted, but to be recognised and so
    # rejected. Without them infer_country returns None, and an offer marked
    # remote passes the country filter through the "unknown country" loophole.
    "australia": "AU", "new zealand": "NZ", "mexico": "MX", "brazil": "BR",
    "argentina": "AR", "chile": "CL", "colombia": "CO", "peru": "PE",
    "india": "IN", "singapore": "SG", "japan": "JP", "china": "CN",
    "south korea": "KR", "hong kong": "HK", "taiwan": "TW", "vietnam": "VN",
    "thailand": "TH", "malaysia": "MY", "indonesia": "ID", "philippines": "PH",
    "israel": "IL", "united arab emirates": "AE", "uae": "AE", "turkey": "TR",
    "south africa": "ZA", "nigeria": "NG", "kenya": "KE", "egypt": "EG",
    "ukraine": "UA", "russia": "RU",
}

# Major cities — used when the string carries no country.
_CITY_COUNTRY: dict[str, str] = {
    "paris": "FR", "lyon": "FR", "nantes": "FR", "bordeaux": "FR",
    "toulouse": "FR", "lille": "FR", "marseille": "FR", "montpellier": "FR",
    "barcelona": "ES", "madrid": "ES", "valencia": "ES", "malaga": "ES",
    "lisbon": "PT", "lisboa": "PT", "porto": "PT",
    "milan": "IT", "milano": "IT", "rome": "IT", "roma": "IT", "turin": "IT",
    "berlin": "DE", "munich": "DE", "munchen": "DE", "hamburg": "DE",
    "cologne": "DE", "frankfurt": "DE", "stuttgart": "DE",
    "amsterdam": "NL", "rotterdam": "NL", "utrecht": "NL", "eindhoven": "NL",
    "brussels": "BE", "bruxelles": "BE", "antwerp": "BE",
    "zurich": "CH", "geneva": "CH", "lausanne": "CH", "basel": "CH",
    "vienna": "AT", "wien": "AT",
    "dublin": "IE", "copenhagen": "DK", "kobenhavn": "DK",
    "stockholm": "SE", "gothenburg": "SE", "malmo": "SE",
    "oslo": "NO", "helsinki": "FI", "tallinn": "EE",
    "warsaw": "PL", "krakow": "PL", "prague": "CZ", "praha": "CZ",
    "athens": "GR", "zagreb": "HR", "bucharest": "RO", "budapest": "HU",
    "london": "GB", "manchester": "GB", "edinburgh": "GB", "cambridge": "GB",
    # Opened countries (2026-11-08, docs/sources-europe.md): the cities their
    # ads name without the country. Same list as config/geo/places_*.csv for
    # the big ones. Left out on purpose, as homonyms of a place the search
    # targets: Córdoba (Argentina), Münster and Mons (Munster in Alsace,
    # Mons-en-Barœul near Lille), Freiburg (Fribourg in Switzerland).
    "sevilla": "ES", "seville": "ES", "zaragoza": "ES", "bilbao": "ES",
    "alicante": "ES", "murcia": "ES", "palma": "ES", "vigo": "ES",
    "a coruna": "ES", "granada": "ES", "san sebastian": "ES",
    "donostia": "ES", "pamplona": "ES", "valladolid": "ES", "girona": "ES",
    "napoli": "IT", "naples": "IT", "torino": "IT", "bologna": "IT",
    "firenze": "IT", "florence": "IT", "genova": "IT", "genoa": "IT",
    "venezia": "IT", "venice": "IT", "verona": "IT", "padova": "IT",
    "bari": "IT", "palermo": "IT", "catania": "IT", "trieste": "IT",
    "bergamo": "IT", "brescia": "IT", "modena": "IT", "parma": "IT",
    "pisa": "IT", "trento": "IT",
    "birmingham": "GB", "leeds": "GB", "glasgow": "GB", "liverpool": "GB",
    "bristol": "GB", "sheffield": "GB", "newcastle upon tyne": "GB",
    "cardiff": "GB", "belfast": "GB", "oxford": "GB", "reading": "GB",
    "nottingham": "GB", "leicester": "GB", "brighton": "GB",
    "southampton": "GB", "milton keynes": "GB", "aberdeen": "GB",
    "koln": "DE", "koeln": "DE", "muenchen": "DE", "frankfurt am main": "DE",
    "dusseldorf": "DE", "duesseldorf": "DE", "leipzig": "DE",
    "dresden": "DE", "hannover": "DE", "nurnberg": "DE", "nuremberg": "DE",
    "dortmund": "DE", "essen": "DE", "bremen": "DE", "karlsruhe": "DE",
    "bonn": "DE", "mannheim": "DE", "heidelberg": "DE", "aachen": "DE",
    "potsdam": "DE",
    "den haag": "NL", "the hague": "NL", "groningen": "NL", "tilburg": "NL",
    "delft": "NL", "leiden": "NL", "haarlem": "NL", "nijmegen": "NL",
    "arnhem": "NL", "maastricht": "NL", "breda": "NL", "almere": "NL",
    "amersfoort": "NL", "den bosch": "NL", "zwolle": "NL", "enschede": "NL",
    "brussel": "BE", "antwerpen": "BE", "anvers": "BE", "gent": "BE",
    "ghent": "BE", "gand": "BE", "liege": "BE", "namur": "BE",
    "leuven": "BE", "louvain": "BE", "louvain-la-neuve": "BE",
    "charleroi": "BE", "mechelen": "BE", "brugge": "BE", "bruges": "BE",
    "hasselt": "BE", "wavre": "BE",
    "braga": "PT", "coimbra": "PT", "aveiro": "PT", "faro": "PT",
    "funchal": "PT", "setubal": "PT", "oeiras": "PT", "sintra": "PT",
    "matosinhos": "PT", "vila nova de gaia": "PT", "guimaraes": "PT",
    "leiria": "PT",
    "new york": "US", "new york city": "US", "san francisco": "US",
    "boston": "US", "austin": "US", "mountain view": "US", "palo alto": "US",
    "menlo park": "US", "seattle": "US", "redmond": "US", "san jose": "US",
    "sunnyvale": "US", "cupertino": "US", "san mateo": "US", "chicago": "US",
    "denver": "US", "atlanta": "US", "los angeles": "US", "bellevue": "US",
}

_NON_CITY_TOKENS = {"remote", "anywhere", "worldwide", "global", "flexible", "hybrid"}

# Codes boards write their own way, and their ISO 3166-1 alpha-2 form. `UK` is
# the costly case: it is not an ISO code — it is `GB` — but Ashby and
# SmartRecruiters return it as is from the employer's records. Measured on
# 2026-09-10: 8 British offers rejected as a foreign country although `GB` is
# in the target list.
_CODE_ALIASES = {
    "UK": "GB",
    "EL": "GR",   # European form for Greece
    "EN": "GB", "SCT": "GB", "WLS": "GB", "NIR": "GB",
    "UKI": "GB", "GBR": "GB", "FRA": "FR", "ESP": "ES", "DEU": "DE",
    "NLD": "NL", "BEL": "BE", "ITA": "IT", "PRT": "PT", "IRL": "IE",
    "CHE": "CH", "AUT": "AT", "SWE": "SE", "DNK": "DK", "NOR": "NO",
    "FIN": "FI", "POL": "PL", "CZE": "CZ", "LUX": "LU", "USA": "US",
}


def normalise_country(code: str | None) -> str | None:
    """The country code in its ISO alpha-2 form, or None.

    Any source copying a code from a board must go through here: the country
    filter compares with an ISO list, and an alias escaping it is a silent
    rejection, indistinguishable from an offer really outside the area.
    """
    if not isinstance(code, str):
        return None
    cleaned = code.strip().upper()
    if not cleaned:
        return None
    if cleaned in _CODE_ALIASES:
        return _CODE_ALIASES[cleaned]
    if len(cleaned) == 2:
        return cleaned
    # A label ("France", "United Kingdom") rather than a code.
    return infer_country(cleaned)


def _normalise(text: str) -> str:
    """Lowercase, strip accents and annotations, collapse whitespace.

    ATS location strings carry trailing noise — "Paris, France (Hybrid)",
    "Remote - Europe". Left in place it defeats the exact country match
    below, and an unmatched country means the job is silently filtered out.
    """
    without_notes = re.sub(r"\([^)]*\)", " ", text)
    dashes_as_separators = re.sub(r"\s+[-–—]\s+", ", ", without_notes)
    decomposed = unicodedata.normalize("NFKD", dashes_as_separators)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.lower().split())


_ISO2_PREFIX = re.compile(r"^([a-z]{2})-[a-z]", re.IGNORECASE)

# ISO2 codes accepted as a prefix. Restricted to the countries the project
# knows so that an "sf-bay area" is not read as a country code.
_KNOWN_ISO2 = None


def _known_iso2() -> set[str]:
    global _KNOWN_ISO2
    if _KNOWN_ISO2 is None:
        _KNOWN_ISO2 = set(_COUNTRY_NAMES.values()) | set(_CITY_COUNTRY.values())
    return _KNOWN_ISO2


def infer_country(location: str) -> str | None:
    """Best-effort ISO2 country code from a free-form location string."""
    if not location:
        return None

    # Ashby sometimes publishes "US-WA-Bellevue" or "GB-London": the country is
    # a prefix, and no country name appears elsewhere in the string.
    prefix = _ISO2_PREFIX.match(location.strip())
    if prefix and prefix.group(1).upper() in _known_iso2():
        return prefix.group(1).upper()

    norm = _normalise(location)
    parts = [p.strip() for p in norm.split(",") if p.strip()]

    # Country usually trails the string, so scan parts from the end.
    for part in reversed(parts):
        if part in _COUNTRY_NAMES:
            return _COUNTRY_NAMES[part]

    for part in parts:
        if part in _CITY_COUNTRY:
            return _CITY_COUNTRY[part]

    # `norm` lost the content between brackets: "Remote (United States)" is
    # reduced to "remote". That is intended to name a city, and wrong to guess
    # a country — filters.py already worked around the problem with a
    # hard-coded list of regions. So the raw string is examined too.
    return _scan_for_known_place(norm) or _scan_for_known_place(location.lower())


# Separators boards use instead of the comma, and words that stick to the place
# name without being part of it.
_EXTRA_SEPARATORS = re.compile(r"[|;/(),]+")

# Cities outside Europe that American boards name without ever writing the
# country. Without them, "Toronto" or "Dallas, TX" stay an unknown country, and
# an offer marked remote then crosses a country filter set to France alone. The
# list only serves to set aside: it need not be exhaustive, only cover what the
# configured boards publish.
_FOREIGN_CITIES = {
    "san francisco": "US", "sf": "US", "nyc": "US", "new york": "US", "new york city": "US",
    "seattle": "US", "austin": "US", "boston": "US", "chicago": "US",
    "denver": "US", "dallas": "US", "houston": "US", "atlanta": "US",
    "washington": "US", "los angeles": "US", "san diego": "US",
    "united states": "US", "usa": "US", "canada": "CA",
    "palo alto": "US", "mountain view": "US", "bellevue": "US",
    "toronto": "CA", "vancouver": "CA", "montreal": "CA", "ottawa": "CA",
    "ontario": "CA", "bengaluru": "IN", "bangalore": "IN", "hyderabad": "IN",
    "singapore": "SG", "sydney": "AU", "melbourne": "AU", "tokyo": "JP",
    "sao paulo": "BR", "mexico city": "MX", "tel aviv": "IL", "dubai": "AE",
}


def _scan_for_known_place(norm: str) -> str | None:
    """Looks for a known name anywhere in the string, not only at the start.

    Splitting on commas let through everything sticking to the name: measured
    on 2026-09-11, "Hybrid Paris" was treated as an unknown country and arrived
    in a France digest as an offer without a place, while "San Francisco HQ",
    "New York City Office" and "Strava SF" passed the country filter because
    they were marked remote. A place written in black and white must not depend
    on the punctuation around it.
    """
    chunks = [c.strip() for c in _EXTRA_SEPARATORS.split(norm) if c.strip()]
    for chunk in chunks:
        words = chunk.split()
        # Compound names first: "new york" before "york", otherwise a two-word
        # city gets lost behind its second word.
        for size in (3, 2, 1):
            for start in range(len(words) - size + 1):
                candidate = " ".join(words[start:start + size])
                if candidate in _COUNTRY_NAMES:
                    return _COUNTRY_NAMES[candidate]
                if candidate in _CITY_COUNTRY:
                    return _CITY_COUNTRY[candidate]
                if candidate in _FOREIGN_CITIES:
                    return _FOREIGN_CITIES[candidate]
                # A French town aliased to its central city is in France, even
                # if its own name is in no table.
                alias = _alias_for(candidate)
                if alias and alias in _CITY_COUNTRY:
                    return _CITY_COUNTRY[alias]
    return None


def is_known_city(city: str | None) -> bool:
    """Whether a city slug is one the project has data for."""
    return bool(city) and city in _CITY_COUNTRY


# Towns and departments without a housing market of their own: they share their
# central city's. Measured on 2026-09-11 on 537 French offers: 215 carried a
# recognised place missing from finance.cities, and 91 of them were
# Île-de-France under another name — Courbevoie, Levallois-Perret, Puteaux,
# Issy-les-Moulineaux, Hauts-de-Seine. These are Paris's business districts;
# inventing a distinct cost of living for them would be wrong, and leaving them
# unknown made the disposable income impossible to compute, so the money axis
# was silently redistributed.
_CITY_ALIASES = {
    # Ile-de-France: departments
    "ile-de-france": "paris", "hauts-de-seine": "paris", "val-de-marne": "paris",
    "seine-saint-denis": "paris", "yvelines": "paris", "essonne": "paris",
    "val-d'oise": "paris", "val-doise": "paris", "seine-et-marne": "paris",
    # Île-de-France: towns of the inner ring
    "courbevoie": "paris", "levallois-perret": "paris", "puteaux": "paris",
    "issy-les-moulineaux": "paris", "boulogne-billancourt": "paris",
    "velizy-villacoublay": "paris", "nanterre": "paris", "montrouge": "paris",
    "saint-ouen": "paris", "saint-ouen-sur-seine": "paris", "clichy": "paris",
    "neuilly-sur-seine": "paris", "ivry-sur-seine": "paris", "malakoff": "paris",
    "vincennes": "paris", "la defense": "paris", "saint-denis": "paris",
    "suresnes": "paris", "rueil-malmaison": "paris", "gennevilliers": "paris",
    "bagneux": "paris", "cergy": "paris", "massy": "paris",
    # Departments to their central city
    "nord": "lille", "gironde": "bordeaux", "haute-garonne": "toulouse",
    "loire-atlantique": "nantes", "rhone": "lyon", "bas-rhin": "strasbourg",
    "herault": "montpellier", "ille-et-vilaine": "rennes",
    "alpes-maritimes": "nice", "isere": "grenoble", "calvados": "caen",
    "sarthe": "le mans", "deux-sevres": "niort", "bouches-du-rhone": "marseille",
    "haute-savoie": "annecy", "loiret": "orleans",
    # Suburban towns to their central city
    "villeneuve-d'ascq": "lille", "villeneuve-dascq": "lille",
    "balma": "toulouse", "blagnac": "toulouse", "merignac": "bordeaux",
    "pessac": "bordeaux", "villeurbanne": "lyon", "ecully": "lyon",
    "saint-herblain": "nantes", "cesson-sevigne": "rennes",
    "noyelles les seclin": "lille", "lezennes": "lille",
    # Additions: towns and cities met by Free-Work and Welcome to the Jungle
    # that the first map had not seen.
    "idf": "paris", "region parisienne": "paris",
    "montreuil": "paris", "charenton-le-pont": "paris", "creteil": "paris",
    "versailles": "paris", "orsay": "paris", "saclay": "paris",
    "chatillon": "paris", "villejuif": "paris", "bois-colombes": "paris",
    "guyancourt": "paris", "rosny-sous-bois": "paris", "colombes": "paris",
    "moissy-cramayel": "paris", "roissy-en-france": "paris",
    "asnieres-sur-seine": "paris", "evry": "paris", "noisy-le-grand": "paris",
    "le kremlin-bicetre": "paris",
    "begles": "bordeaux", "labege": "toulouse",
    "roubaix": "lille", "marcq-en-baroeul": "lille",
    "gemenos": "marseille", "la ciotat": "marseille", "aubagne": "marseille",
    "cebazat": "clermont-ferrand", "voiron": "grenoble",
    "sophia antipolis": "nice", "valbonne": "nice",
    # Local names of the foreign cities `finance.cities` knows under their
    # English name: WTTJ writes the office as "Lisboa" or "München", and
    # without these the cost of living is missed as for the Paris suburbs.
    "oeiras": "lisbon", "sintra": "lisbon", "amadora": "lisbon",
    "vila nova de gaia": "porto", "matosinhos": "porto", "maia": "porto",
    "lisboa": "lisbon", "milano": "milan", "munchen": "munich",
    "muenchen": "munich", "bruxelles": "brussels", "brussel": "brussels",
    "wien": "vienna", "kobenhavn": "copenhagen", "praha": "prague",
    "warszawa": "warsaw", "geneve": "geneva", "zuerich": "zurich",
}


# A flattened index of the map above. Sources do not write a compound name the
# same way — "Levallois-Perret" here, "Ile de France" there,
# "Villeneuve-d'Ascq" elsewhere — and an entry written in a single form misses
# all the others. Flattening on both sides avoids listing every variant by
# hand, as "val-d'oise" and "val-doise" did.
_ALIAS_INDEX = {
    " ".join(alias_name.replace("-", " ").replace("'", " ").split()): target_city
    for alias_name, target_city in _CITY_ALIASES.items()
}


def _alias_for(name: str) -> str | None:
    """The central city of a town or a department, whatever punctuation the
    source wrote it with."""
    if not name:
        return None
    return _ALIAS_INDEX.get(" ".join(name.replace("-", " ").replace("'", " ").split()))


def city_key(location: str) -> str | None:
    """Normalised city slug, or None when the location names no city.

    Also brings a suburban town or a region back to the city whose market it
    shares: the city carries the rent and the taxation, and it is the one
    `finance.cities` knows.
    """
    if not location:
        return None
    norm = _normalise(location)
    parts = [p.strip() for p in norm.split(",") if p.strip()]
    if not parts:
        return None

    head = parts[0]
    if head in _NON_CITY_TOKENS:
        return None
    if head in _COUNTRY_NAMES:
        return None
    return _alias_for(head) or head
