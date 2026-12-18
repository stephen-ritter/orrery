"""eds2cosmos: generate COSMOS cmd/tlm definitions and the gs_tcp MsgId table.

Input  : the EDS XML of the pinned cFS checkout plus the mission define files
         (topic IDs).
Output : OpenC3 ``.txt`` command/telemetry definitions for the SAT_CHIEF target
         and a C header (MsgId subscription table) for the generic ``gs_tcp``
         gateway app. Regenerate after any cFS bump; never hand-edit output.

usage:
    uv run python -m codegen.eds2cosmos \
        --cfs cfs_mission/cFS \
        --mission-defs cfs_mission/mission/orrery_defs/eds \
        --out-cosmos cosmos_plugin/cmd_tlm \
        --out-c cfs_mission/mission/apps/gs_tcp/fsw/src/rs_mid_table.h
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from codegen.eds_model import Eds, Item, Packet, Padding, humanize_field, load_eds
from codegen.eds_sources import mission_app_xml_files
from codegen.emit_commands import Hazards, registry_hazards
from codegen.emit_limits import StateColors, state_colors
from sim.crosslinks import SINK_MID, relay_slot_names

TARGET = "SAT_CHIEF"


def content_digest(nodes: Iterable[Any]) -> str:
    """Return a digest of the inputs a generated file was built from.

    Byte-stable across runs, so regeneration reproduces committed output exactly;
    a changed digest means the wire schema changed.
    """
    digest = hashlib.sha256()
    for node in nodes:
        if isinstance(node, str):  # pre-serialized fingerprint (see _def_digest_view)
            digest.update(node.encode())
        else:
            payload = asdict(node) if is_dataclass(node) else repr(node)
            digest.update(json.dumps(payload, sort_keys=True, default=str).encode())
        digest.update(b"\0")
    return digest.hexdigest()[:8]


def _cosmos_name(path: str) -> str:
    """Last path segment, upper snake case (C/HK.HkTlm_Payload.X -> X)."""
    leaf = path.rsplit(".", 1)[-1]
    out = []
    for i, ch in enumerate(leaf):
        if ch.isupper() and i and not leaf[i - 1].isupper() and leaf[i - 1] != "_":
            out.append("_")
        out.append(ch.upper())
    name = "".join(out)
    while "__" in name:  # COSMOS forbids double underscores
        name = name.replace("__", "_")
    return name.rstrip("_")


def _emit_item(
    item: Item,
    seen: set[str],
    is_cmd: bool,
    colors: Mapping[str, Mapping[str, str]] | None = None,
    hazards: Mapping[str, Mapping[str, str]] | None = None,
) -> list[str]:
    """Return one item's def lines.

    ``colors`` maps item name to state colours (telemetry only); ``hazards`` maps parameter
    name to its hazardous states and their reasons (commands only).
    """
    base = _cosmos_name(item.name)
    name = base
    suffix = 2
    while name in seen:
        name = f"{base}_{suffix}"
        suffix += 1
    seen.add(name)
    # EDS description (entry, then type), else the humanized field name.
    # Descriptions are double-quoted in defs, so inner quotes become single.
    desc = (
        "alignment padding"
        if isinstance(item, Padding)
        else (item.description or humanize_field(item.name))
    ).replace('"', "'")
    # v6 arity: ITEM takes [desc][endian]; PARAMETER (numeric) takes
    # min max default [desc][endian] -- nil selects the defaults.
    if isinstance(item, Padding):
        kind, cbase = "UINT", "uint"
    else:
        kind = {
            "uint": "UINT",
            "int": "INT",
            "float": "FLOAT",
            "string": "STRING",
            "binary": "BLOCK",
        }[item.cbase]
        cbase = item.cbase
    # Non-header items are little-endian C struct fields; padding, strings,
    # binary and sub-byte fields carry no endianness.
    le = (
        not isinstance(item, Padding)
        and cbase not in ("binary", "string")
        and not getattr(item, "big_endian", False)
    )
    if is_cmd:
        kw = "APPEND_PARAMETER"
        if kind in ("UINT", "INT", "FLOAT"):
            # v6 requires explicit min/max/default for numeric parameters
            if kind == "UINT":
                lo, hi = 0, (1 << item.bits) - 1
            elif kind == "INT":
                lo, hi = -(1 << (item.bits - 1)), (1 << (item.bits - 1)) - 1
            else:
                lo, hi = (
                    "-3.4e38" if item.bits <= 32 else "-1.8e308",
                    "3.4e38" if item.bits <= 32 else "1.8e308",
                )
            states = getattr(item, "states", {})
            dflt = 0 if not states or 0 in states else min(states)
            tail = f'{kind} {lo} {hi} {dflt} "{desc}"'
        else:
            # STRING and BLOCK take a default before the description; an empty
            # one fits any width, where a missing one makes the description it.
            tail = f'{kind} "" "{desc}"'
    else:
        kw = "APPEND_ITEM"
        tail = f'{kind} "{desc}"'
    if le:
        tail += " LITTLE_ENDIAN"
    lines = [f"  {kw} {name} {item.bits} {tail}"]
    painted = (colors or {}).get(name, {}) if not is_cmd else {}
    risky = (hazards or {}).get(name, {}) if is_cmd else {}
    for value, state in sorted(getattr(item, "states", {}).items()):
        tail = f" {painted[state]}" if state in painted else ""
        if state in risky:
            tail = f' HAZARDOUS "{risky[state]}"'
        lines.append(f'      STATE "{state}" {value}{tail}')
    return lines


def _param_hazards(hazards: Hazards | None, packet: str) -> dict[str, Mapping[str, str]]:
    """Return {parameter: {state: reason}} for one command."""
    if hazards is None:
        return {}
    return {param: states for (pkt, param), states in hazards.states.items() if pkt == packet}


def _function_hazards(hazards: Hazards | None, pkt: Packet) -> dict[str, str]:
    """Return {function: reason} for a function-code command, its subtypes' marks included."""
    if hazards is None:
        return {}
    out = dict(hazards.states.get((pkt.name, "FUNCCODE"), {}))
    for fc_name in pkt.function_codes:
        reason = hazards.packet(_fc_packet_name(pkt.name, fc_name))
        if reason is not None and fc_name in pkt.subtype_payloads:
            out.setdefault(fc_name, reason)
    return out


