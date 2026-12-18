"""control's COSMOS step: recorded in the run, logged, and never in the way of a flight."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from control import backend as backend_module
from control.backend import ServicesBackend
from control.config import Settings
from control.runs import RunContext, RunOptions, RunRecord
from sim.cosmos_ground import Readiness

REPO = Path(__file__).resolve().parents[1]


def _context(tmp_path: Path, lines: list[tuple[str, str]]) -> RunContext:
    record = RunRecord(
        "r1", "pair_ops", "pair_ops", None, "now", "preparing", RunOptions(None), [], []
    )
    shutil.copy(REPO / "sim/scenarios/pair_ops.toml", tmp_path / "pair_ops.toml")
    settings = Settings(tmp_path, "", "", "", "", (), "", "", "", "", 0)
    return RunContext(
        record, tmp_path, settings, lambda s, line: lines.append((s, line)), lambda _s: None
    )


def _backend(tmp_path: Path, cosmos_url: str) -> ServicesBackend:
    settings = Settings(tmp_path, "", "", "", "", (), "", "", "", "", 0, cosmos_url)
    return ServicesBackend(settings)


def test_without_a_cosmos_address_the_run_records_cosmos_off(tmp_path: Path) -> None:
    """No address: nothing is contacted and the record says off."""
    lines: list[tuple[str, str]] = []
    ctx = _context(tmp_path, lines)
    asyncio.run(_backend(tmp_path, "")._ground(ctx))
    assert ctx.record.cosmos == {"state": "off", "detail": "no COSMOS address configured"}


def test_a_prepared_cosmos_is_recorded_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The readiness lands in the run record and a cosmos log line names the plugin.

    The run's ``cosmos_truth`` option decides whether the plugin carries truth targets.
    """
    seen: list[tuple[Path, bool]] = []

    def prepare(scenario: Path, _log: object, _work: Path, *, truth: bool) -> Readiness:
        seen.append((scenario, truth))
        return Readiness("ready", "openc3-cosmos-orrery-0.2.1.gem", ["SAT_CHIEF"], True)

    monkeypatch.setattr(backend_module.cosmos_ground, "prepare", prepare)
    lines: list[tuple[str, str]] = []
    ctx = _context(tmp_path, lines)
    ctx.record.options.cosmos_truth = False
    asyncio.run(_backend(tmp_path, "http://cosmos:2900")._ground(ctx))
    assert seen == [(ctx.scenario_path, False)]
    assert ctx.record.cosmos is not None and ctx.record.cosmos["state"] == "ready"
    assert any(
        s == "cosmos" and "COSMOS ready: openc3-cosmos-orrery-0.2.1.gem installed" in line
        for s, line in lines
    ), lines


def test_an_absent_cosmos_is_logged_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A COSMOS that does not answer is reported, not raised."""
    monkeypatch.setattr(
        backend_module.cosmos_ground,
        "prepare",
        lambda *_a, **_k: Readiness("absent", detail="COSMOS does not answer"),
    )
    lines: list[tuple[str, str]] = []
    ctx = _context(tmp_path, lines)
    asyncio.run(_backend(tmp_path, "http://cosmos:2900")._ground(ctx))
    assert ctx.record.cosmos is not None and ctx.record.cosmos["state"] == "absent"
    assert ("cosmos", "COSMOS not prepared (absent): COSMOS does not answer") in lines
