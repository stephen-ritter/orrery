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
trajectory question (digests unchanged) is the live bench's, scripts/
check_ground_access.sh.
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


def vehicle(name: str, longitude_deg: float, stations: list[str]) -> dict:
    """A hub-only vehicle on an equatorial circular orbit over ``longitude_deg``."""
    lam = math.radians(longitude_deg)
    return {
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


def station(name: str, longitude_deg: float, min_elevation: float = 5.0) -> dict:
    """An equatorial registry row at ``longitude_deg``."""
    return {
        "name": name,
        "lat": 0.0,
        "long": longitude_deg,
        "elevation": 0.0,
        "min_elevation": min_elevation,
    }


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
