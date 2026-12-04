"""The declared preferences, translated into score points.

The score could judge growth, stack, money, housing, seniority, the employer's
tier and a mission's terms. It could say nothing about the region, the banality
of a title, nor what makes a mission good rather than merely not bad.

This module knows neither the scorer nor the configuration: it receives an
offer and a scale, and returns points. `is_mission` is passed in by the caller
rather than computed here, so as not to duplicate the rule and not to import
`scorer`, which imports this module.
"""

import re
import unicodedata

from src import employers, places, taxonomy


def _fold(text: str) -> str:
    """Lowercase without accents.

    Places arrive in both spellings: the database holds "Finistere" and
    "Finistère", "Vendee" and "Vendée". The patterns below are written without
    accents once, and text is folded before comparing — otherwise every
    alternative must be doubled, and some get forgotten (measured on
    2026-09-18: finistere, vendee and fougeres never matched).
    """
    plain = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in plain if not unicodedata.combining(c)).lower()


# Brittany, Pays de la Loire, Normandy and Centre-Val de Loire: their cities,
# their suburbs and their departments. Suburbs count because ads name the town
# and not the metropolis — Saint-Herblain and Reze were "province" although
# they are Nantes.
#
# Bordeaux, Lyon and Toulouse are not in it: they were asked for in COLLECTION,
# which is a different question from the region bonus.
#
# Applied to text already folded by `_fold`, so without accents.
_GRAND_OUEST = re.compile(
    # Loire-Atlantique and its metropolis
    r"\b(nantes|saint[- ]herblain|reze|orvault|vertou|carquefou|coueron|"
    r"bouguenais|saint[- ]sebastien[- ]sur[- ]loire|sainte[- ]luce|ancenis|"
    r"saint[- ]nazaire|"
    # Ille-et-Vilaine and its metropolis
    r"rennes|cesson[- ]sevigne|bruz|chantepie|saint[- ]gregoire|pace|vitre|"
    r"fougeres|redon|saint[- ]malo|"
    # Maine-et-Loire, Mayenne, Sarthe, Vendee
    r"angers|beaucouze|avrille|trelaze|cholet|saumur|laval|le\s?mans|"
    r"la\s?roche[- ]sur[- ]yon|"
    # Bretagne ouest
    r"brest|quimper|lorient|vannes|saint[- ]brieuc|"
    # Normandie
    r"caen|herouville|rouen|mont[- ]saint[- ]aignan|sotteville|le\s?havre|"
    r"alencon|evreux|cherbourg|dieppe|lisieux|"
    # Centre-Val de Loire. "orleans" must not be preceded by "new": "New
    # Orleans, Louisiana" is in the corpus.
    r"tours|joue[- ]les[- ]tours|blois|chartres|bourges|(?<!new )orleans|"
    # Charente-Maritime and Deux-Sevres, attached to the west in practice
    r"niort|la\s?rochelle|"
    # Regions and departments
    r"pays de la loire|bretagne|normandie|centre[- ]val de loire|"
    r"loire[- ]atlantique|maine[- ]et[- ]loire|ille[- ]et[- ]vilaine|morbihan|"
    r"finistere|cotes[- ]d.armor|mayenne|sarthe|vendee|deux[- ]sevres|"
    r"charente[- ]maritime|calvados|manche|orne|seine[- ]maritime|eure|"
    r"indre[- ]et[- ]loire|loir[- ]et[- ]cher|loiret|eure[- ]et[- ]loir)\b")
# No "flers": there is one in the Orne and another in the Nord
# (Flers-en-Escrebieux), and the corpus holds the second.

