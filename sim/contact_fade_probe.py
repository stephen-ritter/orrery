"""The margin's teeth: the horizon says yes for a whole pass; the wire never opens.

GROUND-LINK(c) step (3), the predicate's first live firing. The scenario is
contact_door's sky with one word changed - the tie's floor, 200 dB, past
anything the pass measures (~51 dB at zenith). So the world rows a whole
pass of visible=1, BELOW MARGIN, and a door that decides on the why-dark -
as both doors now do - must stay shut for all of it. Three claims, in order
of how much they cost to fake:

    the source tells the truth    lit rows ride the source every tick,
                                  measured, margin negative, dark code 2
    the door obeys the margin     zero rows cross, and an HK pull INSIDE
                                  contact is refused - by margin, not by
                                  horizon, which is the whole step
    the bypass still outranks     the debug door opens the wire mid-pass
                                  and the rows it carries keep speaking
                                  visible=1 / BELOW MARGIN honestly

A plant-liveness fuse rides every pump: this bench was written the week a
dead world flew eleven scripted legs elsewhere, so it refuses to be that
bench. No row advancing the source for two fuse seconds is an ABORT, loud,
not a silent wait.
"""

from __future__ import annotations

import argparse
import time

from sim.contact_door_probe import Doors, Watch, link_gate

# The horizon's own instants (the fade twin keeps contact_door's geometry);
# the bypass legs live INSIDE the pass so the margin is what shuts the wire.
AOS_S, LOS_S, ENGAGE_S, RELEASE_S = 19.8, 67.0, 40.0, 50.0
WINDOW_GRACE_S = 3.0  # the debug window's honest overhang: the door re-reads
# its bypass flag at ~1 Hz, so a row judged while the flag still said bypass
# can carry a sim stamp a beat past RELEASE_S; nothing LEGITIMATE crosses
# 3 s of sim time late, and a row that does is exactly the leak this bench
# exists to catch.

FUSE_S = 60.0  # plant liveness: no source progress this long aborts, loudly


