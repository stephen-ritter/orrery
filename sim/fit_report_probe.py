"""Fit-report acceptance: the craft's standing self-report, read from the beacon.

Runs against a twin fleet (``scripts/fleet.sh up``): the vehicles' OBC_HK
(0x08CD) now carries the fit mirror - verdict, masks, per-type presence,
staleness ages - and this client is the operator's seat, decoding through
the EDS model itself so it cannot disagree with the defs about the wire.
Three legs, one per boot of a fleet:

``honest``    both birds: MATCHED, built == world digests, declared ==
              streamed, silent/denied empty, presence bytes exactly the
              hardware the scenario's TOMLs declare, source ages small (the
              fit report's own age only grows - its silence is health).
``unfitted``  the deputy boot with its magnetometer block deleted: the
              row masks DO NOT MOVE (the bundle row is still claimed by
              the instruments sharing it) - the boot handshake could not
              see this change at all. The presence byte reads UNFITTED
              anyway, the verdict stays MATCHED, and MAG_FIELD_NORM_T
              still reads 0 T: the zero that used to be the only "fact"
              about the missing instrument is exactly the lie the
              presence byte replaces. Chief, unchanged, still FITTED.
``freeze``    arm one bird (ENABLE), then stop the world with a real
              freeze (``docker pause``) while the craft containers keep
              their wall-clock heartbeat. The rate-feed watchdog lives on
              fcs's scheduler wake, so it is the one witness a silent
              feed cannot silence: two beats and the armed law latches
              SAFE (EID 23 names the stall) while the inert bird stays
              in sense mode - the trip belongs to the armed law only.
              OBC_HK keeps flowing with the watermark frozen: the world
              dead, the craft alive, now readable onboard. Resume: the
              trip holds (a latch, not a blip) until ground ENABLEs on
              fresh knowledge, and torque flows again frame-exact.

The expectations come from ``--expect``: the same TOML loader the plant
itself reads (bskforge's), rendered into the masks the manifest will
declare. The driver passes those numbers in; this module's job is to
read what the CRAFT says about itself and grade it against them - never
to decide the world's law twice by hand.
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import time
from pathlib import Path

from codegen.eds2cosmos import build_eds
from sim.fleet import scenario_vehicles
from sim.ground_probe import GroundClient, build_cmd
from sim.parts import fit_type_list, hk_fit_entry

REPO = Path(__file__).resolve().parent.parent
MISSION_DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs" / "eds"
CFS = REPO / "cfs_mission" / "cFS"

# Presence bytes in mask order: the ONE rule (registry type list) rendered
# into the HK entry names. Bit n of an expected mask is type n of that list.
PRESENCE_ITEMS = [hk_fit_entry(t) for t in fit_type_list()]


class Hk:
    """One vehicle's beacon seat: EDS-model offsets, freshest reads."""

    def __init__(self, name: str, tlm_port: int, cmd_port: int) -> None:
        """Open the two gateway sessions and freeze the model offsets."""
        self.name = name
        eds = build_eds(CFS, MISSION_DEFS)
        pkts = {p.name: p for p in eds.packets()}
        self.obc = pkts["OBC_HK_TLM"]
        self.fcs = pkts["FCS_HK_TLM"]
        self.torque = pkts["BSK_LINK_TORQUE_COMMAND_TLM"]
        self.fcs_cmd = pkts["FCS_CMD"]
        self.client = GroundClient(tlm_port=tlm_port, cmd_port=cmd_port)
        self.obc_count = 0
        self.fit: dict[str, int] = {}
        self.ages: tuple[int, int, int] | None = None
        self.age_max: int | None = None
        self.fcs_mode: int | None = None
        self.mag_norm: float | None = None
        self.torque_frames: set[int] = set()

    def close(self) -> None:
        """Drop the gateway sessions."""
        self.client.close()

    def enable(self) -> None:
        """Uplink FCS_ENABLE - the only command this bench ever sends."""
        self.client.send_packet(build_cmd(self.fcs_cmd.msgid, 1))

    def _u32(self, pkt: bytes, offset: int) -> int:
        return int.from_bytes(pkt[offset : offset + 4], "little")

    def pump(self, seconds: float) -> None:
        """Drink the beacon for a span, keeping only the freshest reads."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            pkt = self.client.recv_packet(min(time.monotonic() + 1.0, deadline))
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            if msgid == self.obc.msgid:
                self.obc_count += 1
                fit = {"FIT_VERDICT": pkt[self.obc.byte_offset(".FitVerdict")]}
                for key, item in (
                    ("FIT_DECLARED_BITS", ".FitDeclaredBits"),
                    ("FIT_STREAMED_BITS", ".FitStreamedBits"),
                    ("FIT_SILENT_BITS", ".FitSilentBits"),
                    ("FIT_DENIED_BITS", ".FitDeniedBits"),
                    ("FIT_BUILT_HASH", ".FitBuiltHash"),
                    ("FIT_WORLD_HASH", ".FitWorldHash"),
                    ("AGE_MAX_FRAME", ".AgeMaxFrame"),
                ):
                    fit[key] = self._u32(pkt, self.obc.byte_offset(item))
                for item in PRESENCE_ITEMS:
                    fit[item] = pkt[self.obc.byte_offset(f".{item}")]
                self.fit = fit
                self.age_max = fit["AGE_MAX_FRAME"]
                self.ages = (
                    self._u32(pkt, self.obc.byte_offset(".AgeSensorTicks")),
                    self._u32(pkt, self.obc.byte_offset(".AgeOnboardTicks")),
                    self._u32(pkt, self.obc.byte_offset(".AgeFitTicks")),
                )
                # |B| as the OBC mirrors it: the zero that used to be the
                # only "fact" about a missing magnetometer lives here.
                self.mag_norm = float(
                    struct.unpack_from("<d", pkt, self.obc.byte_offset(".MagFieldNormT"))[0]
                )
            elif msgid == self.fcs.msgid:
                self.fcs_mode = pkt[self.fcs.byte_offset(".Mode")]
            elif msgid == self.torque.msgid:
                self.torque_frames.add(
                    int(struct.unpack_from("<Q", pkt, self.torque.byte_offset(".Frame"))[0])
                )

    def wait_for(self, predicate, seconds: float, what: str) -> None:  # noqa: ANN001 - callable
        """Pump the beacon until the predicate holds, or name the timeout."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.pump(1.0)
            if predicate():
                return
        raise AssertionError(f"{self.name}: timed out waiting for {what}")

    def wait_for_verdict(self, seconds: float = 30.0) -> None:
        """Wait until the craft has STATED a fit verdict, not merely sent a row.

        Housekeeping streams from boot while bsk_link's handshake latches seconds later
        (measured at MET 00:00:05.6 on the fleet plant), and FIT_VERDICT 0 means "no
        verdict yet". Waiting on the PRESENCE of a fit read - which is what
        `bool(hk.fit)` is, since a populated dict is truthy whatever the byte inside it
        says - therefore asserts on a value the craft had not decided yet, and the gate
        outcome depends on how many pre-handshake rows the beacon had already put on the
        wire when the probe connected. This yard legislates against that shape
        elsewhere ("waits already sitting in the socket buffer PREDATE the order they
        would grade"); this is the same law, applied here.

        The verdict assertions downstream are unchanged: a craft that never reaches a
        verdict still fails, on this named timeout instead of on a pre-verdict sample.
        """
        self.wait_for(
            lambda: bool(self.fit) and self.fit["FIT_VERDICT"] != 0,
            seconds,
            "a stated fit verdict (every row so far carried 0 = undecided)",
        )

    @property
    def presence_mask(self) -> int:
        """The presence bytes as the mask the world declared (bit = type order)."""
        return sum((self.fit[item] & 1) << bit for bit, item in enumerate(PRESENCE_ITEMS))


