"""Grade a flight record against its scenario's ``[[objectives]]`` (``sim/objectives.py``).

Grading reads only the record: the scenario snapshot, ``samples.jsonl`` (truth and FCS mode
at every tick), ``events.jsonl`` (what the timeline and instructor applied), and each
spacecraft's onboard and link logs. The same record always gets the same grade, so a stored
flight can be graded again offline:

    uv run python -m sim.grading state/control/flights/<flight>

Times in a grade are simulated seconds from the start of the run.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sim.approach import broken
from sim.flight_report import CROSSLINK_LOG, LINK_DIR, ONBOARD_DIR
from sim.module_telemetry import sampled_value
from sim.objectives import (
    UNITS,
    ApproachRulesObjective,
    BrownoutObjective,
    CalledObjective,
    ChecksumObjective,
    CommandsObjective,
    DownlinkObjective,
    DutyObjective,
    HoldObjective,
    LimitObjective,
    LoadShedObjective,
    Objective,
    PointedCollectionObjective,
    RecoverObjective,
    RelayObjective,
    SafeModeObjective,
    load,
    vehicle_of,
)
from sim.run_control import EVENTS_FILE
from sim.samples import SAMPLES_FILE, read_samples
from sim.scenario_events import load_document
from sim.track import HEADER_FILE, ROWS_FILE
from sim.truth_checks import _angle_gap_rad, _mrp_to_quat

#: FCS mode the step ack reports while the flight software is in safe mode.
FCS_SAFE = 2
#: The flight track inside a record (``sim/track.py``).
TRACK_DIR = "track"
#: Evidence lines kept per objective.
EVIDENCE_KEEP = 6
#: Onboard events that mean the command counter refused an uplinked command.
_REJECT = re.compile(r"/GS_TCP \d+: (CMD REJECTED|uplink frame carried no ground command count)")
_SAFE = re.compile(r"/FCS \d+: .*ENABLED->SAFE")
#: The EPS event of one load shed (eps_events.h EPS_SHED_INF_EID).
_SHED = re.compile(r"/EPS 11: (LOAD SHED: .*)$")
#: A CS checksum failure (cs_utils.c, every ``*_MISCOMPARE_ERR_EID``) and what failed.
_MISCOMPARE = re.compile(r"/CS \d+: Checksum Failure: (.+?), Expected")
#: Any CS event: the vehicle runs CS.
_CS = re.compile(r"/CS \d+: ")
_EVS_TIME = re.compile(r"EVS Port\d+ \d{4}-(\d{3})-(\d\d):(\d\d):(\d\d(?:\.\d+)?) ")
#: The crosslink router's line for each relayed packet it delivers (sim/crosslink_router.py).
_RELAYED = re.compile(r"crosslink: ([a-z0-9_-]+): relay 0x[0-9A-F]{4} delivered at sim ([0-9.]+) s")
_DELIVERED = re.compile(
    r"CFDP file delivered to the ground: transaction (\d+:\d+) \(sim ([0-9.]+) s\)"
    r"(?: (\S+) \()?"
)


@dataclass
class Evidence:
    """What a flight record holds for grading, per spacecraft where it applies."""

    time_origin_s: float = 0.0
    times: list[float] = field(default_factory=list)
    samples: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    event_index: dict[str, int] = field(default_factory=dict)
    onboard: dict[str, list[str]] = field(default_factory=dict)
    link: dict[str, list[str]] = field(default_factory=dict)
    crosslink: list[str] | None = None
    #: Each stretch the flown track broke an approach rule in; None without a track or rules.
    broken: list[dict[str, Any]] | None = None

    @property
    def end_s(self) -> float | None:
        """The last sampled time, from the start of the run."""
        return self.times[-1] if self.times else None

    def fired_s(self, event_id: str) -> float | None:
        """Return when the ``[[events]]`` entry ``event_id`` fired, or None if it never did."""
        index = self.event_index.get(event_id)
        if index is None:
            return None
        for record in self.events:
            if record.get("source") == "scenario" and record.get("event") == index:
                return float(record["sim_time_s"]) - self.time_origin_s
        return None


def load_evidence(flight_dir: Path, vehicles: list[str], event_ids: list[str | None]) -> Evidence:
    """Read a flight record's samples, applied events and logs."""
    evidence = Evidence(event_index={e: i for i, e in enumerate(event_ids) if e is not None})
    samples = flight_dir / SAMPLES_FILE
    if samples.is_file():
        header, rows = read_samples(samples)
        evidence.time_origin_s = float(header.get("time_origin_s", 0.0))
        per = {name: [] for name in header.get("spacecraft", [])}
        for row in rows:
            evidence.times.append(float(row["t"]) - evidence.time_origin_s)
            for name, series in per.items():
                series.append(row.get(name) or {})
        evidence.samples = per
    events = flight_dir / EVENTS_FILE
    if events.is_file():
        for line in events.read_text("utf-8", errors="replace").splitlines():
            if line.strip():
                evidence.events.append(json.loads(line))
    for name in vehicles:
        for folder, into in ((ONBOARD_DIR, evidence.onboard), (LINK_DIR, evidence.link)):
            path = flight_dir / folder / f"{name}.log"
            if path.is_file():
                into[name] = path.read_text("utf-8", errors="replace").splitlines()
    crosslink = flight_dir / LINK_DIR / f"{CROSSLINK_LOG}.log"
    if crosslink.is_file():
        evidence.crosslink = crosslink.read_text("utf-8", errors="replace").splitlines()
    evidence.broken = _broken_rules(flight_dir)
    return evidence


