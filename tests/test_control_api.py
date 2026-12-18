"""The control service's run lifecycle: start, events, frames, stop, runs side by side."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from control.api import create_app
from control.backend import ServicesBackend
from control.config import Settings
from control.runs import Outcome, RunBusy, RunContext, RunOptions, RunRecord

REPO = Path(__file__).resolve().parent.parent
PAIR_CAM = REPO / "sim" / "scenarios" / "pair_cam.toml"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _write_track(base: Path) -> None:
    """One spacecraft on a circular orbit, a row every 0.1 s for 25 s."""
    directory = base / "track"
    directory.mkdir(parents=True, exist_ok=True)
    head = {"format": "orrery-track", "version": 2, "spacecraft": ["chief"], "dt_s": 0.1}
    head["row"] = {"width": 25, "leading": 16, "per_spacecraft": 9}
    (directory / "track.json").write_text(json.dumps(head) + "\n", encoding="utf-8")
    t = np.arange(251) / 10
    rows = np.zeros((len(t), 25))
    rows[:, 0] = t
    rows[:, 1:10] = np.eye(3).reshape(-1)
    a = 1.1e-3 * t
    rows[:, 16:19] = np.column_stack([6.9e6 * np.cos(a), 6.9e6 * np.sin(a), 0 * a])
    rows[:, 19:22] = np.column_stack([-7590 * np.sin(a), 7590 * np.cos(a), 0 * a])
    (directory / "track.f64").write_bytes(rows.astype("<f8").tobytes())
    (directory / "access.ndjson").write_text('{"t":0.0,"pairs":[]}\n', encoding="utf-8")


class FakeBackend:
    """Flies instantly, or until stopped when ``hold`` is set."""

    name = "fake"

    def __init__(self, *, hold: bool = False, busy: bool = False) -> None:
        """Hold the flight open until stopped, or refuse to start, as asked."""
        self.hold = hold
        self.busy = busy
        self.flown: list[str] = []
        self.contacts: list[tuple[str, str, str]] = []
        self.commands: list[dict[str, Any]] = []
        self.applied: list[dict[str, Any]] = []
        self.clock: dict[str, Any] = {"paused": False, "pace": 1.0}

    async def preflight(self) -> None:
        """Refuse when ``busy`` stands in for a world that is already flying."""
        if self.busy:
            raise RunBusy("the world is already flying")

    async def fly(self, ctx: RunContext) -> Outcome:
        """Record the snapshot, log a line, write three frames and finish."""
        self.flown.append(ctx.scenario_path.read_text(encoding="utf-8"))
        ctx.phase("booting")
        ctx.log("control", "\x1b[32mworld up (fake)\x1b[0m")
        ctx.phase("flying")
        ctx.frames_dir.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (ctx.frames_dir / f"{i:03d}-cam1.png").write_bytes(PNG)
        _write_track(ctx.run_dir)
        if self.hold:
            await ctx.stopping.wait()
            return Outcome("stopped", exit_code=0)
        await asyncio.sleep(0.6)
        return Outcome("succeeded", exit_code=0)

    async def stop(self, ctx: RunContext) -> None:
        """End a held flight."""
        ctx.stopping.set()

    async def control(self, ctx: RunContext, command: dict[str, Any]) -> dict[str, Any]:
        """Apply a command to a fake clock and links, at a tick that counts commands."""
        self.commands.append(command)
        tick = 10 * len(self.commands)
        if command["kind"] == "link":
            self.contacts.append((command["vehicle"], command["mode"], command["note"]))
            names = ["chief", "deputy"] if command["vehicle"] == "all" else [command["vehicle"]]
            return {"ok": True, "vehicles": names, "tick": tick, "sim_time_s": tick / 2}
        if command["kind"] == "pause":
            self.clock["paused"] = True
        elif command["kind"] == "resume":
            self.clock["paused"] = False
        elif command["kind"] == "pace":
            self.clock["pace"] = command["pace"]
        elif command["kind"] in ("fault", "clear", "note", "uplink"):
            line = {"kind": command["kind"], "source": "instructor", "tick": tick}
            self.applied.append({**line, "args": command, "sim_time_s": tick / 2})
            return {"ok": True, "kind": command["kind"], "tick": tick, "sim_time_s": tick / 2}
        return {"ok": True, **self.clock, "tick": tick, "sim_time_s": tick / 2}

    def apps(self, ctx: RunContext) -> dict[str, list[str]]:
        """Name the apps each spacecraft of pair_cam runs."""
        return {"chief": ["bsk_link", "fcs", "gs_tcp", "sc"], "deputy": ["bsk_link", "fcs"]}

    async def timeline(self, ctx: RunContext) -> bytes:
        """Return the instructor commands applied so far, one JSON line each."""
        return b"".join(json.dumps(line).encode() + b"\n" for line in self.applied)

    async def describe(self) -> dict[str, Any]:
        """Name the backend."""
        return {"backend": self.name, "services": {}, "flight_computers": [], "slots": []}

    async def slots(self) -> list[int]:
        """Offer four flight slots."""
        return list(range(4))

    async def reset(self) -> tuple[int, str]:
        """Succeed with nothing to stop."""
        return 0, "idle"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        state_dir=tmp_path / "control",
        firmware_url="http://firmware.invalid:8480",
        world_url="http://world.invalid:8491",
        render_url="http://render.invalid:8492",
        link_url="http://link.invalid:8493",
        fsw_urls=("http://fsw-0.invalid:8490",),
        world_host="world",
        render_host="render",
        link_host="link",
        host="127.0.0.1",
        port=0,
    )


def _body(**extra: Any) -> dict[str, Any]:  # noqa: ANN401 - request fields
    return {
        "scenario_id": "examples/pair_cam",
        "stem": "pair_cam",
        "text": PAIR_CAM.read_text(encoding="utf-8"),
        "duration": 5,
        **extra,
    }


def _app(tmp_path: Path, backend: FakeBackend) -> TestClient:
    return TestClient(create_app(_settings(tmp_path), cast(ServicesBackend, backend)))


@pytest.fixture()
def backend() -> FakeBackend:
    """A backend that finishes each run at once."""
    return FakeBackend()


@pytest.fixture()
def client(tmp_path: Path, backend: FakeBackend) -> Iterator[TestClient]:
    """Control on a scratch state directory."""
    with _app(tmp_path, backend) as c:
        yield c


def _wait_status(client: TestClient, run_id: str, statuses: set[str]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for _ in range(100):
        record = client.get(f"/api/runs/{run_id}").json()
        if record["status"] in statuses:
            return record
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached {statuses}: {record.get('status')}")


def test_a_run_flies_the_text_it_was_given_and_serves_its_frames(
    client: TestClient, backend: FakeBackend
) -> None:
    """A run flies a snapshot of the posted text, ends succeeded and lists camera frames."""
    started = client.post("/api/runs", json=_body())
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    record = _wait_status(client, run_id, {"succeeded", "failed"})
    assert record["status"] == "succeeded", record
    assert record["options"]["duration"] == 5
    assert backend.flown == [PAIR_CAM.read_text(encoding="utf-8")]
    assert client.get(f"/api/runs/{run_id}/scenario").json()["text"] == backend.flown[0]
    frames = client.get(f"/api/runs/{run_id}/frames").json()["cameras"]
    assert frames["1"]["count"] == 3, frames
    name = frames["1"]["frames"][-1]["name"]
    assert client.get(f"/api/runs/{run_id}/frames/{name}").content == PNG
    assert client.get(f"/api/runs/{run_id}/frames/..%2F..%2Fsecret").status_code == 404
    for last, want in ((1, [name]), (0, []), (10, [f["name"] for f in frames["1"]["frames"]])):
        index = client.get(f"/api/runs/{run_id}/frames", params={"last": last}).json()
        newest = index["cameras"]["1"]
        listed = [f["name"] for f in newest["frames"]]
        assert newest["count"] == 3, f"last={last} changes the count: {newest}"
        assert listed == want, f"last={last} lists {listed}, want {want}"


@pytest.mark.parametrize(
    ("change", "why"),
    [({"stem": "../escape"}, "stem"), ({"text": "[[spacecraft]\n"}, "parse")],
)
def test_a_bad_stem_or_unparsable_text_does_not_fly(
    client: TestClient, backend: FakeBackend, change: dict[str, str], why: str
) -> None:
    """Control refuses a stem unsafe for a file name and text that is not TOML."""
    refused = client.post("/api/runs", json=_body(**change))
    assert refused.status_code == 422, refused.text
    assert why in refused.json()["detail"], refused.json()
    assert backend.flown == []


def test_a_run_until_stopped_has_no_duration(client: TestClient) -> None:
    """``run_until_stopped`` overrides any duration and records None."""
    started = client.post("/api/runs", json=_body(run_until_stopped=True))
    assert started.status_code == 201, started.text
    assert started.json()["options"]["duration"] is None


def test_runs_fly_side_by_side_until_the_slots_run_out(tmp_path: Path) -> None:
    """Each run takes its own slots; a launch with no free block is refused; stop ends one."""
    with _app(tmp_path, FakeBackend(hold=True)) as client:
        first = client.post("/api/runs", json=_body()).json()
        _wait_status(client, first["id"], {"flying"})
        second = client.post("/api/runs", json=_body())
        assert second.status_code == 201, second.text
        assert (first["slot_base"], second.json()["slot_base"]) == (0, 2)
        _wait_status(client, second.json()["id"], {"flying"})
        third = client.post("/api/runs", json=_body())
        assert third.status_code == 409 and "consecutive free" in third.text, third.text
        active = client.get("/api/system").json()["active_runs"]
        assert {r["id"] for r in active} == {first["id"], second.json()["id"]}
        assert client.post("/api/system/reset").status_code == 409, "reset under a live run"
        client.post(f"/api/runs/{first['id']}/stop")
        assert _wait_status(client, first["id"], {"stopped"})["status"] == "stopped"
        assert client.get(f"/api/runs/{second.json()['id']}").json()["status"] == "flying"
        client.post(f"/api/runs/{second.json()['id']}/stop")
        _wait_status(client, second.json()["id"], {"stopped"})


def test_a_flying_world_blocks_a_launch(tmp_path: Path) -> None:
    """When the backend reports the world busy, the launch is refused with 409."""
    with _app(tmp_path, FakeBackend(busy=True)) as client:
        refused = client.post("/api/runs", json=_body())
        assert refused.status_code == 409, refused.text


def test_contact_reaches_the_backend_only_while_a_run_is_active(tmp_path: Path) -> None:
    """Link modes go to the active run's spacecraft; a finished run refuses them."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        body = {"vehicle": "chief", "state": "force-link", "note": "pass"}
        assert client.post(f"/api/runs/{run_id}/contact", json=body).status_code == 200
        for mode in ("outage", "uplink-loss", "downlink-loss", "enforce"):
            sent = client.post(f"/api/runs/{run_id}/contact", json={**body, "state": mode})
            assert sent.status_code == 200, f"{mode}: {sent.text}"
        assert [c[1] for c in backend.contacts] == [
            "force-link",
            "outage",
            "uplink-loss",
            "downlink-loss",
            "enforce",
        ]
        bad = client.post(f"/api/runs/{run_id}/contact", json={**body, "state": "open"})
        assert bad.status_code == 422, "an unknown link mode reached the link emulator"
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"/api/runs/{run_id}/contact", json=body)
        assert late.status_code == 409, late.text


