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
import subprocess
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
from services.mjcf import MjcfStore
from services.pack_files import PACK_REF, PackFileError, WheelStore, importable
from sim.approach import newest
from sim.approach import now as approach_now
from sim.fsw_tables import scenario_defaults
from sim.gates import board
from sim.ground_model import section
from sim.maneuvers import PlanError, parse
from sim.opening import opening_pairs
from sim.pack_devices import ENV as DEVICES_ENV
from sim.pack_devices import TRACE_FILE
from sim.pack_modules import ENV as MODULES_ENV
from sim.predict import (
    MAX_HORIZON_S,
    PLAN_FILE,
    PREDICTION_ID,
    STARTS,
    STATE_FILE,
    SUMMARY_FILE,
    TRACK_DIR,
    Snapshot,
    deviation,
)
from sim.route import parse_route
from sim.run_control import EVENTS_FILE, send_command
from sim.samples import SAMPLES_FILE, last_sample, link_contact, link_delays
from sim.scenario_events import load_document
from sim.spread import (
    INSIDE_SIGMAS,
    MAX_COPIES,
    MIN_COPIES,
    PROGRESS_FILE,
    SPREAD_DIR,
    SPREAD_FILE,
    place,
)
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE

log = logging.getLogger("orrery.world")
#: A flown plan's record inside its prediction's directory.
FLIGHT_FILE = "flight.json"

STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
#: A run id, as control names runs.
RUN_ID = r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})"
#: Finished runs kept for collection; older ones are removed when a run starts.
KEEP_FINISHED = 4
#: Scenarios kept for planning before launch; the longest unused goes when another opens.
KEEP_DRAFTS = 8
#: Wall seconds a scenario may take to give its opening state.
OPENING_TIMEOUT = 120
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


def _last_lines(path: Path, count: int = 5) -> str:
    """The last ``count`` lines of a log, or an empty string when there is none."""
    if not path.is_file():
        return ""
    return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:])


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
        # The MuJoCo models the run copied beside its scenario, by name.
        self.mujoco: dict[str, dict[str, str]] = {}
        # The world's environment, which a prediction of the run reuses.
        self.env: dict[str, str] = {}
        # Each prediction's process, by prediction id.
        self.forecasts: dict[str, Process] = {}
        # Each spread's process, by the id of the prediction it is about.
        self.spreads: dict[str, Process] = {}
        # A scenario opened for planning before launch: it has an opening state and no world.
        self.draft = False

    @property
    def opening(self) -> Path:
        """A draft's opening state, which its predictions start from (``sim/opening.py``)."""
        return self.root / "opening.json"

    @property
    def scenario(self) -> Path:
        """The scenario file the world flies."""
        return self.root / f"{self.stem}.toml"

    @property
    def track(self) -> Path:
        """The flight track directory the world appends to."""
        return self.root / "track"

    @property
    def predictions(self) -> Path:
        """Each prediction's snapshot, track and summary (``sim/predict.py``)."""
        return self.root / "predictions"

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
    def device_trace(self) -> Path:
        """Every mission pack device's bus traffic (``sim/pack_devices.py``)."""
        return self.root / TRACE_FILE

    @property
    def samples(self) -> Path:
        """Each spacecraft's truth and FCS mode at every tick."""
        return self.root / SAMPLES_FILE

    def describe(self) -> dict[str, Any]:
        """Return the run's state for an API response."""
        world = self.world.describe() if self.world else None
        newest = last_sample(self.samples)
        return {
            "stem": self.stem,
            "state": "draft"
            if self.draft
            else "running"
            if self.world and self.world.running
            else "finished",
            "world": world,
            "argv": self.argv,
            "started": self.started,
            "finished": self.finished,
            "clock": self.clock,
            "mujoco": self.mujoco,
            "truth": {name: proc.describe() for name, proc in self.truth.items()},
            "stores": sorted(p.name for p in self.stores.glob("cam_store_*") if p.is_dir()),
            "link_delays": link_delays(newest),
            "contact": link_contact(newest),
        }


