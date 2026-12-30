"""Check, compile, pin and zip a mission pack from the command line.

    python -m packs check my-sat/          refuse or admit the pack, as orrery's upload does
    python -m packs map my-sat/mapping.toml print the compiled orrery_link.map
    python -m packs pin my-sat/            rewrite every sha256 in pack.toml from its files
    python -m packs zip my-sat/ -o my-sat.zip

Exit status 0 admits, 1 refuses, 2 is a usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

from packs.manifest import MANIFEST, PackError, cosmos_target, load_pack, read_files
from packs.mapping import Mapping, MappingError, compile_map, load_mapping


def _print_mapping(mapping: Mapping) -> None:
    counts = mapping.counts()
    print(
        f"  mapping: {len(mapping.ingress)} ingress, {len(mapping.egress)} egress, "
        f"{len(mapping.wakeup)} wakeups; {counts['wheel']} wheels, "
        f"{counts['thruster']} thrusters, {counts['rod']} rods"
    )
    for device in mapping.device:
        where = f" at {device.address:#04x}" if device.address is not None else ""
        closes = ", closes the step" if device.closes_step else ""
        print(
            f"  device: {device.name} on {device.bus} {device.path}{where} "
            f"({device.model} from {device.library}){closes}"
        )


def _check(args: argparse.Namespace) -> int:
    try:
        pack = load_pack(args.pack)
    except PackError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    manifest = pack.manifest
    if manifest.flight is None:
        print(f"admitted: {manifest.ref} (Basilisk modules, no flight software)")
    else:
        print(
            f"admitted: {manifest.ref} "
            f"(link contract {manifest.contract}, cFS {manifest.flight.cfs})"
        )
    if pack.mapping is not None:
        _print_mapping(pack.mapping)
    if manifest.world is not None:
        world = manifest.world
        print(f"  world: {len(world.wheels)} extension wheel(s) for Basilisk {world.basilisk}")
        for effector in world.effectors:
            print(f"  world: {effector.module} attaches as a {effector.kind} effector")
        for module in world.scene:
            print(f"  world: {module} looks at the rendered scene")
        for described in world.modules:
            faults = ", ".join(f.fault for f in described.faults) or "none"
            outputs = ", ".join(described.outputs) or "none"
            print(f"  world: {described.module} reports {outputs}; faults: {faults}")
    if manifest.ground is not None:
        g = manifest.ground
        print(f"  ground: telemetry udp {g.tlm_port}+, commands udp {g.cmd_port}+")
    target = cosmos_target(pack.files)
    if target is not None:
        print(f"  ground: COSMOS target {target[0]} ({len(target[1])} files)")
    for model in manifest.models:
        print(f"  model: {model.name} ({len(model.files)} files)")
    for warning in pack.warnings:
        print(f"  warning: {warning}")
    return 0


def _map(args: argparse.Namespace) -> int:
    try:
        sys.stdout.write(compile_map(load_mapping(args.mapping)))
    except MappingError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


def _pin(args: argparse.Namespace) -> int:
    import tomlkit

    manifest_path = args.pack / MANIFEST
    document = tomlkit.parse(manifest_path.read_text(encoding="utf-8"))
    changed = 0

    def pin(table: dict) -> None:
        nonlocal changed
        path = args.pack / str(table["file"])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if table.get("sha256") != digest:
            table["sha256"] = digest
            changed += 1
            print(f"pinned {table['file']}: {digest}")

    try:
        if "flight" in document:
            pin(document["flight"]["image"])
        world = document.get("world")
        for wheel in world.get("wheels", []) if world else []:
            pin(wheel)
        for model in document.get("models", []):
            for item in model["files"]:
                pin(item)
    except (KeyError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    manifest_path.write_text(tomlkit.dumps(document), encoding="utf-8")
    print(f"{changed} pin(s) changed")
    return 0


def _zip(args: argparse.Namespace) -> int:
    try:
        files = read_files(args.pack)
    except PackError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    with zipfile.ZipFile(args.output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    print(f"wrote {args.output} ({len(files)} files)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand and return its exit status."""
    parser = argparse.ArgumentParser(prog="python -m packs", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="check a pack directory or zip")
    check.add_argument("pack", type=Path)
    check.set_defaults(run=_check)
    mapping = sub.add_parser("map", help="print the compiled orrery_link.map of a mapping.toml")
    mapping.add_argument("mapping", type=Path)
    mapping.set_defaults(run=_map)
    pin = sub.add_parser("pin", help="rewrite the sha256 pins in a pack directory's pack.toml")
    pin.add_argument("pack", type=Path)
    pin.set_defaults(run=_pin)
    archive = sub.add_parser("zip", help="zip a pack directory reproducibly")
    archive.add_argument("pack", type=Path)
    archive.add_argument("-o", "--output", type=Path, required=True)
    archive.set_defaults(run=_zip)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
