# tests/test_session_banner_pages.py
"""Every page loads the session banner.

"View as" is read-only, and the banner is the only thing saying so on screen. A
page that forgets it shows someone else's account as if it were one's own, and
every click there ends in a 403 without explanation.

Walks the whole folder rather than a list: a page added later
(`preferences.html` from batch 3) is covered automatically. The script stays
silent on a 401, so a public page that loads it loses nothing.
"""
from pathlib import Path

import pytest

STATIC = Path("src/desk/static")
TAG = '<script src="/board/session-banner.js" defer></script>'
# The service worker's offline page (UX phase 4) shows no account and is
# served precisely when the banner's script cannot be fetched.
EXEMPT = {"offline.html"}


@pytest.mark.parametrize("page", sorted(p for p in STATIC.glob("*.html")
                                        if p.name not in EXEMPT),
                         ids=lambda p: p.name)
def test_every_page_loads_the_session_banner(page):
    assert TAG in page.read_text(encoding="utf-8")