# Paris, the inner and outer rings. "A8" is the region code carried by French
# LinkedIn ads.
_IDF = re.compile(
    r"\b(paris|[îi]le[- ]de[- ]france|idf|boulogne|levallois|clichy|nanterre|"
    r"saint[- ]ouen|montrouge|issy|courbevoie|puteaux|v[ée]lizy|guyancourt|"
    r"malakoff|neuilly|saint[- ]denis|la d[ée]fense|suresnes|montreuil|ivry|"
    r"bagneux|rueil|cergy|versailles|massy|orsay|saclay|noisy|cr[ée]teil|"
    r"aubervilliers|pantin|gennevilliers|asni[èe]res|colombes|antony|arcueil|"
    r"charenton|vincennes|saint[- ]mand[ée]|meudon|s[èe]vres|bois[- ]colombes)\b"
    r"|,\s*A8\b|\bA8,\s*FR\b", re.I)

# An ad that names no usable place.
_NOWHERE = re.compile(r"^\s*(remote|t[ée]l[ée]travail|france|full remote|-)?\s*$", re.I)

# "Senior", "Sr", "Confirme": the market's most banal title. Measured on
# 2026-09-18: 20 % of the corpus, but 34 % of the offers scoring >= 55.
_SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|confirm[ée]e?s?)\b", re.I)


def region_of(job) -> str:
    """grand_ouest | idf | province | remote — from the published location.

    The location wins over the `remote` flag: a remote offer announced in
    Bordeaux is lived in Bordeaux, and filing it as "remote" took away the
    province bonus it is entitled to. "remote" only stays for ads that name no
    place.
    """
    # An ad published in several cities separates them with a semicolon. Only
    # the first counts: "Bordeaux, France; Lyon, France; Nantes, France; Paris,
    # France" is a spread offer, not a western offer because Nantes is in third
    # position.
    loc = (job.location or "").split(";")[0].strip()
    folded = _fold(loc)
    if _GRAND_OUEST.search(folded):
        return "grand_ouest"
    if _IDF.search(loc):
        return "idf"
    if _NOWHERE.match(loc):
        return "remote"
    return "province"


# The four classes of `region_of`, as places of the gazetteer
# (`src/places.py`). Western France is `_GRAND_OUEST`'s: four whole regions,
# plus Charente-Maritime and Deux-Sevres, "attached to the west in practice".
# "province" is France, which the more precise classes split.
REGION_PLACES = {
    "grand_ouest": ("fr:region:bretagne", "fr:region:pays-de-la-loire",
                    "fr:region:normandie", "fr:region:centre-val-de-loire",
                    "fr:dept:17", "fr:dept:79"),
    "idf": ("fr:region:ile-de-france",),
    "province": ("fr:country:fr",),
}


def place_region(job) -> str:
    """`region_of`, read from the gazetteer rather than from the regexes.

    The expectations path (zones set): the same class as account no. 1's zones,
    so the same geography for its location bonus, its Paris scale and its
    western France ceiling. The gazetteer covers the towns the regexes forgot
    (Lannion, Saint-Cloud). An offer outside France is "province", as for
    `region_of`.
    """
    place = places.job_place(job)
    if place is None:
        return "remote"
    for label in ("grand_ouest", "idf"):
        if any(places.covers({"place": region_place}, place)
               for region_place in REGION_PLACES[label]):
            return label
    return "province"


def region_points(job, bonus) -> int:
    """Points added by region; a missing scale costs nothing."""
    return (bonus or {}).get(region_of(job), 0)


def city_points(job, bonus) -> int:
    """Soft city preferences, without excluding the other destinations."""
    location = _fold((job.location or "").split(";")[0])
    return max((points for city, points in (bonus or {}).items()
                if re.search(r"\b" + re.escape(_fold(city)) + r"\b", location)),
               default=0)


def zone_points(job, zones, remote_bonus: int = 0) -> int:
    """Location points from the user's zones: the counterpart, for schema 3 of
    expectations, of `region_points` + `city_points`.

    The most precise zone covering the offer gives its bonus
    (`places.zone_match`); an excluded zone gives none, the hard filter sets
    the offer aside. An offer that names no place gets `remote_bonus`, as it
    got `region_bonus["remote"]`.
    """
    if places.job_place(job) is None:
        return remote_bonus or 0
    zone = places.zone_match(job, zones)
    if zone is None or zone.get("excluded"):
        return 0
    return zone.get("bonus") or 0


