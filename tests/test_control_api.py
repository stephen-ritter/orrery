"""The control service's run lifecycle: start, events, frames, stop, runs side by side."""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from control.api import create_app
from control.archive import FLIGHT_NAME, new_flight
from control.backend import ServicesBackend
from control.config import Settings
from control.predictions import delete as delete_kept
from control.predictions import read_entries, write_entry
from control.runs import Outcome, RunBusy, RunContext, RunError, RunOptions, RunRecord
from sim.pack_modules import PackModules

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


#: One maneuver, as the API takes it.
BURN = {
    "spacecraft": "deputy",
    "t": 120.0,
    "dv_mps": [0.0, 0.1, 0.0],
    "frame": "ric",
    "method": "thrusters",
}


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
        self.predicted: list[dict[str, Any]] = []
        #: Whether the routes worked out from here on meet their goals.
        self.met = True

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
        elif command["kind"] in ("later", "cancel"):
            waiting = sum(line["kind"] == "later" for line in self.applied) + 1
            result = {"id": f"c{waiting}", "at": 60.0} if command["kind"] == "later" else {}
            args = {k: v for k, v in command.items() if k != "kind"}
            line = {"kind": command["kind"], "source": "instructor", "tick": tick, "args": args}
            self.applied.append({**line, "result": result, "sim_time_s": tick / 2})
            return {"ok": True, **result, "tick": tick, "sim_time_s": tick / 2}
        elif command["kind"] in ("fault", "clear", "note", "uplink"):
            line = {"kind": command["kind"], "source": "instructor", "tick": tick}
            self.applied.append({**line, "args": command, "sim_time_s": tick / 2})
            return {"ok": True, "kind": command["kind"], "tick": tick, "sim_time_s": tick / 2}
        return {"ok": True, **self.clock, "tick": tick, "sim_time_s": tick / 2}

    def apps(self, ctx: RunContext) -> dict[str, list[str]]:
        """Name the apps each spacecraft of pair_cam runs."""
        return {"chief": ["bsk_link", "fcs", "gs_tcp", "sc"], "deputy": ["bsk_link", "fcs"]}

    def pack_modules(self, scenario: Path) -> PackModules | None:
        """No scenario here uses a pack."""
        return {}

    async def timeline(self, ctx: RunContext) -> bytes:
        """Return the instructor commands applied so far, one JSON line each."""
        return b"".join(json.dumps(line).encode() + b"\n" for line in self.applied)

    async def draft(self, ctx: RunContext) -> dict[str, Any]:
        """Open a draft whose scenario carries no rules, or refuse one named ``broken``."""
        if ctx.record.stem == "broken":
            raise RunError("the scenario cannot fly")
        return {"state": "draft", "pairs": [], "t": 1.0}

    async def predict(self, ctx: RunContext, body: dict[str, Any]) -> dict[str, Any]:
        """Finish a prediction at once: a copy of the fake track, from t = 10 s."""
        entry = {
            "id": body["id"],
            "state": "done",
            "from": {"tick": 20, "t": 10.0},
            "snapshot": {},
            "summary": {"horizon_s": body["horizon_s"], "passes": [], "eclipses": []},
            "error": None,
            "base": body.get("from"),
            "plan": body.get("maneuvers", []),
            "route": body.get("route"),
        }
        if "route" in body:
            entry["plan"] = [BURN]
            entry["summary"]["route"] = {"met": self.met}
        write_entry(ctx.run_dir, entry)
        _write_track(ctx.run_dir / "predictions" / body["id"])
        self.predicted.append(body)
        return entry

    async def predictions(self, ctx: RunContext) -> list[dict[str, Any]]:
        """Return the predictions kept so far."""
        return read_entries(ctx.run_dir)

    async def delete_prediction(self, ctx: RunContext, ident: str) -> list[str]:
        """Delete a kept prediction and the plans based on it."""
        return delete_kept(ctx.run_dir, ident)

    async def spread(
        self, ctx: RunContext, ident: str, body: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Mark a kept prediction's spread as running, or drop it."""
        entry = next(e for e in read_entries(ctx.run_dir) if e["id"] == ident)
        entry["spread"] = {"state": "running", "done": 0, **body} if body else None
        write_entry(ctx.run_dir, entry)
        return entry

    async def fly_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Mark a kept plan as flying."""
        entry = next(e for e in read_entries(ctx.run_dir) if e["id"] == ident)
        entry["flight"] = {"state": "flying", "t": 30.0, "burns": []}
        write_entry(ctx.run_dir, entry)
        return entry

    async def withdraw_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Mark a kept plan as withdrawn."""
        entry = next(e for e in read_entries(ctx.run_dir) if e["id"] == ident)
        entry["flight"] = {**(entry.get("flight") or {}), "state": "withdrawn"}
        write_entry(ctx.run_dir, entry)
        return entry

    async def deviation(self, ctx: RunContext, ident: str) -> dict[str, Any] | None:
        """Report the live run 3 m in-track of every plan."""
        return {"t": 40.0, "spacecraft": [{"spacecraft": "chief", "ric_m": [0, 3, 0]}]}

    async def board(self, ctx: RunContext, ident: str, goal: int) -> dict[str, Any]:
        """Report an empty board."""
        return {"gate": {"goal": goal}, "board": []}

    async def decide(self, ctx: RunContext, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Keep the call on the plan's flight."""
        entry = next(e for e in read_entries(ctx.run_dir) if e["id"] == ident)
        entry["flight"] = {"state": "flying", "gates": [{"goal": goal, "state": call}]}
        write_entry(ctx.run_dir, entry)
        return entry

    async def safety(self, ctx: RunContext) -> dict[str, Any] | None:
        """Report a run without approach rules."""
        return None

    async def abort(self, ctx: RunContext, vehicle: str) -> dict[str, Any]:
        """Report the vehicle's burns dropped."""
        return {"dropped": 2, "vehicle": vehicle}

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


def test_a_finished_run_downloads_as_one_zip(client: TestClient) -> None:
    """/archive packs the run's scenario and frames under run/ in a zip named for the run."""
    run_id = client.post("/api/runs", json=_body()).json()["id"]
    record = _wait_status(client, run_id, {"succeeded", "failed"})
    got = client.get(f"/api/runs/{run_id}/archive")
    assert got.status_code == 200, got.text
    assert f'filename="{record["stem"]}-{run_id}.zip"' in got.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(got.content)).namelist()
    assert f"run/{record['stem']}.toml" in names, names
    assert sum(n.startswith("run/frames/") for n in names) == 3, names


def _zip(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


FLIGHT = "drill-20261217T000000Z"


def test_flights_that_end_in_the_same_second_get_a_record_each(tmp_path: Path) -> None:
    """The second record takes the next free second and a name the archive accepts."""
    ended = dt.datetime(2026, 12, 17, 23, 59, 59, 400_000, tzinfo=dt.UTC)
    made = [new_flight(tmp_path / "flights", stem, ended) for stem in ("drill", "drill", "other")]
    names = [path.name for path in made]
    assert names == ["drill-20261217T235959Z", "drill-20261218T000000Z", "other-20261217T235959Z"]
    assert all(path.is_dir() and FLIGHT_NAME.match(path.name) for path in made), names


def test_a_downloaded_record_uploads_to_another_orrery(tmp_path: Path) -> None:
    """A record's zip adds the same files elsewhere, once; run/ files beside it are ignored."""
    here, there = tmp_path / "here", tmp_path / "there"
    flight = _settings(here).flights_dir / FLIGHT
    (flight / "store" / "cam_store_1_abc").mkdir(parents=True)
    (flight / "report.json").write_text('{"flight": {"run_status": "ok"}}', encoding="utf-8")
    (flight / "store" / "cam_store_1_abc" / "4.0.png").write_bytes(PNG)
    sent = _app(here, FakeBackend()).get(f"/api/flights/{FLIGHT}/archive").content
    beside = io.BytesIO(sent)
    with zipfile.ZipFile(beside, "a") as archive:
        archive.writestr("run/run.json", "{}")
    client = _app(there, FakeBackend())
    added = client.post("/api/flights", content=beside.getvalue())
    assert added.status_code == 201, added.text
    assert added.json()["cameras"] == {"1": 1}, added.json()
    assert client.get("/api/flights").json()["flights"] == [added.json()]
    back = client.get(f"/api/flights/{FLIGHT}/archive").content
    assert _unzip(back) == _unzip(sent), "the uploaded record holds other files than the one sent"
    assert client.post("/api/flights", content=sent).status_code == 409
    assert [p.name for p in _settings(there).flights_dir.iterdir()] == [FLIGHT]


@pytest.mark.parametrize(
    ("body", "status", "why"),
    [
        (b"", 400, "body"),
        (b"not a zip", 422, "does not read"),
        (_zip({"notes.txt": b""}), 422, "found none"),
        (_zip({f"{FLIGHT}/a": b"", "b-20261218T000000Z/a": b""}), 422, "one flight record"),
        (_zip({f"{FLIGHT}/../../escape": b""}), 422, "unsafe path"),
        (_zip({"/etc/x": b"", f"{FLIGHT}/report.json": b"{}"}), 422, "unsafe path"),
        (_zip({f"{FLIGHT}/world.log": b""}), 422, "report.json"),
        (_zip({f"{FLIGHT}/report.json": b"[]"}), 422, "report.json"),
        (_zip({f"{FLIGHT}/report.json": b"{"}), 422, "report.json"),
        (
            _zip({f"{FLIGHT}/report.json": b"{}", f"{FLIGHT}/track/track.json": b"{}\n"}),
            422,
            "does not read",
        ),
        (_zip({f"{FLIGHT}/a": b"", f"{FLIGHT}/a/b": b""}), 422, "does not unpack"),
    ],
)
def test_a_bad_upload_adds_nothing(tmp_path: Path, body: bytes, status: int, why: str) -> None:
    """Control refuses a zip that is not one safe, readable record, and leaves no files."""
    client = _app(tmp_path, FakeBackend())
    got = client.post("/api/flights", content=body)
    assert got.status_code == status and why in got.text, got.text
    assert list(_settings(tmp_path).flights_dir.iterdir()) == []
    assert not list(tmp_path.rglob("escape"))


def test_an_upload_stops_at_its_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A zip over the sent or the unpacked limit is refused with 413."""
    client = _app(tmp_path, FakeBackend())
    bomb = _zip({f"{FLIGHT}/report.json": b"{}", f"{FLIGHT}/big": bytes(100_000)})
    monkeypatch.setattr("control.archive.MAX_UNPACKED_BYTES", 50_000)
    assert client.post("/api/flights", content=bomb).status_code == 413
    monkeypatch.setattr("control.api.MAX_UPLOAD_BYTES", 10)
    assert client.post("/api/flights", content=bomb).status_code == 413
    assert list(_settings(tmp_path).flights_dir.iterdir()) == []


def test_a_flight_record_downloads_without_what_its_links_lead_to(tmp_path: Path) -> None:
    """/archive packs the record's files under its name and leaves out symlinks."""
    settings = _settings(tmp_path)
    flight = settings.flights_dir / "drill-20261217T000000Z"
    (flight / "store" / "cam_store_1_abc").mkdir(parents=True)
    (flight / "report.json").write_text("{}", encoding="utf-8")
    (flight / "store" / "cam_store_1_abc" / "4.0.png").write_bytes(PNG)
    secret = tmp_path / "secret.txt"
    secret.write_text("not the record's", encoding="utf-8")
    (flight / "leak.txt").symlink_to(secret)
    (flight / "elsewhere").symlink_to(tmp_path)
    client = _app(tmp_path, FakeBackend())
    got = client.get(f"/api/flights/{flight.name}/archive")
    assert got.status_code == 200, got.text
    archive = zipfile.ZipFile(io.BytesIO(got.content))
    assert sorted(archive.namelist()) == [
        f"{flight.name}/report.json",
        f"{flight.name}/store/cam_store_1_abc/4.0.png",
    ], archive.namelist()
    assert archive.read(f"{flight.name}/store/cam_store_1_abc/4.0.png") == PNG
    assert client.get("/api/flights/nope-20261217T000000Z/archive").status_code == 404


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


def test_an_instructor_predicts_a_flying_run_and_reads_the_track(tmp_path: Path) -> None:
    """A prediction starts only in flight, gets the next id and serves its track by key."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        first = client.post(f"/api/runs/{run_id}/predictions", json={"horizon_s": 5400})
        assert first.status_code == 200, first.text
        second = client.post(f"/api/runs/{run_id}/predictions", json={"horizon_s": 60})
        assert [first.json()["id"], second.json()["id"]] == ["p1", "p2"]
        assert backend.predicted[0] == {"id": "p1", "horizon_s": 5400.0, "sample_s": 1.0}
        too_far = client.post(f"/api/runs/{run_id}/predictions", json={"horizon_s": 1e9})
        assert too_far.status_code == 422, too_far.text
        burn = {"spacecraft": "chief", "t": 90.0, "dv_mps": [0, 0.5, 0], "method": "point"}
        planned = client.post(
            f"/api/runs/{run_id}/predictions",
            json={"horizon_s": 600, "from": "p1", "maneuvers": [burn]},
        )
        assert planned.status_code == 200, planned.text
        assert backend.predicted[2]["from"] == "p1", backend.predicted[2]
        assert backend.predicted[2]["maneuvers"] == [{**burn, "frame": "ric"}], backend.predicted[2]
        for bad in ({**burn, "method": "warp"}, {**burn, "dv_mps": [1, 2]}, {**burn, "x": 1}):
            refused = client.post(
                f"/api/runs/{run_id}/predictions", json={"horizon_s": 600, "maneuvers": [bad]}
            )
            assert refused.status_code == 422, f"{bad} was accepted: {refused.text}"
        listed = client.get(f"/api/runs/{run_id}/predictions").json()["predictions"]
        assert [p["id"] for p in listed] == ["p1", "p2", "p3"]
        track = client.get(f"/api/predictions/{run_id}.p1/track").json()
        assert track["rows"] == 251 and track["live"] is False, track
        assert client.get(f"/api/predictions/{run_id}.p9/track").json()["header"] is None
        assert client.get("/api/predictions/nokey/track").status_code == 404
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"/api/runs/{run_id}/predictions", json={"horizon_s": 60})
        assert late.status_code == 409, f"a stopped run predicted: {late.text}"
        kept = client.get(f"/api/runs/{run_id}/predictions").json()["predictions"]
        assert [p["id"] for p in kept] == ["p1", "p2", "p3"], (
            "the kept predictions outlive the flight"
        )


def test_a_scenario_is_planned_before_launch_and_its_run_finds_the_plans(tmp_path: Path) -> None:
    """A draft predicts without a run, opens on its plans, and is no run itself."""
    with _app(tmp_path, FakeBackend(hold=True)) as client:
        text = _body()["text"]
        asked = {"scenario_id": _body()["scenario_id"], "stem": _body()["stem"], "text": text}
        opened = client.post("/api/drafts", json=asked)
        assert opened.status_code == 201, opened.text
        draft = opened.json()
        assert draft["vehicles"] and draft["t"] == 1.0, draft
        url = f"/api/runs/{draft['id']}/predictions"
        assert client.post(url, json={"horizon_s": 600}).json()["id"] == "p1"
        assert client.get(f"/api/predictions/{draft['id']}.p1/track").json()["header"]
        assert client.post("/api/drafts", json=asked).json()["id"] == draft["id"]
        assert client.get(f"/api/drafts/{draft['id']}").json() == draft
        assert [p["id"] for p in client.get(url).json()["predictions"]] == ["p1"]
        assert client.get("/api/runs").json()["runs"] == [], "a draft is listed as a run"
        assert client.post(f"{url}/p1/fly").status_code == 404, "a draft was flown"
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        found = client.get(f"/api/runs/{run_id}/draft").json()
        assert found["id"] == draft["id"], found
        assert [p["id"] for p in found["predictions"]] == ["p1"], found
        changed = client.post("/api/runs", json={**_body(), "text": text + "\n# changed\n"})
        other = client.get(f"/api/runs/{changed.json()['id']}/draft").json()
        assert other == {"id": None, "predictions": []}, other
        assert client.delete(f"{url}/p1").json() == {"deleted": ["p1"]}


def _plan_ahead(client: TestClient, **plan: Any) -> tuple[str, dict[str, Any]]:  # noqa: ANN401 - request fields
    """Plan on ``_body``'s scenario before launch; return the draft's id and the prediction."""
    asked = {k: _body()[k] for k in ("scenario_id", "stem", "text")}
    draft = client.post("/api/drafts", json=asked).json()
    assert draft["text"] == asked["text"], "a draft does not say which text it plans on"
    made = client.post(f"/api/runs/{draft['id']}/predictions", json={"horizon_s": 900, **plan})
    assert made.status_code == 200, made.text
    return draft["id"], made.json()


def _wait_plan(client: TestClient, run_id: str, state: str) -> dict[str, Any]:
    plan: dict[str, Any] = {}
    for _ in range(100):
        plan = client.get(f"/api/runs/{run_id}").json()["plan"]
        if plan["state"] == state:
            return plan
        time.sleep(0.05)
    raise AssertionError(f"the plan never became {state}: {plan}")


def _wait_resumed(client: TestClient, run_id: str) -> None:
    for _ in range(100):
        if not client.get(f"/api/runs/{run_id}").json()["clock"]["paused"]:
            return
        time.sleep(0.05)
    raise AssertionError("the run is left paused")


ROUTE = {
    "spacecraft": "deputy",
    "depart_t": 300.0,
    "goals": [{"kind": "waypoint", "around": "chief", "position_m": [0, -500, 0]}],
}


def test_a_run_launched_with_a_route_works_it_out_from_its_start_and_flies_it(
    tmp_path: Path,
) -> None:
    """The clock is held while the route is worked out again, and the run's own plan is flown."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        _draft, planned = _plan_ahead(client, route=ROUTE)
        started = client.post("/api/runs", json=_body(plan=planned["id"]))
        assert started.status_code == 201, started.text
        run_id = started.json()["id"]
        assert started.json()["plan"]["of"] == planned["id"], started.json()["plan"]
        plan = _wait_plan(client, run_id, "flying")
        _wait_resumed(client, run_id)
        assert [c["kind"] for c in backend.commands] == ["pause", "resume"], backend.commands
        again = backend.predicted[-1]
        assert again["route"]["depart_t"] == 300.0 and again["horizon_s"] == 900, again
        listed = client.get(f"/api/runs/{run_id}/predictions").json()["predictions"]
        assert [(p["id"], p["flight"]["state"]) for p in listed] == [(plan["id"], "flying")]


def test_burns_by_hand_are_flown_as_they_were_planned(tmp_path: Path) -> None:
    """A plan of maneuvers is predicted from a coast of the run, with its burns unchanged."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        draft, coast = _plan_ahead(client)
        plan = {"horizon_s": 900, "from": coast["id"], "maneuvers": [BURN]}
        planned = client.post(f"/api/runs/{draft}/predictions", json=plan).json()
        run_id = client.post("/api/runs", json=_body(plan=planned["id"])).json()["id"]
        _wait_plan(client, run_id, "flying")
        first, second = backend.predicted[-2:]
        assert "maneuvers" not in first and second["from"] == first["id"], backend.predicted
        assert second["maneuvers"] == planned["plan"], second


def test_a_plan_that_turns_out_worse_is_left_to_the_instructor(tmp_path: Path) -> None:
    """A route met before launch but not from the run's start is not flown, and the run goes on."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        _draft, planned = _plan_ahead(client, route=ROUTE)
        backend.met = False
        run_id = client.post("/api/runs", json=_body(plan=planned["id"])).json()["id"]
        plan = _wait_plan(client, run_id, "failed")
        assert "does not meet every goal" in plan["error"], plan
        _wait_resumed(client, run_id)
        record = client.get(f"/api/runs/{run_id}").json()
        assert record["status"] == "flying", record["status"]
        kept = client.get(f"/api/runs/{run_id}/predictions").json()["predictions"]
        assert [p["id"] for p in kept] == [plan["id"]] and "flight" not in kept[0], kept


def test_a_run_stopped_before_its_plan_flies_says_so(tmp_path: Path) -> None:
    """A run that ends while its plan is worked out ends as usual, with the plan not flown."""

    class Slow(FakeBackend):
        async def predictions(self, ctx: RunContext) -> list[dict[str, Any]]:
            entries = await super().predictions(ctx)
            return entries if ctx.draft else [{**e, "state": "running"} for e in entries]

    with _app(tmp_path, Slow(hold=True)) as client:
        _draft, planned = _plan_ahead(client, route=ROUTE)
        run_id = client.post("/api/runs", json=_body(plan=planned["id"])).json()["id"]
        _wait_plan(client, run_id, "working")
        client.post(f"/api/runs/{run_id}/stop")
        record = _wait_status(client, run_id, {"stopped"})
        assert record["plan"]["state"] == "failed", record["plan"]
        assert record["plan"]["error"] == "the run ended first", record["plan"]


def test_a_launch_refuses_a_plan_it_cannot_fly(tmp_path: Path) -> None:
    """A coast, an unknown id and a plan made on other text start no run."""
    with _app(tmp_path, FakeBackend()) as client:
        _draft, coast = _plan_ahead(client)
        _draft, planned = _plan_ahead(client, route=ROUTE)
        for body in (
            _body(plan=coast["id"]),
            _body(plan="p99"),
            _body(plan=planned["id"], text=_body()["text"] + "\n# changed\n"),
        ):
            refused = client.post("/api/runs", json=body)
            assert refused.status_code == 400, f"{body['plan']}: {refused.text}"
        assert client.get("/api/runs").json()["runs"] == []


def test_a_scenario_that_does_not_open_leaves_no_draft(tmp_path: Path) -> None:
    """A refusal is passed on, and its id then names nothing."""
    with _app(tmp_path, FakeBackend()) as client:
        asked = {"scenario_id": "mine/broken", "stem": "broken", "text": _body()["text"]}
        refused = client.post("/api/drafts", json=asked)
        assert refused.status_code == 400 and "cannot fly" in refused.text, refused.text
        assert list(_settings(tmp_path).drafts_dir.iterdir()) == []
        assert client.get("/api/drafts/draft-0123456789abcdef").status_code == 404
        assert client.post("/api/drafts", json={**asked, "text": "= ="}).status_code == 422


def test_an_instructor_deletes_a_prediction_with_its_plans(tmp_path: Path) -> None:
    """A coast goes with its plans, an id is never reused, and kept copies go after the flight."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        url = f"/api/runs/{run_id}/predictions"
        burn = {"spacecraft": "chief", "t": 90.0, "dv_mps": [0, 0.5, 0]}
        for body in (
            {"horizon_s": 600},
            {"horizon_s": 600, "from": "p1", "maneuvers": [burn]},
            {"horizon_s": 600},
        ):
            assert client.post(url, json=body).status_code == 200
        gone = client.delete(f"{url}/p1")
        assert gone.status_code == 200 and gone.json() == {"deleted": ["p1", "p2"]}, gone.text
        assert [p["id"] for p in client.get(url).json()["predictions"]] == ["p3"]
        assert not (_settings(tmp_path).runs_dir / run_id / "predictions" / "p1").exists()
        missing = client.delete(f"{url}/p1")
        assert missing.status_code == 404, f"a deleted prediction was deleted twice: {missing.text}"
        client.delete(f"{url}/p3")
        assert client.post(url, json={"horizon_s": 60}).json()["id"] == "p4", "an id was reused"
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        assert client.delete(f"{url}/p4").json() == {"deleted": ["p4"]}
        assert client.get(url).json()["predictions"] == []


def test_an_instructor_flies_a_plan_and_withdraws_it(tmp_path: Path) -> None:
    """Flying, withdrawing and the deviation reach the backend while the run flies, not after."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        url = f"/api/runs/{run_id}/predictions"
        made = client.post(url, json={"horizon_s": 600, "start": "estimate"})
        assert made.status_code == 200, made.text
        assert backend.predicted[-1]["start"] == "estimate", backend.predicted
        bad = client.post(url, json={"horizon_s": 600, "start": "guess"})
        assert bad.status_code == 422, f"an unknown start was accepted: {bad.text}"
        flown = client.post(f"{url}/p1/fly")
        assert flown.status_code == 200 and flown.json()["flight"]["state"] == "flying", flown.text
        off = client.get(f"{url}/p1/deviation").json()["deviation"]
        assert off["spacecraft"][0]["ric_m"] == [0, 3, 0], off
        back = client.delete(f"{url}/p1/fly")
        assert back.json()["flight"]["state"] == "withdrawn", back.text
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"{url}/p1/fly")
        assert late.status_code == 409, f"a stopped run flew a plan: {late.text}"


def test_an_instructor_flies_a_route_through_its_holds(tmp_path: Path) -> None:
    """A route, the call at a hold, the safety status and an abort reach the backend."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        url = f"/api/runs/{run_id}/predictions"
        goal = {"kind": "waypoint", "around": "deputy", "position_m": [0, -100, 0]}
        route = {"spacecraft": "chief", "goals": [goal]}
        made = client.post(url, json={"horizon_s": 600, "route": route})
        assert made.status_code == 200, made.text
        sent = backend.predicted[-1]["route"]
        assert (sent["spacecraft"], sent["goals"][0]["around"]) == ("chief", "deputy"), sent
        bad = client.post(
            url, json={"horizon_s": 600, "route": {**route, "goals": [{"kind": "warp"}]}}
        )
        assert bad.status_code == 422, f"an unknown goal was accepted: {bad.text}"
        assert client.get(f"{url}/p1/gates/1").json()["board"] == []
        went = client.post(f"{url}/p1/gates/1", json={"call": "go"}).json()
        assert went["flight"]["gates"] == [{"goal": 1, "state": "go"}], went
        assert client.post(f"{url}/p1/gates/1", json={"call": "maybe"}).status_code == 422
        assert client.get(f"/api/runs/{run_id}/safety").json() == {"safety": None}
        back = client.post(f"/api/runs/{run_id}/abort", json={"vehicle": "chief"})
        assert back.json() == {"dropped": 2, "vehicle": "chief"}, back.text
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        late = client.post(f"/api/runs/{run_id}/abort", json={"vehicle": "chief"})
        assert late.status_code == 409, f"a stopped run took an abort: {late.text}"


def test_a_spread_runs_beside_the_run_and_ends_with_it(tmp_path: Path) -> None:
    """A spread starts and drops while the run flies; one cut by the run's end reads failed."""
    with _app(tmp_path, FakeBackend(hold=True)) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        url = f"/api/runs/{run_id}/predictions"
        client.post(url, json={"horizon_s": 600})
        few = client.post(f"{url}/p1/spread", json={"copies": 1})
        assert few.status_code == 422, f"one copy was accepted: {few.text}"
        made = client.post(f"{url}/p1/spread", json={"copies": 50, "seed": 4}).json()["spread"]
        assert made == {"state": "running", "done": 0, "copies": 50, "seed": 4}, made
        assert client.delete(f"{url}/p1/spread").json()["spread"] is None
        client.post(f"{url}/p1/spread", json={})
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})
        kept = client.get(url).json()["predictions"][0]["spread"]
        assert kept["state"] == "failed" and "the run ended" in kept["error"], kept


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


