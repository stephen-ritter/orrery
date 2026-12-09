"""The two chapters that need more than a session: the loop and the ladder.

Kept apart from sim/mission.py because each one waits on the WORLD rather than on
the ground: the attitude chapter waits for a sensor frame number, the scheduled
chapter waits for sim seconds to pass. Both grade physical consequences - what the
torque rows say, what the craft said - never the fact that a command was accepted.
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from sim.ats_compose import AtsSequence, build_command
from sim.cf_put import is_good
from sim.cf_put import put as cf_put
from sim.command_count import FCS_ENABLE_FC
from sim.ground_probe import build_cmd

if TYPE_CHECKING:
    from sim.mission import Mission

# FCS_DEFAULT_KP in fcs_app.c: the gain the loop is born with.
DEFAULT_KP = (60.0, 50.0, 45.0)
# The gain this mission commands from the ground, and the DIFFERENT gain its ladder
# carries. They must not match: a scheduled entry that never fired would otherwise be
# indistinguishable from the ground command that ran earlier, and "+21 +22 +23" in the
# craft's mouth is only evidence because no ground command ever said those numbers.
GROUNDED_KP = (11.0, 12.0, 13.0)
SCHEDULED_KP = (21.0, 22.0, 23.0)
ATS_IMAGE = "/cf/sc_mission.ats"
ATS_NAME = "SC.ATS_TBL1"


def implied_kp(m: Mission, frames: list[int]) -> list[tuple[int, tuple[float, ...]]]:
    """Per frame, the gain the loop was actually running: torque / (-omega).

    The claim is exact, not approximate: fcs applies -Kp * omega of the sensor frame
    with the SAME frame number, so a frame carries its own verdict on which gain was
    in force. Frames whose rate is too small to divide by are skipped, never guessed -
    and a closed loop drives the rate toward zero, so late in a flight this witness
    thins out. That is why the ladder's verdict does not rest on it.
    """
    out = []
    for f in frames:
        t, w = m.log.torque_by_frame[f], m.log.sensor_omega[f]
        if any(abs(x) < 1e-9 for x in w):
            continue
        out.append((f, tuple(t[i] / -w[i] for i in range(3))))
    return out


def measured(m: Mission) -> list[tuple[int, tuple[float, ...]]]:
    """The frames where both a rate row and a torque row exist."""
    return implied_kp(m, sorted(set(m.log.torque_by_frame) & set(m.log.sensor_omega)))


def fits(got: tuple[float, ...], want: tuple[float, ...], tol: float = 0.02) -> bool:
    """Does a measured gain triple agree with the one that was commanded?"""
    return all(abs(g - w) <= tol * max(abs(w), 1e-9) for g, w in zip(got, want, strict=True))


def say_kp(v: tuple[float, ...]) -> str:
    """One readable triple for the report's evidence column."""
    return "/".join(f"{x:.1f}" for x in v)


