"""The scenario ``[[events]]`` timeline: instructor commands a lesson schedules in its file.

``[[events]]`` and ``[[objectives]]`` belong to orrery, not bskforge: every loader here
takes them off the document before bskforge validates the rest. Each event fires a single
time, at a tick boundary, either at a simulated time (``at``) or on the first boundary where
a condition on one spacecraft holds (``when``); its ``action`` is any run-control command
and is logged with ``source = "scenario"``. An ``id`` lets an objective refer to the event.

    [[events]]
    at = 60.0
    action = { kind = "fault", vehicle = "chief", component = "rw1", fault = "fail" }
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from bskforge.loader import (
    _load_with_extends,
    validate_scenario,
)
from bskforge.schema import ScenarioConfig
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from sim import ground_commands
from sim.faults import Catalogue, check_command

#: The scenario section this module owns.
SECTION = "events"
#: Every scenario section orrery owns; bskforge never sees them.
ORRERY_SECTIONS = (
    SECTION,
    "objectives",
    "fault_protection",
    "pdu",
    "crosslink",
    "pack",
    "addons",
    "ground_model",
    "keep_out",
    "approach",
)
#: An event or objective id: lowercase letters, digits, ``_`` and ``-``.
ID_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FaultAction(_Strict):
    """Inject a fault: ``kind = "fault"``.

    Attributes:
        vehicle: Spacecraft name.
        component: Component as the scenario names it (``rw1``, ``imu``, ``battery``, ``fsw``).
        fault: Fault the component takes (``fail``, ``bias``, ``dropout``, ...).
        value: Fault size in the fault's unit: one number, or three for a vector reading.
        app: cFS app for ``app_kill``.
        table: Table a ``memory_upset`` flips a bit of, as ``APP.Name``.
        offset: Byte of the table a ``memory_upset`` flips.
        bit: Bit of that byte, 0 to 7.
    """

    kind: Literal["fault"] = "fault"
    vehicle: str
    component: str
    fault: str
    value: float | list[float] | None = None
    app: str | None = None
    table: str | None = None
    offset: int | None = None
    bit: int | None = None


class ClearAction(_Strict):
    """Clear a component's faults: ``kind = "clear"``.

    Attributes:
        vehicle: Spacecraft name.
        component: Component as the scenario names it.
        fault: One fault to clear; every fault on the component when omitted.
    """

    kind: Literal["clear"] = "clear"
    vehicle: str
    component: str
    fault: str | None = None


class LinkAction(_Strict):
    """Set a link mode on the ground link: ``kind = "link"``.

    Attributes:
        vehicle: Spacecraft name, or ``all``.
        mode: ``enforce`` follows ground access; the others force the link.
        note: Text logged with the change.
    """

    kind: Literal["link"] = "link"
    vehicle: str = "all"
    mode: Literal["enforce", "force-link", "outage", "uplink-loss", "downlink-loss"]
    note: str = ""


class CrosslinkAction(_Strict):
    """Set a crosslink's mode: ``kind = "crosslink"``.

    Attributes:
        link: The ``[crosslink.<name>]`` link.
        mode: ``enforce`` follows range and line of sight; ``outage`` and ``force-link``
            override them.
        note: Text logged with the change.
    """

    kind: Literal["crosslink"] = "crosslink"
    link: str
    mode: Literal["enforce", "force-link", "outage"]
    note: str = ""


class DelayAction(_Strict):
    """Override the one-way light-time delay: ``kind = "delay"``.

    Attributes:
        vehicle: Spacecraft name, or ``all``.
        fixed_s: A fixed one-way delay [s] in place of the light time.
        scale: Light time multiplier; 0 turns the delay off. Neither field restores the
            light time.
    """

    kind: Literal["delay"] = "delay"
    vehicle: str = "all"
    fixed_s: float | None = Field(default=None, ge=0, le=3600)
    scale: float | None = Field(default=None, ge=0, le=3600)


class ResyncAction(_Strict):
    """Resync the ground command count at the ground station: ``kind = "resync"``.

    The station sends ``GS_TCP_RESYNC`` under its next count, which the spacecraft takes as
    its new baseline.

    Attributes:
        vehicle: Spacecraft name, or ``all``.
    """

    kind: Literal["resync"] = "resync"
    vehicle: str = "all"


class NoteAction(_Strict):
    """Put a note for the instructor on the timeline: ``kind = "note"``.

    Attributes:
        text: The note.
    """

    kind: Literal["note"] = "note"
    text: str


class UplinkAction(_Strict):
    """Send a ground command through the space link: ``kind = "uplink"``.

    Attributes:
        vehicle: Spacecraft name.
        packet: Command packet name from the mission EDS, e.g. ``FCS_CMD``.
        fc: Function code, e.g. 1 for FCS ENABLE.
        args: Payload fields by EDS name, e.g. ``{ ControlMode = 1, Mode = "DISABLE" }``; a
            list fills an array field. Unnamed fields are zero.
    """

    kind: Literal["uplink"] = "uplink"
    vehicle: str
    packet: str
    fc: int = Field(default=0, ge=0, le=127)
    args: dict[str, float | int | str | list[float]] | None = None


class FrameAction(_Strict):
    """Send one whole command packet through the space link: ``kind = "frame"``.

    Attributes:
        vehicle: Spacecraft name.
        data: The CCSDS command packet in hex, checksum included, as a flight record's
            ``link/<vehicle>.commands.jsonl`` holds it.
    """

    kind: Literal["frame"] = "frame"
    vehicle: str
    data: str


class PointingAction(_Strict):
    """Send ``FCS_SET_POINTING`` for a mode by name: ``kind = "pointing"``.

    Attributes:
        vehicle: Spacecraft name.
        mode: A name from the vehicle's ``[[spacecraft.fsw.modes]]``.
        params: Every runtime parameter of the mode, e.g. ``{ sigma_R0N = [0.1, 0, 0] }``;
            omit to keep the mode's current parameters.
    """

    kind: Literal["pointing"] = "pointing"
    vehicle: str
    mode: str
    params: dict[str, float | str | list[float]] | None = None


class PauseAction(_Strict):
    """Pause the run until the instructor resumes it: ``kind = "pause"``."""

    kind: Literal["pause"] = "pause"


class PaceAction(_Strict):
    """Change the pace: ``kind = "pace"``.

    Attributes:
        pace: Simulated seconds per wall second; omit to run unpaced.
    """

    kind: Literal["pace"] = "pace"
    pace: float | None = Field(default=None, gt=0, le=1000)


EventAction = Annotated[
    FaultAction
    | ClearAction
    | LinkAction
    | CrosslinkAction
    | DelayAction
    | ResyncAction
    | NoteAction
    | UplinkAction
    | FrameAction
    | PointingAction
    | PauseAction
    | PaceAction,
    Field(discriminator="kind"),
]

#: Spacecraft quantities a condition may test.
CONDITION_FIELDS = ("rate_dps", "wheel_speed_rads", "battery_fraction", "fuel_kg", "range_m")

_OPS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


class EventCondition(_Strict):
    """A test on one spacecraft's truth, checked at every tick boundary.

    Attributes:
        vehicle: Spacecraft name.
        field: ``rate_dps`` (body rate), ``wheel_speed_rads`` (fastest wheel),
            ``battery_fraction``, ``fuel_kg`` or ``range_m``, the distance to ``of``.
        of: The other spacecraft of a ``range_m``.
        op: One of ``<``, ``<=``, ``>``, ``>=``.
        value: Threshold in the field's unit.
    """

    vehicle: str
    field: Literal["rate_dps", "wheel_speed_rads", "battery_fraction", "fuel_kg", "range_m"]
    of: str | None = None
    op: Literal["<", "<=", ">", ">="]
    value: float

    @model_validator(mode="after")
    def _range_to_another(self) -> EventCondition:
        if (self.field == "range_m") != (self.of is not None):
            raise ValueError("`of` goes with field range_m, and only with it")
        if self.of == self.vehicle:
            raise ValueError("a range is to another spacecraft")
        return self

    @property
    def quantity(self) -> str:
        """What the world measures: the field, with ``:<of>`` after a range."""
        return self.field if self.of is None else f"{self.field}:{self.of}"

    def holds(self, measured: float) -> bool:
        """Return whether ``measured`` meets the condition."""
        return _OPS[self.op](measured, self.value)


class ScenarioEvent(_Strict):
    """One ``[[events]]`` entry: when it fires and what it does.

    Attributes:
        id: Name an objective uses to refer to this event.
        at: Simulated seconds from the start of the run.
        when: Condition that fires it instead of a time.
        action: The run-control command it applies.
    """

    id: str | None = Field(default=None, pattern=ID_PATTERN)
    at: float | None = Field(default=None, ge=0)
    when: EventCondition | None = None
    action: EventAction

    @model_validator(mode="after")
    def _one_trigger(self) -> ScenarioEvent:
        if (self.at is None) == (self.when is None):
            raise ValueError("an event names exactly one of `at` or `when`")
        return self

    def command(self) -> dict[str, Any]:
        """Return the action as a run-control command."""
        return self.action.model_dump(exclude_none=True)


EVENTS = TypeAdapter(list[ScenarioEvent])


def split(doc: Mapping[str, Any]) -> tuple[dict[str, Any], list[Any]]:
    """Return the document without orrery's sections, and the raw events."""
    rest = {k: v for k, v in doc.items() if k not in ORRERY_SECTIONS}
    raw = doc.get(SECTION, [])
    return rest, raw if isinstance(raw, list) else [raw]