def test_a_command_set_for_later_waits_on_the_timeline_until_it_is_cancelled(
    tmp_path: Path,
) -> None:
    """It is checked as a live one is, listed as waiting, and listed as cancelled after."""
    backend = FakeBackend(hold=True)
    with _app(tmp_path, backend) as client:
        run_id = client.post("/api/runs", json=_body()).json()["id"]
        _wait_status(client, run_id, {"flying"})
        url = f"/api/runs/{run_id}/inject"
        fault = {"kind": "fault", "vehicle": "chief", "component": "rw1", "fault": "fail"}
        later = {"kind": "later", "in_s": 30, "action": fault}
        set_up = client.post(url, json=later)
        assert set_up.status_code == 200 and set_up.json()["id"] == "c1", set_up.text
        kill = {"kind": "fault", "vehicle": "deputy", "component": "fsw", "fault": "app_kill"}
        missing = client.post(url, json={**later, "action": {**kill, "app": "gs_tcp"}})
        assert missing.status_code == 400 and "runs no app" in missing.text, missing.text
        assert len(backend.commands) == 1, "a refused command reached the world"
        (waiting,) = client.get(f"/api/runs/{run_id}/timeline").json()["queued"]
        assert waiting == {"id": "c1", "at": 60.0, "action": fault, "state": "waiting"}
        assert client.post(url, json={"kind": "cancel", "id": "c1"}).status_code == 200
        (dropped,) = client.get(f"/api/runs/{run_id}/timeline").json()["queued"]
        assert dropped["state"] == "cancelled", dropped
        listed = client.get(f"/api/runs/{run_id}/commands").json()["vehicles"]
        if listed:
            assert {c["app"] for c in listed["deputy"] if not c["app"].startswith("cfe_")} == {
                "fcs"
            }
        client.post(f"/api/runs/{run_id}/stop")
        _wait_status(client, run_id, {"stopped"})


