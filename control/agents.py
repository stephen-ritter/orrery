"""Clients for the services control drives: firmware, flight computers, world, link, render."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

import httpx


class AgentError(RuntimeError):
    """A service refused a request, or did not answer.

    ``status`` is its HTTP status and ``detail`` its own reason, when it answered.
    """

    def __init__(self, message: str, status: int | None = None, detail: str | None = None) -> None:
        """Keep the service's status and reason beside the message."""
        super().__init__(message)
        self.status = status
        self.detail = detail


async def _call(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    timeout: float = 30,
    json: object = None,
    params: Mapping[str, str | int | float] | None = None,
) -> Any:  # noqa: ANN401 - answers are JSON or bytes
    try:
        response = await client.request(method, url, timeout=timeout, json=json, params=params)
    except httpx.HTTPError as exc:
        raise AgentError(f"{method} {url}: {type(exc).__name__}: {exc}") from exc
    if response.status_code >= 400:
        try:
            detail = response.json().get("error", response.text)
        except ValueError:
            detail = response.text
        raise AgentError(
            f"{method} {url}: {response.status_code} {detail}", response.status_code, str(detail)
        )
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    return response.content


async def follow_lines(
    client: httpx.AsyncClient,
    url: str,
    emit: Callable[[str], None],
    *,
    every: float = 0.5,
) -> None:
    """Poll a ``{"lines", "next"}`` log endpoint and emit each new line until cancelled."""
    since = 0
    while True:
        try:
            got = await _call(client, "GET", url, params={"since": since}, timeout=10)
            for line in got.get("lines", []):
                emit(line)
            since = int(got.get("next", since))
        except AgentError:
            pass
        await asyncio.sleep(every)


@dataclass
class Firmware:
    """The firmware service."""

    client: httpx.AsyncClient
    url: str

    async def health(self) -> dict[str, Any]:
        """Return the service's health answer."""
        return await _call(self.client, "GET", f"{self.url}/health", timeout=5)

    async def stamp(
        self, vehicle: str, applist: str, store_header: str, tables_header: str
    ) -> dict[str, Any]:
        """Return the stamp these inputs have and whether the store holds it."""
        body = {
            "vehicle": vehicle,
            "applist": applist,
            "store_header": store_header,
            "tables_header": tables_header,
        }
        return await _call(self.client, "POST", f"{self.url}/stamps", json=body)

    async def build(
        self, vehicle: str, applist: str, store_header: str, tables_header: str
    ) -> dict[str, Any]:
        """Request a build; the answer is ready at once when the store has it."""
        body = {
            "vehicle": vehicle,
            "applist": applist,
            "store_header": store_header,
            "tables_header": tables_header,
        }
        return await _call(self.client, "POST", f"{self.url}/builds", json=body)

    async def job(self, job_id: str) -> dict[str, Any]:
        """Return a build's progress."""
        return await _call(self.client, "GET", f"{self.url}/builds/{job_id}")

    def log_url(self, job_id: str) -> str:
        """Return the build's log endpoint."""
        return f"{self.url}/builds/{job_id}/log"

    async def builds(self) -> list[dict[str, Any]]:
        """Return the stored builds, newest first."""
        return (await _call(self.client, "GET", f"{self.url}/firmware", timeout=10))["builds"]


@dataclass
class FlightComputer:
    """One flight-computer container and the slots it owns."""

    client: httpx.AsyncClient
    url: str
    first: int
    last: int

    def owns(self, slot: int) -> bool:
        """True when this computer hosts ``slot``."""
        return self.first <= slot <= self.last

    async def start(self, slot: int, body: dict[str, Any]) -> dict[str, Any]:
        """Start a core in ``slot``; fetching firmware may take a while on first use."""
        return await _call(self.client, "PUT", f"{self.url}/slots/{slot}", json=body, timeout=120)

    async def stop(self, slot: int) -> dict[str, Any]:
        """Stop the core in ``slot``."""
        return await _call(self.client, "DELETE", f"{self.url}/slots/{slot}", timeout=30)

    async def slot(self, slot: int) -> dict[str, Any]:
        """Return the slot's state."""
        return await _call(self.client, "GET", f"{self.url}/slots/{slot}", timeout=10)

    async def slots(self) -> list[dict[str, Any]]:
        """Return every slot's state."""
        return (await _call(self.client, "GET", f"{self.url}/slots", timeout=10))["slots"]

    def log_url(self, slot: int) -> str:
        """Return the core's log endpoint."""
        return f"{self.url}/slots/{slot}/log"

    async def restart(
        self, slot: int, reset: str = "processor", subtype: int = 5
    ) -> dict[str, Any]:
        """Restart the core in ``slot`` on its workspace with a cFE reset type and subtype.

        A ``processor`` reset keeps the critical data store; ``power_on`` clears it. Files stay.
        """
        return await _call(
            self.client,
            "POST",
            f"{self.url}/slots/{slot}/restart",
            json={"reset": reset, "subtype": subtype},
            timeout=60,
        )

    async def call(self, method: str, path: str, params: dict[str, str]) -> dict[str, Any]:
        """Send a request to one of this computer's endpoints."""
        return await _call(self.client, method, f"{self.url}{path}", params=params, timeout=60)

    @property
    def host(self) -> str:
        """The computer's host name, where its cores' gs_tcp ports listen."""
        return urlsplit(self.url).hostname or "localhost"


