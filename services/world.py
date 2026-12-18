"""The world agent: run each scenario's Basilisk world and its truth gateways on request.

Runs fly side by side, each under ``/runs/<id>`` with its own workspace holding the
scenario, the renderer record and the camera stores (the world's ``TMPDIR``). The world
ends at its duration or at its next tick after SIGTERM; the truth gateways are
stopped with it. Logs, facts, stores and the flight track (``sim/track.py``) are served
to the control service. Run-control commands (pause, resume, pace) go to the world's
control socket and apply at its next tick boundary (``sim/run_control.py``).

    python -m services.world
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import sys
import tarfile
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any

from services.agent import (
    HttpError,
    Process,
    Reply,
    Request,
    Server,
    configure_logging,
    env_int,
    lines_reply,
    require,
    stop_all,
)
from sim.run_control import EVENTS_FILE, send_command
from sim.samples import SAMPLES_FILE, last_sample, link_delays
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE

log = logging.getLogger("orrery.world")

STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
#: A run id, as control names runs.
RUN_ID = r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})"
#: Finished runs kept for collection; older ones are removed when a run starts.
KEEP_FINISHED = 4
VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
STORE = re.compile(r"^cam_store_\w+$")
#: World options a run may pass through, by flag; values are checked by the world itself.
WORLD_FLAGS = {
    "port_base": "--port-base",
    "instance": "--instance",
    "pointing": "--pointing",
    "equipment_digest": "--equipment-digest",
}
#: The world's stop grace: it finishes the tick it is on and writes its record.
STOP_GRACE = 35
TRUTH = (sys.executable, "-m", "sim.truth_gateway")
#: The most track bytes one request returns; a reader asks again from where it stopped.
TRACK_CHUNK = 4 << 20
#: How long a run-control command may wait for the world's next tick boundary.
CONTROL_TIMEOUT = 30.0


def track_chunk(path: Path, offset: int, limit: int = TRACK_CHUNK, row: int = 0) -> bytes:
    """Return whole records of ``path`` from byte ``offset``, at most ``limit`` bytes.

    A record is ``row`` bytes when ``row`` is set, else one line.
    """
    if offset < 0:
        raise HttpError(HTTPStatus.BAD_REQUEST, "offset must not be negative")
    if not path.is_file():
        return b""
    with path.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(max(limit, row))
    if row:
        return data[: len(data) - len(data) % row]
    end = data.rfind(b"\n")
    return data[: end + 1] if end >= 0 else b""


def track_file(directory: Path, name: str, offset: int) -> bytes:
    """Return whole records of the track file ``name`` from byte ``offset``."""
    if name not in (HEADER_FILE, ROWS_FILE, ACCESS_FILE):
        raise HttpError(HTTPStatus.NOT_FOUND, f"no track file {name!r}")
    if name != ROWS_FILE:
        return track_chunk(directory / name, offset)
    head = track_chunk(directory / HEADER_FILE, 0)
    if not head:
        return b""
    width = int(json.loads(head)["row"]["width"]) * 8
    return track_chunk(directory / name, offset, row=width)


@dataclass(frozen=True)
class Settings:
    """Where runs live and where the API listens."""

    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``ORRERY_WORLD_WORK``, ``HOST`` and ``PORT``."""
        return cls(
            work=Path(os.environ.get("ORRERY_WORLD_WORK", "/var/lib/orrery/world")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8491),
        )


