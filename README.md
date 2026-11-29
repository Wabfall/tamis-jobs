# Tamis Jobs

**The job watch that only keeps the good offers.** Tamis Jobs reads the
career pages of the employers you target every six hours, filters what does
not fit, scores the rest against your profile with an LLM, and sends you the
few offers worth your time on Telegram. A web board helps you sort them,
track your applications and prepare your interviews.

It is built for a long, selective search, not for mass applications.

Self-hosted, single process, SQLite. Interface, Telegram messages and
generated content in French and English.

## What it does

- **Collects** from the public APIs of the ATSs employers publish on
  (Greenhouse, Ashby, Lever, SmartRecruiters, Teamtailor, Breezy, Recruitee,
  RSS feeds), from France Travail's official API, and optionally from the
  JSON behind employers' own careers sites (Workday, Oracle, SuccessFactors,
  Phenom, Avature, Radancy, Eightfold…). What is asked of each source derives
  from each account's expectations (jobs, places, contracts): the **search
  plan**, with a query quota per source and a rotation between cycles.
- **Filters** by rules: country, seniority, required language, offer age,
  IT consultancies and recruiters.
- **Scores** each offer with an LLM through OpenRouter, on growth, interest
  (your passions), stack fit, disposable income compared with your reference
  city, and housing; plus your own ratings of employers.
- **Tells you**: an immediate Telegram alert above your threshold, a daily
  digest, one offer per message with 👍/👎 and application buttons.
- **The board** (web, installable on a phone): offers to sort, a workbench of
  applications with their history, follow-up dates and reminders, interview
  dates (`.ics`), an opportunities notebook, prospecting, and your
  expectations, edited in a form.
- **Email tracking** (optional): reads replies from employers in your Gmail
  to move applications forward.
- **Several accounts** on one instance, each with its own expectations,
  scores, Telegram link and LLM budget.

## Quick start

Requirements: Python 3.12, an [OpenRouter](https://openrouter.ai) API key, a
Telegram bot token from [@BotFather](https://t.me/BotFather).

```bash
cp .env.example .env                                  # secrets, see below
cp config.example.yml config.yml                      # what to collect, how to score
cp config/profile.example.yaml config/profile.yaml    # your background
pip install --require-hashes -r requirements.lock
python -m src.auth.passwords                          # prints OWNER_PASSWORD_HASH
python -m src.main
```

The board is then at <http://127.0.0.1:8081/board>. With Docker:
`docker compose up -d --build` (same three files next to `docker-compose.yml`).
Put a reverse proxy with HTTPS in front of it before exposing it: the bot
only listens on loopback.

## Configuration

**Secrets** live in `.env`, never in `config.yml`:

| Variable | Role |
|---|---|
| `TELEGRAM_TOKEN` | The bot's token |
| `OPENROUTER_API_KEY` | Scoring, refinement, generated content |
| `OWNER_EMAIL` | Account #1 (administrator), created at first start |
| `OWNER_PASSWORD_HASH` | Its password hash, from `python -m src.auth.passwords`, between single quotes |
| `FRANCE_TRAVAIL_CLIENT_ID` / `_SECRET` | Optional: France Travail's API (francetravail.io) |
| `GMAIL_CLIENT_ID` / `_SECRET` / `_REFRESH_TOKEN` | Optional: email tracking (`python scripts/gmail_authorise.py`, from a machine with a browser) |
| `BOARD_URL` | Optional: the board's public origin, for the "open in the board" buttons |

**`config.yml`** says what to collect and how to score. Start from
`config.example.yml`, whose header lists what changes most from one person
to another: the places you prefer, what "passion" means for you, your
reference city and income, the employer boards to read, how you rate
employers without a board. Each account then refines its own expectations
on the board (`/board/preferences`).

**`config/profile.yaml`** is the background the model reads to score and
write for account #1 until it fills its expectations on the board.

## Telegram

Each account links its Telegram from `/board/preferences`.

| Command | Effect | Who |
|---|---|---|
| `/top` | Best offers still open | everyone |
| `/search <word>` | Search by title or company | everyone |
| `/add <address>`, or the address alone | Adds that offer, private to you, scored and placed in your workbench | everyone |
| `/stats` | Volumes, rejection reasons, measured salary bias | everyone |
| `/tracking` | Where each of your applications stands | everyone |
| `/pause` / `/resume` | Mutes / turns back on your notifications | everyone |
| `/language [fr\|en]` | Shows or changes the account's language | everyone |
| `/rescore`, `/recheck`, `/reconsider` | Recomputes scores, re-judges kept or rejected offers | admin |
| `/skills`, `/market` | Skills asked and missing, which boards really hire | admin |

## Sources and their tiers

Every source declares how it reaches its offers:

| Tier | What it reads |
|---|---|
| `official` | An API or a feed published for others to read |
| `career_site` | The undocumented JSON behind an employer's own careers site |
| `scraping` | A job board's own database, or a site whose terms forbid it — none in this repository |

`sources.allowed_tiers` in `config.yml` chooses which tiers collect (all by
default). **You are responsible for how you use each source**: read their
terms, keep the request rates low, and do not republish what you collect.

## Extensions

Code kept outside this repository plugs in at start through
`src/extensions.py`: an installed package declaring an entry point in the
group `job_hunter.extensions`, or a module named in `JOB_HUNTER_EXTENSIONS`
(comma-separated). Its `register(registry)` may add ATS families, sources,
query planners for the search plan, job boards for the admin's monitoring,
web routes, named services the core calls (for instance the application file
written by the model, or the CV import), and feature flags the pages read
from `/board/api/me` to show their buttons. An element marked
`data-feature="<name>"` stays hidden until its feature is listed.
`extensions.required` in `config.yml` makes the start stop if one of them
did not load.

## Languages

French and English. The English text is the message id;
`src/i18n/fr.json` maps it to French, and a missing entry falls back to
English. Each account stores its language; on the web, the FR · EN switch in
the sidebar changes it, in Telegram `/language`. To add a language: add its
code to `src/i18n/__init__.py`, create `src/i18n/<code>.json` with the same
keys as `fr.json`, and give the prompts in `src/prompts.py` its name.

## Development

```bash
pip install -r requirements-dev.txt
pytest -q
ruff check src tests scripts
mypy src
pip install playwright==1.48.0 && python -m playwright install chromium
python -m tests.design_system_browser      # and opportunities_browser, app_browser
```

The board's design system is described in
[docs/design-system.md](docs/design-system.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) (it includes a contributor licence
agreement) and [SECURITY.md](SECURITY.md) for vulnerabilities.

## License

[GNU AGPL v3](LICENSE). If you run a modified version for others over a
network, you must offer them its source.
