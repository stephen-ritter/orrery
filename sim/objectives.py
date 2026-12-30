"""The scenario ``[[objectives]]``: what a trainee must achieve, graded after the run.

``[[objectives]]`` belongs to orrery: the loaders in ``sim/scenario_events.py`` take it off
the document before bskforge validates the rest. Each objective has an id, a description the
trainee reads, the spacecraft it applies to, and a weight or ``required = true``.
``sim/grading.py`` evaluates them against a flight record.

    [[objectives]]
    id = "recover"
    description = "Body rate back under 0.01 deg/s within 60 s of the wheel returning"
    kind = "recover"
    quantity = "rate_dps"
    below = 0.01
    within_s = 60.0
    after_event = "wheel-back"
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from sim.module_telemetry import parse_item
from sim.scenario_events import ID_PATTERN, ScenarioEvent, load_document
from sim.scenario_events import parse as parse_events
from sim.scenario_events import split as split_events

#: The scenario section this module owns.
SECTION = "objectives"

#: What a quantity objective measures, from the flight record's samples.
Quantity = Literal[
    "attitude_error_deg",
    "pointing_error_deg",
    "rate_dps",
    "battery_percent",
    "wheel_speed_rads",
    "fuel_used_kg",
    "zone_temp_c",
    "storage_fill_percent",
    "module_value",
    "range_m",
]
UNITS: dict[str, str] = {
    "attitude_error_deg": "deg",
    "pointing_error_deg": "deg",
    "rate_dps": "deg/s",
    "battery_percent": "%",
    "wheel_speed_rads": "rad/s",
    "fuel_used_kg": "kg",
    "zone_temp_c": "deg C",
    "storage_fill_percent": "%",
    "module_value": "",
    "range_m": "m",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Objective(_Strict):
    """Fields every objective has.

    Attributes:
        id: Short name, unique in the scenario.
        description: What the trainee must do, as the console shows it.
        vehicle: Spacecraft it applies to; may be omitted when the scenario has one.
        weight: Share of the score this objective carries.
        required: The run fails its grade when this objective is missed, whatever the score.
    """

    id: str = Field(pattern=ID_PATTERN)
    description: str = Field(min_length=1)
    vehicle: str | None = None
    weight: float = Field(default=1.0, ge=0)
    required: bool = False


class _Windowed(_Objective):
    """An objective judged over a window of the run.

    Attributes:
        after_event: Window opens when this ``[[events]]`` id fires.
        from_s: Window opens at this many simulated seconds from the start.
        until_s: Window closes at this many simulated seconds from the start.
    """

    after_event: str | None = Field(default=None, pattern=ID_PATTERN)
    from_s: float | None = Field(default=None, ge=0)
    until_s: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_start(self) -> _Windowed:
        if self.after_event is not None and self.from_s is not None:
            raise ValueError("a window opens at `after_event` or `from_s`, not both")
        if self.from_s is not None and self.until_s is not None and self.until_s <= self.from_s:
            raise ValueError("`until_s` must come after `from_s`")
        return self


class _Zoned(BaseModel):
    """What some quantities name besides the spacecraft: a thermal node, an item, another craft.

    ``zone_temp_c`` names its thermal node as ``zone``, ``module_value`` its ``item`` and
    ``range_m`` the other spacecraft as ``of``.

    The item is a ``[[telemetry.<vehicle>]]`` value as ``set.field`` or ``set.field[i]``; an
    array field without an index reads as its Euclidean norm.
    """

    @model_validator(mode="after")
    def _zone_with_temperature(self) -> _Zoned:
        quantity, zone = getattr(self, "quantity", None), getattr(self, "zone", None)
        if (quantity == "zone_temp_c") != (zone is not None):
            raise ValueError("`zone` goes with quantity zone_temp_c, and only with it")
        item = getattr(self, "item", None)
        if (quantity == "module_value") != (item is not None):
            raise ValueError("`item` goes with quantity module_value, and only with it")
        if item is not None:
            parse_item(item)
        if (quantity == "range_m") != (getattr(self, "of", None) is not None):
            raise ValueError("`of` goes with quantity range_m, and only with it")
        return self


class LimitObjective(_Windowed, _Zoned):
    """A quantity stays within a bound for the whole window: ``kind = "limit"``.

    Attributes:
        quantity: What is bounded.
        zone: Thermal node of a ``zone_temp_c`` quantity.
        item: Telemetry item of a ``module_value`` quantity.
        of: The other spacecraft of a ``range_m`` quantity.
        at_most: Upper bound, in the quantity's unit.
        at_least: Lower bound, in the quantity's unit.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["limit"] = "limit"
    quantity: Quantity
    zone: str | None = None
    item: str | None = None
    of: str | None = None
    at_most: float | None = None
    at_least: float | None = None
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None

    @model_validator(mode="after")
    def _one_bound(self) -> LimitObjective:
        if (self.at_most is None) == (self.at_least is None):
            raise ValueError("a limit names exactly one of `at_most` or `at_least`")
        return self


