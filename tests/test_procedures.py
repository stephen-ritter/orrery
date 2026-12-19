"""The plugin's Script Runner procedures, run against a fake COSMOS script API.

Each test runs a generated SAT_CHIEF or SAT_DEPUTY procedure file, its target names
filled from the plugin's defaults as COSMOS installs it, as Script Runner would, with
`openc3.script`, the bucket and the CFDP client replaced by fakes that answer from a
telemetry table and record every command.
"""

from __future__ import annotations

import json
import operator
import re
import runpy
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from codegen import emit_plugin, emit_procedures
from sim.fleet import scenario_vehicles
from sim.fsw_tables import LIMITS, table_file

REPO = Path(__file__).resolve().parents[1]
COMMITTED = REPO / "cosmos_plugin" / "targets"
#: The committed procedures as COSMOS installs them; set by the ``installed`` fixture.
TARGETS = COMMITTED
OPS = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}
CHECK = re.compile(r"^(\S+) (\S+) (\S+) (==|!=|>|<) (.+)$")


@pytest.fixture(scope="module", autouse=True)
def installed(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Fill every committed procedure's target names from the plugin's defaults."""
    global TARGETS
    root = tmp_path_factory.mktemp("installed")
    plugin = (COMMITTED.parent / "plugin.txt").read_text(encoding="utf-8")
    for path in COMMITTED.glob("*/procedures/*.py"):
        dest = root / path.relative_to(COMMITTED)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(emit_plugin.fill(path.read_text(encoding="utf-8"), plugin))
    TARGETS = root
    yield root
    TARGETS = COMMITTED


class CheckFailed(AssertionError):
    """A wait_check whose condition never held."""


class FakeCosmos:
    """Telemetry by "PACKET ITEM", the commands sent, and a hook that plays the vehicle."""

    def __init__(self, target: str, tlm: dict[str, Any]) -> None:
        """Start with the given current values."""
        self.target = target
        self.values = dict(tlm)
        self.sent: list[tuple[str, dict]] = []
        self.on_cmd: Callable[[str, dict], None] = lambda _name, _params: None
        self.uploads: dict[str, bytes] = {}
        self.connected: list[str] = []
        self.cfdp_calls: list[dict[str, Any]] = []

    def tlm(self, ref: str) -> Any:  # noqa: ANN401 - telemetry is any type
        """Return one value; ``ref`` is "TARGET PACKET ITEM"."""
        target, packet, item = ref.split()
        assert target == self.target, f"{target} read by a {self.target} procedure"
        return self.values[f"{packet} {item}"]

    def cmd(self, target: str, packet: str, params: dict | None = None) -> None:
        """Record a command and let the vehicle react."""
        assert target == self.target, f"{target} commanded by a {self.target} procedure"
        self.sent.append((packet, dict(params or {})))
        self.on_cmd(packet, dict(params or {}))

    def wait_check(self, expr: str, _timeout: float = 0.0, *_args: object) -> bool:
        """Evaluate "TARGET PACKET ITEM OP VALUE" once against the table."""
        m = CHECK.match(expr)
        assert m, f"unparsed check {expr!r}"
        target, packet, item, op, raw = m.groups()
        want: Any = raw.strip("'") if raw.startswith("'") else float(raw)
        got = self.tlm(f"{target} {packet} {item}")
        if not OPS[op](got, want):
            raise CheckFailed(f"{expr}: value {got!r}")
        return True

    def module(self) -> types.ModuleType:
        """The fake `openc3.script` module."""
        mod = types.ModuleType("openc3.script")
        mod.__dict__.update(
            cmd=self.cmd,
            tlm=self.tlm,
            wait_check=self.wait_check,
            wait=lambda *_a, **_k: None,
            wait_packet=lambda *_a, **_k: True,
            connect_interface=lambda name, *_a, **_k: self.connected.append(name),
            get_out_of_limits=lambda: [[self.target, "FCS_HK_TLM", "MODE", "RED"]],
            get_limits=lambda _t, _p, _i: {"DEFAULT": [-596.6, -502.4, 502.4, 596.6]},
        )
        return mod


def run(
    fake: FakeCosmos,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    cfdp: bool = True,
    targets: Path | None = None,
) -> None:
    """Run one generated procedure with the fakes in place of COSMOS."""
    targets = targets or TARGETS
    bucket = types.ModuleType("openc3.utilities.bucket")

    class Client:
        def put_object(self, _bucket: str, key: str, data: bytes) -> None:
            fake.uploads[key.rsplit("/", 1)[1]] = data

    bucket.__dict__["Bucket"] = types.SimpleNamespace(get_client=Client)
    monkeypatch.setitem(sys.modules, "openc3.script", fake.module())
    monkeypatch.setitem(sys.modules, "openc3.utilities.bucket", bucket)
    if cfdp:
        client = types.ModuleType("cfdp")

        def cfdp_put(**kwargs: Any) -> tuple[int, dict[str, str]]:  # noqa: ANN401 - fake API
            fake.cfdp_calls.append(kwargs)
            return 1, {"file_status": "FILESTORE_SUCCESS"}

        client.__dict__["cfdp_put"] = cfdp_put
        monkeypatch.setitem(sys.modules, "cfdp", client)
    else:
        monkeypatch.setitem(sys.modules, "cfdp", None)
    runpy.run_path(str(targets / fake.target / "procedures" / name))


def fcs(**values: Any) -> dict[str, Any]:  # noqa: ANN401 - telemetry is any type
    """FCS housekeeping with quiet defaults, overridden by ``values``."""
    base = {
        "MODE": "ENABLED",
        "BURN_STATE": "IDLE",
        "COMMAND_ERROR_COUNTER": 0,
        "WHEEL_LIMIT": 596.6,
        "WHEEL_COUNT": 3,
        "WHEEL_SPEEDS_0": 10.0,
        "WHEEL_SPEEDS_1": -20.0,
        "WHEEL_SPEEDS_2": 5.0,
        "LIMITS_UPDATES": 1,
        "LIMITS_CRC": 0x1234,
        "GAINS_UPDATES": 1,
        "GAINS_CRC": 0x99,
    }
    base.update(values)
    return {f"FCS_HK_TLM {k}": v for k, v in base.items()}


def test_procedures_are_their_own_golden() -> None:
    """Each committed procedure equals the generator output for the regen scenario, undated."""
    scenario = REPO / "sim" / "scenarios" / "pair_ops.toml"
    expected = emit_procedures.render_scenario(scenario)
    vehicles = scenario_vehicles(scenario)
    templates = sorted(p.name for p in emit_procedures.TEMPLATES.glob("*.py"))
    for target in ("SAT_CHIEF", "SAT_DEPUTY"):
        shipped = sorted(p.name for p in (COMMITTED / target / "procedures").glob("*.py"))
        assert shipped == templates, f"{target}: procedures out of step with the templates"
    for path, text in expected.items():
        text = emit_plugin.templatize(text, vehicles)
        assert path.read_text(encoding="utf-8") == text, f"{path.relative_to(REPO)} is stale"
        assert not re.search(r"\b20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text), f"{path} is dated"


def test_every_target_has_every_procedure_naming_itself() -> None:
    """Each flight target ships every template, compiled, naming its own target."""
    templates = sorted(p.name for p in emit_procedures.TEMPLATES.glob("*.py"))
    for target in ("SAT_CHIEF", "SAT_DEPUTY"):
        for name in templates:
            text = (TARGETS / target / "procedures" / name).read_text(encoding="utf-8")
            compile(text, name, "exec")
            assert f'TARGET = "{target}"\n' in text, f"{target}/{name} names another target"


def test_safe_mode_entry_stops_the_burn_then_commands_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Entry sends BurnStopCmd while burning, then SafeCmd, and checks both took."""
    fake = FakeCosmos("SAT_DEPUTY", fcs(BURN_STATE="BURNING"))

    def vehicle(packet: str, params: dict) -> None:
        if params.get("FUNCCODE") == "BurnStopCmd":
            fake.values["FCS_HK_TLM BURN_STATE"] = "IDLE"
        if params.get("FUNCCODE") == "SafeCmd":
            fake.values["FCS_HK_TLM MODE"] = "SAFE"

    fake.on_cmd = vehicle
    run(fake, "safe_mode_entry.py", monkeypatch)
    assert fake.sent == [
        ("FCS_CMD", {"FUNCCODE": "BurnStopCmd"}),
        ("FCS_CMD", {"FUNCCODE": "SafeCmd"}),
    ]


def test_safe_mode_entry_waits_for_the_safe_pointing_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a vehicle with sun_safe under onboard control, entry checks POINTING_MODE names it."""
    fake = FakeCosmos("SAT_CHIEF", fcs(POINTING_MODE=0))

    def vehicle(_packet: str, params: dict) -> None:
        if params.get("FUNCCODE") == "SafeCmd":
            fake.values.update({"FCS_HK_TLM MODE": "SAFE", "FCS_HK_TLM POINTING_MODE": 1})

    fake.on_cmd = vehicle
    run(fake, "safe_mode_entry.py", monkeypatch)
    assert fake.sent == [("FCS_CMD", {"FUNCCODE": "SafeCmd"})]


def test_recovery_with_a_safe_mode_is_a_ground_pointing_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In SAFE with sun_safe, recovery sends SET_POINTING and passes on MODE DISABLED."""
    fake = FakeCosmos("SAT_CHIEF", fcs(MODE="SAFE", POINTING_ACCEPTED=4, POINTING_MODE=1))

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "FCS_SET_POINTING":
            fake.values.update({"FCS_HK_TLM MODE": "DISABLED", "FCS_HK_TLM POINTING_ACCEPTED": 5})

    fake.on_cmd = vehicle
    run(fake, "safe_mode_recovery.py", monkeypatch)
    assert fake.sent == [("FCS_SET_POINTING", {"MODE_ID": 1, "PARAM_COUNT": 0})]


def test_recovery_refuses_while_a_wheel_is_at_the_trip_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery sends no ENABLE while a wheel is at WHEEL_LIMIT, and says how to clear it."""
    fake = FakeCosmos("SAT_DEPUTY", fcs(MODE="SAFE", WHEEL_LIMIT=100.0, WHEEL_SPEEDS_2=-100.5))
    with pytest.raises(RuntimeError, match="fcs_table_load"):
        run(fake, "safe_mode_recovery.py", monkeypatch)
    assert fake.sent == []


def test_recovery_enables_once_the_wheels_are_below_the_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recovery sends EnableCmd and passes when the mode reads ENABLED."""
    fake = FakeCosmos("SAT_DEPUTY", fcs(MODE="SAFE"))
    fake.on_cmd = lambda _p, _a: fake.values.update({"FCS_HK_TLM MODE": "ENABLED"})
    run(fake, "safe_mode_recovery.py", monkeypatch)
    assert fake.sent == [("FCS_CMD", {"FUNCCODE": "EnableCmd"})]


def test_wheel_check_fails_on_a_red_wheel(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wheel past its red limit fails the check; green wheels pass it."""
    run(FakeCosmos("SAT_CHIEF", fcs()), "wheel_check.py", monkeypatch)
    with pytest.raises(RuntimeError, match="red limit"):
        run(FakeCosmos("SAT_CHIEF", fcs(WHEEL_SPEEDS_1=-600.0)), "wheel_check.py", monkeypatch)


def test_contact_pass_resyncs_before_the_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checklist resyncs the command count, then proves a NOOP lands."""
    values = {
        **fcs(),
        "BSK_LINK_TRANSPONDER_STATE_TLM RECEIVER_STATE": "LOCKED",
        "BSK_LINK_TRANSPONDER_STATE_TLM CNR_EST_DB": 16.2,
        "GS_TCP_VCC_TLM RESYNCS": 0,
        "GS_TCP_VCC_TLM REJECTED_TAGGED": 3,
        "GS_TCP_VCC_TLM VCC": 7,
        "OBC_HK_TLM COMMAND_COUNTER": 4,
    }
    fake = FakeCosmos("SAT_CHIEF", values)

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "GS_TCP_RESYNC":
            fake.values["GS_TCP_VCC_TLM RESYNCS"] = 1
        if packet == "OBC_CMD":
            fake.values["OBC_HK_TLM COMMAND_COUNTER"] = 5

    fake.on_cmd = vehicle
    run(fake, "contact_pass.py", monkeypatch)
    assert [p for p, _ in fake.sent] == ["GS_TCP_RESYNC", "OBC_CMD"]


def test_contact_pass_skips_the_lock_check_without_a_transponder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no transponder telemetry the checklist goes on to the resync and the NOOP."""
    values = {
        **fcs(),
        "BSK_LINK_TRANSPONDER_STATE_TLM RECEIVER_STATE": None,
        "GS_TCP_VCC_TLM RESYNCS": 2,
        "GS_TCP_VCC_TLM REJECTED_TAGGED": 0,
        "GS_TCP_VCC_TLM VCC": 1,
        "OBC_HK_TLM COMMAND_COUNTER": 0,
    }
    fake = FakeCosmos("SAT_CHIEF", values)

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "GS_TCP_RESYNC":
            fake.values["GS_TCP_VCC_TLM RESYNCS"] = 3
        if packet == "OBC_CMD":
            fake.values["OBC_HK_TLM COMMAND_COUNTER"] = 1

    fake.on_cmd = vehicle
    run(fake, "contact_pass.py", monkeypatch)
    assert [p for p, _ in fake.sent] == ["GS_TCP_RESYNC", "OBC_CMD"]


def _tbl_values() -> dict[str, Any]:
    return {
        **fcs(),
        "CFE_TBL_HK_TLM VALIDATION_COUNTER": 2,
        "CFE_TBL_HK_TLM LAST_VAL_STATUS": 0,
    }


def test_table_load_uploads_the_image_the_ground_tools_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The procedure's image equals sim.fsw_tables', and it loads, validates, then activates."""
    fake = FakeCosmos("SAT_CHIEF", _tbl_values())

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "CFE_TBL_VALIDATE":
            fake.values["CFE_TBL_HK_TLM VALIDATION_COUNTER"] = 3
        if packet == "CFE_TBL_ACTIVATE":
            fake.values["FCS_HK_TLM LIMITS_UPDATES"] = 2

    fake.on_cmd = vehicle
    monkeypatch.setenv("FCS_TABLE", "FCS.Limits")
    monkeypatch.setenv("FCS_TABLE_VALUES", json.dumps({"WheelLimit": 400.0}))
    run(fake, "fcs_table_load.py", monkeypatch)
    values = {**LIMITS.defaults(), "WheelLimit": 400.0}
    want = table_file("FCS.Limits", LIMITS.pack(values), "ground load")
    assert fake.uploads == {"fcs_limits_up.tbl": want}
    assert [p for p, _ in fake.sent] == ["CFE_TBL_LOAD", "CFE_TBL_VALIDATE", "CFE_TBL_ACTIVATE"]
    assert fake.sent[0][1] == {"LOAD_FILENAME": "/cf/fcs_limits_up.tbl"}


def test_a_refused_table_is_aborted_not_activated(monkeypatch: pytest.MonkeyPatch) -> None:
    """A validation failure aborts the load and fails the procedure."""
    fake = FakeCosmos("SAT_CHIEF", _tbl_values())

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "CFE_TBL_VALIDATE":
            fake.values["CFE_TBL_HK_TLM VALIDATION_COUNTER"] = 3
            fake.values["CFE_TBL_HK_TLM LAST_VAL_STATUS"] = -1

    fake.on_cmd = vehicle
    monkeypatch.setenv("FCS_TABLE_VALUES", json.dumps({"WheelLimit": -1.0}))
    with pytest.raises(RuntimeError, match="refused by the validator"):
        run(fake, "fcs_table_load.py", monkeypatch)
    assert [p for p, _ in fake.sent] == ["CFE_TBL_LOAD", "CFE_TBL_VALIDATE", "CFE_TBL_ABORT_LOAD"]


def test_each_vehicle_uploads_through_its_own_cfdp_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deputy's table load uses CFDP_DEPUTY's interface and engine, not the chief's."""
    fake = FakeCosmos("SAT_DEPUTY", _tbl_values())

    def vehicle(packet: str, _params: dict) -> None:
        if packet == "CFE_TBL_VALIDATE":
            fake.values["CFE_TBL_HK_TLM VALIDATION_COUNTER"] = 3
        if packet == "CFE_TBL_ACTIVATE":
            fake.values["FCS_HK_TLM LIMITS_UPDATES"] = 2

    fake.on_cmd = vehicle
    run(fake, "fcs_table_load.py", monkeypatch)
    assert fake.connected == ["CFDP_DEPUTY_INT"]
    [call] = fake.cfdp_calls
    route = (call["microservice_name"], call["prefix"], call["port"])
    assert route == ("CFDP_DEPUTY", "/cfdp-deputy", 2911), f"deputy upload went through {route}"
    assert call["destination_entity_id"] == 25


def test_table_defaults_are_the_vehicles_build_defaults() -> None:
    """The generated defaults equal the defaults the vehicle's firmware is built with."""
    from sim.fsw_tables import scenario_defaults

    scenario = REPO / "sim" / "scenarios" / "pair_ops.toml"
    block = emit_procedures.generated_block(scenario, "chief")
    namespace: dict[str, Any] = {}
    exec(block, namespace)
    for name, table in namespace["TABLES"].items():
        assert table["defaults"] == scenario_defaults(scenario, "chief")[name]


@pytest.mark.parametrize("scenario", sorted((REPO / "sim" / "scenarios").glob("*.toml")))
def test_every_generated_block_is_python(scenario: Path) -> None:
    """Each vehicle's block runs as Python, booleans included (a PDU's essential switches)."""
    from sim.fleet import scenario_vehicles

    for vehicle in scenario_vehicles(scenario):
        exec(emit_procedures.generated_block(scenario, vehicle.name), {})


# --- fault protection (LC) ------------------------------------------------------

FP_SCENARIO = REPO / "sim" / "scenarios" / "fault_protection_overspeed.toml"


class FakeLc:
    """LC as the procedures see it: housekeeping on request, actionpoint states by number."""

    def __init__(self, fake: FakeCosmos, states: dict[int, str], results: dict[int, str]) -> None:
        """Hold the vehicle's actionpoint states and results; LC_SEND_HK publishes them."""
        self.fake, self.states, self.results = fake, states, results
        self.names = {0: "WHEEL_OVERSPEED", 1: "POINTING_ERROR", 2: "SENSOR_STALE"}
        self.names.update({3: "COMMAND_LOSS", 4: "HIGH_RATE", 5: "MOMENTUM_HIGH"})
        fake.values.update({"LC_HK_TLM RECEIVED_COUNT": 0, "LC_HK_TLM CMD_ERR_COUNT": 0})
        fake.values.update({"LC_HK_TLM CURRENT_LCSTATE": 1, "LC_HK_TLM RTSEXEC_COUNT": 1})
        self.publish()

    def publish(self) -> None:
        """Write the current states into LC_HK_TLM and count the packet."""
        values = self.fake.values
        values["LC_HK_TLM RECEIVED_COUNT"] += 1
        for number, name in self.names.items():
            values[f"LC_HK_TLM AP{number}_{name}_STATE"] = self.states[number]
            values[f"LC_HK_TLM AP{number}_{name}_RESULT"] = self.results[number]

    def __call__(self, packet: str, params: dict) -> None:
        """React to an LC command as LC does."""
        if packet == "LC_SET_AP_STATE":
            self.states[params["APNUMBER"]] = {1: "ACTIVE", 3: "DISABLED"}[params["NEW_APSTATE"]]
        elif packet == "LC_SEND_HK":
            self.publish()
        elif packet == "FCS_SET_POINTING":
            self.fake.values.update({"FCS_HK_TLM MODE": "DISABLED"})
            self.fake.values["FCS_HK_TLM POINTING_ACCEPTED"] += 1


@pytest.fixture
def fp_targets(tmp_path: Path) -> Path:
    """The procedures generated for the fault-protection scenario, under ``tmp_path``."""
    for path, text in emit_procedures.render_scenario(FP_SCENARIO, plugin=tmp_path).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path / "targets"


def test_recovery_rearms_only_the_actionpoints_that_cleared(
    monkeypatch: pytest.MonkeyPatch, fp_targets: Path
) -> None:
    """A fired actionpoint whose result is PASS goes ACTIVE; one still failing stays PASSIVE."""
    fake = FakeCosmos("SAT_CHIEF", fcs(MODE="SAFE", POINTING_ACCEPTED=0, POINTING_MODE=1))
    states = {0: "PASSIVE", 1: "PASSIVE", 2: "ACTIVE", 3: "DISABLED", 4: "DISABLED", 5: "DISABLED"}
    lc = FakeLc(fake, states, {0: "FAIL", 1: "PASS", 2: "PASS", 3: "PASS", 4: "PASS", 5: "PASS"})
    fake.on_cmd = lc
    run(fake, "safe_mode_recovery.py", monkeypatch, targets=fp_targets)
    assert ("LC_SET_AP_STATE", {"APNUMBER": 1, "NEW_APSTATE": 1}) in fake.sent
    assert states == {
        0: "PASSIVE",
        1: "ACTIVE",
        2: "ACTIVE",
        3: "DISABLED",
        4: "DISABLED",
        5: "DISABLED",
    }


def test_lc_control_enables_one_rule(monkeypatch: pytest.MonkeyPatch, fp_targets: Path) -> None:
    """LC_ACTION=enable LC_RULE=command_loss sets only that actionpoint ACTIVE."""
    fake = FakeCosmos("SAT_CHIEF", fcs())
    states = {0: "ACTIVE", 1: "ACTIVE", 2: "ACTIVE", 3: "DISABLED", 4: "DISABLED", 5: "DISABLED"}
    fake.on_cmd = FakeLc(fake, states, dict.fromkeys(range(6), "PASS"))
    monkeypatch.setenv("LC_ACTION", "enable")
    monkeypatch.setenv("LC_RULE", "command_loss")
    run(fake, "lc_control.py", monkeypatch, targets=fp_targets)
    sets = [params for packet, params in fake.sent if packet == "LC_SET_AP_STATE"]
    assert sets == [{"APNUMBER": 3, "NEW_APSTATE": 1}]
    assert states[3] == "ACTIVE"


def test_lc_control_refuses_a_vehicle_without_fault_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shipped SAT_CHIEF procedure (pair_ops, no fault protection) refuses to run."""
    fake = FakeCosmos("SAT_CHIEF", fcs())
    with pytest.raises(RuntimeError, match="no fault protection"):
        run(fake, "lc_control.py", monkeypatch)
    assert fake.sent == []
