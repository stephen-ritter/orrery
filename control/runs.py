"""Run scenarios: snapshot the text, hand it to a backend, record what happened.

A run flies an immutable snapshot (``runs/<id>/<stem>.toml``), so editing the scenario
during a flight changes nothing in the air. Runs fly side by side, each in its own block
of flight slots (``control/slots.py``) with its own world, links and renderer.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal, Protocol

from auth.api import by_actor, current_actor
from control.config import Settings
from control.crew import CrewError
from control.crew import check as check_crew
from control.drafts import DRAFT_ID, draft_id, prune, read_draft, write_draft
from control.events import Channel
from control.frames import dump_frames
from control.predictions import delete as delete_kept
from control.predictions import issue, next_id, read_entries
from control.slots import (
    Block,
    NoSlots,
    Reservation,
    SlotBook,
    UnknownReservation,
    slot_table,
    vehicle_ports,
)
from sim.faults import Catalogue, catalogue, check_command
from sim.grading import grade_summary
from sim.pack_modules import PackModules
from sim.pack_section import load as load_packs
from sim.payload import load as load_payloads
from sim.pdu import load as load_pdus
from sim.run_control import EVENTS_FILE
from sim.scenario_events import load_config

log = logging.getLogger(__name__)

Status = Literal[
    "preparing",
    "building",
    "booting",
    "flying",
    "collecting",
    "finishing",
    "succeeded",
    "failed",
    "stopped",
    "interrupted",
]
#: One spacecraft's firmware during a run: ``waiting`` until control asks for it, ``queued``
#: behind other builds, ``building``, then ``built``, ``stored`` (no build needed) or ``failed``.
BuildState = Literal["waiting", "queued", "building", "built", "stored", "failed"]
TERMINAL: frozenset[str] = frozenset({"succeeded", "failed", "stopped", "interrupted"})
ACTIVE_ORDER = ("preparing", "building", "booting", "flying", "collecting", "finishing")
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def strip_ansi(text: str) -> str:
    """Remove terminal colour and cursor escapes."""
    return _ANSI.sub("", text)


class RunError(Exception):
    """A run cannot start or be found; ``status`` is the HTTP status to report."""

    status = 400


class SlotMissing(RunError):
    """No flight computer hosts the slot asked for."""

    status = 404


class RunBusy(RunError):
    """Another run owns the services."""

    status = 409


class RunNotFound(RunError):
    """No run by that id."""

    status = 404


class DraftNotFound(RunError):
    """No scenario is open for planning by that id."""

    status = 404


class PredictionNotFound(RunError):
    """The run has no prediction by that id."""

    status = 404


class RunNotFlying(RunError):
    """The run is not in flight, so its world takes no commands."""

    status = 409


@dataclass
class RunOptions:
    """How to fly a run.

    ``duration`` is in simulated seconds (None runs until stopped); ``pace`` is simulated
    seconds per wall second (None runs as fast as the host allows). ``equipment`` holds
    the world's equipment-handshake test options (``EquipmentOptions`` in control/api.py).
    """

    duration: float | None
    pace: float | None = 1.0
    equipment: dict[str, Any] = field(default_factory=dict)


@dataclass
class Clock:
    """The flying world's time: paused or not, and its pace (None when unpaced).

    ``tick`` and ``sim_time_s`` are where the last time command applied, ``at`` when (UTC).
    """

    paused: bool = False
    pace: float | None = None
    tick: int | None = None
    sim_time_s: float | None = None
    at: str | None = None


@dataclass
class RunRecord:
    """The persistent record of one run (``runs/<id>/run.json``)."""

    id: str
    scenario_id: str
    stem: str
    title: str | None
    created: str
    status: Status
    options: RunOptions
    vehicles: list[str]
    cameras: list[dict[str, Any]]
    firmware: dict[str, Any] | None = None
    builds: dict[str, BuildState] = field(default_factory=dict)
    phases: dict[str, str] = field(default_factory=dict)
    finished: str | None = None
    exit_code: int | None = None
    flight_dir: str | None = None
    flight: dict[str, Any] | None = None
    error: str | None = None
    clock: Clock = field(default_factory=Clock)
    #: The signed-in user or client that started the run, when sign-in is on.
    started_by: str | None = None
    #: Each spacecraft's instructor link mode, once one was set.
    links: dict[str, str] = field(default_factory=dict)
    #: Each spacecraft's instructor delay override (``fixed_s`` or ``scale``), once one was set.
    delays: dict[str, dict[str, float]] = field(default_factory=dict)
    #: Each spacecraft's one-way link delay in force [s], as the world last reported it.
    link_delays: dict[str, float] = field(default_factory=dict)
    #: Each spacecraft's ``access`` (None without a ground station) and open link directions.
    contact: dict[str, dict[str, bool | None]] = field(default_factory=dict)
    #: Each crew member's spacecraft; an empty list is every spacecraft (``control/crew.py``).
    crew: dict[str, list[str]] = field(default_factory=dict)
    #: The first flight slot; spacecraft *n* flies in slot ``slot_base + n``.
    slot_base: int = 0
    #: Each pack spacecraft's devices, in mapping order, once its pack is resolved.
    devices: dict[str, list[str]] = field(default_factory=dict)
    #: The flight record this run repeats (``control/repeat.py``).
    repeats: str | None = None
    #: The plan made before launch that the run flies (``control/launch_plan.py``): ``of`` is its
    #: id there, ``id`` the run's own, ``state`` waiting, working, flying or failed.
    plan: dict[str, Any] | None = None

    @property
    def block(self) -> Block:
        """The run's flight slots, one per spacecraft."""
        return Block(self.slot_base, tuple(self.vehicles))

    def to_json(self) -> dict[str, Any]:
        """Return the record as JSON-ready data, with each spacecraft's slot and ground ports."""
        return {**asdict(self), "ports": vehicle_ports(self.block)}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> RunRecord:
        """Rebuild a record written by :meth:`to_json`."""
        data = dict(data)
        known = {f.name for f in fields(RunOptions)}
        data["options"] = RunOptions(**{k: v for k, v in data["options"].items() if k in known})
        clock = {f.name for f in fields(Clock)}
        data["clock"] = Clock(**{k: v for k, v in (data.get("clock") or {}).items() if k in clock})
        record = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in record})

    @property
    def active(self) -> bool:
        """True until the run reaches a final status."""
        return self.status not in TERMINAL