def _emit_packet_lines(
    pkt: Packet,
    target: str = TARGET,
    colors: StateColors | None = None,
    hazards: Hazards | None = None,
) -> list[str]:
    """Return OpenC3 def lines for a packet's flattened EDS items.

    The first 16 header bits become the PKTID id field; FunctionCode becomes
    the command ID parameter. ``colors`` paints telemetry states (registry/limits.toml);
    ``hazards`` marks critical commands (registry/commands.toml).
    """
    painted = {item: c for (packet, item), c in (colors or {}).items() if packet == pkt.name}
    is_cmd = pkt.direction == "cmd"
    if len(pkt.items) < 3 or sum(i.bits for i in pkt.items[:3]) != 16:
        raise ValueError(f"{pkt.name}: unexpected CCSDS primary layout")
    mid_note = f"CCSDS packet ID (=MsgId 0x{pkt.msgid:04X})"
    lines = [
        f'{"COMMAND" if is_cmd else "TELEMETRY"} {target} {pkt.name} BIG_ENDIAN "{pkt.description}"'
    ]
    reason = hazards.packet(pkt.name) if is_cmd and hazards is not None else None
    if reason is not None:
        lines.append(f'  HAZARDOUS "{reason}"')
    risky_fcs = _function_hazards(hazards, pkt) if is_cmd else {}
    risky_params = _param_hazards(hazards, pkt.name) if is_cmd else {}
    # v6: TELEMETRY uses ID_ITEM, COMMAND uses ID_PARAMETER; both pin the
    # packet id to the exact MsgId so stream classification is unambiguous.
    if is_cmd:
        lines.append(f'  APPEND_ID_PARAMETER PKTID 16 UINT 0 65535 {pkt.msgid} "{mid_note}"')
    else:
        lines.append(f'  APPEND_ID_ITEM PKTID 16 UINT {pkt.msgid} "{mid_note}"')
    seen = {"PKTID"}
    for item in pkt.items[3:]:
        leaf_name = item.name.rsplit(".", 1)[-1]
        if is_cmd and leaf_name == "FunctionCode":
            lines.append('  APPEND_ID_PARAMETER FUNCCODE 8 UINT 0 255 0 "command function code"')
            for name, code in sorted(pkt.function_codes.items(), key=lambda kv: kv[1]):
                risky = f' HAZARDOUS "{risky_fcs[name]}"' if name in risky_fcs else ""
                lines.append(f'    STATE "{name}" {code}{risky}')
            seen.add("FUNCCODE")
            continue
        emitted = _emit_item(item, seen, is_cmd, painted, risky_params)
        if is_cmd and leaf_name == "SeqFlag":
            emitted.insert(1, "      DEFAULT_VALUE 1")  # unsegmented
        lines.extend(emitted)
    return lines