def _broken_rules(flight_dir: Path) -> list[dict[str, Any]] | None:
    track = flight_dir / TRACK_DIR
    if not (track / HEADER_FILE).is_file() or not (track / ROWS_FILE).is_file():
        return None
    try:
        doc = load_document(scenario_of(flight_dir))
    except (OSError, ValueError):
        return None
    return broken(doc, track) if doc.get("keep_out") or doc.get("approach") else None


# ---- quantities --------------------------------------------------------------------------


def _series(
    evidence: Evidence,
    vehicle: str,
    quantity: str,
    target: tuple[float, float, float],
    in_mode: str | None = None,
    zone: str | None = None,
    item: str | None = None,
    of: str | None = None,
) -> list[float | None]:
    """Return one quantity at every sample, None where the spacecraft lacks it.

    With ``in_mode``, a sample taken in another pointing mode is None too.
    """
    rows = evidence.samples.get(vehicle, [])
    if quantity == "zone_temp_c":
        values = [(r.get("zones_c") or {}).get(zone) for r in rows]
    elif quantity == "module_value":
        assert item is not None
        values = [sampled_value(r, item) for r in rows]
    elif quantity == "range_m":
        values = [(r.get("ranges_m") or {}).get(of) for r in rows]
    else:
        values = _quantity(rows, quantity, target)
    if in_mode is None:
        return values
    return [
        v if r.get("pointing_mode") == in_mode else None for r, v in zip(rows, values, strict=True)
    ]


def _quantity(
    rows: list[dict[str, Any]], quantity: str, target: tuple[float, float, float]
) -> list[float | None]:
    if quantity == "rate_dps":
        return [
            math.degrees(math.sqrt(sum(w * w for w in r["omega"]))) if "omega" in r else None
            for r in rows
        ]
    if quantity == "attitude_error_deg":
        q_target = _mrp_to_quat(target)
        return [
            math.degrees(_angle_gap_rad(_mrp_to_quat(tuple(r["sigma"])), q_target))
            if "sigma" in r
            else None
            for r in rows
        ]
    if quantity == "pointing_error_deg":
        return [r.get("pointing_error_deg") for r in rows]
    if quantity == "battery_percent":
        return [None if r.get("battery") is None else 100.0 * r["battery"] for r in rows]
    if quantity == "wheel_speed_rads":
        return [r.get("wheel_rads") for r in rows]
    if quantity == "storage_fill_percent":
        return [(r.get("payload") or {}).get("storage_fill_percent") for r in rows]
    if quantity == "fuel_used_kg":
        start = next((r["fuel_kg"] for r in rows if r.get("fuel_kg") is not None), None)
        return [
            None if start is None or r.get("fuel_kg") is None else start - r["fuel_kg"]
            for r in rows
        ]
    raise ValueError(f"unknown quantity {quantity!r}")


def _fmt(value: float) -> str:
    return f"{value:.4g}"


