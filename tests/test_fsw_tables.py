"""Table specs, scenario defaults and table files agree with the flight software."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from codegen.emit_tables import default_header, macro, vehicle_header
from codegen.emit_tables import main as emit_tables
from control.plan import plan_scenario
from sim.fsw_tables import (
    DUMP_DESCRIPTION,
    GAINS,
    HEATER_SLOTS,
    LIMITS,
    SETPOINTS,
    SHED,
    SWITCH_SLOTS,
    TABLES,
    TableError,
    build_image,
    main,
    merged,
    read_file,
    scenario_defaults,
)

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"
FCS = REPO / "cfs_mission" / "mission" / "apps" / "fcs"
BUILT = REPO / "cfs_mission" / "mission" / "build" / "tables" / "staging" / "cpu1" / "cf"


def _scenario(tmp_path: Path, wheels: str) -> Path:
    path = tmp_path / "one.toml"
    path.write_text(f'[[spacecraft]]\nname = "solo"\n{wheels}', encoding="utf-8")
    return path


def test_lesson_defaults_are_the_flown_constants() -> None:
    """The lesson's chief ships Kp 60/50/45 and a 596.6 rad/s trip (95 % of 628 rad/s)."""
    values = scenario_defaults(SCENARIOS / "lesson_wheel_failure.toml", "chief")
    assert values[GAINS.name] == {"Kp": [60.0, 50.0, 45.0]}
    assert values[LIMITS.name] == {
        "WheelLimit": 596.6,
        "SensorStallBeats": 2,
        "OnboardMaxAge": 5,
        "BurnMaxForceN": 100.0,
        "BurnMaxDurationS": 900.0,
        "SlewDoneDeg": 0.5,
        "SlewDoneRateDps": 0.05,
        "SlewTimeoutS": 300.0,
        "SlewRearmDeg": 0.5,
        "PropArmTimeoutS": 60.0,
    }


def test_the_wheel_limit_follows_the_slowest_wheel(tmp_path: Path) -> None:
    """The trip point is 95 % of the slowest wheel; no wheels keeps the spec default."""
    wheels = (
        '[[spacecraft.effectors]]\ntype = "reactionWheels"\n'
        "[[spacecraft.effectors.wheels]]\nmax_speed = 400.0\n"
        "[[spacecraft.effectors.wheels]]\nmax_speed = 628.0\n"
    )
    assert (
        scenario_defaults(_scenario(tmp_path, wheels), "solo")[LIMITS.name]["WheelLimit"] == 380.0
    )
    bare = scenario_defaults(_scenario(tmp_path, ""), "solo")
    assert bare[LIMITS.name]["WheelLimit"] == 596.6


def test_a_wheel_the_validator_would_refuse_stops_the_plan(tmp_path: Path) -> None:
    """A wheel so fast its trip point exceeds the validator's bound is refused before building."""
    wheels = (
        '[[spacecraft.effectors]]\ntype = "reactionWheels"\n'
        "[[spacecraft.effectors.wheels]]\nmax_speed = 20000.0\n"
    )
    with pytest.raises(TableError, match=r"WheelLimit: 19000 outside \(0, 10000\]"):
        scenario_defaults(_scenario(tmp_path, wheels), "solo")


def test_each_spacecraft_of_a_plan_carries_its_table_header() -> None:
    """A run plan gives every spacecraft the header its default images build from."""
    plan = plan_scenario(SCENARIOS / "pair_ops.toml")
    for vehicle in plan.vehicles:
        assert vehicle.tables_header == vehicle_header(SCENARIOS / "pair_ops.toml", vehicle.name)
        assert "#define ORRERY_FCS_LIMITS_WHEEL_LIMIT 596.6" in vehicle.tables_header


def test_an_image_round_trips_and_names_its_table() -> None:
    """A built image decodes to the same values, behind the cFE file and table headers."""
    values = {"Kp": [11.0, 12.0, 13.0]}
    image = build_image(GAINS.name, values, description="drill")
    assert len(image) == 64 + 52 + 24
    assert struct.unpack_from(">3I", image, 0) == (0x63464531, 8, 64)
    decoded = read_file(image)
    assert (decoded.name, decoded.description, decoded.values) == ("FCS.Gains", "drill", values)


