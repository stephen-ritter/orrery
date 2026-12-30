"""A pack's modules report telemetry and take faults by what its pack.toml says of them."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from control.packs import PackStore
from control.plan import PlanError, plan_scenario
from packs.manifest import PackError, load_pack
from sim import module_telemetry as mt
from sim.faults import catalogue, catalogue_json, check_command
from sim.forge_scenario.common import ForgeError
from sim.forge_scenario.faults import FaultMixin
from sim.pack_modules import ENV, PackModuleError, by_class, declared
from tests.test_addon_packs import LIDAR, REF, _modules_pack

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
TRACKER = "sensors.tracker.Tracker"
MODULES = f"""
[[world.modules]]
module = "{TRACKER}"
outputs = {{ relOutMsg = {{ v_DC_H = 3, r_DC_H = 3 }}, statusOutMsg = {{ deviceStatus = 1 }} }}

[[world.modules]]
module = "{LIDAR}"
faults = [
  {{ fault = "dropout", sets = "lost", help = "sees nothing" }},
  {{ fault = "noise", sets = "sigma", unit = "m", help = "range noise of this size" }},
]
"""
PLACED = f"""
[[spacecraft.modules]]
module = "{LIDAR}"
name = "scanner"

[[spacecraft.modules]]
module = "{TRACKER}"
name = "tracker"
"""
SET = """
[[telemetry.{vehicle}]]
name = "track"
module = "tracker"
message = "relOutMsg"
"""


def _known() -> dict[str, Any]:
    import tomllib

    return by_class(tomllib.loads(MODULES)["world"]["modules"])


def _doc() -> dict[str, Any]:
    import tomllib

    return tomllib.loads('[[spacecraft]]\nname = "chief"\n' + PLACED + SET.format(vehicle="chief"))


def test_a_pack_says_what_its_modules_report_and_suffer(tmp_path: Path) -> None:
    """Control keeps the tables with the installed pack."""
    pack = load_pack(_modules_pack(tmp_path, world=MODULES))
    assert pack.manifest.world is not None
    assert [m.module for m in pack.manifest.world.modules] == [TRACKER, LIDAR]


@pytest.mark.parametrize(
    ("tables", "why"),
    [
        (f'[[world.modules]]\nmodule = "{LIDAR}"\n' * 2, "two"),
        (MODULES.replace('sets = "sigma"', 'sets = "lost"'), "share the attribute"),
        (MODULES.replace("r_DC_H = 3", "r_DC_H = 0"), "greater than or equal to 1"),
        (MODULES.replace('"lost"', '"lost; x"'), "pattern"),
    ],
)
def test_tables_that_contradict_themselves_are_refused(
    tmp_path: Path, tables: str, why: str
) -> None:
    """The reason names what is wrong."""
    with pytest.raises(PackError, match=why):
        load_pack(_modules_pack(tmp_path, world=tables))


def test_a_set_is_laid_out_from_the_pack_without_its_class() -> None:
    """An empty field list carries every declared field in name order."""
    ((_, items),) = mt.vehicle_layouts(_doc(), "chief", _known())
    assert [i.name for i in items] == [f"{f}[{n}]" for f in ("r_DC_H", "v_DC_H") for n in range(3)]
    status = mt.TelemetrySet(name="ok", module="tracker", message="statusOutMsg")
    assert [i.name for i in mt.layout(_doc(), "chief", status, _known())] == ["deviceStatus"]


def test_an_undeclared_message_or_an_absent_pack_is_refused() -> None:
    """The messages say what the pack has, and that it must be installed."""
    other = mt.TelemetrySet(name="x", module="tracker", message="trackOutMsg")
    with pytest.raises(mt.TelemetryError, match="relOutMsg, statusOutMsg"):
        mt.layout(_doc(), "chief", other, _known())
    with pytest.raises(mt.TelemetryError, match="installed"):
        mt.vehicle_layouts(_doc(), "chief")


def test_the_instructor_sees_and_commands_the_declared_faults() -> None:
    """A fault with a unit needs one number, one without takes none; the tracker has none."""
    found = catalogue(_doc()["spacecraft"], modules=_known())
    listed = {c["name"]: c for c in catalogue_json(found)["chief"]}
    assert "tracker" not in listed
    assert listed["scanner"]["faults"] == [
        {"fault": "dropout", "unit": None, "help": "sees nothing"},
        {"fault": "noise", "unit": "m", "help": "range noise of this size"},
    ]
    base = {"kind": "fault", "vehicle": "chief", "component": "scanner"}
    assert check_command({**base, "fault": "dropout"}, found) == {**base, "fault": "dropout"}
    noisy = {**base, "fault": "noise", "value": 0.5}
    assert check_command(noisy, found) == noisy
    for bad, why in (
        ({"fault": "stuck"}, "dropout, noise"),
        ({"fault": "noise"}, "one number in m"),
        ({"fault": "noise", "value": [1, 2, 3]}, "one number in m"),
        ({"fault": "dropout", "value": 1.0}, "no value"),
    ):
        with pytest.raises(ValueError, match=why):
            check_command({**base, **bad}, found)


def test_a_pack_not_known_yet_takes_any_fault_and_is_not_listed() -> None:
    """The console checks a scenario before control resolves its packs."""
    found = catalogue(_doc()["spacecraft"])
    command = {"kind": "fault", "vehicle": "chief", "component": "scanner", "fault": "melt"}
    assert check_command(command, found) == command
    assert "scanner" not in [c["name"] for c in catalogue_json(found)["chief"]]


class _Craft(FaultMixin):
    """The fault part of a vehicle, with one pack module."""

    def __init__(self, module: object) -> None:
        self.name = "chief"
        self._components = catalogue(_doc()["spacecraft"], modules=_known())["chief"]
        self._faults, self._module_nominal = {}, {}
        self._fault_modules, self._sense_cache = {}, {}
        self._wire_pack_module(self._components["scanner"], module)


def test_a_fault_holds_the_attribute_and_clearing_restores_it() -> None:
    """Each fault moves its own attribute; clearing returns what the scenario set."""
    module = SimpleNamespace(lost=False, sigma=0.02)
    craft = _Craft(module)
    craft.inject_fault("scanner", "dropout")
    craft.inject_fault("scanner", "noise", 0.5)
    assert (module.lost, module.sigma) == (True, 0.5)
    craft.clear_fault("scanner", "dropout")
    assert (module.lost, module.sigma) == (False, 0.5)
    craft.clear_fault("scanner")
    assert (module.lost, module.sigma) == (False, 0.02)


def test_a_fault_on_an_attribute_the_module_lacks_stops_the_run() -> None:
    """The message names the attribute."""
    with pytest.raises(ForgeError, match="sets sigma"):
        _Craft(SimpleNamespace(lost=False))


def test_the_world_reads_the_tables_from_its_environment() -> None:
    """Control's JSON list; anything else is refused."""
    text = json.dumps([m.model_dump() for m in _known().values()])
    assert declared({ENV: text}) == _known()
    assert declared({}) == {}
    for bad in ('{"a": 1}', "[1]", '[{"module": "x"}]', "["):
        with pytest.raises(PackModuleError):
            declared({ENV: bad})


