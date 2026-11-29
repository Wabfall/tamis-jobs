"""Runs the front end's only executable test, `tests/board_clicks.js`.

`board.js` is a viewer and the plan provides no suite for it. But a defect
there cost a debugging session: judging a job made it leave the current filter,
its buttons disappeared with it, and the next click fell into the void — no
request, no message. Seen from the page, "Non" did not work.

The script mounts a minimal DOM, really clicks and looks at what goes out on
the network. It is skipped when `node` is missing, so as not to impose a
dependency on someone who only does Python.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "board_clicks.js"
STATIC = Path(__file__).parent.parent / "src" / "desk" / "static"


@pytest.mark.skipif(shutil.which("node") is None,
                    reason="node absent : le front n'est pas verifiable ici")
def test_the_page_rates_comments_and_keeps_its_rows_under_the_default_filter():
    done = subprocess.run(
        ["node", str(SCRIPT), str(STATIC)],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
