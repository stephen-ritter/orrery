"""Critical commands: registry/commands.toml, the HAZARDOUS marks and prerequisite checks."""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from codegen import emit_commands
from codegen.emit_commands import (
    CommandsError,
    apply_prerequisites,
    check,
    load_registry,
    read_cmd_defs,
)
from codegen.emit_screens import read_tlm_packets

REPO = Path(__file__).resolve().parent.parent
CHIEF = REPO / "cosmos_plugin" / "targets" / "SAT_CHIEF"
CMD_DEFS = CHIEF / "cmd_tlm" / "sat_chief_cmd_def.txt"


def _block(text: str, command: str) -> str:
    """Return one COMMAND block of generated defs."""
    match = re.search(rf"^COMMAND \S+ {command} .*?(?=^\s*$|\Z)", text, re.M | re.S)
    assert match, f"no COMMAND {command} in the defs"
    return match.group(0)


def test_every_row_names_a_command_the_defs_carry() -> None:
    """Each registry row names a command, state, parameter and telemetry item that exist."""
    rules = load_registry()
    commands = read_cmd_defs(CMD_DEFS.read_text(encoding="utf-8"))
    telemetry = {k: v.items for k, v in read_tlm_packets(CHIEF / "cmd_tlm").items()}
    assert check(rules, commands, telemetry) == []


def test_the_reference_defs_mark_the_registry_hazards() -> None:
    """eds2cosmos writes HAZARDOUS on commands, function codes, subtypes' parents and states."""
    text = CMD_DEFS.read_text(encoding="utf-8")
    assert '  HAZARDOUS "Fires the thrusters"' in _block(text, "FCS_BURN")
    fcs = _block(text, "FCS_CMD")
    assert 'STATE "SafeCmd" 4 HAZARDOUS' in fcs
    assert 'STATE "PropArmCmd" 8 HAZARDOUS' in fcs
    assert re.search(r'STATE "PropSafeCmd" 9$', fcs, re.M), "PROP_SAFE asks for no confirmation"
    assert '  HAZARDOUS "Resets the flight computer"' in _block(text, "CFE_ES_RESTART")
    assert 'STATE "RestartCmd" 2 HAZARDOUS' in _block(text, "CFE_ES_CMD")
    switch = _block(text, "EPS_SWITCH")
    assert 'STATE "ARM" 2 HAZARDOUS' in switch
    assert "  HAZARDOUS" not in switch, "only the ARM state of EPS_SWITCH is critical"


def test_prerequisites_follow_the_vehicle() -> None:
    """FCS_BURN always carries its check; EPS_SWITCH carries it with the essential slots."""
    rules = load_registry()
    text = CMD_DEFS.read_text(encoding="utf-8")
    with_pdu = apply_prerequisites(text, rules, [1, 2])
    burn = _block(with_pdu, "FCS_BURN").splitlines()
    assert burn[1].startswith("  HAZARDOUS"), "HAZARDOUS stays first under COMMAND"
    assert burn[2] == (
        "  VALIDATOR orrery_prerequisite tlm=FCS_HK_TLM.PROP_ARMED equals=ARMED "
        '"why=arm propulsion first: FCS_CMD PropArmCmd"'
    )
    switch = _block(with_pdu, "EPS_SWITCH").splitlines()
    assert switch[1] == (
        "  VALIDATOR orrery_prerequisite tlm=EPS_HK_TLM.ARMED_SWITCH equals=@SWITCH "
        'when=ACTION:OFF among=SWITCH:1,2 "why=arm the switch first: EPS_SWITCH ACTION ARM"'
    )
    without = apply_prerequisites(text, rules, [])
    assert "VALIDATOR" not in _block(without, "EPS_SWITCH")
    assert apply_prerequisites(with_pdu, rules, [1, 2]) == with_pdu, "applying twice changes it"


