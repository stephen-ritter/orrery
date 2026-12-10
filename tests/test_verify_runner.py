"""The check runner: properties the runner itself must keep.

`scripts/verify.sh` has now failed in production twice, both times for the same
reason: a check is executed in a CHILD shell (`timeout … bash -c "$cmd"`), and the
build check was first a shell function the child could not see (rc=127), then a
function whose `$REPO` reached the child as a name rather than a value
(`docker: invalid spec: :/work`, rc=125). Both were invisible to every offline
mirror, because nothing imported the runner - so the runner gets its own tests.

These are cheap on purpose (`--list` is side-effect-free): a runner whose guards
cost minutes is a runner people bypass.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUNNER = REPO / "scripts" / "verify.sh"
TEXT = RUNNER.read_text(encoding="utf-8")

# Commands must be resolvable without this file's environment; a token list is
# also the honest description of what a teardown needs installed.
ALLOWED_ENTRY = re.compile(r'^\s*"(?P<entry>(?:offline|build|live|census)\|[^"]*)"\s*$')


def gate_entries() -> list[dict[str, str]]:
    """The GATES table, parsed rather than trusted.

    Parsed from the shell source because that table IS the acceptance ladder: if
    a test kept its own copy of the list, the two could disagree and the runner
    would quietly teardown fewer checks than the suite claims exist.
    """
    rows: list[dict[str, str]] = []
    for line in TEXT.splitlines():
        match = ALLOWED_ENTRY.match(line)
        if not match:
            continue
        fields = match.group("entry").split("|")
        assert len(fields) == 5, f"a check row must be tier|name|proves|cmd|tag: {line}"
        tier, name, proves, cmd, tag = fields
        rows.append({"tier": tier, "name": name, "proves": proves, "cmd": cmd, "tag": tag})
    return rows


def test_the_table_is_not_empty_or_hollow() -> None:
    """A runner that silently selected nothing would report a green teardown."""
    checks = gate_entries()
    assert len(checks) >= 8, f"the ladder lost entries: {len(checks)} checks"
    for check in checks:
        assert check["proves"], f"{check['name']}: a check that proves nothing is a sleep"
        assert check["cmd"], f"{check['name']}: no command"
    assert {g["tier"] for g in checks} == {"offline", "build", "live"}, (
        "the ladder schedules in exactly three tiers; a fifth would be work that no "
        "test knows to run and no map knows to owe"
    )
    # THE one live check. This is the whole point of the rework, so it is pinned:
    # forty-eight gates each raising their own satellite became one mission flown
    # through the project's capabilities. A second live entry is allowed only when
    # someone can say out loud why one timeline could not carry the claim.
    live = [g["name"] for g in checks if g["tier"] == "live"]
    assert live == ["mission"], f"the live tier must be the mission alone, found {live}"


def test_no_gate_depends_on_the_runners_own_environment() -> None:
    """The rc=125 invariant, stated once: check commands are argv, not prose.

    A `$` in a check command means it needs a variable this shell happens to have,
    and the child shell does not happen to have it. That is how the mission build
    asked docker to mount `:/work`.
    """
    offenders = [g["name"] for g in gate_entries() if "$" in g["cmd"] or "`" in g["cmd"]]
    assert not offenders, (
        f"check commands must be literal argv or script paths (the child shell has "
        f"none of this file's variables): {offenders}"
    )


def test_no_gate_is_a_shell_function() -> None:
    """`export -f` is the shape that failed twice; forbid the shape, not the case."""
    assert "export -f" not in TEXT, (
        "a check that is a shell function is invisible to `bash -c` (rc=127) - "
        "give it a script, which is also what a human would type"
    )


def test_every_gate_target_exists() -> None:
    """Renaming a check driver must fail here, not three minutes into a teardown."""
    for check in gate_entries():
        for target in re.findall(r"(?:scripts|edslink|cfs_mission)/[\w./-]+", check["cmd"]):
            path = REPO / target
            assert path.exists(), f"{check['name']}: {target} does not exist"
        first = check["cmd"].split()[0]
        assert subprocess.run(
            ["bash", "-c", 'command -v "$1"', "bash", first],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip(), f"{check['name']}: child shell cannot resolve {first!r}"


def test_the_blocked_rule_runs_before_the_fleet_is_touched() -> None:
    """A broken build must not even take the operator's fleet down.

    Ordering is the whole rule: report BLOCKED before the teardown, or the runner
    destroys the standing orrery on its way to refusing to use it.
    """
    blocked = TEXT.index('"BLOCKED"')
    teardown = TEXT.index("tearing down the fleet")
    assert blocked < teardown, "the live-tier BLOCKED check must precede the fleet teardown"
    assert "BUILD_BROKEN" in TEXT


def test_tiers_are_cumulative_and_cheap_to_inspect() -> None:
    """`--tier live` also runs offline and build, and `--list` proves it free.

    This is the design that keeps live checks from flying a stale build directory:
    `fleet.sh` boots the ALREADY-BUILT container-start, so a live-only request is
    a request to fly firmware nobody compiled.
    """

    def tiers(*args: str) -> set[str]:
        result = subprocess.run(
            ["bash", str(RUNNER), *args],
            cwd=REPO,
            env={**os.environ, "GIT_DIR": ""},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return set(re.findall(r"\[(offline|build|live)\s*\]", result))

    assert tiers("--tier", "offline", "--list") == {"offline"}
    assert tiers("--tier", "build", "--list") == {"offline", "build"}
    assert tiers("--list") == {"offline", "build", "live"}, "live must imply build"


def _listed(*args: str) -> str:
    """The plan, printed free: --list never touches orrery."""
    result = subprocess.run(
        ["bash", str(RUNNER), "--list", *args],
        cwd=REPO,
        env={**os.environ, "GIT_DIR": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_only_accepts_a_list_so_a_targeted_reflight_costs_one_sweep() -> None:
    """Two gates asked for, one plant teardown paid.

    A single fragment forced a choice between flying unrelated gates one plant at
    a time and flying the whole census "to be safe" - the exact reflex this rework
    exists to remove. A fragment that matches nothing must still match nothing:
    a typo that quietly selected everything would be worse than no flag at all.
    """
    single = _listed("--only", "mission")
    assert "] mission" in single, single
    assert "] ruff" not in single, "a single fragment matched beyond its name"

    listed = _listed("--only", "mission,ruff")
    assert "] ruff" in listed, f"--only list dropped ruff: {listed}"
    assert "] mission" in listed, f"--only list dropped mission: {listed}"

    assert _listed("--tier", "offline").count("[offline]") == 4, "the offline tier changed shape"
    assert not [
        ln for ln in _listed("--only", "no_such_gate").splitlines() if ln.startswith("  [")
    ], "a fragment that names nothing selected something"


def test_an_unknown_tier_is_refused_rather_than_flying_everything() -> None:
    """A typo'd tier must fail loudly, never silently mean "no checks"."""
    result = subprocess.run(
        ["bash", str(RUNNER), "--tier", "liv"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "no such tier" in result.stderr


def test_every_live_gate_names_the_driver_it_runs() -> None:
    """Live checks are the fleet ladder: each must be a driver in scripts/.

    A live check that is an inline blob of docker and python is a check whose
    verdict cannot be reproduced by hand at 2 a.m.
    """
    for check in gate_entries():
        if check["tier"] == "live":
            assert check["cmd"].startswith("bash scripts/"), (
                f"{check['name']}: live checks run a driver script, not an inline blob"
            )
