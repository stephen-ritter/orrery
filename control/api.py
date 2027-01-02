"""The control API: start, watch and stop runs; read flight records; check the services.

Clients send scenario text, not paths: control flies a snapshot of exactly what it was
given. Routes live under ``/api`` so the console can forward them unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import tempfile
import tomllib
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from auth.api import ANY_ROLE, Auth, install, loopback_or, require
from auth.tokens import Principal
from control import crew as crews
from control.agents import AgentError
from control.archive import (
    FLIGHT_NAME,
    MAX_UPLOAD_BYTES,
    ArchiveError,
    import_flight,
    write_archive,
)
from control.backend import ServicesBackend
from control.builds import Builds
from control.config import Settings
from control.device_trace import KINDS as TRACE_KINDS
from control.device_trace import PAGE as TRACE_PAGE
from control.device_trace import trace_page
from control.events import Channel, Event
from control.frames import dump_frames, resolve_frame, store_frames
from control.packs import PackStoreError
from control.plan import PlanError, RunPlan, plan_scenario, summarize
from control.predictions import TRACK_KEY
from control.predictions import directory as prediction_dir
from control.repeat import RepeatError, plan_repeat
from control.runs import RunError, RunManager, RunOptions, read_flight_summary, strip_ansi
from control.slots import UnknownReservation
from control.track import (
    Follow,
    TrackData,
    TrackError,
    access_events,
    has_track,
    open_track,
    path_arrays,
    path_bytes,
    rows_bytes,
)
from packs.manifest import cosmos_target
from sim import ground_commands
from sim.debrief import flight_timeline
from sim.faults import catalogue_json
from sim.grading import grade_flight
from sim.maneuvers import MAX_MANEUVERS
from sim.pack_devices import TRACE_FILE as DEVICE_TRACE_FILE
from sim.playback import recorded, summary
from sim.predict import MAX_HORIZON_S
from sim.route import Route
from sim.spread import MAX_COPIES, MIN_COPIES

_FLIGHT = FLIGHT_NAME
STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
OBSERVER = require("observer")
AUTHOR = require("author")
INSTRUCTOR = require("instructor")
ADMIN = require("admin")
SIGNED_IN = require(*ANY_ROLE)


class RunBody(BaseModel):
    """Fly scenario text as ``<stem>.toml``."""

    scenario_id: str = Field(description="where the text came from, e.g. 'examples/pair_ops'")
    stem: str
    text: str
    duration: float | None = Field(default=None, gt=0)
    run_until_stopped: bool = False
    pace: float | None = Field(default=1.0, gt=0, le=1000, description="None runs unpaced")
    firmware: dict[str, Any] | None = Field(default=None, description="the caller's prediction")
    equipment: EquipmentOptions | None = None
    crew: dict[str, list[str]] = Field(
        default_factory=dict, description="user name to spacecraft; [] is every spacecraft"
    )
    reservation: str | None = Field(
        default=None, description="fly in these reserved slots; the first free block if none"
    )
    plan: str | None = Field(
        default=None, description="a plan made on this text before launch, to fly from the start"
    )


class DraftBody(BaseModel):
    """Open scenario text for planning before launch."""

    scenario_id: str = Field(description="where the text came from, e.g. 'examples/pair_ops'")
    stem: str
    text: str


class RepeatBody(BaseModel):
    """Fly a flight record again with every command on its recorded tick."""

    pace: float | None = Field(default=None, gt=0, le=1000, description="None runs unpaced")
    reservation: str | None = Field(
        default=None, description="fly in these reserved slots; the first free block if none"
    )


class ReserveBody(BaseModel):
    """Hold flight slots for a scenario's spacecraft, in block order."""

    stem: str
    vehicles: list[str] = Field(min_length=1)


class CrewBody(BaseModel):
    """A run's crew: user name to the spacecraft they fly; [] is every spacecraft."""

    crew: dict[str, list[str]]


class EquipmentOptions(BaseModel):
    """Equipment-handshake tests: what the world declares, hides or claims as the registry."""

    equipment_declare: list[str] = []
    equipment_hide: list[str] = []
    equipment_declare_id: list[str] = []
    equipment_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{1,64}$")


class ContactBody(BaseModel):
    """Set a spacecraft's link mode at the next tick; ``enforce`` follows ground access."""

    vehicle: str = "all"
    state: Literal["enforce", "force-link", "outage", "uplink-loss", "downlink-loss"]
    note: str = ""


class CrosslinkBody(BaseModel):
    """Set a crosslink's mode at the next tick; ``enforce`` follows range and line of sight."""

    link: str
    state: Literal["enforce", "force-link", "outage"]
    note: str = ""


class DelayBody(BaseModel):
    """Override a spacecraft's one-way link delay: a fixed delay, a light-time scale, or neither.

    Neither returns the link to its light time; a scale of 0 turns the delay off.
    """

    vehicle: str = "all"
    fixed_s: float | None = Field(default=None, ge=0, le=3600)
    scale: float | None = Field(default=None, ge=0, le=3600)


class ManeuverBody(BaseModel):
    """One planned Δv (``sim/maneuvers.py``): run time, vector [m/s], frame and method."""

    model_config = ConfigDict(extra="forbid")

    spacecraft: str
    t: float
    dv_mps: list[float] = Field(min_length=3, max_length=3)
    frame: Literal["ric", "inertial"] = "ric"
    method: Literal["impulse", "thrusters", "point"] = "impulse"