# The level an offer targets, read from its title first: "Lead", "Staff",
# "Head"... are one notch above "Senior", as in `scorer.effective_seniority`.
# "Confirme" is the French market's intermediate level (2 to 5 years), not a
# synonym of senior. Lead (manages people: lead, head) and staff (senior
# individual contributor: staff, principal, architect) are two levels since
# 2026-12-04, as are internship and apprenticeship (work-study, alternance).
_LEAD_TITLE = re.compile(r"\b(head|lead)\b", re.I)
_STAFF_TITLE = re.compile(r"\b(staff|principal|distinguished|architecte?)\b", re.I)
_SENIOR_ONLY_TITLE = re.compile(r"\b(senior|sr\.?|exp[ée]riment[ée]e?s?)\b", re.I)
_MID_TITLE = re.compile(r"\b(confirm[ée]e?s?|mid[- ]level|intermediate)\b", re.I)
_JUNIOR_TITLE = re.compile(
    r"\b(junior|jr\.?|d[ée]butant[e]?s?|jeune dipl[ôo]m[ée]e?s?|graduate|trainee|entry[- ]level)\b",
    re.I)


_INTERNSHIP_TITLE = re.compile(
    r"\b(internships?|intern|stages?|stagiaires?|praktik(?:um|ant(?:in)?))\b", re.I)
# Working while studying: the French alternance, apprenticeships, the German
# Werkstudent.
_APPRENTICESHIP_TITLE = re.compile(
    r"\b(alternance|alternant(?:e)?s?|apprenticeships?|apprentices?|apprentis?|"
    r"apprenties?|apprentissage|working student|werkstudent(?:en|in)?)\b", re.I)


def levels_of(job) -> list[str]:
    """Every level the offer may target, most likely first; empty when nothing
    says.

    Usually one. Two when the title names both levels of a pair: "Stage ou
    alternance" is internship AND apprenticeship, "Staff / Lead Engineer" is
    staff AND lead. Filters and penalties then read the offer as acceptable
    if either level is.
    """
    title = job.title or ""
    found = [level for level, pattern in (("internship", _INTERNSHIP_TITLE),
                                          ("apprenticeship", _APPRENTICESHIP_TITLE))
             if pattern.search(title)]
    if found:
        return found
    found = [level for level, pattern in (("lead", _LEAD_TITLE), ("staff", _STAFF_TITLE))
             if pattern.search(title)]
    if found:
        return found
    if _SENIOR_ONLY_TITLE.search(title):
        return ["senior"]
    if _MID_TITLE.search(title):
        return ["confirme"]
    if _JUNIOR_TITLE.search(title):
        return ["junior"]
    years = getattr(job, "years_required", None)
    if years is None:
        return []
    if years < 2:
        return ["junior"]
    if years < 5:
        return ["confirme"]
    return ["senior"]


def level_of(job) -> str | None:
    """The most likely level of `levels_of`: internship | apprenticeship |
    junior | confirme | senior | lead | staff, or None when nothing says.

    The title decides; failing that, the years required read by annotation
    (0-1: junior, 2-4: confirme, 5 and more: senior — the bounds of
    `config/taxonomy.yaml › levels`). A "lead" or "staff" is never inferred
    from the years: ten years required do not make a management job.
    """
    levels = levels_of(job)
    return levels[0] if levels else None


def level_points(job, levels, penalty: int) -> int:
    """Points removed from an offer at a level the user does not target.

    No declared level, or a level the offer does not state: nothing. A penalty
    and not a filter: the level is guessed, and a guess must not set an offer
    aside for good. An offer naming two levels costs nothing if one is targeted.
    """
    if not levels or not penalty:
        return 0
    found = levels_of(job)
    if not found or any(level in levels for level in found):
        return 0
    return penalty


