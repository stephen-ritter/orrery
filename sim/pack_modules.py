"""What a pack says of its Basilisk modules: the outputs they report and the faults they take.

A pack's classes load in the world alone. Control, the console and the COSMOS plugin lay out
telemetry and list faults from the ``[[world.modules]]`` tables of ``pack.toml``:

    [[world.modules]]
    module = "bsk_modules.tracker.LidarTracker"
    outputs = { relOutMsg = { r_DC_H = 3, v_DC_H = 3 }, statusOutMsg = { deviceStatus = 1 } }

    [[world.modules]]
    module = "bsk_modules.lidar.Lidar"
    faults = [
      { fault = "dropout", sets = "lost", help = "sees nothing" },
      { fault = "noise", sets = "rangeNoiseStd", unit = "m", help = "range noise of this size" },
    ]

An output field is given with its number of values. A fault holds one attribute of the module
while it is active: True, or the fault's value when it has a ``unit``. Control passes the
tables to the world as ``ORRERY_PACK_MODULES``, a JSON list.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ENV = "ORRERY_PACK_MODULES"
CLASS = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$"
_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"

Name = Annotated[str, Field(pattern=_NAME)]


class PackModuleError(ValueError):
    """``ORRERY_PACK_MODULES`` that does not parse."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModuleFault(_Strict):
    """One fault: the module attribute it holds, and the unit of its value if it takes one."""

    fault: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    sets: Name
    unit: str | None = Field(default=None, min_length=1)
    help: str = Field(min_length=1)


class PackModule(_Strict):
    """``[[world.modules]]``: one class, its output messages and its faults."""

    module: str = Field(pattern=CLASS)
    #: Output message to its numeric fields, each with its number of values.
    outputs: dict[Name, dict[Name, Annotated[int, Field(ge=1)]]] = Field(default_factory=dict)
    faults: list[ModuleFault] = Field(default_factory=list)

    @model_validator(mode="after")
    def _distinct(self) -> PackModule:
        for what, names in (
            ("fault", [f.fault for f in self.faults]),
            ("attribute", [f.sets for f in self.faults]),
        ):
            twice = sorted({n for n in names if names.count(n) > 1})
            if twice:
                raise ValueError(f"two faults of {self.module} share the {what} {twice[0]}")
        return self


#: Module class path to what its pack says of it.
PackModules = Mapping[str, PackModule]


class DeclaredPayload:
    """A zero payload with the fields a pack declares for one output message."""

    def __init__(self, fields: Mapping[str, int]) -> None:
        """Hold a number for each single field and a list for each longer one."""
        for name, count in fields.items():
            setattr(self, name, 0.0 if count == 1 else [0.0] * count)


def by_class(modules: Iterable[PackModule | Mapping[str, Any]]) -> dict[str, PackModule]:
    """The modules, or their JSON, keyed by class path; raises PackModuleError."""
    try:
        found = [PackModule.model_validate(m) for m in modules]
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise PackModuleError(f"{where}: {first['msg']}") from exc
    return {m.module: m for m in found}


def declared(environ: Mapping[str, str] | None = None) -> dict[str, PackModule]:
    """What the run's packs say of their modules, from the environment."""
    raw = (os.environ if environ is None else environ).get(ENV)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise PackModuleError(f"{ENV} is not JSON: {exc}") from exc
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise PackModuleError(f"{ENV} is a list of modules")
    return by_class(value)