def _result(
    objective: Objective,
    vehicle: str,
    status: str,
    *,
    measured: float | None = None,
    unit: str = "",
    target: str = "",
    decided_s: float | None = None,
    evidence: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": objective.id,
        "description": objective.description,
        "kind": objective.kind,
        "vehicle": vehicle,
        "required": objective.required,
        "weight": objective.weight,
        "status": status,
        "measured": measured,
        "unit": unit,
        "target": target,
        "decided_s": decided_s,
        "evidence": (evidence or [])[:EVIDENCE_KEEP],
    }


def _window(
    objective: LimitObjective
    | HoldObjective
    | DutyObjective
    | RelayObjective
    | ApproachRulesObjective,
    evidence: Evidence,
) -> tuple[float, float] | str:
    """Return the objective's (start, end) from the start of the run, or why it has none."""
    end = evidence.end_s
    if end is None:
        return "the record has no samples"
    start = objective.from_s or 0.0
    if objective.after_event is not None:
        fired = evidence.fired_s(objective.after_event)
        if fired is None:
            return f"event {objective.after_event!r} never fired"
        start = fired
    stop = min(end, objective.until_s) if objective.until_s is not None else end
    if stop < start:
        return f"the run ended at {_fmt(end)} s, before the window opened at {_fmt(start)} s"
    return start, stop


def _in_window(
    evidence: Evidence, values: list[float | None], start: float, stop: float
) -> list[tuple[float, float]]:
    return [
        (t, v)
        for t, v in zip(evidence.times, values, strict=True)
        if v is not None and start - 1e-9 <= t <= stop + 1e-9
    ]


def _sample_step(times: list[float]) -> float:
    """The sample spacing: the median gap between samples."""
    gaps = sorted(b - a for a, b in itertools.pairwise(times))
    return gaps[len(gaps) // 2] if gaps else 0.0


# ---- one function per kind ------------------------------------------------------------------


def _limit(objective: LimitObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    unit = UNITS[objective.quantity]
    upper = objective.at_most is not None
    bound = objective.at_most if upper else objective.at_least
    assert bound is not None
    target = f"{'<=' if upper else '>='} {_fmt(bound)} {unit}"
    window = _window(objective, evidence)
    if isinstance(window, str):
        return _result(objective, vehicle, "no data", unit=unit, target=target, evidence=[window])
    start, stop = window
    values = _series(
        evidence,
        vehicle,
        objective.quantity,
        objective.target_sigma_BN,
        objective.in_mode,
        objective.zone,
        objective.item,
        objective.of,
    )
    seen = _in_window(evidence, values, start, stop)
    if not seen:
        why = f"{vehicle} has no {objective.quantity} between {_fmt(start)} and {_fmt(stop)} s"
        return _result(objective, vehicle, "no data", unit=unit, target=target, evidence=[why])
    worst_t, worst = (max if upper else min)(seen, key=lambda tv: tv[1])
    over = [(t, v) for t, v in seen if (v > bound if upper else v < bound)]
    lines = [
        f"{'peak' if upper else 'lowest'} {_fmt(worst)} {unit} at t={_fmt(worst_t)} s "
        f"over {_fmt(start)}..{_fmt(stop)} s ({len(seen)} samples)"
    ]
    if over:
        lines.append(
            f"first outside the bound at t={_fmt(over[0][0])} s: {_fmt(over[0][1])} {unit}"
        )
        lines.append(f"{len(over)} of {len(seen)} samples outside the bound")
    return _result(
        objective,
        vehicle,
        "missed" if over else "met",
        measured=worst,
        unit=unit,
        target=target,
        decided_s=over[0][0] if over else stop,
        evidence=lines,
    )


def _hold(objective: HoldObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    unit = UNITS[objective.quantity]
    target = (
        f"< {_fmt(objective.below)} {unit} for {_fmt(objective.for_s)} s ({objective.accumulate})"
    )
    window = _window(objective, evidence)
    if isinstance(window, str):
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[window])
    start, stop = window
    values = _series(
        evidence,
        vehicle,
        objective.quantity,
        objective.target_sigma_BN,
        objective.in_mode,
        objective.zone,
        objective.item,
        objective.of,
    )
    seen = _in_window(evidence, values, start, stop)
    if not seen:
        why = f"{vehicle} has no {objective.quantity} between {_fmt(start)} and {_fmt(stop)} s"
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[why])
    step = _sample_step(evidence.times)
    best = run = total = 0.0
    run_start: float | None = None
    decided: float | None = None
    for t, v in seen:
        if v < objective.below:
            if run_start is None:
                run_start = t
            run += step
            total += step
            best = max(best, run)
            held = run if objective.accumulate == "continuous" else total
            if decided is None and held >= objective.for_s - 1e-9:
                decided = t + step
        else:
            run, run_start = 0.0, None
    measured = best if objective.accumulate == "continuous" else total
    lines = [
        f"longest stretch under {_fmt(objective.below)} {unit}: {_fmt(best)} s; "
        f"{_fmt(total)} s in all, over {_fmt(start)}..{_fmt(stop)} s"
    ]
    if decided is not None:
        lines.append(f"reached {_fmt(objective.for_s)} s at t={_fmt(decided)} s")
    return _result(
        objective,
        vehicle,
        "met" if decided is not None else "missed",
        measured=measured,
        unit="s",
        target=target,
        decided_s=decided if decided is not None else stop,
        evidence=lines,
    )


def _recover(objective: RecoverObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    unit = UNITS[objective.quantity]
    target = (
        f"< {_fmt(objective.below)} {unit} within {_fmt(objective.within_s)} s "
        f"of {objective.after_event}"
    )
    fired = evidence.fired_s(objective.after_event)
    if fired is None or evidence.end_s is None:
        why = (
            "the record has no samples"
            if evidence.end_s is None
            else f"event {objective.after_event!r} never fired"
        )
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[why])
    values = _series(
        evidence,
        vehicle,
        objective.quantity,
        objective.target_sigma_BN,
        objective.in_mode,
        objective.zone,
        objective.item,
        objective.of,
    )
    after = _in_window(evidence, values, fired, evidence.end_s)
    if not after:
        why = f"{vehicle} has no {objective.quantity} after t={_fmt(fired)} s"
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[why])
    lines = [f"{objective.after_event} fired at t={_fmt(fired)} s: {_fmt(after[0][1])} {unit}"]
    back = next(((t, v) for t, v in after if v < objective.below), None)
    deadline = fired + objective.within_s
    if back is None:
        lowest_t, lowest = min(after, key=lambda tv: tv[1])
        lines.append(f"never under; lowest {_fmt(lowest)} {unit} at t={_fmt(lowest_t)} s")
        return _result(
            objective,
            vehicle,
            "missed",
            unit="s",
            target=target,
            decided_s=min(deadline, evidence.end_s),
            evidence=lines,
        )
    took = back[0] - fired
    lines.append(f"under at t={_fmt(back[0])} s ({_fmt(back[1])} {unit}), {_fmt(took)} s after")
    met = took <= objective.within_s + 1e-9
    return _result(
        objective,
        vehicle,
        "met" if met else "missed",
        measured=took,
        unit="s",
        target=target,
        decided_s=back[0] if met else deadline,
        evidence=lines,
    )


