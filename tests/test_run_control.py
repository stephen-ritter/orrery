"""Run control: commands apply between ticks, are logged with their tick, and never change a run."""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sim.lockstep import LockstepChannel, LockstepDriver, trajectory_sha256
from sim.run_control import RunControl, send_command


class _FakeTotalSim:
    """A clock that advances one second per scan."""

    def __init__(self) -> None:
        self.CurrentNanos = 0

    @property
    def NextTaskTime(self) -> int:
        return self.CurrentNanos + 1_000_000_000

    def SingleStepProcesses(self) -> None:
        self.CurrentNanos += 1_000_000_000


class _FakeSim:
    def __init__(self) -> None:
        self.TotalSim = _FakeTotalSim()

    def activeEvents(self) -> tuple[()]:
        return ()


def _driver(pace: float = 0.0) -> LockstepDriver:
    """A standalone driver whose measured rate depends on sim time, so its digest has content."""
    sim = _FakeSim()
    channel = LockstepChannel(
        name="solo",
        gyro=lambda: np.array([math.sin(sim.TotalSim.CurrentNanos * 1e-9), 0.1, 0.0]),
        apply_torque=lambda torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
    )
    return LockstepDriver(sim, control_period_s=1.0, channels=[channel], pace=pace)


def _fly(driver: LockstepDriver, until: float) -> threading.Thread:
    thread = threading.Thread(target=driver.run_to, args=(until,), daemon=True)
    thread.start()
    return thread


def _wait_for(predicate: Any, timeout: float = 10.0) -> None:  # noqa: ANN401 - a callable
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.01)


def test_an_applied_command_is_logged_with_its_tick(tmp_path: Path) -> None:
    """A served command replies with its tick and lands in the events file as one JSON line."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    events = tmp_path / "events.jsonl"
    control = RunControl(endpoint, events)
    control.register("ping", lambda command: {"echo": command.get("value")})
    replies: list[dict[str, Any]] = []
    sender = threading.Thread(
        target=lambda: replies.append(send_command(endpoint, {"kind": "ping", "value": 7}, 5.0))
    )
    sender.start()
    try:
        assert control.serve(tick=12, sim_time_s=3.5, timeout_s=5.0) == 1
        sender.join(5.0)
    finally:
        control.close()
    assert replies == [{"ok": True, "kind": "ping", "echo": 7, "tick": 12, "sim_time_s": 3.5}]
    lines = events.read_text().splitlines()
    assert len(lines) == 1, lines
    event = json.loads(lines[0])
    assert (event["kind"], event["args"], event["tick"]) == ("ping", {"value": 7}, 12)


def test_an_unknown_kind_is_refused_and_not_logged(tmp_path: Path) -> None:
    """A command with no handler gets ok=false and leaves the events file untouched."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    events = tmp_path / "events.jsonl"
    control = RunControl(endpoint, events)
    replies: list[dict[str, Any]] = []
    sender = threading.Thread(
        target=lambda: replies.append(send_command(endpoint, {"kind": "warp"}, 5.0))
    )
    sender.start()
    try:
        control.serve(tick=1, sim_time_s=0.0, timeout_s=5.0)
        sender.join(5.0)
    finally:
        control.close()
    assert replies[0]["ok"] is False and "warp" in replies[0]["error"], replies
    assert not events.exists()


def test_a_world_that_never_reaches_a_boundary_times_out(tmp_path: Path) -> None:
    """``send_command`` raises TimeoutError when nobody serves the socket."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    control = RunControl(endpoint)
    try:
        with pytest.raises(TimeoutError, match="tick boundary"):
            send_command(endpoint, {"kind": "pause"}, 0.2)
    finally:
        control.close()


def test_pause_holds_the_next_tick_until_resume(tmp_path: Path) -> None:
    """While paused no tick runs; resume continues from the held tick."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver()
    control = RunControl(endpoint, tmp_path / "events.jsonl")
    driver.attach_control(control)
    thread = _fly(driver, math.inf)
    try:
        _wait_for(lambda: driver.frame >= 3)
        paused = send_command(endpoint, {"kind": "pause"}, 5.0)
        assert paused["paused"] is True and paused["tick"] == driver.frame, paused
        held = driver.frame
        time.sleep(0.5)
        assert driver.frame == held, f"ticks ran while paused: {held} -> {driver.frame}"
        resumed = send_command(endpoint, {"kind": "resume"}, 5.0)
        assert (resumed["paused"], resumed["tick"]) == (False, held), resumed
        _wait_for(lambda: driver.frame > held + 2)
    finally:
        driver.request_stop()
        thread.join(5.0)
        control.close()
    kinds = [json.loads(line)["kind"] for line in (tmp_path / "events.jsonl").read_text().split()]
    assert kinds == ["pause", "resume"], kinds