def test_a_link_change_nobody_was_waiting_on_reaches_the_record() -> None:
    """A queued or scenario link event sets the mode shown; a refused one changes nothing."""
    from types import SimpleNamespace

    from control.backend import ServicesBackend

    base = {"kind": "link", "tick": 1, "sim_time_s": 1.0}
    chief = {"vehicle": "chief", "mode": "outage"}
    deputy = {"vehicle": "deputy", "mode": "outage"}
    rows = [
        {**base, "source": "instructor", "queued": "c1", "args": chief}
        | {"result": {"vehicles": ["chief"]}},
        {**base, "source": "instructor", "queued": "c2", "args": deputy, "refused": "no"},
        {**base, "kind": "delay", "source": "scenario", "args": {"fixed_s": 2.0}}
        | {"result": {"vehicles": ["deputy"]}},
    ]

    class World:
        """A world whose events file holds the rows."""

        def of(self, _run_id: str) -> World:
            return self

        async def events(self) -> bytes:
            return b"".join(json.dumps(row).encode() + b"\n" for row in rows)

    record = SimpleNamespace(id="r1", links={}, delays={})
    ctx: Any = RunContext.__new__(RunContext)
    ctx.record = record
    ctx._changed = lambda: None
    backend: Any = ServicesBackend.__new__(ServicesBackend)
    backend.world = World()
    plan: Any = SimpleNamespace(vehicles=[])
    flight: Any = SimpleNamespace(events_seen=0, computers={})
    asyncio.run(backend._act_on_events(ctx, plan, flight))
    assert record.links == {"chief": "outage"}
    assert record.delays == {"deputy": {"fixed_s": 2.0}}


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


def test_a_flight_record_repeats_as_a_run(tmp_path: Path) -> None:
    """The repeat flies the record's text for the time it flew, unpaced, and names its original."""
    name = "one-20260101T000000Z"
    record = _settings(tmp_path).flights_dir / name
    _write_track(record)
    (record / "one.toml").write_text(PAIR_CAM.read_text("utf-8"), "utf-8")
    with _app(tmp_path, FakeBackend()) as client:
        made = client.post(f"/api/flights/{name}/repeat", json={})
        assert made.status_code == 201, made.text
        run = made.json()["run"]
        assert run["repeats"] == name
        assert run["options"]["pace"] is None
        assert run["options"]["duration"] > 0
        assert client.get(f"/api/runs/{run['id']}/scenario").status_code == 200
        (record / "one.toml").unlink()
        refused = client.post(f"/api/flights/{name}/repeat", json={})
        assert refused.status_code == 422, refused.text
        assert "no one.toml" in refused.text
        assert client.post("/api/flights/two-20260101T000000Z/repeat", json={}).status_code == 404