def _onboard_time(line: str, origin_s: float) -> float | None:
    """Return an onboard event's mission time, from the start of the run."""
    match = _EVS_TIME.search(line)
    if match is None:
        return None
    day, hours, minutes, seconds = match.groups()
    met = (int(day) - 1) * 86400 + int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return met - origin_s


def _bounded_count(
    objective: Objective,
    vehicle: str,
    evidence: Evidence,
    *,
    at_most: int,
    hits: list[tuple[float | None, str]],
    noun: str,
) -> dict[str, Any]:
    """Judge a count that must stay at or under ``at_most``; ``hits`` are (time, line)."""
    count = len(hits)
    lines = [f"{count} {noun}"] + [
        f"t={_fmt(t)} s: {text}" if t is not None else text for t, text in hits
    ]
    over = hits[at_most] if count > at_most else None
    return _result(
        objective,
        vehicle,
        "missed" if over else "met",
        measured=float(count),
        unit="",
        target=f"<= {at_most}",
        decided_s=over[0] if over else evidence.end_s,
        evidence=lines,
    )


def _safe_mode(objective: SafeModeObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    rows = evidence.samples.get(vehicle, [])
    modes = [r.get("fcs_mode") for r in rows]
    if not any(m is not None for m in modes):
        why = f"{vehicle}'s samples carry no FCS mode (no lockstep step acks)"
        return _result(
            objective, vehicle, "no data", target=f"<= {objective.at_most}", evidence=[why]
        )
    hits: list[tuple[float | None, str]] = []
    previous: int | None = None
    for t, mode in zip(evidence.times, modes, strict=True):
        if mode == FCS_SAFE and previous != FCS_SAFE:
            hits.append((t, "FCS step ack reports SAFE"))
        previous = mode
    onboard = [line for line in evidence.onboard.get(vehicle, []) if _SAFE.search(line)]
    result = _bounded_count(
        objective,
        vehicle,
        evidence,
        at_most=objective.at_most,
        hits=hits,
        noun="safe-mode entries",
    )
    result["evidence"] = (result["evidence"] + [f"onboard: {line}" for line in onboard])[
        :EVIDENCE_KEEP
    ]
    return result


def _commands(objective: CommandsObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    lines = evidence.onboard.get(vehicle)
    if not lines:
        why = f"the record has no onboard log for {vehicle}"
        return _result(
            objective, vehicle, "no data", target=f"<= {objective.rejected_at_most}", evidence=[why]
        )
    hits: list[tuple[float | None, str]] = [
        (_onboard_time(line, evidence.time_origin_s), line.split(": ", 1)[-1])
        for line in lines
        if _REJECT.search(line)
    ]
    return _bounded_count(
        objective,
        vehicle,
        evidence,
        at_most=objective.rejected_at_most,
        hits=hits,
        noun="ground commands rejected onboard",
    )


def _downlink(objective: DownlinkObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    target = f">= {objective.at_least}"
    lines = evidence.link.get(vehicle)
    if lines is None:
        why = f"the record has no link log for {vehicle}"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    prefix = objective.source_prefix
    files: dict[str, tuple[float, str]] = {}
    for line in lines:
        if (match := _DELIVERED.search(line)) is None:
            continue
        name = match.group(3) or ""
        if prefix is not None and not name.startswith(prefix):
            continue
        t = float(match.group(2)) - evidence.time_origin_s
        files.setdefault(match.group(1), (t, name))
    found = list(files.items())
    met = len(found) >= objective.at_least
    noun = "files" if prefix is None else f"files from {prefix}"
    return _result(
        objective,
        vehicle,
        "met" if met else "missed",
        measured=float(len(found)),
        target=target,
        decided_s=found[objective.at_least - 1][1][0] if met else evidence.end_s,
        evidence=[f"{len(found)} {noun} confirmed by the ground"]
        + [f"transaction {txn} at t={_fmt(t)} s {name}".rstrip() for txn, (t, name) in found],
    )


def _brownout(objective: BrownoutObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    rows = evidence.samples.get(vehicle, [])
    if not any(r.get("pdu") for r in rows):
        why = f"{vehicle}'s samples carry no PDU (the scenario declares no [pdu.{vehicle}])"
        return _result(
            objective, vehicle, "no data", target=f"<= {objective.at_most}", evidence=[why]
        )
    hits: list[tuple[float | None, str]] = []
    previous = False
    for t, row in zip(evidence.times, rows, strict=True):
        cutoff = bool((row.get("pdu") or {}).get("undervoltage"))
        if cutoff and not previous:
            hits.append((t, "undervoltage cutoff: battery empty, non-essential loads opened"))
        previous = cutoff
    return _bounded_count(
        objective, vehicle, evidence, at_most=objective.at_most, hits=hits, noun="brownouts"
    )


def _load_shed(objective: LoadShedObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    lines = evidence.onboard.get(vehicle)
    bound = objective.at_most if objective.at_most is not None else objective.at_least
    target = f"{'<=' if objective.at_most is not None else '>='} {bound}"
    if not lines:
        why = f"the record has no onboard log for {vehicle}"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    hits: list[tuple[float | None, str]] = [
        (_onboard_time(line, evidence.time_origin_s), match.group(1))
        for line in lines
        if (match := _SHED.search(line)) is not None
    ]
    if objective.at_most is not None:
        return _bounded_count(
            objective, vehicle, evidence, at_most=objective.at_most, hits=hits, noun="load sheds"
        )
    assert objective.at_least is not None
    met = len(hits) >= objective.at_least
    reached = hits[objective.at_least - 1][0] if met and objective.at_least else evidence.end_s
    return _result(
        objective,
        vehicle,
        "met" if met else "missed",
        measured=float(len(hits)),
        target=target,
        decided_s=reached,
        evidence=[f"{len(hits)} load sheds"]
        + [f"t={_fmt(t)} s: {text}" if t is not None else text for t, text in hits],
    )


def _duty(objective: DutyObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    target = f">= {_fmt(objective.at_least_percent)} % on"
    window = _window(objective, evidence)
    if isinstance(window, str):
        return _result(objective, vehicle, "no data", unit="%", target=target, evidence=[window])
    start, stop = window
    rows = evidence.samples.get(vehicle, [])
    states = [
        None if not r.get("pdu") else float(objective.switch in r["pdu"].get("on", []))
        for r in rows
    ]
    seen = _in_window(evidence, states, start, stop)
    if not seen:
        why = f"{vehicle} has no PDU samples between {_fmt(start)} and {_fmt(stop)} s"
        return _result(objective, vehicle, "no data", unit="%", target=target, evidence=[why])
    duty = 100.0 * sum(v for _t, v in seen) / len(seen)
    first_off = next((t for t, v in seen if v == 0.0), None)
    lines = [
        f"{objective.switch} on for {_fmt(duty)} % of {len(seen)} samples "
        f"over {_fmt(start)}..{_fmt(stop)} s"
    ]
    if first_off is not None:
        lines.append(f"first seen off at t={_fmt(first_off)} s")
    return _result(
        objective,
        vehicle,
        "met" if duty >= objective.at_least_percent - 1e-9 else "missed",
        measured=duty,
        unit="%",
        target=target,
        decided_s=stop,
        evidence=lines,
    )


def _pointed_collection(
    objective: PointedCollectionObjective, vehicle: str, evidence: Evidence
) -> dict[str, Any]:
    rows = evidence.samples.get(vehicle, [])
    target = f"off target <= {_fmt(objective.grace_s)} s at a time"
    if not any(r.get("payload") for r in rows):
        why = f"{vehicle}'s samples carry no payload (the scenario declares no [payload.{vehicle}])"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    step = _sample_step(evidence.times)
    stretches: list[tuple[float, float, str]] = []
    on_target_s = 0.0
    start: float | None = None
    last_t = 0.0
    name = ""
    for t, row in zip(evidence.times, rows, strict=True):
        payload = row.get("payload") or {}
        off = bool(payload.get("collecting")) and not payload.get("pointed")
        if payload.get("collecting") and payload.get("pointed"):
            on_target_s += step
        if off and start is None:
            start, name = t, str(payload.get("target"))
        if not off and start is not None:
            stretches.append((start, last_t + step, name))
            start = None
        last_t = t
    if start is not None:
        stretches.append((start, last_t + step, name))
    worst = max((b - a for a, b, _ in stretches), default=0.0)
    over = [(a, b, n) for a, b, n in stretches if b - a > objective.grace_s + 1e-9]
    short = on_target_s < objective.at_least_s
    lines = [
        f"{_fmt(on_target_s)} s collecting on target; "
        f"{len(stretches)} stretches off target, the longest {_fmt(worst)} s"
    ] + [f"t={_fmt(a)}..{_fmt(b)} s: collecting over {n} while NOT POINTED" for a, b, n in over]
    if short:
        lines.append(f"fewer than {_fmt(objective.at_least_s)} s collected on target")
    return _result(
        objective,
        vehicle,
        "missed" if over or short else "met",
        measured=worst,
        unit="s",
        target=target,
        decided_s=over[0][0] if over else evidence.end_s,
        evidence=lines,
    )


def _checksum(objective: ChecksumObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    target = f"clean within {_fmt(objective.within_s)} s of {objective.after_event}"
    lines = evidence.onboard.get(vehicle) or []
    if not any(_CS.search(line) for line in lines):
        why = f"{vehicle} logged no CS events: the scenario declares no [memory.{vehicle}]"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    fired = evidence.fired_s(objective.after_event)
    if fired is None:
        why = f"event {objective.after_event!r} never fired"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    deadline = fired + objective.within_s
    failures = [
        (t, match.group(1))
        for line in lines
        if (match := _MISCOMPARE.search(line)) is not None
        and (t := _onboard_time(line, evidence.time_origin_s)) is not None
    ]
    late = [(t, what) for t, what in failures if t > deadline]
    last = max((t for t, _ in failures), default=None)
    return _result(
        objective,
        vehicle,
        "missed" if late else "met",
        measured=None if last is None else last - fired,
        unit="s",
        target=target,
        decided_s=late[0][0] if late else (last if last is not None else evidence.end_s),
        evidence=[f"{len(failures)} checksum failures, {len(late)} after t={_fmt(deadline)} s"]
        + [f"t={_fmt(t)} s: checksum failure in {what}" for t, what in (late or failures)[-4:]],
    )


def _relay(objective: RelayObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    bounds = [f">= {objective.at_least}"] if objective.at_least is not None else []
    bounds += [f"<= {objective.at_most}"] if objective.at_most is not None else []
    target = " and ".join(bounds)
    if evidence.crosslink is None:
        why = "the record has no crosslink log: the run carried no crosslink"
        return _result(objective, vehicle, "no data", target=target, evidence=[why])
    window = _window(objective, evidence)
    if isinstance(window, str):
        return _result(objective, vehicle, "no data", target=target, evidence=[window])
    start, stop = window
    times = [
        t
        for line in evidence.crosslink
        if (match := _RELAYED.search(line)) is not None
        and match.group(1) == objective.link
        and start - 1e-9 <= (t := float(match.group(2)) - evidence.time_origin_s) <= stop + 1e-9
    ]
    low = objective.at_least is None or len(times) >= objective.at_least
    high = objective.at_most is None or len(times) <= objective.at_most
    if not high:
        decided = times[objective.at_most or 0]
    elif low and objective.at_least:
        decided = times[objective.at_least - 1]
    else:
        decided = stop
    return _result(
        objective,
        vehicle,
        "met" if low and high else "missed",
        measured=float(len(times)),
        target=target,
        decided_s=decided,
        evidence=[
            f"{len(times)} packets relayed over {objective.link} "
            f"from t={_fmt(start)} s to t={_fmt(stop)} s"
        ],
    )


def _approach_rules(
    objective: ApproachRulesObjective, vehicle: str, evidence: Evidence
) -> dict[str, Any]:
    target = f"{', '.join(r.replace('_', '-') for r in objective.rules)} kept"
    if evidence.broken is None:
        why = "the record has no track, or its scenario no approach rules"
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[why])
    window = _window(objective, evidence)
    if isinstance(window, str):
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[window])
    start, stop = window
    stretches = []
    for v in evidence.broken:
        a = max(v["from"] - evidence.time_origin_s, start)
        b = min(v["until"] - evidence.time_origin_s, stop)
        if v["spacecraft"] == vehicle and v["rule"] in objective.rules and b >= a:
            stretches.append((a, b, v))
    over = [s for s in stretches if s[1] - s[0] >= objective.excuse_s]
    worst = max((b - a for a, b, _ in stretches), default=0.0)
    lines = [f"{len(over)} breaches from t={_fmt(start)} s to t={_fmt(stop)} s"] + [
        f"t={_fmt(a)}..{_fmt(b)} s: {v['rule'].replace('_', '-')} of {v['around']}, "
        f"{_fmt(v['value'])} against {_fmt(v['limit'])}"
        for a, b, v in over
    ]
    return _result(
        objective,
        vehicle,
        "missed" if over else "met",
        measured=worst,
        unit="s",
        target=target,
        decided_s=over[0][0] if over else stop,
        evidence=lines,
    )


def _called(objective: CalledObjective, vehicle: str, evidence: Evidence) -> dict[str, Any]:
    words = " or ".join(objective.calls)
    target = f"{words} within {_fmt(objective.within_s)} s of {objective.after_event}"
    fired = evidence.fired_s(objective.after_event)
    if fired is None:
        why = f"event {objective.after_event!r} never fired"
        return _result(objective, vehicle, "no data", unit="s", target=target, evidence=[why])
    calls = []
    for record in evidence.events:
        args = record.get("args") or {}
        what = args.get("call") if record.get("kind") == "decision" else record.get("kind")
        t = float(record.get("sim_time_s", 0.0)) - evidence.time_origin_s
        if what in objective.calls and t >= fired - 1e-9 and "refused" not in record:
            calls.append((t, str(what)))
    lines = [f"{objective.after_event} fired at t={_fmt(fired)} s"]
    lines += [f"{what} at t={_fmt(t)} s, {_fmt(t - fired)} s after" for t, what in calls]
    took = calls[0][0] - fired if calls else None
    met = took is not None and took <= objective.within_s + 1e-9
    return _result(
        objective,
        vehicle,
        "met" if met else "missed",
        measured=took,
        unit="s",
        target=target,
        decided_s=calls[0][0] if met else fired + objective.within_s,
        evidence=lines if calls else [*lines, f"no {words} after it"],
    )


_JUDGES: dict[type, Callable[[Any, str, Evidence], dict[str, Any]]] = {
    LimitObjective: _limit,
    HoldObjective: _hold,
    RecoverObjective: _recover,
    SafeModeObjective: _safe_mode,
    CommandsObjective: _commands,
    DownlinkObjective: _downlink,
    BrownoutObjective: _brownout,
    LoadShedObjective: _load_shed,
    DutyObjective: _duty,
    PointedCollectionObjective: _pointed_collection,
    ChecksumObjective: _checksum,
    RelayObjective: _relay,
    ApproachRulesObjective: _approach_rules,
    CalledObjective: _called,
}


# ---- the grade --------------------------------------------------------------------------


def grade(objectives: list[Objective], vehicles: list[str], evidence: Evidence) -> dict[str, Any]:
    """Return the grade: one result per objective, the weighted score and pass or fail.

    The grade passes when every required objective is met; when none is marked required,
    every objective must be met. A status of ``no data`` counts as not met.
    """
    return tally([_JUDGES[type(o)](o, vehicle_of(o, vehicles), evidence) for o in objectives])


def tally(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Return objective results with their count met, weighted score and pass or fail."""
    met = [r for r in results if r["status"] == "met"]
    weight = sum(r["weight"] for r in results)
    score = 100.0 * sum(r["weight"] for r in met) / weight if weight > 0 else None
    gating = [r for r in results if r["required"]] or results
    return {
        "objectives": results,
        "met": len(met),
        "total": len(results),
        "score": None if score is None else round(score, 1),
        "passed": all(r["status"] == "met" for r in gating) if results else None,
    }


def scenario_of(flight_dir: Path) -> Path:
    """Return the scenario snapshot in a flight record; raises ValueError unless exactly one."""
    found = sorted(flight_dir.glob("*.toml"))
    if len(found) != 1:
        raise ValueError(f"{flight_dir} holds {len(found)} scenario files, not one")
    return found[0]


def grade_flight(flight_dir: Path) -> dict[str, Any]:
    """Grade a flight record; a record that cannot be graded gets an ``error`` instead."""
    ungraded = {"objectives": [], "met": 0, "total": 0, "score": None, "passed": None}
    try:
        objectives, events, vehicles = load(scenario_of(flight_dir))
    except (OSError, ValueError) as exc:
        return {**ungraded, "error": str(exc)}
    try:
        evidence = load_evidence(flight_dir, vehicles, [e.id for e in events])
        return grade(objectives, vehicles, evidence)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {**ungraded, "error": f"the record does not read: {exc!r}"}


def grade_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Return the fields a run list shows: met, total, score and pass or fail."""
    return {k: result.get(k) for k in ("met", "total", "score", "passed")}


def format_grade(result: dict[str, Any]) -> list[str]:
    """Return a grade as text lines for a terminal."""
    if result.get("error"):
        return [f"not graded: {result['error']}"]
    if not result.get("objectives"):
        return ["no objectives"]
    outcome = "PASSED" if result["passed"] else "FAILED"
    score = "" if result["score"] is None else f", score {result['score']:g}%"
    out = [f"grade {outcome}: {result['met']}/{result['total']} objectives met{score}"]
    for r in result["objectives"]:
        measured = "-" if r["measured"] is None else f"{r['measured']:.4g} {r['unit']}".rstrip()
        when = "" if r["decided_s"] is None else f" at t={r['decided_s']:.1f} s"
        flag = " (required)" if r["required"] else ""
        out.append(
            f"  {r['status'].upper():<7} {r['id']} [{r['vehicle']}]{flag}: measured {measured},"
            f" target {r['target']}{when}"
        )
        out.append(f"          {r['description']}")
        out += [f"          - {line}" for line in r["evidence"]]
    return out


def main(argv: list[str] | None = None) -> int:
    """Grade a stored flight record and print the grade; exit 1 when it fails."""
    ap = argparse.ArgumentParser(prog="grading", description=__doc__.splitlines()[0])
    ap.add_argument("flight", type=Path, help="a flight record directory")
    ap.add_argument("--json", action="store_true", help="print the grade as JSON")
    args = ap.parse_args(argv)
    result = grade_flight(args.flight)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("\n".join(format_grade(result)))
    return 1 if result.get("passed") is False else 0


if __name__ == "__main__":
    sys.exit(main())
