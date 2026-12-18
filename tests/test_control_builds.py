"""Firmware builds started ahead of a run report each spacecraft's state and progress."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from control.builds import FULL_BUILD_LINES, Builds
from control.plan import RunPlan, VehiclePlan
from control.runs import BuildState
from sim.fleet import ports


def _plan(*names: str) -> RunPlan:
    vehicles = [VehiclePlan(n, i, ports(i), [], "", "", "") for i, n in enumerate(names)]
    return RunPlan("s", vehicles, "", 0, {})


class Gate:
    """A builder that logs, reports states, and finishes when the test opens it."""

    def __init__(self, fail: bool = False) -> None:
        """Fail at the end when ``fail``."""
        self.calls = 0
        self.opened = asyncio.Event()
        self.fail = fail

    async def __call__(
        self,
        plan: RunPlan,
        log: Callable[[str], None],
        progress: Callable[[str, BuildState], None],
    ) -> dict[str, str]:
        """Build ``plan``: chief from source, deputy from the store."""
        self.calls += 1
        progress("chief", "building")
        progress("deputy", "stored")
        for _ in range(FULL_BUILD_LINES // 2):
            log("chief: [ 10%] Building C object")
        await self.opened.wait()
        if self.fail:
            raise RuntimeError("chief: firmware build failed")
        progress("chief", "built")
        return {"chief": "a" * 40, "deputy": "b" * 40}


def test_a_build_reports_each_spacecraft_and_ends_built() -> None:
    """Progress follows the log lines; a stored spacecraft is done at once."""

    async def go() -> None:
        gate = Gate()
        builds = Builds(gate)
        build = builds.start(_plan("chief", "deputy"), "text")
        await asyncio.sleep(0)
        now = build.to_json()
        assert now["state"] == "building"
        assert now["vehicles"]["chief"] == {"state": "building", "progress": 0.5}
        assert now["vehicles"]["deputy"] == {"state": "stored", "progress": 1.0}
        gate.opened.set()
        for _ in range(10):
            await asyncio.sleep(0)
        done = builds.get(build.id)
        assert done is not None and done.state == "built", done
        assert done.to_json()["vehicles"]["chief"]["progress"] == 1.0
        assert done.stamps["deputy"] == "b" * 40

    asyncio.run(go())


def test_asking_again_for_the_same_text_follows_the_build_under_way() -> None:
    """A second start for the same text returns the running build; other text starts anew."""

    async def go() -> None:
        gate = Gate()
        builds = Builds(gate)
        first = builds.start(_plan("chief", "deputy"), "text")
        assert builds.start(_plan("chief", "deputy"), "text") is first
        other = builds.start(_plan("chief", "deputy"), "edited")
        assert other is not first
        await asyncio.sleep(0)
        assert gate.calls == 2, f"builder called {gate.calls} times"
        gate.opened.set()
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(go())


def test_a_failed_build_reports_why() -> None:
    """The error reaches the build's followers with the last log lines."""

    async def go() -> None:
        gate = Gate(fail=True)
        builds = Builds(gate)
        build = builds.start(_plan("chief", "deputy"), "text")
        gate.opened.set()
        for _ in range(10):
            await asyncio.sleep(0)
        out = build.to_json()
        assert out["state"] == "failed"
        assert out["error"] == "chief: firmware build failed"
        assert out["log"][-1].startswith("chief:")

    asyncio.run(go())
