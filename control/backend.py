"""Fly runs on the orrery services over HTTP: plan, firmware, boot, fly, collect, reset.

Control never starts or stops a container. It asks the firmware service for each
spacecraft's build, starts processes in the long-running world, link, render and
flight-computer services, watches them, and collects the flight record. Every
service returns to idle when a run ends, however it ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import io
import json
import re
import shutil
import tarfile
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
from control.config import Settings
from control.plan import PlanError, RunPlan, VehiclePlan, plan_scenario
from control.runs import BuildState, Outcome, RunBusy, RunContext, RunError, SlotMissing
from control.track import TRACK_DIR
from sim import cosmos_ground
from sim.flight_report import (
    CROSSLINK_LOG,
    build_report,
    parse_closing,
    split_run_log,
    write_report,
)
from sim.grading import grade_flight
from sim.playback import DOWNLINK_DIR
from sim.run_control import EVENTS_FILE
from sim.samples import SAMPLES_FILE
from sim.track import ACCESS_FILE, HEADER_FILE, ROWS_FILE

#: Wall seconds the log followers get to read the last lines before the record is written.
FOLLOW_SETTLE_S = 1.0
#: How long a core may take to report its scenario startup table and ground ports.
BOOT_TIMEOUT = 120
#: How long boot waits for COSMOS to serve the run's targets before flying without them.
GROUND_WAIT_S = 300.0
_TABLE = re.compile(r"startup table: scenario table")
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
    computers: dict[str, FlightComputer] = field(default_factory=dict)
    world_started: bool = False
    link_started: bool = False
    render_started: bool = False
    followers: list[asyncio.Task[None]] = field(default_factory=list)
    #: Lines of the world's events file already acted on.
    events_seen: int = 0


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
        self._flights: dict[str, _Flight] = {}

    # ---- readiness -------------------------------------------------------------------

    async def preflight(self) -> None:
        """Refuse a run when the world is busy or no flight computer answers."""
        try:
            health = await self.world.health()
        except AgentError as exc:
            raise RunError(f"the world service does not answer: {exc}") from exc
        if health.get("flying"):
            raise RunBusy("the world is flying a run control did not start; reset the services")
        if not await self.fleet.discover():
            raise RunError(
                "no flight computer answers: " + "; ".join(self.fleet.unreachable.values())
            )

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
        """Return every service to idle: stop the world, every core and the renderer."""
        notes: list[str] = []
        with contextlib.suppress(AgentError):
            await self.world.stop()
            notes.append("world stopped")
        with contextlib.suppress(AgentError):
            await self.link.stop()
            notes.append("links stopped")
        for computer in await self.fleet.discover():
            for slot in range(computer.first, computer.last + 1):
                with contextlib.suppress(AgentError):
                    await computer.stop(slot)
            notes.append(f"slots {computer.first}-{computer.last} stopped")
        with contextlib.suppress(AgentError):
            await self.render.stop()
            notes.append("renderer stopped")
        return 0, "\n".join(notes)

    # ---- one run ---------------------------------------------------------------------

    async def fly(self, ctx: RunContext) -> Outcome:
        """Plan, build, boot, fly and collect one run; always leave the services idle."""
        flight = _Flight()
        self._flights[ctx.record.id] = flight
        try:
            plan = self._plan(ctx)
            flight.plan = plan
            await self._place(ctx, plan, flight)
            ground = asyncio.create_task(self._ground(ctx))
            ctx.phase("building")
            await self._build_all(ctx, plan, flight)
            self._check_stop(ctx)
            await self._await_ground(ctx, ground)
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
                await self.world.stop()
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
            return await self.world.control(command)
        except AgentError as exc:
            raise RunError(f"the world refused {command.get('kind')}: {exc}") from exc

    def apps(self, ctx: RunContext) -> dict[str, list[str]]:
        """Return each spacecraft's cFS apps for a run that has been planned."""
        flight = self._flights.get(ctx.record.id)
        if flight is None or flight.plan is None:
            return {}
        return {v.name: list(v.apps) for v in flight.plan.vehicles}

    async def timeline(self, ctx: RunContext) -> bytes:
        """Return the flying world's applied commands, one JSON line each."""
        flight = self._flights.get(ctx.record.id)
        if flight is None or not flight.world_started:
            return b""
        try:
            return await self.world.events()
        except AgentError:
            return b""

    async def _act_on_events(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        """Carry out the timeline entries control owns: a reset restarts the core.

        The reset type and its cause reach the core as cFE's reset type and subtype: a
        watchdog's reset is a processor reset with subtype HW_WATCHDOG.
        """
        try:
            raw = await self.world.events()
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

    async def _ground(self, ctx: RunContext) -> None:
        """Make COSMOS serve the run's targets; a run without COSMOS flies all the same."""
        if not self.settings.cosmos_url:
            ctx.ground({"state": "off", "detail": "no COSMOS address configured"})
            return
        ctx.ground({"state": "preparing"})
        ready = await asyncio.to_thread(
            cosmos_ground.prepare,
            ctx.scenario_path,
            lambda line: ctx.log("cosmos", line),
            ctx.run_dir,
            truth=ctx.record.options.cosmos_truth,
        )
        ctx.ground(ready.to_json())
        if ready.state == "ready":
            done = "installed" if ready.installed else "already served"
            ctx.log(
                "cosmos",
                f"COSMOS ready: {ready.plugin} {done} in {ready.seconds} s,"
                f" {len(ready.targets)} targets, {ready.cleared} stale limits cleared,"
                f" {ready.canceled} open CFDP transactions canceled",
            )
        else:
            ctx.log("cosmos", f"COSMOS not prepared ({ready.state}): {ready.detail}")

    async def _await_ground(self, ctx: RunContext, ground: asyncio.Task[None]) -> None:
        """Wait a bounded time for COSMOS before boot; a slow install finishes in flight."""
        done, _ = await asyncio.wait({ground}, timeout=GROUND_WAIT_S)
        if ground in done:
            if ground.exception() is not None:
                ctx.log("cosmos", f"COSMOS preparation failed: {ground.exception()}")
                ctx.ground({"state": "failed", "detail": str(ground.exception())})
            return
        ctx.log("cosmos", f"COSMOS not ready after {GROUND_WAIT_S:.0f} s; booting without it")

    def _plan(self, ctx: RunContext) -> RunPlan:
        plan = plan_scenario(ctx.scenario_path)
        for v in plan.vehicles:
            ctx.log(
                "control",
                f"{v.name}: slot {v.slot}, downlink :{v.ports.downlink}"
                f" uplink :{v.ports.uplink}, apps {' '.join(v.apps)}",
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

    async def _build_all(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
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
        """Have the firmware service build every spacecraft's firmware; return the stamps."""
        results = await asyncio.gather(
            *(self._build(log, v, plan.store_header, stopping, progress) for v in plan.vehicles),
            return_exceptions=True,
        )
        stamps: dict[str, str] = {}
        for v, result in zip(plan.vehicles, results, strict=True):
            if isinstance(result, BaseException):
                raise result
            stamps[v.name] = result
        return stamps

    async def _build(
        self,
        log: Callable[[str], None],
        v: VehiclePlan,
        store_header: str,
        stopping: asyncio.Event | None,
        progress: Callable[[str, BuildState], None],
    ) -> str:
        try:
            job = await self.firmware.build(v.name, v.applist, store_header, v.tables_header)
        except Exception:
            progress(v.name, "failed")
            raise
        stamp = str(job["stamp"])
        if job["state"] == "ready":
            progress(v.name, "stored")
            log(f"{v.name}: firmware {stamp[:12]} is in the store")
            return stamp
        state: BuildState = "building" if job["state"] == "building" else "queued"
        progress(v.name, state)
        log(f"{v.name}: {state} firmware {stamp[:12]}")
        follower = asyncio.create_task(
            follow_lines(
                self.client, self.firmware.log_url(job["id"]), lambda line: log(f"{v.name}: {line}")
            )
        )
        try:
            while job["state"] in ("queued", "building"):
                if stopping is not None and stopping.is_set():
                    raise _Stopped
                await asyncio.sleep(1)
                job = await self.firmware.job(job["id"])
                if job["state"] == "building":
                    progress(v.name, "building")
        finally:
            follower.cancel()
        if job["state"] != "ready":
            progress(v.name, "failed")
            raise Failed(f"{v.name}: firmware build failed: {job.get('error')}")
        progress(v.name, "built")
        log(f"{v.name}: firmware {stamp[:12]} built")
        return stamp

    def _follow(self, ctx: RunContext, flight: _Flight, url: str, source: str) -> None:
        flight.followers.append(
            asyncio.create_task(follow_lines(self.client, url, lambda line: ctx.log(source, line)))
        )

    async def _boot(self, ctx: RunContext, plan: RunPlan, flight: _Flight) -> None:
        renderer: dict[str, Any] | None = None
        if plan.cameras:
            state = await self.render.start()
            flight.render_started = True
            renderer = state.get("record") or {}
            self._follow(ctx, flight, self.render.log_url(), "render")
            ctx.log("control", f"renderer up ({renderer.get('version', '?')})")
        self._check_stop(ctx)
        await self.link.start(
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
                ],
                "crosslinks": [
                    {"index": x.index, "name": x.name, "tx": x.tx_instance, "rx": x.rx_instance}
                    for x in plan.crosslinks
                ],
            }
        )
        flight.link_started = True
        for v in plan.vehicles:
            self._follow(ctx, flight, self.link.log_url(v.name), f"link-{v.name}")
        if plan.crosslinks:
            self._follow(ctx, flight, self.link.crosslink_log_url(), CROSSLINK_LOG)
        options = ctx.record.options
        await self.world.start(
            {
                "stem": plan.stem,
                "scenario": ctx.scenario_path.read_text(encoding="utf-8"),
                "vehicles": [{"name": v.name, "instance": v.slot} for v in plan.vehicles],
                "duration": options.duration,
                "pace": options.pace,
                "renderer": renderer,
                "render_host": self.settings.render_host if plan.cameras else "",
                "link_host": self.settings.link_host,
                **plan.world_options,
                **options.equipment,
            }
        )
        flight.world_started = True
        self._follow(ctx, flight, self.world.log_url(), "world")
        for v in plan.vehicles:
            self._check_stop(ctx)
            computer = flight.computers[v.name]
            await computer.start(
                v.slot,
                {
                    "vehicle": v.name,
                    "stamp": flight.stamps[v.name],
                    "startup_table": v.startup_table,
                    "env": v.core_env(self.settings.world_host),
                },
            )
            self._follow(ctx, flight, computer.log_url(v.slot), v.name)
        await asyncio.gather(*(self._await_boot(ctx, v, flight) for v in plan.vehicles))
        ctx.log("control", f"world up ({len(plan.vehicles)} spacecraft)")

    async def _await_boot(self, ctx: RunContext, v: VehiclePlan, flight: _Flight) -> None:
        computer = flight.computers[v.name]
        ports = re.compile(
            rf"gs_tcp downlink :{v.ports.radio_downlink} uplink :{v.ports.radio_uplink}"
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + BOOT_TIMEOUT
        while True:
            self._check_stop(ctx)
            got = await self.client.get(computer.log_url(v.slot), params={"since": 0}, timeout=10)
            lines = got.json().get("lines", [])
            text = "\n".join(lines)
            if _TABLE.search(text) and ports.search(text):
                return
            state = await computer.slot(v.slot)
            if state["state"] != "running":
                code = (state.get("process") or {}).get("exit_code")
                raise Failed(
                    f"{v.name}'s core exited during boot ({code}): " + " | ".join(lines[-3:])
                )
            if loop.time() > deadline:
                raise Failed(
                    f"{v.name} did not report its scenario startup table and ports"
                    f" :{v.ports.radio_downlink}/:{v.ports.radio_uplink} within {BOOT_TIMEOUT} s"
                )
            await asyncio.sleep(0.5)

    async def _fly(
        self, ctx: RunContext, plan: RunPlan, flight: _Flight
    ) -> tuple[int | None, str | None]:
        """Watch the run until the world exits; fail it when a core dies first."""
        ticks = 0
        while True:
            state = await self.world.state()
            world = state.get("world") or {}
            if not world.get("running"):
                return world.get("exit_code"), None
            ctx.link_delays(state.get("link_delays") or {})
            if plan.cameras:
                await self._mirror_frames(ctx)
            await self._mirror_track(ctx)
            await self._act_on_events(ctx, plan, flight)
            ticks += 1
            if ticks % 2 == 0:
                for v in plan.vehicles:
                    slot = await flight.computers[v.name].slot(v.slot)
                    if slot["state"] not in ("running", "restarting"):
                        code = (slot.get("process") or {}).get("exit_code")
                        ctx.log("control", f"{v.name}'s core exited mid-flight ({code})")
                        with contextlib.suppress(AgentError):
                            await self.world.stop()
                        final = await self.world.state()
                        return (final.get("world") or {}).get("exit_code"), (
                            f"{v.name}'s flight software exited mid-flight ({code})"
                        )
            await asyncio.sleep(1)

    async def _mirror_frames(self, ctx: RunContext) -> None:
        """Copy frames the renderer has dumped since the last look into the run's frames."""
        target = ctx.frames_dir
        target.mkdir(parents=True, exist_ok=True)
        try:
            names = await self.render.frames()
        except AgentError:
            return
        for name in names:
            path = target / name
            if path.exists():
                continue
            try:
                data = await self.render.frame(name)
            except AgentError:
                continue
            partial = path.with_name(f".{name}")
            partial.write_bytes(data)
            partial.rename(path)

    async def _mirror_track(self, ctx: RunContext) -> None:
        """Append the world's new track records to the run's copy, until it has no more."""
        directory = ctx.run_dir / TRACK_DIR
        directory.mkdir(parents=True, exist_ok=True)
        for name in (HEADER_FILE, ROWS_FILE, ACCESS_FILE):
            path = directory / name
            while True:
                offset = path.stat().st_size if path.is_file() else 0
                try:
                    data = await self.world.track(name, offset)
                except AgentError:
                    return
                if not data:
                    break
                with path.open("ab") as handle:
                    handle.write(data)

    async def _collect(
        self, ctx: RunContext, plan: RunPlan, flight: _Flight, exit_code: int | None
    ) -> str:
        """Write the flight record: logs, samples, scenario, camera stores, grade, report.json."""
        stamp = dt.datetime.now(dt.UTC)
        out = self.settings.flights_dir / f"{plan.stem}-{stamp:%Y%m%dT%H%M%SZ}"
        out.mkdir(parents=True, exist_ok=True)
        await self._mirror_track(ctx)
        if (ctx.run_dir / TRACK_DIR).is_dir():
            shutil.copytree(ctx.run_dir / TRACK_DIR, out / TRACK_DIR, dirs_exist_ok=True)
        log = await self.world.full_log()
        (out / "world.log").write_text(log, encoding="utf-8")
        with contextlib.suppress(AgentError):
            (out / EVENTS_FILE).write_bytes(await self.world.events())
        with contextlib.suppress(AgentError):
            (out / SAMPLES_FILE).write_bytes(await self.world.samples())
        await asyncio.sleep(FOLLOW_SETTLE_S)
        split_run_log(ctx.run_dir / "run.log", out, [v.name for v in plan.vehicles])
        scenario = out / f"{plan.stem}.toml"
        shutil.copyfile(ctx.scenario_path, scenario)
        stores: list[dict[str, Any]] = []
        for store in parse_closing(log)["stores"]:
            name = Path(store["source"]).name
            try:
                data = await self.world.store(name)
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
            with contextlib.suppress(AgentError, tarfile.TarError):
                data = await self.link.files(v.name)
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    tar.extractall(out / DOWNLINK_DIR / v.name, filter="data")
        world_state = await self.world.state()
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
        payload["grade"] = grade_flight(out)
        write_report(out, payload)
        ctx.log("control", f"flight record: {out}")
        return str(out)

    async def _teardown(self, ctx: RunContext, flight: _Flight) -> None:
        if flight.world_started:
            with contextlib.suppress(AgentError):
                state = await self.world.state()
                if (state.get("world") or {}).get("running"):
                    await self.world.stop()
        if flight.plan is not None:
            for v in flight.plan.vehicles:
                computer = flight.computers.get(v.name)
                if computer is not None:
                    with contextlib.suppress(AgentError):
                        await computer.stop(v.slot)
        if flight.link_started:
            with contextlib.suppress(AgentError):
                await self.link.stop()
        if flight.render_started:
            with contextlib.suppress(AgentError):
                await self._mirror_frames(ctx)
                await self.render.stop()
        await asyncio.sleep(1)  # let the followers read the last lines
        for task in flight.followers:
            task.cancel()
        for task in flight.followers:
            with contextlib.suppress(asyncio.CancelledError):
                await task
