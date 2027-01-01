"""``lunar_pair.toml``: a bound relative orbit in an ephemeris world with Moon and Sun gravity.

At km-scale separation the third bodies move the pair together through inertial space; their
effect on the separation is only tidal. Builds strip ``[[camera]]``, ``[[store]]``,
``[visualization]`` and ``[spacecraft.logging.state]``: a rendered camera blocks initialization
waiting for a renderer, and the state recorder logs every sim second. Long propagations use a
coarse ``[simulation.dt]``; pointing tests run at the 1.0 s flight software rate.
"""

from __future__ import annotations

import hashlib
import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from Basilisk.architecture import messaging
from bskforge import ScenarioRunner, load_scenario
from bskforge.errors import ConfigError

from sim.pointing import (
    TORQUE_MAX,
    mrp_to_q,
    pointing_angle_rad,
    pointing_torque,
    q_to_matrix,
)

REPO = Path(__file__).resolve().parents[1]
SIM = REPO / "sim/scenarios" / "lunar_pair.toml"

#: Separation band and minimum swing declared by the scenario.
BAND_LO_KM, BAND_HI_KM = 2.5, 6.0
SWING_MIN_KM = 2.0  # the separation opens from 2.9 km to 5.6 km

#: Half the camera's declared field of view, in degrees, read from the scenario.
HALF_FIELD_DEG = math.degrees(
    float(tomllib.loads(SIM.read_text(encoding="utf-8"))["camera"][0]["field_of_view"]) / 2.0
)

#: Bracket around the Moon's 363 300-405 500 km Earth range.
MOON_RANGE_LO_M, MOON_RANGE_HI_M = 3.50e8, 4.10e8

#: Integration rate for propagations that only ask where gravity pulled.
COARSE_S = 10.0
#: The flight software control rate.
FSW_S = 1.0
FIVE_DAYS_S = 5 * 86400.0
TEN_DAYS_S = 10 * 86400.0
TWO_DAYS_S = 2 * 86400.0


def norm(v: list[float]) -> float:
    """Return the Euclidean length of a three-vector."""
    return math.sqrt(sum(float(c) ** 2 for c in v))


def world_only(text: str) -> str:
    """Return the scenario text without camera, store, visualization or state logging sections."""
    return "".join(
        chunk
        for chunk in re.split(r"(?m)^(?=\[\[?)", text)
        if not chunk.startswith(
            ("[[camera]]", "[[store]]", "[visualization]", "[spacecraft.logging")
        )
    )


def variant(
    tmp_path: Path,
    *,
    moon: bool = True,
    sun: bool = True,
    spice: bool = True,
    geo: bool = False,
    rate: float = 0.0,
    epoch: str = "",
) -> Path:
    """Write a buildable variant of the scenario and return its path.

    ``rate`` replaces both integration rates; ``epoch`` replaces the declared epoch,
    which moves the ephemeris Sun.
    """
    text = world_only(SIM.read_text(encoding="utf-8"))
    if rate:
        text = text.replace("dynamics = 0.1\nfsw = 1.0", f"dynamics = {rate}\nfsw = {rate}")
    if not moon:
        text = text.replace('[[world.gravities]]\nname = "moon"\n', "")
    if not sun:
        # Without Sun gravity the kernels do not place the Sun: light it from a fixed vector.
        text = text.replace(
            '[[world.gravities]]\nname = "sun"\n',
            "[world.sun]\nposition = [1.496e11, 0.0, 0.0]\n",
        )
    if not spice:
        text = text.replace("[world.spice]\nenabled = true\n", "")
    if epoch:
        text = re.sub(r'epoch = "[^"]+"', f'epoch = "{epoch}"', text)
    if geo:
        # Both vehicles raised to GEO in the same ratio, so they stay a pair.
        text = text.replace("position = [0.0, 7.0e6, 0.0]", "position = [0.0, 4.21641696e7, 0.0]")
        text = text.replace(
            "velocity = [-7546.053290, 0.0, 0.0]", "velocity = [-3074.660, 0.0, 0.0]"
        )
        text = text.replace(
            "position = [0.0, 6997200.0, 0.0]", "position = [0.0, 4.21472736e7, 0.0]"
        )
        text = text.replace(
            "velocity = [-7549.072278, 0.0, 0.754907]", "velocity = [-3075.894, 0.0, 0.307568]"
        )
    slug = re.sub(r"\W+", "", epoch[:10]) or "declared"
    name = (
        f"variant-moon{int(moon)}-sun{int(sun)}-spice{int(spice)}"
        f"-geo{int(geo)}-dt{rate}-{slug}.toml"
    )
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


