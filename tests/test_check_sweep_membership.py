"""Every check driver is either IN the sweep or a named omission.

`scripts/verify.sh` is the ladder, and its whole claim is that the order and the
membership live in structure rather than in someone's head. Membership was the
half nobody checked: the runner's own tests proved every gate it lists has a
target, and nothing proved every target had a gate. That is how a rung can land
with a bench - `check_ground_access.sh` shipped with the contact rung and stayed
out of the sweep until the door rung added it - and the sweep still print a clean
sweep. A green ladder that quietly omits a promise is the worst kind of green.

So: a new `scripts/check_*.sh` must be added to the runner's table, or added
below. The list below is a RECORD, not an endorsement - each name is a driver the
sweep does not currently fly, and this test's only claim is that the omission is
a decision somebody has to look at, by name, rather than an accident of search
order. Removing a name from here without putting it in the runner fails the same
way: an abandoned bench should be deleted, not silently un-counted.

The list is EMPTY as of 2026-11-30, and that is the whole point of writing it
down: the six drivers that were outside the sweep - cam ack/snap/store, two-eye,
formation-eye, part-landing - were each flown solo that day against firmware
`9852c61a5f4f` (134 s, 116 s, 304 s, 295 s, 223 s, 369 s: all PASS, none needed
repair) and then given a line in the runner with the tag its dependency earns.
Every check driver in this yard is now swept. Adding a name below is therefore a
statement, not a shortcut: it says the sweep will NOT prove this promise.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
RUNNER = SCRIPTS / "verify.sh"

# Not flown by `scripts/verify.sh`. EMPTY on purpose: see the module docstring -
# a bench the sweep does not fly is a promise the ladder does not keep.
NOT_IN_THE_SWEEP: frozenset[str] = frozenset()


def gate_commands() -> set[str]:
    """Script names the runner actually invokes (its `command` column)."""
    commands = set()
    for line in RUNNER.read_text(encoding="utf-8").splitlines():
        row = re.match(r'\s*"(offline|build|live)\|([^|]*)\|([^|]*)\|([^|]*)\|', line)
        if row:
            commands.update(re.findall(r"scripts/(check_[a-z0-9_]+\.sh)", row.group(4)))
    assert commands, "no check drivers found in the runner table: did it change shape?"
    return commands


def test_the_sweep_owns_every_bench_or_names_the_exception() -> None:
    """No bench is left outside the ladder by accident."""
    drivers = {p.name for p in SCRIPTS.glob("check_*.sh")}
    flown = gate_commands()
    assert flown <= drivers | NOT_IN_THE_SWEEP, (
        f"the runner invokes check drivers that do not exist: {sorted(flown - drivers)}"
    )
    outside = drivers - flown
    assert outside == set(NOT_IN_THE_SWEEP), (
        "un-decided benches (add each to scripts/verify.sh, or name it here "
        "knowing the sweep will not prove it): "
        f"{sorted(outside ^ NOT_IN_THE_SWEEP)}"
    )
