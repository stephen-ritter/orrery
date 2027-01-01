"""Generate the COSMOS plugin for one scenario's fleet and pack it as a gem.

Every spacecraft gets SAT_<NAME> and, unless truth is left out, TRUTH_<NAME> targets:
the reference defs under
the vehicle's name with its module telemetry packets, its limits, procedures, screens
and command prerequisites, and one interface per target on the ground ports of the
vehicle's slot. Every target name is a plugin variable (``sat_<name>``, ``truth_<name>``,
``cfdp_<name>``) the installer may change; screens, procedures and libraries name targets
through ERB, and COSMOS renames the cmd/tlm definitions itself. The
gem version ends in a digest of the generated files, so the same scenario always yields
the same gem. The ground CFDP engines live in the CFDP plugin, configured by
:func:`cfdp_plugin_lines`.

    python -m codegen.emit_plugin --scenario S --out DIR [--gem GEMDIR]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import re
import shutil
import sys
import tarfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from codegen import (
    emit_commands,
    emit_limits,
    emit_module_cmd,
    emit_module_tlm,
    emit_procedures,
    emit_screens,
)
from codegen.emit_screens import PLUGIN
from sim.crosslinks import CrosslinkError, Relay, links
from sim.fleet import (
    GROUND_ENTITY,
    Vehicle,
    cfdp_route,
    scenario_vehicles,
)
from sim.light_time import CfdpTimers, cfdp_timers, max_round_trip_s
from sim.module_commands import CommandError
from sim.module_commands import vehicle_layouts as command_layouts
from sim.module_telemetry import TelemetryError, vehicle_layouts
from sim.pack_modules import PackModules

GEM_NAME = "openc3-cosmos-orrery"
#: Leading version fields; the last field is the content digest.
GEM_BASE_VERSION = "0.2"
#: The target whose eds2cosmos defs every vehicle's defs are renamed from.
REFERENCE_SAT = "SAT_CHIEF"
REFERENCE_TRUTH = "TRUTH_CHIEF"
SCREEN_TEMPLATES = Path(__file__).resolve().parent / "screens"
#: Hand-written screens per target kind, filled in per vehicle.
SAT_SCREENS = ("command_count.txt", "equipment_report.txt")
TRUTH_SCREENS = ("link_contact.txt", "truth_vs_flight.txt")
#: Where COSMOS's SAT (link) interface reaches the link service by default.
LINK_HOST = "host.docker.internal"
#: Where COSMOS's TRUTH (world) interface reaches the truth gateway by default.
TRUTH_HOST = "host.docker.internal"
#: Bucket path the CFDP engines stage uploads in and write downlinked files to.
CFDP_ROOT = "/DEFAULT/targets_modified/CFDP/tmp"
#: Target files COSMOS runs through ERB at install.
ERB_SUFFIXES = (".txt", ".rb", ".py")
#: A fixed mtime so the same files always pack to the same bytes.
EPOCH = 315532800


class PluginError(ValueError):
    """Raised when the plugin cannot be generated from the reference defs."""


def reference_defs(plugin: Path = PLUGIN) -> dict[str, str]:
    """Return the reference defs: ``sat_cmd``, ``sat_tlm`` and ``truth_tlm`` texts."""
    files = {
        "sat_cmd": plugin / "targets" / REFERENCE_SAT / "cmd_tlm" / "sat_chief_cmd_def.txt",
        "sat_tlm": plugin / "targets" / REFERENCE_SAT / "cmd_tlm" / "sat_chief_tlm_def.txt",
        "truth_tlm": plugin / "targets" / REFERENCE_TRUTH / "cmd_tlm" / "truth_chief_tlm_def.txt",
    }
    missing = [str(p) for p in files.values() if not p.is_file()]
    if missing:
        raise PluginError(f"no reference defs at {missing}; run scripts/regen_defs.sh")
    return {key: path.read_text(encoding="utf-8") for key, path in files.items()}


def rename(text: str, reference: str, target: str) -> str:
    """Return defs text with every whole-word ``reference`` target name replaced."""
    return re.sub(rf"\b{reference}\b", target, text)


def screen(template: str, vehicle: Vehicle) -> str:
    """Fill a hand-written screen template for one vehicle."""
    text = (SCREEN_TEMPLATES / template).read_text(encoding="utf-8")
    for key, value in (
        ("@SAT@", vehicle.cosmos_target),
        ("@TRUTH@", vehicle.truth_target),
        ("@VEHICLE@", vehicle.name),
        ("@TRUTH_PORT@", str(vehicle.ports.truth_tcp)),
    ):
        text = text.replace(key, value)
    return text


def variables(vehicle: Vehicle) -> dict[str, str]:
    """Return a vehicle's target-name plugin variables by kind: ``sat``, ``truth``, ``cfdp``."""
    key = vehicle.name.replace("-", "_")
    return {kind: f"{kind}_{key}" for kind in ("sat", "truth", "cfdp")}