class HoldObjective(_Windowed, _Zoned):
    """A quantity stays under a threshold for long enough: ``kind = "hold"``.

    Attributes:
        quantity: What is held.
        zone: Thermal node of a ``zone_temp_c`` quantity.
        item: Telemetry item of a ``module_value`` quantity.
        of: The other spacecraft of a ``range_m`` quantity.
        below: Threshold, in the quantity's unit.
        for_s: Simulated seconds it must stay below.
        accumulate: ``continuous`` needs one unbroken stretch; ``cumulative`` adds them up.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["hold"] = "hold"
    quantity: Quantity
    zone: str | None = None
    item: str | None = None
    of: str | None = None
    below: float
    for_s: float = Field(gt=0)
    accumulate: Literal["continuous", "cumulative"] = "continuous"
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None


class RecoverObjective(_Objective, _Zoned):
    """A quantity is back under a threshold soon enough after an event: ``kind = "recover"``.

    Attributes:
        quantity: What must recover.
        zone: Thermal node of a ``zone_temp_c`` quantity.
        item: Telemetry item of a ``module_value`` quantity.
        of: The other spacecraft of a ``range_m`` quantity.
        below: Threshold, in the quantity's unit.
        within_s: Simulated seconds allowed after the event fires.
        after_event: The ``[[events]]`` id the clock starts from.
        target_sigma_BN: Attitude the error is measured from (MRP); inertial by default.
        in_mode: Count only samples taken in this pointing mode.
    """

    kind: Literal["recover"] = "recover"
    quantity: Quantity
    zone: str | None = None
    item: str | None = None
    of: str | None = None
    below: float
    within_s: float = Field(gt=0)
    after_event: str = Field(pattern=ID_PATTERN)
    target_sigma_BN: tuple[float, float, float] = (0.0, 0.0, 0.0)
    in_mode: str | None = None


class SafeModeObjective(_Objective):
    """The flight software enters safe mode no more often than allowed: ``kind = "safe_mode"``.

    Attributes:
        at_most: Most safe-mode entries allowed.
    """

    kind: Literal["safe_mode"] = "safe_mode"
    at_most: int = Field(ge=0)


class CommandsObjective(_Objective):
    """The spacecraft rejects no more ground commands than allowed: ``kind = "commands"``.

    Attributes:
        rejected_at_most: Most uplinked commands the command counter may refuse.
    """

    kind: Literal["commands"] = "commands"
    rejected_at_most: int = Field(ge=0)


class DownlinkObjective(_Objective):
    """Enough files reach the ground: ``kind = "downlink"``.

    Attributes:
        at_least: Fewest CFDP transfers the ground must confirm complete.
        source_prefix: Count only files whose onboard path starts with this, e.g.
            ``/cf/products/``.
    """

    kind: Literal["downlink"] = "downlink"
    at_least: int = Field(ge=1)
    source_prefix: str | None = Field(default=None, pattern=r"^/")


class BrownoutObjective(_Objective):
    """The PDU's undervoltage cutoff trips no more often than allowed: ``kind = "brownout"``.

    Attributes:
        at_most: Most cutoffs allowed.
    """

    kind: Literal["brownout"] = "brownout"
    at_most: int = Field(ge=0)


class LoadShedObjective(_Objective):
    """EPS sheds loads a counted number of times: ``kind = "load_shed"``.

    Attributes:
        at_least: Fewest load sheds expected.
        at_most: Most load sheds allowed.
    """

    kind: Literal["load_shed"] = "load_shed"
    at_least: int | None = Field(default=None, ge=0)
    at_most: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_bound(self) -> LoadShedObjective:
        if (self.at_most is None) == (self.at_least is None):
            raise ValueError("a load_shed objective names exactly one of `at_most` or `at_least`")
        return self


class DutyObjective(_Windowed):
    """A PDU switch is closed for enough of the window: ``kind = "duty"``.

    Attributes:
        switch: The ``[pdu.<vehicle>]`` switch name.
        at_least_percent: Smallest share of the window the switch is on [%].
    """

    kind: Literal["duty"] = "duty"
    switch: str = Field(min_length=1)
    at_least_percent: float = Field(ge=0.0, le=100.0)


class PointedCollectionObjective(_Objective):
    """The payload collects only while pointed at its target: ``kind = "pointed_collection"``.

    Attributes:
        grace_s: Longest stretch of collection off target that is excused [s]; the payload
            app's stop lands on the tick after the one it decided on.
        at_least_s: Shortest time collecting on target over the run [s].
    """

    kind: Literal["pointed_collection"] = "pointed_collection"
    grace_s: float = Field(default=3.0, ge=0.0)
    at_least_s: float = Field(default=0.0, ge=0.0)


class ChecksumObjective(_Objective):
    """CS reports no checksum failure past a deadline after an event: ``kind = "checksum"``.

    Met when the last CS checksum failure the onboard log holds comes no later than
    ``within_s`` after ``after_event`` fires; a run whose memory never fails its checksum
    meets it too.

    Attributes:
        after_event: The ``[[events]]`` id the clock starts from, usually the upset.
        within_s: Simulated seconds allowed to restore the memory CS checksums.
    """

    kind: Literal["checksum"] = "checksum"
    after_event: str = Field(pattern=ID_PATTERN)
    within_s: float = Field(gt=0)


class RelayObjective(_Windowed):
    """Relayed packets cross a crosslink in a window: ``kind = "relay"``.

    Counts the relayed packets the link service delivers to the receiver of the
    ``[crosslink.<link>]`` link.

    Attributes:
        link: The crosslink's name.
        at_least: Fewest packets that must cross in the window.
        at_most: Most packets allowed to cross in the window, e.g. 0 during an outage.
    """

    kind: Literal["relay"] = "relay"
    link: str = Field(pattern=ID_PATTERN)
    at_least: int | None = Field(default=None, ge=0)
    at_most: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _a_bound(self) -> RelayObjective:
        if self.at_least is None and self.at_most is None:
            raise ValueError("a relay objective needs `at_least`, `at_most` or both")
        return self


class ApproachRulesObjective(_Windowed):
    """The vehicle breaks no approach rule in the window: ``kind = "approach_rules"``.

    Judges the flown track by the scenario's ``[[keep_out]]`` and ``[[approach]]``
    (``sim/approach.py``) between the vehicle and everything a rule names.

    Attributes:
        rules: The rules that count; all of them by default.
        excuse_s: Longest stretch outside a rule that is excused [s].
    """

    kind: Literal["approach_rules"] = "approach_rules"
    rules: list[Literal["keep_out", "corridor", "speed"]] = Field(
        default=["keep_out", "corridor", "speed"], min_length=1
    )
    excuse_s: float = Field(default=0.0, ge=0)


class CalledObjective(_Objective):
    """The crew stops an approach soon enough after an event: ``kind = "called"``.

    Attributes:
        calls: What counts: an ``abort``, a ``no-go`` at a hold, or a plan's ``withdraw``.
        after_event: The ``[[events]]`` id the clock starts from.
        within_s: Simulated seconds allowed.
    """

    kind: Literal["called"] = "called"
    calls: list[Literal["abort", "no-go", "withdraw"]] = Field(
        default=["abort", "no-go", "withdraw"], min_length=1
    )
    after_event: str = Field(pattern=ID_PATTERN)
    within_s: float = Field(gt=0)


Objective = Annotated[
    LimitObjective
    | HoldObjective
    | RecoverObjective
    | SafeModeObjective
    | CommandsObjective
    | DownlinkObjective
    | BrownoutObjective
    | LoadShedObjective
    | DutyObjective
    | PointedCollectionObjective
    | ChecksumObjective
    | RelayObjective
    | ApproachRulesObjective
    | CalledObjective,
    Field(discriminator="kind"),
]

OBJECTIVES = TypeAdapter(list[Objective])


def raw_objectives(doc: Mapping[str, Any]) -> list[Any]:
    """Return a scenario document's raw ``[[objectives]]`` tables."""
    raw = doc.get(SECTION, [])
    return raw if isinstance(raw, list) else [raw]


