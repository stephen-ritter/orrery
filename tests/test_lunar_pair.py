"""``lunar_pair.toml``: a bound relative orbit, and an ephemeris world that pulls.

The plant makes two claims and they need different instruments, which is the
whole point of writing them down together:

* the pair is **bound** - deputy rides the same semi-major axis as chief with a
  small eccentricity and plane tilt, so her path relative to chief is a closed
  ellipse. Graded by propagating the plant's own declared states.
* the **Moon and the Sun are in the world and they pull** - and what they pull
  is the pair *through* inertial space, not the pair *apart*. Across a km-scale
  formation a third body is a tidal term: metres over ten days where the same
  world moves the whole pair hundreds of metres. A test that claimed the
  formation drifts apart because of the third bodies would be false, and no
  frame from one flight could show it either way. Which body moves which element
  is the declared date's geometry - the Sun in the orbit plane, the Moon out of
  it - so that geometry is asserted where the bodies' positions are.

Every build strips ``[[camera]]``, ``[[store]]`` and ``[visualization]``: a
rendered camera blocks ``InitializeSimulation`` until the scene generator
greets it (``sim/viz_record.py``), refused or half-answered the world waits
forever, and a unit test raises no renderer. What those optics resolve is
graded where a renderer exists. ``[spacecraft.logging.state]`` goes too: that
recorder stamps the yard's trajectory digest once per sim second, and a
many-day propagation would do it millions of times.

Day-scale propagations also coarsen ``[simulation.dt]`` (``variant(rate=...)``)
- at the plant's 0.1 s a week is five million steps of a bench test that only
asks where gravity took the bodies. The pointing tests run at 1.0 s, which is
the rate the yard's FSW ticks at, so the stare is commanded as often in the
test as it is in flight.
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

from sim.gaze import (
    TORQUE_MAX,
    gaze_torque,
    mrp_to_q,
    pointing_angle_rad,
    q_to_matrix,
)

REPO = Path(__file__).resolve().parents[1]
PLANT = REPO / "sim/scenarios" / "lunar_pair.toml"

#: The declared geometry's own numbers, so a silent edit to the plant is a
#: decision here too, not an accident the assertions absorb.
BAND_LO_KM, BAND_HI_KM = 2.5, 6.0
SWING_MIN_KM = 2.0  # a PASSAGE, not a hold: the flight opens 2.9 km out to 5.6 km

#: What a body that does not turn can hold: half the declared field, in degrees.
#: Read from the plant, so moving the optics moves the threshold the pointing
#: tests grade against instead of leaving them grading a stale angle.
HALF_FIELD_DEG = math.degrees(
    float(tomllib.loads(PLANT.read_text(encoding="utf-8"))["camera"][0]["field_of_view"]) / 2.0
)

#: The Moon's Earth range spans 363 300 km (perigee) to 405 500 km (apogee).
#: Anything outside 350 000-410 000 km is not the Moon: a body left at the
#: origin, or a fallback to a fixed vector, reads nothing like this.
MOON_RANGE_LO_M, MOON_RANGE_HI_M = 3.50e8, 4.10e8

#: Integration rate for propagations that only ask where gravity pulled.
COARSE_S = 10.0
#: The rate the yard's flight software ticks at: a staring law commanded here
#: is commanded as often as it is in flight.
FSW_S = 1.0
FIVE_DAYS_S = 5 * 86400.0
TEN_DAYS_S = 10 * 86400.0
TWO_DAYS_S = 2 * 86400.0


def norm(v: list[float]) -> float:
    """Euclidean length of a three-vector."""
    return math.sqrt(sum(float(c) ** 2 for c in v))


def world_only(text: str) -> str:
    """The plant with its flight instruments off.

    No camera, no store, no scene stream, no per-second state recorder: a
    rendered camera waits forever for a scene generator, and the recorder
    stamps every sim second.
    """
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
    """Write a buildable variant of the plant and hand back its path.

    ``rate`` replaces both integration rates; ``epoch`` replaces the declared
    instant, which is what moves the ephemeris sun. See the module docstring.
    """
    text = world_only(PLANT.read_text(encoding="utf-8"))
    if rate:
        text = text.replace("dynamics = 0.1\nfsw = 1.0", f"dynamics = {rate}\nfsw = {rate}")
    if not moon:
        text = text.replace('[[world.gravities]]\nname = "moon"\n', "")
    if not sun:
        text = text.replace('[[world.gravities]]\nname = "sun"\n', "")
    if not spice:
        text = text.replace("[world.spice]\nenabled = true\n", "")
    if epoch:
        text = re.sub(r'epoch = "[^"]+"', f'epoch = "{epoch}"', text)
    if geo:
        # The same two birds lifted to the geostationary circle, where the
        # lunisolar tide is the stationkeeping disturbance GEO exists to fight.
        # Both move, in the same ratio, so the pair stays a pair.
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
    """A built world plus the torque doors a bench harness writes through."""

    ctx: Any
    doors: dict[str, Any]

    def state(self, name: str) -> dict[str, list[float]]:
        """One body's hub state as plain lists."""
        msg = self.ctx.bundles[name].sc.scStateOutMsg.read()
        return {
            "r": [float(c) for c in msg.r_BN_N],
            "v": [float(c) for c in msg.v_BN_N],
            "sigma": [float(c) for c in msg.sigma_BN],
            "omega": [float(c) for c in msg.omega_BN_B],
        }

    def pair(self) -> tuple[dict, dict]:
        """The plant's two bodies, chief first."""
        return self.state("chief"), self.state("deputy")

    def inclination_deg(self, name: str) -> float:
        """Orbital inclination of one body, from its own angular momentum."""
        s = self.state(name)
        r, v = s["r"], s["v"]
        h = [r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]]
        return math.degrees(math.acos(h[2] / norm(h)))