class Fleet:
    """Every flight computer, found by asking each configured address which slots it owns."""

    def __init__(self, client: httpx.AsyncClient, urls: tuple[str, ...]) -> None:
        """Know the computers' addresses; ``discover`` asks them about their slots."""
        self.client = client
        self.urls = urls
        self.computers: list[FlightComputer] = []
        self.unreachable: dict[str, str] = {}

    async def discover(self) -> list[FlightComputer]:
        """Ask every flight computer for its slot range."""
        found: list[FlightComputer] = []
        missing: dict[str, str] = {}

        async def ask(url: str) -> None:
            try:
                health = await _call(self.client, "GET", f"{url}/health", timeout=5)
                first, last = health["slots"]
                found.append(FlightComputer(self.client, url, int(first), int(last)))
            except (AgentError, KeyError, ValueError, TypeError) as exc:
                missing[url] = str(exc)

        await asyncio.gather(*(ask(url) for url in self.urls))
        self.computers = sorted(found, key=lambda c: c.first)
        self.unreachable = missing
        return self.computers

    def computer(self, slot: int) -> FlightComputer | None:
        """Return the computer that hosts ``slot``."""
        return next((c for c in self.computers if c.owns(slot)), None)

    @property
    def slot_count(self) -> int:
        """How many slots the reachable computers offer."""
        return sum(c.last - c.first + 1 for c in self.computers)


