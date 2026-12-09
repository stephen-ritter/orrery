"""A fold is only as real as its entry here.

The sweep rework retires live seats into phases (owner ruling, 2026-12-09). The
ladder records a fold as a `[FOLDED ...]` note on the registry line;
docs/fold_log.md records what paid for it - the claim, the home, the live proof,
the residual risk. Either half alone can lie: a note with no proof is a claim
retired on hope, and an entry with no note is a seat that no longer exists. This
test holds them together, offline, in milliseconds.

It also holds the fold's shape: a phase must exist, and a phase must not boot a
yard. Both of those were broken by hand at some point tonight, which is exactly
the kind of mistake that should be loud at review time instead of expensive on a
sweep night.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REGISTRY = REPO / "scripts" / "verify.sh"
LOG = REPO / "docs" / "fold_log.md"


def _folded_gates() -> dict[str, str]:
    """Every live registry line marked FOLDED, with the phase the note names."""
    gates: dict[str, str] = {}
    for line in REGISTRY.read_text(encoding="utf-8").splitlines():
        if not line.startswith('    "live|'):
            continue
        fields = line.strip()[1:-1].split("|")
        if "FOLDED" not in fields[2]:
            continue
        named = re.search(r"into (scripts/phase_[a-z0-9_]+\.sh)", fields[2])
        gates[fields[1]] = named.group(1) if named else ""
    return gates


def _logged_gates() -> dict[str, str]:
    """Every `## gate` section in the fold log, with the home it names."""
    text = LOG.read_text(encoding="utf-8")
    gates: dict[str, str] = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        name, _, body = block.partition("\n")
        name = name.strip()
        # Gate-shaped headings only: `## truth-wire`. Prose headings like
        # "## Attempts that were rejected" are narrative, not retirements.
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            continue
        home = re.search(r"`(scripts/phase_[a-z0-9_]+\.sh)`", body)
        gates[name] = home.group(1) if home else ""
    return gates


def test_the_fold_log_matches_the_ladder() -> None:
    """A fold note without an entry is a claim retired on hope, and vice versa."""
    folded, logged = _folded_gates(), _logged_gates()
    assert set(folded) == set(logged), (
        f"folded in the ladder but unrecorded: {sorted(set(folded) - set(logged))}; "
        f"recorded but not folded: {sorted(set(logged) - set(folded))}"
    )


def test_every_fold_names_a_home_that_exists_and_states_its_proof() -> None:
    """Each entry must point at a real phase and record the run that paid for it."""
    for gate, home in _folded_gates().items():
        assert home, f"'{gate}' is folded but its note does not name a phase"
        assert (REPO / home).is_file(), f"'{gate}' is folded into a missing {home}"
        block = re.search(
            rf"^## {re.escape(gate)}\n(.*?)(?=^## |\Z)",
            LOG.read_text(encoding="utf-8"),
            re.M | re.S,
        )
        assert block, f"no fold-log entry for '{gate}'"
        body = block.group(1)
        assert "Live proof" in body, f"'{gate}' has no live proof line: nothing was flown"
        assert "PASS" in body, f"'{gate}'s proof line does not record a PASS"
        assert "Claim" in body, f"'{gate}' never states the claim that moved"


def test_retirement_deletes_the_wrapper_instead_of_parking_it() -> None:
    """The house law, from the check_trio precedent of 2026-12-05.

    "An abandoned bench should be deleted, not silently un-counted." An attic
    directory is that law's loophole: `scripts/check_*.sh` is what the membership
    test reads, so a wrapper moved into `scripts/attic/` leaves the sweep's sight
    without leaving the tree. Retirement means `git rm`, with the proof on
    docs/fold_log.md and the bytes in history.
    """
    parked = REPO / "scripts" / "attic"
    assert not parked.exists() or not any(parked.iterdir()), (
        "scripts/attic/ holds retired wrappers: delete them and cite the fold-log entry"
    )
    for line in REGISTRY.read_text(encoding="utf-8").splitlines():
        if "attic" in line:
            raise AssertionError(
                f"a registry line still points into the attic: {line.strip()[:100]}"
            )


def test_a_phase_grades_a_standing_yard_and_boots_nothing() -> None:
    """Every phase the ladder flies: refuses an empty yard, names no boot it runs."""
    for phase in sorted(REPO.glob("scripts/phase_*.sh")):
        shell = phase.read_text(encoding="utf-8")
        assert "orrery-world" in shell, f"{phase.name} does not refuse when no world stands"
        executable = "\n".join(
            line for line in shell.splitlines() if not re.match(r"^\s*(#|echo)", line)
        )
        assert "fleet.sh" not in executable, f"{phase.name} boots a yard; a phase never boots"