class Run:
    """One scenario's world, its truth gateways and its workspace."""

    def __init__(self, root: Path, stem: str, vehicles: list[tuple[str, int]]) -> None:
        """A run keeps everything under ``root``."""
        self.root = root
        self.stem = stem
        self.vehicles = vehicles
        self.world: Process | None = None
        self.truth: dict[str, Process] = {}
        self.argv: list[str] = []
        self.started = time.time()
        self.finished: float | None = None
        # The world's paused state and pace as of its last control reply.
        self.clock: dict[str, Any] = {"paused": False, "pace": None}

    @property
    def scenario(self) -> Path:
        """The scenario file the world flies."""
        return self.root / f"{self.stem}.toml"

    @property
    def track(self) -> Path:
        """The flight track directory the world appends to."""
        return self.root / "track"

    @property
    def stores(self) -> Path:
        """The world's TMPDIR, where camera stores land."""
        return self.root / "tmp"

    @property
    def control_endpoint(self) -> str:
        """The world's run-control socket."""
        return f"ipc://{self.root / 'control.ipc'}"

    @property
    def events(self) -> Path:
        """The applied run-control commands, one JSON line each."""
        return self.root / EVENTS_FILE

    @property
    def samples(self) -> Path:
        """Each spacecraft's truth and FCS mode at every tick."""
        return self.root / SAMPLES_FILE

    def describe(self) -> dict[str, Any]:
        """Return the run's state for an API response."""
        world = self.world.describe() if self.world else None
        return {
            "stem": self.stem,
            "state": "running" if self.world and self.world.running else "finished",
            "world": world,
            "argv": self.argv,
            "started": self.started,
            "finished": self.finished,
            "clock": self.clock,
            "truth": {name: proc.describe() for name, proc in self.truth.items()},
            "stores": sorted(p.name for p in self.stores.glob("cam_store_*") if p.is_dir()),
            "link_delays": link_delays(last_sample(self.samples)),
        }


