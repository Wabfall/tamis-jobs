"""Attaching an email to an application — without ever asking the model.

An attachment mistake writes into the wrong row. It is the only place in the
chain where a mistake is both silent and lasting: nothing raises, nothing
shows, and the tracking lies until someone reads it again. It is therefore the
only place the model is kept away from — everything here is pure code, testable
without a network.

The module returns zero, one or several candidates. Deciding between two is not
its job: it is the pipeline's, which will rather ask.
"""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from src.employers import tokens

# Domain labels that name nobody. Without them, "jobs" in "jobs.qonto.com"
# would be compared with a company name.
_DOMAIN_NOISE = {
    "com", "fr", "net", "org", "io", "co", "eu", "es", "de", "uk", "be", "ch",
    "www", "mail", "email", "mailer", "smtp", "jobs", "job", "career",
    "careers", "recruiting", "recrutement", "recrutements", "rh", "hr", "my",
    "app", "apply", "talent", "notification", "notifications", "no", "reply",
    "noreply", "bounce",
    # Consumer mail providers: the domain names the host, never the employer.
    # "orange" and "free" are employers too, and they are set aside anyway:
    # their recruiters write from orange.com, not orange.fr. Being wrong this
    # way costs one more question; being wrong the other way writes a false row
    # on the strength of a friend's email.
    "gmail", "googlemail", "outlook", "hotmail", "live", "msn", "yahoo",
    "icloud", "me", "protonmail", "proton", "gmx", "orange", "free", "sfr",
    "wanadoo", "laposte", "bbox",
}

# What dresses a title without naming it: a gender mention in brackets, a
# contract type or a city after a dash. Not `/`: a stuck "H/F" already falls
# through the one-letter token gap, whereas cutting there would chop two thirds
# off "Data/ML Engineer".
_TITLE_DECORATION = ("(", " - ", ",")

# The two ways a mail client announces the thread it quotes.
_QUOTE_INTRO_RE = re.compile(
    r"^\s*(le\s.*a\s+[ée]crit\s*:|on\s.*wrote\s*:)\s*$", re.IGNORECASE)

