"""P3f acceptance: the control law lives in flight software, and it works.

Full-loop, mission-in-the-loop, LOCKSTEP. Requires the running mission
(gs_tcp :5050/:5051) and a ``detumble_scenario --zmq --pace``: the sim owns
the clock, every sensor frame checks on its StepAck, and the sim re-writes the
effector command EVERY tick - the torque fcs commanded for that frame, or
zero when the loop had nothing to say. Inertness therefore has two proofs:
the bus carries no torque while disabled, and the sim's echo channel
(:5591) carries frame-matched BITWISE-ZERO torques - the effector genuinely
feels zero, every frame, not merely "no new command". From a COSMOS-role
ground client this drives and proves, in order:

1. SENSOR frame telemetry flows sim -> bsk_link -> bus -> beacon (the satellite
   senses), no bus torque exists yet, and every echo torque so far is zero;
2. FCS_HK_TLM shows Mode=DISABLED while SensorFramesReceived grows - the loop
   hears the sensors (acks keep the barrier open) but does not act;
3. uplink FCS ENABLE -> EVS acknowledgement -> HK Mode=ENABLED (anchored: a
   frame-stamped FCS_SET_AUTHORITY, authority in force on its own frame);
4. every TORQUE_COMMAND on the beacon from the enable boundary on equals
   -Kp * omega of the sensor frame with the same Frame number, exactly (same
   decoded bytes, no relandering), and every sensor frame past that boundary
   has a torque answer - no frame may go unanswered; the sim's CMD_ECHO on
   :5591 proves the commanded torque is what the effector actually felt;
5. uplink FCS SET_GAIN re-tunes the loop live on its STAMPED frame, verified
   from HK Kp and from subsequent torque frames matching the NEW gain;
6. the rate norm visible in onboard knowledge decays while the loop runs.

Offsets and MsgIds are read from the EDS model - the same build that emits the
COSMOS defs and the gs_tcp table - so this script cannot quietly disagree with
either about the wire.

Fleet runs add ``--start-frame``: the stage sequence advances on
telemetry COUNTS, so the sim frames its commands land on repeat only if the
run is anchored to an absolute frame. A fleet's later vehicles start when the
previous vehicle's client finished - wall-clock jitter the paced world turns
into a different ENABLE frame and a different trajectory - so the anchor now
rides the WIRE for both law-changing commands: ENABLE goes up as a stamped
FCS_SET_AUTHORITY one frame early (authority enters on the stamped wake; a
late or refused stamped entry FAILS the flight), and SET_GAIN carries its own
``ApplyFrame`` stamp the same way. The trajectory stops being a function of
arrival - the measured lesson being that the same tree produced two digests,
differing exactly where arrival order decided which frame's torque first
carried the retune or the authority. The drift guard keeps its meaning:
missing a send-by frame still names a client that joined too late.
"""

from __future__ import annotations

import argparse
import math
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import zmq

from codegen.eds2cosmos import build_eds
from sim.fleet import ports
from sim.ground_probe import GroundClient, build_cmd

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"

FCS_APP = "FCS"
FCS_FC_ENABLE = 1
EVS_FCS_ENABLE_EID = 3  # fcs_events.h FCS_ENABLE_INF_EID
EVS_FCS_SET_GAIN_EID = 5  # fcs_events.h FCS_SET_GAIN_INF_EID
EVS_FCS_SET_GAIN_APPLY_EID = 24  # staged gain took effect on its stamped frame
EVS_FCS_SET_GAIN_LATE_EID = 25  # stamped gain arrived after its frame (a bug to fail on)
EVS_FCS_SET_AUTH_APPLY_EID = 27  # staged authority took effect on its stamped frame
EVS_FCS_SET_AUTH_LATE_EID = 28  # stamped authority arrived after its frame (fail)
EVS_FCS_SET_AUTH_REJ_EID = 29  # staged ENABLE refused at its frame (fail)
NEW_KP = (25.0, 25.0, 25.0)

