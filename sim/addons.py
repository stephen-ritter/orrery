"""A scenario's ``[addons]`` section: packs whose Basilisk modules any spacecraft may place.

    [addons]
    packs = ["bsk-modules@0.1.0"]

An add-on brings its modules to the run and changes no spacecraft's flight software. A pack a
spacecraft flies (``[pack]``) brings its modules by itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sim.pack_section import REF

SECTION = "addons"


class AddonError(ValueError):
    """An ``[addons]`` section that does not list pack references."""


def sections(doc: Mapping[str, Any]) -> list[str]:
    """The ``name@version`` of each add-on pack, once each, in order."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, dict) or set(raw) - {"packs"}:
        raise AddonError('[addons] has one key, packs = ["name@version", ...]')
    refs = raw.get("packs", [])
    if not isinstance(refs, list):
        raise AddonError("[addons] packs is a list of name@version")
    for ref in refs:
        if not isinstance(ref, str) or not REF.match(ref):
            raise AddonError(f"[addons] {ref!r} is not a pack name@version")
    names = [ref.partition("@")[0] for ref in dict.fromkeys(refs)]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise AddonError(f"[addons] lists two versions of {twice[0]}")
    return list(dict.fromkeys(refs))


def placed_modules(doc: Mapping[str, Any]) -> dict[str, list[str]]:
    """Spacecraft name to the module classes its ``[[spacecraft.modules]]`` place."""
    return {
        str(craft.get("name")): [
            str(m.get("module")) for m in craft.get("modules") or [] if isinstance(m, dict)
        ]
        for craft in doc.get("spacecraft", [])
        if isinstance(craft, dict)
    }
