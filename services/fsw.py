"""The flight-computer agent: run cFS cores for spacecraft in this container's slots.

This container owns slots ``index*K … index*K+K-1`` (``ORRERY_FSW_INDEX``,
``ORRERY_FSW_SLOTS``). Starting a slot fetches the spacecraft's firmware from the
firmware service by stamp, unpacks it into a fresh workspace with the startup
table, and runs ``container-start`` there. Each core keeps its own working
directory, which keeps the cores' shared memory apart (docs/architecture.md).
Replacing a workspace removes its unattached shared memory, which the PSP never
does: a reused key-file inode would key a stale segment of another size. A core
that exits on a reset cFE asked for (HS, ES RESTART, an exception) reboots on
the same workspace, as the processor would.

    python -m services.fsw
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import re
import shutil
import socket
import sys
import tarfile
import threading
import urllib.request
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
)

log = logging.getLogger("orrery.fsw")

STAMP = re.compile(r"^[0-9a-f]{64}$")
VEHICLE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
#: The onboard store a slot carries into its next run when asked to keep it.
STORE_FILES = ("img", "manifest.txt", "manifest.part")
#: Environment a core may be given; anything else in a request is refused.
CORE_ENV = re.compile(r"^ORRERY_[A-Z0-9_]+$")
#: How many unpacked firmware builds a container keeps for reuse.
KEEP_FIRMWARE = 8
#: The core's launcher, run in the core's working directory; reset options follow it.
CORE_ARGV = ["bash", "./container-start"]
#: The core's last line before a restart cFE asked for (pc-linux CFE_PSP_Restart).
CFE_RESTART = re.compile(r"CFE_PSP: Exiting cFE with (PROCESSOR|POWERON) Reset status")
#: Restarts a core may ask for between two starts of its slot before it stays down.
SELF_RESTART_LIMIT = 10
#: core-cpu1's ``-R`` value for each reset type a restart request names.
RESET_TYPES = {"processor": "PR", "power_on": "PO"}
#: The reset subtypes core-cpu1 accepts (``-S``, cfe_psp_watchdog_api.h).
RESET_SUBTYPES = range(1, 6)
#: The PSP's shared-memory key files in a core's working directory (cfe_psp_memory.c).
SHM_KEY_FILES = (".cdskeyfile", ".resetkeyfile", ".reservedkeyfile")
SHM_TABLE = Path("/proc/sysvipc/shm")
IPC_RMID = 0


def ftok(path: Path, project: int = ord("R")) -> int:
    """Return glibc's ``ftok`` key for ``path``, as the PSP computes it."""
    st = path.stat()
    return (st.st_ino & 0xFFFF) | ((st.st_dev & 0xFF) << 16) | ((project & 0xFF) << 24)


def unattached_segments(table: Path = SHM_TABLE) -> list[tuple[int, int, int]]:
    """Return ``(key, shmid, uid)`` for every System V segment no process has attached."""
    if not table.is_file():
        return []
    rows = table.read_text().splitlines()
    header = rows[0].split()
    at = {name: header.index(name) for name in ("key", "shmid", "nattch", "uid")}
    out = []
    for row in rows[1:]:
        cols = row.split()
        if int(cols[at["nattch"]]) == 0:
            key = int(cols[at["key"]]) & 0xFFFFFFFF
            out.append((key, int(cols[at["shmid"]]), int(cols[at["uid"]])))
    return out


def remove_segment(shmid: int) -> None:
    """Remove one System V segment."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.shmctl(shmid, IPC_RMID, None) != 0:
        log.warning("shmctl(%d, IPC_RMID): %s", shmid, os.strerror(ctypes.get_errno()))


def release_shared_memory(cpu: Path, table: Path = SHM_TABLE) -> int:
    """Remove the unattached segments keyed by ``cpu``'s key files; return how many."""
    keys = {ftok(cpu / name) for name in SHM_KEY_FILES if (cpu / name).exists()}
    gone = [shmid for key, shmid, _ in unattached_segments(table) if key in keys]
    for shmid in gone:
        remove_segment(shmid)
    return len(gone)


