"""The law ledger must mirror the gate registry, always.

The sweep rework (owner ruling, 2026-12-09) retires seats only when each
claim has a named, cheaper home - and that map lives in docs/law_ledger.md,
generated from scripts/verify.sh. A stale ledger is worse than none: a seat
retired against yesterday's registry could orphan yesterday's claim. So the
mirror itself is gated here, offline, in milliseconds: registry and ledger
must list the same gates, and any drift says which way and what to run.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TIERS = ("offline", "build", "live", "census")


def _registry_gates() -> set[str]:
    gates = set()
    for line in (REPO / "scripts" / "verify.sh").read_text(encoding="utf-8").splitlines():
        parts = line.strip().strip('",').split("|")
        if len(parts) >= 3 and parts[0] in TIERS:
            gates.add(parts[1].strip())
    return gates


def _ledger_gates() -> set[str]:
    text = (REPO / "docs" / "law_ledger.md").read_text(encoding="utf-8")
    return {m.group(1) for m in re.finditer(r"^\| `([^`]+)` \|", text, re.M)}


def test_ledger_mirrors_the_registry() -> None:
    """Registry and ledger must list the same gates; drift says what to regenerate."""
    registry, ledger = _registry_gates(), _ledger_gates()
    assert registry == ledger, (
        f"law ledger is stale - in registry only: {sorted(registry - ledger)}, "
        f"in ledger only: {sorted(ledger - registry)}; run: bash scripts/law_ledger.sh"
    )


def test_every_live_seat_states_a_claim() -> None:
    """A seat whose claim line is empty tests nothing anyone can retire or trust."""
    missing = []
    for line in (REPO / "scripts" / "verify.sh").read_text(encoding="utf-8").splitlines():
        parts = line.strip().strip('",').split("|")
        if len(parts) >= 3 and parts[0] == "live" and not parts[2].strip():
            missing.append(parts[1].strip())
    assert not missing, f"live seats with an empty claim (say what can fail): {missing}"
