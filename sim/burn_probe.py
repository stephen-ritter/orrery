"""Burn acceptance client: quota door, per-tick stream, both ledgers.

Requires the mission running (gs_tcp :5050/:5051) with the burn scenario in
lockstep (``forge_scenario --zmq --pace --scenario sim/scenarios/burn.toml``).
"""

from __future__ import annotations

import argparse
import struct
import time
from collections.abc import Sequence

import zmq

from codegen.eds2cosmos import build_eds
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient, build_cmd

FCS_APP = "FCS"
BURNSTOP_FC = 3
EVS_FCS_BURN_OPEN_EID = 18  # fcs_events.h FCS_BURN_INF_EID
EVS_FCS_BURN_REJ_EID = 19  # FCS_BURN_REJ_ERR_EID
EVS_FCS_BURNSTOP_EID = 21  # FCS_BURNSTOP_INF_EID
EVS_FCS_BURN_DONE_EID = 22  # FCS_BURN_DONE_INF_EID

TRUTH_F64_COUNT = 22  # BSK_LINK/TruthState: 14 orbit/attitude + 4 burn + 4 fuel rows
IMPULSE = 14  # BurnImpulseAppliedNs
TICKS_APPLIED = 15  # BurnTicksApplied
TICKS_SATURATED = 16  # BurnTicksSaturated
TRUTH_BURN_ID = 17  # BurnId
FUEL_REMAINING = 18  # FuelRemainingKg (NaN: no tank declared)
FUEL_SPENT = 19  # FuelSpentKg (NaN: no tank declared)
FUEL_STARVED = 20  # FuelTicksStarved
FUEL_THROTTLED = 21  # FuelTicksThrottled

MAX_NOZZLE_N = 5.0  # every device in sim/scenarios/burn.toml
TICK_S = 1.0  # control tick period of the simulation