@dataclass
class Bench:
    """A built simulation plus the external torque message written for each vehicle."""

    ctx: Any
    inlets: dict[str, Any]

    def state(self, name: str) -> dict[str, list[float]]:
        """Return one vehicle's hub state as plain lists."""
        msg = self.ctx.bundles[name].sc.scStateOutMsg.read()
        return {
            "r": [float(c) for c in msg.r_BN_N],
            "v": [float(c) for c in msg.v_BN_N],
            "sigma": [float(c) for c in msg.sigma_BN],
            "omega": [float(c) for c in msg.omega_BN_B],
        }

    def pair(self) -> tuple[dict, dict]:
        """Return the chief and deputy states."""
        return self.state("chief"), self.state("deputy")

    def inclination_deg(self, name: str) -> float:
        """Return one vehicle's orbital inclination from its angular momentum."""
        s = self.state(name)
        r, v = s["r"], s["v"]
        h = [r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]]
        return math.degrees(math.acos(h[2] / norm(h)))


def build(path: Path) -> Bench:
    """Build a scenario, attach a torque command message to every vehicle and initialize."""
    ctx = ScenarioRunner(load_scenario(path)).build().context
    inlets: dict[str, Any] = {}
    for name in ctx.bundles:
        msg = messaging.CmdTorqueBodyMsg()
        ctx.bundles[name].ext_ft.cmdTorqueInMsg.subscribeTo(msg)
        inlets[name] = msg
    ctx.sim.InitializeSimulation()
    return Bench(ctx=ctx, inlets=inlets)


def propagate(
    bench: Bench,
    span_s: float,
    *,
    pointing: bool = False,
    engage_s: float = 10.0,
    sample_every_s: float = 0.0,
) -> list[tuple[float, dict]]:
    """Step the simulation by ``span_s``, optionally commanding deputy to point at chief."""
    total = bench.ctx.sim.TotalSim
    end_ns = total.CurrentNanos + int(span_s * 1e9)
    rows: list[tuple[float, dict]] = []
    mark = 0.0
    while total.CurrentNanos < end_ns:
        t_s = total.CurrentNanos * 1e-9
        chief, deputy = bench.pair()
        if sample_every_s and t_s >= mark:
            rows.append((t_s, {"chief": chief, "deputy": deputy}))
            mark += sample_every_s
        if pointing and t_s >= engage_s:
            u = pointing_torque(
                deputy["sigma"], deputy["omega"], deputy["r"], deputy["v"], chief["r"], chief["v"]
            )
            bench.inlets["deputy"].write(
                messaging.CmdTorqueBodyMsgPayload(torqueRequestBody=[float(c) for c in u])
            )
        total.SingleStepProcesses()
    return rows


def pointing_deg(chief: dict, deputy: dict) -> float:
    """Return the angle between deputy's boresight and the line of sight to chief."""
    return math.degrees(pointing_angle_rad(deputy["sigma"], deputy["r"], chief["r"]))


def separation_m(chief: dict, deputy: dict) -> float:
    """Return the distance between the two vehicles in metres."""
    return norm([deputy["r"][i] - chief["r"][i] for i in range(3)])


def rel(rows: list[tuple[float, dict]]) -> list[list[float]]:
    """Return deputy's position relative to chief for each sampled row."""
    return [[s["deputy"]["r"][i] - s["chief"]["r"][i] for i in range(3)] for _, s in rows]


# --- scenario declarations ------------------------------------------------