def test_the_plugin_ships_the_validator_in_every_flight_target() -> None:
    """Each SAT_ target's lib carries the Python and Ruby validator classes."""
    for target in sorted((REPO / "cosmos_plugin" / "targets").glob("SAT_*")):
        assert sorted(p.name for p in (target / "lib").iterdir()) == [
            "orrery_prerequisite.py",
            "orrery_prerequisite.rb",
        ], f"{target.name}/lib is missing a validator class"


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ('packet = "X"\nhazardous = true', "reason"),
        ('packet = "X"', "marks nothing"),
        ('packet = "X"\nparameter = "A"\nhazardous = true\nreason = "r"', "pair"),
        (
            'packet = "X"\n[command.prerequisite]\ntelemetry = "P"\nequals = "1"\nmessage = "m"',
            "PACKET ITEM",
        ),
        (
            'packet = "X"\n[command.prerequisite]\ntelemetry = "P I"\nmessage = "m"',
            "exactly one",
        ),
    ],
)
def test_malformed_rows_are_refused(tmp_path: Path, row: str, error: str) -> None:
    """A row missing its reason, pairing or check shape names the problem."""
    path = tmp_path / "commands.toml"
    path.write_text(f"schema_version = 1\n[[command]]\n{row}\n", encoding="utf-8")
    with pytest.raises(CommandsError, match=error):
        load_registry(path)


class _Command:
    """A stand-in COSMOS command packet: raw and converted parameter values."""

    target_name = "SAT_CHIEF"

    def __init__(self, raw: dict[str, Any], converted: dict[str, Any]) -> None:
        self.raw, self.converted = raw, converted

    def read(self, name: str, value_type: str = "CONVERTED") -> Any:  # noqa: ANN401
        return (self.raw if value_type == "RAW" else self.converted)[name]


@pytest.fixture
def validator(monkeypatch: pytest.MonkeyPatch) -> tuple[type, dict[str, Any]]:
    """The validator class, with COSMOS's tlm() reading a dict."""
    seen: dict[str, Any] = {}
    api = types.ModuleType("openc3.api")
    api.__dict__["tlm"] = lambda name, type="CONVERTED": seen[f"{name} {type}"]
    base = types.ModuleType("openc3.packets.command_validator")

    class CommandValidator:
        def __init__(self, command: Any = None) -> None:  # noqa: ANN401
            self.command = command

    base.__dict__["CommandValidator"] = CommandValidator
    for name, module in {
        "openc3": types.ModuleType("openc3"),
        "openc3.api": api,
        "openc3.packets": types.ModuleType("openc3.packets"),
        "openc3.packets.command_validator": base,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    namespace: dict[str, Any] = {}
    source = (emit_commands.VALIDATORS / "orrery_prerequisite.py").read_text(encoding="utf-8")
    exec(compile(source, "orrery_prerequisite.py", "exec"), namespace)
    return namespace["OrreryPrerequisite"], seen


def test_the_validator_holds_a_burn_until_propulsion_reads_armed(
    validator: tuple[type, dict[str, Any]],
) -> None:
    """pre_check refuses FCS_BURN while PROP_ARMED reads SAFE and passes once it reads ARMED."""
    cls, seen = validator
    check_ = cls(None, "tlm=FCS_HK_TLM.PROP_ARMED", "equals=ARMED", "why=arm first")
    burn = _Command({}, {})
    seen["SAT_CHIEF FCS_HK_TLM PROP_ARMED CONVERTED"] = "SAFE"
    ok, why = check_.pre_check(burn)
    assert ok is False and "needs ARMED: arm first" in why, why
    seen["SAT_CHIEF FCS_HK_TLM PROP_ARMED CONVERTED"] = "ARMED"
    assert check_.pre_check(burn) == [True, None]


def test_the_validator_checks_only_an_essential_switch_opening(
    validator: tuple[type, dict[str, Any]],
) -> None:
    """The EPS check applies to OFF on an essential slot, against the armed slot."""
    cls, seen = validator
    check_ = cls(
        None,
        "tlm=EPS_HK_TLM.ARMED_SWITCH",
        "equals=@SWITCH",
        "when=ACTION:OFF",
        "among=SWITCH:1,2",
        "why=arm it",
    )
    seen["SAT_CHIEF EPS_HK_TLM ARMED_SWITCH RAW"] = 0
    assert check_.pre_check(_Command({"SWITCH": 5}, {"ACTION": "OFF"})) == [True, None]
    assert check_.pre_check(_Command({"SWITCH": 2}, {"ACTION": "ON"})) == [True, None]
    ok, why = check_.pre_check(_Command({"SWITCH": 2}, {"ACTION": "OFF"}))
    assert ok is False and "ARMED_SWITCH is 0, needs 2" in why, why
    seen["SAT_CHIEF EPS_HK_TLM ARMED_SWITCH RAW"] = 2
    assert check_.pre_check(_Command({"SWITCH": 2}, {"ACTION": "OFF"})) == [True, None]
