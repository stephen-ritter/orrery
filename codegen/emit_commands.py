"""Critical commands from registry/commands.toml: COSMOS confirmations and prerequisite checks.

``codegen/eds2cosmos`` writes ``HAZARDOUS`` on the commands and states the registry marks.
``codegen/emit_plugin`` adds each vehicle's ``VALIDATOR`` lines (:func:`apply_prerequisites`)
and the validator classes in ``codegen/validators`` to every ``SAT_<NAME>`` target's ``lib``.
COSMOS runs the validator's ``pre_check`` in the interface before it sends the command.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sim.pdu import vehicle_pdu

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "registry" / "commands.toml"
#: Validator classes copied into each flight target's lib; COSMOS's Ruby and Python
#: parsers each load the file in their own language under the one name.
VALIDATORS = Path(__file__).resolve().parent / "validators"
VALIDATOR = "orrery_prerequisite"
_ROW_KEYS = {"packet", "function", "parameter", "state", "hazardous", "reason", "prerequisite"}
_PREREQ_KEYS = {"telemetry", "equals", "equals_parameter", "when", "essential_switch", "message"}
_TOKEN = re.compile(r"^[A-Za-z0-9_.:,@-]+$")


class CommandsError(ValueError):
    """Raised for a malformed registry row or one naming a command the defs lack."""


@dataclass(frozen=True)
class Prerequisite:
    """Telemetry a command needs before COSMOS sends it."""

    packet: str
    item: str
    message: str
    equals: str | None = None
    equals_parameter: str | None = None
    when: Mapping[str, str] = field(default_factory=dict)
    essential_switch: str | None = None


@dataclass(frozen=True)
class CommandRule:
    """One ``[[command]]`` row."""

    packet: str
    function: str | None = None
    parameter: str | None = None
    state: str | None = None
    hazardous: bool = False
    reason: str = ""
    prerequisite: Prerequisite | None = None


@dataclass(frozen=True)
class Hazards:
    """What eds2cosmos marks HAZARDOUS: whole commands and parameter states, with reasons."""

    packets: Mapping[str, str] = field(default_factory=dict)
    #: (packet, parameter) -> {state: reason}; FUNCCODE states use parameter "FUNCCODE".
    states: Mapping[tuple[str, str], Mapping[str, str]] = field(default_factory=dict)

    def packet(self, name: str) -> str | None:
        """The reason a command is hazardous, or None."""
        return self.packets.get(name)

    def state(self, packet: str, parameter: str, state: str) -> str | None:
        """The reason a parameter state is hazardous, or None."""
        return self.states.get((packet, parameter), {}).get(state)


def _prerequisite(raw: Mapping[str, Any], where: str) -> Prerequisite:
    unknown = set(raw) - _PREREQ_KEYS
    if unknown:
        raise CommandsError(f"{where}: unknown prerequisite keys {sorted(unknown)}")
    parts = str(raw.get("telemetry", "")).split()
    if len(parts) != 2:
        raise CommandsError(f"{where}: telemetry is 'PACKET ITEM', got {raw.get('telemetry')!r}")
    if ("equals" in raw) == ("equals_parameter" in raw):
        raise CommandsError(f"{where}: give exactly one of equals or equals_parameter")
    message = str(raw.get("message", "")).strip()
    if not message or '"' in message:
        raise CommandsError(f"{where}: a prerequisite needs a message without double quotes")
    when = {str(k): str(v) for k, v in dict(raw.get("when", {})).items()}
    values = [*parts, *when, *when.values()]
    values += [str(raw[k]) for k in ("equals", "equals_parameter", "essential_switch") if k in raw]
    for value in values:
        if not _TOKEN.match(value):
            raise CommandsError(f"{where}: {value!r} is not a plain COSMOS name or value")
    return Prerequisite(
        packet=parts[0],
        item=parts[1],
        message=message,
        equals=str(raw["equals"]) if "equals" in raw else None,
        equals_parameter=str(raw["equals_parameter"]) if "equals_parameter" in raw else None,
        when=when,
        essential_switch=str(raw["essential_switch"]) if "essential_switch" in raw else None,
    )


def load_registry(path: Path = REGISTRY) -> list[CommandRule]:
    """Return the registry's rows, checking each one's shape."""
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema_version") != 1:
        raise CommandsError(f"{path.name}: schema_version must be 1")
    rules: list[CommandRule] = []
    for n, raw in enumerate(doc.get("command", []), start=1):
        where = f"{path.name} command {n} ({raw.get('packet', '?')})"
        unknown = set(raw) - _ROW_KEYS
        if unknown:
            raise CommandsError(f"{where}: unknown keys {sorted(unknown)}")
        if not raw.get("packet"):
            raise CommandsError(f"{where}: packet is required")
        if ("parameter" in raw) != ("state" in raw):
            raise CommandsError(f"{where}: parameter and state come as a pair")
        if "function" in raw and "parameter" in raw:
            raise CommandsError(f"{where}: name a function or a parameter state, not both")
        hazardous = bool(raw.get("hazardous", False))
        reason = str(raw.get("reason", "")).strip()
        if hazardous != bool(reason) or '"' in reason:
            raise CommandsError(f"{where}: a hazardous row needs a reason without double quotes")
        prereq = raw.get("prerequisite")
        if prereq is not None and ("function" in raw or "parameter" in raw):
            raise CommandsError(f"{where}: a prerequisite belongs to a whole command")
        if not hazardous and prereq is None:
            raise CommandsError(f"{where}: the row marks nothing")
        rules.append(
            CommandRule(
                packet=str(raw["packet"]),
                function=raw.get("function"),
                parameter=raw.get("parameter"),
                state=raw.get("state"),
                hazardous=hazardous,
                reason=reason,
                prerequisite=None if prereq is None else _prerequisite(prereq, where),
            )
        )
    return rules


def hazards(rules: Sequence[CommandRule]) -> Hazards:
    """Return the HAZARDOUS marks the rows make."""
    packets: dict[str, str] = {}
    states: dict[tuple[str, str], dict[str, str]] = {}
    for rule in rules:
        if not rule.hazardous:
            continue
        if rule.function is not None:
            states.setdefault((rule.packet, "FUNCCODE"), {})[rule.function] = rule.reason
        elif rule.parameter is not None and rule.state is not None:
            states.setdefault((rule.packet, rule.parameter), {})[rule.state] = rule.reason
        else:
            packets[rule.packet] = rule.reason
    return Hazards(packets, states)


def registry_hazards(path: Path = REGISTRY) -> Hazards:
    """Return the registry's HAZARDOUS marks."""
    return hazards(load_registry(path))