class TruthWatcher:
    """The sim's truth PUB, ground-side: the applied ledger.

    Raw 176 B frames (22 LE f64) on topic TRUTH, one per lockstep tick.
    """

    def __init__(self, truth_dial: str) -> None:
        """Subscribe to the sim's truth PUB for this instance's port block."""
        context = zmq.Context.instance()
        self.sock = context.socket(zmq.SUB)
        self.sock.connect(truth_dial)
        self.sock.setsockopt(zmq.SUBSCRIBE, b"TRUTH")
        self.sock.setsockopt(zmq.RCVTIMEO, 200)
        self.latest: tuple[float, ...] | None = None
        self.frames = 0

    def poll(self) -> None:
        """Drain queued truth frames, keeping the newest decoded one."""
        while True:
            try:
                parts = self.sock.recv_multipart(zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(parts) == 2 and len(parts[1]) == TRUTH_F64_COUNT * 8:
                self.latest = struct.unpack("<22d", parts[1])
                self.frames += 1


class BurnLog:
    """Beacon-side record: HK claims, the burn-frame stream, events."""

    def __init__(self, pkts: dict) -> None:
        """Cache the EDS packet models; decode happens once per field, not per frame."""
        self.sensor = pkts["BSK_LINK_SENSOR_FRAME_TLM"]
        self.torque = pkts["BSK_LINK_TORQUE_COMMAND_TLM"]
        self.hk = pkts["FCS_HK_TLM"]
        self.burn_tlm = pkts["BSK_LINK_BURN_COMMAND_TLM"]
        self.evs = pkts["CFE_EVS_LONG_EVENT_MSG"]
        self.evs_app_off = self.evs.byte_offset(".AppName")
        self.evs_id_off = self.evs.byte_offset(".EventID")
        self.evs_msg_off = self.evs.byte_offset(".Message")
        self.sensor_frames: set[int] = set()
        self.torque_packets = 0
        self.burn_frames_on_beacon = 0
        self.last_hk: dict[str, float | int | None] | None = None
        self.events: list[tuple[str, int]] = []
        self.texts: dict[tuple[str, int], str] = {}

    def feed(self, msgid: int, pkt: bytes) -> None:
        """Decode one beacon packet into the claim-side record."""
        if msgid == self.sensor.msgid:
            self.sensor_frames.add(
                int(struct.unpack_from("<Q", pkt, self.sensor.byte_offset(".Frame"))[0])
            )
        elif msgid == self.torque.msgid:
            self.torque_packets += 1
        elif msgid == self.burn_tlm.msgid:
            self.burn_frames_on_beacon += 1
        elif msgid == self.hk.msgid:
            self.last_hk = {
                "mode": self.hk.wire_get(pkt, ".Mode"),
                "burn_state": self.hk.wire_get(pkt, ".BurnState"),
                "accepted": self.hk.wire_get(pkt, ".BurnCommandsAccepted"),
                "refused": self.hk.wire_get(pkt, ".BurnCommandsRefused"),
                "forwarded": self.hk.wire_get(pkt, ".BurnFramesForwarded"),
                "claimed": struct.unpack_from(
                    "<d", pkt, self.hk.byte_offset(".BurnImpulseClaimed")
                )[0],
                "last_force": struct.unpack_from("<d", pkt, self.hk.byte_offset(".LastBurnForceN"))[
                    0
                ],
                "last_id": self.hk.wire_get(pkt, ".LastBurnId"),
            }
        elif msgid == self.evs.msgid:
            app = (
                pkt[self.evs_app_off : self.evs_app_off + 20]
                .split(b"\x00")[0]
                .decode(errors="replace")
            )
            eid = int.from_bytes(pkt[self.evs_id_off : self.evs_id_off + 2], "little")
            self.events.append((app, eid))
            self.texts[(app, eid)] = (
                pkt[self.evs_msg_off :].split(b"\x00")[0].decode(errors="replace")
            )

    def saw(self, app: str, eid: int) -> bool:
        """True when the event has been seen at least once."""
        return (app, eid) in self.events

    def count(self, app: str, eid: int) -> int:
        """How many times this exact (app, event id) pair has fired."""
        return sum(1 for got_app, got_id in self.events if got_app == app and got_id == eid)

    def last_text(self, app: str, eid: int) -> str:
        """The most recent message text carried by this event."""
        return self.texts.get((app, eid), "")


def hk_field(log: BurnLog, key: str) -> float:
    """An HK burn field as a float, or -1 if HK has never arrived."""
    hk = log.last_hk
    if hk is None:
        return -1.0
    value = hk[key]
    if value is None:
        return -1.0
    return float(value)


class LegLedger:
    """The world's applied books, split per burn.

    BurnImpulseAppliedNs and FuelSpentKg are cumulative since boot, so each
    burn's delta needs a boundary: truth row BurnId (17), the craft ordinal of
    the last APPLIED tick, never a wall clock. An era's delta is final at the
    frame before BurnId steps, because the world applies nothing outside a
    burn.
    """

    def __init__(self, *, with_fuel: bool = True) -> None:
        """Open the books. `with_fuel` is False where the spacecraft has no tank."""
        self.with_fuel = with_fuel
        self.expected: dict[int, tuple[float, float | None]] = {}
        self.records: dict[int, dict[str, float]] = {}
        self._open: int | None = None
        self._base: tuple[float, ...] | None = None
        self._prev: tuple[float, ...] | None = None
        self._last_id: float | None = None
        # the highest ordinal whose era is booked (or gapped): the cursor that
        # decides whether a frame opens a NEW era, not the last frame seen
        self._closed_through: int = 0

    def declare(self, burn_id: int, claimed_ns: float, claimed_kg: float | None = None) -> None:
        """Attach the plan's expected impulse and fuel to a burn ordinal."""
        self.expected[int(burn_id)] = (float(claimed_ns), claimed_kg)

    def observe(self, latest: Sequence[float]) -> None:
        """Feed one decoded truth frame; close eras the frame proves ended."""
        burn_id = latest[TRUTH_BURN_ID]
        row = (
            latest[IMPULSE],
            latest[TICKS_APPLIED],
            latest[FUEL_SPENT] if self.with_fuel else 0.0,
            latest[FUEL_STARVED] + latest[FUEL_THROTTLED] if self.with_fuel else 0.0,
        )
        if self._last_id is not None and burn_id != self._last_id and self._open is not None:
            # The era ended. The frame BEFORE this one is the era's last word:
            # this frame's cumulative rows already carry the new era's first
            # tick.
            assert self._prev is not None and self._base is not None, (
                "an open era always has a previous frame to read its delta from"
            )
            self._close(self._open, self._prev, self._base)
            self._open = None
        if self._open is None and burn_id > self._closed_through:
            # A new era begins at the frame that first carries it; its cost in
            # the cumulative rows starts at the previous frame.
            self._open = int(burn_id)
            self._base = self._prev if burn_id > 1 else (0.0, 0.0, 0.0, 0.0)
        self._prev = row
        self._last_id = burn_id

    def settled(self, latest: Sequence[float], burn_id: int) -> bool:
        """True only once this burn's era has ended on the wire.

        BurnId ahead of the burn, or no open era with BurnId equal: either way
        the rows can no longer move. BurnId equal with an open era is mid-burn:
        the world's last tick may still be in flight.
        """
        burn_now = int(latest[TRUTH_BURN_ID])
        return burn_now > int(burn_id) or (self._open is None and burn_now == int(burn_id))

    def close(self, burn_id: int, latest: Sequence[float], *, force: bool = False) -> None:
        """Record a burn's final numbers, if the wire says the era ended.

        A close attempted before settled() is recorded as a gap, not a number.
        force=True is for a run's last burn: with no next era there is no
        ordinal step to prove the end, so the caller owes the settle - its own
        stage discipline must have proven the craft closed the door and given
        the world's last tick time to reach the wire.
        """
        burn_id = int(burn_id)
        if burn_id in self.records or self._prev is None:
            return
        if not (force or self.settled(latest, burn_id)):
            self.records[burn_id] = {"settled": 0.0}
            self._closed_through = max(self._closed_through, burn_id)
            return
        base = self.expected_base(burn_id)
        self._close(burn_id, self._prev, base)

    def expected_base(self, burn_id: int) -> tuple[float, ...]:
        """The cumulative reading the era began from (burn 1 starts at zero)."""
        if burn_id <= 1:
            return (0.0, 0.0, 0.0, 0.0)
        prev = self.records.get(burn_id - 1)
        if prev is None or not prev.get("settled", 0.0):
            raise AssertionError(
                f"leg {burn_id}: the previous leg was never closed - the books must be "
                "read in order, a skipped leg makes every later delta a guess"
            )
        return (
            prev["impulse_total"],
            prev["ticks_total"],
            prev["fuel_total"],
            prev["flags_total"],
        )

    def _close(self, burn_id: int, end: tuple[float, ...], base: tuple[float, ...]) -> None:
        self._closed_through = max(self._closed_through, burn_id)
        claim = self.expected.get(burn_id)
        rec = {
            "impulse": end[0] - base[0],
            "ticks": end[1] - base[1],
            "fuel": end[2] - base[2] if self.with_fuel else float("nan"),
            "flags": end[3] - base[3] if self.with_fuel else float("nan"),
            "impulse_total": end[0],
            "ticks_total": end[1],
            "fuel_total": end[2],
            "flags_total": end[3],
            "claimed_ns": claim[0] if claim else float("nan"),
            "claimed_kg": claim[1] if claim and claim[1] is not None else float("nan"),
            "settled": 1.0,
        }
        self.records[burn_id] = rec

    def report(self, name: str, burn_id: int) -> str:
        """One burn's line: what the world delivered against what the plan priced."""
        rec = self.records.get(burn_id)
        if rec is None or not rec.get("settled", 0.0):
            return f"leg {name} (burn {burn_id}): NOT BOOKED - era never closed on the wire"
        d_ns = rec["impulse"]
        d_kg = rec["fuel"]
        has_kg = d_kg == d_kg  # NaN: a spacecraft with no tank books no fuel, no rate, no flags
        head = f"world applied {d_ns:.2f} N s"
        if rec["claimed_ns"] == rec["claimed_ns"]:
            head += f" of {rec['claimed_ns']:.1f} N s"
        if has_kg and rec["claimed_kg"] == rec["claimed_kg"]:
            head += f", {rec['claimed_kg']:.4f} kg priced"
        fuel = f"{d_kg:.4f} kg spent" if has_kg else "fuel n/a (no tank)"
        if has_kg and d_ns > 0:
            fuel += f", {d_kg * 1e3 / d_ns:.1f} g/N s"
        ticks = f"{int(rec['ticks'])} ticks"
        flags = f"{int(rec['flags'])} starved+throttled" if has_kg else "flags n/a (no tank)"
        return f"leg {name} (burn {burn_id}): {head}; {fuel}, {ticks}, {flags}"


def burn_packet(
    pkts: dict, force_n: float, duration_s: float, axis: tuple[float, float, float]
) -> bytes:
    """One FCS_BURN ask: five doubles in EDS field order (Force, Duration, Axis)."""
    burn = pkts["FCS_BURN"]
    return build_cmd(burn.msgid, 0, struct.pack("<5d", force_n, duration_s, *axis))


def main(argv: list[str] | None = None) -> int:
    """Run the burn acceptance; returns the process exit code."""
    ap = argparse.ArgumentParser(description="Rung-1 burn acceptance client")
    ap.add_argument("--instance", type=int, default=0, help="fleet port block to address")
    args = ap.parse_args(argv)

    eds = build_eds(CFS, MISSION_DEFS)
    pkts = {p.name: p for p in eds.packets()}
    fcs_cmd = pkts["FCS_CMD"]

    block = ports(args.instance)
    client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
    log = BurnLog(pkts)
    truth = TruthWatcher(f"tcp://127.0.0.1:{block.truth}")
    send_hk = pkts["FCS_SEND_HK"]
    print(
        f"connected; FCS_BURN=0x{pkts['FCS_BURN'].msgid:04X} "
        f"BURNSTOP="
        f"0x{fcs_cmd.msgid:04X}/FC{BURNSTOP_FC}"
    )

    deadline = time.monotonic() + 420.0
    stage = "sense"
    forwarded_at_stop = 0
    claimed_at_stop = 0.0
    fails: list[str] = []
    last_pull = 0.0

    def pull_hk(force: bool = False) -> None:
        """Pull HK on demand: HK rides a slow scheduler tick.

        An HK published in reply to this command cannot predate any ground act
        already uplinked, so each stage gets a fresh read without a cadence
        race. Between beats: one pull per second.
        """
        nonlocal last_pull
        now = time.monotonic()
        if force or now - last_pull >= 1.0:
            client.send_packet(build_cmd(send_hk.msgid, 0))
            last_pull = now

    def uplink(data: bytes) -> None:
        """One ground act, then immediately demand the HK that proves it."""
        client.send_packet(data)
        pull_hk(force=True)

    def require(cond: bool, verdict: str) -> None:
        """Record a failure and keep flying: a half-run hides the second ledger."""
        if cond:
            print(verdict)
        else:
            fails.append(verdict)
            print(f"FAIL: {verdict}")

    try:
        while time.monotonic() < deadline and stage != "done":
            pkt = client.recv_packet(min(deadline, time.monotonic() + 0.2))
            truth.poll()
            pull_hk()
            if pkt is not None:
                log.feed(int.from_bytes(pkt[:2], "big"), pkt)
            hk_ready = log.last_hk is not None

            if stage == "sense":
                if len(log.sensor_frames) >= 3 and hk_ready:
                    mode = int(hk_field(log, "mode"))
                    state = int(hk_field(log, "burn_state"))
                    require(
                        mode == 0 and state == 0,
                        f"sense: frames flowing, loop DISABLED, burn door idle "
                        f"(mode={mode}, burn_state={state})",
                    )
                    uplink(burn_packet(pkts, -5.0, 5.0, (0.0, 1.0, 0.0)))
                    stage = "refuse-nonsense"
                    print("uplinked nonsense ask (-5 N): expecting refusal")
                continue

            if stage == "refuse-nonsense":
                # Wait for the HK that shows the refusal; the EVS event alone
                # does not prove the ledger moved.
                if log.saw(FCS_APP, EVS_FCS_BURN_REJ_EID) and hk_field(log, "refused") >= 1:
                    refused = hk_field(log, "refused")
                    require(
                        refused >= 1
                        and hk_field(log, "burn_state") == 0
                        and hk_field(log, "accepted") == 0
                        and (truth.latest is None or truth.latest[TRUTH_BURN_ID] == 0.0),
                        f"refusal proven: EVS + HK refused={int(refused)}, world untouched "
                        f"({log.last_text(FCS_APP, EVS_FCS_BURN_REJ_EID)})",
                    )
                    uplink(burn_packet(pkts, 3.0, 15.0, (0.0, 1.0, 0.0)))
                    stage = "open"
                    print("uplinked burn 1: 3 N along +Y for 15 s (while the loop stays DISABLED)")
                continue

            if stage == "open":
                if (
                    log.saw(FCS_APP, EVS_FCS_BURN_OPEN_EID)
                    and hk_field(log, "burn_state") == 1
                    and hk_field(log, "last_id") == 1
                ):
                    require(
                        hk_field(log, "accepted") == 1
                        and hk_field(log, "last_id") == 1
                        and abs(hk_field(log, "last_force") - 3.0) < 1e-12,
                        f"burn 1 open: claim {hk_field(log, 'claimed'):.1f} N s (accepted=1, id=1)",
                    )
                    uplink(burn_packet(pkts, 2.0, 5.0, (1.0, 0.0, 0.0)))
                    stage = "refuse-overlap"
                    print("uplinked an overlapping ask: expecting refusal (quotas do not queue)")
                continue

            if stage == "refuse-overlap":
                if hk_field(log, "refused") >= 2:
                    require(
                        hk_field(log, "burn_state") == 1,
                        f"overlap refused, burn 1 unharmed: refused="
                        f"{int(hk_field(log, 'refused'))} and still burning",
                    )
                    stage = "stream"
                continue

            if stage == "stream":
                claimed = hk_field(log, "claimed")
                truth_ok = (
                    truth.latest is not None
                    and truth.latest[TICKS_APPLIED] >= 2
                    and truth.latest[IMPULSE] > 0.0
                )
                if (
                    hk_field(log, "forwarded") >= 3
                    and claimed >= 2 * 3.0
                    and truth_ok
                    and log.burn_frames_on_beacon >= 1
                ):
                    require(
                        abs(truth.latest[IMPULSE] - claimed) <= 4 * 3.0 * TICK_S,
                        f"two ledgers rise together: craft claims {claimed:.1f} N s "
                        f"({int(hk_field(log, 'forwarded'))} frames, "
                        f"{log.burn_frames_on_beacon} on beacon), "
                        f"world applied {truth.latest[IMPULSE]:.1f} N s "
                        f"({int(truth.latest[TICKS_APPLIED])} ticks)",
                    )
                    uplink(build_cmd(fcs_cmd.msgid, BURNSTOP_FC))
                    stage = "stop"
                    print("uplinked BURNSTOP mid-quota")
                continue

            if stage == "stop":
                # forwarded>=3 means this HK is from burn 1's era or later, so
                # state==0 on it records the STOP, not a pre-open echo.
                if (
                    log.saw(FCS_APP, EVS_FCS_BURNSTOP_EID)
                    and hk_field(log, "burn_state") == 0
                    and hk_field(log, "forwarded") >= 3
                ):
                    forwarded_at_stop = int(hk_field(log, "forwarded"))
                    claimed_at_stop = hk_field(log, "claimed")
                    require(
                        True,
                        f"BURNSTOP honored: burn 1 stopped at {forwarded_at_stop} frames, "
                        f"{claimed_at_stop:.1f} N s claimed (10 s quota cut short)",
                    )
                    uplink(build_cmd(fcs_cmd.msgid, BURNSTOP_FC))
                    stage = "stop-idle"
                    print("uplinked BURNSTOP AGAIN with no burn: expecting refusal")
                continue

            if stage == "stop-idle":
                if log.count(FCS_APP, EVS_FCS_BURN_REJ_EID) >= 3:
                    require(
                        hk_field(log, "burn_state") == 0
                        and hk_field(log, "forwarded") == forwarded_at_stop,
                        f"stop-with-nothing refused: forwarded stayed {forwarded_at_stop}",
                    )
                    uplink(burn_packet(pkts, 2.5, 4.0, (1.0, 0.0, 0.0)))
                    stage = "clock"
                    print("uplinked burn 2: 2.5 N along +X for 4 s (closing on its own clock)")
                continue

            if stage == "clock":
                # last_id==2 places this HK in burn 2's era, so state==0 on it
                # is the close. An HK from the idle gap after burn 1's stop
                # (state 0, last_id 1) must not pass: freshness is proven by
                # content, not by arrival order.
                if (
                    log.count(FCS_APP, EVS_FCS_BURN_DONE_EID) >= 1
                    and hk_field(log, "last_id") == 2
                    and hk_field(log, "burn_state") == 0
                ):
                    require(
                        True,
                        f"burn 2 closed by clock: {log.last_text(FCS_APP, EVS_FCS_BURN_DONE_EID)}",
                    )
                    uplink(burn_packet(pkts, 8.0, 4.0, (0.0, 1.0, 0.0)))
                    stage = "saturate"
                    print("uplinked 8 N along +Y: the door allows it, the 5 N plant must not")
                continue

            if stage == "saturate":
                truth_ok = (
                    truth.latest is not None
                    and truth.latest[TRUTH_BURN_ID] == 3.0
                    and truth.latest[TICKS_APPLIED] >= 2
                )
                if (
                    truth_ok
                    and log.count(FCS_APP, EVS_FCS_BURN_DONE_EID) >= 2
                    and hk_field(log, "burn_state") == 0
                ):
                    applied = truth.latest[IMPULSE]
                    claimed_total = hk_field(log, "claimed")
                    saturated_ticks = truth.latest[TICKS_SATURATED]
                    applied_ticks = truth.latest[TICKS_APPLIED]
                    require(
                        saturated_ticks >= 3,
                        f"world says saturated: {int(saturated_ticks)} ticks over-authority "
                        f"(craft door capped nonsense, not the plant - as designed)",
                    )
                    require(
                        abs(applied - claimed_total) > 0.5 * MAX_NOZZLE_N,
                        f"the ledgers DIVERGE honestly: craft claims {claimed_total:.1f} N s, "
                        f"world applied {applied:.1f} N s over {int(applied_ticks)} ticks",
                    )
                    require(
                        log.torque_packets == 0,
                        f"the disabled law stayed silent through every burn "
                        f"({log.torque_packets} torque pkts)",
                    )
                    stage = "done"
                continue

        if stage != "done":
            fails.append(f"run ended in stage '{stage}' before the story completed")
    finally:
        client.close()

    print(
        f"burn summary: beacon burn frames={log.burn_frames_on_beacon}, "
        f"HK forwarded={int(hk_field(log, 'forwarded'))} "
        f"claimed={hk_field(log, 'claimed'):.1f} N s, "
        f"truth applied={truth.latest[IMPULSE] if truth.latest else -1:.1f} N s "
        f"saturated={int(truth.latest[TICKS_SATURATED]) if truth.latest else -1}"
    )
    if fails:
        print(f"BURN BENCH FAILED ({len(fails)}):")
        for line in fails:
            print(f"  - {line}")
        return 1
    print(
        "BURN BENCH OK: quota doors, per-tick stream, apply-once truth, honest divergence",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
