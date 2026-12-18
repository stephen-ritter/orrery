"""cFE ES startup table generated per vehicle from the scenario (`codegen/emit_startup.py`).

The all-parts table equals the cmake fallback, records follow the ES grammar, payload apps start
only where a scenario mounts their part, unmet `requires` are rejected, and written tables match.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from codegen.emit_startup import (
    StartupTableError,
    check_tables,
    load_apps,
    render_rows,
    select_apps,
    startup_table,
    table_path,
    write_tables,
)
from control.plan import plan_scenario
from sim.parts import REPO, load_registry

SCENARIOS = REPO / "sim" / "scenarios"
DEFS = REPO / "cfs_mission" / "mission" / "orrery_defs"


def _tokens(table: str) -> list[tuple[str, ...]]:
    """Return a table's records as field tuples, ignoring whitespace as ES does."""
    return [
        tuple(field.strip() for field in line.rstrip(";").split(",")) for line in table.splitlines()
    ]


def _cmake_default() -> list[tuple[str, ...]]:
    """Return the build-time fallback records from generate_startup.cmake.

    Also checks that every app the fallback starts, except cfe_assert, is in a build list in
    targets.cmake.
    """
    cmake = (DEFS / "generate_startup.cmake").read_text(encoding="utf-8")
    records = [
        tuple(field.strip() for field in line.split(","))
        for line in re.findall(r'"(CFE_[A-Z_]+, [^"]*?);\\n"', cmake)
        if "${" not in line
    ]
    targets = (DEFS / "targets.cmake").read_text(encoding="utf-8")
    # The all-parts literal plus the per-CPU list; ${} references are skipped.
    built = " ".join(
        m
        for pattern in (
            r"(?i)APPEND MISSION_GLOBAL_APPLIST ([^\n)]+)",
            r"set\(ORRERY_SCENARIO_APPLIST\s+([^)]+)\)",
            r"SET\(cpu1_APPLIST ([^\n)]+)\)",
        )
        for m in re.findall(pattern, targets)
        if "${" not in m
    ).split()
    for record in records:
        if record[1] == "cfe_assert":
            continue
        assert record[1] in built, (
            f"{record[1]}: the fallback promises an app no build list compiles"
        )
    return records


# --- all-parts table and grammar ----------------------------------------------


def test_the_union_equals_the_build_time_fallback() -> None:
    """The generator's all-parts table equals the generate_startup.cmake fallback."""
    apps, parts = load_apps(), load_registry()
    union = _tokens(startup_table(apps, parts, None, None))
    fallback = _cmake_default()
    assert union == fallback, "registry/apps.toml and generate_startup.cmake drifted"


def test_union_records_obey_the_startup_grammar() -> None:
    """Each record has eight comma-separated fields, ends with ';' and contains no '!'."""
    apps, parts = load_apps(), load_registry()
    records = render_rows(select_apps(apps, parts, None, None))
    assert records
    for line in records:
        assert line.endswith(";")
        assert "!" not in line
        fields = [field.strip() for field in line.rstrip(";").split(",")]
        assert len(fields) == 8, line
        assert fields[0] in ("CFE_APP", "CFE_TASK", "CFE_LIB", "CFE_DRIVER")
        assert all(fields[1:5]), line
        assert fields[5].isdigit() and fields[7].isdigit(), line


# --- payload apps start only where mounted ------------------------------------


#: Apps a scenario section or part wakes: none of chief.toml's or the pair's.
OPTIONAL_APPS = (
    "cam",
    "lc",
    "eps",
    "thermal",
    "ds",
    "fm",
    "hk",
    "payload",
    "mm",
    "md",
    "cs",
    "sbn",
)


