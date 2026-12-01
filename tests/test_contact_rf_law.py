"""The independent power recompute, pinned as pure arithmetic.

GROUND-LINK(c) step 5 delivered what the step-(c) plan promised: a probe
that re-adds the link budget from the DECLARED hardware instead of trusting
the wire. These tests pin that arithmetic on hand-computed golden values -
independent of Basilisk here, so the bench's live agreement is a real
cross-check and not two callers of one helper agreeing with themselves.

The boundary of the claim matters (and is why the third law is a BAND):
FSPL and RxPower are what the scenario declares; the NOISE is the module's
own opinion (a sky/ambient model no probe should re-derive), so the probe
inverts the row for the implied system temperature and grades it physical.
"""

from __future__ import annotations

import math
from pathlib import Path

from sim.contact_probe import (
    _K_BOLTZMANN,
    derive_system_temp_k,
    recompute_fspl_db,
    recompute_rx_power_dbw,
    tie_hardware,
)

SCENARIO = Path("sim/scenarios/contact_door.toml")


def test_declared_hardware_reads_the_toml_over_the_schema_defaults() -> None:
    """What the TOML says wins; what it omits comes from bskforge, not us."""
    hw = tie_hardware(SCENARIO, "bench_gate")
    assert hw == {
        "tx_power_w": 100.0,  # declared [[spacecraft.link]] antenna
        "tx_gain_db": 30.0,
        "tx_eta": 0.95,  # bskforge's own default, imported not restated
        "rx_gain_db": 40.0,  # declared [[ground_station]] antenna
        "rx_eta": 0.95,
        "freq_hz": 8.4e9,
        "rx_noise_temp_k": 290.0,  # omitted -> the schema's default receiver
        "rx_bandwidth_hz": 20e6,
    }


def test_no_tie_is_absence_not_zeros() -> None:
    """A station the scenario radios nowhere returns None, not a fake budget."""
    assert tie_hardware(Path("sim/scenarios/chief.toml"), "bench_gate") is None


class TestFsplIsGeometry:
    """FSPL = 20 log10(4 pi d / lambda): the one law nothing else can own."""

    def test_golden_value_at_the_measured_aos_range(self) -> None:
        """643 km at 8.4 GHz - the range the AOS row actually spoke.

        The golden was computed by hand from exact SI constants first, the
        code made to agree second - that order is the whole point.
        """
        assert abs(recompute_fspl_db(643.0, 8.4e9) - 167.0976) < 1e-3

    def test_double_range_costs_the_textbook_six_decibels(self) -> None:
        """Doubling the distance costs 20 log10(2) dB - geometry, nothing else."""
        delta = recompute_fspl_db(1286.0, 8.4e9) - recompute_fspl_db(643.0, 8.4e9)
        assert abs(delta - 20.0 * math.log10(2.0)) < 1e-9


class TestRxPowerIsDeclaredHardwareReSummed:
    """EIRP + G_rx - FSPL, every term from a declaration.

    The shape is linkBudget.cpp's own: P_eirp = P_tx + eta + D;
    G_rx = D + eta.
    """

    @staticmethod
    def _hw() -> dict:
        return {
            "tx_power_w": 100.0,
            "tx_gain_db": 30.0,
            "tx_eta": 0.95,
            "rx_gain_db": 40.0,
            "rx_eta": 0.95,
            "freq_hz": 8.4e9,
            "rx_noise_temp_k": 290.0,
            "rx_bandwidth_hz": 20e6,
        }

    def test_golden_link_at_the_measured_range(self) -> None:
        """The AOS pass: EIRP 49.78 dBW + G_rx 39.78 dBi - FSPL 167.10 dB."""
        fspl = recompute_fspl_db(643.0, self._hw()["freq_hz"])
        assert abs(recompute_rx_power_dbw(self._hw(), fspl) + 77.5431) < 1e-3

    def test_half_the_efficiency_costs_exactly_three_decibels(self) -> None:
        """Radiation efficiency rides BOTH ends, so lossy twice costs 6.02 dB."""
        fspl = recompute_fspl_db(643.0, 8.4e9)
        lossy = {**self._hw(), "tx_eta": 0.475, "rx_eta": 0.475}
        drop = recompute_rx_power_dbw(self._hw(), fspl) - recompute_rx_power_dbw(lossy, fspl)
        assert abs(drop - 6.0206) < 0.001


def test_system_temperature_round_trips_through_the_inversion() -> None:
    """The noise reading is exact algebra: Rx - CNR = 10 log10(k T_S B)."""
    bandwidth = 20e6
    for t_sys in (290.0, 495.0, 30259.0):
        p_n_dbw = 10.0 * math.log10(_K_BOLTZMANN * t_sys * bandwidth)
        rx_dbw = -77.5431
        cnr_db = rx_dbw - p_n_dbw
        assert abs(derive_system_temp_k(rx_dbw, cnr_db, bandwidth) - t_sys) < 1e-6 * t_sys
