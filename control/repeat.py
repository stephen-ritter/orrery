"""Repeat a flight record: its scenario with every command on its recorded tick, then compare.

The scenario's own events fire by themselves in the repeat, so only what operators added is
written into it: world commands from ``events.jsonl`` and ground commands from
``link/<vehicle>.commands.jsonl``. The commands the scenario sent are in the second file too
and are left out, or the repeat would send them twice.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np
import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import InlineTable

from control.track import TrackData, open_track
from sim.faults import RESETS, check_frame
from sim.run_control import EVENTS_FILE
from sim.track import LEADING, PER_SPACECRAFT

#: World commands an operator sends that a repeat applies as scenario events.
WORLD_KINDS = ("fault", "clear", "link", "crosslink", "delay", "note")
#: Commands that change only the wall clock; a repeat flies at its own pace, unpaused.
TIME_KINDS = ("pause", "resume", "pace")
#: Rows compared at a time.
CHUNK = 1 << 16
#: A link order: the mode, the delay scale and the fixed delay, negative for none.
LinkState = tuple[str, float, float]
DEFAULT_ORDER: LinkState = ("enforce", 1.0, -1.0)
#: Two sim times within this are one tick [s].
SAME_TICK_S = 1e-6


class RepeatError(ValueError):
    """A flight record that cannot be flown again."""


@dataclass
class Repeat:
    """What a repeat flies, and what in the record it cannot reproduce."""

    stem: str
    text: str
    duration_s: float
    equipment: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _rows(path: Path) -> list[dict[str, Any]]:
    """The JSON lines of ``path``; none when it is missing."""
    if not path.is_file():
        return []
    try:
        return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    except ValueError as exc:
        raise RepeatError(f"{path.name} does not read: {exc}") from exc


def _commands(record: Path, vehicle: str) -> list[dict[str, Any]]:
    """The ground commands sent to ``vehicle``, in the order the station numbered them."""
    rows = _rows(record / "link" / f"{vehicle}.commands.jsonl")
    return sorted(rows, key=lambda r: r["count"])


def _track(record: Path) -> TrackData:
    track = open_track(record)
    if track is None or len(track.rows) < 2:
        raise RepeatError("it has no track, so it never flew")
    return track


def _drop_scripted(
    rows: list[dict[str, Any]], vehicle: str, applied: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return ``rows`` without the commands the scenario's own events sent."""
    kept = list(rows)
    for event in applied:
        if event.get("source") != "scenario":
            continue
        kind, result = event["kind"], event.get("result") or {}
        if kind in ("uplink", "frame", "pointing") and event["args"].get("vehicle") == vehicle:
            frame = result.get("frame")
            if frame is None:
                raise RepeatError("it does not say which commands its scenario sent")
        elif kind == "resync" and vehicle in result.get("vehicles", []):
            frame = None
        else:
            continue
        for row in kept:
            wanted = row["resync"] if frame is None else row["frame"] == frame
            if wanted and abs(row["sent_s"] - event["sim_time_s"]) < SAME_TICK_S:
                kept.remove(row)
                break
    return kept


def _order_after(event: dict[str, Any], vehicle: str, order: LinkState) -> LinkState:
    """Return ``vehicle``'s link order once ``event`` applied to ``order``."""
    args = event["args"]
    if event["kind"] not in ("link", "delay") or args.get("vehicle", "all") not in (vehicle, "all"):
        return order
    if event["kind"] == "link":
        return (args["mode"], *order[1:])
    scale, fixed = args.get("scale"), args.get("fixed_s")
    return (
        order[0],
        1.0 if scale is None else float(scale),
        -1.0 if fixed is None else float(fixed),
    )


def _ground_action(vehicle: str, row: dict[str, Any]) -> dict[str, Any]:
    """Return the event action that sends one recorded ground command."""
    if row["resync"]:
        return {"kind": "resync", "vehicle": vehicle}
    action = {"kind": "frame", "vehicle": vehicle, "data": row["frame"]}
    try:
        check_frame(action, {vehicle: {}})
    except ValueError as exc:
        raise RepeatError(f"{vehicle}'s command {row['count']}: {exc}") from exc
    return action


