"""The link agent: one ground link emulator per spacecraft of each run (``sim/link_emulator.py``).

Runs fly side by side, each under ``/runs/<id>`` with its own workspace; a spacecraft's
ports follow its flight slot, so runs never share one.

Each emulator owns its spacecraft's published ground ports and dials that spacecraft's
gs_tcp on its flight computer. Each emulator takes its link mode and the run's pause
from the world's link order at every tick (``sim/run_control.py``).

    python -m services.link
"""

from __future__ import annotations

import io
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

log = logging.getLogger("orrery.link")

VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*$")
#: A run id, as control names runs.
RUN_ID = r"(?P<run>[A-Za-z0-9][A-Za-z0-9_-]{0,63})"
#: Finished runs kept for collection; older ones are removed when a run starts.
KEEP_FINISHED = 4
EMULATOR = (sys.executable, "-m", "sim.link_emulator")
ROUTER = (sys.executable, "-m", "sim.crosslink_router")


@dataclass(frozen=True)
class Settings:
    """Where runs live and where the API listens."""

    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read ``ORRERY_LINK_WORK``, ``HOST`` and ``PORT``."""
        return cls(
            work=Path(os.environ.get("ORRERY_LINK_WORK", "/var/lib/orrery/link")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8493),
        )


def _crosslink(item: object, hosts: dict[int, str]) -> str:
    """Return the router's ``--link`` argument for one ``crosslinks`` entry of a start body."""
    if not isinstance(item, dict) or not VEHICLE.match(str(item.get("name", ""))):
        raise HttpError(HTTPStatus.BAD_REQUEST, "each crosslink needs a name")
    try:
        index, tx, rx = int(item["index"]), int(item["tx"]), int(item["rx"])
        tx_cpu, rx_cpu = int(item["tx_processor"]), int(item["rx_processor"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HttpError(
            HTTPStatus.BAD_REQUEST,
            "each crosslink needs index, tx, rx, tx_processor and rx_processor",
        ) from exc
    if tx not in hosts or rx not in hosts:
        raise HttpError(HTTPStatus.BAD_REQUEST, f"crosslink {item['name']} names no vehicle")
    ends = f"{tx}:{tx_cpu}:{hosts[tx]}:{rx}:{rx_cpu}:{hosts[rx]}"
    return f"--link={index}:{item['name']}:{ends}"


class Links:
    """The emulators of one run."""

    def __init__(self, root: Path) -> None:
        """Keep the run's logs and received files under ``root``."""
        self.root = root
        self.started = time.time()
        self.stem = ""
        self.emulators: dict[str, Process] = {}
        self.router: Process | None = None
        self.lock = threading.Lock()

    @property
    def running(self) -> bool:
        """Whether any emulator or the crosslink router is running."""
        procs = [*self.emulators.values(), *([self.router] if self.router else [])]
        return any(p.running for p in procs)

    def describe(self) -> dict[str, Any]:
        """Return every emulator's state."""
        return {
            "stem": self.stem,
            "running": any(p.running for p in self.emulators.values()),
            "links": {name: proc.describe() for name, proc in self.emulators.items()},
            "crosslinks": self.router.describe() if self.router is not None else None,
        }

    def _stop_all(self) -> None:
        procs = list(self.emulators.values())
        if self.router is not None:
            procs.append(self.router)
        stop_all(procs, 5)

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start one emulator per spacecraft in ``body``."""
        stem = require(body, "stem", str)
        world_host = require(body, "world_host", str)
        raw = require(body, "vehicles", list)
        if not HOST.match(world_host):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{world_host}' is not a host name")
        vehicles: list[tuple[str, int, str]] = []
        for item in raw:
            if not isinstance(item, dict) or not VEHICLE.match(str(item.get("name", ""))):
                raise HttpError(HTTPStatus.BAD_REQUEST, "each vehicle needs a name and instance")
            radio = str(item.get("radio_host", ""))
            if not HOST.match(radio):
                raise HttpError(HTTPStatus.BAD_REQUEST, f"'{radio}' is not a radio host")
            vehicles.append((str(item["name"]), int(item.get("instance", 0)), radio))
        hosts = {instance: radio for _, instance, radio in vehicles}
        crosslinks = [_crosslink(item, hosts) for item in body.get("crosslinks") or []]
        with self.lock:
            self._stop_all()
            self.router = None
            shutil.rmtree(self.root, ignore_errors=True)
            self.root.mkdir(parents=True)
            self.stem = stem
            self.emulators = {}
            env = {**os.environ, "PYTHONUNBUFFERED": "1"}
            for name, instance, radio in vehicles:
                proc = Process(
                    f"link-{name}",
                    [
                        *EMULATOR,
                        "--instance",
                        str(instance),
                        "--name",
                        name,
                        "--world-host",
                        world_host,
                        "--radio-host",
                        radio,
                        "--archive",
                        str(self.archive(name)),
                        "--commands",
                        str(self.commands_path(name)),
                    ],
                    cwd=Path.cwd(),
                    env=env,
                    log_path=self.root / f"link-{name}.log",
                )
                proc.start()
                self.emulators[name] = proc
            if crosslinks:
                self.router = Process(
                    "crosslink",
                    [*ROUTER, "--world-host", world_host, *crosslinks],
                    cwd=Path.cwd(),
                    env=env,
                    log_path=self.root / "crosslink.log",
                )
                self.router.start()
            log.info(
                "link: %s with %d spacecraft, %d crosslinks", stem, len(vehicles), len(crosslinks)
            )
            return self.describe()

    def archive(self, vehicle: str) -> Path:
        """Where one emulator keeps the files its ground station receives."""
        return self.root / f"files-{vehicle}"

    def commands_path(self, vehicle: str) -> Path:
        """Where one emulator keeps a line for every command it sent."""
        return self.root / f"commands-{vehicle}.jsonl"

    def commands(self, vehicle: str) -> bytes:
        """Return one emulator's command lines."""
        path = self.commands_path(vehicle)
        if vehicle not in self.emulators or not path.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no commands for {vehicle}")
        return path.read_bytes()

    def files_tar(self, vehicle: str) -> bytes:
        """Return the files the ground received from ``vehicle`` as an uncompressed tar."""
        if vehicle not in self.emulators:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no link for {vehicle}")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            source = self.archive(vehicle)
            for path in sorted(source.glob("*")) if source.is_dir() else []:
                tar.add(path, arcname=path.name)
        return buffer.getvalue()

    def stop(self) -> dict[str, Any]:
        """Stop every emulator and the crosslink router."""
        with self.lock:
            self._stop_all()
        return self.describe()


class LinkService:
    """Every run's emulators, flying or finished and not yet removed."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.runs: dict[str, Links] = {}
        self.lock = threading.Lock()

    def get(self, run_id: str) -> Links:
        """Return a run's emulators, refusing with 404 when there is no run by that id."""
        links = self.runs.get(run_id)
        if links is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no run {run_id} on this link service")
        return links

    def running(self) -> list[str]:
        """Return the ids of the runs with emulators running."""
        return [k for k, links in self.runs.items() if links.running]

    def start(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Start a run's emulators; a finished run by the same id is replaced."""
        with self.lock:
            if run_id in self.running():
                raise HttpError(HTTPStatus.CONFLICT, f"run {run_id} already has links running")
            self._remove(run_id)
            done = sorted((r.started, k) for k, r in self.runs.items() if not r.running)
            for _started, old in done[: max(0, len(done) - KEEP_FINISHED)]:
                self._remove(old)
            links = Links(self.settings.work / "runs" / run_id)
            self.runs[run_id] = links
        return links.start(body)

    def _remove(self, run_id: str) -> None:
        links = self.runs.pop(run_id, None)
        if links is not None:
            links.stop()
            shutil.rmtree(links.root, ignore_errors=True)

    def remove(self, run_id: str) -> None:
        """Stop a run's emulators and remove its workspace once control has collected it."""
        with self.lock:
            self.get(run_id)
            self._remove(run_id)

    def reset(self) -> list[str]:
        """Stop every run's emulators and remove every run; return the ids that ran."""
        with self.lock:
            stopped = self.running()
            for run_id in list(self.runs):
                self._remove(run_id)
        return stopped


def build_server(service: LinkService) -> Server:
    """Return the HTTP API over ``service``: one set of routes per run id."""
    server = Server("link")
    base = f"/runs/{RUN_ID}"
    vehicle = "(?P<vehicle>[a-z0-9][a-z0-9_-]*)"

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        return Reply(json={"service": "link", "ok": True, "running": service.running()})

    @server.route("POST", "/reset")
    def reset(_: Request) -> Reply:
        return Reply(json={"stopped": service.reset()})

    @server.route("PUT", base)
    def start(request: Request) -> Reply:
        return Reply(json=service.start(request.params["run"], request.json()))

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

    @server.route("GET", f"{base}/crosslinks/log")
    def crosslink_log(request: Request) -> Reply:
        return lines_reply(service.get(request.params["run"]).router, request.query.get("since"))

    @server.route("GET", f"{base}/links/{vehicle}/log")
    def link_log(request: Request) -> Reply:
        links = service.get(request.params["run"])
        return lines_reply(
            links.emulators.get(request.params["vehicle"]), request.query.get("since")
        )

    @server.route("GET", f"{base}/links/{vehicle}/commands")
    def commands(request: Request) -> Reply:
        links = service.get(request.params["run"])
        return Reply(
            body=links.commands(request.params["vehicle"]), content_type="application/x-ndjson"
        )

    @server.route("GET", f"{base}/links/{vehicle}/files\\.tar")
    def files(request: Request) -> Reply:
        links = service.get(request.params["run"])
        return Reply(
            body=links.files_tar(request.params["vehicle"]), content_type="application/x-tar"
        )

    return server


def main() -> None:
    """Serve the link API."""
    configure_logging()
    settings = Settings.from_env()
    build_server(LinkService(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