def test_time_commands_reach_a_flying_run_and_show_in_its_record(tmp_path: Path) -> None:
    """Pause, pace and resume reach the world; the record carries the clock they left."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body(pace=2)).json()["id"]
        record = _wait_status(client, run_id, {"flying"})
        assert record["clock"]["paused"] is False and record["clock"]["pace"] == 2, record
        paused = client.post(f"/api/runs/{run_id}/pause").json()
        assert (paused["status"], paused["clock"]["paused"]) == ("flying", True), paused
        assert paused["clock"]["tick"] == 10
        paced = client.post(f"/api/runs/{run_id}/pace", json={"pace": 8}).json()
        assert paced["clock"]["pace"] == 8
        unpaced = client.post(f"/api/runs/{run_id}/pace", json={"pace": None}).json()
        assert unpaced["clock"]["pace"] is None
        resumed = client.post(f"/api/runs/{run_id}/resume").json()
        assert resumed["clock"]["paused"] is False
        assert [c["kind"] for c in backend.commands] == ["pause", "pace", "pace", "resume"]
        bad = client.post(f"/api/runs/{run_id}/pace", json={"pace": 0})
        assert bad.status_code == 422, "a zero pace reached the world"
        client.post(f"/api/runs/{run_id}/contact", json={"vehicle": "chief", "state": "outage"})
        assert client.get(f"/api/runs/{run_id}").json()["links"] == {"chief": "outage"}
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"/api/runs/{run_id}/pause")
        assert late.status_code == 409, late.text
        assert len(backend.commands) == 5


def test_an_injected_fault_reaches_the_world_checked_and_in_canonical_form(
    tmp_path: Path,
) -> None:
    """A fault on a named component goes to the world; a misnamed one is refused naming the rest."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        fault = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}
        applied = client.post(f"/api/runs/{run_id}/inject", json=fault)
        assert applied.status_code == 200, applied.text
        assert backend.commands[-1] == fault
        wrong = client.post(f"/api/runs/{run_id}/inject", json={**fault, "component": "rw9"})
        assert wrong.status_code == 400, wrong.text
        assert "rw1, rw2, rw3" in wrong.json()["detail"], wrong.text
        kill = {"kind": "fault", "vehicle": "deputy", "component": "fsw", "fault": "app_kill"}
        missing = client.post(f"/api/runs/{run_id}/inject", json={**kill, "app": "gs_tcp"})
        assert missing.status_code == 400 and "runs no app" in missing.text, missing.text
        barrier = client.post(f"/api/runs/{run_id}/inject", json={**kill, "app": "fcs"})
        assert barrier.status_code == 400 and "barrier" in barrier.text, barrier.text
        assert len(backend.commands) == 1, "a refused command reached the world"
        bias = {**fault, "component": "imu", "fault": "bias", "value": [1e-4, 0, 0]}
        assert client.post(f"/api/runs/{run_id}/inject", json=bias).status_code == 200
        assert backend.commands[-1]["value"] == [1e-4, 0.0, 0.0]
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})


