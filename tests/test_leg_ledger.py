"""The world's applied books, cut per leg: arithmetic that must not lie.

A total books clean while one leg robs the other. The 2026-12-05 trio climb
is the exhibit: priced 0.4703 kg, flew 0.5150 kg - 9.5 % over, with the
TOTAL impulse inside its band and both legs "delivered their commanded
impulse" - and the along-track miss went unexplained because no book was
cut by leg. ``sim/burn_probe.py::LegLedger`` cuts the cumulative truth rows
(BurnImpulseAppliedNs, FuelSpentKg) at the world's own ordinal (BurnId), so
each leg's achieved N s and kg stand beside the plan's price.

These tests drive the ledger with synthetic truth frames - the same 22-f64
rows ``TruthWatcher`` decodes - because the arithmetic is what must be right;
the achieved columns themselves stay on the truth wire (coverage.md: "the
world's applied ledger rides TRUTH, the bench's stream, never the bus").
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from sim.burn_probe import (
    FUEL_REMAINING,
    FUEL_SPENT,
    IMPULSE,
    TICKS_APPLIED,
    TRUTH_BURN_ID,
    LegLedger,
)
from sim.parts import REPO

NS_PER_KG = 300.0  # a round 1/(Isp*g0) inverse for the synthetic plant
TICK_NS = 5.0  # N s applied per synthetic tick


def frame(burn_id: int, impulse: float, spent: float, ticks: int = 0) -> tuple[float, ...]:
    """One synthetic TruthState row: zeros, with the burn/fuel columns filled."""
    row = [0.0] * 22
    row[IMPULSE] = impulse
    row[TICKS_APPLIED] = float(ticks)
    row[TRUTH_BURN_ID] = float(burn_id)
    row[FUEL_SPENT] = spent
    row[FUEL_REMAINING] = 8.0 - spent
    return tuple(row)


def test_two_legs_book_separately_from_cumulative_rows() -> None:
    """Each leg's delta is its own era's, never the running total's."""
    led = LegLedger()
    led.declare(1, 5.0 * TICK_NS, 25.0 / NS_PER_KG)  # five ticks x 5 N s = 25 N s
    led.declare(2, 4.0 * TICK_NS, 20.0 / NS_PER_KG)
    # idle frames before any burn: BurnId 0, nothing moves
    led.observe(frame(0, 0.0, 0.0))
    led.observe(frame(0, 0.0, 0.0))
    # leg 1: five ticks at 5 N s each
    for k in range(1, 6):
        led.observe(frame(1, k * TICK_NS, k * TICK_NS / NS_PER_KG, k))
    # leg 2 begins: the step to BurnId 2 is what closes leg 1's era
    for k in range(1, 5):
        led.observe(frame(2, 25.0 + k * TICK_NS, 25.0 / NS_PER_KG + k * TICK_NS / NS_PER_KG, 5 + k))
    quiet = frame(2, 45.0, 45.0 / NS_PER_KG, 9)
    led.observe(quiet)
    led.close(2, quiet, force=True)  # the flight's last leg: settle-based close

    assert led.records[1]["impulse"] == pytest.approx(25.0)
    assert led.records[1]["fuel"] == pytest.approx(25.0 / NS_PER_KG)
    assert led.records[1]["ticks"] == 5
    assert led.records[2]["impulse"] == pytest.approx(20.0)
    assert led.records[2]["fuel"] == pytest.approx(20.0 / NS_PER_KG)


def test_a_mid_era_close_is_a_gap_never_a_number() -> None:
    """The 2026-12-04 bake: the DONE word outruns the ledger by a tick.

    Closing while BurnId still reads the leg is a partial read; the ledger
    must record the hole (and the settle test must refuse), so a verdict can
    never be built on whichever frame the read happened to catch.
    """
    led = LegLedger()
    mid = frame(1, 3 * TICK_NS, 3 * TICK_NS / NS_PER_KG, 3)
    led.observe(frame(0, 0.0, 0.0))
    led.observe(mid)
    assert not led.settled(mid, 1), "BurnId equal to the leg means mid-burn: not settled"
    led.close(1, mid)
    assert led.records[1]["settled"] == 0.0
    assert "NOT BOOKED" in led.report("1", 1)

    later = frame(2, 50.0, 50.0 / NS_PER_KG, 10)
    led.observe(later)  # the step to era 2 closes era 1 exactly, at the prior frame
    assert led.records[1]["settled"] == 1.0
    assert led.records[1]["impulse"] == pytest.approx(3 * TICK_NS)