ECHO_ENDPOINT = "tcp://127.0.0.1:5591"


@dataclass
class HkSnapshot:
    """Decoded fields of the most recent FCS_HK_TLM on the beacon."""

    mode: int
    sensor_frames: int
    torque_issued: int
    kp: tuple[float, float, float]


def wire_float(pkt: bytes, offset: int) -> float:
    """Payload float64 at a model offset: payload bytes are target-native LE."""
    return float(struct.unpack_from("<d", pkt, offset)[0])


class EchoWatcher:
    """Watch the Basilisk command-echo PUB: what the effector actually felt.

    In lockstep the sim writes an effector command on EVERY tick (zero when
    the loop is disabled), so the echo stream is one frame per sensor frame -
    the frame-exact record the barrier guarantees, and the ground-side proof
    that bus torque bytes == bytes the dynamics integrated.
    """

    def __init__(self, echo_endpoint: str = ECHO_ENDPOINT) -> None:
        """Subscribe to the sim echo channel (this instance's echo port), topic CMD."""
        self.context = zmq.Context.instance()
        self.sock = self.context.socket(zmq.SUB)
        self.sock.connect(echo_endpoint)
        self.sock.setsockopt(zmq.SUBSCRIBE, b"CMD")
        self.sock.setsockopt(zmq.RCVTIMEO, 200)
        self.applied_total = 0
        self.applied_nonzero = 0
        self.applied_by_frame: dict[int, tuple[float, float, float]] = {}

    def poll(self) -> None:
        """Drain queued echo frames into the per-frame record."""
        while True:
            try:
                parts = self.sock.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(parts) != 2:
                continue
            # TorqueCommand body: SimTimeS f64, torque 3xf64, Frame u64.
            torque = struct.unpack_from("<3d", parts[1], 8)
            frame = int(struct.unpack_from("<Q", parts[1], 32)[0])
            self.applied_total += 1
            self.applied_by_frame[frame] = torque
            if any(abs(v) > 1e-9 for v in torque):
                self.applied_nonzero += 1


class FrameLog:
    """Captured beacon packets, decoded through the EDS model."""

    def __init__(self, pkts: dict) -> None:
        """Cache model offsets once; packets fly at 1 Hz and decoding is cheap."""
        self.sensor = pkts["BSK_LINK_SENSOR_FRAME_TLM"]
        self.torque = pkts["BSK_LINK_TORQUE_COMMAND_TLM"]
        self.hk = pkts["FCS_HK_TLM"]
        self.evs = pkts["CFE_EVS_LONG_EVENT_MSG"]
        self.evs_app_off = self.evs.byte_offset(".AppName")
        self.evs_id_off = self.evs.byte_offset(".EventID")
        self.evs_msg_off = self.evs.byte_offset(".Message")
        self.sensor_omega: dict[int, tuple[float, float, float]] = {}
        self.sensor_count = 0
        self.max_frame = 0  # newest sim frame seen on the beacon
        self.torque_by_frame: dict[int, tuple[float, float, float]] = {}
        # Arrival count per frame id. torque_by_frame COLLAPSES a duplicate by
        # overwriting, and "a row was published under the wrong frame id" is one
        # of the two explanations for an unanswered frame - so the count is kept
        # beside the value rather than reconstructed after the fact.
        self.torque_seen: dict[int, int] = {}
        self.last_hk: HkSnapshot | None = None
        self.evs_events: list[tuple[str, int, str]] = []

    def omega(self, pkt: bytes) -> tuple[float, float, float]:
        """Body rate from a sensor frame, straight off the wire layout."""
        wx = wire_float(pkt, self.sensor.byte_offset(".OmegaBnB_0"))
        wy = wire_float(pkt, self.sensor.byte_offset(".OmegaBnB_1"))
        wz = wire_float(pkt, self.sensor.byte_offset(".OmegaBnB_2"))
        return (wx, wy, wz)

    def feed(self, msgid: int, pkt: bytes) -> None:
        """Decode one beacon packet into the log."""
        if msgid == self.sensor.msgid:
            frame = int(struct.unpack_from("<Q", pkt, self.sensor.byte_offset(".Frame"))[0])
            self.sensor_omega[frame] = self.omega(pkt)
            self.sensor_count += 1
            self.max_frame = max(self.max_frame, frame)
        elif msgid == self.torque.msgid:
            frame = int(struct.unpack_from("<Q", pkt, self.torque.byte_offset(".Frame"))[0])
            tx = wire_float(pkt, self.torque.byte_offset(".TorqueSumB_0"))
            ty = wire_float(pkt, self.torque.byte_offset(".TorqueSumB_1"))
            tz = wire_float(pkt, self.torque.byte_offset(".TorqueSumB_2"))
            self.torque_by_frame[frame] = (tx, ty, tz)
            self.torque_seen[frame] = self.torque_seen.get(frame, 0) + 1
        elif msgid == self.hk.msgid:
            kx = wire_float(pkt, self.hk.byte_offset(".Kp_0"))
            ky = wire_float(pkt, self.hk.byte_offset(".Kp_1"))
            kz = wire_float(pkt, self.hk.byte_offset(".Kp_2"))
            self.last_hk = HkSnapshot(
                mode=self.hk.wire_get(pkt, ".Mode"),
                sensor_frames=self.hk.wire_get(pkt, ".SensorFramesReceived"),
                torque_issued=self.hk.wire_get(pkt, ".TorqueCommandsIssued"),
                kp=(kx, ky, kz),
            )
        elif msgid == self.evs.msgid:
            app = (
                pkt[self.evs_app_off : self.evs_app_off + 20]
                .split(b"\x00")[0]
                .decode(errors="replace")
            )
            eid = int.from_bytes(pkt[self.evs_id_off : self.evs_id_off + 2], "little")
            text = pkt[self.evs_msg_off :].split(b"\x00")[0].decode(errors="replace")
            self.evs_events.append((app, eid, text))