def main() -> int:
    """Fly the fade legs; the verdict line is the bench's own last word."""
    ap = argparse.ArgumentParser(prog="contact_fade_probe", description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0)
    ap.add_argument("--vehicle", default="chief")
    args = ap.parse_args()

    fails: list[str] = []

    def require(cond: bool, verdict: str) -> None:
        print(("ok   " if cond else "FAIL: ") + verdict)
        if not cond:
            fails.append(verdict)

    doors = Doors(args.instance)
    doors.source_rows = []  # the wire grades nothing here; the source says all
    w = Watch()

    def pump(until_s: float) -> None:
        """Advance to sim time, with the liveness fuse the corpse run earned."""
        last, deadline = doors.source_latest, time.monotonic() + FUSE_S
        while doors.source_latest < until_s:
            doors.poll(w)
            if doors.source_latest > last:
                last, deadline = doors.source_latest, time.monotonic() + FUSE_S
            elif time.monotonic() > deadline:
                print(
                    f"ABORT: plant liveness - the source has not advanced for "
                    f"{FUSE_S:.0f} s (stuck at sim t={last:.1f} s). A dead world "
                    "must never be flown around."
                )
                raise SystemExit(2)
            time.sleep(0.01)

    def silent(seconds: float) -> bool:
        doors.poll(w)
        mark, horizon = w.beacon_count, time.monotonic() + seconds
        while time.monotonic() < horizon:
            doors.poll(w)
            if w.beacon_count > mark:
                msgid, sim_t = w.last_packet or (0, None)
                spoke = f"sim t={sim_t:.1f} s" if sim_t is not None else "not a row"
                print(f"  wire spoke despite the margin: msgid 0x{msgid:04X} ({spoke})")
                return False
            time.sleep(0.02)
        return True

    # LEG 1 - the ordinary dark before AOS: below horizon, code 1, refused.
    doors.send_hk_pull("dark, pre-AOS")
    pump(AOS_S + 2)
    require(not w.beacon_rows, "dark before AOS: the wire carries nothing")
    require(
        w.hk_rows == 0,
        "uplink in the dark: SEND_HK went unanswered, and the door holds the "
        "housekeeping stream silent too",
    )

    # LEG 2 - THE TEETH. The horizon opened; the margin did not.
    pump(ENGAGE_S)
    lit = [r for r in doors.source_rows or [] if r[1] == 1]
    require(bool(lit), "the horizon says YES: lit rows ride the source")
    require(bool(lit) and all(r[4] == 2 for r in lit), "every lit row is BELOW MARGIN (code 2)")
    require(bool(lit) and all(r[3] < 0.0 for r in lit), "the margin is genuinely negative")
    require(
        bool(lit) and all(r[2] > 0.0 for r in lit),
        "and the link still MEASURES: 0 is not the story",
    )
    require(not w.beacon_rows, "the door says NO: visible=1 crossed nothing (the margin decides)")
    at = w.hk_rows
    doors.send_hk_pull("in contact, refused by margin")
    pump(ENGAGE_S + 3)
    require(
        w.hk_rows == at,
        "an HK pull INSIDE contact is refused - by margin, not horizon: "
        "no row came, and none could (the door holds the stream down)",
    )

    # LEG 3 - the bypass outranks even a verdict this sure: force-link
    # mid-pass, and the rows it lets through keep telling the whole truth.
    rows_before = len(w.beacon_rows)
    link_gate(args.vehicle, "force-link", "check_fade engage leg")
    resume_by = time.monotonic() + 8.0
    while time.monotonic() < resume_by and len(w.beacon_rows) == rows_before:
        doors.poll(w)
        time.sleep(0.02)
    fresh = w.beacon_rows[rows_before:]
    require(bool(fresh), "force-link ENGAGED: the debug door opens what the margin shut")
    require(
        bool(fresh) and all(r[1] == 1 for r in fresh), "forced rows read visible=1 (truth intact)"
    )
    require(bool(fresh) and all(r[4] == 2 for r in fresh), "forced rows still speak BELOW MARGIN")
    require(
        any(f == 1 and s == 2 and v == 1 for f, s, v in w.gate_packets),
        f"gateway packet signs FORCE=1 source=file visible=1 ({w.gate_packets[-2:]})",
    )

    # LEG 4 - release: the margin takes the wire back mid-contact. The door
    # re-reads its flag at ~1 Hz, so grade the RE-CUT after one poll cycle.
    link_gate(args.vehicle, "enforce", "check_fade release leg")
    pump(RELEASE_S + 3)
    require(silent(8.0), "force-link RELEASED: the margin re-cut the wire mid-pass")

    # LEG 5 - after the real LOS: the why-dark is the horizon again, and the
    # wire has still carried nothing the world was not asked to deliver.
    # The law is about CROSSING - what the door judged while its flag said
    # bypass - not about arrival: a row the bypass let through can still be
    # in the kernel's hands when the release lands, and a host running the
    # whole ladder back to back drains that row late (the 2026-12-01 sweep
    # caught exactly this: verdict red on rows 1 vs 2, console innocent).
    # So grade the rows by their own sim stamps - everything on the wire
    # must carry a stamp from the debug window widened by one door poll
    # cycle (the flag re-reads at ~1 Hz) - never by a snapshot count an
    # honest, late-draining row can outlive.
    pump(LOS_S + 6)
    late = [r for r in doors.source_rows or [] if r[0] >= LOS_S + 4]
    require(
        bool(late) and all(r[1] == 0 and r[4] == 1 for r in late), "past LOS: BELOW HORIZON again"
    )
    crossed_late = [r for r in w.beacon_rows if r[0] > RELEASE_S + WINDOW_GRACE_S]
    require(
        not crossed_late,
        "never wired on its own: nothing crossed outside the debug window",
    )

    n_lit = sum(1 for r in doors.source_rows or [] if r[1] == 1)
    print(
        f"  source rows: {len(doors.source_rows or [])} ({n_lit} lit), "
        f"beacon rows: {len(w.beacon_rows)}"
    )
    if fails:
        print(f"FADE VERDICT: FAIL ({len(fails)})")
        return 1
    print(
        "FADE VERDICT: PASS - the horizon said yes, the margin said no, the wire obeyed the margin"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
