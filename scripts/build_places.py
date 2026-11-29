"""Build the geographic reference data (`config/geo/places_*.csv`).

France: regions, departments and towns of more than 2,000 inhabitants, from
the French government's Geo API (geo.api.gouv.fr, INSEE data). The other
countries: regions and large cities, written here by hand. They serve the
interface (zones) and the JobSpy tiling, which keeps cities of 20,000
inhabitants and more as circle centres — so each list covers the whole
territory, not only the tech hubs.

    python -m scripts.build_places              # every country
    python -m scripts.build_places --curated    # all but France (no network)

The produced files are tracked by git: the reference data must be the same in
the repository, in the image and in the tests. Run the script again after an
INSEE update; place ids only change if a town changes name or a homonym
crosses the threshold.
"""
import csv
import json
import re
import sys
import unicodedata
import urllib.request
from collections import Counter
from pathlib import Path

_API = "https://geo.api.gouv.fr"
_OUT = Path(__file__).resolve().parents[1] / "config" / "geo"
MIN_POPULATION = 2000
FIELDS = ("id", "kind", "name", "country", "dept", "region", "lat", "lon",
          "population", "aliases")


def slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def _get(path: str):
    with urllib.request.urlopen(f"{_API}{path}", timeout=120) as resp:
        return json.load(resp)


# The region codes LinkedIn ads carry ("Paris, A8, FR", "Orvault, B5, FR"):
# the FIPS codes of the 22 former regions. And the names of the former
# regions, which ads still use.
_REGION_ALIASES = {
    "Île-de-France": ["idf", "a8", "ile de france", "region parisienne"],
    "Centre-Val de Loire": ["centre", "a3", "region centre"],
    "Bourgogne-Franche-Comté": ["bourgogne", "franche-comte", "a1", "a6"],
    "Normandie": ["basse-normandie", "haute-normandie", "99", "a7"],
    "Hauts-de-France": ["nord-pas-de-calais", "picardie", "b4", "b6"],
    "Grand Est": ["alsace", "lorraine", "champagne-ardenne", "c1", "b2", "a4"],
    "Pays de la Loire": ["b5"],
    "Bretagne": ["a2", "brittany"],
    "Nouvelle-Aquitaine": ["aquitaine", "poitou-charentes", "limousin",
                           "97", "b7", "b1"],
    "Occitanie": ["midi-pyrenees", "languedoc-roussillon", "b3", "a9"],
    "Auvergne-Rhône-Alpes": ["rhone-alpes", "auvergne", "aura", "b9", "98"],
    "Provence-Alpes-Côte d'Azur": ["paca", "provence", "b8", "cote d'azur"],
    "Corse": ["corsica", "a5"],
}

# The short names ads use for a town and that the automatic rule
# (`_short_aliases`) does not find, or would find ambiguous. Taken from the
# patterns of `preferences._GRAND_OUEST` and `_IDF`.
_CITY_ALIASES = {
    ("Boulogne-Billancourt", "92"): ["boulogne"],
    ("Rueil-Malmaison", "92"): ["rueil"],
    ("Levallois-Perret", "92"): ["levallois"],
    ("Neuilly-sur-Seine", "92"): ["neuilly"],
    ("Vélizy-Villacoublay", "78"): ["velizy"],
    ("Saint-Ouen-sur-Seine", "93"): ["saint-ouen"],
    ("Saint-Denis", "93"): ["saint-denis"],
    ("Puteaux", "92"): ["la defense", "paris la defense"],
    ("Noisy-le-Grand", "93"): ["noisy"],
    ("Ivry-sur-Seine", "94"): ["ivry"],
    ("Ancenis-Saint-Géréon", "44"): ["ancenis"],
    ("Sainte-Luce-sur-Loire", "44"): ["sainte-luce"],
    ("Saint-Sébastien-sur-Loire", "44"): ["saint-sebastien"],
    ("Hérouville-Saint-Clair", "14"): ["herouville"],
    ("Valbonne", "06"): ["sophia antipolis", "sophia-antipolis"],
    ("Cherbourg-en-Cotentin", "50"): ["cherbourg"],
    ("Paris", "75"): ["paris 1er", "grand paris"],
    ("Marseille", "13"): ["aix-marseille"],
    ("Villeneuve-d'Ascq", "59"): ["villeneuve d'ascq"],
}