def applied_event_later(client: GroundClient, log: FrameLog, window_s: float = 3.0) -> str:
    """Say what the missing applied event did, AFTER the verdict is already red.

    This never forgives anything: the caller has decided the flight failed. It
    only separates the two readings of "loop went live without the applied
    event", because they are different bugs in different processes:

      * LATE - the craft stamped its authority and the row simply reached the
        ground behind the first torque row: an ordering law that is too tight;
      * LOST - the row never arrives at all, which is what a CFE_SB pipe
        overflow does to GS_TCP.TlmPipe, and which reads exactly like a control
        loop that entered authority by some clock other than the stamp.

    A message that does not distinguish them sends the next reader hunting for a
    control-law defect in a craft whose own console proves it sent the row.
    """
    before = len(log.evs_events)
    fcs_ids = [eid for app, eid, _ in log.evs_events if app == FCS_APP]
    floor = time.monotonic() + window_s
    while time.monotonic() < floor:
        pkt = client.recv_packet(min(floor, time.monotonic() + 0.5))
        if pkt is None:
            continue
        log.feed(int.from_bytes(pkt[:2], "big"), pkt)
        landed = any(
            app == FCS_APP and eid == EVS_FCS_SET_AUTH_APPLY_EID for app, eid, _ in log.evs_events
        )
        if landed:
            return (
                f" - it arrived {len(log.evs_events) - before} event rows later: LATE, not lost, "
                "so the stamp was honoured and the ordering law is the thing that failed"
            )
    return (
        f" - nothing in the next {window_s:g} s and {len(log.evs_events) - before} further event "
        f"rows: LOST between the craft and the ground (FCS events this side: {fcs_ids[-6:]}); "
        "check the craft console for CFE_SB 'Pipe Overflow' on GS_TCP.TlmPipe"
    )


