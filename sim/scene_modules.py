"""Pack modules that look at the rendered scene: what each is told, and where none is built.

A pack lists such classes in ``[world] scene``. Before the run starts the world gives a placed
one the renderer's ZeroMQ address (``endpoint``), the name of the spacecraft that carries it
(``carrier``) and, through ``addVehicle(name, stateOutMsg)``, everything the renderer draws
with a state. Control passes the classes as ``ORRERY_PACK_SCENE``, a JSON list.
"""

from __future__ import annotations

import json
import os
from typing import Any

ENV = "ORRERY_PACK_SCENE"
#: What the class of a scene module has.
MEMBERS = ("endpoint", "carrier", "addVehicle")


class SceneModuleError(ValueError):
    """A scene module the world cannot serve."""


def declared(environ: dict[str, str] | None = None) -> set[str]:
    """The scene module classes of the run's packs, from the environment."""
    raw = (environ if environ is not None else os.environ).get(ENV)
    if not raw:
        return set()
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise SceneModuleError(f"{ENV} is not JSON: {exc}") from exc
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise SceneModuleError(f"{ENV} is a list of module classes")
    return set(value)


def _drawn(ctx: Any) -> list[tuple[str, Any]]:  # noqa: ANN401 - a bskforge build context
    """Each thing the renderer draws at a state of its own: name and state message."""
    found = []
    for name, bundle in ctx.bundles.items():
        found.append((name, bundle.sc.scStateOutMsg))
        found += [(part, msg) for part, msg, _ in bundle.viz_parts]
    for scene in ctx.mujoco_scenes.values():
        found += [
            (name, scene.getBody(name).getOrigin().stateOutMsg) for name in scene.getBodyNames()
        ]
    return found


def connect(ctx: Any, config: Any, classes: set[str]) -> list[str]:  # noqa: ANN401 - bskforge context and config
    """Tell each placed scene module its renderer, carrier and vehicles; one line per module."""
    from bskforge.build.modules import module_tag

    lines: list[str] = []
    for craft in config.spacecraft:
        for cfg in craft.modules:
            if cfg.module not in classes:
                continue
            label = f"{craft.name}: {cfg.name} ({cfg.module})"
            if ctx.viz is None or not config.camera:
                raise SceneModuleError(
                    f"{label} looks at the rendered scene, and only a scenario with a "
                    "[[camera]] has one"
                )
            module = ctx.modules_by_tag[module_tag(craft.name, cfg)]
            missing = [name for name in MEMBERS if not hasattr(module, name)]
            if missing:
                raise SceneModuleError(f"{label} is no scene module: it has no {missing[0]}")
            module.endpoint = f"tcp://{ctx.viz.reqComAddress}:{ctx.viz.reqPortNumber}"
            module.carrier = craft.name
            drawn = _drawn(ctx)
            for name, message in drawn:
                module.addVehicle(name, message)
            lines.append(f"{label} looks at the scene: {', '.join(name for name, _ in drawn)}")
    return lines


def without(document: dict[str, Any], classes: set[str]) -> None:
    """Take the scene modules out of a document that flies without a renderer.

    A module that reads one goes too, and so does what reads that. A dock approach that steered
    on one steers on the document's own states.
    """
    crafts = document.get("spacecraft") or []
    entries = [(None, m) for m in document.get("modules") or []]
    entries += [(c.get("name"), m) for c in crafts for m in c.get("modules") or []]
    gone: set[str] = set()

    def tag(owner: str | None, module: dict[str, Any]) -> str:
        return f"{owner}_{module.get('name')}" if owner else str(module.get("name"))

    def reads_gone(module: dict[str, Any]) -> bool:
        sources = (module.get("inputs") or {}).values()
        return any(str(source).rpartition(".")[0] in gone for source in sources)

    while found := {
        tag(owner, m)
        for owner, m in entries
        if tag(owner, m) not in gone and (m.get("module") in classes or reads_gone(m))
    }:
        gone |= found
    if not gone:
        return
    for holder, owner in [(document, None), *((c, c.get("name")) for c in crafts)]:
        if holder.get("modules"):
            holder["modules"] = [m for m in holder["modules"] if tag(owner, m) not in gone]
    for craft in crafts:
        name = craft.get("name")
        dock = (craft.get("fsw") or {}).get("translation") or {}
        if f"{name}_{dock.get('sensor')}" in gone:
            for key in ("sensor", "sensor_attitude", "planned_sigma_PH"):
                dock.pop(key, None)
        loads = (craft.get("power") or {}).get("loads") or {}
        if loads.get("modules"):
            loads["modules"] = [m for m in loads["modules"] if f"{name}_{m}" not in gone]