def port_variables(vehicle: Vehicle) -> dict[str, tuple[str, int]]:
    """Return a vehicle's port plugin variables and defaults: uplink, downlink and truth.

    The ``port_`` prefix keeps them apart from every target-name variable.
    """
    key = vehicle.name.replace("-", "_")
    p = vehicle.ports
    return {
        "uplink": (f"port_uplink_{key}", p.uplink),
        "downlink": (f"port_downlink_{key}", p.downlink),
        "truth": (f"port_truth_{key}", p.truth_tcp),
    }


def gem_name(stem: str, slot_base: int) -> str:
    """Return the gem name of a scenario's plugin flown from ``slot_base``.

    COSMOS keeps one version of a gem name, so plugins for different runs differ in name.
    """
    return f"{GEM_NAME}-{stem.lower()}-slot{slot_base}"


def _named(name: str) -> str:
    """Match a whole target name, or one followed by ``_INT``."""
    return rf"(?<![A-Za-z0-9_]){re.escape(name)}(?=_INT\b|(?![A-Za-z0-9_]))"


def templatize(text: str, vehicles: list[Vehicle], truth: bool = True) -> str:
    """Return target-file text with every target and CFDP route name as plugin-variable ERB."""
    swaps: list[tuple[str, str]] = []
    for v in vehicles:
        var = variables(v)
        route = cfdp_route(v)
        swaps.append((route.target, f"<%= {var['cfdp']} %>"))
        swaps.append((v.cosmos_target, f"<%= {var['sat']} %>"))
        if truth:
            swaps.append((v.truth_target, f"<%= {var['truth']} %>"))
        text = re.sub(
            rf"{re.escape(route.prefix)}(?![A-Za-z0-9_-])",
            f"/<%= {var['cfdp']}.downcase.tr('_', '-') %>",
            text,
        )
    for name, erb in sorted(swaps, key=lambda swap: -len(swap[0])):
        text = re.sub(_named(name), erb, text)
    return text


def fill(text: str, plugin: str, **renamed: str) -> str:
    """Fill the ERB :func:`templatize` writes, as COSMOS does at install, for checks offline.

    Values are ``plugin``'s (plugin.txt) VARIABLE defaults, overridden by ``renamed``.
    """
    values = dict(re.findall(r"^VARIABLE (\S+) (\S+)$", plugin, re.M)) | renamed
    text = re.sub(
        r"<%= (\w+)\.downcase\.tr\('_', '-'\) %>",
        lambda m: values[m[1]].lower().replace("_", "-"),
        text,
    )
    return re.sub(r"<%= (\w+) %>", lambda m: values[m[1]], text)