def release_own_segments(table: Path = SHM_TABLE) -> int:
    """Remove every unattached segment this user owns; for a start with no core running."""
    gone = [shmid for _, shmid, uid in unattached_segments(table) if uid == os.getuid()]
    for shmid in gone:
        remove_segment(shmid)
    return len(gone)


@dataclass(frozen=True)
class Settings:
    """This container's place among the flight computers and where it keeps files."""

    index: int
    slots: int
    firmware_url: str
    work: Path
    host: str
    port: int

    @classmethod
    def from_env(cls) -> Settings:
        """Read the settings; the index falls back to the ordinal in a ``fsw-<n>`` hostname."""
        raw = os.environ.get("ORRERY_FSW_INDEX", "").strip()
        if not raw:
            match = re.search(r"-(\d+)$", socket.gethostname())
            raw = match.group(1) if match else "0"
        return cls(
            index=int(raw),
            slots=env_int("ORRERY_FSW_SLOTS", 1),
            firmware_url=os.environ.get("ORRERY_FIRMWARE_URL", "http://firmware:8480").rstrip("/"),
            work=Path(os.environ.get("ORRERY_FSW_WORK", "/var/lib/orrery/fsw")),
            host=os.environ.get("HOST", "0.0.0.0"),
            port=env_int("PORT", 8490),
        )

    @property
    def owned(self) -> range:
        """The slot numbers this container hosts."""
        return range(self.index * self.slots, (self.index + 1) * self.slots)


class Slot:
    """One spacecraft's place on this flight computer."""

    def __init__(self, number: int, root: Path) -> None:
        """A slot keeps its workspace under ``root``."""
        self.number = number
        self.root = root
        self.vehicle: str | None = None
        self.stamp: str | None = None
        self.process: Process | None = None
        #: A mission pack's radio bridge, beside its core.
        self.radio: Process | None = None
        self.boots = 0
        self.self_restarts = 0
        self.restarting = False
        self.lock = threading.Lock()

    @property
    def cpu(self) -> Path:
        """The core's working directory."""
        return self.root / "exe" / "cpu1"

    def describe(self) -> dict[str, Any]:
        """Return the slot's state for an API response."""
        running = self.process is not None and self.process.running
        if self.restarting:
            state = "restarting"
        else:
            state = "running" if running else ("exited" if self.process else "idle")
        apps = sorted(p.stem for p in (self.cpu / "cf").glob("*.so")) if self.vehicle else []
        return {
            "slot": self.number,
            "vehicle": self.vehicle,
            "stamp": self.stamp,
            "state": state,
            "boots": self.boots,
            "process": self.process.describe() if self.process else None,
            "apps": apps,
        }