def test_the_world_names_three_bodies_at_its_epoch() -> None:
    """The scenario declares Earth, Moon and Sun gravity at an epoch that lights its arrays.

    Only bodies in ``[[world.gravities]]`` get an ephemeris sun message.
    """
    doc = tomllib.loads(SIM.read_text(encoding="utf-8"))
    world = doc["world"]
    assert world["spice"]["enabled"] is True, "this simulation's whole subject is ephemerides"
    assert world["epoch"].startswith("2026-09-22"), (
        f"declared epoch {world['epoch']!r}: the date is what puts the ephemeris sun on the "
        "arrays' own axis and this arc out of Earth's shadow (see the shadow test)"
    )
    names = {g["name"]: bool(g.get("central")) for g in world["gravities"]}
    assert names == {"earth": True, "moon": False, "sun": False}, names
    normals = {tuple(v["power"]["array"]["nHat_B"]) for v in doc["spacecraft"]}
    assert normals == {(-1.0, 0.0, 0.0)}, (
        f"array normals {normals}: body -X is the normal this epoch's sun crosses, and it is "
        "what makes both spacecraft earn 756 W"
    )


def test_the_sun_the_world_runs_on_is_the_kernels_one(tmp_path: Path) -> None:
    """The live sun vector comes from the ephemeris and moves with the epoch."""
    built = {
        tag: build(variant(tmp_path, epoch=f"{tag} 00:00:00.0 TDB"))
        for tag in ("2026-03-20", "2026-09-22")
    }
    dirs = {}
    for tag, b in built.items():
        b.ctx.sim.TotalSim.SingleStepProcesses()
        pos = np.asarray(b.ctx.ensure_sun_msg().read().PositionVector[:3], dtype=float)
        r = float(np.linalg.norm(pos))
        dirs[tag] = pos / r
        # 1 AU within Earth's orbital eccentricity.
        assert r == pytest.approx(1.496e11, rel=0.034), f"{tag}: |sun| = {r:.4e} m"
    swept = math.degrees(math.acos(np.clip(float(dirs["2026-03-20"] @ dirs["2026-09-22"]), -1, 1)))
    assert swept > 150.0, (
        f"the sun moved only {swept:.1f} deg between epochs six months apart: a fixed vector "
        "would move none, and the simulation would be running on the fallback"
    )
    # At the scenario's epoch the Sun lies 1.35 deg off inertial -X, along the array normals.
    off = math.degrees(math.acos(np.clip(-float(dirs["2026-09-22"][0]), -1.0, 1.0)))
    assert off == pytest.approx(1.35, abs=0.2), f"the sun sits {off:.2f} deg off inertial -X"


def test_a_body_without_ephemerides_is_refused(tmp_path: Path) -> None:
    """An ephemeris-placed gravity body with SPICE disabled raises `ConfigError`.

    Otherwise the body would sit at the origin and add to the central body's pull.
    """
    with pytest.raises(ConfigError, match=r"ephemerides|SPICE"):
        load_scenario(variant(tmp_path, spice=False))


# --- the pair --------------------------------------------------------------


def test_the_pair_is_bound_through_one_flight(tmp_path: Path) -> None:
    """Separation stays in the declared band and swings at least 2 km over 2700 s."""
    bench = build(variant(tmp_path))
    rows = propagate(bench, 2700.0, sample_every_s=60.0)
    seps = [separation_m(s["chief"], s["deputy"]) / 1e3 for _, s in rows]
    assert min(seps) > 0.5, "the two paths cross: a collision course, not a formation"
    assert BAND_LO_KM <= min(seps) and max(seps) <= BAND_HI_KM, (
        f"separation ran {min(seps):.2f}-{max(seps):.2f} km, outside the declared "
        f"{BAND_LO_KM}-{BAND_HI_KM} km ellipse"
    )
    assert max(seps) - min(seps) >= SWING_MIN_KM, (
        f"the pair opened by only {max(seps) - min(seps):.2f} km: that is a slow "
        "separation, not a bound relative orbit"
    )


def test_the_pair_is_still_bound_ten_days_later(tmp_path: Path) -> None:
    """Separation stays in the declared band over ten days."""
    bench = build(variant(tmp_path, rate=COARSE_S))
    rows = propagate(bench, TEN_DAYS_S, sample_every_s=600.0)
    seps = [separation_m(s["chief"], s["deputy"]) / 1e3 for _, s in rows]
    assert BAND_LO_KM <= min(seps) and max(seps) <= BAND_HI_KM, (
        f"after ten days the pair spans {min(seps):.2f}-{max(seps):.2f} km"
    )


