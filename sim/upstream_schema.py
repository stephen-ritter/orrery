"""The bskforge hardware blocks this repo's registry may name.

Read from the schema rather than hand-kept, so a `registry/parts.toml` row
naming a type upstream dropped fails the parts check instead of building a wire
nothing feeds. bskforge is imported inside the functions: `sim.parts` stays
readable without it.
"""

from __future__ import annotations

from typing import Union, get_args, get_origin


def schema_hardware_blocks() -> set[str]:
    """Hardware declared INSIDE an effector block: [spacecraft.effectors.fuel_tank].

    Derived from the schema, not hand-kept: an optional field whose type is
    another effector-schema model is a block; lists of devices stay out.
    """
    from bskforge.schema import effectors as effector_schema
    from bskforge.schema.effectors import EffectorConfig

    blocks: set[str] = set()
    for variant in get_args(get_args(EffectorConfig)[0]):
        for name, member in variant.model_fields.items():
            if get_origin(member.annotation) is not Union:
                continue
            for arg in get_args(member.annotation):
                if getattr(arg, "__module__", "") == effector_schema.__name__ and hasattr(
                    arg, "model_fields"
                ):
                    blocks.add(name)
    return blocks


def schema_craft_hardware_blocks() -> set[str]:
    """Hardware declared at CRAFT level: ``[spacecraft.power]``.

    Not derived from field shape: a craft-level optional model is as likely a
    scenario knob as hardware. A section is hardware when a parts row mounts
    a wire on it, and the loader refuses rows naming types the schema lacks.
    """
    from bskforge.schema.spacecraft import SpacecraftSection

    from sim.parts import load_registry

    claims = {t for row in load_registry() for t in row.bskforge_types}
    return {name for name in claims if name in SpacecraftSection.model_fields}
