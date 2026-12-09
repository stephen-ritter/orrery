"""The split that decides whether a ladder edit costs a census.

`scripts/ladder_change.py` is the difference between a fold costing one gate and
a fold costing 3.3 wall hours, so the split itself has to be graded: a version
that called every ladder edit a runner change would be "safe" and would quietly
restore the marathon, and one that called a runner edit a gate-line change would
inherit greens from a machine that no longer exists. Both failures look like a
passing bench, which is exactly why this is a test and not a comment.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ANALYZER = "scripts/ladder_change.py"


def _verdict(diff: str) -> str:
    """Run the analyzer the way the resolver does: a diff in, one line out."""
    proc = subprocess.run(
        [sys.executable, ANALYZER],
        cwd=REPO,
        input=diff,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr[:300]
    return proc.stdout.strip()


def test_gate_line_moves_name_their_gates_and_nothing_else() -> None:
    """A fold re-writes two gate lines: those two gates fly, the bench does not."""
    diff = (
        "--- a/scripts/verify.sh\n"
        "+++ b/scripts/verify.sh\n"
        "@@ -89,1 +89,1 @@\n"
        '-    "live|truth-wire|the reader works|bash scripts/check_truth_wire.sh|"\n'
        '+    "live|truth-wire|the reader works [FOLDED]|'
        'bash scripts/tour_session.sh --only truth|"\n'
        "@@ -106,1 +106,1 @@\n"
        '-    "live|command-count|the law|bash scripts/check_command_count.sh|"\n'
        '+    "live|command-count|the law [FOLDED]|bash scripts/tour_session.sh --only door|"\n'
    )
    out = _verdict(diff)
    assert out.split() == ["truth-wire", "command-count"], out


def test_a_runner_change_is_the_census() -> None:
    """How gates are swept and graded is part of every verdict: nothing inherits."""
    diff = (
        "--- a/scripts/verify.sh\n"
        "+++ b/scripts/verify.sh\n"
        "@@ -324,1 +324,1 @@\n"
        '-        bash scripts/fleet.sh down </dev/null >"$LOG_DIR/sweep.log" 2>&1 || true\n'
        "+        SWEPT=1\n"
    )
    out = _verdict(diff)
    assert out.startswith("ALL"), out
    assert "runner moved" in out, out


def test_a_comment_that_quotes_a_gate_line_is_not_a_gate_line() -> None:
    """Prose about a gate must not read as a change to it.

    Otherwise a green is inherited on a story instead of on a proof.
    """
    diff = (
        "--- a/scripts/verify.sh\n"
        "+++ b/scripts/verify.sh\n"
        "@@ -40,1 +40,1 @@\n"
        "-    # the sweep runs once\n"
        '+    # the sweep runs once: "live|truth-wire|claim|cmd|" is graded after it\n'
    )
    out = _verdict(diff)
    assert out.startswith("ALL"), out


def test_an_unreadable_diff_is_the_census() -> None:
    """No lines, no answer: the safe reply to a question it cannot ask is ALL."""
    assert _verdict("--- a/scripts/verify.sh\n+++ b/scripts/verify.sh\n").startswith("ALL")
