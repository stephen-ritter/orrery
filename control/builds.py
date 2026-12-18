"""Firmware builds started ahead of a run, followed by whoever asked for them.

A build covers every spacecraft of one scenario text; asking again for the same text while
it builds returns the same build. Progress counts each spacecraft's build log lines
against a full build's, so it is an estimate that ends at 1 when the build does.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from control.plan import RunPlan
from control.runs import BuildState

#: Log lines a spacecraft's full firmware build writes, near enough for a progress bar.
FULL_BUILD_LINES = 1000
#: Builds kept for their followers after they end.
KEEP = 20
#: Log lines a build keeps for its followers.
TAIL = 200

Builder = Callable[
    [RunPlan, Callable[[str], None], Callable[[str, BuildState], None]],
    Awaitable[dict[str, str]],
]


@dataclass
class Build:
    """One scenario's firmware build: each spacecraft's state, log lines and the outcome."""

    id: str
    stem: str
    key: str
    started: float
    vehicles: dict[str, BuildState]
    lines: dict[str, int]
    state: Literal["building", "built", "failed"] = "building"
    error: str | None = None
    stamps: dict[str, str] = field(default_factory=dict)
    log: deque[str] = field(default_factory=lambda: deque(maxlen=TAIL))

    def progress(self, vehicle: str) -> float:
        """Return how far ``vehicle``'s build is, from 0 to 1."""
        state = self.vehicles[vehicle]
        if state in ("built", "stored"):
            return 1.0
        if state != "building":
            return 0.0
        return min(0.95, self.lines[vehicle] / FULL_BUILD_LINES)

    def to_json(self) -> dict[str, Any]:
        """Describe the build for the console."""
        return {
            "id": self.id,
            "stem": self.stem,
            "state": self.state,
            "error": self.error,
            "started": self.started,
            "vehicles": {
                name: {"state": state, "progress": round(self.progress(name), 3)}
                for name, state in self.vehicles.items()
            },
            "stamps": self.stamps,
            "log": list(self.log)[-40:],
        }


class Builds:
    """Start and follow firmware builds; one at a time per scenario text."""

    def __init__(self, build: Builder) -> None:
        """Build with ``build``: the services backend's, in the app."""
        self._build = build
        self._builds: dict[str, Build] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def get(self, build_id: str) -> Build | None:
        """Return a build by id, or None."""
        return self._builds.get(build_id)

    def start(self, plan: RunPlan, text: str) -> Build:
        """Start building ``plan``'s firmware, or return the build already under way for it."""
        key = hashlib.sha256(f"{plan.stem}\0{text}".encode()).hexdigest()
        for build in self._builds.values():
            if build.key == key and build.state == "building":
                return build
        names = [v.name for v in plan.vehicles]
        build = Build(
            id=uuid.uuid4().hex[:12],
            stem=plan.stem,
            key=key,
            started=time.time(),
            vehicles=dict.fromkeys(names, "waiting"),
            lines=dict.fromkeys(names, 0),
        )
        self._builds[build.id] = build
        for old in list(self._builds)[:-KEEP]:
            if self._builds[old].state != "building":
                del self._builds[old]
        task = asyncio.create_task(self._run(build, plan))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return build

    async def _run(self, build: Build, plan: RunPlan) -> None:
        def log(line: str) -> None:
            build.log.append(line)
            name = line.split(":", 1)[0]
            if name in build.lines:
                build.lines[name] += 1

        def progress(vehicle: str, state: BuildState) -> None:
            build.vehicles[vehicle] = state

        try:
            build.stamps = await self._build(plan, log, progress)
            build.state = "built"
        # A failed build reports why to its followers, whatever failed.
        except Exception as exc:
            build.state = "failed"
            build.error = str(exc) or type(exc).__name__
