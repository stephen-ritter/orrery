"""Memory management: the scenario's ``[memory.<vehicle>]`` and the CS tables it makes.

A vehicle with this section runs NASA MM, MD and CS. CS checksums the cFE core's code and
every table ``tables`` names, in the background, and reports a miscompare when a checksum
changes from the first one it computed; MM reads and writes memory for the ground and MD
samples addresses into dwell packets.

    [memory.chief]
    tables = ["FCS.Limits", "FCS.Gains"]     # CS checksums these (default: TABLES)
    core = true                              # checksum the cFE core's code (default)

CS on pc-linux checksums no OS code (the PSP has no kernel text segment) and no app code
(OSAL's dynamic loader reports no module addresses); its app, memory and EEPROM tables load
empty, and the ground fills them with addresses it reads from the running core.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

#: The scenario section that declares memory management, one table per vehicle.
SECTION = "memory"
#: CS table-of-tables rows (``CS/MAX_NUM_TABLES_TABLE_ENTRIES``).
MAX_TABLES = 24
#: The tables CS checksums by default: those of the apps every vehicle runs.
TABLES = ("FCS.Gains", "FCS.Limits", "FCS.Momentum", "TICK_SCH.Schedule", "GS_TCP.Filter")
#: A table's full name: ``APP.Name`` within cFE's 40-character limit.
TABLE_NAME = r"^[A-Z][A-Z0-9_]{0,19}\.[A-Za-z][A-Za-z0-9_]{0,18}$"


class MemorySectionError(ValueError):
    """A ``[memory.<vehicle>]`` section that does not parse."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Memory(_Strict):
    """One vehicle's memory management: what CS checksums."""

    tables: list[str] = Field(
        default_factory=lambda: list(TABLES), min_length=1, max_length=MAX_TABLES
    )
    core: bool = True


def sections(doc: Mapping[str, Any]) -> dict[str, Memory]:
    """Every vehicle's memory section from a scenario document; raises MemorySectionError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise MemorySectionError("[memory] holds one table per spacecraft: [memory.<vehicle>]")
    vehicles = {str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)}
    out: dict[str, Memory] = {}
    for vehicle, table in raw.items():
        if vehicle not in vehicles:
            raise MemorySectionError(
                f"[memory.{vehicle}] names no spacecraft; this scenario has "
                f"{', '.join(sorted(vehicles))}"
            )
        try:
            memory = Memory.model_validate(table)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise MemorySectionError(f"[memory.{vehicle}] {where}: {first['msg']}") from None
        bad = [name for name in memory.tables if re.match(TABLE_NAME, name) is None]
        if bad:
            raise MemorySectionError(f"[memory.{vehicle}] tables: not APP.Name table names: {bad}")
        if len(set(memory.tables)) != len(memory.tables):
            raise MemorySectionError(f"[memory.{vehicle}] repeats a table: {memory.tables}")
        out[str(vehicle)] = memory
    return out


def vehicle_memory(doc: Mapping[str, Any], vehicle: str) -> Memory | None:
    """One vehicle's memory section from a scenario document, or None without one."""
    return sections(doc).get(vehicle)


def load(path: str | Path) -> dict[str, Memory]:
    """Every vehicle's memory section from a scenario file; raises MemorySectionError."""
    return sections(tomllib.loads(Path(path).read_text(encoding="utf-8")))