class World:
    """The runs this agent hosts, flying or finished and not yet removed."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.runs: dict[str, Run] = {}
        self.lock = threading.Lock()

    def get(self, run_id: str) -> Run:
        """Return a hosted run, refusing with 404 when there is none by that id."""
        run = self.runs.get(run_id)
        if run is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no run {run_id} on this world")
        return run

    def flying(self) -> list[str]:
        """Return the ids of the runs whose world is running."""
        return [k for k, r in self.runs.items() if r.world is not None and r.world.running]

    def start(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Start a world for the scenario in ``body`` as run ``run_id``."""
        stem = require(body, "stem", str)
        text = require(body, "scenario", str)
        raw_vehicles = require(body, "vehicles", list)
        if not STEM.match(stem):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{stem}' is not a scenario stem")
        vehicles: list[tuple[str, int]] = []
        for item in raw_vehicles:
            if not isinstance(item, dict) or not VEHICLE.match(str(item.get("name", ""))):
                raise HttpError(HTTPStatus.BAD_REQUEST, "each vehicle needs a name and instance")
            vehicles.append((str(item["name"]), int(item.get("instance", 0))))
        with self.lock:
            if run_id in self.flying():
                raise HttpError(HTTPStatus.CONFLICT, f"run {run_id} is already flying")
            self._remove(run_id)
            self._prune()
            root = self.settings.work / "runs" / run_id
            shutil.rmtree(root, ignore_errors=True)
            run = Run(root, stem, vehicles)
            run.stores.mkdir(parents=True)
            run.scenario.write_text(text, encoding="utf-8")
            record = body.get("renderer")
            env = {
                **os.environ,
                "OMP_NUM_THREADS": "1",
                "PYTHONUNBUFFERED": "1",
                "TMPDIR": str(run.stores),
            }
            if isinstance(record, dict):
                (root / "renderer.json").write_text(json.dumps(record), encoding="utf-8")
                env["ORRERY_RENDERER_RECORD"] = str(root / "renderer.json")
            render_host = body.get("render_host")
            if isinstance(render_host, str) and render_host:
                env["ORRERY_RENDER_HOST"] = render_host
            render_port = body.get("render_port")
            if isinstance(render_port, int) and render_port > 0:
                env["ORRERY_RENDER_PORT"] = str(render_port)
            link_host = body.get("link_host")
            relay = ["--link-host", link_host] if isinstance(link_host, str) and link_host else []
            run.argv = [*self._argv(run, body), *relay]
            pace = body.get("pace", 1.0)
            run.clock = {"paused": False, "pace": None if pace is None else float(pace)}
            for name, instance in vehicles:
                gateway = Process(
                    f"truth-{name}",
                    [*TRUTH, "--instance", str(instance), "--name", name, *relay],
                    cwd=Path.cwd(),
                    env=env,
                    log_path=root / f"truth-{name}.log",
                )
                gateway.start()
                run.truth[name] = gateway
            run.world = Process(
                "world", run.argv, cwd=Path.cwd(), env=env, log_path=root / "world.log"
            )
            run.world.start()
            threading.Thread(target=self._reap, args=(run,), daemon=True).start()
            self.runs[run_id] = run
            log.info("world: %s with %d spacecraft", stem, len(vehicles))
            return run.describe()

    @staticmethod
    def _argv(run: Run, body: dict[str, Any]) -> list[str]:
        duration = body.get("duration")
        argv = [sys.executable, "-m", "sim.forge_scenario", "--scenario", str(run.scenario)]
        argv += ["--duration", "inf" if duration is None else f"{float(duration):g}", "--zmq"]
        argv += ["--track", str(run.track)]
        argv += ["--control", run.control_endpoint, "--events", str(run.events)]
        argv += ["--samples", str(run.samples)]
        pace = body.get("pace", 1.0)
        if pace is not None:
            argv += ["--pace", f"{float(pace):g}"]
        for key, flag in WORLD_FLAGS.items():
            value = body.get(key)
            if value not in (None, ""):
                argv += [flag, str(value)]
        for part in body.get("equipment_declare", []) or []:
            argv += ["--equipment-declare", str(part)]
        for part in body.get("equipment_hide", []) or []:
            argv += ["--equipment-hide", str(part)]
        for claim in body.get("equipment_declare_id", []) or []:
            argv += ["--equipment-declare-id", str(claim)]
        return argv

    def _reap(self, run: Run) -> None:
        """Stop the truth gateways once the world has exited."""
        assert run.world is not None
        run.world.wait()
        run.finished = time.time()
        stop_all(run.truth.values(), 5)

    def _remove(self, run_id: str) -> None:
        run = self.runs.pop(run_id, None)
        if run is not None:
            stop_all(run.truth.values(), 5)
            shutil.rmtree(run.root, ignore_errors=True)

    def _prune(self) -> None:
        """Drop the oldest finished runs beyond ``KEEP_FINISHED``."""
        done = sorted(
            (r.started, k) for k, r in self.runs.items() if r.world is None or not r.world.running
        )
        for _started, run_id in done[: max(0, len(done) - KEEP_FINISHED)]:
            self._remove(run_id)

    def remove(self, run_id: str) -> None:
        """Remove a finished run and its workspace once control has collected it."""
        with self.lock:
            if run_id in self.flying():
                raise HttpError(HTTPStatus.CONFLICT, f"run {run_id} is flying")
            self.get(run_id)
            self._remove(run_id)

    def reset(self) -> list[str]:
        """Stop every world and remove every run; return the ids stopped."""
        stopped = self.flying()
        for run_id in stopped:
            self.stop(run_id)
        with self.lock:
            for run_id in list(self.runs):
                self._remove(run_id)
        return stopped

    def stop(self, run_id: str) -> dict[str, Any]:
        """Ask the world to finish at its next tick; it writes its record on the way out."""
        run = self.get(run_id)
        if run.world is not None and run.world.running:
            run.world.stop(grace=STOP_GRACE)
        stop_all(run.truth.values(), 5)
        return run.describe()

    def control(self, run_id: str, command: dict[str, Any]) -> dict[str, Any]:
        """Send a run-control command to the flying world; reply once it is applied."""
        run = self.get(run_id)
        if run.world is None or not run.world.running:
            raise HttpError(HTTPStatus.CONFLICT, f"the world is not flying {run.stem}")
        require(command, "kind", str)
        try:
            reply = send_command(run.control_endpoint, command, CONTROL_TIMEOUT)
        except TimeoutError as exc:
            raise HttpError(HTTPStatus.GATEWAY_TIMEOUT, str(exc)) from exc
        if not reply.get("ok"):
            raise HttpError(HTTPStatus.BAD_REQUEST, str(reply.get("error", "refused")))
        if "paused" in reply:
            run.clock = {"paused": bool(reply["paused"]), "pace": reply.get("pace")}
        log.info("world: %s at tick %s", command["kind"], reply.get("tick"))
        return reply

    def store_archive(self, run_id: str, name: str) -> bytes:
        """Return one camera store as an uncompressed tar."""
        run = self.get(run_id)
        source = run.stores / name
        if not STORE.match(name) or not source.is_dir():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no camera store {name}")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            tar.add(source, arcname=name)
        return buffer.getvalue()