def test_a_dump_reads_despite_the_offset_cfe_leaves_unset() -> None:
    """A DUMP decodes despite stray bytes in Offset and the name tail; a load image does not."""
    image = bytearray(build_image(GAINS.name, {"Kp": [11.0, 12.0, 13.0]}, description="x"))
    image[64:72] = bytes.fromhex("ba969d680000759c")
    image[115] = 0x75
    with pytest.raises(TableError, match="partial image"):
        read_file(bytes(image))
    image[32:64] = DUMP_DESCRIPTION.encode().ljust(32, b"\0")
    dumped = read_file(bytes(image))
    assert (dumped.name, dumped.values) == ("FCS.Gains", {"Kp": [11.0, 12.0, 13.0]})


def test_a_refused_value_is_named_unless_unchecked() -> None:
    """Out-of-range fields are refused by name; an unchecked build makes the drill image."""
    bad = {**LIMITS.defaults(), "WheelLimit": -1.0, "SensorStallBeats": 0}
    with pytest.raises(TableError, match=r"WheelLimit: -1 outside .*SensorStallBeats: 0 outside"):
        build_image(LIMITS.name, bad)
    assert read_file(build_image(LIMITS.name, bad, checked=False)).values["WheelLimit"] == -1.0
    with pytest.raises(TableError, match=r"Kp\[1\]: 0 outside"):
        build_image(GAINS.name, {"Kp": [1.0, 0.0, 1.0]})
    with pytest.raises(TableError, match="no table"):
        build_image("FCS.Nope", {})


def test_partial_values_merge_over_the_base() -> None:
    """A values file names only the fields it changes, nested as TOML or dotted as JSON."""
    base = {name: spec.defaults() for name, spec in TABLES.items()}
    toml_style = merged(base, {"FCS": {"Limits": {"WheelLimit": 300.0}}})
    json_style = merged(base, {"FCS.Limits": {"WheelLimit": 300.0}})
    assert toml_style == json_style
    assert toml_style[LIMITS.name]["WheelLimit"] == 300.0
    assert toml_style[LIMITS.name]["SensorStallBeats"] == 2
    assert GAINS.name not in toml_style


def test_the_validator_bounds_match_fcs_tbl_h() -> None:
    """Every bound in fcs_tbl.h equals the spec's, so a ground check predicts the flight one."""
    header = (FCS / "fsw" / "inc" / "fcs_tbl.h").read_text(encoding="utf-8")
    defines = {k: float(v) for k, v in re.findall(r"#define (FCS_TBL_\w+)\s+([\d.]+)", header)}
    fields = {f.name: f for spec in TABLES.values() for f in spec.fields}
    assert defines["FCS_TBL_KP_MAX"] == fields["Kp"].high
    assert defines["FCS_TBL_WHEEL_LIMIT_MAX"] == fields["WheelLimit"].high
    assert defines["FCS_TBL_STALL_BEATS_MIN"] == fields["SensorStallBeats"].low
    assert defines["FCS_TBL_STALL_BEATS_MAX"] == fields["SensorStallBeats"].high
    assert defines["FCS_TBL_ONBOARD_AGE_MAX"] == fields["OnboardMaxAge"].high
    assert defines["FCS_TBL_BURN_FORCE_MAX_N"] == fields["BurnMaxForceN"].high
    assert defines["FCS_TBL_BURN_DURATION_MAX_S"] == fields["BurnMaxDurationS"].high
    assert defines["FCS_TBL_SLEW_DONE_MAX_DEG"] == fields["SlewDoneDeg"].high
    assert defines["FCS_TBL_SLEW_RATE_MAX_DPS"] == fields["SlewDoneRateDps"].high
    assert defines["FCS_TBL_SLEW_TIMEOUT_MAX_S"] == fields["SlewTimeoutS"].high
    assert defines["FCS_TBL_SLEW_REARM_MAX_DEG"] == fields["SlewRearmDeg"].high
    assert defines["FCS_TBL_PROP_ARM_MAX_S"] == fields["PropArmTimeoutS"].high
    sizes = dict(re.findall(r"sizeof\((FCS_\w+Tbl_t)\) == (\d+)", header))
    assert int(sizes["FCS_GainsTbl_t"]) == GAINS.size
    assert int(sizes["FCS_LimitsTbl_t"]) == LIMITS.size


