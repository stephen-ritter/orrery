"""The firmware provenance guard: no check flies flight software it did not build.

`scripts/fleet.sh` and the check drivers start a binary that sits on disk whether
or not it matches the sources that produced it. `scripts/firmware.sh` gives the
missing sentence - a content hash of the mission's inputs, stamped by the build
and demanded by every launcher - and this file is what stops the guard from
becoming folklore again:

* **every** launcher of `container-start` must call it, including the scripts
  someone adds next month, because a guard on one path and not the others is a
  guard that gets bypassed by accident;
* the refusal, the override, and the happy path each say a different true thing,
  so all four are pinned by running the script rather than by reading it;
* the hash's INPUT SET is pinned, because a guard silently narrowed to fewer
  files is the most dangerous kind - it keeps passing. The one deliberate
  narrowing is in there too, and says so: prose is not a build input, because a
  guard that grounds the fleet over a README typo gets switched off.
* the cFS core is fetched from `cfs_mission/cfs.lock` rather than committed, and
  the guard compares what is on disk with that pin: the core drifting off its
  pin is invisible in every other signal this yard produces.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / "scripts" / "firmware.sh"
SCRIPTS = REPO / "scripts"
LOCK = REPO / "cfs_mission" / "cfs.lock"
CORE = REPO / "cfs_mission" / "cFS"

# these guard flights read the real pinned core; a fresh clone has none
needs_core = pytest.mark.skipif(
    not CORE.is_dir(), reason="pinned cFS core not fetched here: scripts/fetch_cfs.sh"
)


def _pin_of_the_lock() -> str:
    """The pin, read by a real TOML parser: a third opinion on the file format.

    The fetcher greps it (it runs before Python is installed) and the guard
    greps it (it runs inside a container that must not depend on the fetcher).
    Both are wrong in the same way if the format moves, so the test reads it
    properly and forces the two shell readers to agree with that.
    """
    with LOCK.open("rb") as handle:
        return str(tomllib.load(handle)["commit"])


# Files whose bytes change the mission binary. If one of these ever stops being
# tracked, the stamp stops describing what the compiler saw, and the guard
# starts passing for the wrong reason.
PROVENANCE_INPUTS = (
    "cfs_mission/mission/orrery_defs/inc/orrery_frames.h",  # the baked registry digest
    "cfs_mission/mission/orrery_defs/eds/bsk_link.xml",  # the link schema
    "cfs_mission/mission/orrery_defs/inc/orrery_part_msgids.h",  # generated identity
    "cfs_mission/mission/orrery_defs/inc/orrery_part_topicids.h",
    "cfs_mission/mission/orrery_defs/targets.cmake",  # which apps are compiled in
    "cfs_mission/mission/apps/bsk_link/fsw/src/bsk_link.c",
)


def _guard(verb: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    # fixed argv, this repo's own script - no shell, no user input
    return subprocess.run(
        ["bash", str(GUARD), verb],
        cwd=REPO,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def _fake_yard(tmp_path: Path, *, with_binary: bool = True) -> dict[str, str]:
    """A launch path pointed at a scratch build tree, so nothing real is touched."""
    exe = tmp_path / "exe"
    exe.mkdir(parents=True, exist_ok=True)
    if with_binary:
        (exe / "core-cpu1").write_text("#!/bin/sh\n", encoding="utf-8")
        (exe / "core-cpu1").chmod(0o755)
    return {"EXE_DIR": str(exe), "STAMP_FILE": str(tmp_path / "orrery_firmware.sha")}


def _run(verb: str, cwd: Path, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["bash", str(GUARD), verb],
        cwd=cwd,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else f"ERROR: {result.stdout}{result.stderr}"


def test_the_hash_means_the_same_thing_from_any_directory(tmp_path: Path) -> None:
    """Pinned because the mission build broke exactly here.

    `git ls-files` answers in paths relative to the REPOSITORY ROOT while callers
    stand where they stand - cfs_mission/build.sh stamps from cfs_mission/, and
    the guard refused to hash a tree it could not resolve. A stamp that differs
    per caller is a guard that fails on Tuesdays for reasons nobody can name.
    """
    from_root = _run("hash", REPO)
    from_mission = _run("hash", REPO / "cfs_mission")
    from_elsewhere = _run("hash", tmp_path)
    assert from_root == from_mission == from_elsewhere, (
        "provenance must not depend on the caller's directory"
    )


@needs_core
def test_a_stamp_taken_in_the_container_checks_out_on_the_host(tmp_path: Path) -> None:
    """The two halves of the guard run in different worlds.

    cfs_mission/build.sh stamps INSIDE orrery-cfs:dev (cwd /work/cfs_mission);
    the launchers check OUTSIDE it. That seam is where the bug lived, so the seam
    is what gets tested - not each half alone.
    """
    env = _fake_yard(tmp_path)
    assert _run("stamp", REPO / "cfs_mission", env).startswith("firmware: stamped")
    checked = _run("check", REPO, env)
    assert checked.startswith("firmware: provenance OK"), checked


def test_the_guard_hash_is_cheap_and_stable() -> None:
    """Two runs agree, and it costs milliseconds enough to run on every launch.

    A pre-flight check that takes seconds gets dropped from the launch path;
    this one hashes the build inputs under `cfs_mission/` (about eighty) and the
    cFS pin in `cfs_mission/cfs.lock`.
    """
    first, second = _guard("hash"), _guard("hash")
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == second.stdout.strip()
    assert len(first.stdout.strip()) == 64


def test_a_missing_input_fails_instead_of_hashing_what_remains(tmp_path: Path) -> None:
    """A guard that prints a hash while complaining is a guard that lies.

    Pinned because the first version of this script did exactly that: the file
    list was piped into `sha256sum | sha256sum | awk`, so a missing input made
    the inner command fail - and the pipeline's exit status belonged to `awk`,
    so a truncated digest came out the other end saying OK. Reproduced here on a
    scratch repo rather than by trusting the fix: the bug needs a tracked file
    that has gone missing, which is one `rm` in a fixture and nothing in a
    developer's tree.
    """
    repo = tmp_path / "repo"
    (repo / "cfs_mission" / "mission").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copy(GUARD, repo / "scripts" / "firmware.sh")
    shutil.copy(REPO / "cfs_mission" / "cfs.lock", repo / "cfs_mission" / "cfs.lock")
    source = repo / "cfs_mission" / "mission" / "app.c"
    source.write_text("void app(void) {}\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["-c", "user.email=t@.invalid", "-c", "user.name=test", "add", "-A"],
        ["-c", "user.email=t@invalid", "-c", "user.name=test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    assert _run("hash", repo).strip(), "the fixture cannot hash its own tracked file"

    source.unlink()  # tracked, and gone: the state a half-checked-out tree produces
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "firmware.sh"), "hash"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0, result.stdout
    assert not result.stdout.strip(), f"a truncated digest escaped as a stamp: {result.stdout!r}"
    assert "missing from the tree" in result.stderr + result.stdout


def test_the_core_is_fetched_and_never_committed() -> None:
    """The core is NASA's, unmodified, and ~500 MB: it may not become our content.

    A submodule keeps it out of the tree too, but at the cost of making the
    upstream repository a participant in `git status`: every accidental edit to
    the core arrives as `modified: cfs_mission/cFS` and is read as noise about
    git instead of as the rule violation it is. So the pin is committed and the
    checkout is ignored - which is only safe while that stays true, hence a test
    that looks rather than trusts.
    """
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "cfs_mission/cFS"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert tracked == [], f"the core is in the index again: {tracked}"

    assert not (REPO / ".gitmodules").exists(), ".gitmodules is back; the pin is the mechanism now"

    ignored = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", "-q", "cfs_mission/cFS/Makefile"],
        check=False,
    )
    assert ignored.returncode == 0, "the core is not ignored, so a build could dirty the tree"

    with LOCK.open("rb") as handle:
        pin = tomllib.load(handle)
    assert pin["checkout"] == "cfs_mission/cFS"
    assert len(pin["commit"]) == 40 and pin["tag"], pin
    assert pin["verify"]["required_paths"], "a pin nobody can check is a rumour"


@pytest.mark.skipif(not CORE.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh")
def test_the_pin_describes_the_core_that_is_actually_here() -> None:
    """The pin is a claim about a directory, and claims get checked.

    This is the one test that runs `--verify` for real: 25 nested repositories
    and all, about half a second. It fails on the day someone checks out a
    different cFS and forgets that the mission's identity includes the core.
    """
    result = subprocess.run(
        ["bash", str(SCRIPTS / "fetch_cfs.sh"), "--verify"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "core OK" in result.stdout, result.stdout


def test_prose_is_not_a_build_input() -> None:
    """A README typo must not ground the fleet - and the exclusion is audited.

    Both halves matter. Including documentation means every sentence that
    improves invalidates a yard of running containers, which trains people to set
    ORRERY_ALLOW_STALE and the guard becomes decoration. Excluding it silently is
    the other failure: a narrowed input set keeps passing. So the exclusion is
    asserted through the script's own `inputs` verb, next to an assertion that
    every file that changes the binary is still in there.
    """
    listed = _guard("inputs").stdout.split()
    assert listed, "the guard reports no inputs at all"
    assert not [path for path in listed if path.endswith(".md")], "prose re-entered the stamp"
    assert "cfs_mission/cfs.lock" not in listed, "the lock is an input twice over"
    for path in PROVENANCE_INPUTS:
        assert path in listed, f"{path} left the stamp: the guard now sees less"


def test_the_pin_moves_the_stamp_without_being_hashed_as_a_file(tmp_path: Path) -> None:
    """A lock comment is prose; the commit inside it is the binary's ancestry.

    The pin therefore enters as a named fact (`cfs-pin <sha>`) rather than as
    bytes, which is what makes rewording the lock harmless and moving it loud.
    """
    baseline = _guard("hash").stdout.strip()
    moved = tmp_path / "cfs.lock"
    moved.write_text(
        LOCK.read_text(encoding="utf-8").replace(_pin_of_the_lock(), "f" * 40),
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(GUARD), "hash"],
        cwd=REPO,
        env={**os.environ, "CFS_LOCK": str(moved)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() != baseline, "a different core would wear the same stamp"


@needs_core
def test_the_guard_and_the_fetcher_read_the_same_pin(tmp_path: Path) -> None:
    """Two readers of `cfs_mission/cfs.lock`, deliberately not one calling the other.

    The guard stamps inside the build container and checks outside it, so it
    cannot depend on the fetcher's CLI; the cost of two parsers is a format that
    could drift silently, and that is what this test is for.
    """
    printed = subprocess.run(
        ["bash", str(SCRIPTS / "fetch_cfs.sh"), "--print"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pin = dict(line.split("=", 1) for line in printed.splitlines())
    assert len(pin["commit"]) == 40, pin

    env = _fake_yard(tmp_path)
    stamped = _run("stamp", REPO / "cfs_mission", env)
    assert pin["commit"][:7] in stamped, f"the guard names a different cFS: {stamped}"
    assert pin["commit"] == _pin_of_the_lock(), "the two readers disagree about the pin"


def test_the_hash_covers_the_inputs_that_change_the_binary() -> None:
    """The guard's input set, pinned by name.

    Narrowing this list silently would turn the guard back into the superstition
    it replaced: it would keep saying OK while the thing it stopped checking was
    exactly what changed.
    """
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--", "cfs_mission"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    for path in PROVENANCE_INPUTS:
        assert path in tracked, f"{path} is no longer tracked - the stamp cannot see it"


def test_an_unstamped_tree_is_refused(tmp_path: Path) -> None:
    """A binary with no stamp is not trusted, just because it exists.

    This is the state every checkout lands in when the guard is introduced, and
    the message has to say the one useful thing: rebuild once.
    """
    result = _guard("check", _fake_yard(tmp_path))
    assert result.returncode == 1
    assert "no provenance stamp" in result.stdout


def test_a_missing_binary_is_refused_with_the_build_command(tmp_path: Path) -> None:
    """No firmware is not a mystery to be deduced; it is a command to run."""
    result = _guard("check", _fake_yard(tmp_path, with_binary=False))
    assert result.returncode == 1
    assert "nothing built" in result.stdout
    assert "build.sh all" in result.stdout, "the refusal should hand over the fix"


def test_a_mismatched_stamp_is_refused_loudly(tmp_path: Path) -> None:
    """The headline of the refusal is the sentence, not an exit code."""
    env = _fake_yard(tmp_path)
    Path(env["STAMP_FILE"]).write_text("0" * 64 + "\n", encoding="utf-8")

    result = _guard("check", env)
    assert result.returncode == 1
    assert "NOT BUILT FROM THIS TREE" in result.stdout
    assert "stamped 000000000000" in result.stdout


@needs_core
def test_a_matching_stamp_launches_and_records_which_firmware(tmp_path: Path) -> None:
    """Success is not silent: the short hash lands in every check log."""
    env = _fake_yard(tmp_path)
    want = _guard("hash").stdout.strip()

    stamp = _guard("stamp", env)
    assert stamp.returncode == 0, stamp.stderr
    assert Path(env["STAMP_FILE"]).read_text(encoding="utf-8").strip() == want

    result = _guard("check", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "provenance OK" in result.stdout
    assert want[:12] in result.stdout


def test_the_override_flies_with_a_banner(tmp_path: Path) -> None:
    """ORRERY_ALLOW_STALE=1 is allowed and cannot be mistaken for a clean run."""
    env = _fake_yard(tmp_path)
    Path(env["STAMP_FILE"]).write_text("0" * 64 + "\n", encoding="utf-8")

    result = _guard("check", {**env, "ORRERY_ALLOW_STALE": "1"})
    assert result.returncode == 0
    assert "STALE FLYING" in result.stdout


def test_every_container_launcher_demands_provenance() -> None:
    """Every script that launches `container-start` must ask what built it.

    The guard's value is that it covers the paths nobody remembers - including
    `scripts/fly_fleet.sh` run straight from a shell, bypassing the runner.
    A new launcher that forgets the check fails here, naming itself. The count
    floor only proves the glob found the yard; the invariant is the forgotten
    list, so deleting a launcher never weakens this test.
    """
    # The launch forms are `./container-start` (a hand-run craft) and `$COMPOSE up`
    # (the yard, which is how every craft is raised now that the seat drivers are gone).
    # A count floor of three was a fact about the old fleet, not about the law: it would
    # have failed on a tree that had simply become smaller and quieter. What still matters
    # is that a launcher exists to be guarded, and that none of them forgot the stamp.
    launchers = sorted(
        p
        for p in SCRIPTS.glob("*.sh")
        if "./container-start" in (text := p.read_text()) or "$COMPOSE up" in text
    )
    assert launchers, "no script launches a craft: this guard's subject has moved, name where"

    forgotten = [
        p.name
        for p in launchers
        if "firmware.sh" not in p.read_text() or 'firmware.sh" check' not in p.read_text()
    ]
    assert not forgotten, f"launchers that would fly unverified firmware: {forgotten}"


def test_fleet_sh_guards_launch_not_shutdown() -> None:
    """Bringing a stale yard DOWN must always be possible.

    A guard on the down path would be a guard that traps an operator unable
    to stop a fleet - which is how people end up disabling guards. The
    provenance check lives in the launch path (scenario_up, after compose's
    mission init has built what it found); the down branch stays clean.
    """
    text = (SCRIPTS / "fleet.sh").read_text()
    down = text.index("    down)")
    down_branch = text[down : text.index("    status)")]
    assert "firmware.sh" not in down_branch, "the down path grew a trap"
    launch = text[: text.index("legacy_pids_down()")]
    assert 'firmware.sh" check' in launch, "the launch path lost its provenance check"


def test_the_mission_build_stamps_itself() -> None:
    """A stamp nobody remembers to take is a stamp that quietly goes stale."""
    text = (REPO / "cfs_mission" / "build.sh").read_text()
    assert "firmware.sh" in text, "the build no longer stamps its own provenance"
    stamped = {
        "build": "build)   build && stamp",
        "install": "install) install && stamp",
        "all": "all)     prep && build && install && stamp",
    }
    for verb, expected in stamped.items():
        assert expected in text, f"the {verb} verb no longer stamps its provenance"


def test_the_eds_archive_is_rebuilt_when_the_xml_moves(tmp_path: Path) -> None:
    """The FSW schema archive is judged FRESH, not merely present.

    Measured on the power rung: firmware rebuilt hours after the EDS XML grew
    PowerState still linked the morning's ``orrery_eds_db.a``, because
    ``edslink_prep`` recompiled it only when it was entirely absent - and
    bsk_link's runtime guard woke the next bench with "PowerState is 0 bytes
    in schema but 56 in the registry table", a true message naming the wrong
    knob. The keeper is cmake's own mtime law, stated where the build had
    been pretending existence was freshness: pinned by reading build.sh,
    then exercised with the same find condition over a planted archive.
    """
    text = (REPO / "cfs_mission" / "build.sh").read_text()
    assert re.search(
        r"""find\s+"[^"]*orrery_defs/eds"\s+-name\s+'\*\.xml'\s+-newer\s+"\$archive\"""",
        text,
    ), "edslink_prep must rebuild the schema archive when any EDS XML is newer than it"

    # the mtime condition itself, over the same find one way and then the other
    eds = tmp_path / "orrery_defs" / "eds"
    eds.mkdir(parents=True)
    archive = tmp_path / "obj" / "orrery_eds_db.a"
    archive.parent.mkdir()
    archive.write_bytes(b"")
    old = time.time() - 3600.0
    os.utime(archive, (old, old))
    (eds / "bsk_link.xml").write_text('<Container name="PowerState"/>\n', encoding="utf-8")
    probe = 'find "$1" -name \'*.xml\' -newer "$2" | grep -q .'
    stale = subprocess.run(["bash", "-c", probe, "x", str(eds), str(archive)], check=False)
    assert stale.returncode == 0, "an XML newer than the archive must read stale"
    future = time.time() + 3600.0
    os.utime(archive, (future, future))
    fresh = subprocess.run(["bash", "-c", probe, "x", str(eds), str(archive)], check=False)
    assert fresh.returncode != 0, "an archive newer than every XML must not rebuild"


# --- the factory face (FIRMWARE-FACTORY step 1a): one stamp per bird ---------------


def test_a_vehicle_stamp_hashes_its_own_fragment(tmp_path: Path) -> None:
    """ORRERY_VEHICLE swaps the hashed fragment: chief's stamp over chief's organs.

    The union face's law (the fragment is part of the stamped fact while it
    exists) re-lands per bird, and the two faces must not see each other's
    lists: a vehicle stamp never carries the union fragment, the union stamp
    never carries a vehicle's.
    """
    frag = REPO / "cfs_mission" / "mission" / "orrery_defs" / "mission_applist_testveh.cmake"
    env = {"ORRERY_VEHICLE": "testveh"}
    try:
        frag.write_text("set(ORRERY_SCENARIO_APPLIST fcs)\n", encoding="utf-8")
        listed = _guard("inputs", env).stdout.split()
        assert any(p.endswith("mission_applist_testveh.cmake") for p in listed)
        assert not any(p.endswith("defs/mission_applist.cmake") for p in listed)
        first = _guard("hash", env).stdout
        frag.write_text("set(ORRERY_SCENARIO_APPLIST fcs cam)\n", encoding="utf-8")
        assert _guard("hash", env).stdout != first, "the stamp ignored a changed organ list"
    finally:
        frag.unlink(missing_ok=True)


def test_a_vehicle_stamp_without_its_fragment_refuses(tmp_path: Path) -> None:
    """A guard that sees less keeps passing - so refuse.

    A missing vehicle fragment is a refusal, not a narrower hash.
    """
    missing = _guard("inputs", {"ORRERY_VEHICLE": "testveh"})
    assert missing.returncode != 0
    assert "needs its fragment" in missing.stderr


def test_a_vehicle_name_that_names_no_plane_is_refused(tmp_path: Path) -> None:
    """The name reaches paths twice (plane dir, stamp file): check at the door."""
    for bad in ("Bad Name", "../outside", "chief/../deputy"):
        result = _guard("inputs", {"ORRERY_VEHICLE": bad})
        assert result.returncode != 0, f"{bad!r} reached a path unchecked"


def test_the_union_face_is_untouched_by_the_factory_face() -> None:
    """Step (1a) is additive: no ORRERY_VEHICLE, every historic path applies.

    The union stamp still lands at mission/build/, still hashes the union
    fragment alone (when the yard has landed one), and equals its own twin
    run for run - the yard the fleet is standing in did not move.
    """
    first = _guard("hash")
    second = _guard("hash")
    assert first.returncode == 0 and first.stdout == second.stdout
    listed = _guard("inputs").stdout.split()
    assert not any("mission_applist_" in p for p in listed)


def test_the_factory_face_is_a_launcher_fact_not_a_mount_accident() -> None:
    """ORRERY_FACTORY is read once, defaults OFF, and drives every per-bird door.

    Step (1b)'s laws, pinned as document facts on both launchers. The face
    must never be autodetected from planes that happen to exist on disk -
    that coincidence is the poisoning doctrine's named enemy - so the
    switch's default is the test's first demand. Then the doors: the
    factory face lands per-bird fragments and tables (a union fragment
    beside a factory up would be a second authority nobody invoked), the
    boot door grades every craft against ITS OWN plane's stamp, and a
    factory container mounts its plane and must SAY the scenario-door
    sentence in its boot log - a factory boot that is not on a plane is
    a refused boot, not a badge. (The badge once flew without the plane:
    the first factory-labeled fly mounted only the repo, and the run
    silently flew the union. This test is why that cannot recur.)
    """
    text = (SCRIPTS / "fleet.sh").read_text()
    assert "ORRERY_FACTORY:-0" in text, "fleet.sh never reads the switch or defaults it wrong"

    fleet = (SCRIPTS / "fleet.sh").read_text()
    assert 'ORRERY_VEHICLE="${_fact%% *}" bash "$REPO/scripts/firmware.sh" check' in fleet
    assert "emit_applist --sweep-all" in fleet, "down left factory fragments standing"

    # The per-bird plane used to be mounted by `scripts/fly_fleet.sh`; the yard is the only
    # launcher now, so the same law is pinned where it lives today: the launcher DECLARES
    # each bird's plane and compose mounts that declaration. A mount that happens to exist
    # is the poisoning doctrine's named enemy, which is why both ends of the handover are
    # asserted rather than one.
    assert "ORRERY_PLANE_" in fleet and "mission/build-" in fleet, (
        "fleet.sh no longer declares each factory bird's plane: the face would be chosen by "
        "which build directory happens to be on disk"
    )
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert (
        "${ORRERY_PLANE_CHIEF:-./cfs_mission/mission/build}:/work/cfs_mission/mission/build"
        in compose
    ), "compose no longer mounts the declared plane: a factory boot would silently fly the union"
    # and the boot wait still demands the sentence that proves the craft woke through
    # the scenario door rather than a table somebody left on disk
    assert 'grep -q "startup table: scenario door"' in fleet, (
        "the boot wait stopped demanding the door"
    )