# "Sotteville-lès-Rouen" is advertised as "Sotteville": the name before the
# connector becomes an alias, if it designates only one town of the reference
# data and is not already one.
_CONNECTOR = re.compile(r"^(.{4,}?)-(les|lès|lez|sur|sous|en|le|la|de|du|des|aux|au)-")
# Short names that are words first: "Ville-la-Grand" must not be called
# "ville", nor "Fort-Mahon-Plage" "fort".
_GENERIC = {"ville", "fort", "mont", "champ", "champs", "plan", "rive", "portes",
            "etoile", "lion", "argent", "serre", "plateau", "trans", "bains",
            "bain", "port", "pont", "vals", "celles", "selles", "essarts",
            "mesnil", "mesnils", "vallons", "conques", "chasse", "douvres",
            "aime", "bons", "rang", "amelie", "nissan", "sable", "carry",
            "lisle", "plage", "salins", "buis", "bray", "marles"}


def _short_aliases(communes, reserved=()) -> dict[str, str]:
    """INSEE code -> short alias, for unambiguous names.

    `reserved`: department and region names, which an alias must never
    duplicate ("loire" is a department, not Loire-Authion).
    """
    names = {slug(c["nom"]) for c in communes} | set(reserved) | _GENERIC
    shorts = {}
    for c in communes:
        m = _CONNECTOR.match(c["nom"])
        if m:
            shorts.setdefault(slug(m.group(1)), []).append(c["code"])
    return {codes[0]: short for short, codes in shorts.items()
            if len(codes) == 1 and short not in names}


def build_fr() -> list[dict]:
    regions = {r["code"]: r["nom"] for r in _get("/regions")}
    depts = _get("/departements")
    # Overseas collectivities (New Caledonia, Polynesia...) have no region:
    # they stay out of the reference data.
    depts = [d for d in depts if d["codeRegion"] in regions]
    communes = [c for c in _get(
        "/communes?fields=nom,code,population,centre,codeDepartement,codeRegion"
        "&format=json") if (c.get("population") or 0) > MIN_POPULATION
        and c.get("codeRegion") in regions and c.get("centre")]
    region_id = {code: f"fr:region:{slug(name)}" for code, name in regions.items()}

    rows = [{"id": "fr:country:fr", "kind": "country", "name": "France",
             "country": "FR", "aliases": "fr|french republic"}]
    for code, name in sorted(regions.items(), key=lambda kv: kv[1]):
        rows.append({"id": region_id[code], "kind": "region", "name": name,
                     "country": "FR", "region": region_id[code],
                     "aliases": "|".join(_REGION_ALIASES.get(name, []))})
    for d in sorted(depts, key=lambda d: d["code"]):
        rows.append({"id": f"fr:dept:{d['code'].lower()}", "kind": "dept",
                     "name": d["nom"], "country": "FR", "dept": d["code"],
                     "region": region_id[d["codeRegion"]]})

    homonyms = Counter(slug(c["nom"]) for c in communes)
    shorts = _short_aliases(communes, reserved={slug(n) for n in regions.values()}
                            | {slug(d["nom"]) for d in depts})
    for c in sorted(communes, key=lambda c: (-c["population"], c["code"])):
        base = slug(c["nom"])
        ident = base if homonyms[base] == 1 else f"{base}-{c['codeDepartement'].lower()}"
        lon, lat = c["centre"]["coordinates"]
        aliases = list(_CITY_ALIASES.get((c["nom"], c["codeDepartement"]), []))
        if c["code"] in shorts:
            aliases.append(shorts[c["code"]])
        rows.append({"id": f"fr:city:{ident}", "kind": "city", "name": c["nom"],
                     "country": "FR", "dept": c["codeDepartement"],
                     "region": region_id[c["codeRegion"]],
                     "lat": f"{lat:.4f}", "lon": f"{lon:.4f}",
                     "population": c["population"], "aliases": "|".join(aliases)})
    return rows


