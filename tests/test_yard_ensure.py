"""The yard-reuse predicate, graded offline.

`scripts/yard_ensure.sh` lets a family of graded laws share ONE boot instead of
paying 66 s each to re-make a plant nobody broke (measured 2026-12-09). That is
only safe if reuse is a proof, so every refusal path has to be testable without
a yard - otherwise the script gets exercised on the night it matters, which is
how a bench ends up grading a plant that is not the one it thinks it is.

The script takes its runtime from `$RUNTIME`, so these tests hand it a shim that
answers `ps` and `inspect` from a one-line-per-container state file. Nothing here
starts a container, and `YARD_ENSURE_DRY_RUN=1` keeps the script from booting one
even if a future refactor sends a command the shim does not answer.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENSURE = "scripts/yard_ensure.sh"
TWIN = "sim/scenarios/twin_ops.toml"

SHIM = """#!/usr/bin/env bash
# A stand-in for docker, answering only what yard_ensure.sh asks. The state file
# lists one running container per line: "<name>\\t<one env line>".
state="$(cat "$YARD_SHIM_STATE")"
case "$1" in
  ps)
    filter=""
    for arg in "$@"; do
      case "$arg" in --filter=*) filter="${arg#--filter=}" ;; name=*) filter="${arg#name=}" ;; esac
    done
    prefix="${filter%$}"
    while IFS=$'\\t' read -r name _env; do
      case "$name" in "$prefix"*) echo "$name" ;; esac
    done <<<"$state"
    ;;
  inspect)
    while IFS=$'\\t' read -r name env; do
      [ "$name" = "$2" ] && echo "$env"
    done <<<"$state"
    ;;
esac
exit 0
"""


def _ensure(
    tmp_path: Path, state: list[str], scenario: str = TWIN, receipt: str | None = None
) -> str:
    """Run the predicate with a shimmed runtime and report what it decided."""
    shim = tmp_path / "docker"
    shim.write_text(SHIM, encoding="utf-8")
    shim.chmod(0o755)
    state_file = tmp_path / "yard_state"
    state_file.write_text("\n".join(state) + "\n", encoding="utf-8")
    receipts = tmp_path / "receipts"
    receipts.mkdir(exist_ok=True)
    if receipt is not None:
        (receipts / f"yard_receipt.{Path(scenario).stem}").write_text(receipt, encoding="utf-8")
    proc = subprocess.run(
        ["bash", ENSURE, scenario],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "RUNTIME": str(shim),
            "YARD_SHIM_STATE": str(state_file),
            "YARD_RECEIPT_DIR": str(receipts),
            "YARD_ENSURE_DRY_RUN": "1",
        },
    )
    assert proc.returncode == 0, f"the predicate itself failed: {proc.stderr[:400]}"
    return proc.stdout


def _digest() -> str:
    out = subprocess.run(
        ["bash", "scripts/firmware.sh", "check"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    ).stdout
    found = re.search(r"\b[0-9a-f]{12}\b", out)
    assert found, f"no provenance digest in: {out[:200]}"
    return found.group(0)


def _healthy() -> list[str]:
    return [
        "orrery-world\t",
        "orrery-chief\tORRERY_SCENARIO=/work/sim/scenarios/twin_ops.toml",
        "orrery-deputy\tORRERY_SCENARIO=/work/sim/scenarios/twin_ops.toml",
    ]


def test_a_fresh_boot_records_its_receipt(tmp_path: Path) -> None:
    """A law that raised its own plant leaves the proof the next law will need."""
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    proc = subprocess.run(
        ["bash", ENSURE, "--receipt", TWIN],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "YARD_RECEIPT_DIR": str(receipts)},
    )
    assert proc.returncode == 0, proc.stderr[:300]
    written = (
        (receipts / f"yard_receipt.{Path(TWIN).stem}").read_text(encoding="utf-8").splitlines()
    )
    assert written[0] == TWIN, written
    assert written[1] == _digest(), f"the receipt must carry the firmware on disk: {written}"


def test_a_matching_yard_is_reused_and_says_so(tmp_path: Path) -> None:
    """Same scenario, whole plant, same firmware: reuse, and name the proof."""
    digest = _digest()
    out = _ensure(tmp_path, _healthy(), receipt=f"{TWIN}\n{digest}\n1700000000\n")
    assert "yard reused" in out, out
    assert digest in out, "the verdict must name the firmware it matched"
    assert "would boot" not in out


def test_no_boot_receipt_means_no_reuse(tmp_path: Path) -> None:
    """A yard somebody raised without asking has no proof, so it re-boots."""
    out = _ensure(tmp_path, _healthy())
    assert "would boot" in out and "no boot receipt" in out, out


def test_a_moved_firmware_digest_voids_the_receipt(tmp_path: Path) -> None:
    """The craft in the yard is not the craft on disk: never reuse that."""
    out = _ensure(tmp_path, _healthy(), receipt=f"{TWIN}\n{'0' * 12}\n1700000000\n")
    assert "would boot" in out and "firmware moved" in out, out


def test_a_yard_flying_another_scenario_is_not_this_gate_yard(tmp_path: Path) -> None:
    """Reusing chief's plant to grade twin_ops laws would grade the wrong plant."""
    state = [
        "orrery-world\t",
        "orrery-chief\tORRERY_SCENARIO=/work/sim/scenarios/chief.toml",
    ]
    out = _ensure(tmp_path, state, receipt=f"{TWIN}\n{_digest()}\n1700000000\n")
    assert "would boot" in out and "flies chief" in out, out


def test_a_half_dead_plant_is_refused_not_graded(tmp_path: Path) -> None:
    """One bird down is a wrong verdict, not a cheap one: the deputy is declared."""
    state = [line for line in _healthy() if "deputy" not in line]
    out = _ensure(tmp_path, state, receipt=f"{TWIN}\n{_digest()}\n1700000000\n")
    assert "would boot" in out and "orrery-deputy is not running" in out, out


def test_a_missing_world_is_refused(tmp_path: Path) -> None:
    """Vehicles without their world have no clock: nothing to grade against."""
    state = [line for line in _healthy() if "world" not in line]
    out = _ensure(tmp_path, state, receipt=f"{TWIN}\n{_digest()}\n1700000000\n")
    assert "would boot" in out and "world is not running" in out, out
