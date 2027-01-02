"""HTTP API and static web app for the orrery console.

The console owns scenario editing and validation; it forwards runs, flight records,
predictions and system requests to the control service.
"""

from __future__ import annotations

import asyncio
import base64
import tempfile
import tomllib
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from auth.api import ANY_ROLE, Auth, install, loopback_or, require
from codegen import cosmos_bundle, emit_plugin
from codegen.emit_startup import load_apps
from console.config import Settings
from console.firmware import FirmwarePlanner
from console.scenarios import BLANK_TEMPLATE, STEM, LibraryError, ScenarioStore
from console.schema import SchemaIndex, scenario_schema
from console.tomledit import EditError, Op, apply_ops, parse_ops
from console.validation import validate_text
from sim.addons import AddonError
from sim.addons import sections as addon_sections
from sim.pack_modules import PackModule, PackModules, by_class
from sim.pack_section import PackSectionError
from sim.pack_section import sections as pack_sections
from sim.parts import load_registry

#: Request headers the console passes on to control.
_FORWARD_HEADERS = ("authorization", "content-type", "accept", "last-event-id")
#: Response headers the console passes back from control; the body is passed decoded.
_RETURN_HEADERS = (
    "content-type",
    "cache-control",
    "x-accel-buffering",
    "content-disposition",
)
#: Built asset folders: a missing file there is a 404, never the app page.
_STATIC_DIRS = ("assets/", "cesium/")
#: Route guards; control checks each forwarded request's role again.
READER = require("observer", "author")
AUTHOR = require("author")
INSTRUCTOR = require("instructor")
RUN_READER = require("observer")
ADMIN = require("admin")
SIGNED_IN = require(*ANY_ROLE)


class SaveBody(BaseModel):
    """Replace a scenario's text; ``etag`` is the tag it was read with."""

    text: str
    etag: str


class CreateBody(BaseModel):
    """Create a scenario from text, another scenario, or the blank template."""

    library: str = "mine"
    stem: str
    text: str | None = None
    source: str | None = Field(default=None, description="'<library>/<stem>' to copy")


class DraftBody(BaseModel):
    """Scenario text to plan on before launch, and the scenario it is of."""

    scenario_id: str
    text: str


class TextBody(BaseModel):
    """Scenario text to check, planned as the file ``<stem>.toml``."""

    text: str
    stem: str = "scenario"


class PluginBody(TextBody):
    """Scenario text for a COSMOS setup."""

    truth: bool = Field(default=True, description="include the TRUTH_<NAME> targets")
    slot_base: int = Field(default=0, ge=0, le=255, description="the run's first flight slot")


class EditBody(BaseModel):
    """Structured edits to apply to scenario text."""

    text: str
    stem: str = "scenario"
    ops: list[dict[str, Any]]


class RunBody(BaseModel):
    """Fly a saved scenario."""

    scenario_id: str
    etag: str | None = None
    duration: float | None = Field(default=None, gt=0)
    run_until_stopped: bool = False
    pace: float | None = Field(default=1.0, gt=0, le=1000, description="None runs unpaced")
    crew: dict[str, list[str]] = Field(
        default_factory=dict, description="user name to spacecraft; [] is every spacecraft"
    )
    reservation: str | None = Field(default=None, description="the flight slots held for it")
    plan: str | None = Field(default=None, description="a plan made before launch, to fly")


