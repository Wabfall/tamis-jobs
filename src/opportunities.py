"""Qualifying and preparing opportunities, with no extra LLM call.

Human observations stay separate from the ads and from the automatic score.
Events describe stages actually recorded, never an inferred funnel.

Labels and messages are `lazy` texts: the API translates them for whoever
reads the response.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.i18n import lazy
from src.workmode import detect_work_mode


CRITERIA = {
    "manager": (lazy("Manager and support"), lazy("Who will support me and how do technical reviews work?")),
    "team": (lazy("Team and learning"), lazy("Which profiles will I work and learn with?")),
    "ownership": (lazy("Autonomy and scope"), lazy("Which decisions and deliverables will be mine after three months?")),
    "engineering": (lazy("Data and software practices"), lazy("How do you handle tests, data contracts, deployments and incidents?")),
    "daily_work": (lazy("Day-to-day work and load"), lazy("What share of building, maintenance, support and on-call?")),
    "conditions": (lazy("Location, pay and timeline"), lazy("Which location, on-site rhythm, budget and start date are actually planned?")),
}
STAGES = {
    "contact": lazy("Contact"), "conversation": lazy("stage|Conversation"),
    "qualified": lazy("Need qualified"), "applied": lazy("Application"),
    "interview": lazy("Interview"), "offer": lazy("Job offer"),
    "closed": lazy("Closure"),
}
CHANNELS = {
    "unknown": lazy("Not specified"), "direct": lazy("Direct application"),
    "manager": lazy("Peer / manager"), "referral": lazy("Introduction / referral"),
    "recruiter": lazy("Recruiter"), "intermediary": lazy("Freelance intermediary"),
    "event": lazy("Event"),
}


def _text(value, limit=2000):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(lazy("text expected, {limit} characters at most",
                              limit=limit))
    return value.strip()


def _now():
    return datetime.now(timezone.utc).isoformat()


def today():
    return datetime.now(ZoneInfo("Europe/Paris")).date()


def _contains(text, term):
    return bool(re.search(r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)", text.casefold()))


def _experience_proof(index, experience, skills):
    """An experience of the guided profile, in the shape of a proof.

    `competences` are the account's declared skills its text names: that is
    what `detail` matches against the offer. No `source`: the facts come
    from the account itself, not from a portfolio.
    """
    text = experience.get("highlights", "")
    when = " → ".join(part for part in (experience.get("start"), experience.get("end")) if part)
    context = " — ".join(part for part in (experience.get("company"), when) if part)
    return dict(
        id=f"experience-{index}",
        titre=experience.get("role") or experience.get("company") or "",
        contexte=context, contribution=text, resultat="",
        competences=[skill for skill in skills if _contains(text, skill)],
        a_preparer="", source="",
    )


class OpportunityWorkspace:
    def __init__(self, db, profile=None):
        # The tables live in migration 2 of src/migrations.py: a single
        # definition, with user_id. `Database` has already applied it.
        self.db = db
        # `config/profile.yaml`: account no. 1's, and only theirs.
        self.owner_profile = profile or {}

    def profile_for(self, user_id):
        """This account's positioning, mobility, availability and proofs.

        Each account reads its own guided profile (Mes attentes). Account
        no. 1 also has `profile.yaml`, which fills what the form leaves empty
        and brings the portfolio's proofs. Nothing of account no. 1 ever
        reaches another account (audit bug 2): one that filled nothing gets
        empty texts and no proof.

        Returns the shape of `profile.yaml` (`recherche`, `situation`,
        `preuves`), the one `detail` and the API read.
        """
        from src import user_prefs
        from src.users import OWNER_USER_ID

        try:
            prefs = user_prefs.load(self.db, user_id)
        except ValueError:
            prefs = user_prefs.UserPreferences()
        details = prefs.profile_details or {}
        base = self.owner_profile if user_id == OWNER_USER_ID else {}
        search = base.get("recherche", {}) or {}
        situation = base.get("situation", {}) or {}
        skills = list(dict.fromkeys([*prefs.stack_known, *prefs.stack_wanted]))
        own_proofs = [_experience_proof(i, e, skills)
                      for i, e in enumerate(details.get("experiences", []))
                      if e.get("highlights")]
        return {
            "recherche": {
                "positionnement": (details.get("positioning")
                                   or search.get("positionnement", "")
                                   or details.get("headline", "")),
                "mobilite": details.get("mobility") or search.get("mobilite", ""),
            },
            "situation": {
                "disponibilite": (details.get("availability")
                                  or situation.get("disponibilite", "")),
            },
            "preuves": [*(base.get("preuves", []) or []), *own_proofs],
        }

    def target(self, kind, target_id, *, user_id):
        if kind == "job":
            job = self.db.get_by_id(target_id)
            if job is None:
                raise LookupError(lazy("unknown offer"))
            return job
        if kind == "account" and str(target_id).isdigit():
            account = self.db.get_outreach_account(int(target_id), user_id=user_id)
            if account is not None:
                return account
        raise LookupError(lazy("unknown target"))

    def shortlist(self, *, user_id):
        # The "to apply" list and applications stay available after the ad
        # expires. Not the rating: a 4 says the offer is good, not that one
        # is going after it (2026-12-04).
        with self.db._conn() as conn:
            jobs = conn.execute("""
                SELECT j.id, j.company, j.title, j.score, j.location, f.rating,
                       a.status, j.missing_skills
                FROM jobs j
                LEFT JOIN feedback f ON f.job_id=j.id AND f.user_id=?
                LEFT JOIN applications a ON a.job_id=j.id AND a.user_id=?
                LEFT JOIN shortlist s ON s.job_id=j.id AND s.user_id=?
                WHERE s.job_id IS NOT NULL
                   OR (a.status IS NOT NULL AND a.status != 'rejected')
                ORDER BY coalesce(f.rating, 0) DESC, coalesce(j.score, 0) DESC, j.id
            """, (user_id, user_id, user_id)).fetchall()
            accounts = conn.execute("""
                SELECT id, name, city, priority, status FROM outreach_accounts
                WHERE status != 'clos' AND user_id = ? ORDER BY priority, name, id
            """, (user_id,)).fetchall()
        return [
            dict(kind="job", id=j["id"], label=f'{j["company"]} — {j["title"]}',
                 location=j["location"], rating=j["rating"], score=j["score"],
                 status=j["status"])
            for j in jobs
        ] + [
            dict(kind="account", id=str(a["id"]), label=a["name"], location=a["city"],
                 priority=a["priority"], status=a["status"])
            for a in accounts
        ]

    def save_observation(self, kind, target_id, criterion, body, *, user_id):
        self.target(kind, target_id, user_id=user_id)
        if criterion not in CRITERIA:
            raise ValueError(lazy("unknown criterion"))
        if set(body) - {"verdict", "note", "source", "observed_on"}:
            raise ValueError(lazy("unknown field"))
        verdict = body.get("verdict")
        if verdict not in ("unknown", "good", "concern"):
            raise ValueError(lazy("unknown view"))
        note = _text(body.get("note", ""))
        source = _text(body.get("source", ""), 500)
        day = self._date(body.get("observed_on"))
        if verdict != "unknown" and not (note and source and day):
            raise ValueError(lazy("an observation needs a note, a source and a date"))
        with self.db._conn() as conn:
            conn.execute("""
                INSERT INTO opportunity_notes
                (user_id,kind,target_id,criterion,verdict,note,source,observed_on,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id,kind,target_id,criterion) DO UPDATE SET
                verdict=excluded.verdict, note=excluded.note, source=excluded.source,
                observed_on=excluded.observed_on, updated_at=excluded.updated_at
            """, (user_id, kind, str(target_id), criterion, verdict, note, source,
                  day, _now()))

    @staticmethod
    def _date(value):
        if value is None or value == "":
            return None
        value = _text(value, 10)
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            raise ValueError(lazy("date expected as YYYY-MM-DD")) from None
        if parsed.isoformat() != value or parsed > today():
            raise ValueError(lazy("a past or current observation date is expected"))
        return value

    def add_event(self, kind, target_id, body, *, user_id):
        self.target(kind, target_id, user_id=user_id)
        if set(body) - {"stage", "channel", "note", "occurred_on"}:
            raise ValueError(lazy("unknown field"))
        stage, channel = body.get("stage"), body.get("channel", "unknown")
        if (not isinstance(stage, str) or not isinstance(channel, str)
                or stage not in STAGES or channel not in CHANNELS):
            raise ValueError(lazy("unknown stage or channel"))
        note = _text(body.get("note", ""))
        if stage == "closed" and not note:
            raise ValueError(lazy("give the reason for closing"))
        day = self._date(body.get("occurred_on"))
        if not day:
            raise ValueError(lazy("the stage date is required"))
        with self.db._conn() as conn:
            cursor = conn.execute("""
                INSERT INTO opportunity_events
                (user_id,kind,target_id,stage,channel,note,occurred_on,created_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, (user_id, kind, str(target_id), stage, channel, note, day, _now()))
            return cursor.lastrowid

    def delete_event(self, kind, target_id, event_id, *, user_id):
        self.target(kind, target_id, user_id=user_id)
        with self.db._conn() as conn:
            return conn.execute(
                "DELETE FROM opportunity_events "
                "WHERE id=? AND kind=? AND target_id=? AND user_id=?",
                (event_id, kind, str(target_id), user_id),
            ).rowcount > 0

    def detail(self, kind, target_id, *, user_id):
        target = self.target(kind, target_id, user_id=user_id)
        with self.db._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM opportunity_notes "
                "WHERE user_id=? AND kind=? AND target_id=?",
                (user_id, kind, str(target_id)),
            ).fetchall()
            events = conn.execute(
                "SELECT * FROM opportunity_events "
                "WHERE user_id=? AND kind=? AND target_id=? "
                "ORDER BY occurred_on DESC, id DESC",
                (user_id, kind, str(target_id)),
            ).fetchall()
        observations = {r["criterion"]: dict(r) for r in rows}
        criteria = [dict(key=k, label=label, question=question,
                         **{field: observations.get(k, {}).get(field, default)
                            for field, default in (
                                ("verdict", "unknown"), ("note", ""), ("source", ""),
                                ("observed_on", None))})
                    for k, (label, question) in CRITERIA.items()]
        unknowns = [c["question"] for c in criteria if c["verdict"] == "unknown"]
        if kind == "job":
            verdict = self.db.get_feedback(target.id, user_id=user_id)
            missing = target.missing_skills
            text = " ".join([target.title or "", target.description or "",
                             target.summary or ""])
            # A salary estimate is not a confirmed pay.
            if target.contract == "contractor":
                if target.tjm_min is None and target.tjm_max is None:
                    unknowns.append(lazy("What day rate is budgeted for this mission?"))
                if target.duration_months is None:
                    unknowns.append(lazy("What duration is funded?"))
            elif target.salary_is_estimated or not (target.salary_min or target.salary_max):
                unknowns.append(lazy("What is the published or confirmed salary range?"))
            if detect_work_mode(target) is None:
                unknowns.append(lazy("What is the actual on-site rhythm?"))
            if target.description_partial:
                unknowns.append(lazy("Get the full job description."))
            attraction = dict(rating=verdict.rating, growth=target.score_growth,
                              passion=target.score_passion)
            fit = dict(stack=target.score_stack, missing_skills=missing,
                       risks=target.risks)
            label = f"{target.company} — {target.title}"
            company = target.company
            link = target.url
            existing = dict(application=self.db.get_application_status(
                target.id, user_id=user_id))
        else:
            text = " ".join([target["name"], target.get("reason") or ""])
            missing = []
            attraction = dict(priority=target["priority"], reason=target.get("reason"))
            fit = dict(stack=None, missing_skills=[], risks=[])
            label, link = target["name"], target.get("source_url")
            company = target["name"]
            existing = dict(status=target["status"], actions=target["actions"])
        profile = self.profile_for(user_id)
        proofs = profile["preuves"]
        ranked = sorted(
            [(sum(_contains(text, skill) for skill in p.get("competences", [])), p)
             for p in proofs], key=lambda item: item[0], reverse=True)
        selected = [p for score, p in ranked if score > 0][:2]
        exercises = [
            lazy("SQL: deduplicate events and compute a daily metric; explain the edge cases."),
            lazy("Architecture: design a pipeline with data contracts, error recovery and alerting; spell out the trade-offs."),
        ]
        if missing:
            exercises.append(lazy(
                "Check with the recruiter which skills are essential from day one: {skills}.",
                skills=", ".join(missing)))
        return dict(
            kind=kind, id=str(target_id), label=label, company=company, url=link,
            criteria=criteria,
            attraction=attraction, fit=fit, unknowns=list(dict.fromkeys(unknowns)),
            proofs=selected, proof_library=proofs, events=[dict(e) for e in events],
            existing=existing,
            preparation=dict(
                pitch=profile["recherche"]["positionnement"],
                availability=profile["situation"]["disponibilite"],
                exercises=exercises,
                questions=unknowns,
            ),
        )

    def review(self, *, user_id):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
        with self.db._conn() as conn:
            events = conn.execute(
                "SELECT * FROM opportunity_events WHERE user_id=? "
                "ORDER BY occurred_on,id", (user_id,)).fetchall()
            feedback = conn.execute("""
                SELECT f.rating,f.reasons,f.comment,j.score,j.id,j.company,j.title,
                       j.missing_skills FROM feedback f JOIN jobs j ON j.id=f.job_id
                WHERE f.rating IS NOT NULL AND f.user_id=? ORDER BY f.created_at DESC
            """, (user_id,)).fetchall()
        groups = defaultdict(list)
        for e in events:
            groups[(e["kind"], e["target_id"])].append(e)
        channels = defaultdict(Counter)
        for timeline in groups.values():
            # Cohort: targets whose first recorded stage is less than 30 days old.
            if timeline[0]["occurred_on"] < cutoff:
                continue
            channel = next((e["channel"] for e in timeline if e["channel"] != "unknown"),
                           "unknown")
            channels[channel]["targets"] += 1
            for stage in {e["stage"] for e in timeline}:
                channels[channel][stage] += 1
        favourites = [r for r in feedback if r["rating"] >= 4]
        skills = Counter()
        for row in favourites:
            for skill in {s.casefold() for s in json.loads(row["missing_skills"] or "[]")}:
                skills[skill] += 1
        reasons = Counter(reason for r in feedback
                          for reason in json.loads(r["reasons"] or "[]"))
        disagreements = [dict(id=r["id"], label=f'{r["company"]} — {r["title"]}',
                              rating=r["rating"], score=r["score"])
                         for r in feedback if r["score"] is not None
                         and ((r["rating"] <= 2 and r["score"] >= 70)
                              or (r["rating"] >= 4 and r["score"] < 55))]
        return dict(
            since=cutoff, channels=[dict(channel=k, **v) for k, v in channels.items()],
            feedback_count=len(feedback), favourite_count=len(favourites),
            reasons=dict(reasons), disagreements=disagreements[:10],
            skills=[dict(name=k, opportunities=v) for k, v in skills.most_common(10)],
            note=lazy(
                "Recorded stages, without inferring the missing ones. A target "
                "is counted once per stage and per original channel. An offer "
                "and an account are distinct targets. Application and "
                "prospecting histories stay shown in the sheets."),
        )