def test_the_timeline_and_components_describe_the_run(tmp_path: Path) -> None:
    """The timeline lists applied commands and the scenario's events; components list faults."""
    backend = FakeBackend(hold=True)
    text = PAIR_CAM.read_text(encoding="utf-8") + (
        '\n[[events]]\nat = 30.0\naction = { kind = "note", text = "wheel drill starts" }\n'
    )
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body(text=text)).json()["id"]
        _wait_status(client, run_id, {"flying"})
        note = {"kind": "note", "text": "brief the trainee"}
        assert client.post(f"/api/runs/{run_id}/inject", json=note).status_code == 200
        timeline = client.get(f"/api/runs/{run_id}/timeline").json()
        assert [e["kind"] for e in timeline["events"]] == ["note"], timeline
        assert timeline["scheduled"][0]["action"]["text"] == "wheel drill starts", timeline
        assert timeline["scheduled"][0]["fired"] is False
        parts = client.get(f"/api/runs/{run_id}/components").json()
        chief = {c["name"]: c for c in parts["vehicles"]["chief"]}
        assert chief["rw1"]["kind"] == "wheel" and chief["fsw"]["kind"] == "fsw", chief
        assert [f["fault"] for f in chief["imu"]["faults"]] == ["bias", "noise", "dropout"]
        assert parts["apps"]["chief"][0] == "bsk_link"
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})