def _spacecraft(text: str) -> list[str]:
    """Return the scenario text's spacecraft names in block order."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise HTTPException(422, f"the TOML does not parse: {exc}") from exc
    names = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, dict)]
    if not names:
        raise HTTPException(422, "the scenario names no spacecraft")
    return names


def _cosmos_zip(
    text: str,
    stem: str,
    truth: bool,
    slot_base: int,
    scratch: Path,
    packs: dict[str, emit_plugin.PackTarget] | None = None,
    modules: PackModules | None = None,
) -> bytes:
    """Write ``text`` as ``<stem>.toml`` in a scratch directory and bundle its COSMOS setup."""
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cosmos-", dir=scratch) as tmp:
        path = Path(tmp) / f"{stem}.toml"
        path.write_text(text, encoding="utf-8")
        return cosmos_bundle.bundle(path, truth, slot_base, packs, modules)


def _split_id(scenario_id: str) -> tuple[str, str]:
    library, _, stem = scenario_id.partition("/")
    if not library or not stem:
        raise HTTPException(400, f"{scenario_id!r} is not '<library>/<stem>'")
    return library, stem


def _coerce_ops(ops: list[Op], text: str, index: SchemaIndex) -> list[Op]:
    """Give each operation's value the number types the schema expects."""
    try:
        doc: Any = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ops
    out: list[Op] = []
    for op in ops:
        if op.op == "set":
            node = _child_node(index, op.path, doc)
            out.append(Op(op.op, op.path, index.coerce(node, op.value), op.to))
        elif op.op == "append":
            array = index.node_at(op.path, doc)
            items = array.get("items") if array else None
            out.append(Op(op.op, op.path, index.coerce(items, op.value), op.to))
        else:
            out.append(op)
    return out


def _child_node(index: SchemaIndex, path: tuple[Any, ...], doc: object) -> Mapping[str, Any] | None:
    parent = index.node_at(path[:-1], doc)
    if parent is None:
        return None
    key = path[-1]
    if isinstance(key, int):
        prefix = parent.get("prefixItems")
        return prefix[key] if prefix and key < len(prefix) else parent.get("items")
    props = parent.get("properties", {})
    return props.get(key)


