#!/usr/bin/env python3
"""What a change to the ladder itself voids - the whole census, or a few gates.

`scripts/impacted_seats.sh` answers "which live seats does this diff owe a
flight to". The ladder file carries two different things, and conflating them is
expensive in the owner's currency:

  * its RUNNER - how gates are swept, ordered, graded, restored. A verdict is a
    statement about the machine that produced it, so a runner change voids every
    green: fly the census.
  * its GATE LINES - one quoted line per gate, `tier|name|claim|command|extras`.
    Retiring a seat into a phase, or re-wording what a gate proves, moves exactly
    those lines. Making that cost a full census would make the sweep rework
    never pay for itself, which is the thing it exists to fix.

Reads a unified diff of scripts/verify.sh on stdin. Prints `ALL <why>` when the
runner moved or the diff cannot be read as gate lines; otherwise prints the gate
names whose lines moved, space separated, on one line.
"""

from __future__ import annotations

import sys

GATE_PREFIXES = ("offline", "build", "live")


def changed_lines(diff: str) -> list[str]:
    """The added and removed lines, headers excluded."""
    out = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if line.startswith(("+", "-")):
            out.append(line[1:].strip())
    return out


def gate_of(line: str) -> str | None:
    """The gate a registry line names, or None when the line is not one.

    A gate line is quoted in full and carries at least three `|` fields. The
    quote check matters: a runner edit that mentions `"live|..."` in a comment
    must not be mistaken for a registry edit, because a mistaken answer here is
    a green inherited on a story rather than on a proof.
    """
    if not (line.startswith('"') and line.endswith('"')):
        return None
    fields = line[1:-1].split("|")
    if len(fields) < 3 or fields[0] not in GATE_PREFIXES:
        return None
    return fields[1].strip()


def verdict(diff: str) -> str:
    """`ALL <why>`, or the moved gates."""
    lines = changed_lines(diff)
    if not lines:
        return "ALL (the ladder changed but no changed line could be read)"
    gates: list[str] = []
    for line in lines:
        name = gate_of(line)
        if name is None:
            runner = line[:96]
            return f"ALL (the ladder's runner moved, not just its gate lines: {runner})"
        if name not in gates:
            gates.append(name)
    return " ".join(gates)


def main() -> int:
    """Answer on one line: the census, or the gates whose lines moved."""
    print(verdict(sys.stdin.read()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