def liked_points(job, liked) -> int:
    """The bonus of the liked company matching the employer, or 0.

    Comparison by meaningful words (`employers.tokens`, which ignores "France",
    "SAS", "Group"...), at the start of the name: "Decathlon" recognises
    "Decathlon France" and "Decathlon Digital", not "Oxylane Decathlon".
    Several matches: the strongest.
    """
    if not liked:
        return 0
    words = employers.tokens(job.company or "")
    if not words:
        return 0
    return max((points for name, points in liked.items()
                if (key := employers.tokens(name)) and words[:len(key)] == key),
               default=0)


def company_followed(job, names) -> bool:
    """Whether the employer is one of `names`, matched as liked companies are
    (meaningful words, at the start of the name)."""
    words = employers.tokens(job.company or "")
    return bool(words) and any((key := employers.tokens(name)) and words[:len(key)] == key
                               for name in names or ())


def title_points(job, penalty) -> int:
    """Points to remove for a banal title; 0 if the title stands out."""
    if not penalty:
        return 0
    return penalty.get("senior", 0) if _SENIOR_TITLE.search(job.title or "") else 0


def role_points(job, penalty) -> int:
    """Points removed by job family.

    A family missing from the scale — and `None`, which is what the whole stock
    from before the backfill carries — costs nothing. The same doctrine as
    `work_mode_points`: a stammering model must not bury an offer, and a column
    not filled in yet must not sink a whole corpus.
    """
    if not penalty:
        return 0
    family = (job.role_family or "").lower()
    if family in penalty:
        return penalty[family]
    # A family the scale does not name yet takes the penalty of its original
    # family (`config/taxonomy.yaml`, `legacy`).
    return penalty.get(taxonomy.LEGACY.get(family, ""), 0)


# The relative experience rule of `years_points`, for juniors only (fewer than
# `JUNIOR_YEARS` declared): a stretch of up to two years is normal and free;
# from three, each missing year costs. Above, the absolute steps the form sets
# say it all — they were measured on a four-year profile.
JUNIOR_YEARS = 3
EXPERIENCE_STRETCH = 3
EXPERIENCE_GAP_POINTS = 6
EXPERIENCE_GAP_CAP = 36
# An ad that gives no number but says "Senior" asks, on the French market,
# about five years: for a junior that is the requirement read (`years_points`).
SENIOR_IMPLIED_YEARS = 5
_SENIOR_WORD = re.compile(r"\b(senior|sr|lead|staff|principal)\b", re.IGNORECASE)


def years_points(job, penalty, years_experience: int = 0) -> int:
    """Points removed by the years of experience required.

    Distinct from `title_points`, which hits the word "Senior" for its
    banality: here the real gap is what costs. A "Senior" asking for four years
    costs nothing, a "Senior" asking for ten costs full price. An ad that gives
    no number costs nothing — a silence is not a requirement.

    Two rules, the larger wins. The absolute thresholds (`at_least_7`,
    `at_least_9`) are the form's. The relative one reads the gap with the
    declared experience: the thresholds were set for a profile with four
    years, and let a "5 years required" mission through at 97 for someone with
    one (2026-11-30 users audit). For a junior, from `EXPERIENCE_STRETCH`
    missing years, each one costs `EXPERIENCE_GAP_POINTS`, up to
    `EXPERIENCE_GAP_CAP`.
    """
    junior = 0 < years_experience < JUNIOR_YEARS
    required = job.years_required
    if required is None and junior and _SENIOR_WORD.search(job.title or ""):
        required = SENIOR_IMPLIED_YEARS
    if required is None:
        return 0
    absolute = 0
    if penalty:
        if required >= 9:
            absolute = penalty.get("at_least_9", 0)
        elif required >= 7:
            absolute = penalty.get("at_least_7", 0)
    relative = 0
    if junior:
        gap = required - years_experience
        if gap >= EXPERIENCE_STRETCH:
            relative = min(EXPERIENCE_GAP_CAP, EXPERIENCE_GAP_POINTS * gap)
    return max(absolute, relative)