def build(path: Path) -> Bench:
    """Build a scenario, open a torque door on every body, initialize."""
    ctx = ScenarioRunner(load_scenario(path)).build().context
    doors: dict[str, Any] = {}
    for name in ctx.bundles:
        msg = messaging.CmdTorqueBodyMsg()
        ctx.bundles[name].ext_ft.cmdTorqueInMsg.subscribeTo(msg)
        doors[name] = msg
    ctx.sim.InitializeSimulation()
    return Bench(ctx=ctx, doors=doors)


def propagate(
    bench: Bench,
    span_s: float,
    *,
    gaze: bool = False,
    engage_s: float = 10.0,
    sample_every_s: float = 0.0,
) -> list[tuple[float, dict]]:
    """Step the world to ``span_s``, optionally flying deputy's stare.

    The world steps at the rate its plant declares (see :func:`variant`).
    """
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
        if gaze and t_s >= engage_s:
            u = gaze_torque(
                deputy["sigma"], deputy["omega"], deputy["r"], deputy["v"], chief["r"], chief["v"]
            )
            bench.doors["deputy"].write(
                messaging.CmdTorqueBodyMsgPayload(torqueRequestBody=[float(c) for c in u])
            )
        total.SingleStepProcesses()
    return rows


def pointing_deg(chief: dict, deputy: dict) -> float:
    """Angle between deputy's boresight and the line of sight to chief."""
    return math.degrees(pointing_angle_rad(deputy["sigma"], deputy["r"], chief["r"]))


def separation_m(chief: dict, deputy: dict) -> float:
    """Distance between the two bodies, metres."""
    return norm([deputy["r"][i] - chief["r"][i] for i in range(3)])


def rel(rows: list[tuple[float, dict]]) -> list[list[float]]:
    """Each sampled row's deputy-relative-to-chief vector."""
    return [[s["deputy"]["r"][i] - s["chief"]["r"][i] for i in range(3)] for _, s in rows]


# --- the plant's declarations ---------------------------------------------


def test_the_world_names_three_bodies_and_a_written_sun_vector() -> None:
    """Earth, the Moon and the Sun pull, and ``[world.sun]`` is spelled in kernels.

    An ephemeris sun has to be a gravity body: ``SimContext.ensure_sun_msg`` hands
    a live ``SpicePlanetStateMsg`` to bodies ``[[world.gravities]]`` names and to
    no others, so naming the Sun is a statement about orbital physics as much as
    about the sensors' day, and the plant's third-body claims are graded as
    differences between runs rather than as absolutes. The declared vector is what
    every sun consumer reads with the Sun's row gone; it is spelled with the
    kernels' answer at the declared epoch - 1.35 deg off inertial -X, which is where
    the arrays' normal points - so dropping the row costs this plant its pull and
    the sun in its rendered scene, and leaves the sensors' day untouched.
    """
    doc = tomllib.loads(PLANT.read_text(encoding="utf-8"))
    world = doc["world"]
    assert world["spice"]["enabled"] is True, "this plant's whole subject is ephemerides"
    assert world["epoch"].startswith("2026-09-22"), (
        f"declared epoch {world['epoch']!r}: the date is what puts the ephemeris sun on the "
        "arrays' own axis and this arc out of Earth's shadow (see the shadow test)"
    )
    names = {g["name"]: bool(g.get("central")) for g in world["gravities"]}
    assert names == {"earth": True, "moon": False, "sun": False}, names
    fallback = np.asarray(world["sun"]["position"], dtype=float)
    assert np.linalg.norm(fallback) == pytest.approx(1.496e11, rel=0.02), fallback
    off = math.degrees(math.acos(np.clip(-fallback[0] / np.linalg.norm(fallback), -1.0, 1.0)))
    assert off == pytest.approx(1.35, abs=0.2), (
        f"the fallback sun sits {off:.2f} deg off inertial -X: it has to be the kernels' answer "
        "at the declared epoch, not a round number someone preferred"
    )
    normals = {tuple(v["power"]["array"]["nHat_B"]) for v in doc["spacecraft"]}
    assert normals == {(-1.0, 0.0, 0.0)}, (
        f"array normals {normals}: body -X is the normal this epoch's sun crosses, and it is "
        "what makes both craft earn 756 W"
    )