def now_iso() -> str:
    """Return the current UTC time as ISO 8601 with a ``Z`` suffix."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class Outcome:
    """How a backend's flight ended."""

    status: Literal["succeeded", "failed", "stopped"]
    exit_code: int | None = None
    flight_dir: str | None = None
    error: str | None = None


class RunContext:
    """What a backend may touch while it flies one run."""

    def __init__(
        self,
        record: RunRecord,
        run_dir: Path,
        settings: Settings,
        emit: Callable[[str, str], None],
        set_status: Callable[[Status], None],
        changed: Callable[[], None] = lambda: None,
        draft: bool = False,
    ) -> None:
        """Bind a run's record, directory and callbacks.

        A ``draft`` is a scenario open for planning before launch; nothing flies it.
        """
        self.record = record
        self.draft = draft
        self.run_dir = run_dir
        self.settings = settings
        self.stopping = asyncio.Event()
        self.frame_counts: dict[str, int] = {}
        self._emit = emit
        self._set_status = set_status
        self._changed = changed

    @property
    def scenario_path(self) -> Path:
        """The snapshot the run flies."""
        return self.run_dir / f"{self.record.stem}.toml"

    @property
    def frames_dir(self) -> Path:
        """Where the renderer writes every camera frame for this run."""
        return self.run_dir / "frames"

    def log(self, source: str, line: str) -> None:
        """Record one line of output from ``source``."""
        self._emit(source, strip_ansi(line.rstrip("\r\n")))

    def build_state(self, vehicle: str, state: BuildState) -> None:
        """Record where one spacecraft's firmware build stands."""
        if self.record.builds.get(vehicle) != state:
            self.record.builds[vehicle] = state
            self._changed()

    def link_delays(self, delays: dict[str, float]) -> None:
        """Record each spacecraft's one-way link delay, to the millisecond."""
        rounded = {name: round(float(value), 3) for name, value in delays.items()}
        if rounded != self.record.link_delays:
            self.record.link_delays = rounded
            self._changed()

    def contact(self, contact: dict[str, dict[str, bool | None]]) -> None:
        """Record which spacecraft a ground station reaches and which way their links pass."""
        if contact != self.record.contact:
            self.record.contact = contact
            self._changed()

    def link_order(self, event: dict[str, Any]) -> None:
        """Record the link mode or delay override an applied event set."""
        args, result = event.get("args") or {}, event.get("result") or {}
        for name in result.get("vehicles", []):
            if event.get("kind") == "link":
                self.record.links[name] = args["mode"]
            else:
                self.record.delays[name] = {
                    k: v for k, v in args.items() if k in ("fixed_s", "scale") and v is not None
                }
        self._changed()

    def phase(self, status: Status) -> None:
        """Advance the run to ``status`` unless it is already past it."""
        current = self.record.status
        if current in TERMINAL or status not in ACTIVE_ORDER:
            return
        if ACTIVE_ORDER.index(status) > ACTIVE_ORDER.index(current):
            self._set_status(status)


