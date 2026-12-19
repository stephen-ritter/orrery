"""Control reports each spacecraft's firmware build as the firmware service works through it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from control import backend as backend_module
from control.backend import Failed, ServicesBackend
from control.config import Settings
from control.plan import RunPlan, VehiclePlan
from sim.fleet import ports


class FakeFirmware:
    """A firmware service whose jobs follow a script of states, one per poll."""

    def __init__(self, scripts: dict[str, list[str]]) -> None:
        """Script each vehicle's job states; a job reports one more state per poll."""
        self.scripts = scripts
        self.polls: dict[str, int] = {}

    async def build(
        self, vehicle: str, applist: str, store_header: str, tables_header: str
    ) -> dict[str, Any]:
        """Start a vehicle's job at its first scripted state."""
        self.polls[vehicle] = 0
        return self._job(vehicle)

    async def job(self, job_id: str) -> dict[str, Any]:
        """Return the job at its next scripted state."""
        self.polls[job_id] += 1
        return self._job(job_id)

    def log_url(self, job_id: str) -> str:
        """Return a log address nothing reads."""
        return f"http://firmware/builds/{job_id}/log"

    def _job(self, vehicle: str) -> dict[str, Any]:
        script = self.scripts[vehicle]
        state = script[min(self.polls[vehicle], len(script) - 1)]
        return {"id": vehicle, "stamp": f"{vehicle}-stamp", "state": state, "error": "boom"}


def _plan(*names: str, applists: dict[str, str] | None = None) -> RunPlan:
    """A plan whose spacecraft each have their own app list unless ``applists`` says otherwise."""
    lists = applists or {n: n for n in names}
    vehicles = [VehiclePlan(n, i, ports(i), [], lists[n], "", "") for i, n in enumerate(names)]
    return RunPlan("s", vehicles, "", 0, {})


def _backend(tmp_path: Path, firmware: FakeFirmware) -> ServicesBackend:
    settings = Settings(tmp_path, "http://firmware", "", "", "", (), "", "", "", "", 0)
    services = ServicesBackend(settings)
    services.firmware = firmware  # ty: ignore[invalid-assignment]
    return services


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll without waiting and follow no build logs."""
    real_sleep = asyncio.sleep

    async def no_logs(*_: object) -> None:
        return None

    monkeypatch.setattr(backend_module, "follow_lines", no_logs)
    monkeypatch.setattr(backend_module.asyncio, "sleep", lambda _s: real_sleep(0))


def test_each_spacecraft_moves_from_queued_through_building_to_built(tmp_path: Path) -> None:
    """A stored build is reported as stored; a queued one passes through building to built."""
    firmware = FakeFirmware({"a": ["ready"], "b": ["queued", "queued", "building", "ready"]})
    seen: list[tuple[str, str]] = []
    stamps = asyncio.run(
        _backend(tmp_path, firmware).build(
            _plan("a", "b"), lambda _line: None, None, lambda v, s: seen.append((v, s))
        )
    )
    assert stamps == {"a": "a-stamp", "b": "b-stamp"}
    assert [s for v, s in seen if v == "a"] == ["stored"], f"a went through {seen}"
    b = [s for v, s in seen if v == "b"]
    assert b[0] == "queued" and b[-1] == "built" and "building" in b, f"b went through {b}"
    assert b.index("building") > b.index("queued"), f"b built before it was queued: {b}"


def test_a_failed_build_is_reported_as_failed(tmp_path: Path) -> None:
    """A build the firmware service fails ends in the failed state and fails the run."""
    firmware = FakeFirmware({"a": ["building", "failed"]})
    seen: list[tuple[str, str]] = []
    with pytest.raises(Failed):
        asyncio.run(
            _backend(tmp_path, firmware).build(
                _plan("a"), lambda _line: None, None, lambda v, s: seen.append((v, s))
            )
        )
    assert seen[-1] == ("a", "failed"), f"last state reported: {seen}"


def test_spacecraft_with_the_same_inputs_share_one_build(tmp_path: Path) -> None:
    """Alike spacecraft make one build request and every one of them gets its stamp and states."""
    firmware = FakeFirmware({"a": ["queued", "building", "ready"], "c": ["ready"]})
    seen: list[tuple[str, str]] = []
    plan = _plan("a", "b", "c", applists={"a": "same", "b": "same", "c": "other"})
    stamps = asyncio.run(
        _backend(tmp_path, firmware).build(
            plan, lambda _line: None, None, lambda v, s: seen.append((v, s))
        )
    )
    assert sorted(firmware.polls) == ["a", "c"], f"build requests went to {sorted(firmware.polls)}"
    assert stamps == {"a": "a-stamp", "b": "a-stamp", "c": "c-stamp"}, f"stamps: {stamps}"
    assert [s for v, s in seen if v == "b"] == [s for v, s in seen if v == "a"], (
        f"b did not follow a's build: {seen}"
    )