def parse(raw: list[Any]) -> list[Objective]:
    """Validate raw ``[[objectives]]`` tables; raises pydantic's ValidationError."""
    return OBJECTIVES.validate_python(raw)


def check(
    objectives: list[Objective], vehicles: list[str], event_ids: set[str]
) -> list[tuple[int, str]]:
    """Return (index, message) for every objective that names what the scenario lacks."""
    problems: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, objective in enumerate(objectives):
        if objective.id in seen:
            problems.append((index, f"objective id {objective.id!r} is used twice"))
        seen.add(objective.id)
        if objective.vehicle is None:
            if len(vehicles) != 1:
                problems.append((index, "name a `vehicle`: this scenario has several spacecraft"))
        elif objective.vehicle not in vehicles:
            problems.append(
                (
                    index,
                    f"names no spacecraft {objective.vehicle!r}; "
                    f"this scenario has {', '.join(vehicles)}",
                )
            )
        other = getattr(objective, "of", None)
        if other is not None and (other not in vehicles or other == objective.vehicle):
            problems.append((index, f"`of` names another spacecraft, not {other!r}"))
        event = getattr(objective, "after_event", None)
        if event is not None and event not in event_ids:
            known = ", ".join(sorted(event_ids)) or "none"
            problems.append((index, f"names no event id {event!r}; event ids: {known}"))
    return problems


