"""COSMOS commands for a vehicle's ``[[commands.<vehicle>]]`` sets.

Every set travels as ``BSK_LINK_MODULE_COMMAND``; the set id tells them apart. For a vehicle
with sets, the generic command in its defs is replaced by one command per set,
``MODULE_<SET>``, with its ``SET_ID`` and ``VALUE_COUNT`` fixed and each value named with
its unit. A vehicle without sets keeps the generic command.
"""

from __future__ import annotations

from collections.abc import Sequence

from sim.module_commands import CommandSet
from sim.module_telemetry import MAX_VALUES, Item

#: The generic command every set travels in.
GENERIC = "BSK_LINK_MODULE_COMMAND"
#: Bits per carried value (float64).
VALUE_BITS = 64


class ModuleCmdError(ValueError):
    """The reference defs lack the generic command a set needs."""


def command_name(cset: CommandSet) -> str:
    """The COSMOS command of a set."""
    return f"MODULE_{cset.name.upper()}"


def _split(defs: str, target: str) -> tuple[list[str], list[str]]:
    """Return (defs without the generic command, the generic command's lines)."""
    lines = defs.splitlines()
    head = f"COMMAND {target} {GENERIC} "
    start = next((i for i, line in enumerate(lines) if line.startswith(head)), None)
    if start is None:
        raise ModuleCmdError(f"no {GENERIC} command for {target} in the reference defs")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("COMMAND ")),
        len(lines),
    )
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return lines[:start] + lines[end:], lines[start:end]


def _header(generic: list[str], set_id: int, count: int) -> list[str]:
    """The generic command's parameters before the values, with the set id and count fixed."""
    out: list[str] = []
    for line in generic[1:]:
        words = line.split()
        if words[:2] == ["APPEND_PARAMETER", "VALUES_0"]:
            return out
        if words[:2] == ["APPEND_PARAMETER", "SET_ID"]:
            line = (
                f"  APPEND_ID_PARAMETER SET_ID 8 UINT {set_id} {set_id} {set_id} "
                '"command set id" LITTLE_ENDIAN'
            )
        elif words[:2] == ["APPEND_PARAMETER", "VALUE_COUNT"]:
            line = (
                f"  APPEND_PARAMETER VALUE_COUNT 8 UINT {count} {count} {count} "
                '"values the set takes" LITTLE_ENDIAN'
            )
        out.append(line)
    raise ModuleCmdError(f"{GENERIC} has no VALUES_0 parameter")


def _quote(text: str) -> str:
    return '"' + text.replace('"', "'") + '"'


def set_command(
    target: str, generic: list[str], set_id: int, cset: CommandSet, items: Sequence[Item]
) -> list[str]:
    """The lines of one set's command."""
    source = f"{cset.module}.{cset.message}"
    lines = [
        f"COMMAND {target} {command_name(cset)} BIG_ENDIAN {_quote(f'{source} ({cset.name})')}"
    ]
    lines += _header(generic, set_id, len(items))
    for item in items:
        lines.append(
            f"  APPEND_PARAMETER {item.cosmos} {VALUE_BITS} FLOAT -1.8e308 1.8e308 0 "
            f"{_quote(f'{source} {item.name}')} LITTLE_ENDIAN"
        )
        unit = cset.units.get(item.field)
        if unit:
            lines.append(f"    UNITS {_quote(unit)} {_quote(unit)}")
    spare = MAX_VALUES - len(items)
    if spare:
        lines.append(
            f'  APPEND_PARAMETER UNFILLED {spare * VALUE_BITS} BLOCK "" '
            '"value slots the set leaves empty"'
        )
    return lines


def apply(defs: str, target: str, layouts: Sequence[tuple[CommandSet, list[Item]]]) -> str:
    """Return a vehicle's command defs with its sets in place of the generic command."""
    if not layouts:
        return defs
    rest, generic = _split(defs, target)
    commands: list[str] = []
    for set_id, (cset, items) in enumerate(layouts, start=1):
        commands += ["", *set_command(target, generic, set_id, cset, items)]
    return "\n".join(rest + commands) + "\n"