def _def_digest_view(pkt: Packet) -> str:
    """Return the packet fields the COSMOS defs encode, for the digest.

    Excludes subtype_payloads, which the flat command defs do not contain.
    """
    view = {k: v for k, v in asdict(pkt).items() if k != "subtype_payloads"}
    return json.dumps(view, sort_keys=True, default=str)


def _fc_packet_name(pkt_name: str, fc_name: str) -> str:
    """Return the dictionary name of a dispatched command (SC_CMD.StartAtsCmd -> SC_START_ATS)."""
    base = pkt_name[:-4] if pkt_name.endswith("_CMD") else pkt_name
    snake = (
        re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", fc_name)
        .upper()
        .removesuffix("_CMD")
    )
    return f"{base}_{snake}"


def _emit_subtype_lines(
    pkt: Packet, fc_name: str, target: str = TARGET, hazards: Hazards | None = None
) -> list[str]:
    """Emit one COMMAND packet per dispatched function code.

    Each has the parent's header, FUNCCODE fixed to that code, and that code's payload.
    """
    leaves = pkt.subtype_payloads[fc_name]
    fc = pkt.function_codes[fc_name]
    name = _fc_packet_name(pkt.name, fc_name)
    mid_note = f"CCSDS packet ID (=MsgId 0x{pkt.msgid:04X})"
    lines = [
        f'COMMAND {target} {name} BIG_ENDIAN "{pkt.description} - {fc_name}"',
        f'  APPEND_ID_PARAMETER PKTID 16 UINT 0 65535 {pkt.msgid} "{mid_note}"',
    ]
    reason = hazards.packet(name) if hazards is not None else None
    if reason is not None:
        lines.insert(1, f'  HAZARDOUS "{reason}"')
    risky_params = _param_hazards(hazards, name)
    seen = {"PKTID", "FUNCCODE"}
    for item in pkt.items[3:]:
        leaf_name = item.name.rsplit(".", 1)[-1]
        if leaf_name == "FunctionCode":
            dflt_desc = f"dispatch function code ({fc_name})"
            lines.append(f'  APPEND_ID_PARAMETER FUNCCODE 8 UINT 0 255 {fc} "{dflt_desc}"')
            lines.append(f'      STATE "{fc_name}" {fc}')
            continue
        emitted = _emit_item(item, seen, True)
        if leaf_name == "SeqFlag":
            emitted.insert(1, "      DEFAULT_VALUE 1")  # unsegmented
        lines.extend(emitted)
    for item in leaves:
        lines.extend(_emit_item(item, seen, True, None, risky_params))
    return lines