def test_the_run_log_streams_with_escapes_removed(client: TestClient) -> None:
    """Run events replay the log lines a backend wrote, without terminal colour codes."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
        lines: list[str] = []
        for line in stream.iter_lines():
            lines.append(line)
            if line.startswith("data:") and "world up" in line:
                break
    logged = [json.loads(line[5:]) for line in lines if line.startswith("data:")]
    assert any(e.get("line") == "world up (fake)" for e in logged), logged


@pytest.mark.parametrize(("pace", "kept"), [(5, 5.0), (None, None), (0.5, 0.5)])
def test_a_run_keeps_its_pace(client: TestClient, pace: float | None, kept: float | None) -> None:
    """The requested pace, or None for unpaced, is stored with the run."""
    started = client.post("/api/runs", json=_body(pace=pace))
    assert started.status_code == 201, started.text
    assert started.json()["options"]["pace"] == kept


@pytest.mark.parametrize("pace", [0, -1, 5000])
def test_an_impossible_pace_is_refused(
    client: TestClient, backend: FakeBackend, pace: float
) -> None:
    """A pace that is not a positive rate up to 1000 is rejected before anything flies."""
    refused = client.post("/api/runs", json=_body(pace=pace))
    assert refused.status_code == 422, refused.text
    assert backend.flown == []


def test_a_record_with_an_option_control_dropped_still_loads() -> None:
    """A run record loads when it carries an option control does not offer."""
    record = RunRecord.from_json(
        {
            "id": "r1",
            "scenario_id": "examples/camera_snap",
            "stem": "camera_snap",
            "title": None,
            "vehicles": ["chief"],
            "cameras": [],
            "status": "succeeded",
            "created": "2026-12-16T00:00:00+00:00",
            "options": {"duration": 20.0, "renderer": "host", "gpu": "", "pace": 1.0},
        }
    )
    assert record.options == RunOptions(duration=20.0, pace=1.0)


def test_a_record_with_a_field_control_dropped_still_loads() -> None:
    """A run record loads when it carries a field control no longer writes."""
    record = RunRecord.from_json(
        {
            "id": "r1",
            "scenario_id": "examples/pair_ops",
            "stem": "pair_ops",
            "title": None,
            "vehicles": ["chief"],
            "cameras": [],
            "status": "succeeded",
            "created": "2026-12-16T00:00:00+00:00",
            "options": {"duration": 20.0, "pace": 1.0, "cosmos_truth": False},
            "cosmos": {"state": "ready"},
        }
    )
    assert record.id == "r1" and not hasattr(record, "cosmos")


def test_a_run_serves_its_track_summary_rows_access_and_path(client: TestClient) -> None:
    """The summary states the span; rows come back exact; a path keeps few recorded steps."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    summary = client.get(f"/api/runs/{run_id}/track").json()
    assert summary["header"]["spacecraft"] == ["chief"], summary["header"]
    assert summary["span"] == [0.0, 25.0] and summary["rows"] == 251 and summary["live"] is False
    reply = client.get(f"/api/runs/{run_id}/track/rows", params={"since": 10, "until": 11})
    rows = np.frombuffer(reply.content, dtype="<f8").reshape(-1, 25)
    assert int(reply.headers["x-rows"]) == len(rows) == 11, len(rows)
    assert rows[0, 0] == 10.0 and rows[-1, 0] == 11.0
    events = client.get(f"/api/runs/{run_id}/track/access").json()["events"]
    assert events == [{"t": 0.0, "pairs": []}]
    path = client.get(f"/api/runs/{run_id}/track/path", params={"frame": "inertial", "tol": 1.0})
    values = np.frombuffer(path.content, dtype="<f8")
    count = int(values[0])
    assert 2 <= count < 251 and len(values) == 1 + 4 * count, count


