"""The COSMOS plugin generated per scenario: targets, ports, limits, gem and digest."""

from __future__ import annotations

import gzip
import io
import re
import shutil
import tarfile
from pathlib import Path

import pytest

from codegen import emit_plugin
from sim.fleet import cfdp_route, scenario_vehicles

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"


@pytest.fixture(scope="module")
def pair(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The pair_ops plugin generated from a copy of the scenario outside the repo."""
    root = tmp_path_factory.mktemp("pair")
    scenario = root / "pair_ops.toml"
    shutil.copy(SCENARIOS / "pair_ops.toml", scenario)
    emit_plugin.write_plugin(scenario, root / "plugin")
    return root / "plugin"


def test_the_committed_plugin_is_the_generated_pair_ops_plugin(pair: Path) -> None:
    """cosmos_plugin/ holds exactly what control installs for pair_ops."""
    committed = emit_plugin.gem_files(emit_plugin.PLUGIN)
    assert committed == emit_plugin.gem_files(pair), "file lists differ; run regen_defs.sh"
    for rel in committed:
        assert (emit_plugin.PLUGIN / rel).read_bytes() == (pair / rel).read_bytes(), (
            f"{rel} differs from the generated pair_ops plugin; run scripts/regen_defs.sh"
        )
    assert emit_plugin.digest(pair) == emit_plugin.digest(emit_plugin.PLUGIN)


def test_targets_and_interfaces_are_named_for_the_vehicles(tmp_path: Path) -> None:
    """A 20-vehicle fleet gets SAT_ and TRUTH_ targets per vehicle on its slot's ports."""
    vehicles = emit_plugin.write_plugin(SCENARIOS / "sat_train.toml", tmp_path)
    targets = sorted(p.name for p in (tmp_path / "targets").iterdir())
    names = [v.name.upper() for v in vehicles]
    assert targets == sorted([f"SAT_{n}" for n in names] + [f"TRUTH_{n}" for n in names])
    raw = (tmp_path / "plugin.txt").read_text()
    text = emit_plugin.fill(
        raw.replace("<%= link_host %>", "LINK").replace("<%= truth_host %>", "TRUTH"), raw
    )
    ports = dict(re.findall(r"^INTERFACE (\S+) \S+ (?:LINK|TRUTH) (\d+) \d+", text, re.M))
    for v in vehicles:
        assert ports[f"{v.cosmos_target}_INT"] == str(v.ports.uplink)
        assert ports[f"{v.truth_target}_INT"] == str(v.ports.truth_tcp)


def test_a_plugin_without_truth_carries_flight_targets_only(tmp_path: Path) -> None:
    """With truth left out, no TRUTH_ target, interface or limits file is written."""
    vehicles = emit_plugin.write_plugin(SCENARIOS / "pair_ops.toml", tmp_path, truth=False)
    targets = sorted(p.name for p in (tmp_path / "targets").iterdir())
    assert targets == sorted(v.cosmos_target for v in vehicles)
    assert "TRUTH_" not in (tmp_path / "plugin.txt").read_text().split("VARIABLE", 1)[1]


def test_renamed_defs_name_only_their_own_target(tmp_path: Path) -> None:
    """Every TELEMETRY and COMMAND line of a vehicle's defs names that vehicle's target."""
    emit_plugin.write_plugin(SCENARIOS / "fuel.toml", tmp_path)
    defs = tmp_path / "targets" / "SAT_BURN" / "cmd_tlm"
    heads = re.findall(r"^(?:TELEMETRY|COMMAND) (\S+) ", _read(defs), re.M)
    assert heads and set(heads) == {"SAT_BURN"}, f"defs name {sorted(set(heads))}"


def _read(folder: Path) -> str:
    return "".join(p.read_text() for p in sorted(folder.glob("*_def.txt")))


def test_limits_follow_the_flown_vehicles_fuel(tmp_path: Path) -> None:
    """A vehicle's fuel limits scale from its own tank, not pair_ops'."""
    emit_plugin.write_plugin(SCENARIOS / "fuel.toml", tmp_path)
    limits = (tmp_path / "targets/SAT_BURN/cmd_tlm/sat_burn_tlm_limits.txt").read_text()
    assert "# bounds: fuel_mass 0.05" in limits, limits[:400]


def test_procedures_carry_the_vehicles_cfdp_engine(pair: Path) -> None:
    """The deputy's procedures name the deputy's CFDP engine and interface."""
    route = cfdp_route(scenario_vehicles(SCENARIOS / "pair_ops.toml")[1])
    plugin = (pair / "plugin.txt").read_text()
    text = emit_plugin.fill(
        (pair / "targets/SAT_DEPUTY/procedures/fcs_table_load.py").read_text(), plugin
    )
    assert f"CFDP_INTERFACE = {route.interface!r}" in text
    assert f'CFDP_ENGINE = ["{route.microservice}", "{route.prefix}", {route.port}]' in text


def test_every_target_name_is_a_plugin_variable_defaulting_to_the_vehicle_name(
    pair: Path,
) -> None:
    """Targets, interfaces, screens and procedures follow the installer's names."""
    plugin = (pair / "plugin.txt").read_text()
    assert "VARIABLE sat_chief SAT_CHIEF" in plugin
    assert "VARIABLE truth_deputy TRUTH_DEPUTY" in plugin
    assert "VARIABLE cfdp_deputy CFDP_DEPUTY" in plugin
    assert "TARGET SAT_CHIEF <%= sat_chief %>" in plugin
    assert "INTERFACE <%= sat_chief %>_INT " in plugin
    assert "  MAP_TARGET <%= truth_chief %>" in plugin
    literal = re.compile(r"\b(SAT|TRUTH|CFDP)_(CHIEF|DEPUTY)\b|/cfdp-(chief|deputy)\b")
    for path in (pair / "targets").rglob("*"):
        if path.is_file() and path.parent.name != "cmd_tlm":
            hit = literal.search(path.read_text())
            assert hit is None, f"{path.relative_to(pair)} names {hit and hit[0]} literally"
    renamed = {"sat_deputy": "SAT_DEPUTY_B", "cfdp_deputy": "CFDP_DEPUTY_B"}
    text = (pair / "targets/SAT_DEPUTY/procedures/playback.py").read_text()
    text = emit_plugin.fill(text, plugin, **renamed)
    assert 'TARGET = "SAT_DEPUTY_B"' in text
    assert "CFDP_INTERFACE = 'CFDP_DEPUTY_B_INT'" in text
    assert '["CFDP_DEPUTY_B", "/cfdp-deputy-b", ' in text


def test_a_target_name_never_matches_inside_a_longer_one(tmp_path: Path) -> None:
    """SAT_CHIEF and SAT_CHIEF_B are separate variables; _INT follows its target."""
    scenario = tmp_path / "s.toml"
    scenario.write_text('[[spacecraft]]\nname = "chief"\n[[spacecraft]]\nname = "chief_b"\n')
    vehicles = scenario_vehicles(scenario)
    text = "SAT_CHIEF|SAT_CHIEF_B|SAT_CHIEF_INT|SAT_CHIEF_B_INT|SAT_CHIEF_HK|CFDP_CHIEF_B"
    assert emit_plugin.templatize(text, vehicles).split("|") == [
        "<%= sat_chief %>",
        "<%= sat_chief_b %>",
        "<%= sat_chief %>_INT",
        "<%= sat_chief_b %>_INT",
        "SAT_CHIEF_HK",
        "<%= cfdp_chief_b %>",
    ]


def test_each_run_packs_a_gem_of_its_own_name() -> None:
    """COSMOS keeps one version per gem name, so a scenario's runs on other slots differ."""
    assert emit_plugin.gem_name("pair_ops", 0) != emit_plugin.gem_name("pair_ops", 3)
    assert emit_plugin.gem_name("pair_ops", 0) != emit_plugin.gem_name("fuel", 0)
    assert emit_plugin.gem_name("Pair_Ops", 3).startswith(emit_plugin.GEM_NAME + "-")


def test_the_digest_follows_content_not_the_scenario_path(pair: Path, tmp_path: Path) -> None:
    """The same scenario at another path packs the same version; another scenario does not."""
    emit_plugin.write_plugin(SCENARIOS / "pair_ops.toml", tmp_path / "same")
    emit_plugin.write_plugin(SCENARIOS / "fuel.toml", tmp_path / "other")
    assert emit_plugin.gem_version(tmp_path / "same") == emit_plugin.gem_version(pair)
    assert emit_plugin.gem_version(tmp_path / "other") != emit_plugin.gem_version(pair)


def test_the_gem_carries_the_plugin_and_names_its_version(pair: Path, tmp_path: Path) -> None:
    """The gem is a RubyGems tar of every plugin file whose spec names the version."""
    gem = emit_plugin.build_gem(pair, tmp_path)
    version = emit_plugin.gem_version(pair)
    assert gem.name == f"openc3-cosmos-orrery-{version}.gem"
    with tarfile.open(gem) as outer:
        names = outer.getnames()
        metadata = gzip.decompress(_member(outer, "metadata.gz")).decode()
        data = _member(outer, "data.tar.gz")
    assert names == ["metadata.gz", "data.tar.gz", "checksums.yaml.gz"]
    assert f"  version: {version}\n" in metadata
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as inner:
        packed = sorted(inner.getnames())
    assert packed == sorted(p.as_posix() for p in emit_plugin.gem_files(pair))
    assert emit_plugin.build_gem(pair, tmp_path / "again").read_bytes() == gem.read_bytes()


def _member(tar: tarfile.TarFile, name: str) -> bytes:
    member = tar.extractfile(name)
    assert member is not None, f"the gem has no {name}"
    return member.read()


def test_cfdp_plugin_has_one_engine_per_vehicle_on_its_ground_port() -> None:
    """Each vehicle's engine dials its own CFDP ground port with 2-byte transaction ids."""
    vehicles = scenario_vehicles(SCENARIOS / "pair_ops.toml")
    text = "\n".join(emit_plugin.cfdp_plugin_lines(vehicles, "/root"))
    for v in vehicles:
        r = cfdp_route(v)
        block = text[text.index(f"MICROSERVICE CFDP {r.microservice}") :]
        block = block[: block.index("MAP_TARGET")]
        assert f"PORT {r.port}" in block and f"ROUTE_PREFIX {r.prefix}" in block
        assert f"OPTION cmd_info {r.target} CFDP_PDU PDU" in block
        assert f"INTERFACE {r.interface} tcpip_client_interface.rb" in block
        assert f" {v.ports.cfdp} {v.ports.cfdp} " in block
        assert block.count("OPTION sequence_number_length 1") == 2


def test_a_pack_spacecraft_gets_its_pack_target_and_nothing_of_orrerys(tmp_path: Path) -> None:
    """The pack's target lands under the spacecraft's name; orrery's defs go to the others."""
    pack = emit_plugin.PackTarget(
        "DEMO_SAT",
        {
            "cmd_tlm/tlm.txt": b'TELEMETRY DEMO_SAT HK LITTLE_ENDIAN "hk"\n',
            "screens/hk.txt": b"SCREEN AUTO AUTO 1.0\nLABELVALUE DEMO_SAT HK RECEIVED_COUNT\n",
        },
    )
    vehicles = emit_plugin.write_plugin(
        SCENARIOS / "pair_ops.toml", tmp_path, truth=True, packs={"chief": pack}
    )
    chief = next(v for v in vehicles if v.name == "chief")
    target = tmp_path / "targets" / chief.cosmos_target
    assert sorted(p.relative_to(target).as_posix() for p in target.rglob("*.txt")) == [
        "cmd_tlm/tlm.txt",
        "screens/hk.txt",
    ], "a pack spacecraft carries its pack's files and none of orrery's"
    text = (target / "cmd_tlm" / "tlm.txt").read_text()
    assert f"TELEMETRY {chief.cosmos_target} HK" in text and "DEMO_SAT" not in text
    assert (tmp_path / "targets" / chief.truth_target).is_dir(), "truth serves a pack too"
    deputy = next(v for v in vehicles if v.name == "deputy")
    assert list((tmp_path / "targets" / deputy.cosmos_target / "cmd_tlm").glob("*_tlm_def.txt"))
    assert f"TARGET {chief.cosmos_target}" in (tmp_path / "plugin.txt").read_text()


def test_a_plugin_moves_to_another_runs_ports_by_its_variables(pair: Path) -> None:
    """Filling the port variables with other ports moves the interfaces and nothing else."""
    raw = (pair / "plugin.txt").read_text()
    moved = emit_plugin.fill(raw, raw, port_uplink_chief="5063", port_downlink_chief="5062")
    usual = emit_plugin.fill(raw, raw)
    changed = [
        (a, b) for a, b in zip(usual.splitlines(), moved.splitlines(), strict=True) if a != b
    ]
    assert len(changed) == 1, f"expected one interface to move, saw {changed}"
    assert " 5051 5050 " in changed[0][0] and " 5063 5062 " in changed[0][1], changed