@dataclass(frozen=True)
class CmdDef:
    """A command's parameters and their states, as the generated defs list them."""

    parameters: Mapping[str, tuple[str, ...]]


def read_cmd_defs(text: str) -> dict[str, CmdDef]:
    """Parse generated cmd defs into command -> parameters and states."""
    commands: dict[str, dict[str, list[str]]] = {}
    current: str | None = None
    param: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        m = re.match(r"COMMAND\s+\S+\s+(\S+)\s", stripped)
        if m:
            current, param = m.group(1), None
            commands[current] = {}
            continue
        m = re.match(r"APPEND_(?:ID_)?PARAMETER\s+(\S+)\s", stripped)
        if m and current is not None:
            param = m.group(1)
            commands[current][param] = []
            continue
        m = re.match(r'STATE\s+"([^"]+)"', stripped)
        if m and current is not None and param is not None:
            commands[current][param].append(m.group(1))
    return {name: CmdDef({p: tuple(s) for p, s in ps.items()}) for name, ps in commands.items()}


def check(
    rules: Sequence[CommandRule], commands: Mapping[str, CmdDef], telemetry: Mapping[str, Any]
) -> list[str]:
    """Return what the rows name that the defs lack; ``telemetry`` maps packet -> item names."""
    problems: list[str] = []
    for rule in rules:
        cmd = commands.get(rule.packet)
        if cmd is None:
            problems.append(f"{rule.packet}: no such command")
            continue
        if rule.function is not None and rule.function not in cmd.parameters.get("FUNCCODE", ()):
            problems.append(f"{rule.packet}: no FUNCCODE state {rule.function}")
        if rule.parameter is not None and rule.state not in cmd.parameters.get(rule.parameter, ()):
            problems.append(f"{rule.packet}: no {rule.parameter} state {rule.state}")
        pre = rule.prerequisite
        if pre is None:
            continue
        items = telemetry.get(pre.packet)
        if items is None or pre.item not in items:
            problems.append(f"{rule.packet}: no telemetry {pre.packet} {pre.item}")
        named = [*pre.when, pre.equals_parameter, pre.essential_switch]
        for param in (p for p in named if p is not None):
            if param not in cmd.parameters:
                problems.append(f"{rule.packet}: no parameter {param}")
        for param, state in pre.when.items():
            if state not in cmd.parameters.get(param, ()):
                problems.append(f"{rule.packet}: no {param} state {state}")
    return problems