# --- the pointing ----------------------------------------------------------


def test_a_fixed_attitude_loses_the_other_vehicle_in_seconds(tmp_path: Path) -> None:
    """With a fixed attitude, chief leaves deputy's half-field within 5 s.

    The line of sight turns about 0.06 deg/s at 2.8 km, so pointing must engage at t=0.
    Sampling at 1 s is required to observe the early exit.
    """
    bench = build(variant(tmp_path, rate=FSW_S))
    rows = propagate(bench, 2700.0, sample_every_s=1.0)
    errs = [pointing_deg(s["chief"], s["deputy"]) for _, s in rows]
    left = next((t for (t, _), e in zip(rows, errs, strict=True) if e > HALF_FIELD_DEG), None)
    assert left is not None, (
        f"the bearing never left the {HALF_FIELD_DEG:.3f} deg half-field: this pass "
        "does not need a staring controller, and the simulation says it does"
    )
    assert left <= 5.0, f"chief left the field at t={left:.0f} s, not inside the first 5 s"
    assert max(errs) > 10.0, (
        f"the bearing only moved {max(errs):.1f} deg from the declared frame: this pass "
        "is too slow to need a staring controller, and the simulation says it needs one"
    )


def test_the_stare_holds_the_other_vehicle_once_its_rate_is_built(tmp_path: Path) -> None:
    """Pointing control keeps chief within 0.05 deg after 60 s and bounds the initial transient.

    Deputy starts at zero rate, so the error peaks near 0.3 deg at t=12 s and recovers by t=16 s.
    """
    bench = build(variant(tmp_path, rate=FSW_S))
    rows = propagate(bench, 2700.0, pointing=True, engage_s=0.0, sample_every_s=1.0)
    errs = [(t, pointing_deg(s["chief"], s["deputy"])) for t, s in rows]
    assert len(errs) > 2000, f"the flight sampled {len(errs)} rows, not every second"
    outside = [t for t, e in errs if e > HALF_FIELD_DEG]
    assert all(t < 30.0 for t in outside), (
        f"the bearing left the field at t={outside}, not only during the rate build-up"
    )
    peak = max(e for _, e in errs)
    assert peak < 0.4, f"the build-up peaked at {peak:.3f} deg: the optics lost her for too long"
    settled = [e for t, e in errs if t >= 60.0]
    assert max(settled) < 0.05, (
        f"the settled stare let the bearing reach {max(settled):.3f} deg of a "
        f"{HALF_FIELD_DEG:.3f} deg half-field"
    )
    assert TORQUE_MAX == 2.0, "the controller's ceiling must match the simulation's wheel torque"


# --- the sun and the shadow ------------------------------------------------


def test_the_sun_fills_the_cell_the_attitude_points_at_it(tmp_path: Path) -> None:
    """On deputy, only css2 (facing -X_B) reads the Sun; the other cells read their noise floor.

    Pointing control rotates deputy about an axis near the sun line, so css2 stays lit.
    """
    bench = build(variant(tmp_path, rate=COARSE_S))
    propagate(bench, 600.0)
    full = float(bench.ctx.modules_by_tag["deputy_css2"].cssDataOutMsg.read().OutputData)
    away = {
        n: float(bench.ctx.modules_by_tag[f"deputy_css{n}"].cssDataOutMsg.read().OutputData)
        for n in (1, 3, 4)
    }
    assert full > 0.9, f"the cell facing inertial -X read {full:.4f}: the sun is not on that axis"
    assert max(away.values()) < 0.05, (
        f"cells facing away read {away}: the sun is not where declared"
    )


