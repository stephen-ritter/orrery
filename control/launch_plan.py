"""Fly a plan made before launch from the start of the run it was made for.

The world holds its clock after the first tick while the plan is worked out from where the
spacecraft are, so its burns keep their times at any pace. A plan that turns out worse than
it was before launch is left for the instructor to fly or change.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from control.runs import RunContext, RunError, RunManager

log = logging.getLogger(__name__)

#: Seconds between looks at the world and at a prediction.
POLL_S = 0.5


class PlanProblem(RunError):
    """Why a plan is not flown."""


def choose(entries: list[dict[str, Any]], ident: str) -> dict[str, Any]:
    """Return the finished plan ``ident`` of a draft's predictions."""
    entry = next((e for e in entries if e["id"] == ident), None)
    if entry is None:
        raise PlanProblem(f"nothing named {ident!r} was planned on this scenario text")
    if entry["state"] != "done" or not entry.get("plan"):
        raise PlanProblem(f"{ident} is not a finished plan")
    return entry


def worse(made: dict[str, Any], planned: dict[str, Any]) -> str | None:
    """Say how ``made`` fails where ``planned``, its summary before launch, did not."""

    def missed(summary: dict[str, Any]) -> bool:
        return not (summary.get("route") or {"met": True})["met"]

    def broken(summary: dict[str, Any]) -> bool:
        return bool((summary.get("safety") or {}).get("violations"))

    if missed(made) and not missed(planned):
        return "from the run's start it does not meet every goal"
    if broken(made) and not broken(planned):
        return "from the run's start it breaks the approach rules"
    return None


async def fly_from_start(runs: RunManager, ctx: RunContext, planned: dict[str, Any]) -> None:
    """Work ``planned`` out from the run's start and fly it, holding the clock meanwhile."""
    run_id = ctx.record.id
    try:
        await _hold(runs, run_id)
        runs.note_plan(ctx, state="working")
        made = await _work_out(runs, run_id, planned)
        runs.note_plan(ctx, id=made["id"])
        problem = worse(made["summary"], planned["summary"])
        if problem is not None:
            raise PlanProblem(problem)
        await runs.fly_plan(run_id, made["id"])
        runs.note_plan(ctx, state="flying")
    except RunError as exc:
        runs.note_plan(ctx, state="failed", error=str(exc))
    except Exception as exc:
        log.exception("flying %s on run %s failed", planned["id"], run_id)
        runs.note_plan(ctx, state="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        if ctx.record.clock.paused:
            with contextlib.suppress(RunError):
                await runs.control(run_id, {"kind": "resume"})


async def _hold(runs: RunManager, run_id: str) -> None:
    """Wait for the world to reach its hold, and record the run as paused."""
    while True:
        # The world answers no command until its spacecraft are up.
        with contextlib.suppress(RunError):
            await runs.control(run_id, {"kind": "pause"})
            return
        await asyncio.sleep(POLL_S)


async def _work_out(runs: RunManager, run_id: str, planned: dict[str, Any]) -> dict[str, Any]:
    """Predict ``planned`` from a new snapshot of the run; return it finished."""
    horizon = float(planned["summary"]["horizon_s"])
    start = planned.get("start")
    if planned.get("route"):
        made = await runs.predict(run_id, horizon, 1.0, start=start, route=planned["route"])
        return await _finished(runs, run_id, made["id"])
    coast = await runs.predict(run_id, horizon, 1.0, start=start)
    await _finished(runs, run_id, coast["id"])
    made = await runs.predict(run_id, horizon, 1.0, source=coast["id"], maneuvers=planned["plan"])
    return await _finished(runs, run_id, made["id"])


async def _finished(runs: RunManager, run_id: str, ident: str) -> dict[str, Any]:
    while True:
        entries = await runs.predictions(run_id)
        entry = next((e for e in entries if e["id"] == ident), None)
        if entry is None:
            raise PlanProblem(f"{ident} was deleted while it was worked out")
        if entry["state"] == "done":
            return entry
        if entry["state"] == "failed":
            raise PlanProblem(f"it could not be worked out: {entry.get('error') or 'no reason'}")
        await asyncio.sleep(POLL_S)
