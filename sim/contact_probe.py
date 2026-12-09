"""Contact-rung acceptance: one verdict, two wires, honest geometry.

The bench client for scripts/check_ground_access.sh. It watches the same
access verdict arrive over BOTH paths - the beacon (gs_tcp relaying
BSK_LINK_CONTACT_STATE_TLM) and the truth stream (topic TRUTH_CONTACT) - and
grades it four ways:

1. AGREEMENT: keyed by sim frame, every field the beacon says must equal the
   truth row. They are sampled from the same module read at the same tick, so
   this is exact equality, not tolerance - a divergence is a plumbing bug.
2. INDEPENDENCE: the elevation is RECOMPUTED from the truth state's r_BN_N,
   the station's registry geometry, and sidereal rotation - from first
   principles, not from the module - and must agree to printed precision.
   Visible must equal (elevation > min_elevation), the station's own gate.
3. THE CROSSING: the dark-to-lit flip happens exactly once, at the instant the
   pass geometry predicts from first-principles rates, and the pass STAYS lit
   to the end of the window: this flight only ever contains the entrance, so
   a second flip (in either direction) would mean the verdict is flickering,
   not geometry. Graded on the TRUTH wire - the source, which carries every
   frame whatever the door does - and the taps pre-dial so frame 1 is data: a
   window that starts mid-pass cannot prove a crossing happened, only that one
   was missed.
4. THE BYPASS SIGNATURE (GROUND-LINK b): this seat flies force-linked, because
   its control legs command at frame 9 and a live door would refuse them (the
   door is graded by scripts/check_contact.sh). The claim the bypass must earn
   is that it does not falsify the verdict: the dark rows still arrive on the
   beacon, and they still say visible=0, frame for frame with the source.

The scenario file is read (not assumed): station longitude and threshold come
from the same TOML the world loaded, so probe and plant cannot drift apart.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import struct
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import zmq

from codegen.eds2cosmos import build_eds
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient
from sim.lockstep import TOPIC_TRUTH, TOPIC_TRUTH_CONTACT
from sim.truth_gateway import CONTACT_BYTES, CONTACT_FMT

MU_EARTH = 3.986004418e14  # [m^3/s^2] same constant the analytic world carries
OMEGA_EARTH = 7.2921159e-5  # [rad/s] the sidereal feed's spin, from bskforge
RE_EARTH = 6378137.0  # [m] equatorial radius: the module's planetRadius

TRUTH_F64_COUNT = 22
TRUTH_R_INDEX = 1  # r_BN_N occupies rows 1..3 after SimTimeS


@dataclass(frozen=True)
class VerdictRow:
    """One sampled access verdict, from either wire."""

    sim_time_s: float
    frame: int
    visible: int
    elevation_deg: float
    slant_range_km: float
    cnr_db: float = 0.0
    margin_db: float = 0.0
    rx_power_dbw: float = 0.0
    fspl_db: float = 0.0
    dark_code: int = 0


class ContactTap:
    """Reads the truth socket: state frames and verdict frames, by topic."""

    def __init__(self, truth_dial: str) -> None:
        """Subscribe ALL topics of this instance's truth PUB."""
        context = zmq.Context.instance()
        self.sock = context.socket(zmq.SUB)
        self.sock.connect(truth_dial)
        self.sock.setsockopt(zmq.SUBSCRIBE, b"")
        self.sock.setsockopt(zmq.RCVTIMEO, 200)
        self.states: dict[int, tuple[float, tuple[float, float, float]]] = {}
        self.verdicts: dict[int, VerdictRow] = {}
        self.unknown_topics = 0

    def poll(self) -> None:
        """Take every queued frame; route by TOPIC, never by payload size."""
        while True:
            try:
                parts = self.sock.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(parts) != 2:
                continue
            topic, payload = parts
            if topic == TOPIC_TRUTH and len(payload) == TRUTH_F64_COUNT * 8:
                rows = struct.unpack(f"<{TRUTH_F64_COUNT}d", payload)
                # TruthState carries SimTimeS, not the frame counter: key by
                # integer sim seconds - the tick - and match verdicts to it by
                # their own SimTimeS, never by assuming frame == second.
                self.states[round(rows[0])] = (
                    rows[0],
                    rows[TRUTH_R_INDEX : TRUTH_R_INDEX + 3],
                )
            elif topic == TOPIC_TRUTH_CONTACT and len(payload) == CONTACT_BYTES:
                (
                    t,
                    frame,
                    visible,
                    el,
                    rng,
                    cnr,
                    margin,
                    rx,
                    fspl,
                    dark,
                ) = struct.unpack(CONTACT_FMT, payload)
                self.verdicts[int(frame)] = VerdictRow(
                    t,
                    int(frame),
                    int(visible),
                    el,
                    rng,
                    cnr,
                    margin,
                    rx,
                    fspl,
                    int(dark),
                )
            elif topic not in (TOPIC_TRUTH, TOPIC_TRUTH_CONTACT):
                self.unknown_topics += 1