def declared_masks(scenario: str) -> dict[str, tuple[int, int]]:
    """Vehicle -> (presence mask, row mask) as the world WILL declare them.

    The rule is forge's own, line for line (TOML sensors + rendered eyes +
    declared tanks + commanded wheels), read through the AUDITED loader
    (sim/fleet_policy: the one door a manifest may enter through) - so an
    expectation here is the manifest's promise, not a second hand-kept
    copy that could rot beside it.
    """
    from sim.fleet_policy import load_fleet
    from sim.parts import declared_mask, declared_types_mask, frame_rows, load_registry

    rows = frame_rows(load_registry())
    config = load_fleet(scenario)
    masks: dict[str, tuple[int, int]] = {}
    for sc_cfg in config.spacecraft:
        cams = [c for c in config.camera if c.parent == sc_cfg.name]
        tanks = any(getattr(e, "fuel_tank", None) is not None for e in sc_cfg.effectors)
        fitted = (
            frozenset(str(sensor.type) for sensor in sc_cfg.sensors)
            | ({"camera"} if cams else frozenset())
            | ({"fuel_tank"} if tanks else frozenset())
            | ({"power"} if sc_cfg.power is not None else frozenset())
            | ({"reactionWheels"} if sc_cfg.reaction_wheels() is not None else frozenset())
        )
        masks[sc_cfg.name] = (
            declared_types_mask(fitted, rows),
            declared_mask(
                fitted,
                None,
                rows,
                claims=("contact",) if getattr(sc_cfg, "ground_stations", None) else (),
            ),
        )
    return masks


