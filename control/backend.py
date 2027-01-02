"""Fly runs on the orrery services over HTTP: plan, firmware, boot, fly, collect, reset.

Control never starts or stops a container. It asks the firmware service for each
spacecraft's build, starts processes in the long-running world, link, render and
flight-computer services, watches them, and collects the flight record. Every
service returns to idle when a run ends, however it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import io
import json
import re
import shutil
import tarfile
import tomllib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from control.agents import (
    AgentError,
    Firmware,
    Fleet,
    FlightComputer,
    Link,
    Render,
    World,
    follow_lines,
)
from control.archive import new_flight
from control.config import Settings
from control.packs import Installed, PackServices, PackStore, PackStoreError
from control.plan import PlanError, RunPlan, VehiclePlan, plan_scenario
from control.predictions import PREDICTIONS_DIR, track_dir, write_entry
from control.predictions import delete as delete_kept
from control.predictions import directory as prediction_dir
from control.repeat import compare, simulator
from control.runs import BuildState, Outcome, RunBusy, RunContext, RunError, SlotMissing
from control.track import TRACK_DIR
from sim.addons import AddonError
from sim.flight_report import (
    CROSSLINK_LOG,
    build_report,
    parse_closing,
    split_run_log,
    write_report,
)
from sim.grading import grade_flight
from sim.pack_devices import TRACE_FILE as DEVICE_TRACE_FILE
from sim.pack_modules import PackModules
from sim.pack_section import PackSectionError
from sim.playback import DOWNLINK_DIR
from sim.run_control import EVENTS_FILE
from sim.samples import SAMPLES_FILE
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE

#: Wall seconds the log followers get to read the last lines before the record is written.
FOLLOW_SETTLE_S = 1.0
#: How long a core may take to report its scenario startup table and ground ports.
BOOT_TIMEOUT = 120
_TABLE = re.compile(r"startup table: scenario table")
#: The link app's line once it is subscribed and connected to the world.
_PACK_READY = re.compile(r"orrery_link: contract \d+ ready")
#: cFE reset subtypes (cfe_psp_watchdog_api.h) by reset type, and for a watchdog's reset.
RESET_SUBTYPES = {"power_on": 1, "processor": 5, "watchdog": 4}


class _Stopped(Exception):
    """The run was asked to stop before it flew."""


class Failed(Exception):
    """A run or build cannot go on; the message says why."""


@dataclass
class _Flight:
    """What one run has started, so stop and teardown know what to undo."""

    plan: RunPlan | None = None
    stamps: dict[str, str] = field(default_factory=dict)
    #: The installed packs the run's pack vehicles fly, by reference.
    packs: dict[str, Installed] = field(default_factory=dict)
    #: The installed packs that bring the run Basilisk modules alone.
    addons: list[Installed] = field(default_factory=list)
    computers: dict[str, FlightComputer] = field(default_factory=dict)
    world_started: bool = False
    link_started: bool = False
    render_started: bool = False
    #: The renderer's record: scryer's identity and the models the run pinned.
    renderer: dict[str, Any] = field(default_factory=dict)
    #: The MuJoCo models the world pinned, by name: their library and hash.
    mujoco: dict[str, Any] = field(default_factory=dict)
    followers: list[asyncio.Task[None]] = field(default_factory=list)
    #: Lines of the world's events file already acted on.
    events_seen: int = 0

    def with_modules(self) -> list[Installed]:
        """The packs that bring the run Basilisk modules."""
        return [r for r in [*self.packs.values(), *self.addons] if r.wheels]

    def scene(self) -> set[str]:
        """The module classes that look at the rendered scene."""
        return {module for r in self.with_modules() for module in r.scene}

    def effectors(self, plan: RunPlan) -> dict[str, list[list[str]]]:
        """Each spacecraft's ``[kind, class]`` effectors: its pack's, and an add-on's it places."""
        found: dict[str, list[list[str]]] = {}
        for v in plan.vehicles:
            mine = list(self.packs[v.pack].effectors) if v.pack else []
            placed = plan.modules.get(v.name, [])
            mine += [e for r in self.addons for e in r.effectors if e[1] in placed]
            unique = [e for i, e in enumerate(mine) if e not in mine[:i]]
            if unique:
                found[v.name] = unique
        return found