def build_server(world: World) -> Server:
    """Return the HTTP API over ``world``: one set of routes per run id."""
    server = Server("world")
    base = f"/runs/{RUN_ID}"

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        return Reply(json={"service": "world", "ok": True, "flying": world.flying()})

    @server.route("GET", "/runs")
    def runs(_: Request) -> Reply:
        return Reply(json={"runs": {k: r.describe() for k, r in world.runs.items()}})

    @server.route("POST", "/reset")
    def reset(_: Request) -> Reply:
        return Reply(json={"stopped": world.reset()})

    @server.route("PUT", base)
    def start(request: Request) -> Reply:
        return Reply(json=world.start(request.params["run"], request.json()))

    @server.route("GET", base)
    def show(request: Request) -> Reply:
        return Reply(json=world.get(request.params["run"]).describe())

    @server.route("DELETE", base)
    def remove(request: Request) -> Reply:
        world.remove(request.params["run"])
        return Reply(json={"removed": request.params["run"]})

    @server.route("POST", f"{base}/stop")
    def stop(request: Request) -> Reply:
        return Reply(json=world.stop(request.params["run"]))

    @server.route("POST", f"{base}/control")
    def control(request: Request) -> Reply:
        return Reply(json=world.control(request.params["run"], request.json()))

    @server.route("GET", f"{base}/events\\.jsonl")
    def events(request: Request) -> Reply:
        path = world.get(request.params["run"]).events
        return Reply(body=path.read_bytes() if path.is_file() else b"", content_type="text/plain")

    @server.route("GET", f"{base}/samples\\.jsonl")
    def samples(request: Request) -> Reply:
        path = world.get(request.params["run"]).samples
        if not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, "the run wrote no samples")
        return Reply(file=path, content_type="text/plain")

    @server.route("GET", f"{base}/log")
    def world_log(request: Request) -> Reply:
        return lines_reply(world.get(request.params["run"]).world, request.query.get("since"))

    @server.route("GET", f"{base}/world\\.log")
    def world_log_file(request: Request) -> Reply:
        return Reply(
            file=world.get(request.params["run"]).root / "world.log", content_type="text/plain"
        )

    @server.route("GET", f"{base}/truth/(?P<vehicle>[a-z0-9][a-z0-9_-]*)/log")
    def truth_log(request: Request) -> Reply:
        run = world.get(request.params["run"])
        return lines_reply(run.truth.get(request.params["vehicle"]), request.query.get("since"))

    @server.route("GET", f"{base}/track/(?P<name>[a-z0-9.]+)")
    def track(request: Request) -> Reply:
        raw = request.query.get("offset", "0")
        if not raw.isdigit():
            raise HttpError(HTTPStatus.BAD_REQUEST, "offset must be a byte count")
        return Reply(
            body=track_file(
                world.get(request.params["run"]).track, request.params["name"], int(raw)
            ),
            content_type="application/octet-stream",
        )

    @server.route("GET", f"{base}/stores/(?P<name>cam_store_\\w+)\\.tar")
    def store(request: Request) -> Reply:
        return Reply(
            body=world.store_archive(request.params["run"], request.params["name"]),
            content_type="application/x-tar",
        )

    return server


def main() -> None:
    """Serve the world API."""
    configure_logging()
    settings = Settings.from_env()
    build_server(World(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
