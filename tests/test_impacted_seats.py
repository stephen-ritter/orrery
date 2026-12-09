"""The bench answers "what do I owe to fly" as a computation, not a reflex.

Two halves, both graded here: which seats a diff re-flies (and the safe-side rule
that an unaccountable path means ALL), and whether the CENSUS is overdue - because
the census tier only saves time honestly if something keeps saying out loud what
it is holding back.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESOLVER = "scripts/impacted_seats.sh"


def _stub(path: Path, body: str) -> str:
    """An executable resolver stand-in, returned as a path (never a command line)."""
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _run(*args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        ["bash", RESOLVER, *args],
        cwd=REPO,
        env={**os.environ, **(env or {})},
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


def test_the_answer_is_stdout_for_every_verdict() -> None:
    """The resolver's own header: "Exit 0 always; the ANSWER is stdout".

    This was violated in exactly one branch - the ladder-runner-moved verdict, the
    single most consequential answer the file produces - so every caller doing
    `seats=$(bash scripts/impacted_seats.sh)` read an empty string and concluded
    nothing was owed. A verdict a caller cannot capture is not a verdict.
    """
    offenders = [
        line.strip()
        for line in (REPO / RESOLVER).read_text(encoding="utf-8").splitlines()
        if re.search(r'echo\s+"(ALL|NONE)\b.*>&2', line)
    ]
    assert not offenders, f"verdicts written where callers cannot read them: {offenders}"


def test_the_census_debt_asks_the_resolver_rather_than_holding_its_own_rule(
    tmp_path: Path,
) -> None:
    """One home for "is the census owed", and it is the resolver's.

    Stubbed here because the real answer depends on tonight's history: the ladder's
    runner did move, so tonight's verdict is OWED, and a test that asserted that
    would rot the next time someone flew a census. What is stable is the WIRING -
    an ALL from the resolver must become OWED, and a seat list must not.
    """
    owed = tmp_path / "resolver_says_all.sh"
    owed = _stub(owed, 'echo "ALL (stubbed)"')
    quiet = tmp_path / "resolver_says_none.sh"
    quiet = _stub(quiet, "echo 'NONE'")

    out = _run("--debt", "HEAD", env={"IMPACT_RESOLVER": str(owed)}).strip()
    assert out.startswith("OWED"), out
    assert "runner" in out and "--census" in out, out

    out = _run("--debt", "HEAD", env={"IMPACT_RESOLVER": str(quiet)}).strip()
    assert out.startswith("current:"), out


def test_an_override_that_is_a_path_and_not_a_command_line(tmp_path: Path) -> None:
    """`"$name args"` is ONE word to bash, and the failure is an empty verdict.

    The first draft of the override wrote exactly that, so the real resolver was
    never consulted and the ladder printed "current" all evening while its own
    resolver said ALL. A stub whose name contains a space proves the shape stays a
    path, not a hand-assembled command string.
    """
    stub = tmp_path / "resolver with spaces.sh"
    stub = _stub(stub, 'echo "ALL (stubbed)"')
    out = _run("--debt", "HEAD", env={"IMPACT_RESOLVER": str(stub)}).strip()
    assert out.startswith("OWED"), f"a path the shell must quote was not honoured: {out}"