@pytest.mark.parametrize(
    ("scenario", "vehicle", "woken"),
    [
        ("camera_ops.toml", "chief", True),
        ("camera_record.toml", "chief", True),
        ("camera_downlink.toml", "chief", True),
        ("chief.toml", "chief", False),
        ("pair_ops.toml", "chief", True),
        ("pair_ops.toml", "deputy", True),
    ],
)
def test_the_camera_authority_wakes_with_the_camera(
    scenario: str, vehicle: str, woken: bool
) -> None:
    """The cam app starts only when the scenario declares a camera for the vehicle.

    Otherwise the table equals the all-parts table without cam, lc (no fault protection),
    eps and thermal (no PDU), ds, fm and hk (no recorder), payload, mm, md and cs (no
    memory section), and sbn (no crosslink).
    """
    apps, parts = load_apps(), load_registry()
    table = _tokens(startup_table(apps, parts, SCENARIOS / scenario, vehicle))
    names = [record[1] for record in table]
    assert ("cam" in names) is woken
    assert "lc" not in names
    union = [
        record
        for record in _tokens(startup_table(apps, parts, None, None))
        if record[1] not in OPTIONAL_APPS
    ]
    without_cam = [record for record in table if record[1] != "cam"]
    assert without_cam == union


def test_an_unmounted_authority_is_a_refused_vehicle_not_a_broken_one() -> None:
    """A vehicle without payload still starts the core link, control and file apps."""
    apps, parts = load_apps(), load_registry()
    table = _tokens(startup_table(apps, parts, SCENARIOS / "chief.toml", "chief"))
    names = [record[1] for record in table]
    for plumbing in ("bsk_link", "gs_tcp", "fcs", "cf_tcp", "cf"):
        assert plumbing in names, plumbing


def test_unknown_vehicle_names_the_check_not_a_stack_trace(tmp_path: Path) -> None:
    """A vehicle not in the scenario raises `StartupTableError`."""
    scenario = tmp_path / "solo.toml"
    scenario.write_text('[[spacecraft]]\nname = "chief"\n', encoding="utf-8")
    apps, parts = load_apps(), load_registry()
    with pytest.raises(StartupTableError, match="no \\[\\[spacecraft\\]\\]"):
        startup_table(apps, parts, scenario, "ghost")


# --- app dependencies ---------------------------------------------------------

SYNTHETIC_APPS = """
[[app]]
name = "aardvark"
class = "CFE_APP"
entry = "AARDVARK_AppMain"
short = "AARDVARK"
priority = 50
stack = 32768
when = "baseline"

[[app]]
name = "bee"
class = "CFE_APP"
entry = "BEE_AppMain"
short = "BEE"
priority = 60
stack = 32768
when = "declared"
requires = ["crow"]

[[app]]
name = "crow"
class = "CFE_APP"
entry = "CROW_AppMain"
short = "CROW"
priority = 61
stack = 32768
when = "declared"
"""

SYNTHETIC_PARTS = """
[[part]]
name = "buzz"
display = "a part that brings the bee"
bskforge_type = "flower"
zmq_topic = "BUZZ"
eds_container = "LINK/Buzz"
container_bytes = 8
topic_offset = 300
topic_name = "LINK_BUZZ_TLM_TOPICID"
mid_name = "LINK_BUZZ_TLM"
consumer = "bsk_link"
fsw_apps = ["bee"]

[[part]]
name = "flock"
display = "a part that brings the crow"
bskforge_type = "tree"
zmq_topic = "FLOCK"
eds_container = "LINK/Flock"
container_bytes = 8
topic_offset = 301
topic_name = "LINK_FLOCK_TLM_TOPICID"
mid_name = "LINK_FLOCK_TLM"
consumer = "bsk_link"
fsw_apps = ["crow"]
"""


def _synthetic(tmp_path: Path) -> tuple[Path, Path, Path]:
    apps = tmp_path / "apps.toml"
    apps.write_text(SYNTHETIC_APPS, encoding="utf-8")
    parts = tmp_path / "parts.toml"
    parts.write_text(SYNTHETIC_PARTS, encoding="utf-8")
    scenario = tmp_path / "garden.toml"
    scenario.write_text(
        '[[spacecraft]]\nname = "chief"\n\n[[spacecraft.sensors]]\ntype = "flower"\n',
        encoding="utf-8",
    )
    return apps, parts, scenario