def test_a_run_started_on_hold_waits_after_its_first_tick(tmp_path: Path) -> None:
    """A held start runs one tick, takes commands there, and goes on when resumed."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver()
    control = RunControl(endpoint, tmp_path / "events.jsonl")
    driver.attach_control(control, hold=True)
    thread = _fly(driver, math.inf)
    try:
        held = send_command(endpoint, {"kind": "pause"}, 5.0)
        assert (held["paused"], held["tick"]) == (True, 1), held
        time.sleep(0.3)
        assert driver.frame == 1, f"ticks ran while held: {driver.frame}"
        send_command(endpoint, {"kind": "resume"}, 5.0)
        _wait_for(lambda: driver.frame > 3)
    finally:
        driver.request_stop()
        thread.join(5.0)
        control.close()


def test_stop_releases_a_hold(tmp_path: Path) -> None:
    """``request_stop`` ends ``run_to`` while the driver holds a paused tick."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver()
    control = RunControl(endpoint)
    driver.attach_control(control)
    thread = _fly(driver, math.inf)
    try:
        _wait_for(lambda: driver.frame >= 1)
        send_command(endpoint, {"kind": "pause"}, 5.0)
        held = driver.frame
        driver.request_stop()
        thread.join(5.0)
        assert not thread.is_alive(), "a paused run ignored the stop request"
        assert driver.frame == held
    finally:
        control.close()


def test_pace_changes_at_a_tick_and_is_measured(tmp_path: Path) -> None:
    """A new pace applies from the next tick; the reply reports the pace achieved before it."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver(pace=20.0)
    control = RunControl(endpoint)
    driver.attach_control(control)
    thread = _fly(driver, math.inf)
    try:
        _wait_for(lambda: driver.frame >= 10)
        reply = send_command(endpoint, {"kind": "pace", "pace": 5.0}, 5.0)
        assert reply["pace"] == 5.0
        assert reply["achieved"] == pytest.approx(20.0, rel=0.25), reply
        start_tick, start = driver.frame, time.monotonic()
        _wait_for(lambda: driver.frame >= start_tick + 5)
        rate = (driver.frame - start_tick) / (time.monotonic() - start)
        assert rate == pytest.approx(5.0, rel=0.3), f"measured {rate:.2f} sim-s per wall-s"
        unpaced = send_command(endpoint, {"kind": "pace", "pace": None}, 5.0)
        assert unpaced["pace"] is None
        refused = send_command(endpoint, {"kind": "pace", "pace": -1}, 5.0)
        assert refused["ok"] is False, refused
    finally:
        driver.request_stop()
        thread.join(5.0)
        control.close()


def test_a_hold_is_excluded_from_the_awake_clock(tmp_path: Path) -> None:
    """The time spent paused is frozen time, so pacing and ack deadlines skip it."""
    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver(pace=50.0)
    control = RunControl(endpoint)
    driver.attach_control(control)
    thread = _fly(driver, math.inf)
    try:
        _wait_for(lambda: driver.frame >= 3)
        send_command(endpoint, {"kind": "pause"}, 5.0)
        time.sleep(1.0)
        before = driver._awake_now()
        send_command(endpoint, {"kind": "resume"}, 5.0)
        assert driver._frozen_s >= 0.9, f"the hold was not excluded: {driver._frozen_s:.2f} s"
        assert driver._awake_now() - before < 0.5
    finally:
        driver.request_stop()
        thread.join(5.0)
        control.close()


def test_pause_and_pace_changes_leave_the_digest_unchanged(tmp_path: Path) -> None:
    """A run paused, resumed and re-paced hashes the same as one flown straight through."""
    straight = _driver()
    straight.run_to(40.0)

    endpoint = f"ipc://{tmp_path}/control.ipc"
    driver = _driver(pace=40.0)
    control = RunControl(endpoint)
    driver.attach_control(control)
    thread = _fly(driver, 40.0)
    try:
        _wait_for(lambda: driver.frame >= 5)
        send_command(endpoint, {"kind": "pause"}, 5.0)
        time.sleep(0.2)
        send_command(endpoint, {"kind": "pace", "pace": 200.0}, 5.0)
        send_command(endpoint, {"kind": "resume"}, 5.0)
        send_command(endpoint, {"kind": "pace", "pace": None}, 5.0)
        thread.join(10.0)
    finally:
        control.close()
    assert driver.frame == straight.frame
    assert trajectory_sha256(driver.rate_history) == trajectory_sha256(straight.rate_history)