def _radio_argv(raw: object, env: dict[str, str], slot: int) -> list[str] | None:
    """The radio bridge a pack's ``radio`` asks for: its UDP bases offset by the slot."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not all(isinstance(raw.get(k), int) for k in ("tlm", "cmd")):
        raise HttpError(HTTPStatus.BAD_REQUEST, "radio needs integer tlm and cmd ports")
    downlink, uplink = env.get("ORRERY_TLM_PORT"), env.get("ORRERY_CMD_PORT")
    if not (downlink and uplink and downlink.isdigit() and uplink.isdigit()):
        raise HttpError(HTTPStatus.BAD_REQUEST, "a radio needs ORRERY_TLM_PORT and ORRERY_CMD_PORT")
    argv = [sys.executable, "-m", "services.pack_radio", "--downlink", downlink, "--uplink", uplink]
    argv += ["--tlm", str(raw["tlm"] + slot), "--cmd", str(raw["cmd"] + slot)]
    enable = raw.get("enable")
    if enable is not None:
        if not (
            isinstance(enable, list)
            and len(enable) == 2
            and all(isinstance(v, int) for v in enable)
        ):
            raise HttpError(HTTPStatus.BAD_REQUEST, "radio enable is [mid, code]")
        argv += ["--enable", f"{enable[0]}:{enable[1]}"]
    return argv


class Firmware:
    """Firmware builds fetched from the firmware service, unpacked once per stamp."""

    def __init__(self, url: str, root: Path) -> None:
        """Fetch from ``url`` into ``root``."""
        self.url = url
        self.root = root
        self.lock = threading.Lock()
        root.mkdir(parents=True, exist_ok=True)

    def unpacked(self, stamp: str) -> Path:
        """Return the unpacked build for ``stamp``, fetching it if this container lacks it."""
        target = self.root / stamp
        with self.lock:
            if (target / "exe" / "cpu1" / "core-cpu1").is_file():
                target.touch()
                return target
            partial = self.root / f".{stamp}"
            shutil.rmtree(partial, ignore_errors=True)
            partial.mkdir()
            archive = partial / "firmware.tar.gz"
            try:
                with urllib.request.urlopen(f"{self.url}/firmware/{stamp}.tar.gz", timeout=60) as r:
                    with archive.open("wb") as sink:
                        shutil.copyfileobj(r, sink)
            except OSError as exc:
                shutil.rmtree(partial, ignore_errors=True)
                raise HttpError(
                    HTTPStatus.BAD_GATEWAY, f"cannot fetch firmware {stamp[:12]}: {exc}"
                ) from exc
            with tarfile.open(archive) as tar:
                tar.extractall(partial, filter="data")
            archive.unlink()
            shutil.rmtree(target, ignore_errors=True)
            partial.rename(target)
            self._prune()
            return target

    def _prune(self) -> None:
        builds = sorted(
            (p for p in self.root.iterdir() if p.is_dir() and STAMP.match(p.name)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in builds[KEEP_FIRMWARE:]:
            shutil.rmtree(old, ignore_errors=True)


class FlightComputer:
    """The slots this container owns and the cores running in them."""

    def __init__(self, settings: Settings) -> None:
        """Prepare one slot per owned number; nothing runs until asked."""
        self.settings = settings
        self.firmware = Firmware(settings.firmware_url, settings.work / "firmware")
        self.slots = {n: Slot(n, settings.work / "slots" / str(n)) for n in settings.owned}

    def slot(self, raw: str) -> Slot:
        """Return a slot this container owns, refusing any other with 404."""
        found = self.slots.get(int(raw))
        if found is None:
            owned = self.settings.owned
            raise HttpError(
                HTTPStatus.NOT_FOUND,
                f"slot {raw} is not here (this computer has {owned.start}-{owned.stop - 1})",
            )
        return found

    def start(self, slot: Slot, body: dict[str, Any]) -> dict[str, Any]:
        """Start a spacecraft's core in ``slot`` on a fresh workspace."""
        vehicle = require(body, "vehicle", str)
        stamp = require(body, "stamp", str)
        # None boots the image's own table: a mission pack's flight image carries one.
        table = body.get("startup_table")
        if table is not None and not isinstance(table, str):
            raise HttpError(HTTPStatus.BAD_REQUEST, "startup_table must be text or null")
        env = body.get("env", {})
        if not VEHICLE.match(vehicle):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"'{vehicle}' is not a spacecraft name")
        if not STAMP.match(stamp):
            raise HttpError(HTTPStatus.BAD_REQUEST, "stamp must be 64 hex characters")
        if not isinstance(env, dict) or not all(
            isinstance(k, str) and CORE_ENV.match(k) and isinstance(v, str) for k, v in env.items()
        ):
            raise HttpError(HTTPStatus.BAD_REQUEST, "env must map ORRERY_* names to strings")
        radio = _radio_argv(body.get("radio"), env, slot.number)
        build = self.firmware.unpacked(stamp)
        with slot.lock:
            self._stop(slot)
            self._stop_radio(slot)
            kept = self._keep_store(slot) if body.get("keep_store") else None
            release_shared_memory(slot.cpu)
            shutil.rmtree(slot.root, ignore_errors=True)
            slot.root.mkdir(parents=True)
            shutil.copytree(build / "exe", slot.root / "exe", symlinks=True)
            release_shared_memory(slot.cpu)
            if kept is not None:
                for name in STORE_FILES:
                    if (kept / name).exists():
                        (kept / name).rename(slot.cpu / "cf" / name)
                shutil.rmtree(kept, ignore_errors=True)
            if table is not None:
                scenario_table = slot.cpu / "cf" / f"cfe_es_startup.{vehicle}.scr"
                scenario_table.write_text(table, encoding="utf-8")
            slot.vehicle, slot.stamp = vehicle, stamp
            slot.process = Process(
                vehicle,
                CORE_ARGV,
                cwd=slot.cpu,
                env={
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "HOME": str(slot.root),
                    # A pack's core offsets its port bases by its processor id less one.
                    "ORRERY_PROCESSOR_ID": str(slot.number + 1),
                    **env,
                    "ORRERY_VEHICLE": vehicle,
                },
                log_path=slot.root / "core.log",
            )
            slot.process.on_exit = lambda process, code: self._exited(slot, process, code)
            slot.process.start()
            if radio is not None:
                slot.radio = Process(
                    f"radio-{vehicle}",
                    radio,
                    cwd=Path.cwd(),
                    env=dict(os.environ),
                    log_path=slot.root / "radio.log",
                )
                slot.radio.start()
            slot.boots = 1
            slot.self_restarts = 0
            log.info("slot %d: %s on %s", slot.number, vehicle, stamp[:12])
            return slot.describe()

    def restart(self, slot: Slot, reset: str = "processor", subtype: int = 5) -> dict[str, Any]:
        """Reset the slot's core on the same workspace; its files stay.

        A ``processor`` reset keeps the critical data store and a ``power_on`` reset clears
        it; ``subtype`` is cFE's reset subtype, which the core reports at boot.
        """
        if reset not in RESET_TYPES:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"reset must be one of {sorted(RESET_TYPES)}")
        if subtype not in RESET_SUBTYPES:
            raise HttpError(HTTPStatus.BAD_REQUEST, "subtype must be 1 to 5")
        with slot.lock:
            old = slot.process
            if old is None or slot.vehicle is None:
                raise HttpError(HTTPStatus.CONFLICT, f"slot {slot.number} flies nothing")
            slot.restarting = True
            try:
                self._stop(slot)
                if reset == "power_on":
                    release_shared_memory(slot.cpu)
                self._relaunch(slot, old, ["-R", RESET_TYPES[reset], "-S", str(subtype)])
            finally:
                slot.restarting = False
            log.info("slot %d: %s %s reset (boot %d)", slot.number, slot.vehicle, reset, slot.boots)
            return slot.describe()

    def _relaunch(self, slot: Slot, old: Process, options: list[str]) -> None:
        """Relaunch the core where ``old`` ran, its log numbering carried on."""
        slot.process = Process(
            old.name,
            CORE_ARGV + options,
            cwd=old.cwd,
            env=old.env,
            log_path=old.log_path,
            first_line=old.next_line,
        )
        slot.process.carry(old)
        slot.process.on_exit = lambda process, code: self._exited(slot, process, code)
        slot.process.start()
        slot.boots += 1

    def _exited(self, slot: Slot, process: Process, code: int) -> None:
        """On the log thread: reboot a core that exited on a reset cFE asked for."""
        if process.stopping or slot.process is not process:
            return
        recent, _ = process.lines(process.next_line - 20)
        if not any(CFE_RESTART.search(line) for line in recent):
            return
        if slot.self_restarts >= SELF_RESTART_LIMIT:
            log.warning(
                "slot %d: %d resets since start; the core stays down",
                slot.number,
                slot.self_restarts,
            )
            return
        slot.restarting = True
        threading.Thread(target=self._reboot, args=(slot, process), daemon=True).start()

    def _reboot(self, slot: Slot, old: Process) -> None:
        with slot.lock:
            try:
                if slot.process is not old or old.stopping:
                    return
                old.wait(10)
                slot.self_restarts += 1
                self._relaunch(slot, old, [])
                log.info(
                    "slot %d: %s rebooted itself (boot %d)", slot.number, slot.vehicle, slot.boots
                )
            finally:
                slot.restarting = False

    def sha256(self, slot: Slot, path: str) -> dict[str, Any]:
        """Return the sha256 of a file in the slot's ``/cf`` file system."""
        cf = (slot.cpu / "cf").resolve()
        if not path.startswith("/cf/"):
            raise HttpError(HTTPStatus.BAD_REQUEST, "path must start with /cf/")
        target = (cf / path.removeprefix("/cf/")).resolve()
        if not target.is_relative_to(cf) or not target.is_file():
            raise HttpError(HTTPStatus.NOT_FOUND, f"no file {path} in slot {slot.number}")
        digest = hashlib.sha256()
        with target.open("rb") as handle:
            while block := handle.read(1 << 16):
                digest.update(block)
        return {"path": path, "sha256": digest.hexdigest()}

    def _keep_store(self, slot: Slot) -> Path | None:
        if not (slot.cpu / "cf").is_dir():
            return None
        holding = self.settings.work / "slots" / f".keep-{slot.number}"
        shutil.rmtree(holding, ignore_errors=True)
        holding.mkdir(parents=True)
        for name in STORE_FILES:
            if (slot.cpu / "cf" / name).exists():
                (slot.cpu / "cf" / name).rename(holding / name)
        return holding

    @staticmethod
    def _stop(slot: Slot) -> None:
        if slot.process is not None and slot.process.running:
            slot.process.stop(grace=10)

    @staticmethod
    def _stop_radio(slot: Slot) -> None:
        """Stop a pack's radio; a core reset leaves it up, as a reset leaves a radio powered."""
        if slot.radio is not None and slot.radio.running:
            slot.radio.stop(grace=5)
        slot.radio = None

    def stop(self, slot: Slot) -> dict[str, Any]:
        """Stop the slot's core and leave its workspace for inspection."""
        with slot.lock:
            self._stop(slot)
            self._stop_radio(slot)
            return slot.describe()