def test_entailments_refuse_with_a_sentence(tmp_path: Path) -> None:
    """Declaring an app without the app it requires raises `StartupTableError`."""
    apps_path, parts_path, scenario = _synthetic(tmp_path)
    apps, parts = load_apps(apps_path, load_registry(parts_path)), load_registry(parts_path)
    with pytest.raises(StartupTableError, match=r"bee.*requires.*crow"):
        startup_table(apps, parts, scenario, "chief")


def test_the_same_vehicle_serves_when_the_entailment_is_mounted(tmp_path: Path) -> None:
    """Mounting both parts starts both the app and the app it requires."""
    apps_path, parts_path, scenario = _synthetic(tmp_path)
    scenario.write_text(
        scenario.read_text(encoding="utf-8") + '\n[[spacecraft.sensors]]\ntype = "tree"\n',
        encoding="utf-8",
    )
    apps, parts = load_apps(apps_path, load_registry(parts_path)), load_registry(parts_path)
    names = [record[1] for record in _tokens(startup_table(apps, parts, scenario, "chief"))]
    assert "bee" in names and "crow" in names


def test_inventory_hygiene_catches_the_lying_registries(tmp_path: Path) -> None:
    """Loading rejects declared apps no part brings and parts that name unknown apps."""
    apps_path, parts_path, _ = _synthetic(tmp_path)
    lonely = parts_path.with_name("parts_lonely.toml")
    lonely.write_text(
        SYNTHETIC_PARTS.replace('fsw_apps = ["crow"]', "fsw_apps = []"), encoding="utf-8"
    )
    with pytest.raises(StartupTableError, match="no part brings"):
        load_apps(apps_path, load_registry(lonely))
    invented = parts_path.with_name("parts_invent.toml")
    invented.write_text(
        SYNTHETIC_PARTS.replace('fsw_apps = ["crow"]', 'fsw_apps = ["crow", "dragon"]'),
        encoding="utf-8",
    )
    with pytest.raises(StartupTableError, match="inventory lacks"):
        load_apps(apps_path, load_registry(invented))


def test_reserved_grammar_characters_are_refused_by_the_inventory(tmp_path: Path) -> None:
    """An app field containing ';' is rejected at load."""
    apps_path, parts_path, _ = _synthetic(tmp_path)
    broken = apps_path.with_name("apps_broken.toml")
    broken.write_text(
        SYNTHETIC_APPS.replace('short = "BEE"', 'short = "BEE; EVIL"'),
        encoding="utf-8",
    )
    with pytest.raises(StartupTableError, match="reserved"):
        load_apps(broken, load_registry(parts_path))


# --- writing tables ---------------------------------------------------------

REAL_SCENARIO = SCENARIOS / "pair_ops.toml"


def test_write_stack_lands_every_vehicle_sweeps_every_ghost(tmp_path: Path) -> None:
    """`write_tables` writes a table per vehicle and removes tables for other vehicles."""
    ghost = tmp_path / "cfe_es_startup.deceased.scr"
    ghost.write_text("CFE_APP, ghost, NOBODY, G, 1, 1, 0x0, 0;\n", encoding="utf-8")
    written = write_tables(tmp_path, REAL_SCENARIO)
    assert {path.name for path in written} == {
        "cfe_es_startup.chief.scr",
        "cfe_es_startup.deputy.scr",
    }
    assert not ghost.exists(), "a stale table from a dead scenario outlived the sweep"
    assert check_tables(tmp_path, REAL_SCENARIO) == []


def test_write_stack_is_idempotent(tmp_path: Path) -> None:
    """Writing the tables twice produces identical bytes."""
    first = {path.name: path.read_bytes() for path in write_tables(tmp_path, REAL_SCENARIO)}
    second = {path.name: path.read_bytes() for path in write_tables(tmp_path, REAL_SCENARIO)}
    assert first == second


