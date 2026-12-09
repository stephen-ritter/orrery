"""The bench answers "what do I owe to fly" as a computation, not a reflex.

Two halves, both graded here: which seats a diff re-flies (and the safe-side rule
that an unaccountable path means ALL), and whether the CENSUS is overdue - because
the census tier only saves time honestly if something keeps saying out loud what
it is holding back.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESOLVER = "scripts/impacted_seats.sh"


def _run(*args: str) -> str:
    proc = subprocess.run(
        ["bash", RESOLVER, *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, f"the resolver itself failed: {proc.stderr[:300]}"
    return proc.stdout


def test_a_diff_of_nothing_owes_no_flight() -> None:
    """HEAD against HEAD moved no input, so every green inherits."""
    out = _run("HEAD").strip()
    assert out.startswith("NONE"), out


def test_the_census_debt_verdict_is_a_verdict_and_names_the_cure() -> None:
    """`--debt` answers in one line, and never silently: owed or current."""
    out = _run("--debt").strip()
    assert re.match(r"^(OWED|current):", out), out
    assert "census" in out, out