# A forward prefixes nothing with chevrons: Gmail and Outlook copy the original
# as is under a separator line. That line, then the copied header, say where
# what the sender wrote themselves stops.
_FORWARD_RE = re.compile(r"forwarded message", re.IGNORECASE)
_RULE_RE = re.compile(r"^\s*(-{5,}|_{5,})\s*$")
_HEADER_RE = re.compile(r"^\s*(de|from)\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    """An application, as attachment needs to know it."""
    job_id: str
    company: str
    title: str
    status_at: datetime | None = None


@dataclass(frozen=True)
class Match:
    job_id: str
    # "high" when two signals agree, "low" otherwise. Never anything else: the
    # pipeline reads this value to decide whether it writes or asks.
    confidence: str
    signals: tuple[str, ...]


def _fold(text: str) -> str:
    """The text stripped of its accents, its case intact.

    `tokens` folds accents and case at once; here case is precisely what is
    being read.
    """
    stripped = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in stripped if not unicodedata.combining(c))


def _named_in(text: str, word: str) -> bool:
    """True if `word` appears in `text` as a whole, capitalised word.

    It is the capital letter that separates the proper noun from the common
    word, not the number of tokens: "feel free to contact" does not name Free,
    "votre recherche de travail" does not name France Travail. Accents do not
    count, case does.
    """
    for found in re.finditer(rf"\b{re.escape(word)}\b", _fold(text),
                             re.IGNORECASE):
        if found.group()[:1].isupper():
            return True
    return False


def _company_keys(name: str) -> set[str]:
    """The two joined forms of a name: without its dressing, and with it.

    `tokens` removes "groupe", "le", "france"; a domain keeps them. "Groupe
    Adeo" reduces to ['adeo'] while groupe-adeo.com gives "groupeadeo": without
    both forms, the domain never corroborates.
    """
    keys = {"".join(tokens(name)),
            re.sub(r"[^a-z0-9]", "", _fold(name).lower())}
    return {key for key in keys if key}


def _address(sender: str) -> str:
    """The address alone, "Name <address>" header included."""
    return sender.rsplit("<", 1)[-1].rstrip(">").strip().lower()


def _domain_keys(sender: str) -> set[str]:
    """The meaningful labels of the sender's domain.

    Punctuation goes: "saint-gobain.com" must find "Saint-Gobain", whose joined
    words give "saintgobain".
    """
    address = _address(sender)
    if "@" not in address:
        return set()
    keys = set()
    for label in address.rsplit("@", 1)[-1].split("."):
        cleaned = re.sub(r"[^a-z0-9]", "", label)
        if cleaned and cleaned not in _DOMAIN_NOISE:
            keys.add(cleaned)
    return keys


def _title_tokens(title: str) -> list[str]:
    """The words of a title, its dressing removed.

    The database stores what the source publishes: "Data Engineer (H/F)", "Data
    Engineer - CDI - Paris". An email writes "Data Engineer". Requiring the
    full sequence of tokens would leave these applications at `low` forever,
    with nothing signalling it. One-letter tokens — the "h" and the "f" of the
    gender mention — distinguish nothing either.

    The cut only happens if two tokens remain before it: "(H/F) Data Engineer"
    carries its mention at the start, and cutting there would leave nothing.
    """
    head = title or ""
    for marker in _TITLE_DECORATION:
        cut = head.find(marker)
        if cut != -1 and len(tokens(head[:cut])) >= 2:
            head = head[:cut]
    return [word for word in tokens(head) if len(word) > 1]


def visible_body(body: str) -> str:
    """The body written by the sender, the quoted thread removed.

    A friend forwarding a recruiter's answer copies the original email word for
    word. Reading it as the message would move the tracking forward on the
    strength of a forward.
    """
    kept: list[str] = []
    for index, line in enumerate((body or "").splitlines()):
        if _QUOTE_INTRO_RE.match(line) or _FORWARD_RE.search(line):
            break
        if _RULE_RE.match(line):
            break
        # "De :" opens a copied header — except at the top of the body, where
        # it is the sender introducing themselves.
        if index and _HEADER_RE.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept)


def _aware(moment: datetime) -> datetime:
    """A naive datetime read as UTC, rather than raised.

    The same assumption as `build_query`, for the same argument and the same
    hourly task: an exception in a cycle running alone would cost more than an
    assumed time zone.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _contains(haystack: list[str], needle: list[str]) -> bool:
    """True if `needle` appears word for word, consecutive, in `haystack`.

    Consecutive and not scattered: "Data" here and "Engineer" thirty lines
    further do not say the email is about a Data Engineer job.
    """
    if not needle or len(haystack) < len(needle):
        return False
    width = len(needle)
    first = needle[0]
    for index in range(len(haystack) - width + 1):
        if haystack[index] == first and haystack[index:index + width] == needle:
            return True
    return False


def match_email(sender: str, subject: str, body: str, received_at: datetime,
                candidates: list[Candidate]) -> list[Match]:
    """The applications this email may concern, with their confidence.

    Confidence is high when two signals agree — the job title and, either way,
    the company's name or the sender's domain. A single signal stays low: that
    is what sends intermediaries' emails as proposals to confirm rather than as
    crooked writes.

    Two safeguards bring back to `low` what is not sure: a one-token company
    name that is not capitalised in the text, and two applications at the same
    employer that the email names equally well.
    """
    full_text = f"{subject}\n{visible_body(body)}"
    haystack = tokens(full_text)
    # The same body stripped of its one-letter tokens, for the title's
    # normalised pass: removing them on one side only would break the
    # comparison.
    haystack_short = [word for word in haystack if len(word) > 1]
    domain_keys = _domain_keys(sender)
    received_at = _aware(received_at)
    staged: list[tuple[str, Match]] = []

    for candidate in candidates:
        # An email older than the application's last movement cannot announce
        # its next one: it speaks of a state already passed.
        if candidate.status_at and received_at < _aware(candidate.status_at):
            continue

        company = tokens(candidate.company)
        # Two passes on the title, and one succeeding is enough: the first
        # catches any word-for-word quotation, the second the titles separated
        # from the email by their dressing alone.
        title_exact = tokens(candidate.title)
        title_short = _title_tokens(candidate.title)
        signals: list[str] = []

        # A one-token name is met as is in an ordinary sentence: "feel free to
        # contact" does not name Free. The capital letter tells it apart, not
        # the number of tokens.
        if company and _contains(haystack, company) and (
                len(company) > 1 or _named_in(full_text, company[0])):
            signals.append("company")
        if company and _company_keys(candidate.company) & domain_keys:
            signals.append("domain")
        # Two words at least: a one-word title distinguishes nothing, and
        # finding it in an email does not prove it speaks of that job.
        if (len(title_exact) >= 2 and _contains(haystack, title_exact)) or (
                len(title_short) >= 2 and _contains(haystack_short, title_short)):
            signals.append("title")

        if not signals:
            continue

        strong = "title" in signals and (
            "company" in signals or "domain" in signals
        )

        staged.append(("".join(company), Match(
            job_id=candidate.job_id,
            confidence="high" if strong else "low",
            signals=tuple(signals),
        )))

    # Two applications whose title the email names equally well: the shorter is
    # contained in the longer, and it would get the write. Deciding is not this
    # module's job — they all go back down, and the pipeline will ask.
    #
    # Only the title signal puts them in competition: several applications at
    # the same employer are the normal state of a search, and the Gmail query
    # brings them back together since it selects by company name. A neighbour
    # with only the `company` signal is noise, not an ambiguity.
    disputes = Counter(key for key, match in staged if "title" in match.signals)
    return [
        replace(match, confidence="low")
        if disputes[key] > 1 and match.confidence == "high" else match
        for key, match in staged
    ]
