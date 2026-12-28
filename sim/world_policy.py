"""orrery flies every scenario on SPICE ephemerides: the Sun and the planets move as on a real date.

A scenario enables ``[world.spice]``, sets ``[world] epoch`` and lists the Sun among
``[[world.gravities]]``, which is what makes the kernels place it. ``[world.sun]``, a fixed Sun
vector, is refused: with the Sun from the kernels it would be ignored, and without them every
Sun-dependent result would belong to no date. An ``omm`` orbit is refused too: a run carries the
scenario's text alone, not the file such an orbit reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: What a scenario needs, quoted in a refusal.
NEEDS = (
    'a scenario needs [world] epoch = "2026-03-20 12:00:00.0 TDB", [world.spice] '
    'enabled = true, and [[world.gravities]] for the central body (central = true) and "sun"'
)


def world_problems(doc: Mapping[str, Any]) -> list[tuple[list[str | int], str]]:
    """Return ``(path, message)`` for each part of the scenario orrery cannot fly."""
    raw = doc.get("world")
    world: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    problems: list[tuple[list[str | int], str]] = []
    if "sun" in world:
        problems.append(
            (
                ["world", "sun"],
                "[world.sun] fixes the Sun in place; orrery takes it from the SPICE kernels at "
                "the epoch: remove it",
            )
        )
    spice = world.get("spice")
    epoch = world.get("epoch")
    missing = []
    if not (isinstance(spice, Mapping) and spice.get("enabled") is True):
        missing.append("[world.spice] enabled = true")
    if not (isinstance(epoch, str) and epoch.strip()):
        missing.append("an epoch")
    if missing:
        problems.append((["world"], f"[world] lacks {' and '.join(missing)}; {NEEDS}"))
    gravities = [g for g in world.get("gravities") or [] if isinstance(g, Mapping)]
    names = {str(g.get("name", "")).lower() for g in gravities}
    central = str(world.get("central_body", "earth")).lower()
    absent = []
    if not any(
        g.get("central") is True and str(g.get("name", "")).lower() == central for g in gravities
    ):
        absent.append(f"the central body {central!r} with central = true")
    if "sun" not in names and central != "sun":
        absent.append('"sun"')
    if absent:
        problems.append(
            (
                ["world", "gravities"],
                f"[[world.gravities]] does not list {' or '.join(absent)}: the kernels place "
                "only the bodies listed there",
            )
        )
    for index, craft in enumerate(doc.get("spacecraft") or []):
        orbit = craft.get("orbit") if isinstance(craft, Mapping) else None
        if isinstance(orbit, Mapping) and orbit.get("type") == "omm":
            problems.append(
                (
                    ["spacecraft", index, "orbit"],
                    'an orbit of type = "omm" reads a file, and a run carries only the scenario: '
                    'give the state as type = "rv" or "elements"',
                )
            )
    return problems