def _midpoint(low, high) -> float | None:
    """The middle of a range one bound of which may be missing."""
    if low is None and high is None:
        return None
    if low is None:
        return float(high)
    if high is None:
        return float(low)
    return (float(low) + float(high)) / 2


# The two ways out of the Paris scale. "For a Paris permanent job you need
# either a big passion score, or an S tier, or two days on site at most." The S
# tier needs no exception: the scale already puts it at 0.
#
# Constants and not config: they are the terms of the preference itself, not a
# setting to dose. Dosing them would mean dosing the sentence.
_PARIS_PASSION = 60
_ACCEPTABLE_ONSITE_DAYS = 2


def paris_ladder_points(job, ladder, is_mission: bool,
                        region: str | None = None) -> int:
    """In Paris the employer's tier decides — and only for permanent jobs.

    On a mission, the tier carried by the ad is that of the intermediary
    publishing it, not of the end client: the 664 missions of the 2026-09-20
    stock are all rated C. Applying the scale to them would punish the
    freelance track for data that does not exist.

    Two conditions cancel the penalty — and they only cancel this one, not
    `role_points` nor `years_points`. An ad silent on days does not count as a
    promise of remote work: 833 of the 1,728 open offers say nothing, and
    granting them the exception would empty the scale.

    `region`: the location class already computed by the caller (`place_region`
    on the expectations path); missing, `region_of`.
    """
    if not ladder or is_mission or (region or region_of(job)) != "idf":
        return 0
    if (job.score_passion or 0) >= _PARIS_PASSION:
        return 0
    days = job.onsite_days_per_week
    if days is not None and days <= _ACCEPTABLE_ONSITE_DAYS:
        return 0
    return ladder.get((job.tier or "C").upper(), 0)


def mission_bonus_points(job, terms, is_mission: bool) -> int:
    """Points added to a mission that holds both its floors.

    `mission_terms` could only remove. Measured on 2026-09-18: the 78 missions
    at a day rate >= 400 and >= 8 months topped out at 68 and never reached the
    digest, although they are exactly the wanted track. Their best asset —
    money 86/100 against 75.8 for permanent jobs — only weighs 12 points out of
    100 and could not lift them alone.

    An unknown duration does not block the bonus: a third of ads do not publish
    it, and requiring it would reward paperwork alone. An unknown day rate does
    block it: without a rate, nothing proves the floor.
    """
    if not terms or not is_mission:
        return 0
    tjm = _midpoint(job.tjm_min, job.tjm_max)
    if tjm is None or tjm < terms.get("min_tjm", 0):
        return 0
    if (job.duration_months is not None
            and job.duration_months < terms.get("min_months", 0)):
        return 0
    return terms.get("on_terms_bonus", 0)


def grand_ouest_ceiling(job, ceiling: int,
                        region: str | None = None) -> int | None:
    """The western France ceiling, or None when it does not apply.

    Three conditions: the region, the employer's tier, and the job's family.
    The third is not a convenience refinement. The six offers of the stock that
    triggered the rule without it on 2026-09-20 were two "Ingenieur Data
    Scientist" at Thales, three "Infrastructure DevSecOps" at Naval Group and
    one "Software Engineer" at Scaleway: exactly the families rejected at
    88-100 %. Without the family condition, the ceiling would put the bad
    offers at the top of the digest and cancel `role_points` on the very offers
    where it has just worked.

    With it, the rule matches no offer of the current stock. That is intended:
    a ceiling waits for the offer that deserves it.

    Returns None rather than 0 so that the caller tells "the rule does not
    apply" from "the rule says zero". `region`: as for `paris_ladder_points`.
    """
    if not ceiling:
        return None
    if (region or region_of(job)) != "grand_ouest":
        return None
    if (job.tier or "C").upper() not in ("S", "A"):
        return None
    if (job.role_family or "") != "data_eng":
        return None
    return ceiling