def f_attitude(m: Mission) -> None:
    """The loop: who is in charge, what gain it runs, and when a change lands.

    Three claims, all read off frames rather than off an acknowledgement:

    * the world publishes NO torque rows until the flight software is given
      authority - before that the sim's own rate model is what moves;
    * the rows that then arrive obey torque = -Kp * omega with the SHIPPED gain;
    * a gain carrying a frame stamp in its future enters force on that frame, not on
      its arrival, which is the ordering law that keeps a rate change from landing
      mid-frame and kicking the vehicle.

    The first leg is why this chapter runs BEFORE anything else that commands the
    controller. Measured on a craft an earlier chapter had already enabled, 13 torque
    rows arrive "before we sent anything"; measured first, it is 0 at boot and 16 after
    the enabling command. The same words mean opposite things depending on what ran
    earlier, so the order is part of the claim, not a detail of it.
    """
    torque_id = m.pkts["BSK_LINK_TORQUE_COMMAND_TLM"].msgid
    before_rows = 0
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:  # no FCS command sent by us yet
        pkt = m.ground.recv_packet(deadline)
        if pkt is None:
            continue
        mid = int.from_bytes(pkt[:2], "big")
        m.log.feed(mid, pkt)
        if mid == torque_id:
            before_rows += 1

    m.send(build_cmd(m.pkts["FCS_CMD"].msgid, FCS_ENABLE_FC))
    m.watch_telemetry(8)
    after_rows = len(m.log.torque_by_frame)
    m.ask_hk()
    m.watch_telemetry(4)
    born = [g for _f, g in measured(m) if fits(g, DEFAULT_KP)]

    # A gain with a frame stamp in its future: the stamp, not the arrival, is when it
    # enters force - so the frames in between must still be running the OLD gain.
    apply_at = m.log.max_frame + 8
    m.send(
        build_command(
            "FCS_SET_GAIN",
            {
                "Kp_0": GROUNDED_KP[0],
                "Kp_1": GROUNDED_KP[1],
                "Kp_2": GROUNDED_KP[2],
                "ApplyFrame": apply_at,
            },
        )
    )
    m.watch_telemetry(18)
    rows = measured(m)
    earlier = [g for f, g in rows if f < apply_at]
    later = [g for f, g in rows if f >= apply_at]
    held = bool(earlier) and all(fits(g, DEFAULT_KP) for g in earlier)
    moved = [g for g in later if fits(g, GROUNDED_KP)]
    words = [t for _n, _e, t in m.log.evs_events if "staged gain in force" in t]

    ok = (
        before_rows == 0
        and after_rows > 0
        and bool(born)
        and held
        and len(moved) >= 2
        and bool(words)
    )
    m.record(
        "attitude control",
        ok,
        f"torque rows {before_rows} before authority, {after_rows} after enabling; loop ran "
        f"Kp {say_kp(DEFAULT_KP)} ({len(born)} frames agree); stamped Kp {say_kp(GROUNDED_KP)} "
        f"from frame {apply_at}: {len(earlier)} frames held the default before it, {len(moved)} "
        f"run the new gain after; craft: {words[-1] if words else 'silent'}",
        ""
        if ok
        else f"rows={before_rows}->{after_rows} born_default={len(born)} held_old={held} "
        f"({len(earlier)} frames) new={len(moved)} ({len(later)} frames at/after "
        f"apply_at={apply_at}) said={bool(words)}; newest measurement frame "
        f"{rows[-1][0] if rows else '-'} ran {say_kp(rows[-1][1]) if rows else 'nothing'} "
        f"(max sensor frame {m.log.max_frame})",
    )