def build_server(computer: FlightComputer) -> Server:
    """Return the HTTP API over ``computer``."""
    server = Server("fsw")

    @server.route("GET", "/health")
    def health(_: Request) -> Reply:
        owned = computer.settings.owned
        return Reply(
            json={
                "service": "fsw",
                "ok": True,
                "index": computer.settings.index,
                "slots": [owned.start, owned.stop - 1],
            }
        )

    @server.route("GET", "/slots")
    def listing(_: Request) -> Reply:
        return Reply(json={"slots": [s.describe() for s in computer.slots.values()]})

    @server.route("GET", "/slots/(?P<n>\\d+)")
    def show(request: Request) -> Reply:
        return Reply(json=computer.slot(request.params["n"]).describe())

    @server.route("PUT", "/slots/(?P<n>\\d+)")
    def start(request: Request) -> Reply:
        return Reply(json=computer.start(computer.slot(request.params["n"]), request.json()))

    @server.route("DELETE", "/slots/(?P<n>\\d+)")
    def stop(request: Request) -> Reply:
        return Reply(json=computer.stop(computer.slot(request.params["n"])))

    @server.route("POST", "/slots/(?P<n>\\d+)/restart")
    def restart(request: Request) -> Reply:
        body = request.json()
        reset = body.get("reset", "processor")
        subtype = body.get("subtype", 5)
        if not isinstance(reset, str) or not isinstance(subtype, int):
            raise HttpError(HTTPStatus.BAD_REQUEST, "reset is a name and subtype a number")
        return Reply(json=computer.restart(computer.slot(request.params["n"]), reset, subtype))

    @server.route("GET", "/slots/(?P<n>\\d+)/sha256")
    def sha256(request: Request) -> Reply:
        path = request.query.get("path") or ""
        return Reply(json=computer.sha256(computer.slot(request.params["n"]), path))

    @server.route("GET", "/slots/(?P<n>\\d+)/log")
    def core_log(request: Request) -> Reply:
        return lines_reply(computer.slot(request.params["n"]).process, request.query.get("since"))

    return server


def main() -> None:
    """Serve the flight-computer API."""
    configure_logging()
    settings = Settings.from_env()
    computer = FlightComputer(settings)
    if gone := release_own_segments():
        log.info("removed %d shared-memory segments left by earlier cores", gone)
    build_server(computer).serve(settings.host, settings.port)


if __name__ == "__main__":
    main()
