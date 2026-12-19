"""The render agent: run one scryer per run and serve the frames it dumps.

scryer keeps its scene and its dump directory for its lifetime, so each run starts
a fresh scryer on an empty frame directory and its own scene port, from
``ORRERY_SCENE_PORT`` up, ``ORRERY_RENDER_SCENES`` of them. Readiness is a listening socket in
``/proc/net/tcp``: a probe connection would break the world's first request. A run that names
uploaded models (``services/models.py``) gets its own assets directory holding copies of them.

    python3 -m services.render
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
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
)
from services.models import ModelStore, Resolved, build_assets, decode_upload

log = logging.getLogger("orrery.render")

FRAME = re.compile(r"^\d+-cam-?\d+\.png$")
#: A model name in a path; the store refuses names its own rule does not allow.
MODEL = r"(?P<model>[A-Za-z0-9_-]{1,64})"
#: A file of a model's set in a path.
MODEL_FILE = r"(?P<file>[A-Za-z0-9][A-Za-z0-9._-]{0,99})"
#: What a model file is served as, by suffix.
MODEL_TYPES = {".obj": "text/plain", ".mtl": "text/plain", ".png": "image/png"}
#: A run id, as control names runs.
RUN_ID = r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})"
#: Finished runs kept for collection; older ones are removed when a run starts.
KEEP_FINISHED = 4
#: TCP state LISTEN in /proc/net/tcp.
LISTEN = "0A"


@dataclass(frozen=True)
class Settings:
    """Where scryer lives, the scene ports it binds and where frames land."""

    scryer: Path
    assets: Path
    scene_port: int
    scenes: int
    device: str
    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read the scryer paths, scene port, device label and API address."""
        return cls(
            scryer=Path(os.environ.get("SCRYER_BIN", "/usr/local/bin/scryer")),
            assets=Path(os.environ.get("SCRYER_ASSETS", "/opt/scryer/assets")),
            scene_port=env_int("ORRERY_SCENE_PORT", 5556),
            scenes=env_int("ORRERY_RENDER_SCENES", 4),
            device=os.environ.get("ORRERY_RENDER_DEVICE", "software (lavapipe)"),
            work=Path(os.environ.get("ORRERY_RENDER_WORK", "/var/lib/orrery/render")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8492),
        )


def listening(port: int, table: Path = Path("/proc/net/tcp")) -> bool:
    """True when some socket in ``table`` listens on ``port``."""
    want = f":{port:04X}"
    for line in table.read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) > 3 and fields[1].endswith(want) and fields[3] == LISTEN:
            return True
    return False


def identity(settings: Settings) -> dict[str, Any]:
    """Return the renderer record a flight manifest carries, without its scene port."""
    facts: dict[str, str] = {}
    version = Path(os.environ.get("SCRYER_VERSION_FILE", "/opt/scryer/VERSION"))
    if version.is_file():
        for line in version.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            facts[key.strip()] = value.strip()
    binary = settings.scryer
    return {
        "name": "scryer",
        "version": facts.get("version", "unknown"),
        "commit": facts.get("commit", "unknown"),
        "binary": str(binary),
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()
        if binary.is_file()
        else "unknown",
        "backend": "service",
        "device": settings.device,
    }