def _flight_light(tmp_path: Path, epoch: str = "") -> tuple[float, float, float]:
    """Run 2700 s and return the minimum shadow factor, minimum array power and dark fraction."""
    bench = build(variant(tmp_path, rate=COARSE_S, epoch=epoch))
    eclipse = bench.ctx.modules_by_tag["eclipse"]
    nodes = {n: bench.ctx.modules_by_tag[f"{n}_array"] for n in ("chief", "deputy")}
    total = bench.ctx.sim.TotalSim
    mark, lit, watts = 100.0, [], []
    while total.CurrentNanos * 1e-9 < 2700.0:
        t = total.CurrentNanos * 1e-9
        if t >= mark:
            lit.append(min(eclipse.eclipseOutMsgs[i].read().shadowFactor for i in (0, 1)))
            watts.append(min(nodes[n].nodePowerOutMsg.read().netPower for n in nodes))
            mark += 200.0
        total.SingleStepProcesses()
    assert len(lit) > 10, f"only {len(lit)} samples over the flight"
    dark = sum(1 for s in lit if s < 0.5) / len(lit)
    return min(lit), min(watts), dark


def test_the_declared_epoch_keeps_the_pair_in_sunlight_and_earning(tmp_path: Path) -> None:
    """At the declared epoch both vehicles stay sunlit at about 756 W.

    The same scenario in March spends most of the arc in shadow at 0 W.
    """
    lit, watts, dark = _flight_light(tmp_path)
    assert lit == pytest.approx(1.0), f"the pair entered Earth's shadow: min shadow {lit}"
    assert watts > 700.0, f"an array earned only {watts:.0f} W; the simulation says 756 W"
    assert dark == 0.0, f"{dark:.0%} of the flight was dark"

    _, march_watts, march_dark = _flight_light(tmp_path, epoch="2026-03-20 00:00:00.0 TDB")
    assert march_dark > 0.6, (
        f"20 March was only {march_dark:.0%} dark: the date is not load-bearing"
    )
    assert march_watts == pytest.approx(0.0), f"20 March's array still earned {march_watts:.0f} W"


# --- camera and ephemerides ------------------------------------------------


def test_the_lens_looks_where_the_rule_points() -> None:
    """The camera's ``sigma_CB`` aligns its +Z boresight with -Z_B, the axis `sim.pointing` points.

    Checked on the axis rather than the MRP literal, so an equivalent rotation passes.
    """
    doc = tomllib.loads(SIM.read_text(encoding="utf-8"))
    cams = doc["camera"]
    assert len(cams) == 1, "this simulation's monitor is one lens on the gazing vehicle"
    cam = cams[0]
    assert cam["parent"] == "deputy", "the camera must ride the vehicle the rule steers"
    view = q_to_matrix(mrp_to_q(cam["sigma_CB"])) @ np.array([0.0, 0.0, 1.0])
    assert np.allclose(view, [0.0, 0.0, -1.0], atol=1e-9), (
        f"the lens axis is {view}, not -Z_B: --pointing holds the other vehicle off-camera"
    )


def test_the_ephemeris_world_answers_the_same_twice(tmp_path: Path) -> None:
    """Two builds of the ephemeris scenario produce identical trajectories."""
    digests = []
    for _ in range(2):
        rows = propagate(build(variant(tmp_path, rate=FSW_S)), 2700.0, sample_every_s=300.0)
        cells = [f"{t:.3f}" for t, _ in rows]
        cells += [f"{c:.9e}" for _, s in rows for body in ("chief", "deputy") for c in s[body]["r"]]
        digests.append(hashlib.sha256("|".join(cells).encode()).hexdigest())
    assert len(digests[0]) == 64
    assert digests[0] == digests[1], f"the same world flew two different paths: {digests}"


def test_the_moon_and_sun_are_where_the_ephemerides_put_them(tmp_path: Path) -> None:
    """The Moon and Sun are at realistic ranges, move over two days and have expected declinations.

    Catches a body left at the origin or frozen at one vector.
    """
    bench = build(variant(tmp_path, rate=COARSE_S))
    start = {}
    decs = {}
    for name, (lo, hi) in (
        ("moon", (MOON_RANGE_LO_M, MOON_RANGE_HI_M)),
        ("sun", (1.44e11, 1.56e11)),
    ):
        msg = bench.ctx.planet_state_msgs.get(name)
        assert msg is not None, f"a declared gravity body carries no state message: {name}"
        r0 = [float(c) for c in msg.read().PositionVector[:3]]
        assert lo <= norm(r0) <= hi, f"{name} range {norm(r0):.3e} m is outside {lo:.2e}-{hi:.2e} m"
        start[name] = r0
        decs[name] = math.degrees(math.asin(r0[2] / norm(r0)))
    propagate(bench, TWO_DAYS_S)
    for name, r0 in start.items():
        r1 = [float(c) for c in bench.ctx.planet_state_msgs[name].read().PositionVector[:3]]
        moved = norm([r1[i] - r0[i] for i in range(3)])
        # The Moon moves ~1000 km/h; the Sun's geocentric direction turns ~1 deg/day.
        assert moved > (1e6 if name == "moon" else 1e9), (
            f"{name} moved {moved:.1f} m in two days: it is placed once and then frozen"
        )

    # At this epoch the Sun is in the pair's orbit plane and the Moon well out of it.
    assert abs(decs["sun"]) < 2.0, f"Sun at declination {decs['sun']:+.2f} deg: not in this plane"
    assert abs(decs["moon"]) > 10.0, f"Moon at declination {decs['moon']:+.2f} deg: too flat"