def essential_slots(doc: Mapping[str, Any], vehicle: str) -> list[int]:
    """Return a vehicle's essential PDU switch slots, 1-based; empty without a PDU."""
    pdu = vehicle_pdu(doc, vehicle)
    return [n for n, s in enumerate(pdu.switch, start=1) if s.essential] if pdu else []


def validator_line(pre: Prerequisite, essential: Sequence[int]) -> str:
    """Return one VALIDATOR line: key=value tokens the validator class reads."""
    tokens = [f"tlm={pre.packet}.{pre.item}"]
    if pre.equals is not None:
        tokens.append(f"equals={pre.equals}")
    if pre.equals_parameter is not None:
        tokens.append(f"equals=@{pre.equals_parameter}")
    tokens += [f"when={param}:{state}" for param, state in pre.when.items()]
    if pre.essential_switch is not None:
        tokens.append(f"among={pre.essential_switch}:{','.join(str(s) for s in essential)}")
    tokens.append(f'"why={pre.message}"')
    return f"  VALIDATOR {VALIDATOR} {' '.join(tokens)}"


def apply_prerequisites(
    cmd_text: str, rules: Sequence[CommandRule], essential: Sequence[int]
) -> str:
    """Return ``cmd_text`` with one VALIDATOR line under each command a prerequisite names.

    ``essential`` lists the vehicle's essential switch slots, 1-based; a check limited to
    essential switches is left out on a vehicle without one. Existing VALIDATOR lines are
    replaced, so the result is the same however often it is applied.
    """
    lines: dict[str, str] = {}
    for rule in rules:
        pre = rule.prerequisite
        if pre is None or (pre.essential_switch is not None and not essential):
            continue
        lines[rule.packet] = validator_line(pre, essential)
    out: list[str] = []
    pending: str | None = None
    for line in cmd_text.splitlines():
        if line.startswith("  VALIDATOR "):
            continue
        out.append(line)
        m = re.match(r"COMMAND\s+\S+\s+(\S+)\s", line)
        if m:
            pending = lines.get(m.group(1))
            continue
        if pending is not None and not line.startswith("  HAZARDOUS"):
            out.insert(len(out) - 1, pending)
            pending = None
    return "\n".join(out) + ("\n" if cmd_text.endswith("\n") else "")


def validator_files() -> dict[str, str]:
    """Return {file name: text} of the validator classes a flight target's lib carries."""
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(VALIDATORS.glob(f"{VALIDATOR}.*"))
        if p.suffix in (".py", ".rb")
    }
