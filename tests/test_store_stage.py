"""The store stage's rule, pinned where it lives: scripts/store_stage.sh.

A frame in `/cf/img` is a claim that THIS craft's camera saw something, and the
store's inventory is the census that says so. Both live in the host build tree,
which survives every `down`, so a craft that boots into a stage someone else
filled adopts their frames: an inventory of files this flight can never have
made, a queue spending receipts never earned here, and an "empty store lists no
files" assertion reading someone else's afternoon.

The fence is old; its COVERAGE was the defect. It stood only in `scripts/fleet.sh
up`, and orrery has a second road into a flight - a launcher that `docker run`s
its own craft and flies the world on the host venv never passes through `up`. That
run woke a "no camera declared" check on frames a previous camera flight had
recorded, and failed its empty-store precondition on inherited bytes while the
claim it exists to grade (the camera stayed asleep) passed. So the rule moved into
one script that BOTH doors speak, and
these tests are what stop "both doors" decaying back into "whichever door I
remembered".

One behavior here is a scar rather than a choice, and it is pinned separately:
the teardown runs at the CRAFT'S BOOT, before the core starts, never at world boot.
A teardown after ES boot deletes the inventory the census just published, which is a
worse lie than the one it fixes.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FENCE = REPO / "scripts" / "store_stage.sh"
BOOT_DOOR = REPO / "cfs_mission" / "mission" / "orrery_defs" / "cpu1" / "container-start"
YARD_DOOR = REPO / "scripts" / "fleet.sh"
WORLD = REPO / "sim" / "forge_scenario.py"


def run(
    stage: Path,
    *args: str,
    fresh: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """The fence, as a craft's boot door or orrery door would call it."""
    env = dict(os.environ)
    env.pop("FRESH_STORE", None)  # hermetic: the rule is the default, never inherited
    if fresh is not None:
        env["FRESH_STORE"] = fresh
    return subprocess.run(
        ["bash", str(FENCE), *args, "--stage", str(stage)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def seed(stage: Path) -> dict[str, Path]:
    """A stage as a previous flight leaves it, plus the build files beside it.

    The build files are part of the test: `/cf` also holds the startup tables and
    the linked apps, and a fence that clears those is worse than no fence.
    """
    made = {
        "img": stage / "img",
        "manifest.txt": stage / "manifest.txt",
        "manifest.part": stage / "manifest.part",
        "cfe_es_startup.chief.scr": stage / "cfe_es_startup.chief.scr",
        "cf.so": stage / "cf.so",
    }
    made["img"].mkdir(parents=True)
    (made["img"] / "frame_1_1.png").write_bytes(b"\x89PNG")
    (made["img"] / "frame_1_2.png").write_bytes(b"\x89PNG")
    made["manifest.txt"].write_text(
        "path,size_bytes,created_utc\n/cf/img/frame_1_1.png,1200,now\n", encoding="utf-8"
    )
    made["manifest.part"].write_text("half a census", encoding="utf-8")
    made["cfe_es_startup.chief.scr"].write_text("; wake list\n", encoding="utf-8")
    made["cf.so"].write_bytes(b"\x7fELF")
    return made


def test_a_fresh_boot_sweeps_the_store_and_only_the_store(tmp_path: Path) -> None:
    """Three names go, everything else stands, and the fence says it fired."""
    made = seed(tmp_path)
    done = run(tmp_path, "sweep", "--who", "test", "--scenario", "sim/scenarios/chief.toml")
    assert done.returncode == 0, done.stderr
    for name in ("img", "manifest.txt", "manifest.part"):
        assert not (tmp_path / name).exists(), f"the sweep left {name} behind for the next flight"
    for name in ("cfe_es_startup.chief.scr", "cf.so"):
        assert made[name].exists(), f"the sweep deleted a build file ({name}): worse than no fence"
    assert "nothing to sell" in done.stdout, "a fence that fires in silence is one nobody trusts"


def test_a_clean_stage_gives_the_fence_nothing_to_say(tmp_path: Path) -> None:
    """Silence means "there was nothing here" - never "I decided to keep it"."""
    done = run(tmp_path, "sweep", "--who", "test", "--scenario", "chief.toml")
    assert done.returncode == 0 and done.stdout.strip() == ""
    missing = run(tmp_path / "no-such-build", "sweep", "--who", "test")
    assert missing.returncode == 0 and missing.stdout.strip() == ""


def test_a_named_override_keeps_the_store_and_announces_itself(tmp_path: Path) -> None:
    """The one subject the override exists for is inheritance - so it must travel."""
    made = seed(tmp_path)
    done = run(
        tmp_path,
        "sweep",
        "--who",
        "fleet.sh up camera_store",
        "--scenario",
        "sim/scenarios/camera_store.toml",
        fresh="0",
    )
    assert made["img"].exists() and made["manifest.txt"].exists()
    assert "FRESH_STORE=0" in done.stdout and "inheritance is the thing under test" in done.stdout
    # the override has to survive a `docker` boundary, so the door writes it
    # down, as a STEM: a craft knows its scenario as a path (/work/... in a
    # container)
    assert (tmp_path / "KEEP_STORE").read_text(encoding="utf-8").strip() == "camera_store"


def test_an_unparsable_override_is_refused_rather_than_guessed(tmp_path: Path) -> None:
    """Guessing here means deleting the bytes a bench exists to protect."""
    made = seed(tmp_path)
    done = run(tmp_path, "sweep", "--who", "test", fresh="maybe")
    assert done.returncode != 0, "an ambiguous override must stop the boot, not choose a side"
    assert "must be 1 (wipe, the default) or 0 (named override)" in done.stderr
    assert made["img"].exists(), "a refused sweep must not have touched the store"


def test_a_craft_honors_the_marker_and_a_second_craft_honors_it_too(tmp_path: Path) -> None:
    """A fleet boots two craft off one stage, so the marker is not spent by the first."""
    seed(tmp_path)
    run(
        tmp_path,
        "sweep",
        "--who",
        "door",
        "--scenario",
        "sim/scenarios/camera_store.toml",
        fresh="0",
    )
    for craft in ("chief", "deputy"):
        done = run(
            tmp_path,
            "sweep",
            "--who",
            f"container-start ({craft})",
            "--scenario",
            "/work/sim/scenarios/camera_store.toml",
        )
        assert (tmp_path / "img").exists(), f"{craft} swept the store its scenario seeded"
        assert "names this scenario (camera_store)" in done.stdout

    # the override is scoped, not spent: it ends when a DIFFERENT plant boots (or
    # when `fleet.sh down` clears it), never silently at the first craft that uses it
    other = run(
        tmp_path,
        "sweep",
        "--who",
        "container-start (chief)",
        "--scenario",
        "/work/sim/scenarios/camera_ack.toml",
    )
    assert not (tmp_path / "img").exists(), "a later flight inherited the seeded store"
    assert "stale KEEP_STORE" in other.stdout, "the fence must say it ended someone's override"


def test_a_seed_written_for_one_plant_does_not_vouch_for_another(tmp_path: Path) -> None:
    """A crashed bench's marker cannot shield the next flight's inherited bytes."""
    seed(tmp_path)
    (tmp_path / "KEEP_STORE").write_text("camera_store\n", encoding="utf-8")
    done = run(
        tmp_path, "sweep", "--who", "test", "--scenario", "/work/sim/scenarios/camera_ack.toml"
    )
    assert not (tmp_path / "img").exists(), "another scenario's marker kept this store full"
    assert "stale" in done.stdout and "camera_store" in done.stdout, (
        "the refusal names what it swept"
    )
    assert not (tmp_path / "KEEP_STORE").exists()


def test_the_inherited_bytes_that_broke_the_ladder_cannot_survive_a_boot(
    tmp_path: Path,
) -> None:
    """The inherited-bytes regression, replayed in a tmp dir.

    `startup-table`'s `[never]` run asserts that an empty store lists no files.
    It woke on frames and a manifest that listed them - the shape below,
    reproduced on the unfixed tree at rc=1 - because the camera benches before it
    recorded into the same host stage and no door torn down it.
    """
    seed(tmp_path)
    run(tmp_path, "sweep", "--who", "test", "--scenario", "sim/scenarios/chief.toml")
    assert not (tmp_path / "manifest.txt").exists(), "an inherited inventory outlived the sweep"
    assert not (tmp_path / "img").exists()


def test_both_doors_speak_the_law_and_neither_invents_its_own() -> None:
    """Two callers, one statement of the rule, and a deletion nobody duplicated."""
    boot = BOOT_DOOR.read_text(encoding="utf-8")
    assert "store_stage.sh" in boot, "the craft's boot door no longer sweeps the store"
    assert boot.index("store_stage.sh") < boot.index("./core-cpu1"), (
        "the sweep must run BEFORE the core: the store's inventory is a census "
        "published at ES boot, so a later sweep deletes the proof it is alive"
    )
    assert "refusing to boot onto an unswept store" in boot, (
        "a missing fence must stop the boot, not let the craft adopt whatever was there"
    )

    yard = YARD_DOOR.read_text(encoding="utf-8")
    assert "bash scripts/store_stage.sh sweep" in yard, "the yard door no longer sweeps on up"
    assert '--stage "$CF_STAGE"' in yard, "the sweep is not aimed at the door's own stage"
    assert '--scenario "$SCENARIO"' in yard, (
        "a sweep that cannot see the scenario cannot scope a named override"
    )
    assert 'rm -rf "$CF_STAGE/img"' not in yard, (
        "the store deletion is duplicated: the fence owns it"
    )
    assert "swept the store-seed override" in yard, "down must end a marker a crashed bench left"


def test_the_world_does_not_sweep_and_that_is_not_an_oversight() -> None:
    """The scar pin: a world-side teardown is a WORSE bug than the one it fixes.

    A first attempt at this fix torn down at `sim.forge_scenario` boot, which every
    bench path reaches. It broke `startup-table` on "the store signed no
    inventory" at rc=1: by then the craft was up and had published its census, so
    the teardown deleted the evidence the census exists. The rule therefore stands at
    the craft's boot door and nowhere else.
    """
    world = WORLD.read_text(encoding="utf-8")
    assert "store_stage.sh sweep" not in world, (
        "the world must not sweep the stage: it boots after the craft's census"
    )
    assert "KEEP_STORE" not in world, "override knowledge belongs to the doors, not the physics"
