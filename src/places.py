"""The gazetteer: where an offer is, and which zones cover it.

Read once, from `config/geo/places_*.csv` (built by `scripts/build_places.py`):
for France, the regions, the departments and the towns of more than 2,000
inhabitants, with their coordinates; for Spain and Italy, the regions and the
big cities, for the interface. Place names are data, in French as the sources
write them.

A place has a stable id, `<country>:<kind>:<name>`: `fr:city:angers`,
`fr:dept:44`, `fr:region:bretagne`, `fr:country:fr`. That is what the
expectations store (`zones`), not a free name.

A zone is `{place, radius_km, bonus, excluded}`. Several zones can cover the
same offer — Angers is in the "Angers" zone and in the "Pays de la Loire" zone
—: **the most precise decides**. A city before its department, a department
before its region, a region before the country. That is what translates the old
scales without loss: "western France 18, province 5, Île-de-France 0" becomes
"France 5, Bretagne 18..., Île-de-France 0", and Île-de-France, more precise
than France, keeps its zero.

The counterpart of `preferences.region_of`, which stays for the `config.yml`
path and to translate old documents.
"""
import csv
import math
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.geo import _COUNTRY_NAMES
from src.i18n import N_, gettext
from src.taxonomy import fold

_DIR = Path(os.getenv("PLACES_DIR",
                      Path(__file__).resolve().parents[1] / "config" / "geo"))

KINDS = ("city", "dept", "region", "country")
MAX_RADIUS_KM = 200

# The area lent to each kind of place, in km², to settle between two zones
# covering the same offer. Orders of magnitude, not measurements: a French
# department is 6,000 km² on average, a region 40,000. A 40 km circle (5,000
# km²) is therefore more precise than a department, a 160 km circle (80,000
# km²) less so than a region.
_AREA = {"dept": 6_000, "region": 40_000, "country": 550_000}


@dataclass(frozen=True)
class Place:
    id: str
    kind: str
    name: str
    country: str
    dept: str = ""
    region: str = ""
    lat: float | None = None
    lon: float | None = None
    population: int = 0
    aliases: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """"Angers (49)", "Loire-Atlantique (44)", "Bretagne", "Madrid
        (Espagne)": what the page shows (see `display` for the country in the
        reader's language)."""
        if self.country != "FR" and self.kind != "country":
            country_entry = PLACES.get(f"{self.country.lower()}:country:{self.country.lower()}")
            return f"{self.name} ({country_entry.name if country_entry else self.country})"
        if self.kind in ("city", "dept"):
            return f"{self.name} ({self.dept})"
        return self.name

    @property
    def metropolitan(self) -> bool:
        """Outside the overseas territories: tells Saint-Denis (93) from
        Saint-Denis (974)."""
        return not self.dept.startswith("97")

    def display(self, language: str | None = None) -> str:
        """`label`, with the country named in `language`."""
        if self.country != "FR" and self.kind != "country":
            return f"{self.name} ({country_name(self.country, language)})"
        if self.kind == "country":
            return country_name(self.country, language)
        return self.label

    def to_dict(self, language: str | None = None) -> dict:
        return {"id": self.id, "kind": self.kind,
                "label": self.display(language),
                "name": self.name, "country": self.country,
                "dept": self.dept,
                "region_label": PLACES[self.region].name if self.region in PLACES else "",
                "country_label": country_name(self.country, language)}


def _row(row: dict) -> Place:
    return Place(
        id=row["id"], kind=row["kind"], name=row["name"],
        country=row["country"], dept=row["dept"], region=row["region"],
        lat=float(row["lat"]) if row["lat"] else None,
        lon=float(row["lon"]) if row["lon"] else None,
        population=int(row["population"] or 0),
        aliases=tuple(a for a in row["aliases"].split("|") if a))


def _load(directory: Path) -> dict[str, Place]:
    out: dict[str, Place] = {}
    for path in sorted(directory.glob("places_*.csv")):
        with path.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                place = _row(row)
                if place.kind not in KINDS:
                    raise ValueError(f"{path.name}: unknown kind {place.kind!r}")
                out[place.id] = place
    return out