class BeaconTap:
    """Reads the beacon: CONTACT_STATE packets off the gs_tcp downlink."""

    def __init__(self, client: GroundClient, msgid: int, offsets: dict[str, int]) -> None:
        """Store the packet identity and the EDS-derived field offsets."""
        self.client = client
        self.msgid = msgid
        self.offsets = offsets
        self.verdicts: dict[int, VerdictRow] = {}
        self.packets = 0

    def poll(self, horizon: float) -> int:
        """Drain queued beacon packets up to a wall slice; return how many."""
        taken = 0
        while taken < 2000:
            pkt = self.client.recv_packet(min(horizon, time.monotonic() + 0.05))
            if pkt is None:
                return taken
            taken += 1
            if int.from_bytes(pkt[:2], "big") != self.msgid:
                continue
            self.packets += 1
            off = self.offsets
            frame = struct.unpack_from("<Q", pkt, off["Frame"])[0]
            self.verdicts[frame] = VerdictRow(
                struct.unpack_from("<d", pkt, off["SimTimeS"])[0],
                frame,
                int(struct.unpack_from("<Q", pkt, off["Visible"])[0]),
                struct.unpack_from("<d", pkt, off["BestElevationDeg"])[0],
                struct.unpack_from("<d", pkt, off["SlantRangeKm"])[0],
                struct.unpack_from("<d", pkt, off["CnrDb"])[0],
                struct.unpack_from("<d", pkt, off["MarginDb"])[0],
                struct.unpack_from("<d", pkt, off["RxPowerDbw"])[0],
                struct.unpack_from("<d", pkt, off["FsplDb"])[0],
                int(struct.unpack_from("<Q", pkt, off["DarkCode"])[0]),
            )
        return taken  # the 2000-packet slice ran out: re-enter next cycle


def station_geometry(scenario: Path, station_name: str | None) -> tuple[float, float]:
    """(longitude_deg, min_elevation_deg) of the referenced site, from the TOML."""
    doc = tomllib.loads(scenario.read_text())
    stations = doc.get("ground_station", [])
    if not stations:
        raise ValueError(f"{scenario}: no [[ground_station]] registry to grade")
    referenced = {
        name for sc in doc.get("spacecraft", []) for name in sc.get("ground_stations", [])
    }
    known = {s["name"] for s in stations}
    if not referenced:
        raise ValueError(f"{scenario}: no vehicle references a station")
    if not referenced <= known:  # the schema refuses this at load; keep the probe honest too
        raise ValueError(f"{scenario}: dangling references {sorted(referenced - known)}")
    pick = station_name or sorted(referenced)[0]
    row = next(s for s in stations if s["name"] == pick)
    if station_name is None and len(referenced) > 1:
        raise ValueError(f"{scenario}: {len(referenced)} sites referenced; pass --station")
    return float(row["long"]), float(row.get("min_elevation", 0.0))


