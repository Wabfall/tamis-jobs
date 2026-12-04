import logging
import os
import re
from datetime import datetime, timezone

from src.models import Job
from src.sources.base import BaseSource, clean_html, looks_remote

logger = logging.getLogger(__name__)

_TOKEN_URL = (
    "https://entreprise.francetravail.fr/connexion/oauth2/access_token"
    "?realm=%2Fpartenaire"
)
# Both are needed, and that is the trap: `api_offresdemploiv2` alone does get a
# token — the API grants it without a blink — but /offres/search then returns
# 403. Measured on 2026-09-18 against the real API: with "o2dsoffre" added, the
# same call returns 206 and its offers. A granted scope therefore does not
# prove it opens the endpoint.
_SCOPE = "api_offresdemploiv2 o2dsoffre"
_SEARCH = (
    "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"
)
# The API caps a page at 150 offers, and refuses a wider range.
_PAGE = 149


class FranceTravailSource(BaseSource):
    """France Travail, the only exhaustive public source on France.

    It is also the only one backed by a legal publication obligation rather
    than an employer's goodwill.

    It requires two OAuth credentials, obtained by declaring an application on
    francetravail.io. Without them the source turns itself off: a deployment
    without credentials must start, not crash.

    The token lives about 25 minutes against a 6-hour cycle: it is asked for
    again on every `fetch`, which costs one call and removes a whole class of
    expiry bugs.
    """
    access_tier = "official"

    plan_sources = ("francetravail",)

    def __init__(self, client_id: str = "", client_secret: str = "",
                 queries=None, theme: str = "data", max_pages: int = 4):
        self.client_id = client_id or os.getenv("FRANCE_TRAVAIL_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv(
            "FRANCE_TRAVAIL_CLIENT_SECRET", ""
        )
        self.theme = theme
        self._max_pages = max(1, max_pages)
        self.name = "francetravail"
        self.board = "francetravail"
        self.use_queries(queries or [])

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    async def fetch(self) -> list[Job]:
        if not self.configured:
            raise RuntimeError(
                "francetravail: FRANCE_TRAVAIL_CLIENT_ID / _SECRET absents"
            )
        token = await self._token()
        by_url: dict[str, Job] = {}
        failures = 0

        for query in self.queries:
            pages_ok = 0
            for page in range(self._max_pages):
                try:
                    payload = await self._search(token, query, page)
                except RuntimeError as e:
                    logger.warning("francetravail %r @ %s page %d: %s",
                                   query.term, query.where, page, e)
                    break
                pages_ok += 1
                results = (payload or {}).get("resultats") or []
                for job in self._parse(payload):
                    job.query = query.key
                    by_url.setdefault(job.url, job)
                # Incomplete page: there is nothing more behind it.
                if len(results) < _PAGE + 1:
                    break
                await self._polite_pause(0.3)
            if pages_ok == 0:
                failures += 1
            else:
                self.ran.append(query)
            await self._polite_pause(0.3)

        if self.queries and failures == len(self.queries):
            raise RuntimeError("francetravail: every search term failed")
        return list(by_url.values())

    async def _token(self) -> str:
        """An OAuth token, trying both forms of `scope`.

        France Travail long required "application_<client_id>" before the
        scope, and its documentation changed over the migrations since Pôle
        Emploi. Both forms circulate depending on the account's age, and
        betting on one leaves the source silent without saying why — exactly
        the state it was in: zero offers collected out of 23,379, with no test
        covering this exchange.

        The error now carries the API's response: a bare "HTTP 400" does not
        tell whether the credentials or the scope are at fault.
        """
        import aiohttp

        forms = (_SCOPE, f"application_{self.client_id} {_SCOPE}")
        refusals = []

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30)
        ) as session:
            for scope in forms:
                body = {
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "scope": scope,
                }
                async with session.post(_TOKEN_URL, data=body) as response:
                    if response.status == 200:
                        payload = await response.json(content_type=None)
                        token = (payload or {}).get("access_token")
                        if token:
                            return token
                        raise RuntimeError(
                            "francetravail: response without access_token"
                        )
                    detail = (await response.text())[:200]
                    refusals.append(f"scope {scope!r}: HTTP {response.status} {detail}")

        raise RuntimeError("francetravail: jeton refuse — " + " | ".join(refusals))

    async def _search(self, token: str, query, page: int = 0) -> dict:
        import aiohttp

        # `sort=1` sorts by decreasing creation date. By default the API sorts
        # by relevance: without pagination or sorting, "exhaustive on France"
        # meant "the first 150 by relevance", and an ad published yesterday
        # could stay invisible behind older, better ranked ones — exactly the
        # opposite of what a watch looks for.
        start = page * (_PAGE + 1)
        params = {
            "motsCles": query.term,
            "range": f"{start}-{start + _PAGE}",
            "sort": "1",
        }
        # An "only these zones" account: its departments, five at most per
        # query (`search_plan.FT_DEPTS_PER_QUERY`). Otherwise the whole of
        # France.
        if query.depts:
            params["departement"] = ",".join(query.depts)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30)
        ) as session:
            async with session.get(_SEARCH, headers=headers, params=params) as r:
                # 204: a valid query, no result. It is not a failure.
                if r.status == 204:
                    return {}
                if r.status not in (200, 206):
                    raise RuntimeError(f"HTTP {r.status} for {_SEARCH}")
                return await r.json(content_type=None)

    def _parse(self, payload: dict) -> list[Job]:
        jobs: list[Job] = []
        for entry in (payload or {}).get("resultats") or []:
            offer_id = entry.get("id")
            if not offer_id:
                continue
            place = entry.get("lieuTravail") or {}
            employer = entry.get("entreprise") or {}
            salary = entry.get("salaire") or {}

            jobs.append(
                Job(
                    source="francetravail",
                    url=(
                        entry.get("origineOffre", {}).get("urlOrigine")
                        or f"https://candidat.francetravail.fr/offres/recherche/detail/{offer_id}"
                    ),
                    title=(entry.get("intitule") or "").strip(),
                    company=employer.get("nom") or "",
                    location=place.get("libelle") or "",
                    # The API only serves France: the country is known in
                    # advance, and inferring it from a label like "44 - NANTES"
                    # would fail.
                    country="FR",
                    description=" ".join(filter(None, (
                        clean_html(entry.get("description")),
                        clean_html(salary.get("libelle")),
                    ))),
                    posted_at=_parse_date(entry.get("dateCreation")),
                    theme=self.theme,
                    board=self.board,
                    remote=looks_remote(
                        f"{place.get('libelle', '')} {entry.get('intitule', '')}"
                    ),
                    contract=_contract(entry),
                )
            )
        return jobs


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        logger.warning("francetravail: unparsable date %r", value)
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# Self-employed work: the "LIB" contract type (profession libérale), or a title
# saying so. Without it, "Analytics engineer - Freelance" was filed as a
# permanent job (users audit, 2026-11-30).
_FREELANCE_TITLE = re.compile(r"\b(freelance|free-lance|ind[ée]pendant|portage)\b",
                              re.IGNORECASE)


def _contract(entry: dict) -> str:
    if (entry.get("typeContrat") or "").upper() == "LIB" \
            or _FREELANCE_TITLE.search(entry.get("intitule") or ""):
        return "contractor"
    return "permanent"