@dataclass
class World:
    """The world service, or one run on it once bound with :meth:`of`."""

    client: httpx.AsyncClient
    url: str
    run_id: str = ""

    def of(self, run_id: str) -> World:
        """Return this service bound to run ``run_id``."""
        return replace(self, run_id=run_id)

    @property
    def base(self) -> str:
        """The bound run's address on the service."""
        return f"{self.url}/runs/{self.run_id}"

    async def health(self) -> dict[str, Any]:
        """Return the service's health answer."""
        return await _call(self.client, "GET", f"{self.url}/health", timeout=5)

    async def reset(self) -> dict[str, Any]:
        """Stop every world and remove every run."""
        return await _call(self.client, "POST", f"{self.url}/reset", timeout=120)

    async def start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start a world for the bound run."""
        return await _call(self.client, "PUT", self.base, json=body, timeout=60)

    async def draft(self, body: dict[str, Any]) -> dict[str, Any]:
        """Open a scenario for planning before launch under the bound id."""
        return await _call(self.client, "PUT", f"{self.base}/draft", json=body, timeout=150)

    async def state(self) -> dict[str, Any]:
        """Return the bound run's state."""
        return await _call(self.client, "GET", self.base, timeout=10)

    async def stop(self) -> dict[str, Any]:
        """Ask the world to finish at its next tick; returns once it has exited."""
        return await _call(self.client, "POST", f"{self.base}/stop", timeout=90)

    async def remove(self) -> dict[str, Any]:
        """Remove the bound run's workspace once its record is collected."""
        return await _call(self.client, "DELETE", self.base, timeout=30)

    async def control(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send a run-control command; returns once the world applied it at a tick boundary."""
        return await _call(self.client, "POST", f"{self.base}/control", json=command, timeout=45)

    async def events(self) -> bytes:
        """Return the applied run-control commands as JSON lines."""
        raw = await _call(self.client, "GET", f"{self.base}/events.jsonl", timeout=30)
        return raw if isinstance(raw, bytes) else b""

    async def device_trace(self, offset: int) -> bytes:
        """Return whole lines of the pack device trace (``sim/pack_devices.py``) from ``offset``."""
        raw = await _call(
            self.client, "GET", f"{self.base}/devices.jsonl", params={"offset": offset}, timeout=60
        )
        return raw if isinstance(raw, bytes) else b""

    async def samples(self) -> bytes:
        """Return each spacecraft's per-tick samples (``sim/samples.py``)."""
        raw = await _call(self.client, "GET", f"{self.base}/samples.jsonl", timeout=120)
        return raw if isinstance(raw, bytes) else b""

    def log_url(self) -> str:
        """Return the world log endpoint."""
        return f"{self.base}/log"

    async def full_log(self) -> str:
        """Return the world's whole log."""
        raw = await _call(self.client, "GET", f"{self.base}/world.log", timeout=60)
        return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)

    async def track(self, name: str, offset: int) -> bytes:
        """Return whole records of the track file ``name`` from byte ``offset``."""
        raw = await _call(
            self.client, "GET", f"{self.base}/track/{name}", params={"offset": offset}, timeout=60
        )
        return raw if isinstance(raw, bytes) else b""

    async def predict(self, body: dict[str, Any]) -> dict[str, Any]:
        """Snapshot the flying world and start a prediction from it (``sim/predict.py``)."""
        return await _call(self.client, "POST", f"{self.base}/predictions", json=body, timeout=45)

    async def predictions(self) -> list[dict[str, Any]]:
        """Return every prediction of the bound run, oldest first."""
        reply = await _call(self.client, "GET", f"{self.base}/predictions", timeout=30)
        return list(reply.get("predictions", [])) if isinstance(reply, dict) else []

    async def delete_prediction(self, ident: str) -> list[str]:
        """Delete one prediction of the bound run and the plans based on it; return their ids."""
        reply = await _call(self.client, "DELETE", f"{self.base}/predictions/{ident}", timeout=30)
        return [str(i) for i in reply.get("deleted", [])] if isinstance(reply, dict) else []

    async def spread(self, ident: str, body: dict[str, Any]) -> dict[str, Any]:
        """Start flying many copies of a finished prediction (``sim/spread.py``)."""
        return await _call(
            self.client, "POST", f"{self.base}/predictions/{ident}/spread", json=body, timeout=30
        )

    async def drop_spread(self, ident: str) -> dict[str, Any]:
        """Delete a prediction's spread, stopping it if it is being flown."""
        return await _call(
            self.client, "DELETE", f"{self.base}/predictions/{ident}/spread", timeout=30
        )

    async def fly(self, ident: str) -> dict[str, Any]:
        """Schedule a finished plan's burns on the flying run."""
        return await _call(self.client, "POST", f"{self.base}/predictions/{ident}/fly", timeout=45)

    async def withdraw(self, ident: str) -> dict[str, Any]:
        """Drop a flying plan's burns that have not fired."""
        return await _call(
            self.client, "DELETE", f"{self.base}/predictions/{ident}/fly", timeout=45
        )

    async def board(self, ident: str, goal: int) -> dict[str, Any]:
        """The go/no-go board at a flying route's hold."""
        return await _call(
            self.client, "GET", f"{self.base}/predictions/{ident}/gates/{goal}", timeout=30
        )

    async def decide(self, ident: str, goal: int, call: str) -> dict[str, Any]:
        """Send a route's burns up to its next hold on a go, or drop them on a no-go."""
        return await _call(
            self.client,
            "POST",
            f"{self.base}/predictions/{ident}/gates/{goal}",
            json={"call": call},
            timeout=75,
        )

    async def safety(self) -> dict[str, Any] | None:
        """How the live run stands by its approach rules."""
        reply = await _call(self.client, "GET", f"{self.base}/safety", timeout=30)
        return reply.get("safety") if isinstance(reply, dict) else None

    async def abort(self, vehicle: str) -> dict[str, Any]:
        """Drop every plan's burns and fly ``vehicle``'s retreat."""
        return await _call(
            self.client, "POST", f"{self.base}/abort", json={"vehicle": vehicle}, timeout=45
        )

    async def deviation(self, ident: str) -> dict[str, Any] | None:
        """How far the live run is from one finished prediction now."""
        reply = await _call(
            self.client, "GET", f"{self.base}/predictions/{ident}/deviation", timeout=30
        )
        return reply.get("deviation") if isinstance(reply, dict) else None

    async def prediction_track(self, ident: str, name: str, offset: int) -> bytes:
        """Return whole records of one prediction's track file ``name`` from byte ``offset``."""
        raw = await _call(
            self.client,
            "GET",
            f"{self.base}/predictions/{ident}/track/{name}",
            params={"offset": offset},
            timeout=60,
        )
        return raw if isinstance(raw, bytes) else b""

    async def store(self, name: str) -> bytes:
        """Return one camera store as a tar archive."""
        return await _call(self.client, "GET", f"{self.base}/stores/{name}.tar", timeout=300)