def site_inertial(longitude_deg: float, sim_time_s: float) -> tuple[float, float, float]:
    """The site's inertial position: the same sidereal rotation the feed writes.

    The feed maps inertial -> planet-fixed with Rz(-theta), theta = Omega*t,
    so the fixed site [Re cos(lam), Re sin(lam), 0] rides inertial as
    [Re cos(lam+theta), Re sin(lam+theta), 0].
    """
    theta = OMEGA_EARTH * sim_time_s
    lam = math.radians(longitude_deg) + theta
    return (RE_EARTH * math.cos(lam), RE_EARTH * math.sin(lam), 0.0)


def tie_floor_s(scenario_path: Path, station: str) -> float | None:
    """The ``[[spacecraft.link]]`` min_cnr_db for STATION, from the TOML.

    The probe grades the RF tail against the DECLARED floor, and it reads
    the floor from the same file the world read - probe and plant cannot
    drift, the station_geometry rule again. None means no tie: the row's
    RF tail must then be all zeros and BELOW MARGIN must never appear.
    """
    data = tomllib.loads(Path(scenario_path).read_text())
    for sc in data.get("spacecraft", []):
        for tie in sc.get("link", []):
            if tie.get("station") == station:
                floor = tie.get("min_cnr_db")
                return None if floor is None else float(floor)
    return None


# --- the independent power recompute (GROUND-LINK c step 5) --------------------------------
#
# The step-(c) plan promised "an independent power recompute next to the
# geometry one" this file already owns. Independent means: arithmetic the
# probe does ITSELF from the quantities the scenario DECLARED - it never
# calls the module, and the module's internals are only ever consulted for
# its CONTRACT (how a declaration becomes dB). Three laws, honest about
# what each can catch:
#
#   fspl      pure geometry: FSPL = 20 log10(4 pi d / lambda), d from the
#             ROW's own slant range, lambda from the DECLARED frequency.
#             Catches unit drift and range/frequency miswiring.
#   rx_power  the budget's sum, re-added from declarations: EIRP + G_rx -
#             FSPL, EIRP = 10log10(P_tx) + 10log10(eta) + D (linkBudget.cpp
#             and simpleAntenna.cpp are explicit about this shape). Catches
#             swapped antennas and dropped gains.
#   noise     what the module will NOT let anyone re-derive is the sky:
#             P_N = k (T_E + (1-eta) T_amb + eta T_sky) B, and T_sky is a
#             model (Haslam/galaxy/ambient), not a declaration. So the
#             probe does not recompute noise - it INVERTS the row for the
#             system temperature and grades it PHYSICAL: at least the
#             declared receiver, at most receiver plus any plausible sky
#             and ambient. A zero tail, a wrong T_E on the wire, or a
#             bandwidth swap trips this; a wrong galaxy model rightly does
#             not, because that is the module's opinion, not a lie.
#
# Defaults are IMPORTED from the bskforge schema, never restated, so the
# probe cannot disagree with the world about what an omitted field means.

_K_BOLTZMANN = 1.380649e-23  # J/K, exact (SI 2019)
_C_LIGHT = 299792458.0  # m/s, exact
_SKY_AMBIENT_CAP_K = 700.0  # generous: a hot galaxy through a lossy feed


def tie_hardware(scenario_path: Path, station: str) -> dict | None:
    """The DECLARED radio for the STATION tie: TOML values over schema defaults.

    Returns None when the scenario holds no tie for the station - the same
    absence the row answers with its zero sentinel.
    """
    from bskforge.schema.comm import AntennaConfig

    fields = AntennaConfig.model_fields
    defaults = {name: f.default for name, f in fields.items()}
    data = tomllib.loads(Path(scenario_path).read_text())
    site = next((g for g in data.get("ground_station", []) if g.get("name") == station), None)
    for sc in data.get("spacecraft", []):
        for tie in sc.get("link", []):
            if tie.get("station") != station:
                continue
            tx = {**defaults, **(tie.get("antenna") or {})}
            rx = {**defaults, **((site or {}).get("antenna") or {})}
            return {
                "tx_power_w": float(tx["tx_power"]),
                "tx_gain_db": float(tx["directivity_db"]),
                "tx_eta": float(tx["radial_efficiency"]),
                "rx_gain_db": float(rx["directivity_db"]),
                "rx_eta": float(rx["radial_efficiency"]),
                "freq_hz": float(tx["frequency"]),
                "rx_noise_temp_k": float(rx["noise_temperature"]),
                "rx_bandwidth_hz": float(rx["bandwidth"]),
            }
    return None