def plugin_txt(scenario_name: str, vehicles: list[Vehicle], truth: bool = True) -> str:
    """Return plugin.txt: a flight target per vehicle and, with ``truth``, a truth target.

    The installer sets ``link_host`` (SAT targets) and ``truth_host`` (TRUTH targets),
    the addresses COSMOS dials, and may rename targets and change each interface's ports.
    """
    lines = [
        f"# GENERATED by codegen/emit_plugin.py from {scenario_name} - do not edit.",
        "# Per spacecraft: SAT_<NAME> on the link service's ground ports (commands out on",
        "# the uplink port, telemetry in on the downlink port, unnumbered: the link service",
        "# numbers them) and TRUTH_<NAME> on the world's truth gateway, telemetry only.",
        "# tcpip_client_interface.py takes (host, write_port, read_port, write_timeout,",
        "# read_timeout). CCSDS framing: 16-bit length at bit 32, total = field + 7; truth",
        "# framing: 16-bit length at bit 16, total = field + 4.",
        "# Each target's name is a variable: give a target a name no other installed plugin",
        "# uses. cfdp_<name> names the spacecraft's engine in the CFDP plugin.",
        "# The port_ variables are the run's slots: to use this plugin with a run on other",
        "# slots, set them to the ports that run's page lists.",
        "",
        f"VARIABLE link_host {LINK_HOST}",
        f"VARIABLE truth_host {TRUTH_HOST}",
    ]
    for v in vehicles:
        var = variables(v)
        lines.append(f"VARIABLE {var['sat']} {v.cosmos_target}")
        if truth:
            lines.append(f"VARIABLE {var['truth']} {v.truth_target}")
        lines.append(f"VARIABLE {var['cfdp']} {cfdp_route(v).target}")
    for v in vehicles:
        for kind, (name, port) in port_variables(v).items():
            if truth or kind != "truth":
                lines.append(f"VARIABLE {name} {port}")
    for v in vehicles:
        ports = {kind: f"<%= {name} %>" for kind, (name, _) in port_variables(v).items()}
        var = variables(v)
        sat, tru = f"<%= {var['sat']} %>", f"<%= {var['truth']} %>"
        lines += [
            "",
            f"# {v.name}: slot {v.instance}",
            f"TARGET {v.cosmos_target} {sat}",
            f"INTERFACE {sat}_INT openc3/interfaces/tcpip_client_interface.py"
            f" <%= link_host %> {ports['uplink']} {ports['downlink']} 10.0 10.0",
            f"  MAP_TARGET {sat}",
            "  PROTOCOL READ openc3/interfaces/protocols/length_protocol.py"
            " 32 16 7 1 BIG_ENDIAN 0 nil 65535 False None",
            "  PROTOCOL WRITE openc3/interfaces/protocols/length_protocol.py"
            " 32 16 7 1 BIG_ENDIAN 0 nil 65535 True None",
        ]
        if not truth:
            continue
        lines += [
            f"TARGET {v.truth_target} {tru}",
            f"INTERFACE {tru}_INT openc3/interfaces/tcpip_client_interface.py"
            f" <%= truth_host %> {ports['truth']} {ports['truth']} 10.0 10.0",
            f"  MAP_TARGET {tru}",
            "  PROTOCOL READ openc3/interfaces/protocols/length_protocol.py"
            " 16 16 4 1 BIG_ENDIAN 0 nil 65535 False None",
            "  PROTOCOL WRITE openc3/interfaces/protocols/length_protocol.py"
            " 16 16 4 1 BIG_ENDIAN 0 nil 65535 True None",
        ]
    return "\n".join(lines) + "\n"


def scenario_cfdp_timers(scenario: Path) -> dict[str, CfdpTimers]:
    """Return each vehicle's CFDP timers for the scenario's longest round trip."""
    from sim.scenario_events import load_config

    config, _ = load_config(scenario)
    return {sc.name: cfdp_timers(max_round_trip_s(config, sc.name)) for sc in config.spacecraft}


def cfdp_plugin_lines(
    vehicles: list[Vehicle],
    root_path: str = CFDP_ROOT,
    timers: dict[str, CfdpTimers] | None = None,
) -> list[str]:
    """Return the CFDP plugin's plugin.txt: one engine, target and interface per vehicle.

    Every spacecraft's CF is entity 25, so each vehicle needs its own engine. PDUs are
    framed by a 4-byte big-endian length (cf_tcp); transaction ids are 2 bytes wide and
    PDUs carry no CRC, which CF reads only on file data. CF numbers transactions from 1 at
    every boot, so new metadata on a finished transaction id starts a new transaction.
    The ACK and NAK timers and limits are CF's, so both ends wait out the same round trip.
    """
    lines = [
        "# GENERATED by codegen/emit_plugin.py for one scenario.",
        f"# Every INTERFACE dials {LINK_HOST}: put the orrery plugin's link_host there.",
        "# CFDP_<NAME> names a spacecraft's engine target, interface, microservice and route",
        "# (/cfdp-<name>): rename them together to the orrery plugin's cfdp_<name>.",
    ]
    for v in vehicles:
        r = cfdp_route(v)
        t = (timers or {}).get(v.name) or cfdp_timers(0.0)
        lines += [
            "",
            f"MICROSERVICE CFDP {r.microservice}",
            "  WORK_DIR .",
            f"  ROUTE_PREFIX {r.prefix}",
            f"  ENV OPENC3_ROUTE_PREFIX {r.prefix}",
            "  ENV SECRET_KEY_BASE 324973597349867207430793759437697498769349867349674",
            f"  PORT {r.port}",
            f"  CMD rails s -b 0.0.0.0 -p {r.port} -e production",
            f"  OPTION source_entity_id {GROUND_ENTITY}",
            f"  OPTION tlm_info {r.target} CFDP_PDU PDU",
            "  OPTION sequence_number_length 1",
            "  OPTION crcs_required false",
            f"  OPTION destination_entity_id {r.entity}",
            f"  OPTION cmd_info {r.target} CFDP_PDU PDU",
            "  OPTION sequence_number_length 1",
            "  OPTION crcs_required false",
            f"  OPTION ack_timer_interval {t.ack_s}",
            f"  OPTION nak_timer_interval {t.nak_s}",
            f"  OPTION ack_timer_expiration_limit {t.limit}",
            f"  OPTION nak_timer_expiration_limit {t.limit}",
            f"  OPTION root_path {root_path}",
            "  OPTION prevent_received_file_overwrite true",
            "  OPTION allow_duplicate_transaction_ids true",
            "  OPTION transaction_cleanup_frequency_hours 24",
            "  OPTION bucket config",
            f"TARGET CFDPTEST {r.target}",
            f"INTERFACE {r.interface} tcpip_client_interface.rb {LINK_HOST}"
            f" {v.ports.cfdp} {v.ports.cfdp} 10.0 nil LENGTH 0 32 4 1 BIG_ENDIAN 0 nil nil true",
            f"  MAP_TARGET {r.target}",
        ]
    return lines


