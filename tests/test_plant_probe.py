"""The single-probe plant runner, graded without a yard.

`scripts/check_plant_probe.sh` exists because four seats (clock, modes, burn,
fuel) were the same script with different nouns, and a seat whose whole file is a
boot hides nothing except its own drift. Deleting those files moves each claim
onto a line in `scripts/verify.sh`, so THIS file is what keeps such a line honest:
a scenario that exists, a probe that imports, a plan that says what will really
run, and no way to reach the docker socket while asking for the plan.

The behavior law that motivated the runner is recorded in the runner's own header
and re-proved here as a shape: the yard is stood DOWN by default, because
measured on 2026-12-09, `check_modes.sh` against a standing yard went red at 268 s
("stuck in stage 'sense'") exactly as the runner did before the default changed.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNNER = "scripts/check_plant_probe.sh"
LADDER = REPO / "scripts" / "verify.sh"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    # RUNTIME=/bin/false: if the runner reached for a container runtime at all,
    # the command it tried would print a name instead of silently booting one.
    return subprocess.run(
        ["bash", RUNNER, *args],
        cwd=REPO,
        env={**os.environ, "RUNTIME": "/bin/false"},
        capture_output=True,
        text=True,
        timeout=180,
    )


def _dry(*args: str) -> str:
    proc = _run(*args, "--dry-run")
    assert proc.returncode == 0, f"--dry-run failed: {proc.stderr[:300]}"
    return proc.stdout


def test_the_plan_is_printed_without_touching_the_yard() -> None:
    """`--dry-run` is the free answer to "what would this gate do"."""
    out = _dry(
        "--name", "MODES", "--scenario", "chief", "--duration", "120", "--probe", "sim.modes_probe"
    )
    assert "plant probe plan: MODES" in out
    assert "sim/scenarios/chief.toml" in out
    assert "sim.modes_probe --instance 0" in out
    assert "gs_tcp downlink :5050 uplink :5051" in out, "the plan must name the real ports"
    assert "/bin/false" not in out, "the plan leaked a runtime call"


def test_a_claim_that_names_nothing_is_refused_before_anything_boots() -> None:
    """A gate line missing a noun is a refused push, not a booted plant."""
    for missing in (
        ["--scenario", "chief", "--probe", "sim.modes_probe"],
        ["--name", "X", "--probe", "sim.modes_probe"],
        ["--name", "X", "--scenario", "chief"],
    ):
        proc = _run(*missing, "--dry-run")
        assert proc.returncode == 2, f"expected refusal for {missing}, got {proc.returncode}"
        assert "required" in proc.stderr, proc.stderr[:200]


def test_a_line_that_names_a_missing_scenario_or_probe_is_refused() -> None:
    """The registry line replaced a whole driver, so ITS nouns are now load-bearing.

    A renamed probe used to cost a boot before the client said anything; the
    runner checks importability first, and this test makes the same check run on
    every gate the ladder points at the runner.
    """
    proc = _run(
        "--name", "X", "--scenario", "no_such_plant", "--probe", "sim.modes_probe", "--dry-run"
    )
    assert proc.returncode == 2 and "no such scenario" in proc.stderr, proc.stderr[:200]

    proc = _run(
        "--name", "X", "--scenario", "chief", "--probe", "sim.probe_that_is_not", "--dry-run"
    )
    assert proc.returncode == 2 and "not an importable module" in proc.stderr, proc.stderr[:200]


def test_repeatable_options_replace_the_default_instead_of_resetting_on_it() -> None:
    """Counting the default's length resets on every append after the first.

    That is how a two-pace law became a one-pace leg and a two-pattern console
    tail became its last word only, in the first draft of this runner.
    """
    out = _dry(
        "--name",
        "CLOCK",
        "--scenario",
        "chief",
        "--probe",
        "sim.clock_probe",
        "--pace",
        "",
        "--pace",
        " --pace",
        "--leg-name",
        "paced",
        "--leg-name",
        "UNPACED",
        "--tail",
        "BSK_LINK",
        "--tail",
        "TIME",
    )
    assert "legs: 2" in out, out
    assert "BSK_LINK|TIME" in out, f"the console tail lost a pattern: {out}"


def test_every_ladder_line_on_the_runner_names_a_real_plant_and_a_real_probe() -> None:
    """Offline mirror: the gate lines that replaced the deleted drivers.

    Parsed from the ladder because that table IS the acceptance run; a gate whose
    scenario or probe drifted must fail here in seconds rather than three minutes
    into a sweep, at the price of one container boot.
    """
    line = re.compile(
        r'"(?:offline|build|live|census)\|([^|]*)\|([^|]*)\|'
        r"(bash scripts/check_plant_probe\.sh[^\"]*)\|"
    )
    gates = line.findall(LADDER.read_text(encoding="utf-8"))
    assert gates, "no ladder line uses the plant runner: did the table change shape?"
    for name, _proves, cmd in gates:
        proc = subprocess.run(
            [
                "bash",
                "-c",
                cmd.replace(
                    "bash scripts/check_plant_probe.sh", f"bash {REPO}/scripts/check_plant_probe.sh"
                )
                + " --dry-run",
            ],
            cwd=REPO,
            env={**os.environ, "RUNTIME": "/bin/false"},
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert proc.returncode == 0, f"{name}: {proc.stderr[:200] or proc.stdout[:200]}"
        assert "plant probe plan:" in proc.stdout, f"{name}: printed no plan"


def test_the_runner_is_a_bench_the_sweep_owns() -> None:
    """tests/test_check_sweep_membership.py polices check_*.sh by NAME.

    The runner keeps that prefix on purpose: one policed file now stands where
    four un-policed twins did, and the membership law can see it in the table.
    """
    assert (REPO / "scripts" / "check_plant_probe.sh").exists()
    assert f"scripts/{Path(RUNNER).name}" in LADDER.read_text(encoding="utf-8")