class World:
    """The runs this agent hosts, flying or finished and not yet removed."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.runs: dict[str, Run] = {}
        self.lock = threading.Lock()
        self.wheels = WheelStore(settings.work / "packs")
        self.mujoco = MjcfStore(settings.work / "mujoco")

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
        names = body.get("mujoco_models") or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise HttpError(HTTPStatus.BAD_REQUEST, "mujoco_models is a list of model names")
        models = self.mujoco.resolve(names)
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
            for model in models:
                shutil.copyfile(model.path, root / f"{model.name}.xml")
                run.mujoco[model.name] = model.record()
            record = body.get("renderer")
            env = {
                **os.environ,
                "OMP_NUM_THREADS": "1",
                "PYTHONUNBUFFERED": "1",
                "TMPDIR": str(run.stores),
            }
            effectors = body.get("pack_effectors") or {}
            if not isinstance(effectors, dict):
                raise HttpError(
                    HTTPStatus.BAD_REQUEST, "pack_effectors maps spacecraft to effectors"
                )
            if effectors:
                env["ORRERY_PACK_EFFECTORS"] = json.dumps(effectors)
            scene = body.get("pack_scene") or []
            if not isinstance(scene, list):
                raise HttpError(HTTPStatus.BAD_REQUEST, "pack_scene is a list of module classes")
            if scene:
                env["ORRERY_PACK_SCENE"] = json.dumps(scene)
            modules = body.get("pack_modules") or []
            if not isinstance(modules, list):
                raise HttpError(HTTPStatus.BAD_REQUEST, "pack_modules is a list of modules")
            if modules:
                env[MODULES_ENV] = json.dumps(modules)
            devices = body.get("pack_devices") or {}
            if not isinstance(devices, dict):
                raise HttpError(HTTPStatus.BAD_REQUEST, "pack_devices maps spacecraft to devices")
            if devices:
                env[DEVICES_ENV] = json.dumps(devices)
            sites = self._pack_sites(body.get("packs", []))
            if sites:
                path = [*sites, os.environ.get("PYTHONPATH", "")]
                env["PYTHONPATH"] = os.pathsep.join(p for p in path if p)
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
            run.env = env
            run.argv = [*self._argv(run, body), *relay]
            pace = body.get("pace", 1.0)
            run.clock = {
                "paused": bool(body.get("hold")),
                "pace": None if pace is None else float(pace),
            }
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

    def draft(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Open the scenario in ``body`` for planning before launch, as ``run_id``.

        A draft already open on the same text keeps its predictions. Returns the rules between
        its spacecraft and where the opening state puts them.
        """
        stem = require(body, "stem", str)
        text = require(body, "scenario", str)
        if not STEM.match(stem):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{stem}' is not a scenario stem")
        names = body.get("mujoco_models") or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise HttpError(HTTPStatus.BAD_REQUEST, "mujoco_models is a list of model names")
        with self.lock:
            run = self.runs.get(run_id)
            if run is not None and not run.draft:
                raise HttpError(HTTPStatus.CONFLICT, f"{run_id} is a run")
            if run is None or run.scenario.read_text(encoding="utf-8") != text:
                run = self._open_draft(run_id, stem, text, names)
            run.started = time.time()
        doc = load_document(run.scenario)
        snapshot = json.loads(run.opening.read_text(encoding="utf-8"))
        return {**run.describe(), "pairs": opening_pairs(doc, snapshot), "t": snapshot["t"]}

    def _open_draft(self, run_id: str, stem: str, text: str, names: list[str]) -> Run:
        models = self.mujoco.resolve(names)
        self._remove(run_id)
        drafts = sorted((r.started, k) for k, r in self.runs.items() if r.draft)
        for _started, old in drafts[: max(0, len(drafts) - KEEP_DRAFTS + 1)]:
            self._remove(old)
        root = self.settings.work / "runs" / run_id
        run = Run(root, stem, [])
        run.draft = True
        adopted = (
            run.opening.is_file()
            and run.scenario.is_file()
            and run.scenario.read_text(encoding="utf-8") == text
        )
        if not adopted:
            shutil.rmtree(root, ignore_errors=True)
        run.stores.mkdir(parents=True, exist_ok=True)
        run.scenario.write_text(text, encoding="utf-8")
        for model in models:
            shutil.copyfile(model.path, root / f"{model.name}.xml")
            run.mujoco[model.name] = model.record()
        run.env = {**os.environ, "OMP_NUM_THREADS": "1", "TMPDIR": str(run.stores)}
        if not adopted:
            self._first_state(run)
        self.runs[run_id] = run
        log.info("world: draft of %s", stem)
        return run

    @staticmethod
    def _first_state(run: Run) -> None:
        """Work out a draft's opening state, or refuse the scenario with what stopped it."""
        argv = [sys.executable, "-m", "sim.opening", "--scenario", str(run.scenario)]
        try:
            done = subprocess.run(
                [*argv, "--out", str(run.opening)],
                env=run.env,
                capture_output=True,
                text=True,
                timeout=OPENING_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            shutil.rmtree(run.root, ignore_errors=True)
            raise HttpError(
                HTTPStatus.GATEWAY_TIMEOUT, "the scenario took too long to open"
            ) from exc
        if done.returncode or not run.opening.is_file():
            last = "\n".join(done.stderr.strip().splitlines()[-3:])
            shutil.rmtree(run.root, ignore_errors=True)
            raise HttpError(HTTPStatus.BAD_REQUEST, f"the scenario does not open: {last}")

    def _pack_sites(self, refs: object) -> list[str]:
        """The import directories of the packs a run names; refuse a pack with no wheels here."""
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise HttpError(HTTPStatus.BAD_REQUEST, "packs is a list of name@version")
        sites: list[str] = []
        holders: dict[str, str] = {}
        for ref in refs:
            site = self.wheels.site(ref)
            if site is None:
                raise HttpError(HTTPStatus.CONFLICT, f"pack {ref} has no wheels on this world")
            for name in importable(site):
                if name in holders:
                    raise HttpError(
                        HTTPStatus.CONFLICT,
                        f"packs {holders[name]} and {ref} both hold the Python package {name}",
                    )
                holders[name] = ref
            sites.append(str(site))
        return sites

    @staticmethod
    def _argv(run: Run, body: dict[str, Any]) -> list[str]:
        duration = body.get("duration")
        argv = [sys.executable, "-m", "sim.forge_scenario", "--scenario", str(run.scenario)]
        argv += ["--duration", "inf" if duration is None else f"{float(duration):g}", "--zmq"]
        argv += ["--track", str(run.track)]
        argv += ["--control", run.control_endpoint, "--events", str(run.events)]
        argv += ["--samples", str(run.samples), "--devices", str(run.device_trace)]
        argv += ["--predictions", str(run.predictions)]
        pace = body.get("pace", 1.0)
        if pace is not None:
            argv += ["--pace", f"{float(pace):g}"]
        if body.get("hold"):
            argv.append("--hold")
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
            stop_all([*run.truth.values(), *run.forecasts.values(), *run.spreads.values()], 5)
            shutil.rmtree(run.root, ignore_errors=True)

    def _prune(self) -> None:
        """Drop the oldest finished runs beyond ``KEEP_FINISHED``."""
        done = sorted(
            (r.started, k)
            for k, r in self.runs.items()
            if not r.draft and (r.world is None or not r.world.running)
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

    def predict(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Start a prediction, one at a time, from a new snapshot or an earlier one's (``from``).

        ``maneuvers`` is a plan (``sim/maneuvers.py``); it is compared with ``base``, the coast
        prediction that took the snapshot.
        """
        run = self.get(run_id)
        ident = require(body, "id", str)
        if not PREDICTION_ID.match(ident):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{ident}' is not a prediction id")
        horizon = body.get("horizon_s")
        if not isinstance(horizon, (int, float)) or not 0 < horizon <= MAX_HORIZON_S:
            raise HttpError(
                HTTPStatus.BAD_REQUEST, f"horizon_s is more than 0 and at most {MAX_HORIZON_S:g}"
            )
        sample = body.get("sample_s", 1.0)
        if not isinstance(sample, (int, float)) or sample <= 0:
            raise HttpError(HTTPStatus.BAD_REQUEST, "sample_s is a positive number of seconds")
        source = body.get("from")
        maneuvers = body.get("maneuvers") or []
        route = body.get("route")
        if route is not None and maneuvers:
            raise HttpError(
                HTTPStatus.BAD_REQUEST, "a plan is maneuvers or a route they are worked out from"
            )
        start = body.get("start")
        if start is not None and (source is not None or start not in STARTS):
            raise HttpError(
                HTTPStatus.BAD_REQUEST,
                f"start is {' or '.join(STARTS)}, and a plan takes its prediction's",
            )
        with self.lock:
            if any(p.running for p in run.forecasts.values()):
                raise HttpError(HTTPStatus.CONFLICT, "a prediction of this run is running")
            out = run.predictions / ident
            if ident in run.forecasts or out.exists():
                raise HttpError(HTTPStatus.CONFLICT, f"prediction {ident} exists")
            if source is None:
                base = None
                if run.draft:
                    out.mkdir(parents=True)
                    shutil.copyfile(run.opening, out / STATE_FILE)
                else:
                    self.control(run_id, {"kind": "snapshot", "id": ident})
                snapshot = json.loads((out / STATE_FILE).read_text(encoding="utf-8"))
                known = Snapshot.from_dict(snapshot).estimable(section(load_document(run.scenario)))
                if start == "estimate" and not known:
                    shutil.rmtree(out, ignore_errors=True)
                    raise HttpError(
                        HTTPStatus.BAD_REQUEST,
                        "this scenario has no GNSS receiver and no [ground_model.state] to "
                        "estimate from",
                    )
                start = start or ("estimate" if known else "truth")
            else:
                earlier = self._earlier(run, source)
                snapshot = json.loads((earlier / STATE_FILE).read_text(encoding="utf-8"))
                base = _plan(earlier).get("base") or source
                start = _plan(earlier).get("start", "truth")
            names = [v["name"] for v in snapshot["vehicles"]]
            try:
                plan = [m.to_dict() for m in parse(maneuvers, names, snapshot["t"], horizon)]
                if route is not None:
                    route = parse_route(route, names, snapshot["t"], horizon).model_dump()
                    if start == "truth" and any(g.get("corrections") for g in route["goals"]):
                        raise PlanError(
                            "corrections are sized from what the ground knows; "
                            "start from the estimate"
                        )
            except PlanError as exc:
                if source is None:
                    shutil.rmtree(out, ignore_errors=True)
                raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
            out.mkdir(parents=True, exist_ok=True)
            if source is not None:
                (out / STATE_FILE).write_text(json.dumps(snapshot) + "\n", encoding="utf-8")
            planned = source is not None or bool(plan) or route is not None
            (out / PLAN_FILE).write_text(
                json.dumps({"maneuvers": plan, "route": route, "base": base, "start": start})
                + "\n",
                encoding="utf-8",
            )
            proc = Process(
                f"predict-{ident}",
                [
                    sys.executable,
                    "-m",
                    "sim.predict",
                    "--scenario",
                    str(run.scenario),
                    "--state",
                    str(out / STATE_FILE),
                    "--horizon",
                    f"{float(horizon):g}",
                    "--sample",
                    f"{float(sample):g}",
                    "--out",
                    str(out),
                    *(["--plan", str(out / PLAN_FILE)] if planned else []),
                    "--start",
                    start,
                ],
                cwd=Path.cwd(),
                env=run.env,
                log_path=out / "predict.log",
            )
            proc.start()
            run.forecasts[ident] = proc
        log.info("world: prediction %s of %s from t=%s", ident, run.stem, snapshot["t"])
        return self._forecast(run, ident)

    @staticmethod
    def _earlier(run: Run, ident: Any) -> Path:  # noqa: ANN401 - JSON
        """An earlier prediction's directory, for its snapshot."""
        if not isinstance(ident, str) or not PREDICTION_ID.match(ident):
            raise HttpError(HTTPStatus.BAD_REQUEST, "from names a prediction")
        earlier = run.predictions / ident
        if not (earlier / STATE_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        return earlier

    @staticmethod
    def _forecast(run: Run, ident: str) -> dict[str, Any]:
        out = run.predictions / ident
        proc = run.forecasts.get(ident)
        summary = out / SUMMARY_FILE
        if proc is not None and proc.running:
            state = "running"
        elif summary.is_file():
            state = "done"
        else:
            state = "failed"
        snapshot = json.loads((out / STATE_FILE).read_text(encoding="utf-8"))
        plan = _plan(out)
        solved = json.loads(summary.read_text(encoding="utf-8")) if state == "done" else None
        flown = _flight(run, out)
        if flown is not None:
            flown["fired"] = _fired(run, ident, float(snapshot["t"]) - float(snapshot["elapsed_s"]))
        return {
            "id": ident,
            "state": state,
            "from": {"tick": snapshot["tick"], "t": snapshot["t"]},
            "base": plan.get("base"),
            "start": plan.get("start", "truth"),
            "plan": plan.get("maneuvers") or (solved or {}).get("plan") or [],
            "route": plan.get("route"),
            "flight": flown,
            "spread": _spread(run, ident),
            "snapshot": snapshot,
            "summary": solved,
            "error": _last_lines(out / "predict.log") if state == "failed" else None,
        }

    def predictions(self, run_id: str) -> list[dict[str, Any]]:
        """Every prediction of the run, oldest first."""
        run = self.get(run_id)
        idents = sorted(p.name for p in run.predictions.glob("*") if (p / STATE_FILE).is_file())
        return [self._forecast(run, ident) for ident in idents]

    def delete_prediction(self, run_id: str, ident: str) -> list[str]:
        """Delete a prediction and every plan based on it, stopping any being flown."""
        run = self.get(run_id)
        if not PREDICTION_ID.match(ident) or not (run.predictions / ident / STATE_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        with self.lock:
            plans = (p.name for p in run.predictions.glob("*") if _plan(p).get("base") == ident)
            doomed = [ident, *sorted(plans)]
            for name in doomed:
                if (
                    _flying(run, run.predictions / name)
                    and run.world is not None
                    and run.world.running
                ):
                    self.control(run_id, {"kind": "withdraw", "plan": name})
                for proc in (run.forecasts.pop(name, None), run.spreads.pop(name, None)):
                    if proc is not None and proc.running:
                        proc.stop(5)
                shutil.rmtree(run.predictions / name, ignore_errors=True)
        log.info("world: deleted predictions %s of %s", ", ".join(doomed), run.stem)
        return doomed

    def spread(self, run_id: str, ident: str, body: dict[str, Any]) -> dict[str, Any]:
        """Start flying many copies of a finished prediction (``sim/spread.py``), one at a time.

        A finished or failed spread of the same prediction is replaced.
        """
        run = self.get(run_id)
        out = run.predictions / ident
        if not PREDICTION_ID.match(ident) or not (out / STATE_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        copies, seed = body.get("copies", 100), body.get("seed", 0)
        if type(copies) is not int or not MIN_COPIES <= copies <= MAX_COPIES:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"copies is {MIN_COPIES} to {MAX_COPIES}")
        if type(seed) is not int or seed < 0:
            raise HttpError(HTTPStatus.BAD_REQUEST, "seed is a whole number, 0 or more")
        with self.lock:
            entry = self._forecast(run, ident)
            if entry["state"] != "done":
                raise HttpError(HTTPStatus.BAD_REQUEST, f"{ident} is not a finished prediction")
            if entry["start"] != "estimate":
                raise HttpError(
                    HTTPStatus.BAD_REQUEST,
                    f"{ident} started from the truth; a spread is about what the ground knows",
                )
            if any(p.running for p in run.spreads.values()):
                raise HttpError(HTTPStatus.CONFLICT, "a spread of this run is running")
            shutil.rmtree(out / SPREAD_DIR, ignore_errors=True)
            (out / SPREAD_DIR).mkdir()
            (out / SPREAD_DIR / PROGRESS_FILE).write_text(
                json.dumps({"done": 0, "copies": copies}) + "\n", encoding="utf-8"
            )
            proc = Process(
                f"spread-{ident}",
                [
                    sys.executable,
                    "-m",
                    "sim.spread",
                    "--scenario",
                    str(run.scenario),
                    "--dir",
                    str(out),
                    "--copies",
                    str(copies),
                    "--seed",
                    str(seed),
                ],
                cwd=Path.cwd(),
                env=run.env,
                log_path=out / SPREAD_DIR / "spread.log",
            )
            proc.start()
            run.spreads[ident] = proc
        log.info("world: spread of %s of %s, %s copies", ident, run.stem, copies)
        return self._forecast(run, ident)

    def drop_spread(self, run_id: str, ident: str) -> dict[str, Any]:
        """Delete a prediction's spread, stopping it if it is being flown."""
        run = self.get(run_id)
        out = run.predictions / ident / SPREAD_DIR
        if not PREDICTION_ID.match(ident) or not out.is_dir():
            raise HttpError(HTTPStatus.NOT_FOUND, f"{ident} has no spread")
        with self.lock:
            proc = run.spreads.pop(ident, None)
            if proc is not None and proc.running:
                proc.stop(5)
            shutil.rmtree(out, ignore_errors=True)
        return self._forecast(run, ident)

    def fly(self, run_id: str, ident: str) -> dict[str, Any]:
        """Schedule a finished plan's burns on the flying run, as FCS burn commands."""
        run = self.get(run_id)
        out = run.predictions / ident
        if not PREDICTION_ID.match(ident) or not (out / STATE_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        with self.lock:
            entry = self._forecast(run, ident)
            if entry["state"] != "done" or not entry["plan"]:
                raise HttpError(HTTPStatus.BAD_REQUEST, f"{ident} is not a finished plan")
            if entry["flight"] is not None:
                raise HttpError(HTTPStatus.CONFLICT, f"{ident} has been flown")
            other = next((p.name for p in run.predictions.glob("*") if _flying(run, p)), None)
            if other is not None:
                raise HttpError(HTTPStatus.CONFLICT, f"{other} is flying; withdraw it first")
            offset = _offset(entry)
            route = entry["summary"].get("route")
            burns = _orders(run, entry, 0)
            reply = self.control(run_id, {"kind": "schedule", "plan": ident, "burns": burns})
            flight = {
                "state": "flying",
                "tick": reply.get("tick"),
                "t": float(reply.get("sim_time_s", 0.0)) + offset,
                "burns": [
                    {"t": float(b["t"]), "vehicle": b["spacecraft"]}
                    for b in entry["summary"]["maneuvers"]
                ],
                "gates": [
                    {"goal": n, "t": g["arrive_t"], "by": g["depart_t"], "state": "waiting"}
                    for n, g in enumerate(route["goals"] if route else [], start=1)
                    if g["gate"]
                ],
            }
            (out / FLIGHT_FILE).write_text(json.dumps(flight) + "\n", encoding="utf-8")
        log.info("world: flying plan %s of %s", ident, run.stem)
        return self._forecast(run, ident)

    def withdraw(self, run_id: str, ident: str) -> dict[str, Any]:
        """Drop a flying plan's burns that have not fired."""
        run = self.get(run_id)
        out = run.predictions / ident
        if not PREDICTION_ID.match(ident) or not _flying(run, out):
            raise HttpError(HTTPStatus.NOT_FOUND, f"{ident} is not flying")
        with self.lock:
            reply = self.control(run_id, {"kind": "withdraw", "plan": ident})
            flight = json.loads((out / FLIGHT_FILE).read_text(encoding="utf-8"))
            flight.update(state="withdrawn", withdrawn=reply.get("withdrawn", 0))
            (out / FLIGHT_FILE).write_text(json.dumps(flight) + "\n", encoding="utf-8")
        return self._forecast(run, ident)

    def board(self, run_id: str, ident: str, goal: int) -> dict[str, Any]:
        """The go/no-go board at a flying route's hold (``sim/gates.py``), and the hold's state."""
        run, entry, gate = self._gate(run_id, ident, goal)
        standing = newest(run.track)
        t = None if standing is None else float(standing[1][0])
        return {"t": t, "gate": gate, "board": self._board(run, entry, goal)}

    def decide(self, run_id: str, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Send a route's burns up to its next hold on a go, or drop them on a no-go.

        Both are logged on the run with the board as it stood.
        """
        if call not in ("go", "no-go"):
            raise HttpError(HTTPStatus.BAD_REQUEST, "call is go or no-go")
        with self.lock:
            run, entry, gate = self._gate(run_id, ident, goal)
            flight = json.loads((run.predictions / ident / FLIGHT_FILE).read_text("utf-8"))
            if entry["flight"]["state"] != "flying" or gate["state"] != "waiting":
                raise HttpError(
                    HTTPStatus.CONFLICT,
                    f"the hold at goal {goal} of {ident} takes no call: it is {gate['state']}"
                    + (
                        "; its departure has passed, so plan again from here"
                        if gate["state"] == "missed"
                        else ""
                    ),
                )
            standing = newest(run.track)
            if call == "go" and (standing is None or standing[1][0] < gate["t"]):
                raise HttpError(
                    HTTPStatus.CONFLICT, f"the hold at goal {goal} starts at t={gate['t']:.0f} s"
                )
            lines = self._board(run, entry, goal)
            stage = [g["goal"] for g in flight["gates"]].index(goal) + 1
            if call == "go":
                burns = _orders(run, entry, stage)
                self.control(run_id, {"kind": "schedule", "plan": ident, "burns": burns})
            self.control(
                run_id,
                {
                    "kind": "decision",
                    "vehicle": entry["summary"]["route"]["spacecraft"],
                    "plan": ident,
                    "goal": goal,
                    "call": call,
                    "board": {line["label"]: [line["ok"], line["value"]] for line in lines},
                },
            )
            flight["gates"][stage - 1].update(state=call, board=lines)
            if call == "no-go":
                flight["state"] = "held"
            (run.predictions / ident / FLIGHT_FILE).write_text(
                json.dumps(flight) + "\n", encoding="utf-8"
            )
        log.info("world: %s at goal %s of %s of %s", call, goal, ident, run.stem)
        return self._forecast(run, ident)

    def _gate(
        self, run_id: str, ident: str, goal: int
    ) -> tuple[Run, dict[str, Any], dict[str, Any]]:
        """A flown route's listing entry and its hold at ``goal``."""
        run = self.get(run_id)
        if not PREDICTION_ID.match(ident) or not (run.predictions / ident / STATE_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        entry = self._forecast(run, ident)
        gates = (entry["flight"] or {}).get("gates") or []
        gate = next((g for g in gates if g["goal"] == goal), None)
        if gate is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"{ident} flies no hold at goal {goal}")
        return run, entry, gate

    @staticmethod
    def _board(run: Run, entry: dict[str, Any], goal: int) -> list[dict[str, Any]]:
        document = load_document(run.scenario)
        return board(
            document,
            entry["summary"]["route"],
            goal,
            entry["summary"]["maneuvers"],
            entry["flight"]["fired"],
            run.track,
            last_sample(run.samples),
            approach_now(document, run.track),
        )

    def safety(self, run_id: str) -> dict[str, Any] | None:
        """How the live run stands by its approach rules; None without rules or a track."""
        run = self.get(run_id)
        return approach_now(load_document(run.scenario), run.track)

    def abort(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Drop every flying plan's burns, stop the vehicle's burn and fly its retreat."""
        run = self.get(run_id)
        vehicle = require(body, "vehicle", str)
        if vehicle not in dict(run.vehicles):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"no spacecraft {vehicle!r} flies here")
        force, longest = _burn_limits(run, vehicle)
        with self.lock:
            reply = self.control(
                run_id,
                {
                    "kind": "abort",
                    "vehicle": vehicle,
                    "max_force_n": force,
                    "max_duration_s": longest,
                },
            )
            for out in run.predictions.glob("*"):
                if _flying(run, out):
                    flight = json.loads((out / FLIGHT_FILE).read_text(encoding="utf-8"))
                    flight.update(state="aborted")
                    (out / FLIGHT_FILE).write_text(json.dumps(flight) + "\n", encoding="utf-8")
        log.warning("world: abort of %s in %s", vehicle, run.stem)
        return {k: reply.get(k) for k in ("dropped", "stopped", "retreat", "problem", "tick")}

    def deviation(self, run_id: str, ident: str) -> dict[str, Any] | None:
        """How far the live run is from a finished prediction at the live run's newest row.

        With a finished spread, each spacecraft also gets its place in it: ``sigmas`` and
        whether that is ``inside`` where 99% of the copies are.
        """
        run = self.get(run_id)
        planned = run.predictions / ident / TRACK_DIR
        if not PREDICTION_ID.match(ident) or not (planned / HEADER_FILE).is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no finished prediction {ident}")
        if not (run.track / HEADER_FILE).is_file():
            return None
        off = deviation(planned, run.track)
        spread = run.predictions / ident / SPREAD_DIR / SPREAD_FILE
        if off is None or not spread.is_file():
            return off
        scatter = json.loads(spread.read_text(encoding="utf-8"))
        for craft in off["spacecraft"]:
            sigmas = place(scatter, craft["spacecraft"], off["t"], craft["ric_m"])
            craft["sigmas"] = sigmas
            craft["inside"] = None if sigmas is None else sigmas <= INSIDE_SIGMAS
        return off

    def prediction_track(self, run_id: str, ident: str) -> Path:
        """A prediction's track directory."""
        run = self.get(run_id)
        if not PREDICTION_ID.match(ident) or not (run.predictions / ident).is_dir():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no prediction {ident}")
        return run.predictions / ident / TRACK_DIR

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


def _fired(run: Run, ident: str, offset: float) -> list[dict[str, Any]]:
    """The burns of plan ``ident`` the world has applied or refused, at run time."""
    if not run.events.is_file():
        return []
    fired = []
    for line in run.events.read_text(encoding="utf-8", errors="replace").splitlines():
        record = json.loads(line) if line.strip() else {}
        args = record.get("args") or {}
        if record.get("source") != "plan" or args.get("plan") != ident:
            continue
        result = record.get("result") or {}
        fired.append(
            {
                "maneuver": args.get("maneuver"),
                "vehicle": args.get("vehicle"),
                "t": float(record.get("sim_time_s", 0.0)) + offset,
                "refused": record.get("refused"),
                "force_n": result.get("force_n"),
                "duration_s": result.get("duration_s"),
            }
        )
        if record.get("kind") == "correct":
            fired[-1].update(
                role=args.get("role"),
                goal=args.get("goal"),
                size_mps=result.get("size_mps"),
                miss_m=result.get("miss_m"),
                share=result.get("share"),
                skipped=result.get("skipped"),
                problem=result.get("problem"),
            )
    return fired


def _spread(run: Run, ident: str) -> dict[str, Any] | None:
    """A prediction's spread for the listing: its progress, then what it found."""
    out = run.predictions / ident / SPREAD_DIR
    if not (out / PROGRESS_FILE).is_file():
        return None
    progress = json.loads((out / PROGRESS_FILE).read_text(encoding="utf-8"))
    proc = run.spreads.get(ident)
    found, error = None, None
    if proc is not None and proc.running:
        state = "running"
    elif (out / SPREAD_FILE).is_file():
        state = "done"
        found = json.loads((out / SPREAD_FILE).read_text(encoding="utf-8"))
        # The scatter over time stays with the world, which places the live run in it.
        del found["t"]
        for craft in found["spacecraft"]:
            del craft["mean_ric_m"], craft["cov_ric_m2"]
    else:
        state = "failed"
        error = _last_lines(out / "spread.log")
    return {"state": state, **progress, "found": found, "error": error}


def _offset(entry: dict[str, Any]) -> float:
    """The run time at the world's simulated second zero."""
    return float(entry["snapshot"]["t"]) - float(entry["snapshot"]["elapsed_s"])


def _burn_limits(run: Run, vehicle: str) -> tuple[float, float]:
    """The largest force [N] and the longest burn [s] the vehicle's flight software accepts."""
    limits = scenario_defaults(run.scenario, vehicle)["FCS.Limits"]
    force, longest = limits["BurnMaxForceN"], limits["BurnMaxDurationS"]
    assert isinstance(force, (int, float)) and isinstance(longest, (int, float))
    return float(force), float(longest)


def _orders(run: Run, entry: dict[str, Any], stage: int) -> list[dict[str, Any]]:
    """A finished plan's burns for the world's timeline, those after ``stage`` go/no-go holds."""
    offset = _offset(entry)
    flown = entry["summary"]["maneuvers"]
    route = entry["summary"].get("route")
    stages = route["stages"] if route else [0] * len(flown)
    corrections = (route or {}).get("corrections") or []
    sized = {c["maneuver"]: c for c in corrections if c["role"] != "correction"}
    burns = []
    for n, (burn, at) in enumerate(zip(flown, stages, strict=True), start=1):
        if at != stage:
            continue
        force, longest = _burn_limits(run, burn["spacecraft"])
        burns.append(
            {
                "at": float(burn["t"]) - offset,
                "vehicle": burn["spacecraft"],
                "dv_N": burn["dv_N"],
                "mass_kg": burn["mass_kg"],
                "thrust_scale": burn["thrust_scale"],
                "max_force_n": force,
                "max_duration_s": longest,
                "maneuver": n,
                **(_correction(sized[n], offset) if n in sized else {}),
            }
        )
    for order in corrections:
        if order["role"] != "correction" or order["stage"] != stage:
            continue
        force, longest = _burn_limits(run, order["vehicle"])
        limits = {"max_force_n": force, "max_duration_s": longest}
        numbers = {k: order[k] for k in ("vehicle", "mass_kg", "thrust_scale")}
        at = float(order["t"]) - offset
        burns.append({"at": at, **numbers, **limits, **_correction(order, offset)})
    return sorted(burns, key=lambda b: b["at"])


def _correction(order: dict[str, Any], offset: float) -> dict[str, Any]:
    """What the world needs to size a route's correction when it is due."""
    return {
        "kind": "correct",
        "until": float(order["until"]) - offset,
        **{k: order[k] for k in ("around", "goal", "aim_m", "limit_mps", "role")},
        **{k: order[k] for k in ("drift_m", "clear") if k in order},
    }


def _flight(run: Run, directory: Path) -> dict[str, Any] | None:
    """A flown plan's record, or None; a hold whose departure passed without a go is missed."""
    path = directory / FLIGHT_FILE
    if not path.is_file():
        return None
    flight: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    waiting = next((g for g in flight.get("gates") or [] if g["state"] == "waiting"), None)
    if waiting is None or flight["state"] != "flying":
        return flight
    standing = newest(run.track)
    if standing is not None and standing[1][0] >= waiting["by"]:
        waiting["state"] = "missed"
        flight["state"] = "held"
    return flight


def _flying(run: Run, directory: Path) -> bool:
    """Whether a prediction's burns are on the run: not withdrawn, aborted or held."""
    flight = _flight(run, directory)
    return flight is not None and flight["state"] == "flying"


def _plan(directory: Path) -> dict[str, Any]:
    """A prediction's plan file, or an empty plan."""
    path = directory / PLAN_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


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

    @server.route("GET", "/packs")
    def packs(_: Request) -> Reply:
        return Reply(json={"packs": [world.wheels.describe(r) for r in world.wheels.packs()]})

    @server.route("PUT", f"/packs/{PACK_REF}/wheels/(?P<name>[A-Za-z0-9_.+-]+\\.whl)")
    def put_wheel(request: Request) -> Reply:
        params = request.params
        try:
            return Reply(
                json=world.wheels.put(
                    params["ref"], params["name"], request.query.get("sha256", ""), request.body
                )
            )
        except PackFileError as exc:
            raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc)) from exc

    @server.route("DELETE", f"/packs/{PACK_REF}")
    def remove_pack(request: Request) -> Reply:
        world.wheels.remove(request.params["ref"])
        return Reply(json={"removed": request.params["ref"]})

    mujoco = "/mujoco/(?P<name>[a-z][a-z0-9_-]{0,47})"

    @server.route("GET", "/mujoco")
    def mujoco_models(_: Request) -> Reply:
        return Reply(json={"models": world.mujoco.entries()})

    @server.route("GET", mujoco)
    def mujoco_model(request: Request) -> Reply:
        return Reply(json=world.mujoco.get(request.params["name"]))

    @server.route("GET", f"{mujoco}/model\\.xml")
    def mujoco_file(request: Request) -> Reply:
        return Reply(file=world.mujoco.file(request.params["name"]), content_type="application/xml")

    @server.route("GET", f"{mujoco}/layout")
    def mujoco_layout(request: Request) -> Reply:
        return Reply(json=world.mujoco.layout(request.params["name"]))

    @server.route("PUT", mujoco)
    def put_mujoco(request: Request) -> Reply:
        text = require(request.json(), "xml", str)
        return Reply(json=world.mujoco.put(request.params["name"], text.encode("utf-8")))

    @server.route("DELETE", mujoco)
    def remove_mujoco(request: Request) -> Reply:
        world.mujoco.delete(request.params["name"])
        return Reply(json={"removed": request.params["name"]})

    @server.route("PUT", base)
    def start(request: Request) -> Reply:
        return Reply(json=world.start(request.params["run"], request.json()))

    @server.route("PUT", f"{base}/draft")
    def draft(request: Request) -> Reply:
        return Reply(json=world.draft(request.params["run"], request.json()))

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

    @server.route("GET", f"{base}/devices\\.jsonl")
    def device_trace(request: Request) -> Reply:
        path = world.get(request.params["run"]).device_trace
        raw = request.query.get("offset", "0")
        if not raw.isdigit():
            raise HttpError(HTTPStatus.BAD_REQUEST, "offset must be a byte count")
        if not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, "the run placed no pack devices")
        return Reply(body=track_chunk(path, int(raw)), content_type="text/plain")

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

    @server.route("POST", f"{base}/predictions")
    def predict(request: Request) -> Reply:
        return Reply(json=world.predict(request.params["run"], request.json()))

    @server.route("GET", f"{base}/predictions")
    def predictions(request: Request) -> Reply:
        return Reply(json={"predictions": world.predictions(request.params["run"])})

    @server.route("DELETE", f"{base}/predictions/(?P<id>[a-z0-9_-]+)")
    def delete_prediction(request: Request) -> Reply:
        deleted = world.delete_prediction(request.params["run"], request.params["id"])
        return Reply(json={"deleted": deleted})

    @server.route("POST", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/spread")
    def spread(request: Request) -> Reply:
        return Reply(json=world.spread(request.params["run"], request.params["id"], request.json()))

    @server.route("DELETE", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/spread")
    def drop_spread(request: Request) -> Reply:
        return Reply(json=world.drop_spread(request.params["run"], request.params["id"]))

    @server.route("POST", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/fly")
    def fly(request: Request) -> Reply:
        return Reply(json=world.fly(request.params["run"], request.params["id"]))

    @server.route("DELETE", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/fly")
    def withdraw(request: Request) -> Reply:
        return Reply(json=world.withdraw(request.params["run"], request.params["id"]))

    gate = f"{base}/predictions/(?P<id>[a-z0-9_-]+)/gates/(?P<goal>[0-9]{{1,2}})"

    @server.route("GET", gate)
    def show_gate(request: Request) -> Reply:
        params = request.params
        return Reply(json=world.board(params["run"], params["id"], int(params["goal"])))

    @server.route("POST", gate)
    def decide(request: Request) -> Reply:
        params = request.params
        call = require(request.json(), "call", str)
        return Reply(json=world.decide(params["run"], params["id"], int(params["goal"]), call))

    @server.route("GET", f"{base}/safety")
    def safety(request: Request) -> Reply:
        return Reply(json={"safety": world.safety(request.params["run"])})

    @server.route("POST", f"{base}/abort")
    def abort(request: Request) -> Reply:
        return Reply(json=world.abort(request.params["run"], request.json()))

    @server.route("GET", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/deviation")
    def deviation(request: Request) -> Reply:
        return Reply(
            json={"deviation": world.deviation(request.params["run"], request.params["id"])}
        )

    @server.route("GET", f"{base}/predictions/(?P<id>[a-z0-9_-]+)/track/(?P<name>[a-z0-9.]+)")
    def prediction_track(request: Request) -> Reply:
        raw = request.query.get("offset", "0")
        if not raw.isdigit():
            raise HttpError(HTTPStatus.BAD_REQUEST, "offset must be a byte count")
        directory = world.prediction_track(request.params["run"], request.params["id"])
        return Reply(
            body=track_file(directory, request.params["name"], int(raw)),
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