def check_honest(vehicles: list[Hk], digest: int, masks: dict[str, int]) -> None:
    """The honest boot: every standing byte agrees with the world's promise."""
    for hk in vehicles:
        hk.wait_for_verdict()
        fit = hk.fit
        assert fit["FIT_VERDICT"] == 1, f"{hk.name}: verdict {fit['FIT_VERDICT']} != MATCHED"
        assert fit["FIT_BUILT_HASH"] == digest, (
            f"{hk.name}: built {fit['FIT_BUILT_HASH']:#010x} != {digest:#010x}"
        )
        assert fit["FIT_WORLD_HASH"] == digest, (
            f"{hk.name}: world {fit['FIT_WORLD_HASH']:#010x} != {digest:#010x}"
        )
        assert fit["FIT_SILENT_BITS"] == 0, f"{hk.name}: silent rows {fit['FIT_SILENT_BITS']:#x}"
        assert fit["FIT_DENIED_BITS"] == 0, f"{hk.name}: denied rows {fit['FIT_DENIED_BITS']:#x}"
        assert fit["FIT_DECLARED_BITS"] == fit["FIT_STREAMED_BITS"], (
            f"{hk.name}: declared {fit['FIT_DECLARED_BITS']:#x} != streamed "
            f"{fit['FIT_STREAMED_BITS']:#x}"
        )
        assert hk.presence_mask == masks[hk.name], (
            f"{hk.name}: presence {hk.presence_mask:#x} != declared {masks[hk.name]:#x}: {fit}"
        )
        assert hk.ages is not None, f"{hk.name}: no ages yet"
        assert hk.ages[0] <= 3 and hk.ages[1] <= 3, (
            f"{hk.name}: source ages {hk.ages[:2]} on a live world"
        )
        # The fit report is event telemetry: it spoke at the boot handshake
        # and keeps silent for a healthy session (a publish that could land
        # in the physics' window moves the physics). So its age only has to
        # be REAL here - the number that means "a report was heard" - while
        # it grows uneventfully beside the source ages.
        assert hk.ages[2] != 0xFFFFFFFF, f"{hk.name}: fit report never heard"


def check_unfitted(
    vehicles: dict[str, Hk], masks: dict[str, int], row_mask: int, victim: str, witness: str
) -> None:
    """The exit fly: one instrument deleted, the rows blind, the byte honest."""
    hk = vehicles[victim]
    hk.wait_for_verdict()
    assert hk.fit["FIT_VERDICT"] == 1, (
        f"{victim}: verdict must STAY matched, got {hk.fit['FIT_VERDICT']}"
    )
    assert hk.fit["FIT_DECLARED_BITS"] == row_mask, (
        f"{victim}: row mask moved ({hk.fit['FIT_DECLARED_BITS']:#x} != {row_mask:#x}) - a deleted "
        "instrument inside a bundle row must not be visible there: THAT is the proof the boot "
        "handshake alone could never see this boot"
    )
    mag = hk_fit_entry("magnetometer")
    assert hk.fit[mag] == 0, (
        f"{victim}: {mag} = {hk.fit[mag]}, expected UNFITTED with the block deleted"
    )
    assert hk.presence_mask == masks[victim], (
        f"{victim}: presence {hk.presence_mask:#x} != {masks[victim]:#x} with the mag block deleted"
    )
    hk.wait_for(lambda: hk.mag_norm is not None, 30.0, "first OBC_HK frame carrying |B|")
    assert hk.mag_norm == 0.0, (
        f"{victim}: field norm {hk.mag_norm} != 0 - the zero-fill the byte replaces"
    )
    other = vehicles[witness]
    other.wait_for_verdict()
    assert other.fit[mag] == 1, f"{witness}: the witness lost its own magnetometer byte"