def test_the_sun_the_world_runs_on_is_the_kernels_one(tmp_path: Path) -> None:
    """The live sun vector is the ephemeris answer, not the fallback's constant.

    A declared ``[world.sun]`` alongside an ephemeris is the shape that hides a
    stale sun: every consumer would read one fixed vector and the date in
    ``[world]`` would be decoration. So this test asks the world itself - it reads
    the message the sensors, the array and the shadow module read - and proves the
    date moves the sun.
    """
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
        # 1 AU to within the orbit's eccentricity: this is the Sun, not a planet
        assert r == pytest.approx(1.496e11, rel=0.034), f"{tag}: |sun| = {r:.4e} m"
    swept = math.degrees(math.acos(np.clip(float(dirs["2026-03-20"] @ dirs["2026-09-22"]), -1, 1)))
    assert swept > 150.0, (
        f"the sun moved only {swept:.1f} deg between epochs six months apart: a fixed vector "
        "would move none, and the plant would be running on the fallback"
    )
    # and the fallback agrees with the world's own choice at the declared epoch
    declared = np.asarray(tomllib.loads(PLANT.read_text())["world"]["sun"]["position"], dtype=float)
    cos_agree = float(declared @ dirs["2026-09-22"] / np.linalg.norm(declared))
    agree = math.degrees(math.acos(np.clip(cos_agree, -1.0, 1.0)))
    assert agree < 2.0, f"the declared fallback is {agree:.1f} deg from the live sun at that epoch"


def test_a_body_without_ephemerides_is_refused(tmp_path: Path) -> None:
    """The trap has a door: an ephemeris-placed body with SPICE off is refused.

    Pinned because the alternative is not an error but a body parked at the
    origin - inside the planet, pulling the way Earth does, making the centre
    silently heavier.
    """
    with pytest.raises(ConfigError, match=r"ephemerides|SPICE"):
        load_scenario(variant(tmp_path, spice=False))


# --- the pair --------------------------------------------------------------


def test_the_pair_is_bound_through_one_flight(tmp_path: Path) -> None:
    """The plant's declared states trace a closed ellipse, not a departure.

    Over 2700 s - 46% of the 5828 s orbit - chief and deputy open from ~2.9 km
    to ~5.6 km and come back. The band is the ellipse; the swing is what tells
    a bound pass apart from the station-kept twins.
    """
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
    """Nothing leaks: the same band ten days on, ~150 orbits at a time.

    A mis-declared eccentricity or plane tilt would grow the ellipse or let the
    two paths cross. Ten days is long enough for a secular mistake to show.
    """
    bench = build(variant(tmp_path, rate=COARSE_S))
    rows = propagate(bench, TEN_DAYS_S, sample_every_s=600.0)
    seps = [separation_m(s["chief"], s["deputy"]) / 1e3 for _, s in rows]
    assert BAND_LO_KM <= min(seps) and max(seps) <= BAND_HI_KM, (
        f"after ten days the pair spans {min(seps):.2f}-{max(seps):.2f} km"
    )


# --- the pointing ----------------------------------------------------------