def create_app(
    settings: Settings | None = None,
    control: httpx.AsyncClient | None = None,
    planner: FirmwarePlanner | None = None,
    auth: Auth | None = None,
) -> FastAPI:
    """Build the console application; run requests go to control through ``control``."""
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    store = ScenarioStore(settings)
    planner = planner or FirmwarePlanner(settings.firmware_url)
    upstream = control or httpx.AsyncClient(
        base_url=settings.control_url, timeout=httpx.Timeout(30, read=None)
    )
    index = SchemaIndex()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        yield
        await upstream.aclose()

    app = FastAPI(title="orrery console", lifespan=lifespan)
    install(app, auth=auth)
    app.state.settings = settings

    @app.exception_handler(LibraryError)
    async def _library_error(_request: Request, exc: LibraryError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(EditError)
    async def _edit_error(_request: Request, exc: EditError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    # ---- reference data ------------------------------------------------------------

    @app.get("/api/health", dependencies=[loopback_or(*ANY_ROLE)])
    def health() -> dict[str, Any]:
        return {"ok": True, "control": settings.control_url}

    @app.get("/api/version", dependencies=[loopback_or(*ANY_ROLE)])
    def version() -> dict[str, str]:
        """The VERSION file's text, read on each request so a mounted file takes effect."""
        try:
            text = (settings.repo / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        return {"version": text or "unknown"}

    @app.get("/api/schema", dependencies=[READER])
    def schema() -> dict[str, Any]:
        return scenario_schema()

    @app.get("/api/registry", dependencies=[READER])
    def registry() -> dict[str, Any]:
        parts = load_registry()
        return {
            "parts": [
                {
                    "name": p.name,
                    "display": p.display,
                    "bskforge_types": list(p.bskforge_types),
                    "fsw_apps": list(p.fsw_apps),
                }
                for p in parts
            ],
            "apps": [
                {"name": a.name, "baseline": a.baseline, "requires": list(a.requires)}
                for a in load_apps()
            ],
        }

    # ---- scenarios -----------------------------------------------------------------

    @app.get("/api/scenarios", dependencies=[AUTHOR])
    def list_scenarios() -> dict[str, Any]:
        return {
            "libraries": [
                {
                    "key": lib.key,
                    "title": lib.title,
                    "writable": lib.writable,
                    "root": str(lib.root),
                }
                for lib in store.libraries.values()
            ],
            "scenarios": store.summaries(),
        }

    @app.get("/api/scenarios/{library}/{stem}", dependencies=[AUTHOR])
    def read_scenario(library: str, stem: str) -> dict[str, Any]:
        found = store.read(library, stem)
        return {
            "id": found.id,
            "library": found.library,
            "stem": found.stem,
            "text": found.text,
            "etag": found.etag,
            "writable": found.writable,
        }

    @app.put("/api/scenarios/{library}/{stem}", dependencies=[AUTHOR])
    def save_scenario(library: str, stem: str, body: SaveBody) -> dict[str, Any]:
        saved = store.write(library, stem, body.text, if_match=body.etag, create=False)
        return {"id": saved.id, "etag": saved.etag}

    @app.post("/api/scenarios", status_code=201, dependencies=[AUTHOR])
    def create_scenario(body: CreateBody) -> dict[str, Any]:
        if body.text is not None:
            text = body.text
        elif body.source:
            text = store.read(*_split_id(body.source)).text
        else:
            text = BLANK_TEMPLATE.format(title=body.stem.replace("_", " "))
        saved = store.write(body.library, body.stem, text, if_match=None, create=True)
        return {"id": saved.id, "etag": saved.etag}

    @app.delete("/api/scenarios/{library}/{stem}", status_code=204, dependencies=[AUTHOR])
    def delete_scenario(library: str, stem: str, etag: str | None = None) -> None:
        store.delete(library, stem, if_match=etag)

    # ---- editing and checking ------------------------------------------------------

    @app.post("/api/validate", dependencies=[AUTHOR])
    def validate(body: TextBody) -> dict[str, Any]:
        stem = body.stem if STEM.match(body.stem) else "scenario"
        return validate_text(body.text, stem=stem, scratch=settings.scratch_dir).to_json()

    @app.post("/api/edit", dependencies=[AUTHOR])
    def edit(body: EditBody) -> dict[str, Any]:
        ops = _coerce_ops(parse_ops(body.ops), body.text, index)
        text = apply_ops(body.text, ops)
        stem = body.stem if STEM.match(body.stem) else "scenario"
        report = validate_text(text, stem=stem, scratch=settings.scratch_dir)
        return {"text": text, "report": report.to_json()}

    @app.post("/api/firmware/plan", dependencies=[AUTHOR])
    def firmware_plan(body: TextBody) -> dict[str, Any]:
        stem = body.stem if STEM.match(body.stem) else "scenario"
        try:
            return planner.plan(body.text, stem, settings.scratch_dir).to_json()
        except tomllib.TOMLDecodeError as exc:
            raise HTTPException(422, f"the TOML does not parse: {exc}") from exc

    # ---- runs: validated here, flown by control -------------------------------------

    async def forward(request: Request, path: str, *, stream: bool = False) -> Response:
        """Pass a request to control and stream its answer back; ``stream`` streams its body too."""
        sent = upstream.build_request(
            request.method,
            path,
            params=request.query_params,
            content=request.stream() if stream else await request.body(),
            headers={k: v for k, v in request.headers.items() if k.lower() in _FORWARD_HEADERS},
        )
        try:
            answer = await upstream.send(sent, stream=True)
        except httpx.HTTPError as exc:
            return JSONResponse(
                {"detail": f"control does not answer at {settings.control_url}: {exc}"},
                status_code=502,
            )
        return StreamingResponse(
            answer.aiter_bytes(),
            status_code=answer.status_code,
            headers={k: v for k, v in answer.headers.items() if k.lower() in _RETURN_HEADERS},
            background=BackgroundTask(answer.aclose),
        )

    @app.post("/api/runs", status_code=201, response_model=None, dependencies=[INSTRUCTOR])
    async def start_run(body: RunBody, request: Request) -> Response:
        library, stem = _split_id(body.scenario_id)
        found = store.read(library, stem)
        if body.etag is not None and body.etag != found.etag:
            raise HTTPException(409, "the scenario changed on disk: save or reload before flying")
        report = await asyncio.to_thread(
            validate_text, found.text, stem=stem, scratch=settings.scratch_dir
        )
        if not report.ok:
            return JSONResponse(
                {"detail": "the scenario has errors", "report": report.to_json()}, status_code=422
            )
        plan = await asyncio.to_thread(planner.plan, found.text, stem, settings.scratch_dir)
        try:
            answer = await upstream.post(
                "/api/runs",
                headers={k: v for k, v in request.headers.items() if k.lower() == "authorization"},
                json={
                    "scenario_id": found.id,
                    "stem": stem,
                    "text": found.text,
                    "duration": body.duration,
                    "run_until_stopped": body.run_until_stopped,
                    "pace": body.pace,
                    "firmware": plan.to_json(),
                    "crew": body.crew,
                    "reservation": body.reservation,
                    "plan": body.plan,
                },
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"control does not answer: {exc}") from exc
        return JSONResponse(answer.json(), status_code=answer.status_code)

    # ---- ahead of a run: plans, firmware builds and the COSMOS setup ------------------

    @app.post("/api/drafts", status_code=201, response_model=None, dependencies=[INSTRUCTOR])
    async def open_draft(body: DraftBody, request: Request) -> Response:
        """Open scenario text, saved or not, for planning before launch."""
        library, stem = _split_id(body.scenario_id)
        report = await asyncio.to_thread(
            validate_text, body.text, stem=stem, scratch=settings.scratch_dir
        )
        if not report.ok:
            return JSONResponse(
                {"detail": "the scenario has errors", "report": report.to_json()}, status_code=422
            )
        try:
            answer = await upstream.post(
                "/api/drafts",
                headers={k: v for k, v in request.headers.items() if k.lower() == "authorization"},
                json={"scenario_id": f"{library}/{stem}", "stem": stem, "text": body.text},
                timeout=180,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"control does not answer: {exc}") from exc
        return JSONResponse(answer.json(), status_code=answer.status_code)

    @app.api_route("/api/drafts/{draft_id}", methods=["GET"], dependencies=[SIGNED_IN])
    async def show_draft(request: Request, draft_id: str) -> Response:
        return await forward(request, f"/api/drafts/{draft_id}")

    @app.post("/api/builds", status_code=202, response_model=None, dependencies=[INSTRUCTOR])
    async def start_build(body: TextBody, request: Request) -> Response:
        stem = body.stem if STEM.match(body.stem) else "scenario"
        try:
            answer = await upstream.post(
                "/api/builds",
                headers={k: v for k, v in request.headers.items() if k.lower() == "authorization"},
                json={"scenario_id": stem, "stem": stem, "text": body.text},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"control does not answer: {exc}") from exc
        return JSONResponse(answer.json(), status_code=answer.status_code)

    @app.api_route("/api/builds/{rest:path}", methods=["GET"], dependencies=[INSTRUCTOR])
    async def follow_build(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/builds/{rest}")

    @app.post("/api/reservations", status_code=201, response_model=None, dependencies=[INSTRUCTOR])
    async def reserve(body: TextBody, request: Request) -> Response:
        """Hold flight slots, and so ground ports, for the scenario text's spacecraft."""
        stem = body.stem if STEM.match(body.stem) else "scenario"
        try:
            answer = await upstream.post(
                "/api/reservations",
                headers={k: v for k, v in request.headers.items() if k.lower() == "authorization"},
                json={"stem": stem, "vehicles": _spacecraft(body.text)},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"control does not answer: {exc}") from exc
        return JSONResponse(answer.json(), status_code=answer.status_code)

    @app.api_route(
        "/api/reservations/{rest:path}", methods=["PUT", "DELETE"], dependencies=[INSTRUCTOR]
    )
    async def release(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/reservations/{rest}")

    @app.api_route("/api/models", methods=["GET"], dependencies=[SIGNED_IN])
    async def list_models(request: Request) -> Response:
        return await forward(request, "/api/models")

    @app.api_route("/api/models/{rest:path}", methods=["GET"], dependencies=[SIGNED_IN])
    async def read_model(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/models/{rest}")

    @app.api_route("/api/mujoco", methods=["GET"], dependencies=[SIGNED_IN])
    async def list_mujoco(request: Request) -> Response:
        return await forward(request, "/api/mujoco")

    @app.api_route("/api/mujoco/{rest:path}", methods=["GET"], dependencies=[SIGNED_IN])
    async def read_mujoco(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/mujoco/{rest}")

    @app.api_route("/api/mujoco/{name}", methods=["PUT", "DELETE"], dependencies=[AUTHOR])
    async def change_mujoco(request: Request, name: str) -> Response:
        return await forward(request, f"/api/mujoco/{name}")

    @app.api_route("/api/models/{name}", methods=["PUT", "DELETE"], dependencies=[AUTHOR])
    async def change_model(request: Request, name: str) -> Response:
        return await forward(request, f"/api/models/{name}")

    @app.api_route("/api/packs", methods=["GET"], dependencies=[SIGNED_IN])
    async def list_packs(request: Request) -> Response:
        return await forward(request, "/api/packs")

    @app.api_route("/api/packs/{ref}", methods=["GET"], dependencies=[SIGNED_IN])
    async def read_pack(request: Request, ref: str) -> Response:
        return await forward(request, f"/api/packs/{ref}")

    @app.api_route("/api/packs", methods=["PUT"], dependencies=[ADMIN])
    async def install_pack(request: Request) -> Response:
        return await forward(request, "/api/packs")

    @app.api_route("/api/packs/{ref}", methods=["DELETE"], dependencies=[ADMIN])
    async def remove_pack(request: Request, ref: str) -> Response:
        return await forward(request, f"/api/packs/{ref}")

    @app.api_route("/api/ports", methods=["GET"], dependencies=[SIGNED_IN])
    async def ground_ports(request: Request) -> Response:
        return await forward(request, "/api/ports")

    async def pack_targets(text: str, request: Request) -> dict[str, emit_plugin.PackTarget]:
        """The COSMOS target of each pack the scenario's spacecraft fly, from control."""
        try:
            named = pack_sections(tomllib.loads(text))
        except (tomllib.TOMLDecodeError, PackSectionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        headers = {k: v for k, v in request.headers.items() if k.lower() == "authorization"}
        found: dict[str, emit_plugin.PackTarget] = {}
        for vehicle, ref in named.items():
            try:
                answer = await upstream.get(f"/api/packs/{ref}/ground", headers=headers)
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"control does not answer: {exc}") from exc
            if answer.status_code == 404:
                raise HTTPException(
                    422, f"{vehicle} flies {ref}, which is not installed or has no COSMOS target"
                )
            if answer.status_code >= 400:
                raise HTTPException(answer.status_code, answer.text)
            ground = answer.json()
            found[vehicle] = emit_plugin.PackTarget(
                ground["target"],
                {rel: base64.b64decode(data) for rel, data in ground["files"].items()},
            )
        return found

    async def pack_modules(text: str, request: Request) -> PackModules:
        """What the scenario's packs say of their Basilisk modules, from control."""
        try:
            doc = tomllib.loads(text)
            refs = dict.fromkeys([*addon_sections(doc), *pack_sections(doc).values()])
        except (tomllib.TOMLDecodeError, AddonError, PackSectionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        headers = {k: v for k, v in request.headers.items() if k.lower() == "authorization"}
        found: dict[str, PackModule] = {}
        for ref in refs:
            try:
                answer = await upstream.get(f"/api/packs/{ref}", headers=headers)
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"control does not answer: {exc}") from exc
            if answer.status_code == 404:
                raise HTTPException(422, f"the scenario uses {ref}, which is not installed")
            if answer.status_code >= 400:
                raise HTTPException(answer.status_code, answer.text)
            found.update(by_class(answer.json().get("modules", [])))
        return found

    @app.post("/api/cosmos/plugin", dependencies=[AUTHOR])
    async def cosmos_plugin(body: PluginBody, request: Request) -> Response:
        """Return the scenario's COSMOS setup: plugin gem, CFDP plugin.txt and README."""
        stem = body.stem if STEM.match(body.stem) else "scenario"
        packs = await pack_targets(body.text, request)
        modules = await pack_modules(body.text, request)
        try:
            data = await asyncio.to_thread(
                _cosmos_zip,
                body.text,
                stem,
                body.truth,
                body.slot_base,
                settings.scratch_dir,
                packs,
                modules,
            )
        except (emit_plugin.PluginError, tomllib.TOMLDecodeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{stem}-cosmos.zip"'},
        )

    @app.get("/api/runs/{run_id}/cosmos-plugin", dependencies=[RUN_READER])
    async def run_cosmos_plugin(run_id: str, request: Request, truth: bool = True) -> Response:
        """Return the COSMOS setup of an active run, on the slots it flies in."""
        headers = {k: v for k, v in request.headers.items() if k.lower() == "authorization"}
        found: list[dict[str, Any]] = []
        for path in (f"/api/runs/{run_id}", f"/api/runs/{run_id}/scenario"):
            try:
                answer = await upstream.get(path, headers=headers)
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"control does not answer: {exc}") from exc
            if answer.status_code >= 400:
                raise HTTPException(answer.status_code, answer.text)
            found.append(answer.json())
        record, scenario = found
        if record["finished"] is not None:
            raise HTTPException(
                409, f"run {run_id} has ended and its ports are free for other runs"
            )
        body = PluginBody(
            text=scenario["text"], stem=record["stem"], truth=truth, slot_base=record["slot_base"]
        )
        return await cosmos_plugin(body, request)

    @app.api_route("/api/runs", methods=["GET"], dependencies=[SIGNED_IN])
    async def list_runs(request: Request) -> Response:
        return await forward(request, "/api/runs")

    @app.api_route(
        "/api/runs/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"], dependencies=[SIGNED_IN]
    )
    async def run_routes(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/runs/{rest}")

    @app.api_route("/api/me/{rest:path}", methods=["GET"], dependencies=[SIGNED_IN])
    async def my_routes(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/me/{rest}")

    @app.get("/api/events", dependencies=[SIGNED_IN])
    async def global_events(request: Request) -> Response:
        return await forward(request, "/api/events")

    @app.api_route("/api/flights", methods=["GET"], dependencies=[SIGNED_IN])
    async def list_flights(request: Request) -> Response:
        return await forward(request, "/api/flights")

    @app.post("/api/flights", dependencies=[INSTRUCTOR])
    async def upload_flight(request: Request) -> Response:
        return await forward(request, "/api/flights", stream=True)

    @app.api_route("/api/flights/{rest:path}", methods=["GET"], dependencies=[SIGNED_IN])
    async def flight_routes(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/flights/{rest}")

    @app.api_route("/api/predictions/{rest:path}", methods=["GET"], dependencies=[SIGNED_IN])
    async def prediction_routes(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/predictions/{rest}")

    @app.api_route("/api/system", methods=["GET"], dependencies=[SIGNED_IN])
    async def system(request: Request) -> Response:
        return await forward(request, "/api/system")

    @app.api_route("/api/system/{rest:path}", methods=["POST"], dependencies=[ADMIN])
    async def system_routes(request: Request, rest: str) -> Response:
        return await forward(request, f"/api/system/{rest}")

    # ---- the web app ---------------------------------------------------------------

    dist = settings.web_dist

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        if not (dist / "index.html").is_file():
            raise HTTPException(404, "the web app is not built: run `npm run build` in console/web")
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(dist):
            return FileResponse(candidate)
        if path.startswith(_STATIC_DIRS):
            raise HTTPException(404, f"no file /{path}")
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app