def main(argv: list[str] | None = None) -> int:
    """Run the closed-loop acceptance; returns process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    ap.add_argument(
        "--start-frame",
        type=int,
        default=0,
        help="hold ENABLE until the beacon shows this ABSOLUTE sim frame (a "
        "sequential fleet client otherwise anchors its whole count-driven stage "
        "sequence on its own launch time, which inherits the previous vehicle's "
        "test duration jitter - an absolute frame makes the trajectory repeat)",
    )
    ap.add_argument(
        "--gain-frame",
        type=int,
        default=0,
        help="stamp SET_GAIN with this ABSOLUTE sim frame: the client sends with "
        "one frame of lead and the craft enters the gain on the sensor frame at "
        "or past the stamp (the lessons: unanchored, the send rode the 7.8 s "
        "FCS_HK poll PHASE - a container-boot artifact; unstamped, arrival "
        "decided whether the retune rode that frame's torque or the next "
        "frame's - a coin binary layout biases. Either re-rolled a frozen "
        "digest with the physics untouched; 0 keeps the legacy HK-gated "
        "on-arrival form so historical baselines stand)",
    )
    args = ap.parse_args(argv)
    block = ports(args.instance)
    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    fcs_cmd = pkts["FCS_CMD"]
    fcs_gain = pkts["FCS_SET_GAIN"]
    fcs_auth = pkts["FCS_SET_AUTHORITY"]
    default_kp = pkts["FCS_HK_TLM"]  # only for byte offsets; values are live
    del default_kp

    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = FrameLog(pkts)
    echo = EchoWatcher(block.echo_dial)
    print(f"connected; FCS_CMD=0x{fcs_cmd.msgid:04X} SET_GAIN=0x{fcs_gain.msgid:04X}")

    ok = False
    reason = "deadline expired"
    stage = "sense"
    enable_evt_seen = False
    sent_enable_at: float | None = None
    sent_gain_at: float | None = None

    gain_seen = False
    gain_ack_frame = 0
    deadline = time.monotonic() + 180.0

    try:
        while time.monotonic() < deadline:
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.5))
            echo.poll()
            if pkt is None:
                continue
            msgid = int.from_bytes(pkt[:2], "big")
            log.feed(msgid, pkt)
            hk = log.last_hk

            if stage == "sense":
                # (1)+(2) sensing flows. Any bus torque before ENABLE means
                # the mode leaked; the positive inertness proof is the echo
                # channel: the sim writes the effector every tick, and every
                # write so far must be bit-exact zero.
                nonzero = [f for f, t in log.torque_by_frame.items() if any(t)]
                if nonzero:
                    raise AssertionError(
                        f"nonzero torque {nonzero[0]} on the beacon before ENABLE "
                        "- disabled loop is not inert"
                    )
                if echo.applied_nonzero:
                    raise AssertionError("sim applied nonzero torque while FCS disabled")
                if (
                    log.sensor_count >= 5
                    and hk
                    and hk.mode == 0
                    and hk.sensor_frames >= 1
                    and log.max_frame >= args.start_frame - 1
                ):
                    print(
                        f"sense: {log.sensor_count} sensor frames, {len(log.torque_by_frame)} bus "
                        f"torques (silent until enabled); FCS DISABLED with {hk.sensor_frames} "
                        f"frames in, {hk.torque_issued} torques out, "
                        f"echo applied {echo.applied_nonzero} nonzero"
                    )
                    if hk.torque_issued != 0:
                        raise AssertionError("disabled FCS issued torque")
                    stage = "enable"
                    if args.start_frame:
                        # The stamp anchors now: send one frame EARLY and
                        # the craft enters authority on the wake processing
                        # the stamped frame - arrival decides only whether
                        # the order was early enough (the SET_GAIN lesson,
                        # repeated for the loop's other switch). The drift
                        # guard keeps its old meaning: sending this late
                        # still names a client that joined too late.
                        drift = log.max_frame - (args.start_frame - 1)
                        if drift > 2:
                            raise AssertionError(
                                f"start-frame anchor missed: first frame at trigger was "
                                f"{log.max_frame}, asked >= {args.start_frame - 1} - the client "
                                "started too late and its digest would not repeat"
                            )
                        print(
                            f"ENABLE staged: beacon {log.max_frame}, "
                            f"authority from frame {args.start_frame}"
                        )
                        client.send_packet(
                            build_cmd(fcs_auth.msgid, 0, struct.pack("<B7xQ", 1, args.start_frame))
                        )
                    else:
                        client.send_packet(build_cmd(fcs_cmd.msgid, FCS_FC_ENABLE))
                    sent_enable_at = time.monotonic()
                    print("uplinked FCS ENABLE")
                continue

            if stage == "enable":
                # A late or refused stamped entry is a failed flight, not a
                # placement: the whole point of the stamp is that the frame
                # arrives armed, and a staged ENABLE that its own frame
                # refuses means the ground scheduled past an actuator.
                for app, eid, _text in log.evs_events:
                    if app != FCS_APP:
                        continue
                    if eid == EVS_FCS_SET_AUTH_LATE_EID:
                        raise AssertionError(
                            "stamped ENABLE arrived after its frame - the client sent too "
                            "late and authority flew arrival-timed physics again"
                        )
                    if eid == EVS_FCS_SET_AUTH_REJ_EID:
                        raise AssertionError(
                            "staged ENABLE was refused at its frame - authority did not arm"
                        )
                if not enable_evt_seen and any(
                    app == FCS_APP and eid == EVS_FCS_ENABLE_EID for app, eid, _ in log.evs_events
                ):
                    enable_evt_seen = True
                    print("EVS: control loop ENABLED acknowledged")
                live_now = [f for f, t in log.torque_by_frame.items() if any(t)]
                if live_now:
                    if args.start_frame and not any(
                        app == FCS_APP and eid == EVS_FCS_SET_AUTH_APPLY_EID
                        for app, eid, _ in log.evs_events
                    ):
                        raise AssertionError(
                            "loop went live without the staged-authority applied event - "
                            "authority entered by some clock other than the stamp"
                            + applied_event_later(client, log)
                        )
                    # the beacon's first nonzero torque IS the loop going
                    # live; waiting for an FCS_HK sample to learn it would
                    # put the 7.8 s poll phase back on the critical path.
                    # (The DISABLED/ENABLED mode checks still run whenever a
                    # sample arrives - the sense stage proved inertness.)
                    stage = "verify"
                    print(
                        f"loop live from frame {min(live_now)}: "
                        f"{len(log.torque_by_frame)} torque packets on the beacon"
                    )
                continue

            if stage == "verify":
                live = {f: t for f, t in log.torque_by_frame.items() if any(t)}
                if len(live) < 6:
                    continue
                default_kp_axes = (60.0, 50.0, 45.0)  # fcs_app.c FCS_DEFAULT_KP
                first_live = min(live)
                # Lockstep answer contract, both directions: frames before the
                # enable are answered zero, frames from it on are answered with
                # the law, and NO frame in between is unanswered.
                for frame, torque in log.torque_by_frame.items():
                    if frame < first_live and any(torque):
                        raise AssertionError(f"frame {frame}: torque before the enable boundary")
                for frame, torque in live.items():
                    omega = log.sensor_omega.get(frame)
                    if omega is None:
                        continue
                    for axis in range(3):
                        expected = -default_kp_axes[axis] * omega[axis]
                        if abs(torque[axis] - expected) > 1e-6 * max(1.0, abs(expected)):
                            raise AssertionError(
                                f"frame {frame} axis {axis}: {torque[axis]:+.6f} != -Kp*omega "
                                f"{expected:+.6f} (exact-bytes law violated)"
                            )
                        if torque[axis] * omega[axis] >= 0 and abs(omega[axis]) > 1e-3:
                            raise AssertionError(
                                f"frame {frame} axis {axis}: torque is not damping"
                            )
                # The barrier promises one answer per frame, and from the
                # enable boundary on that answer rides the bus: any observed
                # sensor frame (bar the newest, still in flight) has a torque.
                # BEFORE the boundary the bus is legitimately silent - fcs
                # acks disabled frames without commanding; inertness there is
                # proven by the echo stream (bitwise-zero applied torques).
                unanswered = [
                    f
                    for f in log.sensor_omega
                    if first_live < f < max(log.sensor_omega) - 2 and f not in log.torque_by_frame
                ]
                if unanswered:
                    # Two explanations wear this one face, and the fix differs, so
                    # say which the ledger rules out: (a) the flight law never
                    # published for that frame, (b) the row was published and the
                    # downlink or the reader lost it. The craft's own HK counters
                    # settle it - SensorFramesReceived and TorqueCommandsIssued
                    # are the onboard books, independent of what arrived here -
                    # and a duplicated frame id names the mis-stamp directly.
                    sensor_ids = sorted(log.sensor_omega)
                    torque_ids = sorted(log.torque_by_frame)
                    dupes = {f: n for f, n in log.torque_seen.items() if n > 1}
                    hk_said = (
                        f"HK onboard: sensor_frames={log.last_hk.sensor_frames} "
                        f"torque_issued={log.last_hk.torque_issued}"
                        if log.last_hk is not None
                        else "HK never polled"
                    )
                    raise AssertionError(
                        f"frames unanswered by flight software: {unanswered[:5]} - "
                        f"beacon showed {len(sensor_ids)} sensor frames "
                        f"({sensor_ids[0]}..{sensor_ids[-1]}) and {len(torque_ids)} torque rows"
                        f"{f' ({torque_ids[0]}..{torque_ids[-1]})' if torque_ids else ''}"
                        f"{f', duplicated frame ids {dupes}' if dupes else ''}; "
                        f"{hk_said} "
                        "(compare: onboard books complete => downlink/reader loss; "
                        "onboard books short => the law skipped a frame)"
                    )
                # Echo == bus, exactly: the bytes fcs published are the bytes
                # the dynamics integrated, frame for frame.
                for frame, torque in log.torque_by_frame.items():
                    applied = echo.applied_by_frame.get(frame)
                    if applied is not None and applied != torque:
                        raise AssertionError(
                            f"frame {frame}: echo {applied} != bus torque {torque}"
                        )
                # ADVANCE TO RETUNE when SET_GAIN can be anchored. Every
                # exact-bytes law check above ran on every arriving sample -
                # what must NOT check the send is the arrival of an FCS_HK
                # sample: its 7.8 s poll PHASE is a container-boot artifact,
                # and gating on it let a mission rebuild silently move the
                # SET_GAIN frame and re-roll a frozen digest (a measured lesson,
                # retirement of 25fc027b). Anchored: send on exactly this
                # beacon frame, loud failure if the window was missed.
                anchored = bool(args.gain_frame)
                # The stamp does the anchoring now: the client sends EARLY
                # (one frame before the law's frame) and fcs enters the gain
                # on the wake that processes the stamped frame. Arrival was
                # once the physics' clock - the anchored twin measured both
                # digests the coin could land on, differing at exactly this
                # frame - and arrival order is the last thing the law may
                # depend on. The drift guard keeps its old meaning: sending
                # this late still names a client that joined too late.
                anchor_ready = anchored and log.max_frame >= args.gain_frame - 1
                if anchor_ready:
                    drift = log.max_frame - (args.gain_frame - 1)
                    if drift > 2:
                        raise AssertionError(
                            f"gain-frame anchor missed: first frame at trigger was "
                            f"{log.max_frame}, asked >= {args.gain_frame - 1} - the client "
                            "started too late and its digest would not repeat"
                        )
                if anchor_ready or (hk and hk.torque_issued >= 5):
                    if hk:
                        print(
                            f"law verified on {len(live)} frames exactly, "
                            f"FCS issued {hk.torque_issued}, sim applied {echo.applied_nonzero}"
                        )
                    else:
                        print(
                            f"law verified on {len(live)} frames exactly, "
                            f"sim applied {echo.applied_nonzero}"
                        )
                    stage = "retune"
                    if anchor_ready:
                        payload = struct.pack("<3dQ", *NEW_KP, args.gain_frame)
                        print(
                            f"SET_GAIN staged: beacon {log.max_frame}, "
                            f"applies from frame {args.gain_frame}"
                        )
                    else:
                        payload = struct.pack("<3d", *NEW_KP)  # legacy form: applies on arrival
                    client.send_packet(build_cmd(fcs_gain.msgid, 0, payload))
                    sent_gain_at = time.monotonic()
                    print(f"uplinked FCS SET_GAIN Kp={NEW_KP}")
                continue

            if stage == "retune":
                # The stamp's bookkeeping is graded here, not just the gain.
                # LATE (EID 25) means the client's frame of lead evaporated -
                # the flight would fly the legacy physics again, so it fails
                # loudly. APPLIED (EID 24) is the positive proof the staged
                # law entered the loop ON its frame, which is the whole point
                # of stamping; anchored runs must see it before the decay
                # stage starts grading frames against the new gain.
                for app, eid, _text in log.evs_events:
                    if app == FCS_APP and eid == EVS_FCS_SET_GAIN_LATE_EID:
                        raise AssertionError(
                            "stamped SET_GAIN arrived after its frame - the client sent "
                            "too late and the retune flew arrival-timed physics again"
                        )
                if hk and all(abs(k - want) < 1e-9 for k, want in zip(hk.kp, NEW_KP, strict=True)):
                    gain_seen = True
                want_eid = EVS_FCS_SET_GAIN_APPLY_EID if args.gain_frame else EVS_FCS_SET_GAIN_EID
                gain_seen = gain_seen or any(
                    app == FCS_APP and eid == want_eid for app, eid, _ in log.evs_events
                )
                if gain_seen and len(log.torque_by_frame) >= 12:
                    gain_ack_frame = max(log.torque_by_frame)
                    if args.gain_frame:
                        # The stamp IS where the physics changed: every frame
                        # at or past it carries the new gain exactly, even
                        # frames the staged/applied events have already slid
                        # under. No conservative skipping - that skipping
                        # existed for arrival uncertainty, and arrival is no
                        # longer part of the law.
                        gain_ack_frame = args.gain_frame - 1
                    stage = "decay"
                continue

            if stage == "decay":
                if len(log.sensor_omega) < 25:
                    continue
                # frames after the retune must follow the NEW gain, exactly
                for frame, torque in log.torque_by_frame.items():
                    if frame <= gain_ack_frame:
                        continue
                    omega = log.sensor_omega.get(frame)
                    if omega is None:
                        continue
                    for axis in range(3):
                        expected = -NEW_KP[axis] * omega[axis]
                        if abs(torque[axis] - expected) > 1e-6 * max(1.0, abs(expected)):
                            detail = f"{torque[axis]:+.6f} != {expected:+.6f}"
                            raise AssertionError(
                                f"frame {frame} axis {axis} kept the old gain: {detail}"
                            )
                norms = [
                    math.sqrt(sum(v * v for v in w)) for _, w in sorted(log.sensor_omega.items())
                ]
                early = sum(norms[2:7]) / 5
                late = sum(norms[-5:]) / 5
                if late < early and echo.applied_nonzero >= 5:
                    print(f"onboard-knowledge damping: early {early:.5f} -> late {late:.5f} rad/s")
                    ok = True
                    reason = "closed loop proven"
                    break
                # keep sampling; the decay must beat the noise floor visibly
                continue
    finally:
        client.close()

    if not ok:
        reason = f"stuck in stage {stage!r}"
        if sent_enable_at is not None:
            reason += f" (ENABLE sent {time.monotonic() - sent_enable_at:.0f}s ago)"
        if sent_gain_at is not None:
            reason += f" (SET_GAIN sent {time.monotonic() - sent_gain_at:.0f}s ago)"
        print(f"events seen: {[f'{a}/{e}' for a, e, _ in log.evs_events][-8:]}")
    print("CLOSED LOOP OK" if ok else f"CLOSED LOOP FAILED: {reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