def emit_cosmos(
    packets: list[Packet],
    target: str = TARGET,
    colors: StateColors | None = None,
    hazards: Hazards | None = None,
) -> tuple[str, str]:
    """Return (cmd_defs_text, tlm_defs_text); target is the COSMOS target name.

    Only the target name and file names differ between vehicles. State colours
    default to registry/limits.toml, hazardous commands to registry/commands.toml.
    """
    colors = state_colors() if colors is None else colors
    hazards = registry_hazards() if hazards is None else hazards
    header = (
        f"# AUTO-GENERATED by codegen/eds2cosmos from cFS EDS "
        f"content {content_digest(_def_digest_view(p) for p in packets)} - DO NOT EDIT\n"
    )
    cmd_chunks, tlm_chunks = [header], [header]
    for pkt in sorted(packets, key=lambda p: (p.target_app, p.name)):
        lines = _emit_packet_lines(pkt, target, colors, hazards)
        (cmd_chunks if pkt.direction == "cmd" else tlm_chunks).append("\n".join(lines))
        if pkt.direction == "cmd":
            for fc_name in sorted(pkt.subtype_payloads):
                if pkt.subtype_payloads[fc_name]:
                    cmd_chunks.append("\n".join(_emit_subtype_lines(pkt, fc_name, target, hazards)))
    return "\n\n".join(cmd_chunks) + "\n", "\n\n".join(tlm_chunks) + "\n"


# Packets whose cFS EDS XML does not match the runtime (CFE_EDS_ENABLED=false)
# layout. Excluded from both the ground defs and the downlink subscription.
# Remove an entry once upstream fixes the XML.
MODEL_DRIFT_EXCLUSIONS = {
    "CF_HK_TLM": "CF EDS XML does not match the default (non-EDS) CF_HkPacket "
    "layout: modeled 94 B vs 184 B observed on the wire (QueueIdx/counter drift)",
}

# Bus-internal packets that never go to the ground. They have no defs either,
# so a leak onto the downlink shows up in COSMOS as UNKNOWN.
TLM_EXCLUSIONS = {
    "BSK_LINK_STEP_ACK_TLM": "lockstep barrier ack (fcs -> bsk_link -> sim): bus-internal",
    "BSK_LINK_EQUIPMENT_STATE_TLM": (
        "equipment report (bsk_link -> obc_hk): bus-internal, the operator reads OBC_HK's mirror"
    ),
}


def mission_packets(packets: Iterable[Packet]) -> list[Packet]:
    """Return all packets minus the drift and bus-internal exclusions."""
    drop = MODEL_DRIFT_EXCLUSIONS.keys() | TLM_EXCLUSIONS.keys()
    return [p for p in packets if p.name not in drop]


def woken_app_names(scenario: Path, vehicle: str) -> set[str]:
    """Return the vehicle's app list from the startup-script generator."""
    from codegen.emit_startup import load_apps, select_apps
    from sim.parts import load_registry

    apps, parts = load_apps(), load_registry()
    return {row.name for row in select_apps(apps, parts, scenario, vehicle)}


def scope_packets(packets: Iterable[Packet], woken: set[str]) -> list[Packet]:
    """Return the packets of apps this vehicle boots, plus all CFE_* core packets.

    A package that no app claims is an error (docs/what_the_scenario_rules.md).
    """
    from codegen.emit_startup import StartupTableError, load_apps

    owner: dict[str, str] = {}
    for row in load_apps():
        for pkg in row.eds_packages:
            owner[pkg] = row.name
    scoped: list[Packet] = []
    orphan: list[str] = []
    for pkt in packets:
        if pkt.target_app.startswith("CFE_"):
            scoped.append(pkt)
            continue
        app = owner.get(pkt.target_app)
        if app is None:
            if pkt.target_app not in orphan:
                orphan.append(pkt.target_app)
        elif app in woken:
            scoped.append(pkt)
    if orphan:
        raise StartupTableError(
            f"packets with no owning app in registry/apps.toml (eds_packages): {orphan}"
        )
    return scoped