@dataclass
class Link:
    """The link service, or one run on it once bound with :meth:`of`."""

    client: httpx.AsyncClient
    url: str
    run_id: str = ""

    def of(self, run_id: str) -> Link:
        """Return this service bound to run ``run_id``."""
        return replace(self, run_id=run_id)

    @property
    def base(self) -> str:
        """The bound run's address on the service."""
        return f"{self.url}/runs/{self.run_id}"

    async def health(self) -> dict[str, Any]:
        """Return the service's health answer."""
        return await _call(self.client, "GET", f"{self.url}/health", timeout=5)

    async def reset(self) -> dict[str, Any]:
        """Stop every run's emulators."""
        return await _call(self.client, "POST", f"{self.url}/reset", timeout=60)

    async def start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start the bound run's emulators."""
        return await _call(self.client, "PUT", self.base, json=body, timeout=30)

    async def stop(self) -> dict[str, Any]:
        """Stop the bound run's emulators."""
        return await _call(self.client, "POST", f"{self.base}/stop", timeout=30)

    async def remove(self) -> dict[str, Any]:
        """Remove the bound run's workspace once its record is collected."""
        return await _call(self.client, "DELETE", self.base, timeout=30)

    def log_url(self, vehicle: str) -> str:
        """Return one emulator's log endpoint."""
        return f"{self.base}/links/{vehicle}/log"

    def crosslink_log_url(self) -> str:
        """Return the crosslink router's log endpoint."""
        return f"{self.base}/crosslinks/log"

    async def commands(self, vehicle: str) -> bytes:
        """Return a line for every command the station sent ``vehicle``."""
        return await _call(self.client, "GET", f"{self.base}/links/{vehicle}/commands", timeout=60)

    async def files(self, vehicle: str) -> bytes:
        """Return the files the ground received from ``vehicle`` as a tar archive."""
        return await _call(
            self.client, "GET", f"{self.base}/links/{vehicle}/files.tar", timeout=300
        )


@dataclass
class Render:
    """The render service, or one run on it once bound with :meth:`of`."""

    client: httpx.AsyncClient
    url: str
    run_id: str = ""

    def of(self, run_id: str) -> Render:
        """Return this service bound to run ``run_id``."""
        return replace(self, run_id=run_id)

    @property
    def base(self) -> str:
        """The bound run's address on the service."""
        return f"{self.url}/runs/{self.run_id}"

    async def health(self) -> dict[str, Any]:
        """Return the service's health answer."""
        return await _call(self.client, "GET", f"{self.url}/health", timeout=5)

    async def reset(self) -> dict[str, Any]:
        """Stop every scryer."""
        return await _call(self.client, "POST", f"{self.url}/reset", timeout=60)

    async def start(self, models: list[str] | None = None) -> dict[str, Any]:
        """Start the bound run's scryer with ``models`` pinned; returns once it listens."""
        return await _call(self.client, "PUT", self.base, timeout=60, json={"models": models or []})

    async def stop(self) -> dict[str, Any]:
        """Stop the bound run's scryer."""
        return await _call(self.client, "POST", f"{self.base}/stop", timeout=30)

    async def remove(self) -> dict[str, Any]:
        """Remove the bound run's frames once they are collected."""
        return await _call(self.client, "DELETE", self.base, timeout=30)

    async def state(self) -> dict[str, Any]:
        """Return the bound run's scryer state."""
        return await _call(self.client, "GET", self.base, timeout=10)

    async def frames(self) -> list[str]:
        """Return the frame file names dumped so far."""
        return (await _call(self.client, "GET", f"{self.base}/frames", timeout=10))["frames"]

    async def frame(self, name: str) -> bytes:
        """Return one frame."""
        return await _call(self.client, "GET", f"{self.base}/frames/{name}", timeout=30)

    def log_url(self) -> str:
        """Return scryer's log endpoint."""
        return f"{self.base}/log"