class Renderer:
    """The scryer process of one run, on its own scene port and frame directory."""

    def __init__(
        self,
        settings: Settings,
        root: Path,
        port: int,
        record: dict[str, Any],
        models: list[Resolved] | None = None,
    ) -> None:
        """Keep the run's frames and log under ``root``; scryer binds ``port``."""
        self.settings = settings
        self.root = root
        self.port = port
        self.models = models or []
        self.record = {**record, "port": port, "models": {m.name: m.record() for m in self.models}}
        self.process: Process | None = None
        self.started = time.time()

    @property
    def frames(self) -> Path:
        """Where scryer dumps this run's frames."""
        return self.root / "frames"

    @property
    def running(self) -> bool:
        """Whether scryer is running."""
        return self.process is not None and self.process.running

    def start(self, timeout: float = 30) -> dict[str, Any]:
        """Start scryer on an empty frame directory and wait until it listens."""
        shutil.rmtree(self.root, ignore_errors=True)
        self.frames.mkdir(parents=True)
        assets = self.settings.assets
        uploads = [m for m in self.models if m.directory is not None]
        if uploads:
            assets = build_assets(assets, self.root / "assets", uploads)
        port = self.port
        if listening(port):
            raise HttpError(HTTPStatus.CONFLICT, f"tcp/{port} already has a listener")
        self.process = Process(
            "scryer",
            [
                str(self.settings.scryer),
                *("--bind", f"tcp://0.0.0.0:{port}"),
                *("--assets", str(assets)),
                *("--dump-images", str(self.frames)),
            ],
            cwd=self.root,
            env=dict(os.environ),
            log_path=self.root / "scryer.log",
        )
        self.process.start()
        deadline = time.monotonic() + timeout
        while not listening(port):
            if not self.process.running:
                tail = self.process.lines()[0][-5:]
                raise HttpError(
                    HTTPStatus.BAD_GATEWAY, "scryer exited before binding: " + " | ".join(tail)
                )
            if time.monotonic() > deadline:
                self.process.stop(grace=2)
                raise HttpError(HTTPStatus.GATEWAY_TIMEOUT, f"scryer bound nothing on tcp/{port}")
            time.sleep(0.25)
        log.info("scryer listening on tcp/%d", port)
        return self.describe()

    def stop(self) -> dict[str, Any]:
        """Stop scryer and keep the frames for collection."""
        if self.running:
            # scryer ignores SIGTERM; the grace only covers a future build that honours it.
            assert self.process is not None
            self.process.stop(grace=2)
        return self.describe()

    def describe(self) -> dict[str, Any]:
        """Return the renderer's state for an API response."""
        return {
            "state": "running" if self.running else ("exited" if self.process else "idle"),
            "process": self.process.describe() if self.process else None,
            "record": self.record,
            "frames": len(self.frame_names()),
        }

    def frame_names(self) -> list[str]:
        """Return the frame file names dumped so far."""
        if not self.frames.is_dir():
            return []
        return sorted(p.name for p in self.frames.iterdir() if FRAME.match(p.name))


class RenderService:
    """Every run's renderer, rendering or finished and not yet removed."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.runs: dict[str, Renderer] = {}
        self.lock = threading.Lock()
        self._identity: dict[str, Any] | None = None
        self.models = ModelStore(settings.work / "models", settings.assets)

    def get(self, run_id: str) -> Renderer:
        """Return a run's renderer, refusing with 404 when there is none by that id."""
        renderer = self.runs.get(run_id)
        if renderer is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no run {run_id} on this renderer")
        return renderer

    def rendering(self) -> list[str]:
        """Return the ids of the runs whose scryer runs."""
        return [k for k, r in self.runs.items() if r.running]

    def start(
        self, run_id: str, models: list[str] | None = None, timeout: float = 30
    ) -> dict[str, Any]:
        """Start a scryer for ``run_id`` on the lowest free scene port, with ``models`` pinned."""
        resolved = self.models.resolve(models or [])
        with self.lock:
            if run_id in self.rendering():
                raise HttpError(HTTPStatus.CONFLICT, f"run {run_id} is already rendering")
            self._remove(run_id)
            done = sorted((r.started, k) for k, r in self.runs.items() if not r.running)
            for _started, old in done[: max(0, len(done) - KEEP_FINISHED)]:
                self._remove(old)
            busy = {r.port for r in self.runs.values() if r.running}
            first = self.settings.scene_port
            port = next(
                (p for p in range(first, first + self.settings.scenes) if p not in busy), None
            )
            if port is None:
                raise HttpError(
                    HTTPStatus.CONFLICT,
                    f"all {self.settings.scenes} scene ports are rendering other runs;"
                    " raise ORRERY_RENDER_SCENES to render more at once",
                )
            if self._identity is None:
                self._identity = identity(self.settings)
            renderer = Renderer(
                self.settings, self.settings.work / "runs" / run_id, port, self._identity, resolved
            )
            self.runs[run_id] = renderer
            return renderer.start(timeout)

    def _remove(self, run_id: str) -> None:
        renderer = self.runs.pop(run_id, None)
        if renderer is not None:
            renderer.stop()
            shutil.rmtree(renderer.root, ignore_errors=True)

    def remove(self, run_id: str) -> None:
        """Stop a run's scryer and remove its frames once control has collected them."""
        with self.lock:
            self.get(run_id)
            self._remove(run_id)

    def reset(self) -> list[str]:
        """Stop every scryer and remove every run; return the ids that were rendering."""
        with self.lock:
            stopped = self.rendering()
            for run_id in list(self.runs):
                self._remove(run_id)
        return stopped