PLACES: dict[str, Place] = _load(_DIR)


def key(text) -> str:
    """The compared form of a place name: folded, hyphens and apostrophes as
    spaces, "St" and "Ste" spelled out."""
    folded = re.sub(r"[-'’`.]", " ", fold(text))
    folded = re.sub(r"\bste\b", "sainte", re.sub(r"\bst\b", "saint", folded))
    return " ".join(folded.split())


def _index(places, *, aliases: bool) -> dict[str, list[Place]]:
    index: dict[str, list[Place]] = {}
    for place in places.values():
        for name in (place.aliases if aliases else (place.name,)):
            index.setdefault(key(name), []).append(place)
    return index


# Two indexes: real names, then aliases (LinkedIn codes, short names, former
# regions). A real name always wins: "Loire" is the department, not an alias of
# Loire-Authion.
_NAMES = _index(PLACES, aliases=False)
_ALIASES = _index(PLACES, aliases=True)


def _lookup(part: str) -> list[Place] | None:
    """The places a piece of text names exactly.

    A two-letter real name is not read as a place, only an intended alias
    ("a8", "fr") is: otherwise "Remote, EU" would be the town of Eu.
    """
    if len(part) >= 3 and part in _NAMES:
        named = _NAMES[part]
        # A city whose short name is the alias of another city is its namesake,
        # and `_pick` settles: "Saint-Ouen" names Saint-Ouen-sur-Seine (93,
        # 53,000 inhabitants) first, not the Saint-Ouen of Loir-et-Cher (3,000)
        # — measured on 2026-10-09, which gave it the western France bonus.
        # Against a department or a region, the real name keeps priority:
        # "Loire" stays the department.
        cities = [p for p in _ALIASES.get(part, []) if p.kind == "city"
                  and p not in named]
        if cities and all(p.kind == "city" for p in named):
            return named + cities
        return named
    return _ALIASES.get(part)
# The countries the gazetteer does not describe, recognised so as not to read
# "Paris, Texas, United States" as Paris.
_FOREIGN = {key(foreign_name): code for foreign_name, code in _COUNTRY_NAMES.items()}
_DEPT_CODE = re.compile(r"^(\d{2}|2[ab]|97\d)$")
_POSTCODE = re.compile(r"\b\d{5}\b")
# When scanning a text without separators, names too short or too common to be
# read as a place. "eu" is a town in Seine-Maritime and a "Remote, EU";
# "centre" a region and a town centre.
_SCAN_MIN = 4
_SCAN_STOP = {"centre", "nord", "france", "remote", "europe", "sud", "ouest",
              "est", "grand est"}
_SCAN_MAX_WORDS = 6
_SPLIT = re.compile(r"[,;/|()]|\s[-–—]\s")


# The countries the gazetteer describes, by their English name: the CSV
# names are French data ("Espagne"), translated at display time.
COUNTRY_NAMES = {"FR": N_("France"), "ES": N_("Spain"), "IT": N_("Italy"),
                 "GB": N_("United Kingdom"), "DE": N_("Germany"),
                 "NL": N_("Netherlands"), "BE": N_("Belgium"),
                 "PT": N_("Portugal")}


def country_name(code: str, language: str | None = None) -> str:
    """A country's name in `language` (the default language if None)."""
    if code in COUNTRY_NAMES:
        return gettext(language, COUNTRY_NAMES[code])
    return country_place(code).name


def country_place(code: str) -> Place:
    """The "country" place, described by the gazetteer or not."""
    code = (code or "").upper()
    return PLACES.get(f"{code.lower()}:country:{code.lower()}") or Place(
        id=f"{code.lower()}:country:{code.lower()}", kind="country",
        name=code, country=code)


def _specificity(place: Place) -> int:
    return KINDS.index(place.kind)


def _pick(candidates: list[Place], context: list[Place]) -> Place:
    """Among namesakes, the one the rest of the text designates; failing that
    the mainland one, then the most populated."""
    def coherent(p: Place) -> int:
        return sum(1 for c in context if c is not p and (
            (c.kind == "country" and c.country == p.country)
            or (c.kind == "region" and c.id == p.region)
            or (c.kind == "dept" and c.dept == p.dept)))
    return max(candidates, key=lambda p: (coherent(p), p.metropolitan,
                                          -_specificity(p), p.population))


