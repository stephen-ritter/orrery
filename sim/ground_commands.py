"""Ground commands by EDS name: look up a command packet, check a function code, pack its fields.

The world packs scenario and instructor uplinks with these; plan time checks a scenario's
``[[events]]`` uplinks with the same rules, so a misnamed packet, function code or field is
refused before the run flies.
"""

from __future__ import annotations

import dataclasses
import re
import struct
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from sim.ground_probe import CFS, MISSION_DEFS

if TYPE_CHECKING:
    from codegen.eds_model import Packet


def available() -> bool:
    """Return True when this checkout holds the EDS sources the dictionary is built from."""
    return CFS.is_dir() and MISSION_DEFS.is_dir()


@lru_cache(maxsize=1)
def packets() -> dict[str, Packet]:
    """Return every mission command and telemetry packet by name."""
    from codegen.eds2cosmos import build_eds

    return {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}


def dispatched(packet: Packet, fc: int) -> Packet:
    """The packet with the payload its function code dispatches, e.g. CF_CMD fc 3."""
    names = {code: name for name, code in packet.function_codes.items()}
    leaves = packet.subtype_payloads.get(names.get(fc, ""), [])
    return dataclasses.replace(packet, items=[*packet.items, *leaves]) if leaves else packet


def payload_bytes(packet: Packet, args: dict[str, Any]) -> bytes:
    """Pack a command's payload from named fields; a list fills an array, unnamed fields are 0.

    Raises:
        ValueError: A name the payload lacks, a state name the field lacks, or a value that
            does not fit.
    """
    from codegen.eds_model import Leaf

    out = bytearray()
    used: set[str] = set()
    for item in packet.items:
        if ".Payload." not in item.name:
            continue
        field = item.name.split(".Payload.", 1)[1]
        base, index = field, None
        array = re.match(r"^(.*)_(\d+)$", field)
        if array is not None and field not in args:
            base, index = array.group(1), int(array.group(2))
        value: Any = 0
        if field in args:
            value, used = args[field], used | {field}
        elif index is not None and isinstance(args.get(base), list):
            values = args[base]
            used |= {base}
            value = values[index] if index < len(values) else 0
        width = item.bits // 8
        if not isinstance(item, Leaf):
            out += bytes(width)
            continue
        if item.cbase == "string":
            text = value.encode() if isinstance(value, str) else b""
            if len(text) >= width:
                raise ValueError(
                    f"{packet.name} {field} holds {width - 1} characters, not {value!r}"
                )
            out += text.ljust(width, b"\0")
            continue
        if isinstance(value, str):
            states = {name: number for number, name in item.states.items()}
            if value not in states:
                raise ValueError(
                    f"{packet.name} {field} has no state {value!r}; states: {sorted(states)}"
                )
            value = states[value]
        order = ">" if item.big_endian else "<"
        try:
            if item.cbase == "float":
                out += struct.pack(order + {4: "f", 8: "d"}[width], float(value))
            else:
                out += int(value).to_bytes(
                    width, "big" if item.big_endian else "little", signed=item.cbase == "int"
                )
        except (OverflowError, ValueError, KeyError) as exc:
            raise ValueError(f"{packet.name} {field} = {value!r} does not fit: {exc}") from exc
    unknown = sorted(set(args) - used)
    if unknown:
        fields = [i.name.split(".Payload.", 1)[1] for i in packet.items if ".Payload." in i.name]
        raise ValueError(f"{packet.name} has no payload field {unknown[0]!r}; fields: {fields}")
    return bytes(out)


#: Payload fields that only align the packet.
_PAD = re.compile(r"(^|\.)(Pad|Spare|Padding)(_\d+)?$")
#: Requests the onboard schedule sends, and the resync, which has its own command kind.
_NOT_SENT = re.compile(
    r"_(SEND_HK|WAKEUP|WAKE_UP|SEND_COMBINED_PKT|BACKGROUND_CYCLE)$|^GS_TCP_RESYNC$"
)


def _fields(packet: Packet) -> list[dict[str, Any]]:
    """Return a command's payload fields, an array as one field with its length."""
    from codegen.eds_model import Leaf

    out: list[dict[str, Any]] = []
    for item in packet.items:
        if ".Payload." not in item.name or not isinstance(item, Leaf) or _PAD.search(item.name):
            continue
        name = item.name.split(".Payload.", 1)[1]
        array = re.match(r"^(.*)_(\d+)$", name)
        if array is not None:
            name, index = array[1], int(array[2])
            if index > 0 and out and (out[-1]["name"], out[-1]["length"]) == (name, index):
                out[-1]["length"] += 1
                continue
            if index > 0:
                name = array[0]
        out.append(
            {
                "name": name,
                "type": "text" if item.cbase == "string" else item.cbase,
                "length": 1,
                "states": [item.states[k] for k in sorted(item.states)],
                "help": item.description,
            }
        )
    return out


@lru_cache(maxsize=1)
def dictionary() -> list[dict[str, Any]]:
    """Return every command an operator may send: its packet, function code and fields.

    A packet that dispatches on function codes gives one command per code. A command with a
    nested payload field is left out: an ``uplink`` names top-level fields only.
    """
    out: list[dict[str, Any]] = []
    for packet in packets().values():
        if packet.direction != "cmd" or _NOT_SENT.search(packet.name):
            continue
        codes = packet.function_codes or {"": 0}
        for name, fc in sorted(codes.items(), key=lambda kv: kv[1]):
            fields = _fields(dispatched(packet, fc))
            if any("." in f["name"] for f in fields):
                continue
            out.append(
                {
                    "app": packet.target_app.lower(),
                    "packet": packet.name,
                    "fc": fc,
                    "command": name,
                    "fields": fields,
                }
            )
    return out


def for_apps(apps: list[str]) -> list[dict[str, Any]]:
    """Return the commands a spacecraft running ``apps`` takes, with the cFE core's."""
    core = ("cfe_es", "cfe_evs", "cfe_sb", "cfe_tbl", "cfe_time")
    running = {*apps, *core, *(app.removesuffix("_hk") for app in apps)}
    return [c for c in dictionary() if c["app"] in running and c["app"] != "bsk_link"]


def encode(name: str, fc: int, args: dict[str, Any]) -> tuple[Packet, bytes]:
    """Return a command packet and its packed payload; raises ValueError on a misnamed part.

    A packet that dispatches on function codes takes only the codes its EDS declares.
    """
    known = packets()
    packet = known.get(name)
    if packet is None or packet.direction != "cmd":
        raise ValueError(f"the mission EDS has no command packet {name!r}")
    if packet.function_codes and fc not in packet.function_codes.values():
        codes = ", ".join(
            f"{n} {c}" for n, c in sorted(packet.function_codes.items(), key=lambda kv: kv[1])
        )
        raise ValueError(f"{name} has no function code {fc}; codes: {codes}")
    return packet, payload_bytes(dispatched(packet, fc), args)
