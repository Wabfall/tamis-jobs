"""The `q=` string sent to Gmail, rebuilt every cycle from the database.

It is the batch's real safeguard, and it must be said clearly: the
`gmail.readonly` scope technically gives access to the whole mailbox. What
bounds what goes through the container is not the scope, it is this string.
Google only returns what it designates; the rest of the mailbox never leaves
Google's servers.

The accepted price: a relevant email, from an unexpected sender and not naming
the company, will be missed.
"""
from datetime import datetime, timezone

# Beyond this, Gmail truncates or refuses the query — and does not say which
# company is at fault: it returns zero results, which looks like "nothing new".
# The most recently moved applications go first, they are the ones awaiting a
# reply.
MAX_COMPANIES = 40


def _phrase(value: str) -> str:
    """A term between quotes, its own quotes removed.

    A quote in a company name would break the whole query, and the failure
    would be silent: zero results, indistinguishable from a quiet mailbox.
    """
    return '"' + str(value or "").replace('"', " ").strip() + '"'


def build_query(db, senders: list[str], since: datetime,
                max_companies: int = MAX_COMPANIES, *, user_id: int) -> str:
    """The cycle's query, or the empty string if there is nothing to search
    for.

    The empty string is an answer, not a failure: on a new installation, with
    no open application nor declared sender, there is no legitimate query — and
    above all not the one that would bring back the whole mailbox.

    A naive `since` is treated as UTC rather than raising: the task runs alone
    every hour, and an exception there would cost more than an explicit time
    zone assumption.
    """
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)

    companies: list[str] = []
    seen: set[str] = set()
    for row in db.get_open_applications(user_id=user_id):
        name = (row["company"] or "").strip()
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        if not name.replace('"', "").strip():
            continue
        companies.append(name)
        if len(companies) >= max_companies:
            break

    terms = [f"from:{sender}" for sender in senders if sender]
    terms += [_phrase(name) for name in companies]
    if not terms:
        return ""

    # `after:` in seconds since the epoch rather than YYYY/MM/DD: the window is
    # hourly, a day granularity would read again every cycle everything that
    # arrived since midnight.
    return f"({' OR '.join(terms)}) after:{int(since.timestamp())}"
