#!/usr/bin/env python3
"""Where do two world rate series part? Names the frame a digest move lives at.

A trajectory digest is a hash, and a hash names nothing. The world prints the
raw ``(sim time, |omega|)`` series behind every digest when a ``.rate-dump``
file sits at the repo root (see sim/forge_scenario.py), so two runs whose
digests disagree can be DIFFED sample by sample. The first diverging tick
names where an effect moved; the size of the jump says what moved with it.

Usage: diff_rate_series.py CLEAN_LOG DIRTY_LOG  (files like twin_sim.log)
"""

from __future__ import annotations

import sys
from collections import defaultdict


def load(path: str) -> dict[str, list[tuple[float, float]]]:
    """Collect RATESERIES lines per vehicle, in tick order."""
    series: dict[str, list[tuple[float, float]]] = defaultdict(list)
    with open(path, encoding="utf-8") as log:
        for line in log:
            parts = line.split()
            if len(parts) == 4 and parts[0] == "RATESERIES":
                series[parts[1]].append((float(parts[2]), float(parts[3])))
    return dict(series)


def compare(
    vehicle: str, clean: list[tuple[float, float]], dirty: list[tuple[float, float]]
) -> None:
    """Print where and how hard the two runs part for one vehicle."""
    print(f"== {vehicle}: clean {len(clean)} samples, dirty {len(dirty)} ==")
    n = min(len(clean), len(dirty))
    diverged = [(i, clean[i], dirty[i]) for i in range(n) if clean[i][1] != dirty[i][1]]
    if not diverged:
        print("   identical to the last tick")
        return
    i, (t, before), (_, after) = diverged[0]
    jump = f"{(after - before) / before:+.3%}" if before else "clean value was 0"
    print(f"   first part at tick {i} (t={t:.3f}): clean {before!r} -> dirty {after!r}")
    print(f"   relative jump {jump}")
    print(
        f"   diverged samples: {len(diverged)}/{n}"
        f" (last at tick {diverged[-1][0]}, t={diverged[-1][1][0]:.3f})"
    )


def main() -> int:
    """Diff every vehicle's series between a clean log and a dirty one."""
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    clean, dirty = load(sys.argv[1]), load(sys.argv[2])
    for vehicle in sorted(set(clean) | set(dirty)):
        compare(vehicle, clean.get(vehicle, []), dirty.get(vehicle, []))
    return 0


if __name__ == "__main__":
    sys.exit(main())