def _placed(
    rows: list[dict[str, Any]], vehicle: str, tick: list[dict[str, Any]], order: LinkState
) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield how many of the tick's world commands precede each of its ground commands.

    A command follows the first of them that leaves the link order it was sent under, and
    never goes ahead of the command before it.
    """
    orders = [order]
    for event in tick:
        orders.append(_order_after(event, vehicle, orders[-1]))
    at = 0
    for row in rows:
        under = (row.get("mode"), row.get("delay_scale"), row.get("delay_fixed_s"))
        at = next((i for i in range(at, len(orders)) if orders[i] == under), at)
        yield at, row


def _operator_events(
    applied: list[dict[str, Any]], commands: dict[str, list[dict[str, Any]]], origin_s: float
) -> list[dict[str, Any]]:
    """Return what operators did as ``[[events]]`` entries, in time order.

    Within a tick, world commands keep their order and each ground command goes where the
    link order it was sent under holds.
    """

    def when(sim_time_s: float) -> float:
        return round(max(0.0, sim_time_s - origin_s), 9)

    # The scenario's own events come before the operators' on a tick, here as in the flight.
    world: dict[float, list[dict[str, Any]]] = {}
    for event in applied:
        if event.get("refused"):
            continue
        if event.get("source") in ("scenario", "instructor") and event["kind"] in WORLD_KINDS:
            world.setdefault(when(event["sim_time_s"]), []).append(event)
    ground: dict[float, dict[str, list[dict[str, Any]]]] = {}
    for vehicle, rows in commands.items():
        for row in rows:
            ground.setdefault(when(row["sent_s"]), {}).setdefault(vehicle, []).append(row)
    orders: dict[str, LinkState] = dict.fromkeys(commands, DEFAULT_ORDER)
    out: list[dict[str, Any]] = []
    for at in sorted({*world, *ground}):
        tick = world.get(at, [])
        slots: list[list[dict[str, Any]]] = [[] for _ in range(len(tick) + 1)]
        for vehicle, rows in ground.get(at, {}).items():
            for place, row in _placed(rows, vehicle, tick, orders[vehicle]):
                slots[place].append(_ground_action(vehicle, row))
        for vehicle in orders:
            for event in tick:
                orders[vehicle] = _order_after(event, vehicle, orders[vehicle])
        actions = slots[0]
        for event, after in zip(tick, slots[1:], strict=True):
            if event["source"] == "instructor":
                args = {k: v for k, v in event["args"].items() if v is not None}
                actions.append({"kind": event["kind"], **args})
            actions += after
        out += [{"at": at, "action": action} for action in actions]
    return out


def _with_events(text: str, added: list[dict[str, Any]]) -> str:
    """Return scenario ``text`` with ``added`` after its own events, none of which pause it.

    A pause or pace event becomes a note, which keeps the other events' places and ids.
    """
    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        raise RepeatError(f"its scenario does not parse: {exc}") from exc
    events = [dict(e) for e in tomllib.loads(text).get("events", [])]
    timed = [e for e in events if e["action"]["kind"] in TIME_KINDS]
    for event in timed:
        event["action"] = {"kind": "note", "text": f"{event['action']['kind']} left out"}
    if not added and not timed:
        return text
    wanted = events + added
    declared = list(doc.get("external_sections", []))
    if "events" not in declared:
        doc.pop("external_sections", None)
    doc.pop("events", None)
    section = tomlkit.aot()
    for event in wanted:
        table = tomlkit.table()
        for key, value in event.items():
            table.add(key, _inline(value) if isinstance(value, dict) else value)
        section.append(table)
    out = tomlkit.dumps(doc).rstrip("\n") + "\n\n" + tomlkit.dumps({"events": section})
    if "events" not in declared:
        out = tomlkit.dumps({"external_sections": [*declared, "events"]}) + out
    if tomllib.loads(out).get("events") != wanted:
        raise RepeatError("its scenario does not take the recorded events")
    return out


def _inline(value: dict[str, Any]) -> InlineTable:
    table = tomlkit.inline_table()
    for key, item in value.items():
        table.append(key, _inline(item) if isinstance(item, dict) else item)
    return table


def _notes(record: Path, applied: list[dict[str, Any]], vehicles: list[str]) -> list[str]:
    """Say what happened in the flight that a repeat may not reproduce."""
    out: list[str] = []
    resets = [e for e in applied if e["kind"] == "fault" and e["args"].get("fault") in RESETS]
    if resets:
        out.append(
            f"the flight had {len(resets)} flight computer reset(s); a restart takes wall time, "
            "so later ticks may differ"
        )
    for vehicle in vehicles:
        log = record / "link" / f"{vehicle}.log"
        if log.is_file() and "to the spacecraft: transaction" in log.read_text("utf-8", "replace"):
            out.append(f"files were uploaded to {vehicle}; uploads are not recorded or repeated")
    return out


def plan_repeat(record: Path) -> Repeat:
    """Return the scenario text and options that fly ``record`` again.

    Raises:
        RepeatError: The record never flew, or lacks its scenario or its command record.
    """
    stem = record.name.rsplit("-", 1)[0]
    scenario = record / f"{stem}.toml"
    if not scenario.is_file():
        raise RepeatError(f"it has no {scenario.name}")
    track = _track(record)
    origin = track.time(0)
    vehicles = list(track.header["spacecraft"])
    if (record / "link").is_dir() and not list((record / "link").glob("*.commands.jsonl")):
        raise RepeatError("it was flown before ground commands were recorded")
    applied = _rows(record / EVENTS_FILE)
    try:
        commands = {v: _drop_scripted(_commands(record, v), v, applied) for v in vehicles}
        added = _operator_events(applied, commands, origin)
        notes = _notes(record, applied, vehicles)
        text = _with_events(scenario.read_text("utf-8"), added)
    except (KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        raise RepeatError(f"its record does not read: {type(exc).__name__}: {exc}") from exc
    report = record / "report.json"
    options = json.loads(report.read_text("utf-8")).get("options") if report.is_file() else None
    return Repeat(
        stem=stem,
        text=text,
        duration_s=round(track.time(len(track.rows) - 1) - origin, 9),
        equipment=dict((options or {}).get("equipment") or {}),
        notes=notes,
    )


def _compare_tracks(first: TrackData, second: TrackData) -> dict[str, Any]:
    """Compare two tracks bit for bit over the steps both hold."""
    names = list(first.header["spacecraft"])
    if names != list(second.header["spacecraft"]) or first.width != second.width:
        raise RepeatError("the two records hold different spacecraft")
    steps = min(len(first.rows), len(second.rows))
    differs_s: float | None = None
    apart = dict.fromkeys(names, 0.0)
    for start in range(0, steps, CHUNK):
        a = np.asarray(first.rows[start : min(start + CHUNK, steps)])
        b = np.asarray(second.rows[start : min(start + CHUNK, steps)])
        same = (a == b) | (np.isnan(a) & np.isnan(b))
        if same.all():
            continue
        if differs_s is None:
            differs_s = float(a[np.argmin(same.all(axis=1)), 0])
        for k, name in enumerate(names):
            at = LEADING + PER_SPACECRAFT * k
            gap = np.linalg.norm(a[:, at : at + 3] - b[:, at : at + 3], axis=1)
            apart[name] = max(apart[name], float(gap.max()))
    return {
        "steps": steps,
        "recorded_steps": len(first.rows),
        "first_difference_s": differs_s,
        "largest_distance_m": apart,
    }


def _compare_commands(original: Path, repeat: Path, vehicles: list[str]) -> dict[str, Any]:
    """Compare which commands were sent and the ticks they landed on."""
    sent = 0
    differs: list[str] = []
    for vehicle in vehicles:
        lists = [
            [(r["frame"], r["outcome"], r["landed_s"]) for r in _commands(where, vehicle)]
            for where in (original, repeat)
        ]
        sent += len(lists[0])
        if lists[0] != lists[1]:
            differs.append(vehicle)
    return {"sent": sent, "differs": differs}


def _firmware(record: Path) -> dict[str, Any]:
    path = record / "firmware.json"
    return json.loads(path.read_text("utf-8")) if path.is_file() else {}


def simulator() -> dict[str, str]:
    """The versions of the packages that decide a flight's truth."""
    return {name: metadata.version(name) for name in ("bsk", "bskforge")}