def relay_block(tlm: str, source_target: str, target: str, relay: Relay) -> str:
    """Return a receiver's copy of a relayed packet's TELEMETRY block under its relay id."""
    head = f"TELEMETRY {source_target} {relay.packet} "
    start = tlm.find("\n" + head)
    if start < 0:
        raise PluginError(f"{source_target} has no {relay.packet} to relay")
    end = tlm.find("\nTELEMETRY ", start + 1)
    body = tlm[start + 1 : end + 1 if end >= 0 else len(tlm)].splitlines()
    body[0] = body[0].replace(head, f"TELEMETRY {target} {relay.name} ", 1)
    body[0] = body[0].replace(' "', f' "relayed over a crosslink from {source_target}: ', 1)
    if not body[1].lstrip().startswith("APPEND_ID_ITEM PKTID 16 UINT "):
        raise PluginError(f"{source_target} {relay.packet}: no PKTID id item to renumber")
    body[1] = (
        f"  APPEND_ID_ITEM PKTID 16 UINT {relay.relay_mid} "
        f'"CCSDS packet ID (=MsgId 0x{relay.relay_mid:04X}, crosslink relay)"'
    )
    return "\n" + "\n".join(body).rstrip() + "\n"


@dataclass(frozen=True)
class PackTarget:
    """A mission pack's own COSMOS target: its folder name and its files below that folder."""

    name: str
    files: dict[str, bytes]


def write_pack_target(folder: Path, pack: PackTarget, target: str) -> None:
    """Write a pack's target as ``target``, its own name replaced in every text file."""
    for rel, data in sorted(pack.files.items()):
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix in ERB_SUFFIXES:
            data = rename(data.decode("utf-8"), pack.name, target).encode("utf-8")
        path.write_bytes(data)


