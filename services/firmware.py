"""The firmware service: build a spacecraft's flight software on request and serve it by stamp.

A request carries the spacecraft name and its generated inputs (app-list fragment,
store header and table defaults header). A build is named by those inputs, not by the
spacecraft, so spacecraft with the same inputs share one build. The stamp is
``scripts/firmware.sh``'s provenance hash over the tracked ``cfs_mission/`` sources, those
inputs under the build's name and the compiler, so a request whose stamp is in the store
builds nothing. Up to ``ORRERY_FIRMWARE_WORKERS`` builds run at once, each in the requesting
spacecraft's tree against its own copy of the mission sources; the store keeps a clean
install of each (``exe/``) plus a tarball the flight slots fetch.

    python -m services.firmware          (environment: see Settings)
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tarfile
import threading
import time
import uuid
from dataclasses import dataclass, field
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
    require,
)

log = logging.getLogger("orrery.firmware")

DEFS = "cfs_mission/mission/orrery_defs"
STORE_HEADER = f"{DEFS}/inc/orrery_store.h"
TABLES_HEADER = f"{DEFS}/inc/orrery_tables.h"
GIT = ("git", "-c", "safe.directory=*")
VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
STAMP = re.compile(r"^[0-9a-f]{64}$")
_PIN = re.compile(r'^\s*commit\s*=\s*"([^"]*)"', re.MULTILINE)
_CHECKOUT = re.compile(r'^\s*checkout\s*=\s*"([^"]*)"', re.MULTILINE)
#: What a checkout's .gitignore keeps out of cfs_mission/, for trees without .git.
UNTRACKED_DIRS = {"cfs_mission/cFS"}
BUILD_DIR = re.compile(r"^build(-.*)?$")
UNTRACKED_FILES = (
    re.compile(r"^cfs_mission/mission/last_build\.log$"),
    re.compile(r"^cfs_mission/mission/orrery_defs/inc/orrery_store\.h$"),
    re.compile(r"^cfs_mission/mission/orrery_defs/inc/orrery_tables\.h$"),
    re.compile(r"^cfs_mission/mission/orrery_defs/mission_applist.*\.cmake$"),
)
_APPLIST = re.compile(r"^set\(ORRERY_SCENARIO_APPLIST (.*)\)$", re.MULTILINE)


class FirmwareError(RuntimeError):
    """The source cannot be hashed or built: no file list, or an unreadable cFS pin."""


def fragment_name(vehicle: str) -> str:
    """Return the app-list fragment file name a vehicle's build reads."""
    return f"mission_applist_{vehicle}.cmake"


def build_name(applist: str, store_header: str, tables_header: str) -> str:
    """Name a build by what it compiles, so spacecraft with the same inputs share it."""
    digest = hashlib.sha256("\0".join((applist, store_header, tables_header)).encode("utf-8"))
    return f"fw-{digest.hexdigest()[:16]}"


def generated_inputs(
    vehicle: str, applist: str, store_header: str, tables_header: str
) -> dict[str, str]:
    """Return the generated stamp inputs, keyed by the path ``firmware.sh`` hashes them under."""
    fragment = fragment_name(vehicle)
    return {
        f"{DEFS}/{fragment}": applist,
        STORE_HEADER: store_header,
        TABLES_HEADER: tables_header,
        f"cfs_mission/mission/build-{vehicle}/orrery_applist_choice": f"{fragment}\n",
    }


def applist_apps(applist: str) -> list[str]:
    """Return the app names a fragment lists."""
    match = _APPLIST.search(applist)
    return match.group(1).split() if match else []