def parse(raw: list[Any]) -> list[ScenarioEvent]:
    """Validate raw ``[[events]]`` tables; raises pydantic's ValidationError."""
    return EVENTS.validate_python(raw)


def check(events: list[ScenarioEvent], found: Catalogue) -> list[tuple[int, str]]:
    """Return (index, message) for every event whose target this scenario lacks.

    An uplink must name a command packet, function code and payload fields of the mission EDS.
    """
    problems: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, event in enumerate(events):
        if event.id is not None:
            if event.id in seen:
                problems.append((index, f"event id {event.id!r} is used twice"))
            seen.add(event.id)
        if event.when is not None and event.when.vehicle not in found:
            problems.append(
                (
                    index,
                    f"condition names no spacecraft {event.when.vehicle!r}; "
                    f"this scenario has {', '.join(found)}",
                )
            )
        if event.when is not None and event.when.of is not None and event.when.of not in found:
            problems.append((index, f"range_m is to no spacecraft {event.when.of!r}"))
        try:
            command = check_command(event.command(), found)
        except ValueError as exc:
            problems.append((index, str(exc)))
            continue
        if command["kind"] == "uplink" and ground_commands.available():
            try:
                ground_commands.encode(command["packet"], command["fc"], command.get("args", {}))
            except ValueError as exc:
                problems.append((index, str(exc)))
    return problems


