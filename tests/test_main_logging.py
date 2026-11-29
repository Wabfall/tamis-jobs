import logging

import src.main  # noqa: F401  (configures logging on import)


def test_httpx_request_lines_stay_out_of_the_logs():
    # A Telegram API URL carries the bot token; httpx logs URLs at INFO.
    for name in ("httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)