class PredictBody(BaseModel):
    """Look ahead ``horizon_s`` seconds, one track row per ``sample_s``.

    From the run's next tick, or from an earlier prediction's snapshot (``from``); with
    ``maneuvers`` the copy flies that plan, with ``route`` one worked out to reach its goals.
    """

    model_config = ConfigDict(populate_by_name=True)

    horizon_s: float = Field(gt=0, le=MAX_HORIZON_S)
    sample_s: float = Field(1.0, gt=0, le=600)
    from_: str | None = Field(None, alias="from", pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    maneuvers: list[ManeuverBody] = Field(default_factory=list, max_length=MAX_MANEUVERS)
    route: Route | None = None
    start: Literal["truth", "estimate"] | None = None


class CallBody(BaseModel):
    """The call at a route's hold: ``go`` sends the burns after it, ``no-go`` drops them."""

    call: Literal["go", "no-go"]


class AbortBody(BaseModel):
    """The spacecraft that retreats; every plan's burns are dropped."""

    vehicle: str


class SpreadBody(BaseModel):
    """Fly ``copies`` copies of a prediction, their errors drawn from ``seed``."""

    copies: int = Field(100, ge=MIN_COPIES, le=MAX_COPIES)
    seed: int = Field(0, ge=0)


class PaceBody(BaseModel):
    """Set the world's pace in simulated seconds per wall second; None runs unpaced."""

    pace: float | None = Field(gt=0, le=1000)


def _equipment(options: EquipmentOptions | None) -> dict[str, Any]:
    return options.model_dump(exclude_defaults=True) if options else {}


#: Maps a channel event to the (kind, data) a client receives, or None to withhold it.
Shape = Callable[[Event], tuple[str, dict[str, Any]] | None]


def _as_is(event: Event) -> tuple[str, dict[str, Any]]:
    return event.kind, event.data


async def _sse(
    channel: Channel,
    since: int,
    request: Request,
    keep_alive_s: float = 15.0,
    shape: Shape = _as_is,
) -> AsyncIterator[str]:
    stream = channel.subscribe(since)
    yield "retry: 2000\n\n"
    # The pending read outlives each keep-alive: cancelling it would close the subscription.
    pending: asyncio.Future[Any] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(anext(stream))
            done, _ = await asyncio.wait({pending}, timeout=keep_alive_s)
            if not done:
                if await request.is_disconnected():
                    return
                yield ": keep-alive\n\n"
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                yield "event: end\ndata: {}\n\n"
                return
            pending = None
            shaped = shape(event)
            if shaped is None:
                continue
            kind, data = shaped
            payload = json.dumps(data, separators=(",", ":"))
            yield f"id: {event.seq}\nevent: {kind}\ndata: {payload}\n\n"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        await stream.aclose()


def _device_trace_route(app: FastAPI, prefix: str, base: Callable[[str], Path]) -> None:
    """The pack device trace route at ``prefix``, reading the trace under ``base(key)``."""

    @app.get(prefix, dependencies=[OBSERVER])
    def device_trace(
        key: str,
        vehicle: str | None = None,
        device: str | None = None,
        kind: str | None = None,
        faulted: bool = False,
        after: int = Query(0, ge=0),
        limit: int = Query(TRACE_PAGE, ge=1, le=TRACE_PAGE),
    ) -> dict[str, Any]:
        if kind is not None and kind not in TRACE_KINDS:
            raise HTTPException(422, f"kind is one of {', '.join(sorted(TRACE_KINDS))}")
        path = base(key) / DEVICE_TRACE_FILE
        if not path.is_file():
            raise HTTPException(404, "no device trace recorded")
        return trace_page(
            path,
            vehicle=vehicle,
            device=device,
            kind=kind,
            faulted=faulted,
            after=after,
            limit=limit,
        )


def _track_routes(
    app: FastAPI, prefix: str, base: Callable[[str], Path], live: Callable[[str], bool]
) -> None:
    """The track routes under ``prefix``, reading the track recorded under ``base(key)``."""

    def load(key: str) -> TrackData:
        track = open_track(base(key))
        if track is None:
            raise HTTPException(404, "no track recorded")
        return track

    @app.get(prefix, dependencies=[OBSERVER])
    def summary(key: str) -> dict[str, Any]:
        track = open_track(base(key))
        if track is None:
            return {"header": None, "span": None, "rows": 0, "live": live(key)}
        return {**track.summary(), "live": live(key)}

    @app.get(prefix + "/rows", dependencies=[OBSERVER])
    def rows(key: str, since: float | None = None, until: float | None = None) -> Response:
        body, count = rows_bytes(load(key), since, until)
        return Response(body, media_type="application/octet-stream", headers={"X-Rows": str(count)})

    @app.get(prefix + "/access", dependencies=[OBSERVER])
    def access(key: str, since: float | None = None, until: float | None = None) -> dict[str, Any]:
        return {"events": access_events(load(key), since, until)}

    @app.get(prefix + "/path", dependencies=[OBSERVER])
    def path(
        key: str,
        frame: str = "inertial",
        ref: int = 0,
        since: float | None = None,
        until: float | None = None,
        tol: float = Query(0.0, ge=0),
        angle: float = Query(0.0, ge=0),
        eye: str | None = None,
        craft: str | None = None,
        follow: int | None = None,
        offset: str | None = None,
        follow_since: float | None = None,
        follow_until: float | None = None,
    ) -> Response:
        try:
            at = np.array([float(x) for x in eye.split(",")]) if eye else None
            shift = np.array([float(x) for x in offset.split(",")]) if offset else None
            chosen = [int(x) for x in craft.split(",") if x] if craft is not None else None
        except ValueError as exc:
            raise HTTPException(
                422, "eye and offset are x,y,z; craft is a list of indices"
            ) from exc
        if (at is not None and at.shape != (3,)) or (shift is not None and shift.shape != (3,)):
            raise HTTPException(422, "eye and offset are x,y,z")
        if tol <= 0 and (angle <= 0 or at is None):
            raise HTTPException(422, "give tol, or angle with eye")
        moving = None
        if follow is not None:
            if shift is None or follow_since is None or follow_until is None:
                raise HTTPException(422, "follow needs offset, follow_since and follow_until")
            moving = Follow(follow, shift, follow_since, follow_until)
        try:
            data = load(key)
            paths = path_arrays(data, frame, ref, since, until, tol, angle, at, chosen, moving)
        except TrackError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(path_bytes(paths), media_type="application/octet-stream")


def _sse_response(
    channel: Channel, since: int, request: Request, shape: Shape = _as_is
) -> StreamingResponse:
    return StreamingResponse(
        _sse(channel, since, request, shape=shape),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def create_app(
    settings: Settings | None = None,
    backend: ServicesBackend | None = None,
    auth: Auth | None = None,
) -> FastAPI:
    """Build the control application over ``backend`` (the services, by default)."""
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    services = backend if backend is not None else ServicesBackend(settings)
    runs = RunManager(settings, services)
    builds = Builds(lambda plan, log, progress: services.build(plan, log, progress=progress))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        yield
        await runs.shutdown()
        await app.state.models_client.aclose()
        await app.state.mujoco_client.aclose()

    app = FastAPI(title="orrery control", lifespan=lifespan)
    install(app, auth=auth)
    app.state.settings = settings
    app.state.runs = runs
    app.state.models_client = httpx.AsyncClient(base_url=settings.render_url, timeout=120)
    app.state.mujoco_client = httpx.AsyncClient(base_url=settings.world_url, timeout=180)

    @app.exception_handler(RunError)
    async def _run_error(_request: Request, exc: RunError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/health", dependencies=[loopback_or(*ANY_ROLE)])
    def health() -> dict[str, Any]:
        return {"ok": True, "service": "control", "backend": services.name}

    # ---- the spacecraft model store, kept by the render service ----------------------

    async def relay_models(request: Request, path: str) -> Response:
        """Pass a model request to the render service and return its answer."""
        client: httpx.AsyncClient = app.state.models_client
        try:
            answer = await client.request(request.method, path, content=await request.body())
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"the render service does not answer: {exc}") from exc
        kind = answer.headers.get("content-type", "application/json")
        if kind.startswith("application/json") and answer.status_code >= 400:
            detail = answer.json().get("error", answer.text)
            return JSONResponse({"detail": detail}, status_code=answer.status_code)
        return Response(answer.content, status_code=answer.status_code, media_type=kind)

    @app.get("/api/models", dependencies=[OBSERVER])
    async def list_models(request: Request) -> Response:
        return await relay_models(request, "/models")

    @app.get("/api/models/{rest:path}", dependencies=[OBSERVER])
    async def read_model(request: Request, rest: str) -> Response:
        return await relay_models(request, f"/models/{rest}")

    @app.api_route("/api/models/{name}", methods=["PUT", "DELETE"], dependencies=[AUTHOR])
    async def change_model(request: Request, name: str) -> Response:
        return await relay_models(request, f"/models/{name}")

    # ---- the MuJoCo model library, kept by the world service --------------------------

    async def relay_mujoco(request: Request, path: str) -> Response:
        """Pass a MuJoCo model request to the world service and return its answer."""
        client: httpx.AsyncClient = app.state.mujoco_client
        try:
            answer = await client.request(request.method, path, content=await request.body())
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"the world service does not answer: {exc}") from exc
        kind = answer.headers.get("content-type", "application/json")
        if kind.startswith("application/json") and answer.status_code >= 400:
            detail = answer.json().get("error", answer.text)
            return JSONResponse({"detail": detail}, status_code=answer.status_code)
        return Response(answer.content, status_code=answer.status_code, media_type=kind)

    @app.get("/api/mujoco", dependencies=[OBSERVER])
    async def list_mujoco(request: Request) -> Response:
        return await relay_mujoco(request, "/mujoco")

    @app.get("/api/mujoco/{rest:path}", dependencies=[OBSERVER])
    async def read_mujoco(request: Request, rest: str) -> Response:
        return await relay_mujoco(request, f"/mujoco/{rest}")

    @app.api_route("/api/mujoco/{name}", methods=["PUT", "DELETE"], dependencies=[AUTHOR])
    async def change_mujoco(request: Request, name: str) -> Response:
        return await relay_mujoco(request, f"/mujoco/{name}")

    # ---- mission packs: control keeps each and gives the services their parts ---------

    @app.exception_handler(PackStoreError)
    async def _pack_error(_request: Request, exc: PackStoreError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/packs", dependencies=[OBSERVER])
    def list_packs() -> dict[str, Any]:
        return {"packs": [r.describe() for r in services.packs.records()]}

    @app.get("/api/packs/{ref}", dependencies=[OBSERVER])
    def read_pack(ref: str) -> dict[str, Any]:
        record = services.packs.get(ref)
        pack = services.packs.pack(ref)
        return {
            **record.describe(),
            "mapping": pack.link_map,
            "warnings": pack.warnings,
        }

    @app.get("/api/packs/{ref}/ground", dependencies=[OBSERVER])
    def read_pack_ground(ref: str) -> dict[str, Any]:
        found = cosmos_target(services.packs.pack(ref).files)
        if found is None:
            raise HTTPException(404, f"{ref} has no COSMOS target")
        name, files = found
        return {
            "target": name,
            "files": {rel: base64.b64encode(data).decode() for rel, data in files.items()},
        }

    @app.put("/api/packs")
    async def install_pack(request: Request, caller: Principal | None = ADMIN) -> dict[str, Any]:
        body = await request.body()
        if not body:
            raise HTTPException(400, "send the pack zip as the request body")
        actor = caller.actor if caller else "local"
        record = await services.packs.install(body, services.pack_services, actor)
        return record.describe()

    @app.delete("/api/packs/{ref}", dependencies=[ADMIN])
    async def remove_pack(ref: str) -> dict[str, Any]:
        await services.packs.remove(ref, services.pack_services)
        return {"removed": ref}

    # ---- runs ----------------------------------------------------------------------

    @app.get("/api/runs", dependencies=[OBSERVER])
    def list_runs() -> dict[str, Any]:
        return {"runs": [r.to_json() for r in runs.records()]}

    @app.post("/api/runs", status_code=201, dependencies=[INSTRUCTOR])
    async def start_run(body: RunBody) -> dict[str, Any]:
        if not STEM.match(body.stem):
            raise HTTPException(422, f"{body.stem!r} is not a scenario stem")
        try:
            tomllib.loads(body.text)
        except tomllib.TOMLDecodeError as exc:
            raise HTTPException(422, f"the TOML does not parse: {exc}") from exc
        summary = summarize(body.text)
        duration = None if body.run_until_stopped else (body.duration or summary.get("duration"))
        if duration is None and not body.run_until_stopped:
            raise HTTPException(422, "give a duration, or run until stopped")
        record = await runs.start(
            scenario_id=body.scenario_id,
            stem=body.stem,
            text=body.text,
            summary=summary,
            options=RunOptions(
                duration=float(duration) if duration is not None else None,
                pace=body.pace,
                equipment=_equipment(body.equipment),
            ),
            firmware=body.firmware,
            crew=body.crew,
            reservation=body.reservation,
            plan=body.plan,
        )
        return record.to_json()

    # ---- flight slots and ground ports ---------------------------------------------

    @app.post("/api/reservations", status_code=201, dependencies=[INSTRUCTOR])
    async def reserve(body: ReserveBody) -> dict[str, Any]:
        """Hold consecutive flight slots, and so ground ports, for a scenario about to fly."""
        if not STEM.match(body.stem):
            raise HTTPException(422, f"{body.stem!r} is not a scenario stem")
        return (await runs.reserve(body.stem, body.vehicles)).to_json()

    @app.put("/api/reservations/{reservation_id}", dependencies=[INSTRUCTOR])
    def renew(reservation_id: str) -> dict[str, Any]:
        """Hold a reservation's slots for another 30 minutes."""
        try:
            return runs.slots.renew(reservation_id).to_json()
        except UnknownReservation as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.delete("/api/reservations/{reservation_id}", status_code=204, dependencies=[INSTRUCTOR])
    def release(reservation_id: str) -> Response:
        runs.slots.release(reservation_id)
        return Response(status_code=204)

    @app.get("/api/ports", dependencies=[OBSERVER])
    async def ground_ports() -> dict[str, Any]:
        """Every flight slot with its ground ports and what holds it."""
        return {"slots": await runs.slot_table()}

    @app.get("/api/runs/{run_id}", dependencies=[OBSERVER])
    def get_run(run_id: str) -> dict[str, Any]:
        return runs.get(run_id).to_json()

    @app.post("/api/runs/{run_id}/stop", dependencies=[INSTRUCTOR])
    async def stop_run(run_id: str) -> dict[str, Any]:
        return (await runs.stop(run_id)).to_json()

    @app.put("/api/runs/{run_id}/crew", dependencies=[INSTRUCTOR])
    def set_crew(run_id: str, body: CrewBody) -> dict[str, Any]:
        """Replace who flies the run and which spacecraft each crew member sees."""
        return runs.set_crew(run_id, body.crew).to_json()

    @app.post("/api/runs/{run_id}/contact", dependencies=[INSTRUCTOR])
    async def contact(run_id: str, body: ContactBody) -> dict[str, Any]:
        names = await runs.contact(run_id, body.vehicle, body.state, body.note)
        return {"vehicles": names, "state": body.state}

    @app.post("/api/runs/{run_id}/crosslink", dependencies=[INSTRUCTOR])
    async def crosslink(run_id: str, body: CrosslinkBody) -> dict[str, Any]:
        command = {"kind": "crosslink", "link": body.link, "mode": body.state, "note": body.note}
        reply = await runs.inject(run_id, command)
        return {"link": reply.get("link", body.link), "state": body.state}

    @app.post("/api/runs/{run_id}/delay", dependencies=[INSTRUCTOR])
    async def delay(run_id: str, body: DelayBody) -> dict[str, Any]:
        command = {"kind": "delay", **body.model_dump(exclude_none=True)}
        reply = await runs.inject(run_id, command)
        return {"vehicles": reply.get("vehicles", []), **body.model_dump(exclude_none=True)}

    @app.post("/api/runs/{run_id}/inject", dependencies=[INSTRUCTOR])
    async def inject(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Apply a fault, clear, link, note or uplink command at the run's next tick.

        ``later`` sets one for a later time and ``cancel`` drops it before it fires.
        """
        return await runs.inject(run_id, body)

    @app.get("/api/runs/{run_id}/timeline", dependencies=[OBSERVER])
    async def timeline(run_id: str) -> dict[str, Any]:
        """Return the commands applied to the run, with ticks, and its scheduled events."""
        return await runs.timeline(run_id)

    @app.get("/api/runs/{run_id}/components", dependencies=[OBSERVER])
    def components(run_id: str) -> dict[str, Any]:
        """Return each spacecraft's faultable components and its cFS apps."""
        return {
            "vehicles": catalogue_json(runs.components(run_id)),
            "apps": runs.apps(run_id),
        }

    @app.get("/api/runs/{run_id}/commands", dependencies=[INSTRUCTOR])
    def commands(run_id: str) -> dict[str, Any]:
        """Return the ground commands each spacecraft takes; none for one that flies a pack."""
        runs.get(run_id)
        if not ground_commands.available():
            return {"vehicles": {}}
        flown = runs.apps(run_id)
        return {
            "vehicles": {
                name: ground_commands.for_apps(apps) if apps else [] for name, apps in flown.items()
            }
        }

    @app.post("/api/runs/{run_id}/pause", dependencies=[INSTRUCTOR])
    async def pause_run(run_id: str) -> dict[str, Any]:
        return (await runs.control(run_id, {"kind": "pause"})).to_json()

    @app.post("/api/runs/{run_id}/resume", dependencies=[INSTRUCTOR])
    async def resume_run(run_id: str) -> dict[str, Any]:
        return (await runs.control(run_id, {"kind": "resume"})).to_json()

    @app.post("/api/runs/{run_id}/pace", dependencies=[INSTRUCTOR])
    async def pace_run(run_id: str, body: PaceBody) -> dict[str, Any]:
        return (await runs.control(run_id, {"kind": "pace", "pace": body.pace})).to_json()

    @app.delete("/api/runs/{run_id}", status_code=204, dependencies=[INSTRUCTOR])
    def delete_run(run_id: str) -> None:
        runs.delete(run_id)

    @app.get("/api/runs/{run_id}/events", dependencies=[OBSERVER])
    def run_events(run_id: str, request: Request, since: int = Query(0, ge=0)) -> StreamingResponse:
        last = request.headers.get("last-event-id")
        start = int(last) if last and last.isdigit() else since
        return _sse_response(runs.channel(run_id), start, request)

    @app.get("/api/runs/{run_id}/scenario", dependencies=[OBSERVER])
    def run_scenario(run_id: str) -> dict[str, Any]:
        record = runs.get(run_id)
        path = runs.run_dir(run_id) / f"{record.stem}.toml"
        return {"text": path.read_text("utf-8") if path.is_file() else ""}

    @app.get("/api/runs/{run_id}/frames", dependencies=[OBSERVER])
    def run_frames(run_id: str, last: int | None = Query(None, ge=0)) -> dict[str, Any]:
        runs.get(run_id)
        return _frames_json(dump_frames(runs.run_dir(run_id) / "frames"), last)

    @app.get("/api/runs/{run_id}/frames/{name:path}", dependencies=[OBSERVER])
    def run_frame(run_id: str, name: str) -> FileResponse:
        runs.get(run_id)
        return _frame_file(runs.run_dir(run_id) / "frames", name)

    @app.get("/api/runs/{run_id}/archive", dependencies=[INSTRUCTOR])
    def run_archive(run_id: str) -> FileResponse:
        """Return the run's files under ``run/``, and its flight record beside them, as one zip."""
        record = runs.get(run_id)
        if record.active:
            raise HTTPException(409, f"run {run_id} is still flying; download it once it ends")
        parts = [("run", runs.run_dir(run_id))]
        if record.flight_dir and Path(record.flight_dir).is_dir():
            parts.append((Path(record.flight_dir).name, Path(record.flight_dir)))
        return _zip_response(parts, f"{record.stem}-{run_id}.zip")

    def run_base(run_id: str) -> Path:
        runs.get(run_id)
        return runs.run_dir(run_id)

    _track_routes(app, "/api/runs/{key}/track", run_base, lambda key: runs.get(key).active)

    # ---- planning: a flying run's, or a scenario's before launch ---------------------
    # A draft id stands for the run id in the prediction routes that need no live run.

    @app.post("/api/drafts", status_code=201, dependencies=[INSTRUCTOR])
    async def open_draft(body: DraftBody) -> dict[str, Any]:
        """Open a scenario at its start; the same text opens on the plans made for it."""
        if not STEM.match(body.stem):
            raise HTTPException(422, f"{body.stem!r} is not a scenario stem")
        summary = summarize(body.text)
        if "parse_error" in summary:
            raise HTTPException(422, f"the TOML does not parse: {summary['parse_error']}")
        return await runs.open_draft(
            body.scenario_id, body.stem, body.text, summary["spacecraft"], summary["title"]
        )

    @app.get("/api/drafts/{draft_id}", dependencies=[OBSERVER])
    async def get_draft(draft_id: str) -> dict[str, Any]:
        return await runs.draft(draft_id)

    @app.get("/api/runs/{run_id}/draft", dependencies=[OBSERVER])
    async def run_draft(run_id: str) -> dict[str, Any]:
        """The plans made before launch for the scenario text the run flies."""
        ident = runs.draft_of(run_id)
        return {"id": ident, "predictions": await runs.predictions(ident) if ident else []}

    @app.post("/api/runs/{run_id}/predictions", dependencies=[INSTRUCTOR])
    async def predict_run(run_id: str, body: PredictBody) -> dict[str, Any]:
        return await runs.predict(
            run_id,
            body.horizon_s,
            body.sample_s,
            source=body.from_,
            maneuvers=[m.model_dump() for m in body.maneuvers],
            start=body.start,
            route=body.route.model_dump() if body.route else None,
        )

    @app.get("/api/runs/{run_id}/predictions/{prediction_id}/gates/{goal}", dependencies=[OBSERVER])
    async def gate_board(run_id: str, prediction_id: str, goal: int) -> dict[str, Any]:
        return await runs.board(run_id, prediction_id, goal)

    @app.post(
        "/api/runs/{run_id}/predictions/{prediction_id}/gates/{goal}", dependencies=[INSTRUCTOR]
    )
    async def decide_gate(
        run_id: str, prediction_id: str, goal: int, body: CallBody
    ) -> dict[str, Any]:
        return await runs.decide(run_id, prediction_id, goal, body.call)

    @app.get("/api/runs/{run_id}/safety", dependencies=[OBSERVER])
    async def run_safety(run_id: str) -> dict[str, Any]:
        return {"safety": await runs.safety(run_id)}

    @app.post("/api/runs/{run_id}/abort", dependencies=[INSTRUCTOR])
    async def abort_run(run_id: str, body: AbortBody) -> dict[str, Any]:
        return await runs.abort(run_id, body.vehicle)

    @app.post("/api/runs/{run_id}/predictions/{prediction_id}/spread", dependencies=[INSTRUCTOR])
    async def spread_prediction(
        run_id: str, prediction_id: str, body: SpreadBody
    ) -> dict[str, Any]:
        return await runs.spread(run_id, prediction_id, body.copies, body.seed)

    @app.delete("/api/runs/{run_id}/predictions/{prediction_id}/spread", dependencies=[INSTRUCTOR])
    async def drop_spread(run_id: str, prediction_id: str) -> dict[str, Any]:
        return await runs.drop_spread(run_id, prediction_id)

    @app.post("/api/runs/{run_id}/predictions/{prediction_id}/fly", dependencies=[INSTRUCTOR])
    async def fly_plan(run_id: str, prediction_id: str) -> dict[str, Any]:
        return await runs.fly_plan(run_id, prediction_id)

    @app.delete("/api/runs/{run_id}/predictions/{prediction_id}/fly", dependencies=[INSTRUCTOR])
    async def withdraw_plan(run_id: str, prediction_id: str) -> dict[str, Any]:
        return await runs.withdraw_plan(run_id, prediction_id)

    @app.get("/api/runs/{run_id}/predictions/{prediction_id}/deviation", dependencies=[OBSERVER])
    async def plan_deviation(run_id: str, prediction_id: str) -> dict[str, Any]:
        return {"deviation": await runs.deviation(run_id, prediction_id)}

    @app.delete("/api/runs/{run_id}/predictions/{prediction_id}", dependencies=[INSTRUCTOR])
    async def delete_prediction(run_id: str, prediction_id: str) -> dict[str, Any]:
        return {"deleted": await runs.delete_prediction(run_id, prediction_id)}

    @app.get("/api/runs/{run_id}/predictions", dependencies=[OBSERVER])
    async def run_predictions(run_id: str) -> dict[str, Any]:
        return {"predictions": await runs.predictions(run_id)}

    def prediction_base(key: str) -> Path:
        found = TRACK_KEY.match(key)
        if found is None:
            raise HTTPException(404, f"no prediction {key!r}")
        return prediction_dir(runs.planned(found["run"]), found["id"])

    _track_routes(app, "/api/predictions/{key}/track", prediction_base, lambda _key: False)
    _device_trace_route(app, "/api/runs/{key}/devices", run_base)

    # ---- the caller's own runs: what a crew member may see ---------------------------

    def mine(run_id: str, caller: Principal | None) -> tuple[dict[str, Any], list[str]]:
        """Return a run record and the caller's spacecraft on it; 404 unless they are its crew."""
        record = runs.get(run_id).to_json()
        vehicles = crews.assigned(record, caller.subject if caller else None)
        if vehicles is None:
            raise HTTPException(404, f"no run {run_id!r}")
        return record, vehicles

    @app.get("/api/me/runs")
    def my_runs(caller: Principal | None = SIGNED_IN) -> dict[str, Any]:
        """Return the runs the caller is crew on, as a crew member sees them."""
        user = caller.subject if caller else None
        out = []
        for record in (r.to_json() for r in runs.records()):
            vehicles = crews.assigned(record, user)
            if vehicles is not None:
                out.append(crews.view(record, vehicles))
        return {"runs": out}

    @app.get("/api/me/runs/{run_id}")
    def my_run(run_id: str, caller: Principal | None = SIGNED_IN) -> dict[str, Any]:
        return crews.view(*mine(run_id, caller))

    @app.get("/api/me/runs/{run_id}/briefing")
    def my_briefing(run_id: str, caller: Principal | None = SIGNED_IN) -> dict[str, Any]:
        """Return the objectives for the caller's spacecraft, without the events that test them."""
        record, vehicles = mine(run_id, caller)
        path = runs.run_dir(run_id) / f"{record['stem']}.toml"
        try:
            brief = crews.briefing(path, vehicles)
        except (OSError, ValueError) as exc:
            raise HTTPException(422, f"the run's objectives do not load: {exc}") from exc
        return {**crews.view(record, vehicles), **brief}

    @app.get("/api/me/runs/{run_id}/events")
    def my_run_events(
        run_id: str,
        request: Request,
        since: int = Query(0, ge=0),
        caller: Principal | None = SIGNED_IN,
    ) -> StreamingResponse:
        """Stream the run's status as the caller sees it; no log lines, frames or faults."""
        _record, vehicles = mine(run_id, caller)
        last = request.headers.get("last-event-id")
        start = int(last) if last and last.isdigit() else since

        def shape(event: Event) -> tuple[str, dict[str, Any]] | None:
            if event.kind != "status":
                return None
            return "status", crews.view(event.data, vehicles)

        return _sse_response(runs.channel(run_id), start, request, shape)

    @app.get("/api/me/runs/{run_id}/result")
    def my_result(run_id: str, caller: Principal | None = SIGNED_IN) -> dict[str, Any]:
        """Return the caller's objective results once the run has ended."""
        record, vehicles = mine(run_id, caller)
        if runs.get(run_id).active:
            raise HTTPException(409, "the run is still in progress: results follow its end")
        where = Path(record["flight_dir"]) if record.get("flight_dir") else None
        if where is None or not where.is_dir():
            raise HTTPException(404, "the run left no flight record to grade")
        stored = None
        report = where / "report.json"
        if report.is_file():
            stored = json.loads(report.read_text("utf-8")).get("grade")
        return crews.result(stored if stored is not None else grade_flight(where), vehicles)

    # ---- slots: the flight computers' own endpoints, for ground tools -------------

    @app.get("/api/slots/{slot}/log", dependencies=[ADMIN])
    async def slot_log(slot: int, since: int = Query(0, ge=0)) -> dict[str, Any]:
        return await _slot(services, slot, "GET", "/log", {"since": str(since)})

    @app.get("/api/slots/{slot}/sha256", dependencies=[ADMIN])
    async def slot_sha256(slot: int, path: str) -> dict[str, Any]:
        return await _slot(services, slot, "GET", "/sha256", {"path": path})

    @app.get("/api/slots/{slot}", dependencies=[ADMIN])
    async def slot_state(slot: int) -> dict[str, Any]:
        return await _slot(services, slot, "GET", "", {})

    @app.post("/api/slots/{slot}/restart", dependencies=[ADMIN])
    async def slot_restart(slot: int) -> dict[str, Any]:
        return await _slot(services, slot, "POST", "/restart", {})

    @app.get("/api/events", dependencies=[OBSERVER])
    def global_events(request: Request) -> StreamingResponse:
        return _sse_response(runs.updates, 0, request)

    # ---- planning --------------------------------------------------------------------

    @app.post("/api/plan", dependencies=[AUTHOR])
    async def plan(body: RunBody) -> dict[str, Any]:
        """Return each spacecraft's slot, ports, apps and firmware stamp, without flying."""
        return await _plan_json(services, body.stem, body.text, settings)

    @app.post("/api/builds", status_code=202, dependencies=[INSTRUCTOR])
    async def build(body: RunBody) -> dict[str, Any]:
        """Start building every spacecraft's firmware for scenario text; follow it by id."""
        plan = await _plan(services, body.stem, body.text, settings)
        return builds.start(plan, body.text).to_json()

    @app.get("/api/builds/{build_id}", dependencies=[INSTRUCTOR])
    async def build_status(build_id: str) -> dict[str, Any]:
        """Return a build's state, each spacecraft's progress and its last log lines."""
        found = builds.get(build_id)
        if found is None:
            raise HTTPException(404, f"no build {build_id!r}")
        return found.to_json()

    # ---- flight records ------------------------------------------------------------

    flights_root = settings.flights_dir

    def flight_dir(name: str) -> Path:
        if not _FLIGHT.match(name) or not (flights_root / name).is_dir():
            raise HTTPException(404, f"no flight record {name!r}")
        return flights_root / name

    def describe_flight(entry: Path) -> dict[str, Any]:
        """Return a record's row in the flight list."""
        cameras = store_frames(entry / "store")
        return {
            "name": entry.name,
            "flight": read_flight_summary(str(entry)),
            "cameras": {cam: len(frames) for cam, frames in cameras.items()},
            "track": has_track(entry),
        }

    @app.get("/api/flights", dependencies=[OBSERVER])
    def list_flights() -> dict[str, Any]:
        out = []
        if flights_root.is_dir():
            for entry in sorted(flights_root.iterdir(), key=_flight_order, reverse=True):
                if not _FLIGHT.match(entry.name) or not entry.is_dir():
                    continue
                out.append(describe_flight(entry))
        return {"flights": out}

    def check_record(entry: Path) -> None:
        """Read what the flight list and Visualize read of a record; raise if either cannot."""
        describe_flight(entry)
        open_track(entry)

    @app.post("/api/flights", status_code=201, dependencies=[INSTRUCTOR])
    async def upload_flight(request: Request) -> dict[str, Any]:
        """Add the flight record in the zip sent as the body; a record held here is kept."""
        with tempfile.NamedTemporaryFile(prefix="orrery-", suffix=".zip") as upload:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"the zip is over {MAX_UPLOAD_BYTES} bytes")
                await asyncio.to_thread(upload.write, chunk)
            if not size:
                raise HTTPException(400, "send the flight record's zip as the request body")
            upload.flush()
            try:
                name = await asyncio.to_thread(
                    import_flight, Path(upload.name), flights_root, check_record
                )
            except ArchiveError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        return describe_flight(flights_root / name)

    @app.get("/api/flights/{name}/frames", dependencies=[OBSERVER])
    def flight_frames(name: str, last: int | None = Query(None, ge=0)) -> dict[str, Any]:
        return _frames_json(store_frames(flight_dir(name) / "store"), last)

    @app.get("/api/flights/{name}/frames/{frame:path}", dependencies=[OBSERVER])
    def flight_frame(name: str, frame: str) -> FileResponse:
        return _frame_file(flight_dir(name) / "store", frame)

    @app.get("/api/flights/{name}/archive", dependencies=[INSTRUCTOR])
    def flight_archive(name: str) -> FileResponse:
        """Return the flight record's files as one zip."""
        return _zip_response([(name, flight_dir(name))], f"{name}.zip")

    _track_routes(app, "/api/flights/{key}/track", flight_dir, lambda _key: False)
    _device_trace_route(app, "/api/flights/{key}/devices", flight_dir)

    @app.get("/api/flights/{name}/log", dependencies=[OBSERVER])
    def flight_log(name: str) -> dict[str, Any]:
        path = flight_dir(name) / "world.log"
        text = path.read_text("utf-8", errors="replace") if path.is_file() else ""
        return {"text": strip_ansi(text)}

    @app.get("/api/flights/{name}/report", dependencies=[OBSERVER])
    def flight_report(name: str) -> dict[str, Any]:
        path = flight_dir(name) / "report.json"
        if not path.is_file():
            raise HTTPException(404, f"{name} has no report")
        return json.loads(path.read_text("utf-8"))

    @app.get("/api/flights/{name}/grade", dependencies=[INSTRUCTOR])
    def flight_grade(name: str, fresh: bool = False) -> dict[str, Any]:
        """Return the grade stored in the flight's report, or one graded now from its record."""
        where = flight_dir(name)
        stored: dict[str, Any] | None = None
        path = where / "report.json"
        if path.is_file():
            stored = json.loads(path.read_text("utf-8")).get("grade")
        if fresh or stored is None:
            graded = grade_flight(where)
            same = None if stored is None else graded == stored
            return {**graded, "source": "graded", "matches_stored": same}
        return {**stored, "source": "stored"}

    @app.get("/api/flights/{name}/timeline", dependencies=[OBSERVER])
    def flight_debrief(name: str) -> dict[str, Any]:
        """Return the flight's debrief timeline, plotted series and limits, from its record."""
        return flight_timeline(flight_dir(name))

    @app.post("/api/flights/{name}/repeat", status_code=201, dependencies=[INSTRUCTOR])
    async def repeat_flight(name: str, body: RepeatBody) -> dict[str, Any]:
        """Start a run that repeats a flight record; its own record says whether they match."""
        try:
            plan = await asyncio.to_thread(plan_repeat, flight_dir(name))
        except RepeatError as exc:
            raise HTTPException(422, f"{name} cannot be repeated: {exc}") from exc
        record = await runs.start(
            scenario_id=f"flights/{name}",
            stem=plan.stem,
            text=plan.text,
            summary=summarize(plan.text),
            options=RunOptions(duration=plan.duration_s, pace=body.pace, equipment=plan.equipment),
            firmware=None,
            reservation=body.reservation,
            repeats=name,
        )
        return {"run": record.to_json(), "notes": plan.notes}

    @app.get("/api/flights/{name}/recorded", dependencies=[OBSERVER])
    def flight_recorded(name: str, rows: bool = False) -> dict[str, Any]:
        """Return the telemetry the recorder kept and the ground played back, per spacecraft."""
        played = recorded(flight_dir(name))
        return {
            "flight": name,
            "vehicles": {
                vehicle: {**summary(kept), "decoded": kept} if rows else summary(kept)
                for vehicle, kept in played.items()
            },
        }

    # ---- system --------------------------------------------------------------------

    @app.get("/api/system", dependencies=[OBSERVER])
    async def system() -> dict[str, Any]:
        facts = await services.describe()
        facts["active_runs"] = [r.to_json() for r in runs.flying()]
        facts["paths"] = {"state": str(settings.state_dir)}
        return facts

    @app.post("/api/system/reset", dependencies=[ADMIN])
    async def reset() -> dict[str, Any]:
        if runs.flying():
            raise HTTPException(409, "a run is active: stop every run first")
        rc, out = await services.reset()
        return {"exit_code": rc, "output": out[-4000:]}

    return app


async def _slot(
    services: ServicesBackend, slot: int, method: str, rest: str, params: dict[str, str]
) -> dict[str, Any]:
    try:
        return await services.slot_call(slot, method, rest, params)
    except AgentError as exc:
        raise HTTPException(502, str(exc)) from exc


async def _plan(services: ServicesBackend, stem: str, text: str, settings: Settings) -> RunPlan:
    if not STEM.match(stem):
        raise HTTPException(422, f"{stem!r} is not a scenario stem")
    scratch = settings.state_dir / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        path = Path(tmp) / f"{stem}.toml"
        path.write_text(text, encoding="utf-8")
        try:
            modules = services.pack_modules(path)
            return await asyncio.to_thread(plan_scenario, path, 0, modules)
        except (PlanError, tomllib.TOMLDecodeError) as exc:
            raise HTTPException(422, str(exc)) from exc


async def _plan_json(
    services: ServicesBackend, stem: str, text: str, settings: Settings
) -> dict[str, Any]:
    plan = await _plan(services, stem, text, settings)
    await services.fleet.discover()
    vehicles = []
    for v in plan.vehicles:
        computer = services.fleet.computer(v.slot)
        vehicles.append(
            {
                "name": v.name,
                "slot": v.slot,
                "computer": computer.url if computer else None,
                "downlink": v.ports.downlink,
                "uplink": v.ports.uplink,
                "apps": v.apps,
                "pack": v.pack,
                "firmware": (
                    _pack_stamp(services, v.pack)
                    if v.pack
                    else await services.firmware.stamp(
                        v.name, v.applist, plan.store_header, v.tables_header
                    )
                ),
            }
        )
    return {
        "stem": plan.stem,
        "cameras": plan.cameras,
        "vehicles": vehicles,
        "addons": [{"pack": ref, "installed": _installed(services, ref)} for ref in plan.addons],
    }


def _pack_stamp(services: ServicesBackend, ref: str) -> dict[str, Any] | None:
    """The flight image of an installed pack, or None when it is not installed."""
    try:
        stamp = services.packs.get(ref).flight_stamp
    except PackStoreError:
        return None
    if stamp is None:
        raise HTTPException(422, f"{ref} holds no flight software; list it in [addons] packs")
    return {"stamp": stamp, "stored": True}


def _installed(services: ServicesBackend, ref: str) -> bool:
    try:
        services.packs.get(ref)
    except PackStoreError:
        return False
    return True


def _flight_order(entry: Path) -> tuple[str, str]:
    """Sort key of a flight record: its UTC stamp, then its name."""
    return entry.name.rsplit("-", 1)[-1], entry.name


def _frames_json(cameras: dict[str, list[Any]], last: int | None = None) -> dict[str, Any]:
    """Each camera's frame count and frames, or only its newest `last` frames."""
    return {
        "cameras": {
            camera: {
                "count": len(frames),
                "frames": [
                    f.to_json()
                    for f in (frames if last is None else frames[max(0, len(frames) - last) :])
                ],
            }
            for camera, frames in sorted(cameras.items(), key=lambda kv: kv[0])
        }
    }


def _zip_response(parts: list[tuple[str, Path]], filename: str) -> FileResponse:
    """Serve a zip of ``parts`` (see ``write_archive``) and delete it once sent."""
    path = write_archive(parts)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


def _frame_file(root: Path, name: str) -> FileResponse:
    path = resolve_frame(root, name)
    if path is None:
        raise HTTPException(404, f"no frame {name!r}")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "max-age=86400"})