class Backend(Protocol):
    """Builds firmware and flies one run on the services (``control/backend.py``)."""

    name: str

    async def preflight(self) -> None:
        """Raise :class:`RunBusy` or :class:`RunError` when a run cannot start now."""
        ...

    async def fly(self, ctx: RunContext) -> Outcome:
        """Build, boot, fly and tear down one run; return how it ended."""
        ...

    async def stop(self, ctx: RunContext) -> None:
        """Ask a flying run to end at its next tick boundary."""
        ...

    async def control(self, ctx: RunContext, command: dict[str, Any]) -> dict[str, Any]:
        """Send a run-control command to the flying world; return its reply."""
        ...

    def apps(self, ctx: RunContext) -> dict[str, list[str]]:
        """Return each spacecraft's cFS apps from the run's plan."""
        ...

    def pack_modules(self, scenario: Path) -> PackModules | None:
        """What a scenario's packs say of their Basilisk modules; None while one is missing."""
        ...

    async def timeline(self, ctx: RunContext) -> bytes:
        """Return the flying world's applied commands, one JSON line each."""
        ...

    async def draft(self, ctx: RunContext) -> dict[str, Any]:
        """Open the context's scenario for planning before launch; return where it starts."""
        ...

    async def predict(self, ctx: RunContext, body: dict[str, Any]) -> dict[str, Any]:
        """Start a prediction (``sim/predict.py``) from the flying world or a draft's opening."""
        ...

    async def predictions(self, ctx: RunContext) -> list[dict[str, Any]]:
        """Return the world's predictions of the run, keeping each under the run directory."""
        ...

    async def delete_prediction(self, ctx: RunContext, ident: str) -> list[str]:
        """Delete a prediction and the plans based on it; return their ids."""
        ...

    async def spread(
        self, ctx: RunContext, ident: str, body: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Start a prediction's spread, or delete it when ``body`` is None; return its entry."""
        ...

    async def fly_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Schedule a finished plan's burns on the flying world; return its entry."""
        ...

    async def withdraw_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Drop a flying plan's burns that have not fired; return its entry."""
        ...

    async def deviation(self, ctx: RunContext, ident: str) -> dict[str, Any] | None:
        """How far the live run is from one finished prediction now."""
        ...

    async def board(self, ctx: RunContext, ident: str, goal: int) -> dict[str, Any]:
        """The go/no-go board at a flying route's hold, and the hold's state."""
        ...

    async def decide(self, ctx: RunContext, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Send a route's burns up to its next hold on a go, or drop them; return its entry."""
        ...

    async def safety(self, ctx: RunContext) -> dict[str, Any] | None:
        """How the live run stands by its approach rules, or None without any."""
        ...

    async def abort(self, ctx: RunContext, vehicle: str) -> dict[str, Any]:
        """Drop every plan's burns and fly ``vehicle``'s retreat; return what was sent."""
        ...

    async def describe(self) -> dict[str, Any]:
        """Report the backend's name, every service's health and every slot's state."""
        ...

    async def slots(self) -> list[int]:
        """Return the flight slots the flight computers offer."""
        ...

    async def reset(self) -> tuple[int, str]:
        """Return every service to idle; return an exit code and what was stopped."""
        ...


class RunManager:
    """Start, stop, list and observe runs."""

    def __init__(self, settings: Settings, backend: Backend) -> None:
        """Load run records from disk; runs left active by a previous server are interrupted."""
        self.settings = settings
        self.backend = backend
        self.updates = Channel(keep=200)
        self.slots = SlotBook()
        self._records: dict[str, RunRecord] = {}
        self._channels: dict[str, Channel] = {}
        self._contexts: dict[str, RunContext] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._planners: dict[str, asyncio.Task[None]] = {}
        self._catalogues: dict[str, Catalogue] = {}
        self._lock = asyncio.Lock()
        self._load()

    # ---- records -------------------------------------------------------------------

    def _load(self) -> None:
        root = self.settings.runs_dir
        if not root.is_dir():
            return
        for entry in root.iterdir():
            record_file = entry / "run.json"
            if not _RUN_ID.match(entry.name) or not record_file.is_file():
                continue
            try:
                record = RunRecord.from_json(json.loads(record_file.read_text("utf-8")))
            except (ValueError, TypeError, KeyError) as exc:
                log.warning("skipping unreadable run record %s: %s", record_file, exc)
                continue
            if record.active:
                record.status = "interrupted"
                record.error = "control stopped while this run was active"
                record.finished = record.finished or now_iso()
                self._save(record)
            self._records[record.id] = record

    def run_dir(self, run_id: str) -> Path:
        """Return a run's directory, refusing ids that are not run ids."""
        if not _RUN_ID.match(run_id):
            raise RunNotFound(f"no run {run_id!r}")
        return self.settings.runs_dir / run_id

    def _save(self, record: RunRecord) -> None:
        path = self.run_dir(record.id) / "run.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record.to_json(), indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def get(self, run_id: str) -> RunRecord:
        """Return one run's record."""
        try:
            return self._records[run_id]
        except KeyError:
            raise RunNotFound(f"no run {run_id!r}") from None

    def context(self, run_id: str) -> RunContext:
        """Return an active run's context, refusing a finished one."""
        self.get(run_id)
        ctx = self._contexts.get(run_id)
        if ctx is None:
            raise RunError(f"run {run_id} is not active")
        return ctx

    def records(self) -> list[RunRecord]:
        """Return every run, newest first."""
        return sorted(self._records.values(), key=lambda r: r.id, reverse=True)

    def flying(self) -> list[RunRecord]:
        """Return every run in progress; each holds its flight slots until it ends."""
        return [r for r in self._records.values() if r.active]

    async def reserve(self, stem: str, vehicles: list[str]) -> Reservation:
        """Hold consecutive free flight slots for a scenario about to fly."""
        offered = await self.backend.slots()
        prefer = self.slots.recent.get(stem)
        if prefer is None:
            prefer = next((r.slot_base for r in self.records() if r.stem == stem), None)
        try:
            return self.slots.reserve(
                stem, vehicles, offered, [r.block for r in self.flying()], current_actor(), prefer
            )
        except NoSlots as exc:
            raise RunBusy(str(exc)) from exc

    async def slot_table(self) -> list[dict[str, Any]]:
        """Return every slot the services offer: free, reserved, or flying a run."""
        return slot_table(
            await self.backend.slots(),
            self.slots.reservations(),
            [(r.to_json(), r.block) for r in self.flying()],
        )

    def channel(self, run_id: str) -> Channel:
        """Return the event channel for a run, replaying its log for finished runs."""
        self.get(run_id)
        channel = self._channels.get(run_id)
        if channel is None:
            channel = Channel()
            log_file = self.run_dir(run_id) / "run.log"
            if log_file.is_file():
                for line in log_file.read_text("utf-8", errors="replace").splitlines()[-5000:]:
                    source, _, text = line.partition("\t")
                    channel.publish("log", {"source": source, "line": text})
            channel.publish("status", self.get(run_id).to_json())
            if not self.get(run_id).active:
                channel.close()
            self._channels[run_id] = channel
        return channel

    def delete(self, run_id: str) -> None:
        """Delete a finished run's record, log and frames."""
        record = self.get(run_id)
        if record.active:
            raise RunBusy("stop the run before deleting it")
        shutil.rmtree(self.run_dir(run_id), ignore_errors=True)
        self._records.pop(run_id, None)
        self._channels.pop(run_id, None)
        self.updates.publish("deleted", {"id": run_id})

    # ---- lifecycle -----------------------------------------------------------------

    async def start(
        self,
        *,
        scenario_id: str,
        stem: str,
        text: str,
        summary: dict[str, Any],
        options: RunOptions,
        firmware: dict[str, Any] | None,
        crew: dict[str, list[str]] | None = None,
        reservation: str | None = None,
        repeats: str | None = None,
        plan: str | None = None,
    ) -> RunRecord:
        """Snapshot ``text`` and fly it in the background; return the new record.

        The run flies in ``reservation``'s slots, or in the first free block without one.
        ``repeats`` names the flight record it is compared with when it ends. ``plan`` names a
        prediction of the draft of ``text``, flown from the run's start.
        """
        # That module imports this one.
        from control.launch_plan import choose, fly_from_start

        planned = None
        if plan is not None:
            directory = self.plan_dir(draft_id(scenario_id, text))
            planned = choose(read_entries(directory), plan)
        try:
            crew = check_crew(crew or {}, list(summary.get("spacecraft", [])))
        except CrewError as exc:
            raise RunError(str(exc)) from exc
        async with self._lock:
            await self.backend.preflight()
            vehicles = list(summary.get("spacecraft", []))
            if reservation is None:
                reservation = (await self.reserve(stem, vehicles)).id
            try:
                block = self.slots.claim(reservation, stem, vehicles)
            except UnknownReservation as exc:
                raise RunBusy(str(exc)) from exc
            stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
            run_id = f"{stamp}-{secrets.token_hex(3)}"
            run_dir = self.run_dir(run_id)
            (run_dir / "frames").mkdir(parents=True)
            (run_dir / f"{stem}.toml").write_text(text, encoding="utf-8")
            record = RunRecord(
                id=run_id,
                scenario_id=scenario_id,
                stem=stem,
                title=summary.get("title"),
                created=now_iso(),
                status="preparing",
                options=options,
                vehicles=vehicles,
                cameras=list(summary.get("cameras", [])),
                firmware=firmware,
                builds=dict.fromkeys(summary.get("spacecraft", []), "waiting"),
                phases={"preparing": now_iso()},
                clock=Clock(pace=options.pace),
                started_by=current_actor(),
                crew=crew,
                slot_base=block.base,
                repeats=repeats,
                plan={"of": plan, "id": None, "state": "waiting", "error": None}
                if planned
                else None,
            )
            self._records[run_id] = record
            self._save(record)
            channel = Channel()
            self._channels[run_id] = channel
            ctx = RunContext(
                record,
                run_dir,
                self.settings,
                emit=lambda source, line: self._log(record, channel, source, line),
                set_status=lambda status: self._status(record, channel, status),
                changed=lambda: self._publish(record, channel),
            )
            self._contexts[run_id] = ctx
            channel.publish("status", record.to_json())
            self.updates.publish("run", record.to_json())
            self._tasks[run_id] = asyncio.create_task(self._fly(ctx, channel))
            if planned is not None:
                self._planners[run_id] = asyncio.create_task(fly_from_start(self, ctx, planned))
            return record

    def note_plan(self, ctx: RunContext, **news: Any) -> None:  # noqa: ANN401 - record fields
        """Record and log where the plan the run was launched with stands."""
        record = ctx.record
        plan = record.plan = {**(record.plan or {}), **news}
        line = {
            "working": "held at its start while the burns are worked out",
            "flying": f"flying as {plan['id']}",
            "failed": f"not flown: {plan['error']}",
        }.get(news.get("state", ""))
        if line is not None:
            ctx.log("control", f"plan {plan['of']} from before launch: {line}")
        self._publish(record, self._channels[record.id])

    async def stop(self, run_id: str) -> RunRecord:
        """Ask an active run to stop; it keeps its flight record."""
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        if not record.active or ctx is None:
            raise RunError(f"run {run_id} is not active")
        if not ctx.stopping.is_set():
            ctx.stopping.set()
            ctx.log("control", f"stop requested{by_actor()}")
            await self.backend.stop(ctx)
        return record

    async def control(self, run_id: str, command: dict[str, Any]) -> RunRecord:
        """Apply a time command (pause, resume, pace) to a flying run at its next tick."""
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        if record.status != "flying" or ctx is None or ctx.stopping.is_set():
            raise RunNotFlying(f"run {run_id} is {record.status}, not flying")
        reply = await self.backend.control(ctx, command)
        record.clock = Clock(
            paused=bool(reply.get("paused")),
            pace=reply.get("pace"),
            tick=reply.get("tick"),
            sim_time_s=reply.get("sim_time_s"),
            at=dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )
        pace = "unpaced" if record.clock.pace is None else f"pace {record.clock.pace:g}x"
        ctx.log(
            "control",
            f"{command['kind']} applied at tick {record.clock.tick}"
            f" (t={record.clock.sim_time_s or 0:.3f} s):"
            f" {'paused' if record.clock.paused else 'running'}, {pace}{by_actor()}",
        )
        self._publish(record, self._channels[run_id])
        return record

    def set_crew(self, run_id: str, crew: dict[str, list[str]]) -> RunRecord:
        """Replace a run's crew, during or after the flight."""
        record = self.get(run_id)
        try:
            record.crew = check_crew(crew, record.vehicles)
        except CrewError as exc:
            raise RunError(str(exc)) from exc
        names = ", ".join(
            f"{user} ({', '.join(chosen) or 'all'})" for user, chosen in record.crew.items()
        )
        line = f"crew {names or 'none'}{by_actor()}"
        ctx = self._contexts.get(run_id)
        if ctx is not None:
            ctx.log("control", line)
            self._publish(record, self._channels[run_id])
        else:
            with (self.run_dir(run_id) / "run.log").open("a", encoding="utf-8") as fh:
                fh.write(f"control\t{line}\n")
            self._channels.pop(run_id, None)
            self._save(record)
            self.updates.publish("run", record.to_json())
        return record

    async def contact(self, run_id: str, vehicle: str, state: str, note: str) -> list[str]:
        """Set a spacecraft's link mode, or every spacecraft's, on a flying run."""
        reply = await self.inject(
            run_id, {"kind": "link", "vehicle": vehicle, "mode": state, "note": note}
        )
        return list(reply.get("vehicles", []))

    def components(self, run_id: str) -> Catalogue:
        """Return every spacecraft's faultable components, from the run's scenario snapshot.

        A pack spacecraft's devices are its pack's once control has resolved the pack.
        """
        record = self.get(run_id)
        cached = self._catalogues.get(run_id)
        if cached is None:
            path = self.run_dir(run_id) / f"{record.stem}.toml"
            try:
                config, _events = load_config(path)
                packs = load_packs(path)
                devices = {name: record.devices.get(name) for name in packs}
                modules = self.backend.pack_modules(path)
                cached = catalogue(
                    list(config.spacecraft),
                    load_pdus(path),
                    load_payloads(path),
                    devices,
                    config.constraints,
                    modules,
                )
            except (OSError, ValueError) as exc:
                raise RunError(f"run {run_id}'s scenario does not load: {exc}") from exc
            if modules is not None and all(name in record.devices for name in packs):
                self._catalogues[run_id] = cached
        return cached

    def apps(self, run_id: str) -> dict[str, list[str]]:
        """Return each spacecraft's cFS apps on an active run."""
        ctx = self._contexts.get(run_id)
        return self.backend.apps(ctx) if ctx is not None else {}

    async def inject(self, run_id: str, command: dict[str, Any]) -> dict[str, Any]:
        """Apply an instructor command to a flying run at its next tick; return the reply.

        Faults, clears, link modes, notes and uplinks are checked against the scenario's
        components first, so a misnamed target is refused before it reaches the world.
        """
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        if record.status != "flying" or ctx is None or ctx.stopping.is_set():
            raise RunNotFlying(f"run {run_id} is {record.status}, not flying")
        if command.get("kind") in ("pause", "resume", "pace"):
            raise RunError(f"{command.get('kind')} has its own endpoint")
        try:
            checked = check_command(command, self.components(run_id))
        except ValueError as exc:
            raise RunError(str(exc)) from exc
        target = checked.get("action", checked)
        app = target.get("app")
        apps = self.apps(run_id).get(str(target.get("vehicle")), [])
        if app is not None and apps and app not in apps:
            raise RunError(f"{target['vehicle']} runs no app {app!r}; it runs {', '.join(apps)}")
        reply = await self.backend.control(ctx, checked)
        if checked["kind"] == "link":
            for name in reply.get("vehicles", []):
                record.links[name] = checked["mode"]
        if checked["kind"] == "delay":
            override = {k: v for k, v in checked.items() if k in ("fixed_s", "scale")}
            for name in reply.get("vehicles", []):
                record.delays[name] = override
        what = " ".join(str(v) for k, v in target.items() if k != "kind")
        when = (
            f"set for t={reply['at']:g} s as {reply['id']}"
            if checked["kind"] == "later"
            else f"applied at tick {reply.get('tick')}"
        )
        ctx.log("control", f"{target['kind']} {what} {when}{by_actor()}")
        self._publish(record, self._channels[run_id])
        return reply

    async def predict(
        self,
        run_id: str,
        horizon_s: float,
        sample_s: float,
        source: str | None = None,
        maneuvers: list[dict[str, Any]] | None = None,
        start: str | None = None,
        route: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start a prediction of a flying run, from its next tick or ``source``'s snapshot.

        A draft's starts from its opening state. ``start`` is ``truth`` or ``estimate`` for a
        new snapshot; a plan takes its source's.
        """
        ctx = await self._planned(run_id)
        known = await self.backend.predictions(ctx)
        ident = next_id(known, ctx.run_dir)
        body: dict[str, Any] = {"id": ident, "horizon_s": horizon_s, "sample_s": sample_s}
        if source is not None:
            body["from"] = source
        if maneuvers:
            body["maneuvers"] = maneuvers
        if route is not None:
            body["route"] = route
        if start is not None:
            body["start"] = start
        made = await self.backend.predict(ctx, body)
        issue(ctx.run_dir, ident)
        return made

    # ---- planning before launch ----------------------------------------------------

    async def open_draft(
        self, scenario_id: str, stem: str, text: str, vehicles: list[str], title: str | None
    ) -> dict[str, Any]:
        """Open scenario text for planning before launch; the same text opens on its plans."""
        ident = draft_id(scenario_id, text)
        directory = self.plan_dir(ident)
        record = {"scenario_id": scenario_id, "stem": stem, "vehicles": vehicles, "title": title}
        write_draft(directory, {"id": ident, **record}, text)
        prune(self.settings.drafts_dir)
        try:
            return await self.draft(ident)
        except RunError:
            if not read_entries(directory):
                shutil.rmtree(directory, ignore_errors=True)
            raise

    async def draft(self, ident: str) -> dict[str, Any]:
        """Return a draft: its scenario, its rules and where its spacecraft start."""
        ctx, record = self._draft(ident)
        opened = await self.backend.draft(ctx)
        text = ctx.scenario_path.read_text(encoding="utf-8")
        return {**record, "text": text, "pairs": opened["pairs"], "t": opened["t"]}

    def draft_of(self, run_id: str) -> str | None:
        """Return the id of the draft of the text a run flies, or None without one."""
        record = self.get(run_id)
        path = self.run_dir(run_id) / f"{record.stem}.toml"
        if not path.is_file():
            return None
        ident = draft_id(record.scenario_id, path.read_text(encoding="utf-8"))
        return ident if read_draft(self.plan_dir(ident)) is not None else None

    def _draft(self, ident: str) -> tuple[RunContext, dict[str, Any]]:
        """A draft's context and record."""
        directory = self.plan_dir(ident)
        kept = read_draft(directory)
        if kept is None:
            raise DraftNotFound(f"no draft {ident!r}")
        record = RunRecord(
            id=ident,
            scenario_id=kept["scenario_id"],
            stem=kept["stem"],
            title=kept["title"],
            created="",
            status="preparing",
            options=RunOptions(duration=None),
            vehicles=kept["vehicles"],
            cameras=[],
        )

        def ignore(*_: object) -> None:
            """Nothing follows a draft's log or status."""

        ctx = RunContext(
            record, directory, self.settings, emit=ignore, set_status=ignore, draft=True
        )
        return ctx, kept

    def plan_dir(self, ident: str) -> Path:
        """Return the directory that keeps a run's or a draft's predictions."""
        return self.settings.drafts_dir / ident if DRAFT_ID.match(ident) else self.run_dir(ident)

    def planned(self, ident: str) -> Path:
        """Return ``plan_dir`` of a run or draft that exists."""
        if DRAFT_ID.match(ident):
            self._draft(ident)
        else:
            self.get(ident)
        return self.plan_dir(ident)

    async def _planned(self, ident: str) -> RunContext:
        """The context of a flying run, or of a draft the world has open."""
        if not DRAFT_ID.match(ident):
            return self._flying(ident)
        ctx, _record = self._draft(ident)
        await self.backend.draft(ctx)
        return ctx

    def _flying(self, run_id: str) -> RunContext:
        """The context of a flying run; RunNotFlying otherwise."""
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        if record.status != "flying" or ctx is None or ctx.stopping.is_set():
            raise RunNotFlying(f"run {run_id} is {record.status}, not flying")
        return ctx

    async def spread(self, run_id: str, ident: str, copies: int, seed: int) -> dict[str, Any]:
        """Start flying many copies of a finished prediction (``sim/spread.py``)."""
        body = {"copies": copies, "seed": seed}
        return await self.backend.spread(await self._planned(run_id), ident, body)

    async def drop_spread(self, run_id: str, ident: str) -> dict[str, Any]:
        """Delete a prediction's spread, stopping it if it is being flown."""
        return await self.backend.spread(await self._planned(run_id), ident, None)

    async def fly_plan(self, run_id: str, ident: str) -> dict[str, Any]:
        """Schedule a finished plan's burns on the flying run as FCS burn commands."""
        return await self.backend.fly_plan(self._flying(run_id), ident)

    async def withdraw_plan(self, run_id: str, ident: str) -> dict[str, Any]:
        """Drop a flying plan's burns that have not fired."""
        return await self.backend.withdraw_plan(self._flying(run_id), ident)

    async def deviation(self, run_id: str, ident: str) -> dict[str, Any] | None:
        """How far the flying run is from one finished prediction now."""
        return await self.backend.deviation(self._flying(run_id), ident)

    async def board(self, run_id: str, ident: str, goal: int) -> dict[str, Any]:
        """The go/no-go board at a flying route's hold (``sim/gates.py``)."""
        return await self.backend.board(self._flying(run_id), ident, goal)

    async def decide(self, run_id: str, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Send a route's burns up to its next hold on a go, or drop them on a no-go."""
        return await self.backend.decide(self._flying(run_id), ident, goal, call)

    async def safety(self, run_id: str) -> dict[str, Any] | None:
        """How the flying run stands by its approach rules (``sim/approach.py``)."""
        return await self.backend.safety(self._flying(run_id))

    async def abort(self, run_id: str, vehicle: str) -> dict[str, Any]:
        """Drop every plan's burns, stop ``vehicle``'s burn and fly its retreat."""
        return await self.backend.abort(self._flying(run_id), vehicle)

    async def delete_prediction(self, run_id: str, ident: str) -> list[str]:
        """Delete a prediction of the run and every plan based on it; return their ids."""
        if DRAFT_ID.match(run_id):
            deleted = await self.backend.delete_prediction(await self._planned(run_id), ident)
            if not deleted:
                raise PredictionNotFound(f"{run_id} has no prediction {ident!r}")
            return deleted
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        if record.status == "flying" and ctx is not None and not ctx.stopping.is_set():
            deleted = await self.backend.delete_prediction(ctx, ident)
        else:
            deleted = delete_kept(self.run_dir(run_id), ident)
        if not deleted:
            raise PredictionNotFound(f"run {run_id} has no prediction {ident!r}")
        return deleted

    async def predictions(self, run_id: str) -> list[dict[str, Any]]:
        """Every prediction of a run: the world's while it flies, the kept ones after.

        A draft's are the kept ones, with the world's news of those it has.
        """
        if DRAFT_ID.match(run_id):
            draft, _record = self._draft(run_id)
            hosted = {str(e["id"]) for e in await self.backend.predictions(draft)}
            entries = read_entries(draft.run_dir)
            for entry in entries:
                if entry["state"] == "running" and str(entry["id"]) not in hosted:
                    entry.update(state="failed", error="the world restarted before it finished")
            return entries
        self.get(run_id)
        ctx = self._contexts.get(run_id)
        if ctx is not None and not ctx.stopping.is_set():
            entries = await self.backend.predictions(ctx)
            if entries:
                return entries
        kept = read_entries(self.run_dir(run_id))
        for entry in kept:
            spread = entry.get("spread")
            if spread and spread["state"] == "running":
                spread.update(state="failed", error="the run ended before its copies did")
        return kept

    async def timeline(self, run_id: str) -> dict[str, Any]:
        """Return a run's applied commands, its scenario's events and what was set for later."""
        record = self.get(run_id)
        ctx = self._contexts.get(run_id)
        raw = b""
        if ctx is not None:
            raw = await self.backend.timeline(ctx)
        elif record.flight_dir and (Path(record.flight_dir) / EVENTS_FILE).is_file():
            raw = (Path(record.flight_dir) / EVENTS_FILE).read_bytes()
        applied = []
        for line in raw.decode("utf-8", errors="replace").splitlines():
            with contextlib.suppress(ValueError):
                applied.append(json.loads(line))
        scheduled: list[dict[str, Any]] = []
        with contextlib.suppress(OSError, ValueError):
            _config, events = load_config(self.run_dir(run_id) / f"{record.stem}.toml")
            fired = {e.get("event") for e in applied if e.get("source") == "scenario"}
            scheduled = [
                {"index": i, "fired": i in fired, **event.model_dump(exclude_none=True)}
                for i, event in enumerate(events)
            ]
        return {"events": applied, "scheduled": scheduled, "queued": _queued(applied)}

    async def shutdown(self) -> None:
        """Stop every active run and wait for teardown (server shutdown)."""
        for run_id, task in list(self._tasks.items()):
            if not task.done():
                with contextlib.suppress(RunError):
                    await self.stop(run_id)
        if self._tasks:
            await asyncio.wait(list(self._tasks.values()), timeout=90)

    async def _fly(self, ctx: RunContext, channel: Channel) -> None:
        record = ctx.record
        watcher = asyncio.create_task(self._watch_frames(ctx, channel))
        try:
            outcome = await self.backend.fly(ctx)
        except Exception as exc:
            log.exception("run %s failed", record.id)
            outcome = Outcome("failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
            planner = self._planners.pop(record.id, None)
            if planner is not None and not planner.done():
                planner.cancel()
                await asyncio.wait([planner])
                self.note_plan(ctx, state="failed", error="the run ended first")
        self._publish_frames(ctx, channel)
        record.exit_code = outcome.exit_code
        record.flight_dir = outcome.flight_dir
        record.flight = read_flight_summary(outcome.flight_dir)
        record.error = outcome.error
        record.finished = now_iso()
        self._status(record, channel, outcome.status)
        channel.close()
        self._contexts.pop(record.id, None)
        self._tasks.pop(record.id, None)

    def _log(self, record: RunRecord, channel: Channel, source: str, line: str) -> None:
        with (self.run_dir(record.id) / "run.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{source}\t{line}\n")
        channel.publish("log", {"source": source, "line": line})

    def _status(self, record: RunRecord, channel: Channel, status: Status) -> None:
        record.status = status
        record.phases.setdefault(status, now_iso())
        self._publish(record, channel)

    def _publish(self, record: RunRecord, channel: Channel) -> None:
        self._save(record)
        channel.publish("status", record.to_json())
        self.updates.publish("run", record.to_json())

    async def _watch_frames(self, ctx: RunContext, channel: Channel) -> None:
        while True:
            self._publish_frames(ctx, channel)
            await asyncio.sleep(0.5)

    def _publish_frames(self, ctx: RunContext, channel: Channel) -> None:
        seen = ctx.frame_counts
        for camera, frames in dump_frames(ctx.frames_dir).items():
            if len(frames) != seen.get(camera, 0):
                seen[camera] = len(frames)
                channel.publish(
                    "frame", {"camera": camera, "count": len(frames), "latest": frames[-1].name}
                )


def _queued(applied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every command an instructor set for later, and whether it waits, fired or not."""
    found: dict[str, dict[str, Any]] = {}
    for event in applied:
        args, result = event.get("args") or {}, event.get("result") or {}
        if event.get("kind") == "later" and "id" in result:
            found[result["id"]] = {
                "id": result["id"],
                "at": result["at"],
                "action": args.get("action") or {},
                "state": "waiting",
            }
        elif event.get("kind") == "cancel" and args.get("id") in found:
            found[args["id"]]["state"] = "cancelled"
        elif event.get("queued") in found:
            found[event["queued"]]["state"] = "refused" if event.get("refused") else "fired"
    return sorted(found.values(), key=lambda q: q["at"])


def read_flight_summary(flight_dir: str | None) -> dict[str, Any] | None:
    """Return a flight record's ``flight`` section, if one was written.

    It carries the grade summary and, for a repeat, how it compares with its original.
    """
    if not flight_dir:
        return None
    path = Path(flight_dir) / "report.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except ValueError:
        return None
    flight = data.get("flight")
    if not isinstance(flight, dict):
        return None
    grade = data.get("grade")
    if isinstance(grade, dict):
        flight = {**flight, "grade": grade_summary(grade)}
    if isinstance(data.get("repeat"), dict):
        flight = {**flight, "repeat": data["repeat"]}
    return flight