def vehicle_of(objective: Objective, vehicles: list[str]) -> str:
    """Return the spacecraft an objective applies to."""
    return objective.vehicle if objective.vehicle is not None else vehicles[0]


def load(path: str | Path) -> tuple[list[Objective], list[ScenarioEvent], list[str]]:
    """Read a scenario's objectives, events and spacecraft names, checked against each other.

    Raises ValueError (pydantic's ValidationError included) when they do not agree.
    """
    doc = load_document(path)
    _rest, raw_events = split_events(doc)
    events = parse_events(raw_events)
    objectives = parse(raw_objectives(doc))
    vehicles = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
    ids = {e.id for e in events if e.id is not None}
    problems = check(objectives, vehicles, ids)
    crosslinks = doc.get("crosslink", {})
    for i, objective in enumerate(objectives):
        if isinstance(objective, RelayObjective) and objective.link not in crosslinks:
            problems.append((i, f"no crosslink {objective.link!r} in this scenario"))
        if isinstance(objective, ApproachRulesObjective) and not (
            doc.get("keep_out") or doc.get("approach")
        ):
            problems.append((i, "this scenario has no [[keep_out]] or [[approach]]"))
    if problems:
        raise ValueError(
            "[[objectives]]: "
            + "; ".join(f"objective {i + 1}: {message}" for i, message in problems)
        )
    return objectives, events, vehicles
