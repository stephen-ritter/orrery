"""Planning before launch: a scenario's opening state and the drafts the world hosts."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from services import world as world_service
from services.agent import HttpError
from services.world import Settings, World
from sim.opening import opening, opening_pairs
from sim.scenario_events import load_document

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
DRAFT = "draft-0123456789abcdef"


def _copy(tmp_path: Path, stem: str) -> Path:
    path = tmp_path / f"{stem}.toml"
    path.write_text((SCENARIOS / f"{stem}.toml").read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_the_opening_state_follows_the_first_tick_with_every_reading(tmp_path: Path) -> None:
    """The snapshot is one tick in, with a GNSS fix, and leaves nothing beside the scenario."""
    path = _copy(tmp_path, "approach")
    snapshot = opening(path)
    assert (snapshot.tick, snapshot.t) == (1, 1.0), snapshot
    assert all(v.fix_r_N for v in snapshot.vehicles), "a receiver has no fix"
    assert [p.name for p in tmp_path.iterdir()] == ["approach.toml"]
    pair = opening_pairs(load_document(path), snapshot.to_dict())[0]
    assert (pair["spacecraft"], pair["zone_m"]) == ("chaser", 200.0), pair
    assert pair["ric_m"] == pytest.approx([0.0, -3000.0, 0.0], abs=2.0), pair


def test_a_scenario_with_a_renderer_opens_without_one(tmp_path: Path) -> None:
    """A scenario whose visualization waits for a renderer gives its opening state."""
    assert opening(_copy(tmp_path, "docking")).closed == []


def _drafted(world: World, ident: str, text: str) -> dict[str, Any]:
    return world.draft(ident, {"stem": "approach", "scenario": text})


def test_a_draft_is_planned_on_without_a_world(tmp_path: Path) -> None:
    """A route is worked out from the opening state; opening again keeps it; it cannot fly."""
    world = World(Settings(work=tmp_path, host="", port=0))
    text = (SCENARIOS / "approach.toml").read_text(encoding="utf-8")
    opened = _drafted(world, DRAFT, text)
    assert opened["state"] == "draft" and opened["pairs"], opened
    goal = {"kind": "waypoint", "around": "station", "position_m": [0, -1000, 0]}
    route = {"spacecraft": "chaser", "goals": [goal], "depart_t": 300.0}
    world.predict(DRAFT, {"id": "p1", "horizon_s": 5400, "route": route})
    deadline = time.monotonic() + 120
    while (entry := world.predictions(DRAFT)[0])["state"] == "running":
        assert time.monotonic() < deadline, "the plan is still being worked out"
        time.sleep(0.5)
    assert entry["state"] == "done", entry["error"]
    assert entry["from"] == {"tick": 1, "t": 1.0} and entry["start"] == "estimate", entry["from"]
    assert entry["summary"]["route"]["met"], entry["summary"]["route"]
    _drafted(world, DRAFT, text)
    adopting = World(Settings(work=tmp_path, host="", port=0))
    _drafted(adopting, DRAFT, text)
    assert [p["id"] for p in adopting.predictions(DRAFT)] == ["p1"], "a restart lost the plan"
    with pytest.raises(HttpError, match="not flying"):
        world.fly(DRAFT, "p1")


def test_the_longest_unopened_draft_goes_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Beyond the drafts kept, the one opened longest ago is removed."""
    monkeypatch.setattr(world_service, "KEEP_DRAFTS", 2)
    world = World(Settings(work=tmp_path, host="", port=0))
    text = (SCENARIOS / "approach.toml").read_text(encoding="utf-8")
    ids = [f"draft-{n:016x}" for n in range(3)]
    for ident in (ids[0], ids[1], ids[0], ids[2]):
        _drafted(world, ident, text)
    assert sorted(world.runs) == [ids[0], ids[2]], sorted(world.runs)


def test_a_scenario_that_does_not_build_is_refused(tmp_path: Path) -> None:
    """The refusal carries what stopped it, and nothing is kept."""
    world = World(Settings(work=tmp_path, host="", port=0))
    with pytest.raises(HttpError, match="does not open"):
        _drafted(world, DRAFT, "[simulation]\nname = 'empty'\n")
    assert world.runs == {} and not (tmp_path / "runs" / DRAFT).exists()
