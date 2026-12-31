"""The integration starts, reloads and stops in a real Home Assistant without a complaint in the log."""

from __future__ import annotations

import json
import subprocess
import sys

from custom_components.mbapi2020.const import MERCEDESME_COMPONENTS

from .conftest import REPO_ROOT

# Home Assistant writes this for every custom integration
EXPECTED = "which has not been tested by Home Assistant"


def test_startup() -> None:
    """Every platform has entities, also after a reload, and nobody has to look at the log.

    A failure without a change of the code means that a new Home Assistant or Python has
    plans: the line in the log tells which part of the integration has to be adapted.
    """
    process = subprocess.run(
        [sys.executable, "-m", "tests.start_home_assistant"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)

    complaints = [line for line in result["log"] if EXPECTED not in line]
    assert not complaints, "\n".join(complaints)
    assert result["state"] == "loaded"
    assert set(result["entities"]) == {platform.value for platform in MERCEDESME_COMPONENTS}
    assert result["entities_after_reload"] == result["entities"]
    assert result["state_after_unload"] == "not_loaded"