def test_check_stack_names_a_stale_table(tmp_path: Path) -> None:
    """`check_tables` reports a table that no longer matches the scenario."""
    write_tables(tmp_path, REAL_SCENARIO)
    stale = table_path(tmp_path, "chief")
    stale.write_text(
        stale.read_text(encoding="utf-8").replace(
            "gs_tcp, GS_TCP_AppMain", "gs_tcp, GS_TCP_AppMain, GHOST"
        ),
        encoding="utf-8",
    )
    problems = check_tables(tmp_path, REAL_SCENARIO)
    assert any("stale" in line for line in problems)


def test_check_stack_refuses_a_vehicle_booting_the_fallback(tmp_path: Path) -> None:
    """`check_tables` reports a vehicle with no written table."""
    write_tables(tmp_path, REAL_SCENARIO)
    table_path(tmp_path, "deputy").unlink()
    problems = check_tables(tmp_path, REAL_SCENARIO)
    assert any("deputy" in line and "not written" in line for line in problems)


# --- the launch path ------------------------------------------------------------


def test_each_spacecraft_boots_on_its_own_table_and_says_so() -> None:
    """Control plans one table per spacecraft, the core announces it, and boot waits for that.

    The mission run's ``scope`` stage verifies this live.
    """
    plan = plan_scenario(REAL_SCENARIO)
    for vehicle in plan.vehicles:
        assert vehicle.startup_table == startup_table(
            load_apps(), load_registry(), REAL_SCENARIO, vehicle.name
        ), f"{vehicle.name} would boot another table than the one emit_startup renders"
    boot = (REPO / "cfs_mission/mission/orrery_defs/cpu1/container-start").read_text(
        encoding="utf-8"
    )
    assert "ORRERY_VEHICLE" in boot and "startup table:" in boot
    backend = (REPO / "control" / "backend.py").read_text(encoding="utf-8")
    assert "startup table: scenario table" in backend, "boot does not wait for the table line"


def test_write_stack_scoped_to_one_vehicle_lands_only_its_table(tmp_path: Path) -> None:
    """Scoped to one vehicle, `write_tables` writes its table and `check_tables` reports others.

    The directory is cleared first; another vehicle's table found there is an error.
    """
    written = write_tables(tmp_path, REAL_SCENARIO, ["chief"])
    assert [path.name for path in written] == ["cfe_es_startup.chief.scr"]
    assert not (tmp_path / "cfe_es_startup.deputy.scr").exists()
    assert check_tables(tmp_path, REAL_SCENARIO, ["chief"]) == []
    stray = table_path(tmp_path, "deputy")
    stray.write_text("CFE_APP, ghost, NOBODY, G, 1, 1, 0x0, 0;\n", encoding="utf-8")
    problems = check_tables(tmp_path, REAL_SCENARIO, ["chief"])
    assert any("deputy" in p and "must not carry" in p for p in problems), problems


def test_write_stack_refuses_a_vehicle_the_world_never_wrote(tmp_path: Path) -> None:
    """Scoping to a vehicle not in the scenario raises `StartupTableError`."""
    with pytest.raises(StartupTableError, match=r"no \[\[spacecraft\]\]"):
        write_tables(tmp_path, REAL_SCENARIO, ["ghost"])


@pytest.mark.parametrize(
    ("scenario", "started"),
    [("fault_protection_overspeed.toml", True), ("lesson_wheel_failure.toml", False)],
)
def test_lc_starts_where_the_scenario_declares_fault_protection(
    scenario: str, started: bool
) -> None:
    """The LC app starts, before SC, exactly when the scenario declares fault protection."""
    apps, parts = load_apps(), load_registry()
    names = [r[1] for r in _tokens(startup_table(apps, parts, SCENARIOS / scenario, "chief"))]
    assert ("lc" in names) is started, names
    if started:
        assert names.index("lc") < names.index("sc"), names


def test_an_unknown_when_is_refused(tmp_path: Path) -> None:
    """A registry row whose ``when`` is not baseline, declared or fault_protection is refused."""
    text = (REPO / "registry" / "apps.toml").read_text(encoding="utf-8")
    bad = tmp_path / "apps.toml"
    bad.write_text(text.replace('when = "fault_protection"', 'when = "sometimes"'), "utf-8")
    with pytest.raises(StartupTableError, match="sometimes"):
        load_apps(bad)
