"""The link agent: run one ground link emulator per spacecraft of a run (``sim/link_emulator.py``).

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
    except (KeyError, TypeError, ValueError) as exc:
        raise HttpError(HTTPStatus.BAD_REQUEST, "each crosslink needs index, tx and rx") from exc
    if tx not in hosts or rx not in hosts:
        raise HttpError(HTTPStatus.BAD_REQUEST, f"crosslink {item['name']} names no vehicle")
    return f"--link={index}:{item['name']}:{tx}:{hosts[tx]}:{rx}:{hosts[rx]}"


class Links:
    """The emulators of the current run."""

    def __init__(self, settings: Settings) -> None:
        """Start idle."""
        self.settings = settings
        self.root = settings.work / "run"
        self.stem = ""
        self.emulators: dict[str, Process] = {}
        self.router: Process | None = None
        self.lock = threading.Lock()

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
        """Start one emulator per spacecraft in ``body``, replacing any earlier run."""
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


def build_server(links: Links) -> Server:
    """Return the HTTP API over ``links``."""
    server = Server("link")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        running = any(p.running for p in links.emulators.values())
        return Reply(json={"service": "link", "ok": True, "running": running})

    @server.route("PUT", "/run")
    def start(request: Request) -> Reply:
        return Reply(json=links.start(request.json()))

    @server.route("GET", "/run")
    def show(_: Request) -> Reply:
        return Reply(json=links.describe())

    @server.route("POST", "/run/stop")
    def stop(_: Request) -> Reply:
        return Reply(json=links.stop())

    @server.route("GET", "/crosslinks/log")
    def crosslink_log(request: Request) -> Reply:
        return lines_reply(links.router, request.query.get("since"))

    @server.route("GET", "/run/(?P<vehicle>[a-z0-9][a-z0-9_-]*)/log")
    def link_log(request: Request) -> Reply:
        return lines_reply(
            links.emulators.get(request.params["vehicle"]), request.query.get("since")
        )

    @server.route("GET", "/run/(?P<vehicle>[a-z0-9][a-z0-9_-]*)/files\\.tar")
    def files(request: Request) -> Reply:
        return Reply(
            body=links.files_tar(request.params["vehicle"]), content_type="application/x-tar"
        )

    return server


def main() -> None:
    """Serve the link API."""
    configure_logging()
    settings = Settings.from_env()
    build_server(Links(settings)).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
