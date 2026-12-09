"""Contact rung, world side: the horizon speaks, the craft hears nothing.

The plant question these tests ride (no flight software anywhere): a vehicle
that references a station gets one sampled verdict frame per tick - read off
the groundLocation module's OWN AccessMsg, unioned across its stations - and
a vehicle that references none ships no frame at all. The numbers are graded
against first-principles equatorial geometry the bskforge ground tests already
pinned (station at lon 0, min elevation 5 deg, 600 km circular orbit): the
overhead bird reads near-nadir, the antipodal bird stays dark with a NEGATIVE
elevation (truth never blanks), and the union rule picks visibility by OR and
geometry by the best station.

The station feeds no physics: every assertion here reads verdicts; the
trajectory question (digests unchanged) was the live bench's, retired with
the seat fleet on 2026-12-09.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from bskforge.loader import validate_scenario

from codegen.eds_sources import CFS
from sim import forge_scenario as fz
from sim.eds_link import available, decode_contact_state
from sim.parts import fit_bit

pytestmark = [
    pytest.mark.skipif(not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"),
    pytest.mark.skipif(not available(), reason="run edslink/build.sh to build the EDS database"),
]

MUE = 3.986004418e14  # [m^3/s^2] Earth gravitational parameter
RE = 6378137.0  # [m] Earth equatorial radius (sphere in these tests)
ALT = 600.0e3  # [m] test orbit altitude
R_ORB = RE + ALT  # [m] orbit radius
V_CIRC = math.sqrt(MUE / R_ORB)  # [m/s] circular speed at ALT


def vehicle(
    name: str,
    longitude_deg: float,
    stations: list[str],
    tie: dict | list[dict] | None = None,
) -> dict:
    """A hub-only vehicle on an equatorial circular orbit over ``longitude_deg``.

    ``tie`` is an optional ``[[spacecraft.link]]`` body: passing one radios
    the named site (GROUND-LINK c) - a craft antenna and the floor its
    receiver needs, declared exactly as a scenario would.
    """
    lam = math.radians(longitude_deg)
    doc: dict = {
        "name": name,
        "ground_stations": stations,
        "orbit": {
            "type": "rv",
            "rv": {
                "position": [R_ORB * math.cos(lam), R_ORB * math.sin(lam), 0.0],
                "velocity": [-V_CIRC * math.sin(lam), V_CIRC * math.cos(lam), 0.0],
            },
        },
    }
    if tie is not None:
        doc["link"] = tie if isinstance(tie, list) else [tie]
    return doc


def station(
    name: str,
    longitude_deg: float,
    min_elevation: float = 5.0,
    *,
    radio: bool = False,
    antenna: dict | None = None,
) -> dict:
    """An equatorial registry row at ``longitude_deg``; ``radio`` gives it an end.

    ``antenna`` overrides the end's declared hardware - the mixed-strength
    union tests wire one strong eye and one deliberately deaf one.
    """
    row = {
        "name": name,
        "lat": 0.0,
        "long": longitude_deg,
        "elevation": 0.0,
        "min_elevation": min_elevation,
    }
    if radio or antenna is not None:
        row["antenna"] = antenna or {"directivity_db": 40.0, "tx_power": 20.0}
    return row


DEAF = {"directivity_db": 9.1, "tx_power": 20.0, "noise_temperature": 30000.0}


def doc(vehicles: list[dict], stations: list[dict] | None = None) -> Any:  # noqa: ANN401
    """A validated minimal fleet document with an optional station registry."""
    data: dict = {
        "simulation": {"name": "contact-world", "duration": 120.0},
        "spacecraft": vehicles,
    }
    if stations:
        data["ground_station"] = stations
    return validate_scenario(data)


def fly_first_vehicle(config: Any) -> tuple[fz.ForgeBody, Any]:  # noqa: ANN401
    """Build the first vehicle's plant with no rig, initialize, step one tick.

    Returns the body AND the build context: verdict cross-checks read the
    context's public ``ground_access_msgs``, never a body private.
    """
    (sc_cfg, *_) = config.spacecraft
    built = fz.ScenarioRunner(config).build()
    ctx = built.context
    body = fz.ForgeBody(ctx, sc_cfg, control_period_s=float(config.simulation.dt.fsw))
    ctx.sim.InitializeSimulation()
    for _ in range(int(1.0 / float(config.simulation.dt.dynamics))):
        ctx.sim.TotalSim.SingleStepProcesses()  # one second of scans: verdicts written
    return body, ctx


def verdict_msgs(ctx: Any, vehicle_name: str) -> list[Any]:  # noqa: ANN401
    """The (station, vehicle) AccessMsgs the world computed for one vehicle."""
    return [msg for (_, veh), msg in ctx.ground_access_msgs.items() if veh == vehicle_name]


class TestAbsenceLaw:
    """No station referenced: the bus says nothing about the horizon."""

    def test_no_reference_no_frame_no_claim(self) -> None:
        """A vehicle naming no station: no handles, no observer, no fit bit."""
        body, ctx = fly_first_vehicle(doc([vehicle("sc1", 0.0, [])]))
        assert verdict_msgs(ctx, "sc1") == []
        assert body.has_plant_contact is False
        observers = fz.plant_observers(body, lambda: (0.0, 0))
        assert "CONTACTSTATE" not in observers
        assert body.declared_fit() & fit_bit("contact") == 0


class TestVerdict:
    """One site, one bird: the reading matches the geometry it claims."""

    def test_overhead_station_reads_near_nadir(self) -> None:
        """The epoch-overhead bird: visible, elevation ~90, range ~altitude."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 0.0, ["site"])], [station("site", 0.0)]))
        assert body.has_plant_contact is True
        assert body.declared_fit() & fit_bit("contact") != 0
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.best_elevation_deg > 80.0
        assert ALT / 1000.0 * 0.95 < frame.slant_range_km < ALT / 1000.0 * 1.35

    def test_antipodal_stays_dark_and_never_blanks(self) -> None:
        """Out of contact is a READING: visible 0 with a negative elevation."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 180.0, ["site"])], [station("site", 0.0)]))
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.best_elevation_deg < 0.0
        assert frame.slant_range_km > ALT / 1000.0  # a real range, never a zero-fill


class TestUnionRule:
    """Many sites, one verdict: visible by OR, geometry by the best station."""

    def test_visible_is_or_and_geometry_is_the_best_station(self) -> None:
        """One dark site may not veto a bright one; the best geometry reports."""
        body, ctx = fly_first_vehicle(
            doc(
                [vehicle("sc1", 10.0, ["bright", "dark"])],
                [station("bright", 0.0), station("dark", 180.0)],
            )
        )
        assert len(verdict_msgs(ctx, "sc1")) == 2
        verdicts = [msg.read() for msg in verdict_msgs(ctx, "sc1")]
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1  # OR: the bright site alone carries it
        expected = max(math.degrees(float(v.elevation)) for v in verdicts)
        assert frame.best_elevation_deg == pytest.approx(expected, abs=1e-9)

    def test_all_dark_reports_the_least_dark(self) -> None:
        """LOS still ranks: the best station is the one closest to contact."""
        body, ctx = fly_first_vehicle(
            doc(
                [vehicle("sc1", 60.0, ["a", "b"])],
                [station("a", 0.0), station("b", 180.0)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        verdicts = [float(v.elevation) for v in (msg.read() for msg in verdict_msgs(ctx, "sc1"))]
        assert frame.visible == 0
        assert frame.best_elevation_deg == pytest.approx(math.degrees(max(verdicts)), abs=1e-9)
        assert frame.best_elevation_deg < 0.0


class TestRfTail:
    """GROUND-LINK(c): the electrical reading beside the verdict, world law.

    The division of labor, graded at the plant: the budget MEASURES (the
    row's CNR/FSPL/Rx arrive from the modules, never re-derived here), the
    scenario DECLARES the floor, and the world DECIDES the why-dark code -
    horizon first, margin second. A reference without a tie keeps the zero
    sentinel down the tail: no RF was declared, so nothing may be missed.
    """

    @staticmethod
    def _craft_tie(floor: float) -> dict:
        """The craft's end of the tie: an antenna and a declared floor."""
        return {
            "station": "site",
            "min_cnr_db": floor,
            "antenna": {"directivity_db": 30.0, "tx_power": 100.0},
        }

    def test_reference_without_tie_keeps_the_tail_zero(self) -> None:
        """A site with no radio: verdict only, tail zero, never BELOW MARGIN."""
        body, _ = fly_first_vehicle(doc([vehicle("sc1", 0.0, ["site"])], [station("site", 0.0)]))
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert (frame.cnr_db, frame.margin_db, frame.rx_power_dbw, frame.fspl_db) == (
            0.0,
            0.0,
            0.0,
            0.0,
        )
        assert frame.dark_code == 0  # LINK: the horizon is all that was asked

    def test_tie_measures_and_margin_is_arithmetic(self) -> None:
        """Overhead with a tie: real numbers, and margin IS CNR minus floor."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._craft_tie(20.0))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.cnr_db > 0.0, "a budget at zenith measures; 0 would be the sentinel"
        assert 150.0 < frame.fspl_db < 220.0, "free-space loss at LEO is ~3-4 digits of dB"
        assert -140.0 < frame.rx_power_dbw < -40.0, "received power in the dBW range of sense"
        assert frame.margin_db == pytest.approx(frame.cnr_db - 20.0, abs=1e-9)
        assert frame.dark_code == 0

    def test_below_margin_speaks_when_the_floor_demands(self) -> None:
        """A floor nothing can meet: visible, measured, and BELOW MARGIN.

        The floor is absurdly high ON PURPOSE: the law must obey whatever
        the scenario declared, and the only honest reading of "horizon met,
        margin missed" is code 2 with visible still truthfully 1.
        """
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 0.0, ["site"], tie=self._craft_tie(1.0e6))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.margin_db < 0.0
        assert frame.dark_code == 2

    def test_horizon_outranks_margin_when_both_miss(self) -> None:
        """Dark and deader: the why-dark word names the horizon, not the fade."""
        body, _ = fly_first_vehicle(
            doc(
                [vehicle("sc1", 180.0, ["site"], tie=self._craft_tie(1.0e6))],
                [station("site", 0.0, radio=True)],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.dark_code == 1


class TestMixedStrengthUnion:
    """The step-(4) exhibit's world law, offline: visible = OR, dB = BEST.

    The union rule was rung (b)'s - visible is an OR over referenced sites
    and geometry comes from the best - and the RF tail inherited it: the
    row's dB is what the BEST station can actually hear. Nobody had flown
    the MIXED case: one site strong and visible while another is visible
    but deaf, then only the deaf one visible. The laws here:

      * a strong best station decides LINK even while a deaf site shares
        the sky (no flap: weakness elsewhere must not touch the verdict);
      * when only the deaf site is visible, the horizon says YES and the
        margin says NO - code 2, measured, slack wide enough that no
        future bandwidth edit flips it by accident;
      * the same tie floor rides every site; weakness is the SITES'
        declared hardware, never a scenario re-declaring the threshold.
    """

    @staticmethod
    def _tie(station: str) -> dict:
        return {
            "station": station,
            "min_cnr_db": 20.0,
            "antenna": {"directivity_db": 30.0, "tx_power": 100.0},
        }

    def test_strong_best_decides_while_a_deaf_site_shares_the_sky(self) -> None:
        """Overhead the strong site, a deaf one 2 deg away also above 5 deg."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        0.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 2.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1
        assert frame.cnr_db > 30.0, "the best station's dB is the row's dB"
        assert frame.dark_code == 0, "weakness elsewhere must not touch LINK"

    def test_only_deaf_visible_horizon_says_yes_margin_says_no(self) -> None:
        """40 deg downrange: the strong eye is dark; the deaf one still sees."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        40.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 40.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 1, "the union is an OR: the deaf site still sees"
        assert frame.cnr_db > 0.0, "measured - the zero sentinel is a different story"
        assert frame.margin_db < -10.0, "14-ish dB of honest slack, not a razor"
        assert frame.dark_code == 2

    def test_dark_everywhere_names_the_horizon_not_the_margin(self) -> None:
        """Neither eye up: horizon outranks fade, exactly rung (c)'s ordering."""
        body, _ = fly_first_vehicle(
            doc(
                [
                    vehicle(
                        "sc1",
                        90.0,
                        ["strong", "deaf"],
                        tie=[self._tie("strong"), self._tie("deaf")],
                    )
                ],
                [
                    station("strong", 0.0, radio=True),
                    station("deaf", 40.0, antenna=DEAF),
                ],
            )
        )
        frame = decode_contact_state(body.contact_state_bytes(1.0, 1))
        assert frame.visible == 0
        assert frame.dark_code == 1