# Spain and Italy: regions (name, aliases) and large cities (name, region,
# lat, lon, rounded population, aliases). For the interface only.
_ES_REGIONS = {
    "Andalucía": "andalousie|andalusia", "Aragón": "aragon",
    "Asturias": "asturies", "Illes Balears": "baleares|baleares|iles baleares|balearic islands",
    "Canarias": "canaries|canary islands", "Cantabria": "cantabrie",
    "Castilla y León": "castille-et-leon", "Castilla-La Mancha": "castille-la-manche",
    "Cataluña": "catalunya|catalogne|catalonia", "Comunitat Valenciana":
    "comunidad valenciana|communaute valencienne", "Extremadura": "estremadure",
    "Galicia": "galice", "Comunidad de Madrid": "communaute de madrid",
    "Región de Murcia": "murcie", "Navarra": "navarre",
    "País Vasco": "euskadi|basque country", "La Rioja": "rioja",
}
_ES_CITIES = [
    ("Madrid", "Comunidad de Madrid", 40.4168, -3.7038, 3300000, ""),
    ("Barcelona", "Cataluña", 41.3874, 2.1686, 1640000, "barcelone"),
    ("Valencia", "Comunitat Valenciana", 39.4699, -0.3763, 800000, ""),
    ("Sevilla", "Andalucía", 37.3891, -5.9845, 685000, "seville|séville"),
    ("Zaragoza", "Aragón", 41.6488, -0.8891, 675000, "saragosse"),
    ("Málaga", "Andalucía", 36.7213, -4.4214, 580000, "malaga"),
    ("Murcia", "Región de Murcia", 37.9922, -1.1307, 460000, "murcie"),
    ("Palma", "Illes Balears", 39.5696, 2.6502, 420000, "palma de mallorca"),
    ("Las Palmas de Gran Canaria", "Canarias", 28.1235, -15.4363, 380000, "las palmas"),
    ("Bilbao", "País Vasco", 43.2630, -2.9350, 345000, "bilbo"),
    ("Alicante", "Comunitat Valenciana", 38.3452, -0.4810, 340000, "alacant"),
    ("Córdoba", "Andalucía", 37.8882, -4.7794, 320000, "cordoue"),
    ("Valladolid", "Castilla y León", 41.6523, -4.7245, 300000, ""),
    ("Vigo", "Galicia", 42.2406, -8.7207, 295000, ""),
    ("Gijón", "Asturias", 43.5322, -5.6611, 270000, "gijon"),
    ("A Coruña", "Galicia", 43.3623, -8.4115, 245000, "la corogne|la coruna"),
    ("Granada", "Andalucía", 37.1773, -3.5986, 230000, "grenade"),
    ("Vitoria-Gasteiz", "País Vasco", 42.8467, -2.6716, 255000, "vitoria"),
    ("San Sebastián", "País Vasco", 43.3183, -1.9812, 188000, "donostia|saint-sebastien"),
    ("Pamplona", "Navarra", 42.8125, -1.6458, 203000, "pampelune|iruna"),
    ("Santander", "Cantabria", 43.4623, -3.8100, 172000, ""),
    ("Oviedo", "Asturias", 43.3614, -5.8593, 220000, ""),
    ("Salamanca", "Castilla y León", 40.9701, -5.6635, 144000, "salamanque"),
    ("Girona", "Cataluña", 41.9794, 2.8214, 103000, "gerone"),
    ("Tarragona", "Cataluña", 41.1189, 1.2445, 136000, "tarragone"),
    ("Cádiz", "Andalucía", 36.5271, -6.2886, 113000, "cadix"),
]
_IT_REGIONS = {
    "Abruzzo": "abruzzes", "Basilicata": "basilicate", "Calabria": "calabre",
    "Campania": "campanie", "Emilia-Romagna": "emilie-romagne",
    "Friuli-Venezia Giulia": "frioul-venetie julienne", "Lazio": "latium",
    "Liguria": "ligurie", "Lombardia": "lombardie|lombardy", "Marche": "marches",
    "Molise": "", "Piemonte": "piemont|piedmont", "Puglia": "pouilles|apulia",
    "Sardegna": "sardaigne|sardinia", "Sicilia": "sicile|sicily",
    "Toscana": "toscane|tuscany", "Trentino-Alto Adige": "trentin-haut-adige",
    "Umbria": "ombrie", "Valle d'Aosta": "vallee d'aoste|aosta valley",
    "Veneto": "venetie",
}
_IT_CITIES = [
    ("Roma", "Lazio", 41.9028, 12.4964, 2750000, "rome"),
    ("Milano", "Lombardia", 45.4642, 9.1900, 1370000, "milan"),
    ("Napoli", "Campania", 40.8518, 14.2681, 910000, "naples"),
    ("Torino", "Piemonte", 45.0703, 7.6869, 845000, "turin"),
    ("Palermo", "Sicilia", 38.1157, 13.3615, 630000, "palerme"),
    ("Genova", "Liguria", 44.4056, 8.9463, 560000, "genes|genoa"),
    ("Bologna", "Emilia-Romagna", 44.4949, 11.3426, 390000, "bologne"),
    ("Firenze", "Toscana", 43.7696, 11.2558, 360000, "florence"),
    ("Bari", "Puglia", 41.1171, 16.8719, 315000, ""),
    ("Catania", "Sicilia", 37.5079, 15.0830, 300000, "catane"),
    ("Venezia", "Veneto", 45.4408, 12.3155, 250000, "venise|venice"),
    ("Verona", "Veneto", 45.4384, 10.9916, 255000, "verone"),
    ("Padova", "Veneto", 45.4064, 11.8768, 207000, "padoue|padua"),
    ("Trieste", "Friuli-Venezia Giulia", 45.6495, 13.7768, 200000, ""),
    ("Brescia", "Lombardia", 45.5416, 10.2118, 197000, ""),
    ("Bergamo", "Lombardia", 45.6983, 9.6773, 120000, "bergame"),
    ("Modena", "Emilia-Romagna", 44.6471, 10.9252, 185000, "modene"),
    ("Parma", "Emilia-Romagna", 44.8015, 10.3279, 196000, "parme"),
    ("Pisa", "Toscana", 43.7228, 10.4017, 90000, "pise"),
    ("Trento", "Trentino-Alto Adige", 46.0748, 11.1217, 118000, "trente"),
    ("Cagliari", "Sardegna", 39.2238, 9.1217, 150000, ""),
    ("Perugia", "Umbria", 43.1107, 12.3908, 162000, "perouse"),
    ("Ancona", "Marche", 43.6158, 13.5189, 99000, "ancone"),
    ("Pescara", "Abruzzo", 42.4618, 14.2161, 119000, ""),
]