class ServicesBackend:
    """The backend that flies runs on the orrery services."""

    name = "services"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        """Talk to the services at the addresses in ``settings``."""
        self.settings = settings
        self.client = client or httpx.AsyncClient()
        self.firmware = Firmware(self.client, settings.firmware_url)
        self.fleet = Fleet(self.client, settings.fsw_urls)
        self.world = World(self.client, settings.world_url)
        self.render = Render(self.client, settings.render_url)
        self.link = Link(self.client, settings.link_url)
        self.packs = PackStore(settings.state_dir / "packs")
        self.pack_services = PackServices(
            self.client, settings.firmware_url, settings.world_url, settings.render_url
        )
        self._flights: dict[str, _Flight] = {}

    # ---- readiness -------------------------------------------------------------------

    async def preflight(self) -> None:
        """Refuse a run when the world is busy or no flight computer answers."""
        try:
            health = await self.world.health()
        except AgentError as exc:
            raise RunError(f"the world service does not answer: {exc}") from exc
        strays = [run_id for run_id in health.get("flying") or [] if run_id not in self._flights]
        if strays:
            raise RunBusy(
                f"the world is flying runs control did not start ({', '.join(strays)});"
                " reset the services"
            )
        if not await self.fleet.discover():
            raise RunError(
                "no flight computer answers: " + "; ".join(self.fleet.unreachable.values())
            )

    async def slots(self) -> list[int]:
        """Return the flight slots the reachable flight computers offer."""
        await self.fleet.discover()
        return [s for c in self.fleet.computers for s in range(c.first, c.last + 1)]

    async def describe(self) -> dict[str, Any]:
        """Report every service's health and every slot's state."""

        async def probe(name: str, call: Callable[[], Awaitable[Any]]) -> tuple[str, Any]:
            try:
                return name, {"ok": True, **(await call())}
            except AgentError as exc:
                return name, {"ok": False, "error": str(exc)}

        answers = dict(
            await asyncio.gather(
                probe("firmware", self.firmware.health),
                probe("world", self.world.health),
                probe("link", self.link.health),
                probe("render", self.render.health),
            )
        )
        computers = await self.fleet.discover()
        slots: list[dict[str, Any]] = []
        for computer in computers:
            with contextlib.suppress(AgentError):
                slots.extend({**s, "computer": computer.url} for s in await computer.slots())
        return {
            "backend": self.name,
            "services": answers,
            "flight_computers": [{"url": c.url, "slots": [c.first, c.last]} for c in computers]
            + [{"url": url, "error": err} for url, err in self.fleet.unreachable.items()],
            "slots": slots,
            "slot_count": self.fleet.slot_count,
        }

    async def reset(self) -> tuple[int, str]:
        """Return every service to idle: stop every world, link, core and renderer."""
        notes: list[str] = []
        with contextlib.suppress(AgentError):
            await self.world.reset()
            notes.append("worlds stopped")
        with contextlib.suppress(AgentError):
            await self.link.reset()
            notes.append("links stopped")
        for computer in await self.fleet.discover():
            for slot in range(computer.first, computer.last + 1):
                with contextlib.suppress(AgentError):
                    await computer.stop(slot)
            notes.append(f"slots {computer.first}-{computer.last} stopped")
        with contextlib.suppress(AgentError):
            await self.render.reset()
            notes.append("renderers stopped")
        return 0, "\n".join(notes)

    # ---- one run ---------------------------------------------------------------------

    def _world(self, ctx: RunContext) -> World:
        return self.world.of(ctx.record.id)

    def _link(self, ctx: RunContext) -> Link:
        return self.link.of(ctx.record.id)

    def _render(self, ctx: RunContext) -> Render:
        return self.render.of(ctx.record.id)

    async def fly(self, ctx: RunContext) -> Outcome:
        """Plan, build, boot, fly and collect one run; always leave the services idle."""
        flight = _Flight()
        self._flights[ctx.record.id] = flight
        try:
            plan = self._plan(ctx)
            flight.plan = plan
            await self._place(ctx, plan, flight)
            ctx.phase("building")
            await self._build_all(ctx, plan, flight)
            self._check_stop(ctx)
            ctx.phase("booting")
            await self._boot(ctx, plan, flight)
            ctx.phase("flying")
            exit_code, error = await self._fly(ctx, plan, flight)
            ctx.phase("collecting")
            flight_dir = await self._collect(ctx, plan, flight, exit_code)
            if ctx.stopping.is_set():
                return Outcome("stopped", exit_code=exit_code, flight_dir=flight_dir)
            if error is not None or exit_code != 0:
                return Outcome(
                    "failed",
                    exit_code=exit_code,
                    flight_dir=flight_dir,
                    error=error or f"the world exited {exit_code}",
                )
            return Outcome("succeeded", exit_code=exit_code, flight_dir=flight_dir)
        except _Stopped:
            return Outcome("stopped")
        except (Failed, PlanError) as exc:
            ctx.log("control", f"run failed: {exc}")
            return Outcome("failed", error=str(exc))
        except AgentError as exc:
            ctx.log("control", f"a service refused: {exc}")
            return Outcome("failed", error=str(exc))
        finally:
            ctx.phase("finishing")
            await asyncio.shield(self._teardown(ctx, flight))
            self._flights.pop(ctx.record.id, None)

    async def stop(self, ctx: RunContext) -> None:
        """Ask a flying world to finish at its next tick; earlier phases stop on their own."""
        flight = self._flights.get(ctx.record.id)
        if flight is not None and flight.world_started:
            try:
                await self._world(ctx).stop()
            except AgentError as exc:
                ctx.log("control", f"world stop: {exc}")

    async def slot_call(
        self, slot: int, method: str, rest: str, params: dict[str, str]
    ) -> dict[str, Any]:
        """Forward a request to the flight computer hosting ``slot``."""
        await self.fleet.discover()
        computer = self.fleet.computer(slot)
        if computer is None:
            raise SlotMissing(f"no flight computer hosts slot {slot}")
        return await computer.call(method, f"/slots/{slot}{rest}", params)

    async def control(self, ctx: RunContext, command: dict[str, Any]) -> dict[str, Any]:
        """Send a run-control command to the world; it answers once applied at a tick."""
        flight = self._flights.get(ctx.record.id)
        if flight is None or not flight.world_started:
            raise RunError(f"run {ctx.record.id} is not flying")
        try:
            return await self._world(ctx).control(command)
        except AgentError as exc:
            raise RunError(f"the world refused {command.get('kind')}: {exc}") from exc

    def apps(self, ctx: RunContext) -> dict[str, list[str]]:
        """Return each spacecraft's cFS apps for a run that has been planned."""
        flight = self._flights.get(ctx.record.id)
        if flight is None or flight.plan is None:
            return {}
        return {v.name: list(v.apps) for v in flight.plan.vehicles}

    def pack_modules(self, scenario: Path) -> PackModules | None:
        """What a scenario's packs say of their Basilisk modules; None while one is missing."""
        try:
            return self.packs.modules(tomllib.loads(scenario.read_text(encoding="utf-8")))
        except (AddonError, PackSectionError) as exc:
            raise PlanError(f"{scenario.name}: {exc}") from exc

    async def timeline(self, ctx: RunContext) -> bytes:
        """Return the flying world's applied commands, one JSON line each."""
        flight = self._flights.get(ctx.record.id)
        if flight is None or not flight.world_started:
            return b""
        try:
            return await self._world(ctx).events()
        except AgentError:
            return b""

    async def draft(self, ctx: RunContext) -> dict[str, Any]:
        """Open the scenario in the context's directory for planning before launch."""
        try:
            plan = plan_scenario(ctx.scenario_path, modules=self.pack_modules(ctx.scenario_path))
            return await self._world(ctx).draft(
                {
                    "stem": ctx.record.stem,
                    "scenario": ctx.scenario_path.read_text(encoding="utf-8"),
                    "mujoco_models": plan.mujoco_models,
                }
            )
        except PlanError as exc:
            raise RunError(f"the scenario cannot fly: {exc}") from exc
        except AgentError as exc:
            raise _refusal(exc, "the world refused the scenario") from exc

    async def predict(self, ctx: RunContext, body: dict[str, Any]) -> dict[str, Any]:
        """Start a prediction from a snapshot of the flying world, or a draft's opening state."""
        flight = self._flights.get(ctx.record.id)
        if not ctx.draft and (flight is None or not flight.world_started):
            raise RunError(f"run {ctx.record.id} is not flying")
        try:
            entry = await self._world(ctx).predict(body)
        except AgentError as exc:
            raise _refusal(exc, "the world refused the prediction") from exc
        write_entry(ctx.run_dir, entry)
        return entry

    async def predictions(self, ctx: RunContext) -> list[dict[str, Any]]:
        """Return the world's predictions of the run, keeping each and its finished track."""
        try:
            entries = await self._world(ctx).predictions()
        except AgentError:
            return []
        for entry in entries:
            if entry.get("state") == "done":
                await self._mirror_prediction(ctx, str(entry["id"]))
            write_entry(ctx.run_dir, entry)
        return entries

    async def delete_prediction(self, ctx: RunContext, ident: str) -> list[str]:
        """Delete a prediction and its plans from the world and from the run's directory."""
        try:
            deleted = await self._world(ctx).delete_prediction(ident)
        except AgentError as exc:
            if exc.status != 404:
                raise _refusal(exc, "the world refused the deletion") from exc
            deleted = []
        for name in deleted:
            shutil.rmtree(prediction_dir(ctx.run_dir, name), ignore_errors=True)
        return sorted({*deleted, *delete_kept(ctx.run_dir, ident)}, key=lambda i: (len(i), i))

    async def spread(
        self, ctx: RunContext, ident: str, body: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Start a prediction's spread as ``body`` asks, or delete it when that is None."""
        world = self._world(ctx)
        try:
            entry = await (world.drop_spread(ident) if body is None else world.spread(ident, body))
        except AgentError as exc:
            raise _refusal(exc, "the world refused the spread") from exc
        write_entry(ctx.run_dir, entry)
        return entry

    async def fly_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Schedule a finished plan's burns on the flying world."""
        try:
            entry = await self._world(ctx).fly(ident)
        except AgentError as exc:
            raise _refusal(exc, "the world refused to fly the plan") from exc
        write_entry(ctx.run_dir, entry)
        return entry

    async def withdraw_plan(self, ctx: RunContext, ident: str) -> dict[str, Any]:
        """Drop a flying plan's burns that have not fired."""
        try:
            entry = await self._world(ctx).withdraw(ident)
        except AgentError as exc:
            raise _refusal(exc, "the world refused the withdrawal") from exc
        write_entry(ctx.run_dir, entry)
        return entry

    async def board(self, ctx: RunContext, ident: str, goal: int) -> dict[str, Any]:
        """The go/no-go board at a flying route's hold."""
        try:
            return await self._world(ctx).board(ident, goal)
        except AgentError as exc:
            raise _refusal(exc, "the world has no board") from exc

    async def decide(self, ctx: RunContext, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Send a route's burns up to its next hold on a go, or drop them on a no-go."""
        try:
            entry = await self._world(ctx).decide(ident, goal, call)
        except AgentError as exc:
            raise _refusal(exc, "the world refused the call") from exc
        write_entry(ctx.run_dir, entry)
        return entry

    async def safety(self, ctx: RunContext) -> dict[str, Any] | None:
        """How the live run stands by its approach rules."""
        try:
            return await self._world(ctx).safety()
        except AgentError as exc:
            raise _refusal(exc, "the world cannot check its approach rules") from exc

    async def abort(self, ctx: RunContext, vehicle: str) -> dict[str, Any]:
        """Drop every plan's burns and fly ``vehicle``'s retreat."""
        try:
            return await self._world(ctx).abort(vehicle)
        except AgentError as exc:
            raise _refusal(exc, "the world refused the abort") from exc

    async def deviation(self, ctx: RunContext, ident: str) -> dict[str, Any] | None:
        """How far the live run is from one finished prediction now."""
        try:
            return await self._world(ctx).deviation(ident)
        except AgentError as exc:
            raise _refusal(exc, "the world has no deviation") from exc

    async def _mirror_prediction(self, ctx: RunContext, ident: str) -> None:
        """Copy a finished prediction's track, once."""
        target = track_dir(ctx.run_dir, ident)
        if (target / HEADER_FILE).is_file():
            return
        partial = target.with_name(f".{target.name}")
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        for name in (HEADER_FILE, ROWS_FILE, ACCESS_FILE):
            path = partial / name
            path.touch()
            while True:
                try:
                    data = await self._world(ctx).prediction_track(ident, name, path.stat().st_size)
                except AgentError:
                    shutil.rmtree(partial, ignore_errors=True)
                    return
                if not data:
                    break
                with path.open("ab") as handle:
                    handle.write(data)
        partial.rename(target)

    async def _act_on_events(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        """Carry out the timeline entries control owns: a reset restarts the core.

        The reset type and its cause reach the core as cFE's reset type and subtype: a
        watchdog's reset is a processor reset with subtype HW_WATCHDOG.
        """
        try:
            raw = await self._world(ctx).events()
        except AgentError:
            return
        lines = raw.decode("utf-8", errors="replace").split("\n")[:-1]
        by_name = {v.name: v for v in plan.vehicles}
        for line in lines[flight.events_seen :]:
            flight.events_seen += 1
            try:
                event = json.loads(line)
            except ValueError:
                continue
            unasked = event.get("source") == "scenario" or "queued" in event
            if unasked and event.get("kind") in ("link", "delay"):
                ctx.link_order(event)
            if (event.get("result") or {}).get("route") != "fsw":
                continue
            vehicle = by_name.get(str((event.get("args") or {}).get("vehicle")))
            if vehicle is None:
                continue
            reset = str(event["result"].get("reset", "processor"))
            source = str(event.get("source"))
            cause = "watchdog" if source == "watchdog" else reset
            subtype = RESET_SUBTYPES.get(cause, RESET_SUBTYPES["processor"])
            what = reset.replace("_", "-")
            ctx.log(
                "control",
                f"{what} reset of {vehicle.name} ({source} at tick {event.get('tick')}):"
                " restarting its core",
            )
            try:
                await flight.computers[vehicle.name].restart(vehicle.slot, reset, subtype)
            except AgentError as exc:
                ctx.log("control", f"{what} reset of {vehicle.name} failed: {exc}")

    # ---- phases ----------------------------------------------------------------------

    @staticmethod
    def _check_stop(ctx: RunContext) -> None:
        if ctx.stopping.is_set():
            raise _Stopped

    def _plan(self, ctx: RunContext) -> RunPlan:
        path = ctx.scenario_path
        plan = plan_scenario(path, ctx.record.slot_base, self.pack_modules(path))
        for v in plan.vehicles:
            flies = f"pack {v.pack}" if v.pack else f"apps {' '.join(v.apps)}"
            ctx.log(
                "control",
                f"{v.name}: slot {v.slot}, downlink :{v.ports.downlink}"
                f" uplink :{v.ports.uplink}, {flies}",
            )
        return plan

    async def _place(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        await self.fleet.discover()
        missing = []
        for v in plan.vehicles:
            computer = self.fleet.computer(v.slot)
            if computer is None:
                missing.append(f"{v.name} (slot {v.slot})")
            else:
                flight.computers[v.name] = computer
        if missing:
            offered = ", ".join(f"{c.first}-{c.last}" for c in self.fleet.computers) or "none"
            raise Failed(
                f"no flight slot for {', '.join(missing)}: the flight computers offer slots "
                f"{offered}; deploy more flight computers or raise ORRERY_FSW_SLOTS"
            )

    async def _ready_addons(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        """Have the world hold each add-on's wheels, and refuse a scene module with no scene."""
        for ref in plan.addons:
            try:
                record = await self.packs.ensure(ref, self.pack_services)
            except PackStoreError as exc:
                raise Failed(f"[addons] {ref}: {exc}") from exc
            if not record.wheels:
                raise Failed(f"[addons] {ref} holds no Basilisk modules; fly it with [pack]")
            flight.addons.append(record)
            ctx.log("build", f"Basilisk modules of {ref}")
        scene = flight.scene()
        for name, placed in plan.modules.items():
            looking = [module for module in placed if module in scene]
            if looking and not plan.cameras:
                raise Failed(
                    f"{name}: {looking[0]} looks at the rendered scene, and only a scenario "
                    "with a [[camera]] has one"
                )

    async def _build_all(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        for v in plan.vehicles:
            if v.pack is None:
                continue
            try:
                record = await self.packs.ensure(v.pack, self.pack_services)
            except PackStoreError as exc:
                ctx.build_state(v.name, "failed")
                raise Failed(f"{v.name}: {exc}") from exc
            if record.flight_stamp is None:
                ctx.build_state(v.name, "failed")
                raise Failed(
                    f"{v.name}: {v.pack} holds no flight software; list it in [addons] packs"
                )
            flight.packs[v.pack] = record
            flight.stamps[v.name] = record.flight_stamp
            ctx.record.devices[v.name] = list(record.devices)
            ctx.build_state(v.name, "stored")
            ctx.log("build", f"{v.name}: flight image of {v.pack} ({record.flight_stamp[:12]})")
        await self._ready_addons(ctx, plan, flight)
        flight.stamps.update(
            await self.build(
                plan, lambda line: ctx.log("build", line), ctx.stopping, ctx.build_state
            )
        )

    async def build(
        self,
        plan: RunPlan,
        log: Callable[[str], None],
        stopping: asyncio.Event | None = None,
        progress: Callable[[str, BuildState], None] = lambda vehicle, state: None,
    ) -> dict[str, str]:
        """Have the firmware service build every spacecraft's firmware; return the stamps.

        Spacecraft with the same app list and table defaults share one build; a spacecraft
        that flies a mission pack has nothing to build.
        """
        alike: dict[tuple[str, str], list[VehiclePlan]] = {}
        for v in plan.vehicles:
            if v.pack is not None:
                continue
            alike.setdefault((v.applist, v.tables_header), []).append(v)
        groups = list(alike.values())
        results = await asyncio.gather(
            *(self._build(log, group, plan.store_header, stopping, progress) for group in groups),
            return_exceptions=True,
        )
        stamps: dict[str, str] = {}
        for group, result in zip(groups, results, strict=True):
            if isinstance(result, BaseException):
                raise result
            stamps.update({v.name: result for v in group})
        return {v.name: stamps[v.name] for v in plan.vehicles if v.pack is None}

    async def _build(
        self,
        log: Callable[[str], None],
        group: list[VehiclePlan],
        store_header: str,
        stopping: asyncio.Event | None,
        progress: Callable[[str, BuildState], None],
    ) -> str:
        first = group[0]
        name = first.name if len(group) == 1 else f"{first.name} (+{len(group) - 1} alike)"

        def report(state: BuildState) -> None:
            for v in group:
                progress(v.name, state)

        try:
            job = await self.firmware.build(
                first.name, first.applist, store_header, first.tables_header
            )
        except Exception:
            report("failed")
            raise
        stamp = str(job["stamp"])
        if job["state"] == "ready":
            report("stored")
            log(f"{name}: firmware {stamp[:12]} is in the store")
            return stamp
        state: BuildState = "building" if job["state"] == "building" else "queued"
        report(state)
        log(f"{name}: {state} firmware {stamp[:12]}")
        follower = asyncio.create_task(
            follow_lines(
                self.client, self.firmware.log_url(job["id"]), lambda line: log(f"{name}: {line}")
            )
        )
        try:
            while job["state"] in ("queued", "building"):
                if stopping is not None and stopping.is_set():
                    raise _Stopped
                await asyncio.sleep(1)
                job = await self.firmware.job(job["id"])
                if job["state"] == "building":
                    report("building")
        finally:
            follower.cancel()
        if job["state"] != "ready":
            report("failed")
            raise Failed(f"{name}: firmware build failed: {job.get('error')}")
        report("built")
        log(f"{name}: firmware {stamp[:12]} built")
        return stamp

    def _follow(self, ctx: RunContext, flight: _Flight, url: str, source: str) -> None:
        flight.followers.append(
            asyncio.create_task(follow_lines(self.client, url, lambda line: ctx.log(source, line)))
        )

    async def _boot(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        renderer: dict[str, Any] | None = None
        if plan.cameras:
            state = await self._render(ctx).start(plan.models)
            flight.render_started = True
            renderer = state.get("record") or {}
            flight.renderer = renderer
            self._follow(ctx, flight, self._render(ctx).log_url(), "render")
            ctx.log(
                "control",
                f"renderer up ({renderer.get('version', '?')}) on tcp/{renderer.get('port', '?')}",
            )
        self._check_stop(ctx)
        await self._link(ctx).start(
            {
                "stem": plan.stem,
                "world_host": self.settings.world_host,
                "vehicles": [
                    {
                        "name": v.name,
                        "instance": v.slot,
                        "radio_host": flight.computers[v.name].host,
                    }
                    for v in plan.vehicles
                    if self._has_ground(v, flight)
                ],
                "crosslinks": [
                    {
                        "index": x.index,
                        "name": x.name,
                        "tx": x.tx_instance,
                        "rx": x.rx_instance,
                        "tx_processor": x.tx_processor,
                        "rx_processor": x.rx_processor,
                    }
                    for x in plan.crosslinks
                ],
            }
        )
        flight.link_started = True
        for v in plan.vehicles:
            if self._has_ground(v, flight):
                self._follow(ctx, flight, self._link(ctx).log_url(v.name), f"link-{v.name}")
            else:
                ctx.log("control", f"{v.name}: no ground link; {v.pack} declares no [ground]")
        if plan.crosslinks:
            self._follow(ctx, flight, self._link(ctx).crosslink_log_url(), CROSSLINK_LOG)
        options = ctx.record.options
        world = await self._world(ctx).start(
            {
                "stem": plan.stem,
                "scenario": ctx.scenario_path.read_text(encoding="utf-8"),
                "mujoco_models": plan.mujoco_models,
                "vehicles": [{"name": v.name, "instance": v.slot} for v in plan.vehicles],
                "packs": sorted({r.ref for r in flight.with_modules()}),
                "pack_effectors": flight.effectors(plan),
                "pack_scene": sorted(flight.scene()),
                "pack_modules": [m for r in flight.with_modules() for m in r.modules],
                "pack_devices": {
                    v.name: flight.packs[v.pack].devices
                    for v in plan.vehicles
                    if v.pack and flight.packs[v.pack].devices
                },
                "duration": options.duration,
                "pace": options.pace,
                # A plan made before launch starts where the run does.
                "hold": ctx.record.plan is not None,
                "renderer": renderer,
                "render_host": self.settings.render_host if plan.cameras else "",
                "render_port": (renderer or {}).get("port"),
                "link_host": self.settings.link_host,
                **plan.world_options,
                **options.equipment,
            }
        )
        flight.world_started = True
        flight.mujoco = world.get("mujoco") or {}
        for name, pin in flight.mujoco.items():
            ctx.log("control", f"MuJoCo model {name}: {pin['library']} {pin['sha256'][:12]}")
        self._follow(ctx, flight, self._world(ctx).log_url(), "world")
        for v in plan.vehicles:
            self._check_stop(ctx)
            computer = flight.computers[v.name]
            await computer.start(
                v.slot,
                {
                    "vehicle": v.name,
                    "stamp": flight.stamps[v.name],
                    "startup_table": None if v.pack else v.startup_table,
                    "env": v.core_env(self.settings.world_host),
                    **self._radio(v, flight),
                },
            )
            self._follow(ctx, flight, computer.log_url(v.slot), v.name)
        await asyncio.gather(*(self._await_boot(ctx, v, flight) for v in plan.vehicles))
        ctx.log("control", f"world up ({len(plan.vehicles)} spacecraft)")

    @staticmethod
    def _has_ground(v: VehiclePlan, flight: _Flight) -> bool:
        """Whether the link service carries this spacecraft's space link."""
        return v.pack is None or flight.packs[v.pack].ground is not None

    @staticmethod
    def _radio(v: VehiclePlan, flight: _Flight) -> dict[str, Any]:
        """The radio bridge a pack spacecraft's flight computer runs beside its core."""
        ground = flight.packs[v.pack].ground if v.pack else None
        if ground is None:
            return {}
        enable = ground.get("enable_output")
        return {
            "radio": {
                "tlm": ground["tlm_port"],
                "cmd": ground["cmd_port"],
                "enable": [enable["mid"], enable["code"]] if enable else None,
            }
        }

    async def _await_boot(self, ctx: RunContext, v: VehiclePlan, flight: _Flight) -> None:
        computer = flight.computers[v.name]
        ports = re.compile(
            rf"gs_tcp downlink :{v.ports.radio_downlink} uplink :{v.ports.radio_uplink}"
        )
        booted = (
            (lambda text: _PACK_READY.search(text) is not None)
            if v.pack
            else (lambda text: _TABLE.search(text) is not None and ports.search(text) is not None)
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + BOOT_TIMEOUT
        while True:
            self._check_stop(ctx)
            got = await self.client.get(computer.log_url(v.slot), params={"since": 0}, timeout=10)
            lines = got.json().get("lines", [])
            text = "\n".join(lines)
            if booted(text):
                return
            state = await computer.slot(v.slot)
            if state["state"] != "running":
                code = (state.get("process") or {}).get("exit_code")
                raise Failed(
                    f"{v.name}'s core exited during boot ({code}): " + " | ".join(lines[-3:])
                )
            if loop.time() > deadline:
                awaited = (
                    f"its link app ready ({v.pack})"
                    if v.pack
                    else f"its scenario startup table and ports"
                    f" :{v.ports.radio_downlink}/:{v.ports.radio_uplink}"
                )
                raise Failed(f"{v.name} did not report {awaited} within {BOOT_TIMEOUT} s")
            await asyncio.sleep(0.5)

    async def _fly(
        self, ctx: RunContext, plan: RunPlan, flight: _Flight
    ) -> tuple[int | None, str | None]:
        """Watch the run until the world exits; fail it when a core dies first."""
        ticks = 0
        while True:
            state = await self._world(ctx).state()
            world = state.get("world") or {}
            if not world.get("running"):
                return world.get("exit_code"), None
            ctx.link_delays(state.get("link_delays") or {})
            ctx.contact(state.get("contact") or {})
            if plan.cameras:
                await self._mirror_frames(ctx)
            await self._mirror_track(ctx)
            await self._mirror_device_trace(ctx)
            await self._act_on_events(ctx, plan, flight)
            ticks += 1
            if ticks % 2 == 0:
                for v in plan.vehicles:
                    slot = await flight.computers[v.name].slot(v.slot)
                    if slot["state"] not in ("running", "restarting"):
                        code = (slot.get("process") or {}).get("exit_code")
                        ctx.log("control", f"{v.name}'s core exited mid-flight ({code})")
                        with contextlib.suppress(AgentError):
                            await self._world(ctx).stop()
                        final = await self._world(ctx).state()
                        return (final.get("world") or {}).get("exit_code"), (
                            f"{v.name}'s flight software exited mid-flight ({code})"
                        )
            await asyncio.sleep(1)

    async def _mirror_frames(self, ctx: RunContext) -> list[str]:
        """Copy the renderer's new frames into the run's frames; return those it did not serve."""
        target = ctx.frames_dir
        target.mkdir(parents=True, exist_ok=True)
        try:
            names = await self._render(ctx).frames()
        except AgentError:
            return []
        missing: list[str] = []
        for name in names:
            path = target / name
            if path.exists():
                continue
            try:
                data = await self._render(ctx).frame(name)
            except AgentError as exc:
                missing.append(f"{name}: {exc}")
                continue
            partial = path.with_name(f".{name}")
            partial.write_bytes(data)
            partial.rename(path)
        return missing

    async def _mirror_track(self, ctx: RunContext) -> None:
        """Append the world's new track records to the run's copy, until it has no more."""
        directory = ctx.run_dir / TRACK_DIR
        directory.mkdir(parents=True, exist_ok=True)
        for name in (HEADER_FILE, ROWS_FILE, ACCESS_FILE):
            path = directory / name
            while True:
                offset = path.stat().st_size if path.is_file() else 0
                try:
                    data = await self._world(ctx).track(name, offset)
                except AgentError:
                    return
                if not data:
                    break
                with path.open("ab") as handle:
                    handle.write(data)

    async def _mirror_device_trace(self, ctx: RunContext) -> None:
        """Append the world's new pack device trace lines to the run's copy."""
        if not any(ctx.record.devices.values()):
            return
        path = ctx.run_dir / DEVICE_TRACE_FILE
        while True:
            offset = path.stat().st_size if path.is_file() else 0
            try:
                data = await self._world(ctx).device_trace(offset)
            except AgentError:
                return
            if not data:
                return
            with path.open("ab") as handle:
                handle.write(data)

    async def _collect(
        self, ctx: RunContext, plan: RunPlan, flight: _Flight, exit_code: int | None
    ) -> str:
        """Write the flight record: logs, samples, scenario, camera stores, grade, report.json."""
        stamp = dt.datetime.now(dt.UTC)
        out = new_flight(self.settings.flights_dir, plan.stem, stamp)
        await self._mirror_track(ctx)
        if (ctx.run_dir / TRACK_DIR).is_dir():
            shutil.copytree(ctx.run_dir / TRACK_DIR, out / TRACK_DIR, dirs_exist_ok=True)
        await self.predictions(ctx)
        if (ctx.run_dir / PREDICTIONS_DIR).is_dir():
            shutil.copytree(
                ctx.run_dir / PREDICTIONS_DIR, out / PREDICTIONS_DIR, dirs_exist_ok=True
            )
        log = await self._world(ctx).full_log()
        (out / "world.log").write_text(log, encoding="utf-8")
        with contextlib.suppress(AgentError):
            (out / EVENTS_FILE).write_bytes(await self._world(ctx).events())
        with contextlib.suppress(AgentError):
            (out / SAMPLES_FILE).write_bytes(await self._world(ctx).samples())
        await self._mirror_device_trace(ctx)
        if (ctx.run_dir / DEVICE_TRACE_FILE).is_file():
            shutil.copyfile(ctx.run_dir / DEVICE_TRACE_FILE, out / DEVICE_TRACE_FILE)
        await asyncio.sleep(FOLLOW_SETTLE_S)
        split_run_log(ctx.run_dir / "run.log", out, [v.name for v in plan.vehicles])
        scenario = out / f"{plan.stem}.toml"
        shutil.copyfile(ctx.scenario_path, scenario)
        stores: list[dict[str, Any]] = []
        for store in parse_closing(log)["stores"]:
            name = Path(store["source"]).name
            try:
                data = await self._world(ctx).store(name)
            except AgentError as exc:
                stores.append({**store, "error": str(exc)})
                continue
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(out / "store", filter="data")
            files = [p for p in (out / "store" / name).rglob("*") if p.is_file()]
            stores.append(
                {
                    **store,
                    "path": str(out / "store" / name),
                    "files": len(files),
                    "bytes": sum(p.stat().st_size for p in files),
                }
            )
        for v in plan.vehicles:
            with contextlib.suppress(AgentError):
                sent = await self._link(ctx).commands(v.name)
                (out / "link").mkdir(exist_ok=True)
                (out / "link" / f"{v.name}.commands.jsonl").write_bytes(sent)
            with contextlib.suppress(AgentError, tarfile.TarError):
                data = await self._link(ctx).files(v.name)
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    tar.extractall(out / DOWNLINK_DIR / v.name, filter="data")
        world_state = await self._world(ctx).state()
        spacecraft = []
        for v in plan.vehicles:
            try:
                slot = await flight.computers[v.name].slot(v.slot)
            except AgentError as exc:
                slot = {"error": str(exc)}
            spacecraft.append({"name": v.name, **slot})
        argv = world_state.get("argv", [])
        payload = build_report(
            scenario=scenario,
            world={
                "id": ctx.record.id,
                "exit_code": exit_code,
                "finished_utc": dt.datetime.fromtimestamp(
                    world_state.get("finished") or stamp.timestamp(), dt.UTC
                ).isoformat(timespec="seconds"),
                "declared_duration": argv[argv.index("--duration") + 1]
                if "--duration" in argv
                else "",
            },
            log=log,
            stores=stores,
            spacecraft=spacecraft,
        )
        (out / "firmware.json").write_text(json.dumps(flight.stamps, indent=2), encoding="utf-8")
        if flight.renderer:
            renderer = {k: v for k, v in flight.renderer.items() if k != "port"}
            (out / "renderer.json").write_text(json.dumps(renderer, indent=2), encoding="utf-8")
        if flight.mujoco:
            (out / "mujoco.json").write_text(json.dumps(flight.mujoco, indent=2), encoding="utf-8")
        payload["simulator"] = simulator()
        payload["options"] = dataclasses.asdict(ctx.record.options)
        payload["grade"] = grade_flight(out)
        if ctx.record.repeats:
            original = self.settings.flights_dir / ctx.record.repeats
            payload["repeat"] = await asyncio.to_thread(compare, original, out)
            ctx.log("control", f"repeat {payload['repeat']['summary']}")
        write_report(out, payload)
        ctx.log("control", f"flight record: {out}")
        return str(out)

    async def _teardown(self, ctx: RunContext, flight: _Flight) -> None:
        if flight.world_started:
            with contextlib.suppress(AgentError):
                state = await self._world(ctx).state()
                if (state.get("world") or {}).get("running"):
                    await self._world(ctx).stop()
        if flight.plan is not None:
            for v in flight.plan.vehicles:
                computer = flight.computers.get(v.name)
                if computer is not None:
                    with contextlib.suppress(AgentError):
                        await computer.stop(v.slot)
        if flight.link_started:
            with contextlib.suppress(AgentError):
                await self._link(ctx).stop()
        if flight.render_started:
            with contextlib.suppress(AgentError):
                missing = await self._mirror_frames(ctx)
                if missing:
                    ctx.log(
                        "control",
                        f"{len(missing)} camera frames were not collected; first: {missing[0]}",
                    )
                await self._render(ctx).stop()
        await asyncio.sleep(1)  # let the followers read the last lines
        for task in flight.followers:
            task.cancel()
        for task in flight.followers:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for started, agent in (
            (flight.world_started, self._world(ctx)),
            (flight.link_started, self._link(ctx)),
            (flight.render_started, self._render(ctx)),
        ):
            if started:
                with contextlib.suppress(AgentError):
                    await agent.remove()


def _refusal(exc: AgentError, what: str) -> RunError:
    """A service's refusal as a run error with the same HTTP status."""
    reason = exc.detail if exc.detail else str(exc)
    error = RunBusy(f"{what}: {reason}") if exc.status == 409 else RunError(f"{what}: {reason}")
    if exc.status in (400, 404):
        error.status = exc.status
    return error
