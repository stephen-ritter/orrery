"""Compose fan-out: a stranger's bird name gets services from the SCENARIO.

Until now `compose.yml` named the birds: the
first edit a newcomer's `my-sat.toml` demanded was a second file, YAML,
full of ports nobody should type - the docs admitted it ("add the service
pair"). This module ends that. It reads a scenario's [[spacecraft]] names
(the same block order `sim.fleet` turns into port slots) and composes.yml
knows already - chief and deputy - fly as written today, untouched.
Anything else is an UNKNOWN bird, and for those this module WRITES AN
OVERLAY: one service pair per bird, generated from chief's shape with its
name, ports and truth-gateway instance swapped in.

The overlay is a factory face in the planes doctrine's own idiom: a
generated file, written by the launcher, never hand-edited, and never a
second authority - the scenario remains the only thing a human types.

Refusals happen here so the launcher can speak them BEFORE boot:

* reserved names (the compose machinery: `world`, `sync`, `mission`, ...)
  - an overlay service key would silently override a machinery service,
  which is a takeover, not a bird;
* names whose env var would collide with a known bird's port block
  (`deputy-x` expands to `DEPUTY_X_BEACON`, which compose.yml already
  reads for deputy) - two truths about one port is refused, not merged.

Run as a door it exits 3 with the sentence on stderr, so `fleet.sh` can
walk newcomers to the cure instead of an empty docker log.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from sim.fleet import Vehicle, scenario_vehicles

REPO = Path(__file__).resolve().parents[1]

#: The `user:` line a generated service carries: compose must not default the host ids,
#: because an init service builds into the checkout a root build cannot hand back.
_HOST_IDS = (
    "${ORRERY_UID:?scripts/fleet.sh exports it; by hand export your uid}"
    ":${ORRERY_GID:?scripts/fleet.sh exports it; by hand export your gid}"
)

#: birds whose services compose.yml writes by hand today. Their face is the
#: byte-identical rule: an overlay never restates them, so existing fleets
#: compose exactly the graph they always did.
CANONICAL = ("chief", "deputy")

#: compose service keys and container-name stems that are machinery, not
#: birds. A generated service key would merge OVER one of these; a bird
#: named like one is a refusal, not an override.
RESERVED = {
    "mission",
    "sync",
    "world",
    "camera",
    "build",
    "truth",
    "ops",
    "cfs",
    "bsk",
    "engine",
    "registry",
    "state",
}

#: a legal bird name: compose service names allow [a-z0-9._-]; require it
#: to start alnum so container names (`orrery-<bird>`) stay sane.
BIRD_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

REFUSE = 3  # distinct exit: the door refused, it did not crash


def _env_stem(name: str) -> str:
    """How fleet.sh derives env var names from a bird name."""
    return name.upper().replace("-", "_")


def unknown(vehicles: list[Vehicle]) -> list[Vehicle]:
    """The birds compose.yml does not name, with the refusals already spent.

    Raises:
        ValueError: a reserved name, an illegal name, or one whose env-var
            form collides with a canonical bird's port block.
    """
    out: list[Vehicle] = []
    for v in vehicles:
        if v.name in CANONICAL:
            continue
        if v.name in RESERVED or v.name.startswith("truth"):
            raise ValueError(
                f"vehicle name '{v.name}' is yard machinery in compose.yml;"
                "pick a name that is not 'world', 'sync', 'mission', "
                "'camera' or any 'truth*' service"
            )
        if not BIRD_NAME.match(v.name):
            raise ValueError(
                f"vehicle name '{v.name}' is not a legal service name:"
                "use lowercase letters, digits, '.', '_' or '-'"
            )
        stem = _env_stem(v.name)
        for known in CANONICAL:
            if stem.startswith(_env_stem(known) + "_"):
                raise ValueError(
                    f"vehicle name '{v.name}' would read {known}'s port block"
                    f"({stem}_BEACON is already {known}'s beacon);"
                    "pick a name that does not begin with a known bird plus a separator"
                )
        out.append(v)
    return out


def _bird_service(v: Vehicle) -> str:
    """One cFS craft, in chief's exact shape with name/instance swapped.

    The env names are chief's scheme (`<BIRD>_BEACON`...): `fleet.sh`
    already exports exactly those for every vehicle in the scenario via
    `scenario_facts`, so the overlay adds no second port authority - it
    reads the launcher's words, exactly as chief and deputy do.
    """
    s = _env_stem(v.name)
    gateway = "/opt/engine/venv/bin/python -m sim.truth_gateway"
    return f"""  {v.name}:
    image: orrery-cfs:dev
    container_name: orrery-{v.name}
    network_mode: host
    user: "{_HOST_IDS}"
    working_dir: /work
    volumes:
      - ${{ORRERY_REPO:-.}}:/work
      # factory face: this bird's plane stacked OVER the shared build path,
      # the identical law chief and deputy ride - unset env means the union
      - ${{ORRERY_PLANE_{s}:-./cfs_mission/mission/build}}:/work/cfs_mission/mission/build
    environment:
      HOME: /tmp
      ORRERY_VEHICLE: {v.name}
      ORRERY_SCENARIO: "${{ORRERY_SCENARIO:-/work/sim/scenarios/twin_ops.toml}}"
      ORRERY_TLM_PORT: "${{{s}_BEACON:-}}"
      ORRERY_CMD_PORT: "${{{s}_UPLINK:-}}"
      ORRERY_ZMQ_SENSOR_ENDPOINT: "tcp://127.0.0.1:${{{s}_SENSOR:-}}"
      ORRERY_ZMQ_CMD_ENDPOINT: "tcp://127.0.0.1:${{{s}_CMD:-}}"
      ORRERY_LINK_GATE: "${{ORRERY_LINK_GATE:-}}"
      ORRERY_LINK_GATE_FILE: "${{{s}_LINK_GATE_FILE:-}}"
    depends_on:
      mission:
        condition: service_completed_successfully
    # chief's shape includes its exec: the core has to be the signalled process.
    command: bash -c 'cd /work/cfs_mission/mission/build/exe/cpu1 && exec ./container-start'

  truth-{v.name}:
    image: orrery-bsk:dev
    container_name: orrery-truth-{v.name}
    network_mode: host
    user: "{_HOST_IDS}"
    working_dir: /work
    volumes: *fleet-volumes
    environment:
      <<: *fleet-env
      ORRERY_LINK_GATE: "${{ORRERY_LINK_GATE:-}}"
      ORRERY_LINK_GATE_FILE: "${{{s}_LINK_GATE_FILE:-}}"
    depends_on:
      sync:
        condition: service_completed_successfully
    command: {gateway} --instance {v.instance} --name {v.name}