def recompute_fspl_db(slant_range_km: float, freq_hz: float) -> float:
    """Free-space path loss, 20 log10(4 pi d / lambda) - pure geometry."""
    lam = _C_LIGHT / freq_hz
    return 20.0 * math.log10(4.0 * math.pi * (slant_range_km * 1000.0) / lam)


def recompute_rx_power_dbw(hw: dict, fspl_db: float) -> float:
    """Rx power = EIRP_tx + G_rx - FSPL, every term re-added from declarations."""
    eirp_dbw = (
        10.0 * math.log10(hw["tx_power_w"]) + 10.0 * math.log10(hw["tx_eta"]) + hw["tx_gain_db"]
    )
    g_rx_db = hw["rx_gain_db"] + 10.0 * math.log10(hw["rx_eta"])
    return eirp_dbw + g_rx_db - fspl_db


def derive_system_temp_k(rx_power_dbw: float, cnr_db: float, bandwidth_hz: float) -> float:
    """The system temperature the row implies: P_N = Rx/CNR = k T_S B, inverted.

    This is a READING, not a claim about the sky model - the probe hands it
    to the physical band law (tie_hardware's receiver temperature as floor,
    receiver plus a generous sky+ambient as ceiling).
    """
    p_n_w = 10.0 ** ((rx_power_dbw - cnr_db) / 10.0)
    return p_n_w / (_K_BOLTZMANN * bandwidth_hz)


def recompute_elevation_deg(
    r_sc: tuple[float, float, float], r_site: tuple[float, float, float]
) -> float:
    """90 deg minus the angle between the site zenith and the line of sight."""
    los = tuple(a - b for a, b in zip(r_sc, r_site, strict=True))
    los_n = math.sqrt(sum(c * c for c in los))
    site_n = math.sqrt(sum(c * c for c in r_site))
    cos_t = sum(a * b for a, b in zip(los, r_site, strict=True)) / (los_n * site_n)
    return 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, cos_t))))


def expected_aos_s(longitude_deg: float, min_elevation_deg: float, r_orb: float) -> float:
    """When the gate opens, from circular-orbit rates and the elevation cone.

    Access begins where the central angle equals acos((Re/Ro)cos(el)) - el;
    the closing rate is the orbit's inertial angular rate minus the spin.
    """
    gamma = (
        math.degrees(math.acos(RE_EARTH / r_orb * math.cos(math.radians(min_elevation_deg))))
        - min_elevation_deg
    )
    rate = math.degrees(math.sqrt(MU_EARTH / r_orb**3)) - math.degrees(OMEGA_EARTH)
    return (longitude_deg - gamma) / rate