def test_a_fixed_attitude_loses_the_sister_in_seconds(tmp_path: Path) -> None:
    """The bearing outruns these optics inside 5 s, so the stare is no refinement.

    At 2.8 km the line of sight turns about 0.06 deg/s while deputy holds the
    declared frame, so chief leaves the half-field almost at once and the arc
    ends 20 deg away. This is the number ``scripts/fleet.sh`` acts on by engaging
    the law at 0: with a 10 s engage, the yard's own store recorded 17 frames of
    empty sky while the law walked a 0.7 deg error back. Sampling at 1 s is part
    of the claim - at 60 s the assertion only sees instants after recovery.
    """
    bench = build(variant(tmp_path, rate=FSW_S))
    rows = propagate(bench, 2700.0, sample_every_s=1.0)
    errs = [pointing_deg(s["chief"], s["deputy"]) for _, s in rows]
    left = next((t for (t, _), e in zip(rows, errs, strict=True) if e > HALF_FIELD_DEG), None)
    assert left is not None, (
        f"the bearing never left the {HALF_FIELD_DEG:.3f} deg half-field: this pass "
        "does not need a staring rule, and the plant says it does"
    )
    assert left <= 5.0, f"chief left the field at t={left:.0f} s, not inside the first 5 s"
    assert max(errs) > 10.0, (
        f"the bearing only moved {max(errs):.1f} deg from the declared frame: this pass "
        "is too slow to need a staring rule, and the plant says it needs one"
    )


def test_the_stare_holds_the_sister_once_her_rate_is_built(tmp_path: Path) -> None:
    """The law holds the bearing to hundredths of a degree, and its build-up is bounded.

    From t=60 s on, no second of the 2700 s flight leaves the boresight further
    than 0.021 deg of a 0.286 deg half-field - the target is nowhere near the edge
    of the optics for the whole pass. The build-up is graded too, because it is
    real: deputy is born at zero rate while the bearing runs 0.064 deg/s, so the
    error peaks at 0.302 deg near t=12 s and is inside the field again by t=16 s.
    ``TORQUE_MAX`` is the envelope the law may not ask past, and the plant's wheels
    are declared at exactly that.
    """
    bench = build(variant(tmp_path, rate=FSW_S))
    rows = propagate(bench, 2700.0, gaze=True, engage_s=0.0, sample_every_s=1.0)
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
    assert TORQUE_MAX == 2.0, "the law's ceiling must match the plant's wheel torque"


# --- the sun and the shadow ------------------------------------------------


