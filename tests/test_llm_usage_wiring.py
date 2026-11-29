"""Safeguard: the counter is plugged in wherever the model is paid for.

Reads the source, like tests/test_no_public_bind.py: `main()` does not run in
tests (Telegram, OpenRouter), and an omission here would break nothing — it
would only make the admin page wrong, at zero, without noise.
"""
from pathlib import Path

import pytest


@pytest.mark.parametrize("path", ["src/main.py", "scripts/backfill_annotations.py"])
def test_the_client_is_built_with_the_counter(path):
    source = Path(path).read_text(encoding="utf-8")

    assert "usage_db=db" in source
    assert "price_per_mtok_in=config.llm.price_per_mtok_in" in source
    assert "price_per_mtok_out=config.llm.price_per_mtok_out" in source