def load_document(path: str | Path) -> dict[str, Any]:
    """Read a scenario file with its ``extends`` bases merged in."""
    return _load_with_extends(Path(path), seen=[])


def load_config(path: str | Path) -> tuple[ScenarioConfig, list[ScenarioEvent]]:
    """Load a scenario: the bskforge config without orrery's sections, and the events."""
    rest, raw = split(load_document(path))
    return validate_scenario(rest, source=str(path)), parse(raw)


@dataclass
class Scheduled:
    """A command added to a flying run's timeline, under the plan that added it."""

    tag: str
    at: float
    command: dict[str, Any]
    fired: bool = False


@dataclass
class Queued:
    """An instructor command set for a later time of a flying run."""

    id: str
    at: float
    command: dict[str, Any]
    fired: bool = False


class Timeline:
    """A scenario's events, each fired at the first tick boundary that meets it."""

    def __init__(self, events: list[ScenarioEvent]) -> None:
        """Keep ``events`` in file order; that is their order within one boundary."""
        self.events = list(events)
        self.fired = [False] * len(self.events)
        self.scheduled: list[Scheduled] = []
        self.queued: list[Queued] = []
        self._numbered = 0

    def due(
        self, elapsed_s: float, measure: Callable[[str, str], float | None]
    ) -> list[tuple[int, dict[str, Any]]]:
        """Return (index, command) of every event that fires at this boundary, marking it fired.

        ``elapsed_s`` is simulated time since the start; ``measure(vehicle, quantity)`` returns
        the quantity a condition tests, or None when the spacecraft has none.
        """
        out: list[tuple[int, dict[str, Any]]] = []
        for index, event in enumerate(self.events):
            if self.fired[index]:
                continue
            if event.at is not None:
                ready = elapsed_s >= event.at - 1e-9
            else:
                assert event.when is not None
                measured = measure(event.when.vehicle, event.when.quantity)
                ready = measured is not None and event.when.holds(measured)
            if ready:
                self.fired[index] = True
                out.append((index, event.command()))
        return out

    def schedule(self, tag: str, at: float, command: dict[str, Any]) -> None:
        """Add ``command`` to fire at ``at`` simulated seconds, under ``tag`` (a plan's id)."""
        self.scheduled.append(Scheduled(tag, at, command))

    def withdraw(self, tag: str) -> int:
        """Drop the commands under ``tag`` that have not fired; return how many."""
        kept = [s for s in self.scheduled if s.fired or s.tag != tag]
        dropped = len(self.scheduled) - len(kept)
        self.scheduled = kept
        return dropped

    def due_scheduled(self, elapsed_s: float) -> list[Scheduled]:
        """Return the scheduled commands that fire at this boundary, in time order."""
        out = sorted(
            (s for s in self.scheduled if not s.fired and elapsed_s >= s.at - 1e-9),
            key=lambda s: s.at,
        )
        for entry in out:
            entry.fired = True
        return out

    def queue(self, at: float, command: dict[str, Any]) -> Queued:
        """Add an instructor's ``command`` to fire at ``at`` simulated seconds."""
        self._numbered += 1
        entry = Queued(f"c{self._numbered}", at, command)
        self.queued.append(entry)
        return entry

    def cancel(self, ident: str) -> bool:
        """Drop the queued command ``ident``; False when none by that id is waiting."""
        kept = [q for q in self.queued if q.fired or q.id != ident]
        found = len(kept) < len(self.queued)
        self.queued = kept
        return found

    def due_queued(self, elapsed_s: float) -> list[Queued]:
        """Return the queued commands that fire at this boundary, in time order."""
        out = sorted(
            (q for q in self.queued if not q.fired and elapsed_s >= q.at - 1e-9),
            key=lambda q: q.at,
        )
        for entry in out:
            entry.fired = True
        return out

    def pending(self) -> list[dict[str, Any]]:
        """Return the events that have not fired, as JSON-ready data."""
        return [
            {"index": i, **e.model_dump(exclude_none=True)}
            for i, e in enumerate(self.events)
            if not self.fired[i]
        ]