def emit_c_table(packets: list[Packet], cfs_sha: str) -> str:
    """Return the gs_tcp MsgId subscription table header (telemetry only).

    Commands are not subscribed, so scheduler wake-ups never reach the downlink.
    """
    tlms = [pkt for pkt in packets if pkt.direction == "tlm"]
    lines = [
        "/* AUTO-GENERATED by codegen/eds2cosmos from cFS EDS - DO NOT EDIT. */",
        f"/* cFS rev: {cfs_sha} */",
        "#ifndef RS_MID_TABLE_H",
        "#define RS_MID_TABLE_H",
        "",
        "#include <common_types.h>",
        "",
        "typedef struct {",
        "    uint16     MsgId;",
        "    const char *Name;",
        "} RsMidEntry_t;",
        "",
        "/* Every SB *telemetry* message the ground knows how to interpret;",
        " * gs_tcp subscribes to all of them and streams raw packets on the",
        " * downlink. Command MsgIds are excluded: they are not telemetry. */",
        "static const RsMidEntry_t ORRERY_MID_TABLE[] = {",
    ]
    for pkt in sorted(tlms, key=lambda p: p.msgid):
        lines.append(f'    {{0x{pkt.msgid:04X}, "{pkt.name}"}},')
    relays = relay_slot_names()
    taken = {pkt.msgid for pkt in tlms} & ({mid for mid, _ in relays} | {SINK_MID})
    if taken:
        raise SystemExit(f"eds2cosmos: EDS telemetry uses crosslink relay ids {sorted(taken)}")
    lines.append(
        "    /* Crosslink relay slots: a receiver's SBN republishes relayed packets here. */"
    )
    lines += [f'    {{0x{mid:04X}, "{name}"}},' for mid, name in relays]
    lines += [
        "};",
        "",
        f"#define ORRERY_MID_COUNT {len(tlms) + len(relays)}",
        "",
        "#endif /* RS_MID_TABLE_H */",
        "",
    ]
    return "\n".join(lines)


def command_dictionary(packets: list[Packet]) -> dict[tuple[int, int], tuple[str, int]]:
    """Return the command dictionary: (MsgId, Fc) -> (name, payload bytes).

    sim/ats_compose validates ATS entries against it. FC-dispatched packets have
    one row per subtype at that subtype's payload length (SC StartAtsCmd is 4
    bytes); other packets have one row at FC 0.
    """
    cmds = [pkt for pkt in packets if pkt.direction == "cmd"]
    rows: dict[tuple[int, int], tuple[str, int]] = {}
    for pkt in cmds:
        base_payload = pkt.total_bytes() - 8  # primary(6) + FC + checksum
        # FC-dispatched subtypes are named PKT.Subtype; other packets use their own name.
        codes = (
            {f"{pkt.name}.{name}": fc for name, fc in pkt.function_codes.items()}
            if pkt.function_codes
            else {pkt.name: 0}
        )
        for name, fc in codes.items():
            subtype = name.partition(".")[2]
            sub = pkt.subtype_payloads.get(subtype)
            if sub:
                payload_bits = sum(i.bits for i in sub)
                if payload_bits % 8:
                    raise ValueError(f"{name}: subtype payload not byte aligned")
                payload_bytes = payload_bits // 8
            else:
                payload_bytes = base_payload
            key = (pkt.msgid, fc)
            if key in rows:
                raise ValueError(f"duplicate schedulable row {key}: {rows[key]} vs {pkt.name}")
            rows[key] = (name, payload_bytes)
    return rows