def write_plugin(
    scenario: Path,
    out: Path,
    reference: Path = PLUGIN,
    truth: bool = True,
    port_base: int = 0,
    packs: dict[str, PackTarget] | None = None,
    modules: PackModules | None = None,
) -> list[Vehicle]:
    """Write the scenario's plugin.txt and targets under ``out``; return its vehicles.

    Every target under ``out/targets`` is replaced, so ``out`` may be the reference plugin.
    Without ``truth`` no TRUTH_<NAME> target is written. Spacecraft *n* dials the ports of
    slot ``port_base + n``. A spacecraft in ``packs`` gets its pack's target in place of
    orrery's definitions, screens, limits and procedures. ``modules`` is what the scenario's
    packs say of their Basilisk modules.
    """
    packs = packs or {}
    defs = reference_defs(reference)
    vehicles = scenario_vehicles(scenario, port_base)
    if not vehicles:
        raise PluginError(f"{scenario.name} names no spacecraft")
    doc = tomllib.loads(scenario.read_text(encoding="utf-8"))
    flown = [v for v in vehicles if v.name not in packs]
    try:
        layouts = {v.name: vehicle_layouts(doc, v.name, modules) for v in flown}
        commands = {v.name: command_layouts(doc, v.name) for v in flown}
    except (TelemetryError, CommandError) as exc:
        raise PluginError(f"{scenario.name}: {exc}") from exc
    critical = emit_commands.load_registry()
    targets = out / "targets"
    if targets.exists():
        shutil.rmtree(targets)
    for v in vehicles:
        if v.name in packs:
            write_pack_target(targets / v.cosmos_target, packs[v.name], v.cosmos_target)
            if truth:
                write_truth(targets / v.truth_target, v, defs)
            continue
        sat = targets / v.cosmos_target
        for folder in (sat / "cmd_tlm", sat / "screens", sat / "lib"):
            folder.mkdir(parents=True, exist_ok=True)
        stem = v.cosmos_target.lower()
        sat_cmd = rename(defs["sat_cmd"], REFERENCE_SAT, v.cosmos_target)
        essential = emit_commands.essential_slots(doc, v.name)
        sat_cmd = emit_commands.apply_prerequisites(sat_cmd, critical, essential)
        try:
            sat_cmd = emit_module_cmd.apply(sat_cmd, v.cosmos_target, commands[v.name])
        except emit_module_cmd.ModuleCmdError as exc:
            raise PluginError(str(exc)) from exc
        (sat / "cmd_tlm" / f"{stem}_cmd_def.txt").write_text(sat_cmd, encoding="utf-8")
        for name, text in emit_commands.validator_files().items():
            (sat / "lib" / name).write_text(text, encoding="utf-8")
        sat_tlm = rename(defs["sat_tlm"], REFERENCE_SAT, v.cosmos_target)
        try:
            sat_tlm = emit_module_tlm.apply(sat_tlm, v.cosmos_target, layouts[v.name])
        except emit_module_tlm.ModuleTlmError as exc:
            raise PluginError(str(exc)) from exc
        (sat / "cmd_tlm" / f"{stem}_tlm_def.txt").write_text(sat_tlm, encoding="utf-8")
        for name in SAT_SCREENS:
            (sat / "screens" / name).write_text(screen(name, v), encoding="utf-8")
        if truth:
            write_truth(targets / v.truth_target, v, defs)
    try:
        crosslinks = links(doc)
    except CrosslinkError as exc:
        raise PluginError(f"{scenario.name}: {exc}") from exc
    by_name = {v.name: v for v in vehicles}
    for link in crosslinks:
        if link.transmitter in packs or link.receiver in packs:
            raise PluginError(f"crosslink {link.name!r} names a spacecraft that flies a pack")
        tx, rx = by_name[link.transmitter], by_name[link.receiver]
        tx_tlm = targets / tx.cosmos_target / "cmd_tlm" / f"{tx.cosmos_target.lower()}_tlm_def.txt"
        rx_tlm = targets / rx.cosmos_target / "cmd_tlm" / f"{rx.cosmos_target.lower()}_tlm_def.txt"
        source = tx_tlm.read_text(encoding="utf-8")
        blocks = [relay_block(source, tx.cosmos_target, rx.cosmos_target, r) for r in link.relays]
        rx_tlm.write_text(rx_tlm.read_text(encoding="utf-8") + "".join(blocks), encoding="utf-8")
    skip = frozenset(packs)
    emit_screens.write_screens(scenario, plugin=out, skip=skip)
    for path, text in emit_limits.render_scenario(scenario, plugin=out, skip=skip).items():
        path.write_text(text, encoding="utf-8")
    for path, text in emit_procedures.render_scenario(scenario, plugin=out, skip=skip).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    pack_dirs = [targets / v.cosmos_target for v in vehicles if v.name in packs]
    for path in sorted(targets.rglob("*")):
        if any(path.is_relative_to(d) for d in pack_dirs):
            continue
        if path.is_file() and path.suffix in ERB_SUFFIXES and path.parent.name != "cmd_tlm":
            text = path.read_text(encoding="utf-8")
            path.write_text(templatize(text, vehicles, truth), encoding="utf-8")
    (out / "plugin.txt").write_text(plugin_txt(scenario.name, vehicles, truth), encoding="utf-8")
    return vehicles


