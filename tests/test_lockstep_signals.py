"""A stop signal never interrupts a Basilisk step: it waits for the step, then stops the run."""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Iterator

import numpy as np
import pytest

from sim.lockstep import STOP_SIGNALS, LockstepDriver, stop_signals_held


@pytest.fixture
def handled() -> Iterator[list[str]]:
    """Record each SIGTERM the process handles; restore the handler afterwards."""
    seen: list[str] = []
    previous = signal.signal(signal.SIGTERM, lambda *_: seen.append("handled"))
    yield seen
    signal.signal(signal.SIGTERM, previous)


def test_a_stop_signal_waits_until_the_step_returns(handled: list[str]) -> None:
    """SIGTERM sent to the stepping thread mid-step is handled after the step, not during it."""
    with stop_signals_held():
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGTERM)
        time.sleep(0.05)
        handled.append("step done")
    assert handled == ["step done", "handled"], handled
    assert not STOP_SIGNALS & signal.pthread_sigmask(signal.SIG_BLOCK, []), "signals left held"


class _TotalSim:
    """A clock of half-second scans that records the signal mask during each."""

    def __init__(self) -> None:
        self.CurrentNanos = 0
        self.masks: list[set[int]] = []

    @property
    def NextTaskTime(self) -> int:
        return self.CurrentNanos + 500_000_000

    def SingleStepProcesses(self) -> None:
        self.masks.append(set(signal.pthread_sigmask(signal.SIG_BLOCK, [])))
        self.CurrentNanos += 500_000_000


class _Sim:
    def __init__(self) -> None:
        self.TotalSim = _TotalSim()

    def activeEvents(self) -> tuple[()]:
        return ()


def test_the_driver_steps_basilisk_with_stop_signals_held() -> None:
    """Every scan runs with SIGINT and SIGTERM held."""
    sim = _Sim()
    driver = LockstepDriver(
        sim,
        control_period_s=1.0,
        gyro=lambda: np.zeros(3),
        apply_torque=lambda _torque: None,
        truth_provider=lambda: b"",
        kp=np.zeros(3),
        lockstep=False,
    )
    try:
        driver.run_to(0.5)
    finally:
        driver.close()
    assert sim.TotalSim.masks, "the driver stepped nothing"
    for mask in sim.TotalSim.masks:
        assert STOP_SIGNALS <= mask, f"a scan ran with {mask} held"
