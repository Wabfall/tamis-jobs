# Contributing to Tamis Jobs

Issues are welcome: bugs, sources that broke, features you miss. Please
search the existing ones first.

## Pull requests

1. Open an issue first for anything beyond a small fix, so we agree on the
   approach before you spend time on it.
2. Keep the change focused, with tests: `pytest -q`, `ruff check src tests
   scripts` and `mypy src` must pass, and the browser scripts when you touch
   the board (`python -m tests.design_system_browser`).
3. Texts shown to users go through the i18n catalogue (`src/i18n/fr.json`);
   `tests/test_i18n_catalog.py` checks it.
4. A new source declares its `access_tier` honestly (`official`,
   `career_site`, `scraping`). Sources that scrape a job board's own database
   or break a site's terms are not accepted here.

## Contributor licence agreement

Tamis Jobs is published under the GNU AGPL v3, and its author also builds a
hosted service on top of it. So that both can keep using every contribution,
by submitting a pull request you agree that:

- your contribution is your own work, or you have the right to submit it;
- it is licensed to everyone under the AGPL v3, like the rest of the project;
- you also grant the project's maintainer a perpetual, worldwide,
  royalty-free, irrevocable licence to use, modify and relicense your
  contribution, including in proprietary or hosted versions.

You keep the copyright on your contribution. If you do not agree, please
open an issue describing the change instead of a pull request.