# Opened on 2026-11-08 with LinkedIn, Indeed and Welcome to the Jungle
# (docs/sources-europe.md). Coordinates to four decimals, populations rounded
# (city proper): they only order the tiling centres.
_GB_REGIONS = {
    "London": "greater london|londres", "South East": "south east england",
    "South West": "south west england", "East of England": "east anglia",
    "East Midlands": "", "West Midlands": "", "Yorkshire and the Humber":
    "yorkshire", "North West": "north west england", "North East":
    "north east england", "Scotland": "ecosse", "Wales": "pays de galles|cymru",
    "Northern Ireland": "irlande du nord",
}
_GB_CITIES = [
    ("London", "London", 51.5072, -0.1276, 8900000, "londres"),
    ("Birmingham", "West Midlands", 52.4862, -1.8904, 1140000, ""),
    ("Leeds", "Yorkshire and the Humber", 53.8008, -1.5491, 810000, ""),
    ("Glasgow", "Scotland", 55.8642, -4.2518, 630000, ""),
    ("Sheffield", "Yorkshire and the Humber", 53.3811, -1.4701, 560000, ""),
    ("Manchester", "North West", 53.4808, -2.2426, 550000, ""),
    ("Edinburgh", "Scotland", 55.9533, -3.1883, 520000, "edimbourg"),
    ("Liverpool", "North West", 53.4084, -2.9916, 490000, ""),
    ("Bristol", "South West", 51.4545, -2.5879, 470000, ""),
    ("Cardiff", "Wales", 51.4816, -3.1791, 370000, "caerdydd"),
    ("Leicester", "East Midlands", 52.6369, -1.1398, 370000, ""),
    ("Belfast", "Northern Ireland", 54.5973, -5.9301, 345000, ""),
    ("Nottingham", "East Midlands", 52.9548, -1.1581, 330000, ""),
    ("Newcastle upon Tyne", "North East", 54.9783, -1.6178, 300000, "newcastle"),
    ("Plymouth", "South West", 50.3755, -4.1427, 265000, ""),
    ("Southampton", "South East", 50.9097, -1.4044, 250000, ""),
    ("Brighton", "South East", 50.8225, -0.1372, 230000, "brighton and hove"),
    ("Milton Keynes", "South East", 52.0406, -0.7594, 230000, ""),
    ("Aberdeen", "Scotland", 57.1497, -2.0943, 200000, ""),
    ("Reading", "South East", 51.4543, -0.9781, 175000, ""),
    ("Oxford", "South East", 51.7520, -1.2577, 162000, ""),
    ("Cambridge", "East of England", 52.2053, 0.1218, 145000, ""),
    ("Norwich", "East of England", 52.6309, 1.2974, 145000, ""),
    ("Inverness", "Scotland", 57.4778, -4.2247, 47000, ""),
]
_DE_REGIONS = {
    "Baden-Württemberg": "bade-wurtemberg|baden-wurttemberg",
    "Bayern": "baviere|bavaria", "Berlin": "", "Brandenburg": "brandebourg",
    "Bremen": "breme", "Hamburg": "hambourg", "Hessen": "hesse",
    "Mecklenburg-Vorpommern": "mecklembourg-pomeranie|mecklenburg-western pomerania",
    "Niedersachsen": "basse-saxe|lower saxony",
    "Nordrhein-Westfalen": "rhenanie-du-nord-westphalie|north rhine-westphalia|nrw",
    "Rheinland-Pfalz": "rhenanie-palatinat|rhineland-palatinate",
    "Saarland": "sarre", "Sachsen": "saxe|saxony",
    "Sachsen-Anhalt": "saxe-anhalt|saxony-anhalt",
    "Schleswig-Holstein": "", "Thüringen": "thuringe|thuringia|thuringen",
}
_DE_CITIES = [
    ("Berlin", "Berlin", 52.5200, 13.4050, 3760000, ""),
    ("Hamburg", "Hamburg", 53.5511, 9.9937, 1850000, "hambourg"),
    ("München", "Bayern", 48.1351, 11.5820, 1510000, "munich|muenchen"),
    ("Köln", "Nordrhein-Westfalen", 50.9375, 6.9603, 1080000, "cologne|koeln"),
    ("Frankfurt am Main", "Hessen", 50.1109, 8.6821, 770000, "frankfurt|francfort"),
    ("Stuttgart", "Baden-Württemberg", 48.7758, 9.1829, 630000, ""),
    ("Düsseldorf", "Nordrhein-Westfalen", 51.2277, 6.7735, 620000, "duesseldorf"),
    ("Leipzig", "Sachsen", 51.3397, 12.3731, 620000, ""),
    ("Dortmund", "Nordrhein-Westfalen", 51.5136, 7.4653, 590000, ""),
    ("Essen", "Nordrhein-Westfalen", 51.4556, 7.0116, 580000, ""),
    ("Bremen", "Bremen", 53.0793, 8.8017, 570000, "breme"),
    ("Dresden", "Sachsen", 51.0504, 13.7373, 560000, "dresde"),
    ("Hannover", "Niedersachsen", 52.3759, 9.7320, 545000, "hanovre|hanover"),
    ("Nürnberg", "Bayern", 49.4521, 11.0767, 520000, "nuremberg|nuernberg"),
    ("Bonn", "Nordrhein-Westfalen", 50.7374, 7.0982, 335000, ""),
    ("Münster", "Nordrhein-Westfalen", 51.9607, 7.6261, 320000, "muenster"),
    ("Mannheim", "Baden-Württemberg", 49.4875, 8.4660, 315000, ""),
    ("Karlsruhe", "Baden-Württemberg", 49.0069, 8.4037, 310000, ""),
    ("Augsburg", "Bayern", 48.3705, 10.8978, 300000, "augsbourg"),
    ("Aachen", "Nordrhein-Westfalen", 50.7753, 6.0839, 250000, "aix-la-chapelle"),
    ("Kiel", "Schleswig-Holstein", 54.3233, 10.1228, 250000, ""),
    ("Magdeburg", "Sachsen-Anhalt", 52.1205, 11.6276, 240000, "magdebourg"),
    ("Freiburg im Breisgau", "Baden-Württemberg", 47.9990, 7.8421, 235000,
     "freiburg|fribourg-en-brisgau"),
    ("Mainz", "Rheinland-Pfalz", 49.9929, 8.2473, 220000, "mayence"),
    ("Erfurt", "Thüringen", 50.9848, 11.0299, 215000, ""),
    ("Rostock", "Mecklenburg-Vorpommern", 54.0924, 12.0991, 210000, ""),
    ("Potsdam", "Brandenburg", 52.3906, 13.0645, 185000, ""),
    ("Saarbrücken", "Saarland", 49.2402, 6.9969, 180000, "saarbruecken|sarrebruck"),
    ("Heidelberg", "Baden-Württemberg", 49.3988, 8.6724, 160000, ""),
    ("Regensburg", "Bayern", 49.0134, 12.1016, 155000, "ratisbonne"),
]
_NL_REGIONS = {
    "Drenthe": "", "Flevoland": "", "Fryslân": "friesland|frise",
    "Gelderland": "gueldre", "Groningen": "groningue", "Limburg": "limbourg",
    "Noord-Brabant": "north brabant|brabant-septentrional",
    "Noord-Holland": "north holland|hollande-septentrionale",
    "Overijssel": "", "Utrecht": "", "Zeeland": "zelande",
    "Zuid-Holland": "south holland|hollande-meridionale",
}
_NL_CITIES = [
    ("Amsterdam", "Noord-Holland", 52.3676, 4.9041, 920000, ""),
    ("Rotterdam", "Zuid-Holland", 51.9244, 4.4777, 660000, ""),
    ("Den Haag", "Zuid-Holland", 52.0705, 4.3007, 560000,
     "the hague|la haye|'s-gravenhage"),
    ("Utrecht", "Utrecht", 52.0907, 5.1214, 370000, ""),
    ("Eindhoven", "Noord-Brabant", 51.4416, 5.4697, 240000, ""),
    ("Groningen", "Groningen", 53.2194, 6.5665, 240000, "groningue"),
    ("Tilburg", "Noord-Brabant", 51.5555, 5.0913, 225000, ""),
    ("Almere", "Flevoland", 52.3508, 5.2647, 220000, ""),
    ("Breda", "Noord-Brabant", 51.5719, 4.7683, 185000, ""),
    ("Nijmegen", "Gelderland", 51.8126, 5.8372, 180000, "nimegue"),
    ("Arnhem", "Gelderland", 51.9851, 5.8987, 165000, ""),
    ("Haarlem", "Noord-Holland", 52.3874, 4.6462, 165000, ""),
    ("Enschede", "Overijssel", 52.2215, 6.8937, 160000, ""),
    ("'s-Hertogenbosch", "Noord-Brabant", 51.6978, 5.3037, 160000,
     "den bosch|bois-le-duc"),
    ("Amersfoort", "Utrecht", 52.1561, 5.3878, 160000, ""),
    ("Zwolle", "Overijssel", 52.5168, 6.0830, 130000, ""),
    ("Leiden", "Zuid-Holland", 52.1601, 4.4970, 125000, "leyde"),
    ("Leeuwarden", "Fryslân", 53.2012, 5.7999, 125000, ""),
    ("Maastricht", "Limburg", 50.8514, 5.6910, 120000, "maestricht"),
    ("Delft", "Zuid-Holland", 52.0116, 4.3571, 105000, ""),
    ("Assen", "Drenthe", 52.9925, 6.5649, 69000, ""),
    ("Middelburg", "Zeeland", 51.4988, 3.6136, 49000, ""),
]
_BE_REGIONS = {
    "Bruxelles-Capitale": "brussels region|brussels-capital|brussels capital region"
                          "|region de bruxelles-capitale|brussels hoofdstedelijk gewest",
    "Vlaanderen": "flandre|flanders|flemish region|vlaams gewest",
    "Wallonie": "wallonia|walloon region|wallonie-bruxelles",
}
_BE_CITIES = [
    ("Bruxelles", "Bruxelles-Capitale", 50.8503, 4.3517, 1220000, "brussels|brussel"),
    ("Antwerpen", "Vlaanderen", 51.2194, 4.4025, 530000, "anvers|antwerp"),
    ("Gent", "Vlaanderen", 51.0543, 3.7174, 265000, "gand|ghent"),
    ("Charleroi", "Wallonie", 50.4108, 4.4446, 202000, ""),
    ("Liège", "Wallonie", 50.6326, 5.5797, 197000, "luik|luettich"),
    ("Brugge", "Vlaanderen", 51.2093, 3.2247, 119000, "bruges"),
    ("Namur", "Wallonie", 50.4674, 4.8720, 113000, "namen"),
    ("Leuven", "Vlaanderen", 50.8798, 4.7005, 102000, "louvain"),
    ("Mons", "Wallonie", 50.4542, 3.9567, 96000, ""),
    ("Aalst", "Vlaanderen", 50.9378, 4.0403, 89000, "alost"),
    ("Mechelen", "Vlaanderen", 51.0259, 4.4776, 87000, "malines"),
    ("Hasselt", "Vlaanderen", 50.9307, 5.3325, 80000, ""),
    ("Kortrijk", "Vlaanderen", 50.8280, 3.2649, 79000, "courtrai"),
    ("Wavre", "Wallonie", 50.7172, 4.6014, 35000, "waver"),
    ("Ottignies-Louvain-la-Neuve", "Wallonie", 50.6680, 4.6118, 32000,
     "louvain-la-neuve"),
]
_PT_REGIONS = {
    "Norte": "nord du portugal|northern portugal", "Centro": "centre du portugal",
    "Área Metropolitana de Lisboa": "lisbon metropolitan area|grande lisboa"
                                    "|region de lisbonne",
    "Alentejo": "", "Algarve": "", "Açores": "acores|azores",
    "Madeira": "madere",
}
_PT_CITIES = [
    # The suburbs are aliases of their central city, as in France: Vila Nova
    # de Gaia is bigger than Porto proper and would have become the tiling
    # centre of the north; Oeiras is where Lisbon's tech parks are.
    ("Lisboa", "Área Metropolitana de Lisboa", 38.7223, -9.1393, 545000,
     "lisbonne|lisbon|oeiras|sintra|amadora"),
    ("Porto", "Norte", 41.1579, -8.6291, 232000,
     "oporto|vila nova de gaia|gaia|matosinhos|maia"),
    ("Braga", "Norte", 41.5454, -8.4265, 193000, ""),
    ("Guimarães", "Norte", 41.4425, -8.2918, 156000, ""),
    ("Coimbra", "Centro", 40.2033, -8.4103, 140000, ""),
    ("Leiria", "Centro", 39.7436, -8.8071, 128000, ""),
    ("Setúbal", "Área Metropolitana de Lisboa", 38.5244, -8.8882, 123000, ""),
    ("Funchal", "Madeira", 32.6669, -16.9241, 105000, ""),
    ("Viseu", "Centro", 40.6566, -7.9125, 99000, ""),
    ("Aveiro", "Centro", 40.6405, -8.6538, 80000, ""),
    ("Ponta Delgada", "Açores", 37.7412, -25.6756, 68000, ""),
    ("Faro", "Algarve", 37.0194, -7.9322, 65000, ""),
    ("Évora", "Alentejo", 38.5714, -7.9135, 57000, ""),
]

