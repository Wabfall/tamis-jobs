import os

from src.config import load_config
from tests.conftest import EXAMPLE_CONFIG


def test_every_configured_name_reaches_its_source(monkeypatch):
    """`names` must apply to every ATS family, not only the default branch.

    Workday's company is its tenant ("cc" for Chanel, "alliancewd" for
    Renault): without the configured name, liked-company bonuses never match.
    """
    monkeypatch.setenv("TELEGRAM_TOKEN", os.environ.get("TELEGRAM_TOKEN", "x"))
    monkeypatch.setenv("TELEGRAM_CHAT_ID", os.environ.get("TELEGRAM_CHAT_ID", "1"))
    from src.main import build_sources
    config = load_config(EXAMPLE_CONFIG)
    by_board = {getattr(s, "board", None): s for s in build_sources(config)}
    for company in config.companies:
        if not company.names:
            continue
        key = company.tenant if company.ats == "workday" else company.board
        source = by_board.get(key) or by_board.get(company.board)
        assert source is not None, company.board
        assert getattr(source, "display_name", None) == company.names[0], company.board