def f_scheduled_actions(m: Mission) -> None:
    """The ladder: a table the ground composed, PUT over the air, fired unattended.

    This is the project's central mechanism, so the verdict is physical rather than
    procedural: the image must land and pass the craft's own validator, the four rungs
    must each be spoken for by the craft, and then - with the ground silent except for
    one housekeeping poll - two independent witnesses must appear:

    * the command counter moves by MORE than that single poll explains, so stored
      entries executed on the craft's own initiative;
    * the craft narrates a gain the ground never asked for ("staged gain in force from
      frame N: Kp=+21 +22 +23").

    A torque/omega check used to carry this verdict, and it failed on a ladder that had
    in fact fired: a closed loop drives the rate to zero, so late in a flight there is
    nothing left to divide by. The frame agreement is still reported when measurable,
    and required never.
    """
    from sim.scheduled_flight import sc_start_ats, tbl_activate, tbl_load, tbl_validate

    met_rows = re.findall(r"Set MET -- secs = (\d+)", m.console())
    if not met_rows:
        m.record(
            "scheduled actions",
            False,
            "the craft never said what time it thinks it is",
            "the ladder's tags are absolute seconds: with no clock reading, nothing here can"
            " be scheduled",
        )
        return
    met_now = int(met_rows[-1])
    frame_now = m.log.max_frame
    # The world's frame and the craft's MET run at the same rate from different
    # origins, so a tag's lead in seconds is the same lead in frames.
    seq = AtsSequence()
    seq.add_command(met_now + 15.0, "FCS_CMD.NoopCmd")
    seq.add_command(
        met_now + 30.0,
        "FCS_SET_GAIN",
        {
            "Kp_0": SCHEDULED_KP[0],
            "Kp_1": SCHEDULED_KP[1],
            "Kp_2": SCHEDULED_KP[2],
            "ApplyFrame": frame_now + 45,
        },
    )
    image = seq.image()
    stage = m.out / "sc_mission.ats"
    stage.write_bytes(image)

    try:
        verdict = cf_put(stage, ATS_IMAGE)
    except Exception as exc:
        m.record(
            "scheduled actions",
            False,
            f"the image never crossed: {type(exc).__name__}: {exc}",
            "the ladder rides up as one table image over CFDP; if it cannot land, the ladder"
            " has no path",
        )
        return
    landed = m.hash_in_craft(ATS_IMAGE)
    # the craft's own receipt for the upload: condition, file status and delivery code
    # together, because the engine's Law 4 is the combination and not any one field
    uploaded = is_good(verdict)
    receipt = "/".join(
        str(verdict.get(k)) for k in ("condition_code", "file_status", "delivery_code")
    )

    tbl_cmd = m.pkts["CFE_TBL_CMD"]
    rung_words = []
    for rung, packet, needle in (
        ("load", tbl_load(tbl_cmd, ATS_IMAGE), "Successful load into working buffer"),
        ("validate", tbl_validate(tbl_cmd, ATS_NAME), "Verify ATS Table: command count"),
        ("activate", tbl_activate(tbl_cmd, ATS_NAME), "Successfully Updated"),
        ("start", sc_start_ats(m.pkts["SC_CMD"]), "Execution Started"),
    ):
        m.send(packet)
        found, took = m.wait_event(35.0, needle)
        rung_words.append(f"{rung}:{'ok' if found else 'SILENT'}@{int(took)}s")
        if not found:
            break

    moved_by, gain_rows, ladder_words = 0, [], []
    if rung_words[-1].startswith("start:ok"):
        m.ask_hk()  # read the counter, then leave the ground silent
        m.watch_telemetry(5)
        counted = m.fcs_count()
        m.watch_telemetry(55.0)
        m.ask_hk()  # the ONLY command sent in the silent window
        m.watch_telemetry(6)
        moved_by = (m.fcs_count() or 0) - (counted or 0)
        gain_rows = [g for _f, g in measured(m) if fits(g, SCHEDULED_KP)]
        ladder_words = [
            t for _n, _e, t in m.log.evs_events if "staged gain in force" in t and "+21" in t
        ]

    ok = (
        bool(landed)
        and uploaded
        and len(rung_words) == 4
        and all("ok" in w for w in rung_words)
        and moved_by >= 2
        and bool(ladder_words)
    )
    m.record(
        "scheduled actions",
        ok,
        f"{len(image)} B image PUT to {ATS_IMAGE} (sha {landed[:12] or 'unreadable'}, "
        f"receipt {receipt}), rungs "
        f"{' '.join(rung_words)}; ground silent except one poll: counter moved {moved_by}, "
        f"craft said {ladder_words[-1] if ladder_words else 'nothing about the scheduled gain'}"
        f"; {len(gain_rows)} frames also ran the ladder's gain {say_kp(SCHEDULED_KP)}",
        ""
        if ok
        else f"landed={bool(landed)} uploaded={uploaded} rungs={rung_words} "
        f"counter_moved={moved_by} narrated={bool(ladder_words)}",
    )
    stage.unlink(missing_ok=True)


CHAPTERS = {
    "attitude control": f_attitude,
    "scheduled actions": f_scheduled_actions,
}
