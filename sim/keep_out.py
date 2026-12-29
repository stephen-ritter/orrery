"""Keep-out zones: the ``[[keep_out]]`` scenario section.

A zone is a sphere around one spacecraft that the others stay out of, but for the corridor of
an ``[[approach]]`` (``sim/approach.py``). A prediction is checked against it, and its spread
(``sim/spread.py``) counts the copies that enter it; nothing here acts on the live world.

    [[keep_out]]
    around = "deputy"
    radius_m = 1000.0
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

#: The scenario section this module owns.
SECTION = "keep_out"


class KeepOutError(ValueError):
    """A ``[[keep_out]]`` section that cannot be used; the message says why."""


class KeepOut(BaseModel):
    """One zone: no other spacecraft comes within ``radius_m`` of ``around``'s center."""

    model_config = ConfigDict(extra="forbid")

    around: str
    radius_m: float = Field(gt=0, allow_inf_nan=False)


ZONES = TypeAdapter(list[KeepOut])


def section(doc: Mapping[str, Any]) -> list[KeepOut]:
    """Return the document's keep-out zones, none when it has no section."""
    try:
        zones = ZONES.validate_python(doc.get(SECTION, []))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise KeepOutError(f"[[{SECTION}]] {where}: {first['msg']}") from None
    names = [str(craft.get("name")) for craft in doc.get("spacecraft", [])]
    seen: set[str] = set()
    for zone in zones:
        if zone.around not in names:
            raise KeepOutError(
                f"[[{SECTION}]] around {zone.around!r} names no spacecraft; this scenario has "
                f"{', '.join(names)}"
            )
        if zone.around in seen:
            raise KeepOutError(f"[[{SECTION}]] states two zones around {zone.around}")
        seen.add(zone.around)
    return zones