def test_the_third_bodies_move_the_pair_and_barely_touch_it(tmp_path: Path) -> None:
    """Over five days third bodies shift the pair's path by >100 m but the separation by <10 m.

    The baseline removes both Moon and Sun.
    """
    on = propagate(build(variant(tmp_path, rate=COARSE_S)), FIVE_DAYS_S, sample_every_s=3600.0)
    off = propagate(
        build(variant(tmp_path, moon=False, sun=False, rate=COARSE_S)),
        FIVE_DAYS_S,
        sample_every_s=3600.0,
    )
    assert len(on) == len(off)
    d_abs = max(
        norm([on[i][1]["chief"]["r"][k] - off[i][1]["chief"]["r"][k] for k in range(3)])
        for i in range(len(on))
    )
    d_rel = max(
        norm([a[i] - b[i] for i in range(3)]) for a, b in zip(rel(on), rel(off), strict=True)
    )
    assert d_abs > 100.0, (
        f"the third bodies changed the pair's path by {d_abs:.0f} m in five days: they are "
        "declared but not pulling"
    )
    assert d_rel < 10.0, (
        f"the third bodies changed the SEPARATION by {d_rel:.0f} m in five days: at this scale "
        "a third body is tidal, and a bigger number means the two vehicles are not feeling "
        "it in common - check for a body left at the origin"
    )


def test_a_lone_spacecraft_drifts_in_the_lunisolar_field(tmp_path: Path) -> None:
    """At GEO, Moon and Sun gravity grow inclination over ten days; without them it stays zero.

    A 60 s step resolves the one-day period well enough for this secular drift.
    """
    on = build(variant(tmp_path, geo=True, rate=60.0))
    propagate(on, TEN_DAYS_S)
    with_bodies = on.inclination_deg("chief")
    off = build(variant(tmp_path, geo=True, moon=False, sun=False, rate=60.0))
    propagate(off, TEN_DAYS_S)
    without = off.inclination_deg("chief")
    assert without == pytest.approx(0.0, abs=1e-4), (
        f"the analytic world drifted by itself: {without:.5f} deg"
    )
    drift = with_bodies - without
    assert drift > 0.01, (
        f"ten days at GEO moved inclination {drift:+.5f} deg with the third bodies declared: "
        "the expected order is hundredths of a degree per month"
    )


@pytest.mark.parametrize("name", ["lunar_pair.toml", "lunar_speed.toml"])
def test_the_run_begins_in_view_of_its_station_and_then_loses_it(tmp_path: Path, name: str) -> None:
    """The station is under the pair at the epoch on the ephemeris Earth, for one short pass."""
    text = world_only((SIM.parent / name).read_text(encoding="utf-8"))
    path = tmp_path / name
    path.write_text(
        text.replace("dynamics = 0.1\nfsw = 1.0", f"dynamics = {FSW_S}\nfsw = {FSW_S}"), "utf-8"
    )
    bench = build(path)

    def seen() -> dict[str, bool]:
        return {
            vehicle: bool(msg.read().hasAccess)
            for (_, vehicle), msg in bench.ctx.ground_access_msgs.items()
        }

    propagate(bench, 2.0)
    assert seen() == {"chief": True, "deputy": True}, "the run begins out of contact"
    propagate(bench, 400.0)
    assert seen() == {"chief": False, "deputy": False}, "the station is in view past the pass"