# (file suffix, ISO code, name as the CSV writes it, country aliases,
# regions, cities)
_CURATED = [
    ("es", "ES", "Espagne", "es|espana|spain|españa", "_ES"),
    ("it", "IT", "Italie", "it|italia|italy", "_IT"),
    ("gb", "GB", "Royaume-Uni", "gb|uk|united kingdom|great britain|england",
     "_GB"),
    ("de", "DE", "Allemagne", "de|deutschland|germany", "_DE"),
    ("nl", "NL", "Pays-Bas", "nl|nederland|netherlands|the netherlands|holland",
     "_NL"),
    ("be", "BE", "Belgique", "be|belgium|belgie|belgien", "_BE"),
    ("pt", "PT", "Portugal", "pt|portugal", "_PT"),
]


def build_curated(cc: str, country_name: str, aliases: str, regions: dict,
                  cities: list) -> list[dict]:
    cc_low = cc.lower()
    rows = [{"id": f"{cc_low}:country:{cc_low}", "kind": "country",
             "name": country_name, "country": cc, "aliases": aliases}]
    for name, alias in regions.items():
        ident = f"{cc_low}:region:{slug(name)}"
        rows.append({"id": ident, "kind": "region", "name": name, "country": cc,
                     "region": ident, "aliases": alias})
    for name, region, lat, lon, pop, alias in cities:
        rows.append({"id": f"{cc_low}:city:{slug(name)}", "kind": "city",
                     "name": name, "country": cc,
                     "region": f"{cc_low}:region:{slug(region)}",
                     "lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "population": pop,
                     "aliases": alias})
    return rows


def write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in FIELDS})
    print(f"{path}: {len(rows)} places", file=sys.stderr)


def main() -> None:
    if "--curated" not in sys.argv[1:]:
        write(_OUT / "places_fr.csv", build_fr())
    tables = globals()
    for suffix, cc, name, aliases, prefix in _CURATED:
        write(_OUT / f"places_{suffix}.csv", build_curated(
            cc, name, aliases, tables[f"{prefix}_REGIONS"],
            tables[f"{prefix}_CITIES"]))


if __name__ == "__main__":
    main()