def main(argv: list[str] | None = None) -> int:
    """Run the contact acceptance; return the process exit code."""
    ap = argparse.ArgumentParser(description="contact-rung acceptance client")
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--scenario",
        type=Path,
        default=Path("sim/scenarios/chief_contact.toml"),
        help="the TOML under test (source of the site geometry)",
    )
    ap.add_argument("--station", default=None, help="site name when several are referenced")
    ap.add_argument(
        "--until-s", type=float, default=70.0, help="grade verdicts up to this sim time"
    )
    ap.add_argument("--aos-tol-s", type=float, default=10.0, help="tolerance on the predicted AOS")
    ap.add_argument(
        "--dump",
        type=Path,
        default=Path("/tmp/opencode/contact_probe_data.json"),
        help="where the collected rows are written for post-hoc analysis",
    )
    args = ap.parse_args(argv)

    block = ports(args.instance)
    # DIAL ORDER IS THE WINDOW. A ZMQ SUB that connects before the PUB binds
    # queues everything; a SUB that dials late simply never sees the frames it
    # missed - and a verdict stream that starts mid-pass cannot prove a
    # dark-to-lit crossing. So the truth socket goes up FIRST, before the EDS
    # model is even parsed, and the beacon session (a TCP listener the mission
    # only opens after boot) retries until the yard is up. The pre-dial makes
    # the probe a patient listener: the WHOLE flight, frame 0 onward, is data.
    truth = ContactTap(f"tcp://127.0.0.1:{block.truth}")

    long_site, min_el = station_geometry(args.scenario, args.station)
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    contact = pkts["BSK_LINK_CONTACT_STATE_TLM"]
    offsets = {
        name: contact.byte_offset(f".{name}")
        for name in (
            "SimTimeS",
            "Frame",
            "Visible",
            "BestElevationDeg",
            "SlantRangeKm",
            "CnrDb",
            "MarginDb",
            "RxPowerDbw",
            "FsplDb",
            "DarkCode",
        )
    }

    dial_deadline = time.monotonic() + 180.0
    while True:
        try:
            client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
            break
        except OSError:
            if time.monotonic() >= dial_deadline:
                print(f"beacon gateway :{block.beacon} never came up")
                return 1
            time.sleep(0.5)
    beacon = BeaconTap(client, contact.msgid, offsets)
    print(
        f"pre-dialed; site {args.station or 'referenced'} at {long_site:+.2f} deg, "
        f"gate {min_el:.1f} deg; truth + beacon taps live"
    )

    deadline = time.monotonic() + args.until_s + 240.0
    # Both taps were pre-dialed, so every frame from 0 is in hand by the time
    # a verdict newer than until_s appears on both: that is the break. The
    # quiet-after-speaking exit covers a world that died mid-flight: grade
    # what arrived and let the requires below say which law the gap breaks.
    first_seen: dict[str, float] = {}
    try:
        while time.monotonic() < deadline:
            horizon = min(deadline, time.monotonic() + 0.2)
            truth.poll()
            taken = beacon.poll(horizon)
            now = time.monotonic()
            if truth.verdicts and "truth" not in first_seen:
                first_seen["truth"] = now
            if beacon.verdicts and "beacon" not in first_seen:
                first_seen["beacon"] = now
            newest_truth = max(truth.verdicts) if truth.verdicts else -1
            newest_beacon = max(beacon.verdicts) if beacon.verdicts else -1
            if (
                newest_truth >= args.until_s
                and newest_beacon >= args.until_s
                and len(beacon.verdicts) > 30
            ):
                break
            if not taken and "beacon" in first_seen and now - first_seen["beacon"] > 10:
                break  # the beacon went quiet after speaking: grade what arrived
            time.sleep(0.01)
    finally:
        client.close()

    fails: list[str] = []

    def require(cond: bool, verdict: str) -> None:
        """Fail LOUD but keep grading: a half-verdict hides a ledger."""
        print(verdict if cond else f"FAIL: {verdict}")
        if not cond:
            fails.append(verdict)

    frames = sorted(set(truth.verdicts) & set(beacon.verdicts))
    dark = {f for f, row in truth.verdicts.items() if row.visible == 0}
    require(len(beacon.verdicts) > 30, f"beacon carried {len(beacon.verdicts)} verdict rows")
    require(len(truth.verdicts) > 30, f"truth carried {len(truth.verdicts)} verdict rows")
    # 4. THE BYPASS SIGNATURE (GROUND-LINK b). This seat flies FORCE-LINKED:
    #    its control legs need the uplink at frame 9, and a door that enforces
    #    the horizon would refuse those commands (that is its job - it is
    #    graded by scripts/check_contact.sh, not here). So the two wires are
    #    twins again, and the extra claim the bypass must earn is that it does
    #    not falsify the verdict: the DARK rows still arrive, and they still
    #    read visible=0, frame for frame with the source.
    #    SAMENESS IS GRADED WHERE BOTH WIRES COULD HEAR. The taps attach at
    #    moments of the bench's own choosing: truth is a SUB that dials before
    #    the world binds, and its FIRST frame is a kernel-race coin flip (two
    #    sweeps, deterministic: frame 1 was written while the connection was
    #    still completing and the subscription landed for frame 2 onward - the
    #    classic slow-joiner window; the dumps show truth starting at frame 2
    #    while the beacon listener, dialed by the mission at its own moment,
    #    had it). A frame one side never received cannot agree or disagree, so
    #    the law lives mid-pass: every frame INSIDE the window both taps
    #    demonstrably stood for must be on both wires, and the starts are bound
    #    separately by the frames[0] <= 5 claim below, which is what protects
    #    the dark-to-lit crossing. Boundary frames are printed, never silently
    #    forgiven; a falsified, dropped or reordered row mid-pass still dies
    #    here exactly as the strict set-equality killed it before.
    lo = frames[0] if frames else 0
    hi = frames[-1] if frames else 0
    truth_only = sorted(set(truth.verdicts) - set(beacon.verdicts))
    beacon_only = sorted(set(beacon.verdicts) - set(truth.verdicts))
    truth_holes = [f for f in truth_only if lo <= f <= hi]
    beacon_holes = [f for f in beacon_only if lo <= f <= hi]
    if truth_only or beacon_only:
        print(
            "  boundary frames (each tap's own attach/drain moment, not verdicts): "
            f"truth-only {truth_only[:4]!r}, beacon-only {beacon_only[:4]!r}"
        )
    require(
        not truth_holes and not beacon_holes,
        "both wires carry the SAME frames mid-pass "
        f"(truth holes: {truth_holes[:4]!r}, beacon holes: {beacon_holes[:4]!r})",
    )
    require(
        bool(frames) and frames[0] <= 5,
        f"the taps heard the stream from the start "
        f"(first frame {frames[0] if frames else 'none'}; a late dial cannot prove a crossing)",
    )
    require(
        bool(dark) and dark <= set(beacon.verdicts),
        f"force-link delivered the DARK rows too ({len(dark)} of them), "
        "without rewriting what they say",
    )
    require(
        truth.unknown_topics == 0,
        f"truth socket carried {truth.unknown_topics} frames on unknown topics",
    )

    # 1. AGREEMENT: exact field equality, both wires, every shared frame.
    exact = all(
        truth.verdicts[f] == beacon.verdicts[f]
        for f in frames
        if truth.verdicts[f].sim_time_s <= args.until_s
    )
    require(exact, "every shared frame agrees field-for-field on both wires")

    # 1b. THE RF TAIL (GROUND-LINK c): the electrical reading obeys its own
    #     declared law, and neither wire is allowed to invent one. With no
    #     tie, the tail is zeros - Basilisk's sentinel for "no RF declared"
    #     - and BELOW MARGIN is a word nothing may speak. With a tie, the
    #     margin is arithmetic (CNR minus the floor the TOML declares), the
    #     why-dark code is the row's own verdict recomputed here, and a
    #     visible bird is a MEASURED bird: the budget updates every tick.
    floor = tie_floor_s(Path(args.scenario), args.station)
    live = [truth.verdicts[f] for f in frames if truth.verdicts[f].sim_time_s <= args.until_s]
    if floor is None:
        require(
            all(
                row.cnr_db == 0.0
                and row.margin_db == 0.0
                and row.rx_power_dbw == 0.0
                and row.fspl_db == 0.0
                and row.dark_code in (0, 1)
                and row.dark_code == (0 if row.visible else 1)
                for row in live
            ),
            "no tie: the RF tail stays zero and dark code never claims margin",
        )
    else:
        require(
            all(
                row.cnr_db == 0.0 or abs(row.margin_db - (row.cnr_db - floor)) < 1e-9
                for row in live
            ),
            f"margin is arithmetic against the declared {floor} dB floor",
        )

        def dark_law(row: VerdictRow) -> bool:
            """Horizon first, margin second - the world's own law."""
            if not row.visible:
                return row.dark_code == 1
            return row.dark_code == (2 if row.margin_db < 0.0 else 0)

        require(
            all(dark_law(row) for row in live if row.cnr_db > 0.0),
            "the why-dark code agrees with the row's own visible and margin",
        )
        lit = [row for row in live if row.visible and row.frame > 2]
        require(
            bool(lit) and all(row.cnr_db > 0.0 for row in lit),
            "every visible row (past the init tick) carries a MEASURED CNR",
        )

    # 2. INDEPENDENCE: recompute elevation and visibility from truth r + site.
    worst_gap = 0.0
    gate_breaks = 0
    graded = 0
    for f in frames:
        row = truth.verdicts[f]
        if row.sim_time_s > args.until_s:
            continue
        state = truth.states.get(round(row.sim_time_s))
        if state is None:
            continue
        _state_t, r_sc = state
        site = site_inertial(long_site, row.sim_time_s)
        el = recompute_elevation_deg(r_sc, site)
        worst_gap = max(worst_gap, abs(el - row.elevation_deg))
        graded += 1
        if abs(el - min_el) < 1e-3:
            gate_breaks += 1  # a boundary row: the gate decision is a coinflip, skip it
        elif row.visible != int(el > min_el):
            gate_breaks += 999
    require(graded > 30, f"recompute graded {graded} frames")
    require(
        worst_gap < 1e-4,
        f"elevation matches the independent recompute (worst gap {worst_gap:.2e} deg)",
    )
    require(gate_breaks == 0, "visible == (elevation > min_elevation) on every graded frame")

    # 3. THE CROSSING: one dark-to-lit flip at the predicted instant, and NO
    #    second flip anywhere: this site's meridian crossing sits far past the
    #    flight (the ground track closes at 0.058 deg/s), so the window can
    #    only ever contain the entrance - a second flip would be flicker, not
    #    geometry. Compared on SIM TIME, the row's own stamp: the frame key is
    #    a counter, not a clock.
    seq = [(f, truth.verdicts[f].visible) for f in sorted(truth.verdicts)]
    flips = [b for a, b in itertools.pairwise(seq) if a[1] != b[1]]
    flip_print = [(round(truth.verdicts[f].sim_time_s, 1), v) for f, v in flips]
    require(
        len(flips) == 1 and flips[0][1] == 1,
        f"exactly one visible-flip, dark-to-lit: {flip_print!r}",
    )
    first = truth.states.get(round(truth.verdicts[min(truth.verdicts)].sim_time_s))
    r_orb = math.sqrt(sum(c * c for c in first[1])) if first else 7.0e6
    expect = expected_aos_s(long_site, min_el, r_orb)
    aos_s = truth.verdicts[flips[0][0]].sim_time_s if flips else -1.0
    require(
        bool(flips) and abs(aos_s - expect) <= args.aos_tol_s,
        f"AOS at t={aos_s:.1f} s, geometry predicted {expect:.1f} s (+-{args.aos_tol_s:g})",
    )

    if not frames:  # every graded rule above has already failed loudly
        print("CONTACT VERDICT: FAIL - no frames arrived on BOTH wires to grade")
        return 1
    args.dump.parent.mkdir(parents=True, exist_ok=True)
    args.dump.write_text(
        json.dumps(
            {
                "until_s": args.until_s,
                "site": {"long_deg": long_site, "min_elev_deg": min_el},
                "truth_verdicts": [vars(v) for v in truth.verdicts.values()],
                "beacon_verdicts": [vars(v) for v in beacon.verdicts.values()],
                "states": {str(k): {"t": v[0], "r": list(v[1])} for k, v in truth.states.items()},
            }
        )
    )
    print(f"  data dump: {args.dump}")
    sample = truth.verdicts[frames[len(frames) // 2]]
    print(
        f"  sample row f={sample.frame}: visible={sample.visible} "
        f"el={sample.elevation_deg:+.3f} deg range={sample.slant_range_km:.1f} km"
    )

    if fails:
        print(f"CONTACT VERDICT: FAIL ({len(fails)})")
        return 1
    print("CONTACT VERDICT: PASS - one verdict, two wires, honest geometry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
