"""The electrical-contacts exhibit: three horizons, one ear that works.

GROUND-LINK(c) step 4. contact_door's bird flies a track strung with three
75-deg sites; the outer two are wired weak on purpose (9.1 dBi behind a hot
LNA). The union horizon NEVER BLINKS from flight start to ~93 s - one site
or another is always up - while the row's dB follows the BEST-GEOMETRY
station, which hands off between sites as the bird sails past each midpoint.
The door, step (3)'s why-dark decider, therefore opens LATE and closes EARLY
strictly INSIDE a horizon that said yes the whole time: the exhibit's two
electrical edges are handoffs, not risings.

The times below are MEASURED from the exhibit's first flight (t=0 cut at
cnr=2.5, IN CONTACT at 31 with cnr=51.3, dark again at 57 at el=82 deg with
cnr=2.6) - the first version of this probe graded a single-site AOS/LOS that
the union geometry never produces, and its red was the bench's, not the
yard's. So the legs grade the LAW around generous windows: the ORDER of the
edges, which code each one carries, and above all that the wire carried
nothing but LINK - the swallow law alive at handoff edges too.

    flight start     visible=1 to deaf_west, BELOW MARGIN, wire silent
    the west->strong handoff   IN CONTACT: same sky, now worth using
    the strong->east handoff   dark again - while the sky sits at 82 deg
    deaf_east holds     horizon yes, wire no, the thesis held for ~30 s
    east sets (~93 s)   the horizon finally says NO: margin yields to
                        horizon, and the dark REASON note speaks
"""

from __future__ import annotations

import argparse
import time

from sim.contact_door_probe import Doors, Watch

# Measured instants (module docstring); the legs grade windows and ORDER.
WEST_SET_S, HANDOFF_IN_S, HANDOFF_OUT_S = 19.0, 31.0, 57.0
# The plant stops publishing at ~109 s (120 s duration, teardown margin).
EAST_LOS_S, FLIGHT_END_S = 92.9, 108.0

FUSE_S = 60.0  # plant liveness: no source progress this long aborts, loudly


def main() -> int:
    """Fly the exhibit legs; the thesis is the ordering, printed row by row."""
    ap = argparse.ArgumentParser(prog="contact_exhibit_probe", description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0)
    args = ap.parse_args()

    fails: list[str] = []

    def require(cond: bool, verdict: str) -> None:
        print(("ok   " if cond else "FAIL: ") + verdict)
        if not cond:
            fails.append(verdict)

    doors = Doors(args.instance)
    doors.source_rows = []
    w = Watch()

    def pump(until_s: float) -> None:
        last, deadline = doors.source_latest, time.monotonic() + FUSE_S
        while doors.source_latest < until_s:
            doors.poll(w)
            if doors.source_latest > last:
                last, deadline = doors.source_latest, time.monotonic() + FUSE_S
            elif time.monotonic() > deadline:
                print(
                    f"ABORT: plant liveness - source stuck at sim t={last:.1f} s for {FUSE_S:.0f} s"
                )
                raise SystemExit(2)
            time.sleep(0.01)

    def rows_in(lo: float, hi: float) -> list[tuple[float, int, float, float, int]]:
        return [r for r in doors.source_rows or [] if lo <= r[0] < hi]

    # LEG 1 - the flight STARTS inside a horizon: deaf_west sees the bird
    # from before t=0, is the best geometry, and cannot hear a word.
    pump(WEST_SET_S - 1)
    early = rows_in(1.0, WEST_SET_S - 1)
    require(
        bool(early) and all(r[1] == 1 for r in early), "horizon up from t=0: union never blinks"
    )
    require(
        bool(early) and all(r[4] == 2 for r in early), "and the deaf best ear says BELOW MARGIN"
    )
    require(not w.beacon_rows, "the wire is silent through a horizon that says yes")

    # LEG 2 - the west->strong handoff: same sky, now worth using. The
    # electrical AOS is a HANDOFF, minutes after any horizon rose.
    pump(HANDOFF_IN_S + 9)
    lit = [r for r in rows_in(HANDOFF_IN_S - 6, HANDOFF_IN_S + 9) if r[4] == 0]
    require(bool(lit), "the strong eye takes the sky: rows flip to LINK")
    first_link = min((r[0] for r in doors.source_rows or [] if r[4] == 0), default=-1.0)
    require(
        WEST_SET_S < first_link < HANDOFF_IN_S + 6,
        f"electrical AOS is the handoff, not a rising (first LINK row t={first_link:.1f} s)",
    )
    require(bool(w.beacon_rows), "the wire opens for the ear that works")

    # LEG 3 - the strong->east handoff shuts it while the sky sits near
    # zenith: the electrical LOS, like the AOS, is a handoff inside a YES.
    pump(HANDOFF_OUT_S + 5)
    after = [r for r in rows_in(HANDOFF_OUT_S + 2, HANDOFF_OUT_S + 5) if r[4] == 0]
    require(not after, "past the second handoff: LINK is gone from the rows")
    last_link = max((r[0] for r in doors.source_rows or [] if r[4] == 0), default=-1.0)
    require(
        HANDOFF_IN_S + 6 < last_link < HANDOFF_OUT_S + 3,
        f"electrical LOS is the second handoff too (last LINK row t={last_link:.1f} s)",
    )

    # LEG 4 - THE THESIS: deaf_east holds the horizon high for ~30 s and
    # the wire holds nothing. Then the east sets and the horizon says NO:
    # margin yields to horizon - dark-to-dark - and the NOTE must speak.
    pump(EAST_LOS_S - 3)
    thesis = [r for r in rows_in(HANDOFF_OUT_S + 6, EAST_LOS_S - 3) if r[1] == 1]
    require(
        bool(thesis) and all(r[4] == 2 for r in thesis),
        "thesis: visible=1, BELOW MARGIN, for ~25 s",
    )
    frozen = len(w.beacon_rows)
    horizon = time.monotonic() + 4.0
    while time.monotonic() < horizon:
        doors.poll(w)
        time.sleep(0.02)
    require(len(w.beacon_rows) == frozen, "and the wire adds nothing while the thesis holds")
    pump(FLIGHT_END_S)
    late = rows_in(EAST_LOS_S + 3, FLIGHT_END_S)
    require(
        bool(late) and all(r[1] == 0 and r[4] == 1 for r in late),
        "east sets: the horizon finally says NO",
    )

    # LEG 5 - the swallow law at handoff edges: everything the wire carried
    # was LINK. The rows that announced darkness (both handoffs, the final
    # LOS) were themselves never delivered.
    strays = [r for r in w.beacon_rows if r[4] != 0 or r[1] != 1]
    require(
        not strays,
        f"every delivered row was LINK (strays: {strays[:3]}) - the swallow law holds at handoffs",
    )
    n_link = sum(1 for r in doors.source_rows or [] if r[4] == 0)
    require(
        len(w.beacon_rows) <= n_link,
        f"the wire carried {len(w.beacon_rows)} rows against {n_link} LINK source rows",
    )

    print(
        f"  source rows: {len(doors.source_rows or [])} ({n_link} LINK), "
        f"beacon rows: {len(w.beacon_rows)}"
    )
    if fails:
        print(f"EXHIBIT VERDICT: FAIL ({len(fails)})")
        return 1
    print(
        "EXHIBIT VERDICT: PASS - electrical contact is the narrow one: the horizon "
        "never blinked, and the door opened and shut INSIDE it on the handoffs"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