def write_truth(folder: Path, v: Vehicle, defs: dict[str, str]) -> None:
    """Write one vehicle's TRUTH_<NAME> target: its telemetry defs and screens."""
    for sub in ("cmd_tlm", "screens"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    (folder / "cmd_tlm" / f"{v.truth_target.lower()}_tlm_def.txt").write_text(
        rename(defs["truth_tlm"], REFERENCE_TRUTH, v.truth_target), encoding="utf-8"
    )
    for name in TRUTH_SCREENS:
        (folder / "screens" / name).write_text(screen(name, v), encoding="utf-8")


def gem_files(plugin: Path) -> list[Path]:
    """The files a plugin gem carries, relative to ``plugin``, in a fixed order."""
    files = [Path("plugin.txt")]
    files += sorted(p.relative_to(plugin) for p in (plugin / "targets").rglob("*") if p.is_file())
    return files


def digest(plugin: Path) -> str:
    """Return the SHA-256 of every file a gem of ``plugin`` would carry."""
    sha = hashlib.sha256()
    for rel in gem_files(plugin):
        sha.update(rel.as_posix().encode() + b"\0")
        sha.update((plugin / rel).read_bytes() + b"\0")
    return sha.hexdigest()


def gem_version(plugin: Path) -> str:
    """Return the gem version for ``plugin``: the base version and a content digest."""
    return f"{GEM_BASE_VERSION}.{int(digest(plugin)[:12], 16)}"


def _tar(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), EPOCH, 0o644
            info.uname = info.gname = "wheel"
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _gzip(data: bytes) -> bytes:
    return gzip.compress(data, mtime=EPOCH)


def gemspec_yaml(version: str, files: list[str], name: str = GEM_NAME) -> str:
    """Return the gem's metadata in the YAML form RubyGems writes."""
    listed = "".join(f"- {name}\n" for name in sorted(files))
    return (
        "--- !ruby/object:Gem::Specification\n"
        f"name: {name}\n"
        "version: !ruby/object:Gem::Version\n"
        f"  version: {version}\n"
        "platform: ruby\n"
        "authors:\n- orrery\n"
        "bindir: bin\n"
        "cert_chain: []\n"
        "date: 1980-01-02 00:00:00.000000000 Z\n"
        "dependencies: []\n"
        "description: Targets and interfaces for the spacecraft of one orrery scenario.\n"
        "executables: []\n"
        "extensions: []\n"
        "extra_rdoc_files: []\n"
        f"files:\n{listed}"
        "homepage: https://example.invalid/orrery\n"
        "licenses:\n- Apache-2.0\n"
        "metadata: {}\n"
        "rdoc_options: []\n"
        "require_paths:\n- lib\n"
        "required_ruby_version: !ruby/object:Gem::Requirement\n"
        "  requirements:\n  - - \">=\"\n    - !ruby/object:Gem::Version\n      version: '0'\n"
        "required_rubygems_version: !ruby/object:Gem::Requirement\n"
        "  requirements:\n  - - \">=\"\n    - !ruby/object:Gem::Version\n      version: '0'\n"
        "requirements: []\n"
        "rubygems_version: 3.6.9\n"
        "specification_version: 4\n"
        "summary: orrery spacecraft simulator plugin (generated)\n"
        "test_files: []\n"
    )


def build_gem(plugin: Path, out_dir: Path, name: str = GEM_NAME) -> Path:
    """Pack ``plugin`` into ``out_dir/<name>-<version>.gem`` and return its path."""
    version = gem_version(plugin)
    rels = [rel.as_posix() for rel in gem_files(plugin)]
    data = _gzip(_tar([(rel, (plugin / rel).read_bytes()) for rel in rels]))
    metadata = _gzip(gemspec_yaml(version, rels, name).encode())
    checksums = _gzip(
        (
            "---\nSHA256:\n"
            f"  metadata.gz: {hashlib.sha256(metadata).hexdigest()}\n"
            f"  data.tar.gz: {hashlib.sha256(data).hexdigest()}\n"
        ).encode()
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    gem = out_dir / f"{name}-{version}.gem"
    gem.write_bytes(
        _tar([("metadata.gz", metadata), ("data.tar.gz", data), ("checksums.yaml.gz", checksums)])
    )
    return gem


def main(argv: list[str] | None = None) -> int:
    """CLI entry: write a scenario's plugin and optionally pack its gem."""
    ap = argparse.ArgumentParser(prog="emit_plugin", description=__doc__.splitlines()[0])
    ap.add_argument("--scenario", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True, help="plugin directory to write")
    ap.add_argument("--gem", type=Path, default=None, help="also pack the gem into this dir")
    args = ap.parse_args(argv)
    try:
        vehicles = write_plugin(args.scenario, args.out)
    except (PluginError, ValueError, FileNotFoundError) as exc:
        print(f"emit_plugin: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.out}: {', '.join(v.cosmos_target for v in vehicles)}")
    if args.gem is not None:
        print(f"packed {build_gem(args.out, args.gem)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