def test_a_plan_checks_sets_and_events_against_the_installed_pack(tmp_path: Path) -> None:
    """A scenario flies once its pack is installed, and a fault the pack lacks is refused."""
    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    event = """
[[events]]
id = "blind"
at = 5.0
[events.action]
kind = "fault"
vehicle = "chief"
component = "scanner"
fault = "dropout"
"""
    path = tmp_path / "chief_scan.toml"
    text = 'external_sections = ["telemetry"]\n' + text
    body = f"{text}{PLACED}\n[addons]\npacks = ['{REF}']\n"
    path.write_text(body + SET.format(vehicle="chief") + event, encoding="utf-8")
    assert plan_scenario(path, modules=_known()).addons == [REF]
    with pytest.raises(PlanError, match="installed"):
        plan_scenario(path)
    path.write_text(path.read_text().replace('"dropout"', '"melt"'), encoding="utf-8")
    with pytest.raises(PlanError, match="dropout, noise"):
        plan_scenario(path, modules=_known())


def test_the_store_answers_for_a_scenarios_packs(tmp_path: Path) -> None:
    """None until every pack is installed, so nothing is refused for want of one."""
    store = PackStore(tmp_path / "packs")
    doc = {"addons": {"packs": [REF]}}
    assert store.modules({}) == {}
    assert store.modules(doc) is None