def build_server(service: RenderService) -> Server:
    """Return the HTTP API over ``service``: one set of routes per run id."""
    server = Server("render")
    base = f"/runs/{RUN_ID}"

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        return Reply(
            json={
                "service": "render",
                "ok": service.settings.scryer.is_file(),
                "rendering": service.rendering(),
                "scenes": service.settings.scenes,
            }
        )

    @server.route("POST", "/reset")
    def reset(_: Request) -> Reply:
        return Reply(json={"stopped": service.reset()})

    @server.route("PUT", base)
    def start(request: Request) -> Reply:
        models = request.json().get("models", [])
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            raise HttpError(HTTPStatus.BAD_REQUEST, "models must be a list of model names")
        return Reply(json=service.start(request.params["run"], models))

    @server.route("GET", base)
    def show(request: Request) -> Reply:
        return Reply(json=service.get(request.params["run"]).describe())

    @server.route("DELETE", base)
    def remove(request: Request) -> Reply:
        service.remove(request.params["run"])
        return Reply(json={"removed": request.params["run"]})

    @server.route("POST", f"{base}/stop")
    def stop(request: Request) -> Reply:
        return Reply(json=service.get(request.params["run"]).stop())

    @server.route("GET", f"{base}/log")
    def scryer_log(request: Request) -> Reply:
        return lines_reply(service.get(request.params["run"]).process, request.query.get("since"))

    @server.route("GET", f"{base}/frames")
    def frames(request: Request) -> Reply:
        return Reply(json={"frames": service.get(request.params["run"]).frame_names()})

    @server.route("GET", f"{base}/frames/(?P<name>\\d+-cam-?\\d+\\.png)")
    def frame(request: Request) -> Reply:
        path = service.get(request.params["run"]).frames / request.params["name"]
        if not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, "no such frame")
        return Reply(file=path, content_type="image/png")

    @server.route("GET", "/models")
    def models(_: Request) -> Reply:
        return Reply(json={"models": service.models.entries()})

    @server.route("GET", f"/models/{MODEL}")
    def model(request: Request) -> Reply:
        return Reply(json=service.models.get(request.params["model"]))

    @server.route("PUT", f"/models/{MODEL}")
    def upload(request: Request) -> Reply:
        files = decode_upload(request.json())
        return Reply(json=service.models.put(request.params["model"], files))

    @server.route("DELETE", f"/models/{MODEL}")
    def delete(request: Request) -> Reply:
        service.models.delete(request.params["model"])
        return Reply(json={"removed": request.params["model"]})

    @server.route("GET", f"/models/{MODEL}/files/{MODEL_FILE}")
    def model_file(request: Request) -> Reply:
        path = service.models.file(request.params["model"], request.params["file"])
        kind = MODEL_TYPES.get(path.suffix.lower(), "image/jpeg")
        return Reply(file=path, content_type=kind)

    return server


def main() -> None:
    """Serve the render API."""
    configure_logging()
    settings = Settings.from_env()
    settings.work.mkdir(parents=True, exist_ok=True)
    build_server(RenderService(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
