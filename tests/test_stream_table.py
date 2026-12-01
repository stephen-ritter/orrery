"""The world->wire table lives in the registry (FACTORY rung 4a).

The seven if-lines this replaced carried their own surrender in a
docstring - fitting a part "is meant to cost one ``if`` line in this
function plus its provider method" - shared rig code every new frame row
had to open, with the publish order the digest ledger hashes woven into
the control flow. These tests pin the law that replaced them: the walk
reproduces the flown order byte for byte, the firmware digest stays blind
to world wiring (a re-slotted world must never demand a mission rebuild,
while a new container always does), and half a wire - a slot without a
fact, a fact without a slot - refuses the load by name.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

import sim.forge_scenario as forge
from sim.parts import REPO, Part, load_registry, registry_digest

REGISTRY = REPO / "registry" / "parts.toml"

# The order the yard has flown since before the factory existed: the OBC's
# own view leads, gnss rides second. The registry FILE starts with gnss -
# the two orders legitimately differ, which is exactly why the stream
# order is legislated by slot and not inherited from file trivia. The tail
# is the append-only law in action: sunaspect joined as slot eight without
# any earlier frame moving - a mid-chain move is what this pin turns red.
FLOWN_ORDER = [
    "onboard",
    "gnss",
    "attitude",
    "opnav",
    "camstate",
    "fuel",
    "contact",
    "sunaspect",
    "power",
]


def _streamed() -> list[Part]:
    rows = [p for p in load_registry() if p.stream_slot]
    return sorted(rows, key=lambda p: p.stream_slot)


def test_walked_order_is_the_flown_order() -> None:
    """The digest ledger hashes publish order; the walk must not move it."""
    assert [p.name for p in _streamed()] == FLOWN_ORDER


def test_slots_are_dense_from_one() -> None:
    """A skipped slot is a silent reshuffle of a hashed stream - refuse."""
    assert [p.stream_slot for p in _streamed()] == list(range(1, len(FLOWN_ORDER) + 1))


def test_file_order_and_stream_order_legitimately_differ() -> None:
    """Slots exist because the file's order is NOT the wire's - pin that."""
    file_order = [p.name for p in load_registry() if p.stream_slot]
    assert file_order != FLOWN_ORDER
    assert file_order[0] == "gnss" and FLOWN_ORDER[0] == "onboard"


def test_rig_knows_every_row_by_name() -> None:
    """The import-time refusal already ran; assert positively anyway."""
    for p in _streamed():
        assert p.presence in forge.STREAM_FACTS
        assert p.provider in forge.STREAM_PROVIDERS


def test_firmware_digest_blind_to_stream_wiring() -> None:
    """World wiring is not firmware semantics: unwire every row, same hash.

    The complement is already pinned in test_fit_handshake (a new topic or
    container MUST move the digest); this is the half that keeps a rung-4
    landing from re-anchoring the yard for a fact no firmware can observe.
    """
    parts = load_registry()
    unwired = [dataclasses.replace(p, stream_slot=0, presence="", provider="") for p in parts]
    assert registry_digest(parts) == registry_digest(unwired)


def _mutated(tmp_path: Path, old: str, new: str, count: int = 1) -> Path:
    text = REGISTRY.read_text(encoding="utf-8")
    assert old in text
    out = tmp_path / "parts.toml"
    out.write_text(text.replace(old, new, count), encoding="utf-8")
    return out


def test_duplicate_slot_refuses(tmp_path: Path) -> None:
    """Two frames claiming one published place stops the load.

    Attitude's slot 3 becomes opnav's 4: the collision is a wire truth,
    not a warning, because both would stream into one hashed position.
    """
    with pytest.raises(ValueError, match="one publish slot"):
        load_registry(_mutated(tmp_path, "stream_slot = 3", "stream_slot = 4"))


def test_gap_in_slots_refuses(tmp_path: Path) -> None:
    """A missing number in the sequence is a frame that vanished quietly."""
    with pytest.raises(ValueError, match="skip a number"):
        load_registry(_mutated(tmp_path, "stream_slot = 2", "stream_slot = 42"))


def test_streamed_row_without_a_provider_refuses(tmp_path: Path) -> None:
    """Half a wire names the row and the missing half."""
    with pytest.raises(ValueError, match=r"attitude.*names no provider"):
        load_registry(_mutated(tmp_path, 'provider = "attitude_state"', 'provider = ""'))


def test_presence_without_a_slot_is_half_a_wire() -> None:
    """A fact that streams nothing is the same lie, mirrored."""
    from sim.parts import _validate_stream_law  # the law this test owns

    row = next(p for p in load_registry() if p.stream_slot)
    ghost = dataclasses.replace(row, name="ghost", stream_slot=0, presence="plant_nav", provider="")
    with pytest.raises(ValueError, match="ghost"):
        _validate_stream_law([*load_registry(), ghost], Path("synthetic"))