def _simulator_changes(original: Path) -> list[str]:
    """Name each package whose version differs from the one ``original`` flew with."""
    path = original / "report.json"
    report = json.loads(path.read_text("utf-8")) if path.is_file() else {}
    flown, now = report.get("simulator") or {}, simulator()
    return [f"{n} {flown[n]} -> {now[n]}" for n in now if n in flown and flown[n] != now[n]]


def compare(original: Path, repeat: Path) -> dict[str, Any]:
    """Return how ``repeat``'s truth and ground commands compare with ``original``'s.

    ``matches`` is true when every step and every command are the same, and None with an
    ``error`` when the records cannot be compared. ``summary`` says it in words.
    """
    result: dict[str, Any] = {"of": original.name}
    try:
        first, second = _track(original), _track(repeat)
        vehicles = list(first.header["spacecraft"])
        result.update(_compare_tracks(first, second))
        result["commands"] = _compare_commands(original, repeat, vehicles)
        ours, theirs = _firmware(original), _firmware(repeat)
        result["firmware_differs"] = [v for v in vehicles if ours.get(v) != theirs.get(v)]
        result["simulator_changes"] = _simulator_changes(original)
        result["matches"] = (
            result["first_difference_s"] is None
            and len(first.rows) == len(second.rows)
            and not result["commands"]["differs"]
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result.update(matches=None, error=str(exc))
    result["summary"] = _summary(result)
    return result


def _summary(result: dict[str, Any]) -> str:
    """Say in words how a repeat compares with its original."""
    of = result["of"]
    if result["matches"] is None:
        return f"not compared with {of}: {result['error']}"
    commands = result["commands"]
    if result["matches"]:
        return (
            f"matches {of}: {result['steps']} steps bit for bit, "
            f"{commands['sent']} ground commands on their ticks"
        )
    parts: list[str] = []
    if result["first_difference_s"] is not None:
        apart = ", ".join(f"{v} {d:.6g} m" for v, d in result["largest_distance_m"].items())
        parts.append(f"truth first differs at {result['first_difference_s']:.3f} s ({apart})")
    if result["steps"] < result["recorded_steps"]:
        parts.append(f"it flew {result['steps']} of {result['recorded_steps']} steps")
    if commands["differs"]:
        parts.append(f"ground commands differ on {', '.join(commands['differs'])}")
    if result["firmware_differs"]:
        parts.append(f"firmware differs on {', '.join(result['firmware_differs'])}")
    if result["simulator_changes"]:
        parts.append(f"the simulator changed: {', '.join(result['simulator_changes'])}")
    return f"differs from {of}: " + "; ".join(parts or ["it flew more steps"])
