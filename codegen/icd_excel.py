"""icd_excel: the human-facing Interface Control Document, generated.

The same EDS database that generates the COSMOS defs and the gs_tcp routing
table generates this workbook - so the document cannot drift from the wire,
because it reads the identical resolved model. Bit positions are the model's
cumulative bit walk, never a hand-counted table; descriptions are the EDS
`shortDescription` prose the schema already carries.

Sheets:
    Read Me        provenance, regeneration command, schema digest, the
                   reading rules (bit numbering, layers, chief/deputy), and
                   the named exclusions with their reasons.
    Commands       one row per parameter, grouped by command; dispatched
                   function-code variants (the defs' own packet names)
                   follow their parent.
    Telemetry      same shape, no function code.
    Enumerations   every enumerated family (EDS <States> / value constraints
                   plus the function-code tables of dispatched interfaces)
                   with value, label, and a computed Used-By back-reference.

usage:
    uv run python -m codegen.icd_excel \
        --cfs cfs_mission/cFS \
        --mission-defs cfs_mission/mission/orrery_defs/eds \
        --out docs/ICD.xlsx
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from codegen.eds2cosmos import (
    BEACON_EXCLUSIONS,
    MODEL_DRIFT_EXCLUSIONS,
    _def_digest_view,  # the defs' own view: one schema, one fingerprint
    _fc_packet_name,
    build_eds,
    content_digest,
    mission_packets,
)
from codegen.eds_model import Eds, Item, Leaf, Packet, Padding, humanize_field

REGEN = (
    "uv run python -m codegen.icd_excel --cfs cfs_mission/cFS "
    "--mission-defs cfs_mission/mission/orrery_defs/eds --out docs/ICD.xlsx"
)


@dataclass
class ParamRow:
    """One field of one packet, positioned the way the wire positions it."""

    name: str
    dtype: str
    bits: int
    bit_start: int
    bit_end: int
    byte_offset: str  # int as text; sub-byte fields show the containing byte
    lo: str
    hi: str
    enum: str
    layer: str
    description: str


@dataclass
class PacketBlock:
    """A command or telemetry packet as the COSMOS defs present it.

    A base packet plus one block per dispatched function code that carries a
    payload - the same decomposition the defs emit as separate packets, so a
    reader holding a def and a row of this workbook see one truth.
    """

    command: str
    subsystem: str
    msgid: int
    fcn: str  # "" (telemetry / base), pinned code text for dispatched blocks
    description: str
    rows: list[ParamRow]


@dataclass
class EnumRow:
    """One value of one enumerated family, with back-references to users."""

    family: str
    value: int
    label: str
    used_by: str


def _dtype(item: Item) -> str:
    if isinstance(item, Padding):
        return "pad"
    base = {"uint": "uint", "int": "int", "float": "float", "string": "string", "binary": "block"}[
        item.cbase
    ]
    if item.bits % 8 == 0:
        # width rides the name when whole bytes (uint32, float64): the column
        # reads like the C twin it mirrors
        return base + str(item.bits) if item.cbase in ("uint", "int", "float") else base
    return f"{base}[{item.bits}b]"


def _limits(item: Item) -> tuple[str, str]:
    """The numeric bounds the defs derive from width - shown, not invented."""
    if isinstance(item, Padding) or item.bits == 0:
        return "", ""
    if item.cbase == "uint":
        return "0", str((1 << item.bits) - 1)
    if item.cbase == "int":
        return str(-(1 << (item.bits - 1))), str((1 << (item.bits - 1)) - 1)
    if item.cbase == "float":
        e = "3.4e38" if item.bits <= 32 else "1.8e308"
        return f"-{e}", e
    return "", ""


def _layer(item_bits_start: int, direction: str) -> str:
    if item_bits_start < 6 * 8:
        return "CCSDS"
    if direction == "cmd" and item_bits_start < 8 * 8:
        return "Sec Hdr"
    if direction == "tlm" and item_bits_start < 16 * 8:
        return "Sec Hdr"
    return "Payload"


def _rows(items: list[Item], direction: str) -> list[ParamRow]:
    """The cumulative bit walk: position IS the model's ordering."""
    rows: list[ParamRow] = []
    bits = 0
    for item in items:
        sub = bits % 8
        rows.append(
            ParamRow(
                name=item.name.rsplit(".", 1)[-1],
                dtype=_dtype(item),
                bits=item.bits,
                bit_start=bits,
                bit_end=bits + item.bits - 1,
                byte_offset=str(bits // 8) if sub == 0 else f"{bits // 8} ({sub}..)",
                lo=_limits(item)[0],
                hi=_limits(item)[1],
                enum="",  # family names arrive with the block context, below
                layer=_layer(bits, direction),
                description=(
                    item.description or humanize_field(item.name)
                    if isinstance(item, Leaf)
                    else "alignment padding"
                ),
            )
        )
        bits += item.bits
    return rows


def build_icd_data(
    packets: list[Packet],
) -> tuple[list[PacketBlock], list[PacketBlock], list[EnumRow]]:
    """Pure data view of the workbook - what the tests grade, write-only below."""
    commands: list[PacketBlock] = []
    telemetry: list[PacketBlock] = []
    enums: dict[tuple[str, int], tuple[str, set[str]]] = {}  # (family, v) -> label, users

    def note_enum(family: str, states: dict[int, str], used_by: str) -> None:
        for value, label in states.items():
            seen = enums.setdefault((family, value), (label, set()))
            seen[1].add(used_by)

    def tag(rows: list[ParamRow], items: list[Item], pkt: Packet, command: str) -> None:
        """Attach enum family names once the block's command name is known."""
        for row, item in zip(rows, items, strict=True):
            if isinstance(item, Leaf) and item.states:
                row.enum = f"{pkt.name}.{row.name}"
                note_enum(row.enum, item.states, command)

    for pkt in sorted(packets, key=lambda p: (p.target_app, p.name)):
        fc_enum = f"{pkt.name}.FunctionCode"
        base_rows = _rows(pkt.items, pkt.direction)
        tag(base_rows, pkt.items, pkt, pkt.name)
        if pkt.direction == "cmd" and pkt.function_codes:
            for row in base_rows:
                if row.name == "FunctionCode":
                    row.enum = fc_enum
                    codes = {code: name for name, code in pkt.function_codes.items()}
                    note_enum(fc_enum, codes, pkt.name)
                    row.description = row.description or "dispatch function code"

        block = PacketBlock(
            command=pkt.name,
            subsystem=pkt.target_app,
            msgid=pkt.msgid,
            fcn="",
            description=pkt.description,
            rows=base_rows,
        )
        (commands if pkt.direction == "cmd" else telemetry).append(block)

        if pkt.direction != "cmd":
            continue
        for fc_name in sorted(pkt.subtype_payloads):
            payload = pkt.subtype_payloads[fc_name]
            if not payload:
                continue  # the defs emit a packet only where there is a payload
            sub_items = [*pkt.items, *payload]
            sub_rows = _rows(sub_items, "cmd")
            name = _fc_packet_name(pkt.name, fc_name)
            tag(sub_rows, sub_items, pkt, name)
            for row in sub_rows:
                if row.name == "FunctionCode":
                    row.enum = fc_enum
                    fc = pkt.function_codes[fc_name]
                    row.description = f"pinned to {fc} = {fc_name} (dispatch of {pkt.name})"
            commands.append(
                PacketBlock(
                    command=name,
                    subsystem=pkt.target_app,
                    msgid=pkt.msgid,
                    fcn=str(pkt.function_codes[fc_name]),
                    description=f"{pkt.description} - {fc_name}",
                    rows=sub_rows,
                )
            )

    enum_rows = [
        EnumRow(family=f, value=v, label=lab, used_by=", ".join(sorted(used)))
        for (f, v), (lab, used) in enums.items()
    ]
    enum_rows.sort(key=lambda r: (r.family, r.value))
    return commands, telemetry, enum_rows


# ---------------------------------------------------------------- rendering


HEAD_COLS = [
    "Command",
    "MsgId",
    "Subsystem",
    "Layer",
    "Parameter",
    "Type",
    "Bits",
    "Bit Start",
    "Bit End",
    "Byte Offset",
    "Min",
    "Max",
    "Enum",
    "Description",
]
WIDTHS = [26, 9, 11, 9, 22, 10, 10, 9, 9, 12, 12, 12, 30, 62]  # one per HEAD_COLS


def _readme_lines(
    commands: list[PacketBlock], telemetry: list[PacketBlock], enums: list[EnumRow], digest: str
) -> list[tuple[bool, str]]:
    """The front page: provenance, counts, and the reading rules (flag=True bold)."""
    dispatched = sum(1 for b in commands if b.fcn != "")
    lines = [
        (True, "Interface Control Document - rittersat/orrery fleet (GENERATED: do not edit)"),
        (False, ""),
        (False, "This workbook is rendered from the same resolved EDS database that"),
        (False, "generates the COSMOS cmd/tlm defs and the gs_tcp routing table:"),
        (False, "identical model, identical bit walk - the document cannot drift from"),
        (False, "the wire. Descriptions are the EDS shortDescription prose - the entry's"),
        (False, "own sentence, else the sentence its type carries; a field the schema"),
        (False, "leaves silent is named in plain words (its identifier, lowercased),"),
        (False, "never a shrug about how the file was generated."),
        (False, ""),
        (False, f"Regenerate:  {REGEN}"),
        (False, f"Schema digest: {digest}  (matches the AUTO-GENERATED header of the defs)"),
        (False, ""),
        (False, "Coverage:"),
        (
            False,
            f"    {len(commands)} command blocks "
            f"({len(commands) - dispatched} packets + {dispatched} dispatched "
            f"function-code variants)",
        ),
        (False, f"    {len(telemetry)} telemetry packets"),
        (False, f"    {len(enums)} enumerated values"),
        (False, ""),
        (False, "Reading laws:"),
        (False, "    Bit Start/End count from the packet start; bit 0 is the first"),
        (False, "    transmitted bit of the primary header; BOTH ends inclusive"),
        (False, "    (a uint16 at bits 16..31 occupies bytes 2-3)."),
        (False, "    Byte Offset is the field's first byte; sub-byte fields show the"),
        (False, "    containing byte."),
        (False, "    Layer: CCSDS = the 6-byte primary header; Sec Hdr = the cFS"),
        (False, "    secondary header (commands: FunctionCode + Checksum, bytes 6-7;"),
        (False, "    telemetry: its sec header through the alignment pad). Payload"),
        (False, "    starts at byte 8 on commands and byte 16 on telemetry."),
        (False, "    Endianness: headers big-endian (wire order), payload fields"),
        (False, "    target-native little-endian - as the defs state per parameter."),
        (False, "    Chief and deputy fly IDENTICAL MsgIds; the COSMOS target"),
        (False, "    (SAT_CHIEF / SAT_DEPUTY), not the packet, picks the bird."),
        (False, ""),
        (False, "Not documented here, deliberately - the same exclusions the defs make:"),
    ]
    for name, why in {**MODEL_DRIFT_EXCLUSIONS, **BEACON_EXCLUSIONS}.items():
        lines.append((False, f"    {name}: {why}"))
    return lines


def write_xlsx(
    path: Path,
    commands: list[PacketBlock],
    telemetry: list[PacketBlock],
    enums: list[EnumRow],
    digest: str,
) -> None:
    """Render the data view with xlsxwriter; deterministic bytes for data."""
    import xlsxwriter

    wb = xlsxwriter.Workbook(str(path))
    fmt = {
        "title": wb.add_format({"bold": True, "font_size": 15}),
        "head": wb.add_format(
            {
                "bold": True,
                "bg_color": "#D9D9D9",
                "border": 1,
                "text_wrap": True,
                "valign": "vcenter",
            }
        ),
        "group": wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1}),
        "group_desc": wb.add_format(
            {"bold": True, "bg_color": "#DDEBF7", "border": 1, "text_wrap": True}
        ),
        "text": wb.add_format({"border": 1, "text_wrap": True, "valign": "top"}),
        "num": wb.add_format({"border": 1, "valign": "top"}),
        "hex": wb.add_format({"border": 1, "font_name": "Consolas", "valign": "top"}),
    }

    readme = wb.add_worksheet("Read Me")
    readme.set_column("A:A", 100)
    for r, (bold, text) in enumerate(_readme_lines(commands, telemetry, enums, digest)):
        readme.write(r, 0, text, fmt["title"] if bold and r == 0 else None)

    def sheet(name: str, blocks: list[PacketBlock], with_fc: bool) -> None:
        ws = wb.add_worksheet(name)
        cols = HEAD_COLS[:3] + (["FC"] if with_fc else []) + HEAD_COLS[3:]
        widths = WIDTHS[:3] + ([6] if with_fc else []) + WIDTHS[3:]
        for i, w in enumerate(widths):
            ws.set_column(i, i, w)
        ws.set_row(0, 24)
        for c, title in enumerate(cols):
            if c == 0 and not with_fc:
                title = "Packet"  # a telemetry row is not a command
            ws.write(0, c, title, fmt["head"])
        ws.freeze_panes(1, 0)
        ws.autofilter(0, 0, 1, len(cols) - 1)
        r = 1
        for blk in blocks:
            prefix = [blk.command, f"0x{blk.msgid:04X}", blk.subsystem]
            if with_fc:
                prefix.append("-")
            ws.write_row(r, 0, prefix + [""] * (len(cols) - len(prefix) - 1), fmt["group"])
            ws.write(r, len(cols) - 1, blk.description, fmt["group_desc"])
            r += 1
            for row in blk.rows:
                cells: list[str | int] = [blk.command, f"0x{blk.msgid:04X}", blk.subsystem]
                if with_fc:
                    cells.append(blk.fcn or "*")
                cells += [
                    row.layer,
                    row.name,
                    row.dtype,
                    row.bits,
                    row.bit_start,
                    row.bit_end,
                    row.byte_offset,
                    row.lo,
                    row.hi,
                    row.enum,
                    row.description,
                ]
                for c, value in enumerate(cells):
                    style = (
                        fmt["hex"]
                        if c == 1
                        else fmt["num"]
                        if isinstance(value, int)
                        else fmt["text"]
                    )
                    ws.write(r, c, value, style)
                r += 1

    sheet("Commands", commands, with_fc=True)
    sheet("Telemetry", telemetry, with_fc=False)

    ws = wb.add_worksheet("Enumerations")
    for c, (title, w) in enumerate(
        [("Enum family", 34), ("Value", 8), ("Label", 24), ("Used by", 70)]
    ):
        ws.set_column(c, c, w)
        ws.write(0, c, title, fmt["head"])
    ws.freeze_panes(1, 0)
    ws.autofilter(0, 0, 1, 3)
    for r, row in enumerate(enums, start=1):
        ws.write_row(r, 0, [row.family, row.value, row.label, row.used_by], fmt["text"])

    wb.close()


def main(argv: list[str] | None = None) -> int:
    """Render the workbook straight from the resolved schema - no hand numbers."""
    ap = argparse.ArgumentParser(description="generate the human-facing ICD workbook")
    ap.add_argument("--cfs", type=Path, required=True, help="cFS checkout root")
    ap.add_argument("--mission-defs", type=Path, required=True, help="mission EDS define dir")
    ap.add_argument("--out", type=Path, required=True, help="xlsx to write")
    args = ap.parse_args(argv)

    eds: Eds = build_eds(args.cfs, args.mission_defs)
    packets = mission_packets(eds.packets())
    commands, telemetry, enums = build_icd_data(packets)
    digest = content_digest(_def_digest_view(p) for p in packets)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_xlsx(args.out, commands, telemetry, enums, digest)
    print(
        f"ICD: {len(commands)} command blocks, {len(telemetry)} telemetry, "
        f"{len(enums)} enum values -> {args.out} (schema {digest})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