def test_a_path_needs_a_tolerance(client: TestClient) -> None:
    """Without tol, or angle with eye, the server refuses rather than send every step."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    _wait_status(client, run_id, {"succeeded"})
    assert client.get(f"/api/runs/{run_id}/track/path").status_code == 422
    bad = client.get(f"/api/runs/{run_id}/track/path", params={"frame": "x", "tol": 1})
    assert bad.status_code == 422 and "frame" in bad.json()["detail"]
    path = f"/api/runs/{run_id}/track/path"
    ragged = client.get(path, params={"angle": 1e-4, "eye": "1,2,3,4"})
    assert ragged.status_code == 422, f"an eye of four numbers is refused, got {ragged.status_code}"
    camera = {"angle": 1e-4, "eye": "7e6,0,0", "follow": 0, "offset": "0,0,1000"}
    partial = client.get(path, params=camera)
    assert partial.status_code == 422, f"follow needs its span, got {partial.status_code}"
    following = client.get(path, params={**camera, "follow_since": 0, "follow_until": 10})
    assert following.status_code == 200, (
        f"a following camera is served, got {following.status_code}"
    )


def test_a_flight_serves_its_stored_grade_and_regrades_to_the_same(tmp_path: Path) -> None:
    """/grade returns the grade report.json holds; ?fresh=true grades the record again."""
    from sim.grading import grade_flight

    settings = _settings(tmp_path)
    flight = settings.flights_dir / "drill-20261217T000000Z"
    flight.mkdir(parents=True)
    (flight / "drill.toml").write_text(
        '[[spacecraft]]\nname = "chief"\n\n[[objectives]]\nid = "calm"\n'
        'description = "Stay calm"\nkind = "limit"\nquantity = "rate_dps"\nat_most = 1.0\n',
        encoding="utf-8",
    )
    header = {"format": "orrery-samples", "version": 1, "time_origin_s": 0.0}
    rows = [json.dumps({**header, "spacecraft": ["chief"]})] + [
        json.dumps({"t": float(t), "chief": {"omega": [0.001, 0.0, 0.0], "sigma": [0, 0, 0]}})
        for t in range(5)
    ]
    (flight / "samples.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    stored = grade_flight(flight)
    report = {"flight": {"run_status": "ok"}, "grade": stored}
    (flight / "report.json").write_text(json.dumps(report), encoding="utf-8")
    client = _app(tmp_path, FakeBackend())

    got = client.get(f"/api/flights/{flight.name}/grade").json()
    assert got["source"] == "stored" and got["passed"] is True, got
    again = client.get(f"/api/flights/{flight.name}/grade", params={"fresh": "true"}).json()
    assert again["source"] == "graded" and again["matches_stored"] is True, again
    listed = client.get("/api/flights").json()["flights"][0]["flight"]
    assert listed["run_status"] == "ok"
    assert listed["grade"] == {"met": 1, "total": 1, "score": 100.0, "passed": True}


class _Connected:
    """A request whose client never disconnects."""

    async def is_disconnected(self) -> bool:
        return False


def test_a_quiet_spell_keeps_the_event_stream_open() -> None:
    """Events published after a keep-alive still reach the subscriber, then the end."""
    from control.api import _sse
    from control.events import Channel

    async def follow() -> list[str]:
        channel = Channel()
        stream = _sse(channel, 0, cast(Any, _Connected()), keep_alive_s=0.05)
        out = [await anext(stream)]
        out.append(await anext(stream))
        channel.publish("log", {"line": "after the quiet spell"})
        channel.close()
        out += [chunk async for chunk in stream]
        return out

    chunks = asyncio.run(follow())
    assert chunks[1] == ": keep-alive\n\n", chunks
    assert any("after the quiet spell" in c for c in chunks), chunks
    assert chunks[-1].startswith("event: end"), chunks


def test_flights_list_newest_first_whatever_their_names(tmp_path: Path) -> None:
    """The flight list orders by the stamp in each name, not by the scenario stem."""
    settings = _settings(tmp_path)
    for name in ("zeta-20261201T000000Z", "alpha-20261217T000000Z", "mid-20261210T000000Z"):
        (settings.flights_dir / name).mkdir(parents=True)
    client = _app(tmp_path, FakeBackend())
    names = [f["name"] for f in client.get("/api/flights").json()["flights"]]
    assert names == ["alpha-20261217T000000Z", "mid-20261210T000000Z", "zeta-20261201T000000Z"]


def test_a_flight_serves_its_debrief_timeline(tmp_path: Path) -> None:
    """/timeline lists the record's applied events and grade decisions in sim time order."""
    settings = _settings(tmp_path)
    flight = settings.flights_dir / "drill-20261217T000000Z"
    flight.mkdir(parents=True)
    (flight / "drill.toml").write_text('[[spacecraft]]\nname = "chief"\n', encoding="utf-8")
    applied = [
        {"kind": "note", "source": "instructor", "args": {"text": "late"}, "sim_time_s": 9.0},
        {
            "kind": "fault",
            "source": "instructor",
            "args": {"vehicle": "chief", "component": "rw1", "fault": "fail"},
            "sim_time_s": 4.0,
        },
    ]
    (flight / "events.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in applied), encoding="utf-8"
    )
    client = _app(tmp_path, FakeBackend())
    got = client.get(f"/api/flights/{flight.name}/timeline").json()
    assert [(e["t"], e["title"]) for e in got["entries"]] == [
        (4.0, "fault: rw1 fail"),
        (9.0, "late"),
    ], got
    assert client.get("/api/flights/nope-20261217T000000Z/timeline").status_code == 404