class Source:
    """The flight-software source tree and the provenance stamp over it."""

    def __init__(self, root: Path) -> None:
        """Hash and build the tree at ``root`` (a checkout, or an image's copy of one)."""
        self.root = root
        self._digests: dict[str, tuple[int, int, str]] = {}

    def cfs_pin(self) -> str:
        """Return the pinned cFS commit from ``cfs.lock``."""
        lock = (self.root / "cfs_mission" / "cfs.lock").read_text(encoding="utf-8")
        match = _PIN.search(lock)
        if match is None or len(match.group(1)) != 40:
            raise FirmwareError("cfs_mission/cfs.lock has no 40-character commit")
        return match.group(1)

    def core_commit(self) -> str | None:
        """Return the commit of the cFS core on disk, or None when it is not there."""
        lock = (self.root / "cfs_mission" / "cfs.lock").read_text(encoding="utf-8")
        match = _CHECKOUT.search(lock)
        checkout = self.root / (match.group(1) if match else "cfs_mission/cFS")
        if not checkout.is_dir():
            return None
        proc = subprocess.run(
            [*GIT, "-C", str(checkout), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    def tracked(self) -> list[str]:
        """Return the ``cfs_mission/`` files the stamp covers.

        A checkout answers with ``git ls-files``; an image, which has no ``.git``,
        walks the tree and skips what ``.gitignore`` keeps out of a checkout.
        """
        if (self.root / ".git").exists():
            proc = subprocess.run(
                [*GIT, "-C", str(self.root), "ls-files", "-z", "--", "cfs_mission"],
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                raise FirmwareError(f"git ls-files failed: {proc.stderr.decode().strip()}")
            names = [n.decode() for n in proc.stdout.split(b"\0") if n]
        else:
            names = sorted(self._walk())
        return [n for n in names if not n.endswith(".md") and n != "cfs_mission/cfs.lock"]

    def _walk(self) -> list[str]:
        found = []
        for dirpath, dirnames, filenames in os.walk(self.root / "cfs_mission"):
            rel_dir = Path(dirpath).relative_to(self.root).as_posix()
            dirnames[:] = [d for d in dirnames if f"{rel_dir}/{d}" not in UNTRACKED_DIRS]
            if rel_dir == "cfs_mission/mission":
                dirnames[:] = [d for d in dirnames if not BUILD_DIR.match(d)]
            found.extend(
                f"{rel_dir}/{name}"
                for name in filenames
                if not any(p.match(f"{rel_dir}/{name}") for p in UNTRACKED_FILES)
            )
        return found

    def _digest(self, rel: str) -> str:
        path = self.root / rel
        try:
            stat = path.stat()
        except FileNotFoundError as exc:
            raise FirmwareError(f"tracked file {rel} is missing from the source") from exc
        cached = self._digests.get(rel)
        if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self._digests[rel] = (stat.st_mtime_ns, stat.st_size, digest)
        return digest

    def stamp(self, generated: dict[str, str]) -> str:
        """Return the provenance hash with ``generated`` (path -> text) standing in for files."""
        digests = {rel: self._digest(rel) for rel in self.tracked()}
        for rel, text in generated.items():
            digests[rel] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        lines = [f"{digests[rel]}  {rel}" for rel in sorted(digests)]
        payload = (
            "\n".join(lines) + "\n" + f"cfs-pin {self.cfs_pin()}\n" + f"toolchain {toolchain()}\n"
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@functools.cache
def toolchain() -> str:
    """Return the compiler's target triple and version, as ``firmware.sh`` hashes them."""
    if shutil.which("gcc") is None:
        return "none"
    machine, version = (
        subprocess.run(["gcc", flag], capture_output=True, text=True, check=True).stdout.strip()
        for flag in ("-dumpmachine", "-dumpfullversion")
    )
    return f"{machine} {version}"


class Store:
    """Finished builds by stamp: ``<stamp>/`` holds ``exe/`` and ``firmware.json``."""

    def __init__(self, root: Path, keep: int) -> None:
        """Keep at most ``keep`` builds under ``root``."""
        self.root = root
        self.keep = keep
        root.mkdir(parents=True, exist_ok=True)

    def entry(self, stamp: str) -> dict[str, Any] | None:
        """Return a stored build's facts, or None when the store has no such build."""
        facts = self.root / stamp / "firmware.json"
        if not STAMP.match(stamp) or not facts.is_file() or not self.tarball(stamp).is_file():
            return None
        return json.loads(facts.read_text(encoding="utf-8"))

    def tarball(self, stamp: str) -> Path:
        """Return where the stored build's archive lives."""
        return self.root / f"{stamp}.tar.gz"

    def entries(self) -> list[dict[str, Any]]:
        """Return every stored build, newest first."""
        found = [e for d in self.root.iterdir() if d.is_dir() and (e := self.entry(d.name))]
        return sorted(found, key=lambda e: e.get("built", 0), reverse=True)

    def latest(self, vehicle: str) -> dict[str, Any] | None:
        """Return the newest stored build for ``vehicle``."""
        return next((e for e in self.entries() if e.get("vehicle") == vehicle), None)

    def publish(self, staged: Path, facts: dict[str, Any]) -> None:
        """Move an installed tree into the store under its stamp, with its archive."""
        stamp = facts["stamp"]
        (staged / "firmware.json").write_text(json.dumps(facts, indent=2), encoding="utf-8")
        archive = self.root / f".{stamp}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(staged / "exe", arcname="exe")
            tar.add(staged / "firmware.json", arcname="firmware.json")
        final = self.root / stamp
        shutil.rmtree(final, ignore_errors=True)
        staged.rename(final)
        archive.rename(self.tarball(stamp))
        self.prune()

    def prune(self) -> None:
        """Delete all but the newest ``keep`` builds."""
        for old in self.entries()[self.keep :]:
            shutil.rmtree(self.root / old["stamp"], ignore_errors=True)
            self.tarball(old["stamp"]).unlink(missing_ok=True)


@dataclass
class Job:
    """One build request and its progress."""

    id: str
    vehicle: str
    build: str
    stamp: str
    applist: str
    store_header: str
    tables_header: str
    state: str = "queued"  # queued, building, ready, failed
    error: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None
    steps: list[Process] = field(default_factory=list)

    def describe(self) -> dict[str, Any]:
        """Return the job's state for an API response."""
        return {
            "id": self.id,
            "vehicle": self.vehicle,
            "build": self.build,
            "stamp": self.stamp,
            "state": self.state,
            "error": self.error,
            "created": self.created,
            "finished": self.finished,
            "apps": applist_apps(self.applist),
        }


@dataclass(frozen=True)
class Settings:
    """Where the source, build trees and store live."""

    source: Path
    work: Path
    keep: int
    host: str
    port: int
    workers: int = 2

    @classmethod
    def from_env(cls) -> Settings:
        """Read the ``ORRERY_SOURCE`` and ``ORRERY_FIRMWARE_*`` settings and ``PORT``."""
        return cls(
            source=Path(os.environ.get("ORRERY_SOURCE", "/opt/orrery")),
            work=Path(os.environ.get("ORRERY_FIRMWARE_WORK", "/var/lib/orrery/firmware")),
            keep=env_int("ORRERY_FIRMWARE_KEEP", 32),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8480),
            workers=max(1, env_int("ORRERY_FIRMWARE_WORKERS", 2)),
        )


class Builder:
    """Runs builds on a pool of workers and publishes each to the store.

    Builds in one spacecraft's tree run one at a time; the edslink database they share is
    prepared by one build at a time.
    """

    def __init__(self, settings: Settings) -> None:
        """Build from ``settings.source`` into trees and a store under ``settings.work``."""
        self.settings = settings
        self.source = Source(settings.source)
        self.store = Store(settings.work / "store", settings.keep)
        self.jobs: dict[str, Job] = {}
        self._queue: queue.Queue[Job] = queue.Queue()
        self._lock = threading.Lock()
        self._prep = threading.Lock()
        self._trees: dict[str, threading.Lock] = {}
        self._workers = [
            threading.Thread(target=self._run, name=f"builder-{n}", daemon=True)
            for n in range(settings.workers)
        ]

    def start(self) -> None:
        """Start the build workers."""
        for worker in self._workers:
            worker.start()

    # ---- requests ----------------------------------------------------------------

    def describe_inputs(
        self, vehicle: str, applist: str, store_header: str, tables_header: str
    ) -> dict[str, Any]:
        """Return the stamp a request has and whether the store already holds it."""
        stamp = self.stamp(applist, store_header, tables_header)
        last = self.store.latest(vehicle)
        return {
            "vehicle": vehicle,
            "stamp": stamp,
            "stored": self.store.entry(stamp) is not None,
            "apps": applist_apps(applist),
            "last": None if last is None else {"stamp": last["stamp"], "apps": last["apps"]},
        }

    def request(self, vehicle: str, applist: str, store_header: str, tables_header: str) -> Job:
        """Return the job for these inputs: a finished one when stored, else a queued build.

        A request whose stamp is already queued or building joins that job.
        """
        build = build_name(applist, store_header, tables_header)
        stamp = self.stamp(applist, store_header, tables_header)
        with self._lock:
            for job in self.jobs.values():
                if job.stamp == stamp and job.state in ("queued", "building"):
                    return job
            job = Job(
                uuid.uuid4().hex[:12], vehicle, build, stamp, applist, store_header, tables_header
            )
            self.jobs[job.id] = job
            if self.store.entry(stamp) is not None:
                job.state, job.finished = "ready", time.time()
                return job
        self._queue.put(job)
        return job

    def stamp(self, applist: str, store_header: str, tables_header: str) -> str:
        """Return the stamp of the build these inputs name."""
        build = build_name(applist, store_header, tables_header)
        return self.source.stamp(generated_inputs(build, applist, store_header, tables_header))

    # ---- the workers ---------------------------------------------------------------

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            job.state = "building"
            try:
                self._build(job)
                job.state = "ready"
            except Exception as exc:
                log.exception("build %s (%s) failed", job.id, job.vehicle)
                job.state, job.error = "failed", str(exc)
            finally:
                job.finished = time.time()

    def _step(self, job: Job, mission: Path, verb: str, env: dict[str, str]) -> None:
        proc = Process(
            f"build.sh {verb}",
            ["bash", str(mission / "build.sh"), verb],
            cwd=mission,
            env=env,
            log_path=self.settings.work / "logs" / f"{job.id}.log",
        )
        job.steps.append(proc)
        proc.start()
        code = proc.wait()
        if code != 0:
            raise FirmwareError(f"build.sh {verb} exited {code}")

    def _build(self, job: Job) -> None:
        """Build ``job`` in its spacecraft's tree, install it cleanly and publish it."""
        with self._lock:
            tree_lock = self._trees.setdefault(job.vehicle, threading.Lock())
        with tree_lock:
            self._build_in_tree(job)

    def _build_in_tree(self, job: Job) -> None:
        tree = self.settings.work / "builds" / job.vehicle
        staged = self.settings.work / "store" / f".staging-{job.id}"
        generated = generated_inputs(job.build, job.applist, job.store_header, job.tables_header)
        copy = self._copy_source(job.vehicle, generated)
        mission = copy / "cfs_mission"
        env = {
            **os.environ,
            "HOME": os.environ.get("HOME", "/tmp"),
            "ORRERY_VEHICLE": job.build,
            "CFS_DIR": str(self.settings.source / "cfs_mission" / "cFS"),
            "BUILD_DIR": str(tree),
            "EDSLINK_BUILD_DIR": str(self.settings.work / "edslink"),
            "ORRERY_NO_STAMP": "1",
        }
        pin, core = self.source.cfs_pin(), self.source.core_commit()
        if core != pin:
            raise FirmwareError(f"the cFS core is {core or 'missing'}, not the pin {pin[:12]}")
        built = Source(copy).stamp(generated)
        if built != job.stamp:
            raise FirmwareError(f"the source changed under the request ({built[:12]})")
        try:
            with self._prep:
                self._step(job, mission, "prep", env)
            self._step(job, mission, "build", env)
            shutil.rmtree(staged, ignore_errors=True)
            staged.mkdir(parents=True)
            self._step(job, mission, "install", {**env, "INSTALL_DEST": str(staged)})
            (staged / "exe" / "orrery_firmware.sha").write_text(job.stamp + "\n", encoding="utf-8")
            self.store.publish(
                staged,
                {
                    "stamp": job.stamp,
                    "vehicle": job.vehicle,
                    "build": job.build,
                    "apps": applist_apps(job.applist),
                    "built": time.time(),
                    "cfs_pin": self.source.cfs_pin(),
                },
            )
        finally:
            shutil.rmtree(staged, ignore_errors=True)

    def _copy_source(self, tree: str, generated: dict[str, str]) -> Path:
        """Bring ``tree``'s copy of the mission sources up to date and land ``generated`` in it.

        The copy keeps its path and unchanged files keep their times, so the tree rebuilds
        only what changed. The cFS core and edslink are linked, not copied.
        """
        copy = self.settings.work / "sources" / tree
        wanted = {*self.source.tracked(), "cfs_mission/cfs.lock"}
        for rel in sorted(wanted):
            src, dest = self.settings.source / rel, copy / rel
            have = dest.stat() if dest.is_file() else None
            want = src.stat()
            if have is None or (have.st_size, have.st_mtime_ns) != (want.st_size, want.st_mtime_ns):
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        keep = wanted | set(generated) | {"cfs_mission/cFS"}
        # os.walk does not follow the cFS link, so nothing under the shared core is touched.
        for dirpath, dirnames, filenames in os.walk(copy / "cfs_mission", topdown=False):
            here = Path(dirpath)
            for name in [*filenames, *(d for d in dirnames if (here / d).is_symlink())]:
                if (here / name).relative_to(copy).as_posix() not in keep:
                    (here / name).unlink()
            if here != copy / "cfs_mission" and not any(here.iterdir()):
                here.rmdir()
        for rel, target in (("cfs_mission/cFS", "cfs_mission/cFS"), ("edslink", "edslink")):
            link = copy / rel
            if not link.is_symlink():
                link.unlink(missing_ok=True)
                link.symlink_to(self.settings.source / target)
        for rel, text in generated.items():
            path = copy / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")
        return copy

    def job(self, job_id: str) -> Job:
        """Return a job by id, refusing an unknown one with 404."""
        job = self.jobs.get(job_id)
        if job is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"no build {job_id}")
        return job


def _inputs(request: Request) -> tuple[str, str, str, str]:
    body = request.json()
    vehicle = require(body, "vehicle", str)
    if not VEHICLE.match(vehicle):
        raise HttpError(HTTPStatus.BAD_REQUEST, f"'{vehicle}' is not a spacecraft name")
    return (
        vehicle,
        require(body, "applist", str),
        require(body, "store_header", str),
        require(body, "tables_header", str),
    )


def build_server(builder: Builder) -> Server:
    """Return the HTTP API over ``builder``."""
    server = Server("firmware")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        pin = builder.source.cfs_pin()
        core = builder.source.core_commit()
        return Reply(
            json={
                "service": "firmware",
                "ok": core == pin,
                "cfs_pin": pin,
                "cfs_core": core,
                "stored": len(builder.store.entries()),
                "building": [j.describe() for j in builder.jobs.values() if j.state == "building"],
            }
        )

    @server.route("POST", "/stamps")
    def stamps(request: Request) -> Reply:
        return Reply(json=builder.describe_inputs(*_inputs(request)))

    @server.route("POST", "/builds")
    def create(request: Request) -> Reply:
        job = builder.request(*_inputs(request))
        status = HTTPStatus.OK if job.state == "ready" else HTTPStatus.ACCEPTED
        return Reply(status, job.describe())

    @server.route("GET", "/builds/(?P<id>[0-9a-f]+)")
    def show(request: Request) -> Reply:
        return Reply(json=builder.job(request.params["id"]).describe())

    @server.route("GET", "/builds/(?P<id>[0-9a-f]+)/log")
    def build_log(request: Request) -> Reply:
        job = builder.job(request.params["id"])
        lines: list[str] = []
        for proc in job.steps:
            lines.extend(proc.lines()[0])
        start = int(request.query.get("since", "0") or 0)
        return Reply(json={"lines": lines[start:], "next": len(lines)})

    @server.route("GET", "/firmware")
    def listing(_: Request) -> Reply:
        return Reply(json={"builds": builder.store.entries()})

    @server.route("GET", "/firmware/(?P<stamp>[0-9a-f]{64})")
    def entry(request: Request) -> Reply:
        found = builder.store.entry(request.params["stamp"])
        if found is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "no such build in the store")
        return Reply(json=found)

    @server.route("GET", "/firmware/(?P<stamp>[0-9a-f]{64})\\.tar\\.gz")
    def archive(request: Request) -> Reply:
        stamp = request.params["stamp"]
        if builder.store.entry(stamp) is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "no such build in the store")
        return Reply(file=builder.store.tarball(stamp), content_type="application/gzip")

    return server


def main() -> None:
    """Serve the firmware API."""
    configure_logging()
    settings = Settings.from_env()
    builder = Builder(settings)
    pin, core = builder.source.cfs_pin(), builder.source.core_commit()
    if core != pin:
        log.warning("the cFS core at the source is %s, not the pin %s", core, pin)
    builder.start()
    build_server(builder).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
