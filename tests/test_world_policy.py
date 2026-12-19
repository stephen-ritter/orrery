"""Every scenario either takes Sun and Moon positions from SPICE kernels or is a listed exception.

New scenarios declare ``[world.spice]``, an epoch and their gravity bodies. Kernels are not in
the repository, so these tests read declarations only and never build a simulation.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"

# Scenarios without SPICE: a point-mass central body, a fixed sun vector, no third bodies.
GRANDFATHERED = frozenset(
    {
        "burn.toml",
        "camera_downlink.toml",
        "camera_ops.toml",
        "camera_record.toml",
        "camera_snap.toml",
        "chief.toml",
        "chief_contact.toml",
        "contact_window.toml",
        "detumble_forge.toml",
        "formation_camera.toml",
        "fuel.toml",
        "hohmann.toml",
        "rendezvous.toml",
        "subsecond.toml",
        "pair_cam.toml",
        "two_cameras.toml",
    }
)

# Gravity bodies of each SPICE scenario.
KERNELS_BODIES = {
    "hinge_probe.toml": ["earth", "moon", "sun"],
    "downlink_probe.toml": ["earth", "moon", "sun"],
    "fault_protection_overspeed.toml": ["earth", "moon", "sun"],
    "lunar_pair.toml": ["earth", "moon", "sun"],
    "lesson_wheel_failure.toml": ["earth", "moon", "sun"],
    "lesson_wheel_failure_pyramid.toml": ["earth", "moon", "sun"],
    "lunar_speed.toml": ["earth", "moon", "sun"],
    "thermal_probe.toml": ["earth", "moon", "sun"],
    "pair_ops.toml": ["earth", "moon", "sun"],
    "lesson_crosslink_relay.toml": ["earth", "moon", "sun"],
    "sat_train.toml": ["earth", "moon", "sun"],
    "lesson_detumble.toml": ["earth", "sun"],
    "lesson_power.toml": ["earth", "sun"],
    "momentum_unload.toml": ["earth", "sun"],
    "momentum_unload_drag.toml": ["earth", "sun"],
    "power_link_drill.toml": ["earth", "sun"],
    "lesson_payload_ops.toml": ["earth", "sun"],
    "module_telemetry.toml": ["earth", "sun"],
    "articulated_bodies.toml": ["earth", "sun"],
    "docking.toml": ["earth", "moon", "sun"],
    "lesson_lunar_delay.toml": ["earth", "sun"],
    "lesson_health_safety.toml": ["earth", "sun"],
    "lesson_propulsion.toml": ["earth", "sun"],
    "lesson_memory_upset.toml": ["earth", "sun"],
}


@dataclass(frozen=True)
class DeclaredWorld:
    """One scenario's ``[world]`` declarations.

    `asks_kernels` requires SPICE enabled, an epoch and a central gravity body.
    """

    name: str
    asks_kernels: bool
    epoch: str
    bodies: list[str]
    sun: list[float] | None


def _declared_world(name: str) -> DeclaredWorld:
    """Read one scenario's ``[world]`` table from raw TOML."""
    with (SCENARIOS / name).open("rb") as fh:
        loaded: dict[str, Any] = tomllib.load(fh)
    world: dict[str, Any] = loaded.get("world", {})
    gravities = [g for g in world.get("gravities", []) if isinstance(g, dict)]
    epoch = world.get("epoch")
    spice: dict[str, Any] = world.get("spice", {})
    sun = world.get("sun")
    position = sun.get("position") if isinstance(sun, dict) else None
    return DeclaredWorld(
        name=name,
        asks_kernels=bool(
            spice.get("enabled") is True
            and isinstance(epoch, str)
            and epoch
            and gravities
            and any(g.get("central") for g in gravities)
        ),
        epoch=epoch if isinstance(epoch, str) else "",
        bodies=[str(g.get("name", "")) for g in gravities],
        sun=[float(v) for v in position] if isinstance(position, list) else None,
    )


def _kernels_worlds() -> list[DeclaredWorld]:
    """Return every scenario that uses the ephemeris, in file-name order."""
    return [w for w in (_declared_world(n) for n in sorted(_on_disk())) if w.asks_kernels]


def _on_disk() -> list[str]:
    """Return every scenario file name."""
    return sorted(p.name for p in SCENARIOS.glob("*.toml"))


def test_every_scenario_is_a_kernels_world_or_a_named_exception() -> None:
    """Every scenario uses kernels or is in `GRANDFATHERED`, and every exception exists."""
    on_disk = set(_on_disk())
    kernels = {w.name for w in _kernels_worlds()}
    stray = on_disk - kernels - GRANDFATHERED
    assert not stray, f"neither a kernels world nor a named exception: {sorted(stray)}"
    gone = GRANDFATHERED - on_disk
    assert not gone, f"the exception list names scenarios that are gone: {sorted(gone)}"


def test_an_exception_is_still_the_world_it_was_named_for() -> None:
    """No scenario in `GRANDFATHERED` uses the ephemeris."""
    drifted = sorted(n for n in GRANDFATHERED if _declared_world(n).asks_kernels)
    assert not drifted, f"declares an ephemeris world, still an exception: {drifted}"


def test_the_kernels_worlds_and_the_bodies_they_name() -> None:
    """Kernel scenarios and their gravity bodies match `KERNELS_BODIES`."""
    assert {w.name: w.bodies for w in _kernels_worlds()} == KERNELS_BODIES


def test_kernels_worlds_that_share_an_epoch_share_their_spelled_sun() -> None:
    """Kernel scenarios at the same epoch declare the same ``[world.sun]`` vector.

    ``[world.sun]`` holds the kernel answer at the epoch, used when the Sun is not a gravity body.
    """
    by_epoch: dict[str, list[DeclaredWorld]] = {}
    for world in _kernels_worlds():
        assert world.sun is not None, f"{world.name}: a kernels world with no sun vector"
        by_epoch.setdefault(world.epoch, []).append(world)
    assert by_epoch, "no kernels world spells its sun, so nothing checks the row"
    for epoch, worlds in by_epoch.items():
        for world in worlds[1:]:
            assert world.sun == worlds[0].sun, f"{world.name} spells the Sun elsewhere at {epoch}"