def test_era_close_reads_the_frame_before_the_step() -> None:
    """The stepping frame already carries the new era's first tick."""
    led = LegLedger()
    led.observe(frame(0, 0.0, 0.0))
    led.observe(frame(1, 10.0, 10.0 / NS_PER_KG, 2))
    # era 2's first frame has applied one more tick (to 15) than era 1's last (10)
    led.observe(frame(2, 15.0, 15.0 / NS_PER_KG, 3))
    assert led.records[1]["impulse"] == pytest.approx(10.0), (
        "the closing delta must stop at the era's last frame; taxing the new leg "
        "for the old one is the frame-steal this ledger exists to avoid"
    )


def test_reading_leg_2_before_leg_1_closed_is_refused() -> None:
    """A skipped leg turns every later delta into a guess; refuse loudly."""
    led = LegLedger()
    with pytest.raises(AssertionError, match="read in order"):
        led.expected_base(2)


def test_the_report_line_carries_applied_and_price_and_rate() -> None:
    """The one line an operator reads: delivered, priced, and the fuel rate."""
    led = LegLedger()
    led.declare(1, 25.0, 25.0 / NS_PER_KG)
    led.observe(frame(0, 0.0, 0.0))
    for k in range(1, 6):
        led.observe(frame(1, k * TICK_NS, k * TICK_NS / NS_PER_KG, k))
    step = frame(2, 25.0, 25.0 / NS_PER_KG, 5)
    led.observe(step)
    line = led.report("1", 1)
    assert "25.00 N s of 25.0 N s, 0.0833 kg priced" in line
    assert "0.0833 kg spent, 3.3 g/N s" in line


def _wire(source_path: Path) -> str:
    return source_path.read_text(encoding="utf-8")


def test_both_benchs_observe_every_truth_frame() -> None:
    """A ledger sampled only at verdict time can only restate the verdict."""
    for name in ("trio_ats.py", "hohmann_ats.py"):
        src = _wire(REPO / "sim" / name)
        assert "ledger.observe(" in src, f"{name} must feed the ledger every frame"
        assert re.search(r"ledger\.declare\(1,", src), f"{name} never prices leg 1"


def test_declared_prices_match_the_benchs_own_acceptance() -> None:
    """The ledger's CLAIM column must be the same number the gate asserts.

    Two claim columns that disagree is how instruments start fiction; trio
    prices a leg f*d over Isp*g0 (test_trio_ats pins i1 == f1*d1) and
    hohmann prices BURN_N*BURN_S the same way its require() lines do.
    """
    trio = _wire(REPO / "sim" / "trio_ats.py")
    assert trio.count("pl.i1 / (ISP_S * G0)") == 1 and trio.count("pl.i2 / (ISP_S * G0)") == 1
    hoh = _wire(REPO / "sim" / "hohmann_ats.py")
    assert "BURN1_N * BURN1_S, BURN1_N * BURN1_S / (ISP_S * G0)" in hoh
    assert "BURN3_N * BURN3_S, BURN3_N * BURN3_S / (ISP_S * G0)" in hoh


def test_the_last_leg_close_carries_the_settle_duty_in_writing() -> None:
    """force=True is honest only behind a waited settle; pin that both callers say so."""
    for name in ("trio_ats.py", "hohmann_ats.py"):
        src = _wire(REPO / "sim" / name)
        hit = re.search(r"(#|\s)ledger\.close\((?:2|3), latest, force=True\)", src)
        assert hit, f"{name} closes its last leg without the force discipline"
        before = src[max(0, hit.start() - 400) : hit.start()]
        assert "settle" in before.lower(), (
            f"{name}: force-close must document the settle it rides - forcing past "
            "an unsettled mid-burn frame re-imports the 2026-12-04 race"
        )


def test_no_nan_leaks_from_a_fuelless_plant() -> None:
    """with_fuel=False plants NaN in the fuel columns deliberately; report must cope."""
    led = LegLedger(with_fuel=False)
    led.declare(1, 10.0, None)
    led.observe(frame(0, 0.0, 0.0))
    led.observe(frame(1, 10.0, 999.0, 2))
    led.observe(frame(2, 10.0, 999.0, 2))
    rec = led.records[1]
    assert math.isnan(rec["fuel"]) and math.isnan(rec["claimed_kg"])
    line = led.report("1", 1)
    assert "10.00 N s" in line and "nan" not in line.lower()