def test_the_sun_fills_the_cell_the_attitude_points_at_it(tmp_path: Path) -> None:
    """One cell reads the Sun; the three that face away read their noise floor.

    The cells ride the body axes, so which one is full is a statement about the
    declared attitude against the kernels' sun, not about the module: css2 looks
    down -X_B, and this epoch puts the Sun 1.35 deg off inertial -X. Read on
    deputy, whose attitude the gaze law does move - it turns her about an axis
    near the sun line, so her array and her css2 keep the sun they were born with.
    A flipped boresight, a rolled attitude or a solstice date moves the full cell
    onto another axis, and the plant's "both craft earn all flight" story would
    then rest on nothing.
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
    """Fly 2700 s and report the worst shadow, the worst array power, and the dark share.

    The world's own eclipse module and power node are the only witnesses: a plant
    whose sun comes from the kernels can be eclipsed, and the answer is a number
    measured from these messages rather than a claim about where the sun is.
    """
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
    """This date's ephemeris sun leaves the arc sunlit and the arrays earners.

    ``shadowFactor`` stays 1.00 for both craft and each node reports 756 W from
    the first sample to the last. The comparison is the point: the same plant
    declared six months earlier spends three quarters of the same arc in Earth's
    shadow at 0 W, so the epoch is a power decision the kernels enforce.
    """
    lit, watts, dark = _flight_light(tmp_path)
    assert lit == pytest.approx(1.0), f"the pair entered Earth's shadow: min shadow {lit}"
    assert watts > 700.0, f"an array earned only {watts:.0f} W; the plant says 756 W"
    assert dark == 0.0, f"{dark:.0%} of the flight was dark"

    _, march_watts, march_dark = _flight_light(tmp_path, epoch="2026-03-20 00:00:00.0 TDB")
    assert march_dark > 0.6, (
        f"20 March was only {march_dark:.0%} dark: the date is not load-bearing"
    )
    assert march_watts == pytest.approx(0.0), f"20 March's array still earned {march_watts:.0f} W"


# --- the ephemeris world ---------------------------------------------------


def test_the_lens_looks_where_the_rule_points() -> None:
    """The camera mount and ``sim.gaze`` must share one axis, or the frames lie.

    ``--gaze`` steers -Z_B at the sister; a rendered camera looks down its OWN
    +Z, so ``sigma_CB`` has to carry the 180 deg about +X that puts the two on
    the same line. The identity default is a legal declaration and an empty
    store: the world flies a fine bound orbit, the optics film black sky 180 deg
    away, and nothing downstream complains. Asserted on the axis, not the MRP
    literal, so an equivalent roll is still accepted.
    """
    doc = tomllib.loads(PLANT.read_text(encoding="utf-8"))
    cams = doc["camera"]
    assert len(cams) == 1, "this plant's witness is one lens on the gazing vehicle"
    cam = cams[0]
    assert cam["parent"] == "deputy", "the camera must ride the vehicle the rule steers"
    view = q_to_matrix(mrp_to_q(cam["sigma_CB"])) @ np.array([0.0, 0.0, 1.0])
    assert np.allclose(view, [0.0, 0.0, -1.0], atol=1e-9), (
        f"the lens axis is {view}, not -Z_B: --gaze holds the sister off-camera"
    )


def test_the_ephemeris_world_answers_the_same_twice(tmp_path: Path) -> None:
    """Two builds of the same plant agree to the last byte.

    The yard prints a trajectory digest per flight, and that number only means
    anything if the world is repeatable. A gravity body placed by ephemerides is
    where repeatability is genuinely in question: the answer comes from kernel
    files, not from a closed-form propagator, and a read that drifted with the
    wall clock would still look like a fine orbit.
    """
    digests = []
    for _ in range(2):
        rows = propagate(build(variant(tmp_path, rate=FSW_S)), 2700.0, sample_every_s=300.0)
        cells = [f"{t:.3f}" for t, _ in rows]
        cells += [f"{c:.9e}" for _, s in rows for body in ("chief", "deputy") for c in s[body]["r"]]
        digests.append(hashlib.sha256("|".join(cells).encode()).hexdigest())
    assert len(digests[0]) == 64
    assert digests[0] == digests[1], f"the same world flew two different paths: {digests}"


def test_the_moon_and_sun_are_where_the_ephemerides_put_them(tmp_path: Path) -> None:
    """Real ranges at the declared epoch, both of them moving, one in each plane.

    The failure this exists for is a silent fallback: a body declared but never
    placed would sit at the origin (0 km) or freeze at one vector. Perigee and
    apogee bracket the Moon; 1 AU brackets the Sun, and the Sun is also what the
    sensors, the array and the shadow module steer by, so this is the check that
    the plant's light comes from the kernels and not from a vector.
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
        # The Moon travels ~1000 km/h; the Sun's geocentric vector turns ~1 deg/day.
        assert moved > (1e6 if name == "moon" else 1e9), (
            f"{name} moved {moved:.1f} m in two days: it is placed once and then frozen"
        )

    # Which body moves which element is this date's geometry, asserted so that a
    # new epoch fails until the plant's ledger is re-measured: the Sun rides in
    # the plane this pair flies, the Moon stands well out of it.
    assert abs(decs["sun"]) < 2.0, f"Sun at declination {decs['sun']:+.2f} deg: not in this plane"
    assert abs(decs["moon"]) > 10.0, f"Moon at declination {decs['moon']:+.2f} deg: too flat"


def test_the_third_bodies_move_the_pair_and_barely_touch_it(tmp_path: Path) -> None:
    """The distinction the plant rests on: common translation, not break-up.

    Same declared states, the third-body rows present and absent, five days each.
    The pair's path through inertial space differs by hundreds of metres; the
    distance between the two birds differs by about one. A formation does not
    feel a third body - the plant header says so, and this is where that sentence
    is paid for. The baseline drops the Sun with the Moon: with two ephemeris
    bodies in the world, "no third bodies" is a different edit from "no Moon".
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
        "a third body is tidal, and a bigger number means the two birds are not feeling "
        "it in common - check for a body left at the origin"
    )


def test_a_lone_craft_drifts_in_the_lunisolar_field(tmp_path: Path) -> None:
    """The stationkeeping number a km-scale pair is too tight to show.

    The same birds lifted to the geostationary circle for ten days: with the
    third bodies declared, inclination grows where without them nothing moves.
    This is the lunisolar tide that pumps GEO inclination and makes real birds
    carry a stationkeeping budget; the fleet's other plants fly a point-mass
    analytic world and never see it. The baseline drops the Sun with the Moon -
    with an ephemeris sun in the world, "no Moon" is not "nothing pulls".

    A 60 s step: a geostationary period is a day, and the tide is secular, so
    the orbit is resolved far better than the drift needs.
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