"""


_HEADER = """\
# GENERATED by codegen/compose_fleet.py - do not edit, do not commit.
# This file exists because the scenario names a bird compose.yml does not:
# the [[spacecraft]] blocks ARE the fleet, and this overlay is what that
# sentence costs the yard - one service pair per stranger, derived from
# chief's shape with its name, ports and truth-gateway instance swapped in.
# fleet.sh writes it at `up`, compose reads it beside compose.yml, and no
# human ever edits it. Re-run `fleet.sh up` after changing the scenario.
#
# compose resolves YAML anchors WITHIN one file, so the overlay repeats
# the engine's volume/env shapes under its own x- keys: a same-name anchor
# would merge into the template's top level, and a generated file must
# never rewrite the machinery's words.
x-fleet-volumes: &fleet-volumes
  - ${ORRERY_REPO:-.}:/work
  - orrery-bsk-venv:/opt/engine
  - orrery-bsk-eds:/opt/edslink

x-fleet-env: &fleet-env
  HOME: /tmp
  OMP_NUM_THREADS: "1" # BLAS threads change float summation; digests are float
  EDSLINK_DIST: /opt/edslink/dist # the binding THIS interpreter built
  PYTHONUNBUFFERED: "1" # an empty buffered log turns every failure into a bodyless autopsy
  # compose.yml's x-kernel-cache path, spelled out because compose resolves
  # anchors within one file: sync warms the SPICE kernels here and a stranger's
  # truth gateway reads the same files, so an added bird builds a plant with a
  # second gravitating body exactly as chief does.
  BSK_SUPPORT_DATA_CACHE: /opt/engine/support_data

services:
"""


def overlay_text(vehicles: list[Vehicle]) -> str:
    """The overlay document for the scenario's birds (canonical ones never appear)."""
    strangers = unknown(vehicles)
    if not strangers:
        return ""
    return _HEADER + "".join(_bird_service(v) for v in strangers)


def write_overlay(scenario: Path, dest: Path) -> Path | None:
    """Write the scenario's overlay at `dest`; None when nothing is unknown.

    Bytes-stable: an unchanged scenario rewrites nothing, so the launcher
    may call this every `up` without touching mtimes for no reason.
    """
    text = overlay_text(scenario_vehicles(scenario))
    if not text:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.read_text(encoding="utf-8") == text:
        return dest
    dest.write_text(text, encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    """CLI: act as the launcher's door, or land the overlay file."""
    ap = argparse.ArgumentParser(prog="compose_fleet", description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", type=Path, required=True)
    ap.add_argument("--write", type=Path, help="land the overlay here (None when no strangers)")
    args = ap.parse_args(argv)
    try:
        names = [v.name for v in unknown(scenario_vehicles(args.scenario))]
    except ValueError as exc:
        print(f"compose_fleet: {exc}", file=sys.stderr)
        return REFUSE
    if args.write is not None:
        write_overlay(args.scenario, args.write)
    if names:
        # stdout contract: the unknown bird names, one line, nothing else
        # (the launcher prints them; the landed path is the receipt the
        # launcher itself chose, no need to read it back)
        print(" ".join(names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
