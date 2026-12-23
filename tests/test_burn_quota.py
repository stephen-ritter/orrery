"""fcs_burn.h thrusts for exactly the commanded duration, fractional last tick included."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "cfs_mission/mission/apps/fcs/fsw/src"
CC = shutil.which("cc")

HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include "fcs_burn.h"
int main(int argc, char **argv)
{
    const double Start    = atof(argv[1]);
    const double Duration = atof(argv[2]);
    double       ThrustS;
    (void)argc;
    for (int Tick = 1; Tick < 2000; ++Tick)
    {
        ThrustS = FCS_BurnTickThrustS((Start + Tick * FCS_BURN_TICK_S) - Start, Duration);
        if (ThrustS <= 0.0)
        {
            return 0;
        }
        printf("%.9f\n", ThrustS);
    }
    return 1;
}
"""


@pytest.fixture(scope="module")
def quota(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The header compiled into a program that prints each tick's thrust time."""
    if CC is None:
        pytest.skip("no C compiler on PATH")
    work = tmp_path_factory.mktemp("quota")
    source = work / "harness.c"
    source.write_text(HARNESS)
    binary = work / "harness"
    subprocess.run(
        [CC, "-std=c99", "-Wall", "-Werror", f"-I{SRC}", str(source), "-o", str(binary)],
        check=True,
    )
    return binary


@pytest.mark.parametrize("start", [0.0, 1234.1, 2_591_905.3])
@pytest.mark.parametrize(
    ("duration", "frames"),
    [(0.3, 1), (1.0, 1), (1.05, 2), (11.42, 12), (12.0, 12), (900.0, 900), (0.00005, 0)],
)
def test_the_frames_add_up_to_the_duration(
    quota: Path, start: float, duration: float, frames: int
) -> None:
    """Every frame but the last thrusts a full tick; the last thrusts for what remains."""
    argv = [str(quota), repr(start), repr(duration)]
    out = subprocess.run(argv, check=True, capture_output=True, text=True).stdout
    got = [float(line) for line in out.split()]
    assert len(got) == frames, f"{duration} s expected {frames} frames, got {len(got)}"
    assert all(t == 1.0 for t in got[:-1]), f"a frame before the last is partial: {got}"
    assert sum(got) == pytest.approx(duration, abs=1.1e-4), f"{duration} s thrust for {sum(got)} s"