def _scan(text: str) -> list[list[Place]]:
    """The place names contained in a text, the longest first."""
    words = text.split()
    found = []
    taken = [False] * len(words)
    for n in range(min(_SCAN_MAX_WORDS, len(words)), 0, -1):
        for i in range(len(words) - n + 1):
            if any(taken[i:i + n]):
                continue
            gram = " ".join(words[i:i + n])
            if len(gram) < _SCAN_MIN or gram in _SCAN_STOP or gram not in _NAMES:
                continue
            # "New Orleans" is not the Loiret.
            if i > 0 and words[i - 1] == "new":
                continue
            found.append(_NAMES[gram])
            taken[i:i + n] = [True] * n
    return found


@lru_cache(maxsize=20_000)
def locate(text: str) -> Place | None:
    """The most precise place a text names, or None.

    The text is cut at its commas ("Nantes, Pays de la Loire, France"); each
    piece is looked up as is among names and aliases, then, if none is, the
    whole text is scanned for a name ("Teletravail partiel a Nantes") — real
    names only, not aliases, too short for free text. A foreign country named
    sets aside French namesakes.
    """
    parts = [key(_POSTCODE.sub(" ", p)) for p in _SPLIT.split(text or "")]
    parts = [p for p in parts if p]
    groups: list[list[Place]] = []
    foreign = None
    for part in parts:
        matched = _lookup(part)
        if matched:
            groups.append(matched)
        elif _DEPT_CODE.match(part) and f"fr:dept:{part}" in PLACES:
            groups.append([PLACES[f"fr:dept:{part}"]])
        elif part in _FOREIGN and _FOREIGN[part] not in {"FR", "ES", "IT"}:
            foreign = _FOREIGN[part]
    if foreign:
        return country_place(foreign)
    if not groups:
        groups = _scan(key(_POSTCODE.sub(" ", text or "")))
    if not groups:
        return None
    # A group's context is all the others' candidates: "La Reunion" is both a
    # region and a department, and yet does designate Saint-Denis (974).
    chosen = [_pick(g, [p for other in groups if other is not g for p in other])
              for g in groups]
    # The country named, if there is one, wins over a namesake elsewhere.
    named_countries = {p.country for p in chosen if p.kind == "country"}
    if named_countries:
        chosen = [p for p in chosen if p.country in named_countries] or chosen
    return min(chosen, key=_specificity)


# An ad that names no place: the same rule as `preferences._NOWHERE`. "France"
# alone is a national offer.
_NOWHERE = re.compile(r"^\s*(remote|t[ée]l[ée]travail|france|full remote|-)?\s*$", re.I)


def job_place(job) -> Place | None:
    """Where the offer is lived, or None if it names no place.

    Like `preferences.region_of`: only the first city of a multi-site ad
    counts. A place the gazetteer does not know is taken as the offer's country
    (France by default, the collection's): it then only touches "country"
    zones, as it only touched the "province" bonus. A place of another country
    than the offer's is also brought back to that country: the country comes
    from the source, more reliable than a city's name.
    """
    loc = (job.location or "").split(";")[0].strip()
    if _NOWHERE.match(loc):
        return None
    country_code = (getattr(job, "country", None) or "FR").upper()
    place = locate(loc)
    if place is None or place.country != country_code:
        return country_place(country_code)
    return place


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def covers(zone: dict, place: Place) -> bool:
    """Does the zone contain this place?

    A place less precise than the zone is never in it: a "Bretagne" offer is
    not in the 100 km circle around Rennes, for lack of knowing where.
    """
    centre = PLACES.get(zone["place"])
    if centre is None:
        return False
    if centre.kind == "country":
        return place.country == centre.country
    if centre.kind == "region":
        return place.region == centre.id
    if centre.kind == "dept":
        return place.kind in ("city", "dept") and place.dept == centre.dept
    if place.kind != "city":
        return False
    radius = zone.get("radius_km") or 0
    if radius == 0:
        return place.id == centre.id
    return haversine_km(centre.lat, centre.lon, place.lat, place.lon) <= radius