def test_the_eps_and_thermal_bounds_match_their_headers() -> None:
    """eps_tbl.h and thermal_tbl.h hold the spec's bounds and sizes."""
    apps = FCS.parent
    eps = (apps / "eps" / "fsw" / "inc" / "eps_tbl.h").read_text(encoding="utf-8")
    thermal = (apps / "thermal" / "fsw" / "inc" / "thermal_tbl.h").read_text(encoding="utf-8")
    defines = {
        k: float(v)
        for k, v in re.findall(r"#define ((?:EPS|THERMAL)_TBL_\w+)\s+(-?[\d.]+)", eps + thermal)
    }
    fields = {f"{s.name}.{f.name}": f for s in (SHED, SETPOINTS) for f in s.fields}
    assert defines["EPS_TBL_SWITCHES"] == SWITCH_SLOTS == fields["EPS.Shed.ShedPriority"].high
    assert defines["EPS_TBL_ARM_TIMEOUT_MAX_S"] == fields["EPS.Shed.ArmTimeoutS"].high
    assert defines["EPS_TBL_PERSIST_MIN"] == fields["EPS.Shed.ShedPersistFrames"].low
    assert defines["EPS_TBL_PERSIST_MAX"] == fields["EPS.Shed.ShedPersistFrames"].high
    assert defines["THERMAL_TBL_HEATERS"] == HEATER_SLOTS
    assert defines["THERMAL_TBL_TEMP_MIN_C"] == fields["THERMAL.Setpoints.LowC"].low
    assert defines["THERMAL_TBL_TEMP_MAX_C"] == fields["THERMAL.Setpoints.HighC"].high
    assert defines["THERMAL_TBL_GAUGE_MAX"] == fields["THERMAL.Setpoints.GaugeId"].high
    sizes = dict(re.findall(r"sizeof\((\w+Tbl_t)\) == (\d+)", eps + thermal))
    assert int(sizes["EPS_ShedTbl_t"]) == SHED.size
    assert int(sizes["THERMAL_SetpointsTbl_t"]) == SETPOINTS.size


def test_the_table_sources_use_only_generated_macros() -> None:
    """Every ORRERY_ macro the table sources read is one the generator defines."""
    header = default_header()
    for spec in TABLES.values():
        for field in spec.fields:
            assert f"#define {macro(spec.name, field.name)} " in header
    for source in FCS.parent.glob("*/fsw/tables/*.c"):
        for used in re.findall(r"\bORRERY_\w+", source.read_text(encoding="utf-8")):
            assert f"#define {used} " in header, f"{source.name} reads {used}, never generated"


@pytest.mark.parametrize("name", list(TABLES))
def test_the_ground_image_equals_the_built_default(name: str) -> None:
    """With the default header, the ground image is byte for byte the image elf2cfetbl built."""
    spec = TABLES[name]
    built = BUILT / Path(spec.file).name
    if not built.is_file():
        pytest.skip(f"no all-parts build here ({built})")
    flight = built.read_bytes()
    ground = build_image(name, spec.defaults())
    assert ground[:24] + ground[32:] == flight[:24] + flight[32:], "image differs past the clock"


def test_the_cli_builds_and_shows_an_image(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``build`` writes one image per named table and ``show`` prints its values back."""
    values = tmp_path / "retune.toml"
    values.write_text("[FCS.Gains]\nKp = [25.0, 25.0, 25.0]\n", encoding="utf-8")
    assert main(["build", str(values), "--out", str(tmp_path)]) == 0
    image = tmp_path / "fcs_gains.tbl"
    assert main(["show", str(image)]) == 0
    assert "Kp = [25.0, 25.0, 25.0]" in capsys.readouterr().out
    values.write_text("[FCS.Gains]\nKp = [25.0, -1.0, 25.0]\n", encoding="utf-8")
    assert main(["build", str(values), "--out", str(tmp_path)]) == 1
    assert "Kp[1]: -1 outside (0, 2000]" in capsys.readouterr().err


def test_emit_tables_leaves_an_unchanged_header_untouched(tmp_path: Path) -> None:
    """Regenerating the same header keeps its mtime; a stale one is rewritten."""
    out = tmp_path / "orrery_tables.h"
    out.write_text("stale\n", encoding="utf-8")
    assert emit_tables(["--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == default_header()
    first = out.stat().st_mtime_ns
    assert emit_tables(["--out", str(out)]) == 0
    assert out.stat().st_mtime_ns == first, "an identical header was rewritten"
