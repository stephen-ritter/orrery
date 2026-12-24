"""The world, link and render services host several runs at once, each under its own id."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from services import link, render, world
from services.agent import HttpError, Process, Request

#: A child that runs until it is stopped, in place of a world, gateway or emulator.
SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


class Sleeper(Process):
    """A Process that runs SLEEPER whatever it was asked to run."""

    def __init__(self, name: str, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
        """Keep the asked-for argv for inspection; run SLEEPER."""
        super().__init__(name, list(SLEEPER), **kwargs)
        self.asked = argv


def _call(server: Any, method: str, path: str, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    raw = json.dumps(body).encode() if body is not None else b""
    reply = server.dispatch(Request(method, path, {}, {}, raw, {}))
    return reply.status, reply.json


def _world_body(stem: str, base: int) -> dict[str, Any]:
    return {
        "stem": stem,
        "scenario": "[simulation]\n",
        "vehicles": [{"name": "chief", "instance": base}],
        "duration": 5,
    }


@pytest.fixture()
def sleepers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every service process is a sleeper."""
    for module in (world, link, render):
        monkeypatch.setattr(module, "Process", Sleeper)


def test_two_worlds_fly_side_by_side_and_stop_apart(tmp_path: Path, sleepers: None) -> None:
    """Each run has its own workspace and process; stopping one leaves the other flying."""
    service = world.World(world.Settings(work=tmp_path, host="127.0.0.1", port=0))
    server = world.build_server(service)
    try:
        assert _call(server, "PUT", "/runs/r1", _world_body("a", 0))[0] == 200
        assert _call(server, "PUT", "/runs/r2", _world_body("b", 3))[0] == 200
        assert sorted(_call(server, "GET", "/health")[1]["flying"]) == ["r1", "r2"]
        assert (tmp_path / "runs" / "r1" / "a.toml").is_file()
        assert (tmp_path / "runs" / "r2" / "b.toml").is_file()
        assert _call(server, "PUT", "/runs/r1", _world_body("a", 0))[0] == 409
        assert _call(server, "DELETE", "/runs/r1")[0] == 409, "a flying run is not removed"
        assert _call(server, "POST", "/runs/r1/stop")[0] == 200
        assert _call(server, "GET", "/health")[1]["flying"] == ["r2"]
        assert _call(server, "DELETE", "/runs/r1")[0] == 200
        assert not (tmp_path / "runs" / "r1").exists()
        assert _call(server, "GET", "/runs/r1")[0] == 404
    finally:
        assert "r2" in _call(server, "POST", "/reset")[1]["stopped"]
    assert _call(server, "GET", "/health")[1]["flying"] == []


def test_a_world_keeps_only_the_newest_finished_runs(tmp_path: Path, sleepers: None) -> None:
    """Finished runs beyond the kept few are removed when another starts."""
    service = world.World(world.Settings(work=tmp_path, host="127.0.0.1", port=0))
    for i in range(world.KEEP_FINISHED + 2):
        service.start(f"r{i}", _world_body("a", 0))
        service.stop(f"r{i}")
    assert sorted(service.runs) == [f"r{i}" for i in range(1, world.KEEP_FINISHED + 2)]
    service.reset()


def test_each_runs_links_answer_under_its_own_id(tmp_path: Path, sleepers: None) -> None:
    """Two runs' emulators run at once; one stops without touching the other."""
    service = link.LinkService(link.Settings(work=tmp_path, host="127.0.0.1", port=0))
    server = link.build_server(service)
    body = {"stem": "a", "world_host": "world", "vehicles": []}
    try:
        for run_id, base in (("r1", 0), ("r2", 3)):
            vehicles = [{"name": "chief", "instance": base, "radio_host": "fsw-0"}]
            assert _call(server, "PUT", f"/runs/{run_id}", {**body, "vehicles": vehicles})[0] == 200
        assert sorted(_call(server, "GET", "/health")[1]["running"]) == ["r1", "r2"]
        emulator = service.get("r2").emulators["chief"]
        assert isinstance(emulator, Sleeper) and "3" in emulator.asked
        assert _call(server, "POST", "/runs/r1/stop")[0] == 200
        assert _call(server, "GET", "/health")[1]["running"] == ["r2"]
        assert _call(server, "GET", "/runs/r1/links/chief/files.tar")[0] == 200
        assert _call(server, "GET", "/runs/r1/links/chief/commands")[0] == 404
        kept = service.get("r1").commands_path("chief")
        kept.write_text('{"count": 1}\n', encoding="utf-8")
        assert service.get("r1").commands("chief") == kept.read_bytes()
        assert _call(server, "GET", "/runs/r1/links/chief/commands")[0] == 200
    finally:
        service.reset()


def test_each_run_renders_on_its_own_scene_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scene ports go to runs from the lowest free; a run past the last is refused."""
    monkeypatch.setattr(render.Renderer, "start", lambda self, timeout=30: self.describe())
    monkeypatch.setattr(render.Renderer, "running", property(lambda self: True))
    settings = render.Settings(
        scryer=tmp_path / "scryer",
        assets=tmp_path,
        scene_port=5556,
        scenes=2,
        device="test",
        work=tmp_path,
        host="127.0.0.1",
        port=0,
    )
    service = render.RenderService(settings)
    assert service.start("r1")["record"]["port"] == 5556
    assert service.start("r2")["record"]["port"] == 5557
    with pytest.raises(HttpError) as full:
        service.start("r3")
    assert full.value.status == 409 and "ORRERY_RENDER_SCENES" in full.value.message
