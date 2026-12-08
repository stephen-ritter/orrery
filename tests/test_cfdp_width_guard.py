"""Every seat that moves a CFDP file asserts the transaction-id width first.

Measured 2026-12-08: the station's CFDP counter crossed 256 mid-sweep while the
wire carried ids in a one-byte field. Fourteen seats went red at once, every one
of them blaming its own airgap, while the craft had in fact received and retained
the file - it could only echo the id that FIT (the bench's 23__268 came home as
transaction 23:12), so the engine raised "Unknown transaction" instead of a
completion and each seat sat out its 120 s wait. The counter lives in redis and
only goes up, so no restart cured it.

scripts/cfdp_seq_width.sh --check is the cheap read-only guard: one grep on the
station's own MIB, refusing a seat that would otherwise spend two minutes
discovering the cliff as a timeout. This test is the ratchet - a new transfer
seat that forgets the guard fails here, in the offline tier, instead of joining
the fourteen.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VERIFY = REPO / "scripts/verify.sh"

# the seats whose verdict waits on a CFDP completion (the fourteen of 2026-12-08,
# plus the upload seat that found the bug)
CFDP_SEATS = {
    "append-ats",
    "append-refusals",
    "append-rollover",
    "append-jump",
    "switch-drain",
    "ops-replay",
    "hohmann",
    "subsecond",
    "months-tag",
    "cam-record",
    "cam-downlink",
    "cam-ack",
    "cf-put",
    "rendezvous",
}
GUARD = "cfdp_seq_width.sh"


def _drivers() -> dict[str, str]:
    """Seat name to driver path, straight out of the gate registry."""
    found: dict[str, str] = {}
    for line in VERIFY.read_text(encoding="utf-8").splitlines():
        parts = line.split("|")
        if len(parts) > 3 and parts[1].strip() in CFDP_SEATS:
            m = re.search(r"scripts/(check_[a-z0-9_]+|fly_[a-z0-9_]+)\.sh", line)
            if m:
                found[parts[1].strip()] = f"scripts/{m.group(1)}.sh"
    return found


def test_every_cfdp_seat_is_named_in_the_registry() -> None:
    """A seat renamed out of the registry must not quietly leave the guard behind."""
    missing = CFDP_SEATS - set(_drivers())
    assert not missing, f"CFDP seats with no driver in verify.sh: {sorted(missing)}"


def test_each_transfer_seat_refuses_before_the_cliff() -> None:
    """The guard runs at the top of the driver, so a drifting station is named early."""
    offenders = []
    for seat, driver in sorted(_drivers().items()):
        body = (REPO / driver).read_text(encoding="utf-8")
        if GUARD not in body or "--check" not in body.split(GUARD, 1)[1][:200]:
            offenders.append(f"{seat} ({driver})")
    assert not offenders, (
        f"transfer seats that would fly into the id-width cliff: {offenders} - "
        f"add `{GUARD} --check` to the driver's preconditions"
    )