def check_freeze(armed: Hk, inert: Hk, world_container: str) -> None:
    """Silence, witnessed on the one wake the silent feed cannot stop."""
    armed.wait_for(lambda: armed.fcs_mode == 0, 30.0, "sense mode at boot")
    inert.wait_for(lambda: inert.fcs_mode == 0, 30.0, "sense mode at boot")
    armed.enable()
    armed.wait_for(lambda: armed.fcs_mode == 1, 20.0, "ENABLED")
    armed.pump(6.0)
    assert armed.torque_frames, "no torque frames while ENABLED - nothing was armed to betray"
    obc_at_stop = armed.obc_count

    subprocess.run(["docker", "pause", world_container], check=True)
    try:
        # The SUB socket's queue drains after the freeze: the last couple of
        # frames already in flight are processed, and only then does silence
        # begin. Grade the silence from the SETTLED watermark - the watchdog
        # counts its beats from the LAST frame, and so does this bench.
        deadline = time.monotonic() + 15.0
        prev = armed.age_max
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            armed.pump(2.0)
            if armed.age_max == prev:
                if time.monotonic() - stable_since >= 4.0:
                    break
            else:
                prev = armed.age_max
                stable_since = time.monotonic()
        else:
            raise AssertionError(
                f"watermark never settled after the freeze (still {armed.age_max})"
            )
        watermark_at_stop = armed.age_max
        ages_at_stop = armed.ages  # event telemetry froze its age mid-session;
        # what silence must freeze is EVERY age, whatever value it settled on.
        # Two scheduler beats (7.8 s each) plus margin: the sentence is
        # spoken in housekeeping beats, and one late wake is jitter.
        armed.wait_for(lambda: armed.fcs_mode == 2, 40.0, "stall trip ENABLED->SAFE")
        armed.pump(2.0)
        assert armed.age_max == watermark_at_stop, (
            f"watermark moved during silence ({watermark_at_stop} -> {armed.age_max})"
        )
        assert armed.obc_count > obc_at_stop, (
            "OBC_HK stopped - the craft's heartbeat must survive its world"
        )
        assert armed.ages == ages_at_stop, (
            f"ages {ages_at_stop} -> {armed.ages} moved against a frozen watermark"
        )
        inert.pump(4.0)
        assert inert.fcs_mode == 0, (
            "a DISABLED law tripped - the trip belongs to the armed law only"
        )
    finally:
        subprocess.run(["docker", "unpause", world_container], check=True)

    # The trip is latched: the resume proves the frames, not amnesia.
    armed.pump(4.0)
    assert armed.fcs_mode == 2, "trip un-latched by itself - SAFE is a latch, not a blip"
    armed.enable()
    armed.wait_for(lambda: armed.fcs_mode == 1, 30.0, "ground ENABLE recovery on fresh knowledge")
    before = len(armed.torque_frames)
    # A generous WAIT, not a fixed window: a just-thawed world container takes
    # its own time back to frame cadence (the tick it was paused mid-way, the
    # relay re-fill), and the law only owes "torque flows again" - grading it
    # on a stop-watch turned thaw latency into a fake verdict once (1 flight
    # in 3 read this line as failure while the craft was fine).
    armed.wait_for(
        lambda: len(armed.torque_frames) > before, 30.0, "torque resume on fresh knowledge"
    )


def main() -> int:
    """Render expectations (--expect) or fly one leg of the fit report."""
    ap = argparse.ArgumentParser(description="fit-report acceptance client")
    ap.add_argument("--scenario", required=True)
    ap.add_argument(
        "--leg",
        choices=("honest", "unfitted", "freeze"),
        help="the leg to fly; required unless --expect",
    )
    ap.add_argument(
        "--expect",
        action="store_true",
        help="print each vehicle's declared (presence, row) masks as hex and exit",
    )
    ap.add_argument("--digest", type=lambda s: int(s, 16), help="registry digest, hex")
    ap.add_argument(
        "--mask",
        action="append",
        metavar="VEHICLE:HEX",
        help="expected presence mask per vehicle (repeat once per vehicle)",
    )
    ap.add_argument(
        "--row-mask",
        type=lambda s: int(s, 16),
        default=0,
        help="unfitted leg: the row mask that must NOT move",
    )
    ap.add_argument(
        "--victim", default="deputy", help="unfitted: the stripped vehicle / freeze: the armed one"
    )
    ap.add_argument(
        "--witness", default="chief", help="the vehicle that must not change / stay inert"
    )
    ap.add_argument("--world", default="orrery-world")
    args = ap.parse_args()

    if args.expect:
        for name, (presence, row) in declared_masks(args.scenario).items():
            print(f"{name} {presence:x} {row:x}")
        return 0
    if args.leg is None or args.digest is None or not args.mask:
        ap.error("--leg, --digest and --mask are all required to fly a leg")
    masks = {name: int(text, 16) for name, text in (m.split(":", 1) for m in args.mask)}
    vehicles = {
        v.name: Hk(v.name, v.ports.beacon, v.ports.uplink) for v in scenario_vehicles(args.scenario)
    }
    unknown = sorted(set(masks) - set(vehicles))
    if unknown:
        raise SystemExit(f"unknown vehicles in --mask: {unknown}")
    try:
        if args.leg == "honest":
            check_honest(list(vehicles.values()), args.digest, masks)
            print(
                "FIT REPORT honest: matched, digests equal, presence as declared, "
                "sources fresh, report silent as a healthy one"
            )
        elif args.leg == "unfitted":
            check_unfitted(vehicles, masks, args.row_mask, args.victim, args.witness)
            print(
                f"FIT REPORT unfitted: {args.victim}'s magnetometer UNFITTED on the byte, the row "
                "mask unmoved, the norm still zero - the screen sees what the rows cannot"
            )
        else:
            check_freeze(vehicles[args.victim], vehicles[args.witness], args.world)
            print(
                "FIT REPORT freeze: watchdog witnessed on its own wake; latch held, inert stayed, "
                "recovery on fresh knowledge"
            )
    finally:
        for hk in vehicles.values():
            hk.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