def area(zone: dict) -> float:
    """The area lent to a zone: the smaller, the more precise. A city without a
    radius is worth zero."""
    centre = PLACES[zone["place"]]
    if centre.kind == "city":
        return math.pi * (zone.get("radius_km") or 0) ** 2
    return _AREA[centre.kind]


def zone_match(job, zones) -> dict | None:
    """The zone that decides for this offer: the most precise of those covering
    it, or None (offer without a place, or outside every zone).

    At equal precision, the biggest bonus, and an excluded zone last: two
    overlapping circles must not exclude what one of them wants.
    """
    place = job_place(job)
    if place is None:
        return None
    covering = [z for z in zones or [] if covers(z, place)]
    if not covering:
        return None
    return min(covering, key=lambda z: (area(z), bool(z.get("excluded")),
                                          -(z.get("bonus") or 0)))


def search(query: str, limit: int = 10, countries=None, kinds=None) -> list[Place]:
    """The places one of whose names starts with the input, for autocompletion.

    Exact names first, then name starts, then the start of a word of the name;
    at equal rank regions and departments before cities, then the most
    populated.
    """
    q = key(query)
    if len(q) < 2:
        return []
    scored = []
    for place in PLACES.values():
        if countries and place.country not in countries:
            continue
        if kinds and place.kind not in kinds:
            continue
        rank = None
        names = (place.name, *place.aliases)
        if place.kind == "dept":
            names += (place.dept,)
        if place.kind == "country":
            names += (place.country,)
        for name in names:
            k = key(name)
            if k == q:
                rank = 0
            elif k.startswith(q):
                rank = 1 if rank is None else min(rank, 1)
            elif f" {q}" in f" {k}":
                rank = 2 if rank is None else min(rank, 2)
        if rank is not None:
            kind_rank = 0 if place.kind != "city" else 1
            scored.append(((rank, kind_rank, -place.population, place.name), place))
    scored.sort(key=lambda s: s[0])
    return [place for _, place in scored[:limit]]


# --- for collection (`src/search_plan.py`) -----------------------------------

@lru_cache(maxsize=512)
def cities_of(place_id: str) -> tuple[Place, ...]:
    """A place's cities, the most populated first: those of a country, a region
    or a department; a city only has itself. Only located cities (lat/lon)
    count: collection makes circles of them."""
    place = PLACES.get(place_id)
    if place is None:
        return ()
    if place.kind == "city":
        return (place,) if place.lat is not None else ()
    zone = {"place": place.id, "radius_km": 0}
    covered_cities = [p for p in PLACES.values()
                if p.kind == "city" and p.lat is not None and covers(zone, p)]
    return tuple(sorted(covered_cities, key=lambda p: (-p.population, p.id)))


def within(centre: Place, radius_km: float) -> tuple[Place, ...]:
    """The cities less than `radius_km` from a city, itself included."""
    return tuple(p for p in cities_of(f"{centre.country.lower()}:country:"
                                      f"{centre.country.lower()}")
                 if haversine_km(centre.lat, centre.lon, p.lat, p.lon) <= radius_km)


@lru_cache(maxsize=512)
def footprint(place_id: str) -> tuple[float, float, int] | None:
    """(lat, lon, radius in km) of the circle covering a place: the city and
    its zero radius, or, for a department or a region, the barycentre of its
    cities (weighted by population) and the distance to the farthest. None if
    the place has no located city."""
    cities = cities_of(place_id)
    if not cities:
        return None
    if PLACES[place_id].kind == "city":
        return cities[0].lat, cities[0].lon, 0
    weight = sum(max(v.population, 1) for v in cities)
    lat = sum(v.lat * max(v.population, 1) for v in cities) / weight
    lon = sum(v.lon * max(v.population, 1) for v in cities) / weight
    reach = max(haversine_km(lat, lon, v.lat, v.lon) for v in cities)
    return lat, lon, math.ceil(reach)