def _cfs_sha(cfs: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(cfs), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def build_eds(cfs: Path, mission_defs: Path) -> Eds:
    """Load the checkout EDS plus mission define XMLs."""
    if not cfs.is_dir():
        raise SystemExit(
            f"cFS core absent at {cfs}: an empty EDS tree is not an empty world - "
            "fetch the pinned core first (scripts/fetch_cfs.sh)"
        )
    mission_files = sorted(mission_defs.glob("*.xml"))
    if not mission_files:
        raise SystemExit(f"no mission define XMLs under {mission_defs}")
    # mission/apps/<APP>/eds packages override core packages of the same name.
    return load_eds(cfs, mission_files, extra_files=mission_app_xml_files())


# ---------------------------------------------------------------------------
# Truth stream: the BSK_LINK truth containers have no TopicId, so they never
# exist in cFS. Their COSMOS defs use a 4-byte ground header whose id the
# truth gateway sets from the ZMQ topic.
TRUTH_CONTAINER = "BSK_LINK/TruthState"
TRUTH_CONTACT_CONTAINER = "BSK_LINK/ContactState"
TRUTH_LINK_CONTAINER = "BSK_LINK/LinkState"
TRUTH_PKG = "BSK_LINK"
TRUTH_PACKET_ID = 1  # truth state
TRUTH_CONTACT_PACKET_ID = 2  # ground contact state
TRUTH_LINK_PACKET_ID = 3  # link emulator state
TRUTH_XLINK_CONTAINER = "BSK_LINK/CrosslinkState"
TRUTH_XLINK_PACKET_ID = 4  # crosslink state, on the transmitter's stream
TRUTH_HEADER_BYTES = 4


def _emit_truth_packet(
    items: list[Item], target: str, packet: str, packet_id: int, blurb: str
) -> list[str]:
    """Return one TRUTH-target TELEMETRY block: ground header plus EDS payload."""
    lines = [
        f'TELEMETRY {target} {packet} BIG_ENDIAN "{blurb}"',
        f"  APPEND_ID_ITEM PACKET_ID 8 UINT {packet_id} "
        '"ground truth stream packet id (ground-owned framing, not CCSDS)"',
        '  APPEND_ITEM HEADER_RESERVED 8 UINT "zero on the wire"',
        '  APPEND_ITEM PACKET_LENGTH 16 UINT "octets following this header (total = field + 4)"',
    ]
    seen = {"PACKET_ID", "HEADER_RESERVED", "PACKET_LENGTH"}
    for item in items:
        lines.extend(_emit_item(item, seen, is_cmd=False))
    return lines


def emit_cosmos_truth(
    items: list[Item],
    target: str,
    contact_items: list[Item],
    link_items: list[Item],
    xlink_items: list[Item] | None = None,
) -> str:
    """Return the tlm defs text for a vehicle's TRUTH target (no cmd defs).

    The truth target has no commands, so COSMOS rejects any command attempt.
    """
    lines = [
        f"# AUTO-GENERATED by codegen/eds2cosmos from cFS EDS "
        f"content {content_digest(items + contact_items + link_items + (xlink_items or []))} "
        "- DO NOT EDIT",
        "",
    ]
    lines += _emit_truth_packet(
        items,
        target,
        "TRUTH_STATE_TLM",
        TRUTH_PACKET_ID,
        "ideal navigators truth at one sim instant - ground-only stream "
        "(provenance boundary: never on cFS)",
    )
    lines.append("")
    lines += _emit_truth_packet(
        contact_items,
        target,
        "CONTACT_STATE_TLM",
        TRUTH_CONTACT_PACKET_ID,
        "ground access result at one sim instant - union across referenced "
        "stations, ground-only stream (provenance: never on cFS)",
    )
    lines.append("")
    lines += _emit_truth_packet(
        link_items,
        target,
        "LINK_STATE_TLM",
        TRUTH_LINK_PACKET_ID,
        "the ground link emulator's state: instructor mode, each direction open "
        "or closed, frame counts - ground-only stream (provenance: never on cFS)",
    )
    if xlink_items:
        lines.append("")
        lines += _emit_truth_packet(
            xlink_items,
            target,
            "CROSSLINK_STATE_TLM",
            TRUTH_XLINK_PACKET_ID,
            "one crosslink this spacecraft transmits on: geometry, instructor mode, "
            "message counts - ground-only stream (provenance: never on cFS)",
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """CLI entry."""
    ap = argparse.ArgumentParser(prog="eds2cosmos", description=__doc__.splitlines()[0])
    ap.add_argument("--cfs", type=Path, required=True, help="pinned cFS checkout")
    ap.add_argument("--mission-defs", type=Path, required=True, help="dir with topic-id XMLs")
    ap.add_argument("--out-cosmos", type=Path, help="dir for cmd/tlm .txt files")
    ap.add_argument("--out-c", type=Path, help="path for gs_tcp rs_mid_table.h")
    ap.add_argument("--target", default=TARGET, help=f"COSMOS target name (default {TARGET})")
    ap.add_argument(
        "--scope-scenario",
        type=Path,
        help="cut the defs to one vehicle's wake list (with --scope-vehicle): "
        "no command for an app that vehicle never wakes",
    )
    ap.add_argument("--scope-vehicle", help="vehicle name within --scope-scenario")
    ap.add_argument(
        "--emit-truth",
        action="store_true",
        help="emit the truth target's tlm defs (from BSK_LINK/TruthState) instead of flight defs",
    )
    args = ap.parse_args(argv)

    eds = build_eds(args.cfs, args.mission_defs)
    if args.emit_truth:
        truth_items = eds.leaf(TRUTH_CONTAINER, TRUTH_PKG)
        contact_items = eds.leaf(TRUTH_CONTACT_CONTAINER, TRUTH_PKG)
        link_items = eds.leaf(TRUTH_LINK_CONTAINER, TRUTH_PKG)
        text = emit_cosmos_truth(
            truth_items,
            target=args.target,
            contact_items=contact_items,
            link_items=link_items,
            xlink_items=eds.leaf(TRUTH_XLINK_CONTAINER, TRUTH_PKG),
        )
        if args.out_cosmos:
            args.out_cosmos.mkdir(parents=True, exist_ok=True)
            (args.out_cosmos / f"{args.target.lower()}_tlm_def.txt").write_text(text)
        print(f"truth defs: 4 tlm / 0 cmd for {args.target}")
        for warning in eds.warnings:
            print("WARN:", warning, file=sys.stderr)
        return 0

    all_packets = eds.packets()
    packets = mission_packets(all_packets)
    if args.scope_scenario or args.scope_vehicle:
        if not (args.scope_scenario and args.scope_vehicle):
            print(
                "eds2cosmos: --scope-scenario and --scope-vehicle come as a pair", file=sys.stderr
            )
            return 2
        from codegen.emit_startup import StartupTableError
        from sim.fleet import sat_target

        if not args.out_cosmos:
            print("eds2cosmos: a scoped emission needs --out-cosmos", file=sys.stderr)
            return 2
        try:
            woken = woken_app_names(args.scope_scenario, args.scope_vehicle)
            packets = scope_packets(packets, woken)
        except StartupTableError as exc:
            print(f"eds2cosmos: {exc}", file=sys.stderr)
            return 1
        args.target = sat_target(args.scope_vehicle)
    for p in all_packets:
        if p.name in MODEL_DRIFT_EXCLUSIONS:
            print(f"EXCLUDED {p.name}: {MODEL_DRIFT_EXCLUSIONS[p.name]}", file=sys.stderr)
        if p.name in TLM_EXCLUSIONS:
            print(f"EXCLUDED {p.name}: {TLM_EXCLUSIONS[p.name]}", file=sys.stderr)
    n_tlm = sum(1 for p in packets if p.direction == "tlm")
    n_cmd = len(packets) - n_tlm
    cmd_text, tlm_text = emit_cosmos(packets, target=args.target)

    if args.out_cosmos:
        args.out_cosmos.mkdir(parents=True, exist_ok=True)
        stem = args.target.lower()
        (args.out_cosmos / f"{stem}_cmd_def.txt").write_text(cmd_text)
        (args.out_cosmos / f"{stem}_tlm_def.txt").write_text(tlm_text)
    if args.out_c:
        args.out_c.parent.mkdir(parents=True, exist_ok=True)
        args.out_c.write_text(emit_c_table(packets, _cfs_sha(args.cfs)))

    print(f"packets: {n_tlm} tlm / {n_cmd} cmd")
    for warning in eds.warnings:
        print("WARN:", warning, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
