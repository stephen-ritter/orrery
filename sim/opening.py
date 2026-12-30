"""A scenario's opening state, for planning on it before launch.

    python -m sim.opening --scenario approach.toml --out opening.json

Builds the scenario's world without cameras or a flight-software link, runs its first tick,
so every sensor has a reading, and writes the snapshot ``sim/predict.py`` starts copies from.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from sim.approach import pairs
from sim.maneuvers import ric_basis
from sim.predict import Snapshot, capture
from sim.scenario_events import load_document

#: Sections a world without a renderer has no use for; a renderer interface would wait for one.
DRAWN = ("camera", "store", "visualization")


def opening(scenario: Path) -> Snapshot:
    """Return the state of ``scenario``'s world after its first tick."""
    import tomlkit

    from sim.forge_scenario import ForgeFleet, ForgeScenario

    doc = {k: v for k, v in load_document(scenario).items() if k not in DRAWN}
    single = len(doc.get("spacecraft") or []) == 1
    # Beside the original, so files the scenario names by relative path resolve.
    with tempfile.NamedTemporaryFile(
        "w", suffix=".toml", dir=scenario.parent, encoding="utf-8"
    ) as plain:
        plain.write(tomlkit.dumps(doc))
        plain.flush()
        world = (ForgeScenario if single else ForgeFleet)(plain.name, lockstep=False)
        try:
            world.run_to(world.driver.control_period_s)
            return capture(world)
        finally:
            world.close()


def opening_pairs(doc: Mapping[str, Any], snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return each pair a rule covers, with its rules and where the opening puts it (RIC) [m]."""
    states = {v["name"]: v for v in snapshot["vehicles"]}
    out = []
    for pair in pairs(doc):
        target, craft = states[pair.around], states[pair.spacecraft]
        frame = ric_basis(np.asarray(target["r_N"]), np.asarray(target["v_N"]))
        apart = frame @ np.subtract(craft["r_N"], target["r_N"])
        out.append({**pair.describe(), "ric_m": apart.tolist()})
    return out


def main(argv: Sequence[str] | None = None) -> int:
    """Write a scenario's opening state."""
    parser = argparse.ArgumentParser(
        prog="python -m sim.opening", description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument("--scenario", type=Path, required=True, help="the scenario TOML")
    parser.add_argument("--out", type=Path, required=True, help="where the state goes")
    args = parser.parse_args(argv)
    state = opening(args.scenario)
    args.out.write_text(json.dumps(state.to_dict()) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
