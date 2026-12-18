"""Memory management: ``[memory.<vehicle>]`` starts MM, MD and CS and fills CS's tables."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from codegen.emit_startup import load_apps, select_apps
from codegen.emit_tables import render_checksums, vehicle_header
from sim.memory import TABLES, Memory, MemorySectionError, sections
from sim.parts import load_registry

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"
LESSON = SCENARIOS / "lesson_memory_upset.toml"
MEMORY_APPS = {"mm", "md", "cs"}


def _doc(memory: Any) -> dict[str, Any]:  # noqa: ANN401 - a TOML value
    return {"spacecraft": [{"name": "chief"}], "memory": memory}


def test_a_memory_section_defaults_to_the_baseline_tables_and_the_core() -> None:
    """An empty section checksums every baseline app's table and the cFE core."""
    memory = sections(_doc({"chief": {}}))["chief"]
    assert memory.tables == list(TABLES) and memory.core


@pytest.mark.parametrize(
    ("memory", "match"),
    [
        ({"deputy": {}}, "names no spacecraft"),
        ({"chief": {"tables": ["limits"]}}, "APP.Name"),
        ({"chief": {"tables": ["FCS.Limits", "FCS.Limits"]}}, "repeats"),
        ({"chief": {"tables": []}}, "tables"),
        ({"chief": {"core": True, "eeprom": True}}, "eeprom"),
        (["chief"], r"\[memory.<vehicle>\]"),
    ],
)
def test_a_bad_memory_section_is_refused(memory: Any, match: str) -> None:  # noqa: ANN401
    """Unknown vehicles, malformed or repeated table names and unknown keys are refused."""
    with pytest.raises(MemorySectionError, match=match):
        sections(_doc(memory))


def test_only_a_declared_vehicle_runs_mm_md_and_cs() -> None:
    """The lesson's chief starts the three apps, CS last of them; chief.toml starts none."""
    apps, parts = load_apps(), load_registry()
    lesson = [row.name for row in select_apps(apps, parts, LESSON, "chief")]
    assert MEMORY_APPS <= set(lesson)
    assert lesson.index("mm") < lesson.index("md") < lesson.index("cs") < lesson.index("sc")
    bare = {row.name for row in select_apps(apps, parts, SCENARIOS / "chief.toml", "chief")}
    assert not MEMORY_APPS & bare


def test_the_cs_rows_name_each_declared_table() -> None:
    """CS's generated rows hold one named entry per table and the core's checksum state."""
    text = "\n".join(render_checksums(Memory(tables=["FCS.Limits", "EPS.Shed"], core=False)))
    assert 'ORRERY_CS_TABLE("FCS.Limits"), \\' in text
    assert 'ORRERY_CS_TABLE("EPS.Shed"), \\' in text
    assert "ORRERY_CS_TABLES_COUNT 2u" in text
    assert "ORRERY_CS_CORE_STATE CS_ChecksumState_DISABLED" in text
    empty = "\n".join(render_checksums(None))
    assert "ORRERY_CS_TABLES_COUNT 0u" in empty and "    {0}, \\" in empty


def test_the_lesson_header_carries_its_tables() -> None:
    """The lesson's vehicle header checksums the three FCS tables and the core."""
    header = vehicle_header(LESSON, "chief")
    doc = tomllib.loads(LESSON.read_text(encoding="utf-8"))
    for name in doc["memory"]["chief"]["tables"]:
        assert f'ORRERY_CS_TABLE("{name}")' in header
    assert "ORRERY_CS_CORE_STATE CS_ChecksumState_ENABLED" in header
