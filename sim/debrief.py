"""The debrief timeline of a flight record: one list of what happened, in sim time order.

Built only from the record, like the grade: ``events.jsonl`` (scenario and instructor
commands, faults, link modes, pause and pace, notes), each spacecraft's onboard event log
(FCS modes, safe entries, LC actionpoints, RTS, slews, tables, command rejects), its link log
(link open and closed, downlink rate changes and drops, files delivered), HS actions on a
stopped app, flight computer reboots and what the critical data store kept, EPS load sheds and
the undervoltage cutoff, heater switching, payload collections and products, the telemetry
the recorder kept out of contact and the ground played back, the grade, and limit crossings
derived from ``samples.jsonl`` against ``registry/limits.toml``. Times are simulated seconds
from the start of the run; add ``time_origin_s`` for the track's clock.

    uv run python -m sim.debrief state/control/flights/<flight>
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codegen.emit_limits import load_registry, resolve, scenario_scales
from sim.fault_protection import AP_EVENT_BASE
from sim.grading import _onboard_time, grade_flight, load_evidence, scenario_of
from sim.module_telemetry import Item, TelemetryError, TelemetrySet, sampled_value, vehicle_sets
from sim.objectives import load
from sim.pdu import PduError, vehicle_pdu
from sim.playback import recorded, summary
from sim.truth_checks import _angle_gap_rad, _mrp_to_quat

#: Most points per plotted series; longer series are thinned evenly.
SERIES_MAX = 2000
SEVERITIES = ("info", "warning", "critical")
#: The limit rows the samples can be checked against: sample field (``a.b`` reads a nested
#: field), packet, item, label, unit.
LIMITED = (
    ("wheel_rads", "BSK_LINK_ONBOARD_STATE_TLM", "WHEEL_SPEEDS_0", "fastest wheel", "rad/s"),
    ("battery", "BSK_LINK_POWER_STATE_TLM", "BATTERY_LEVEL_FRAC", "battery", "fraction"),
    ("fuel_kg", "BSK_LINK_FUEL_STATE_TLM", "FUEL_REMAINING_KG", "fuel remaining", "kg"),
    ("payload.storage_fill_percent", "PAYLOAD_HK_TLM", "STORAGE_FILL_PERCENT", "storage", "%"),
    ("downlink.utilisation", "LINK_STATE_TLM", "DOWNLINK_UTILISATION", "downlink use", "of rate"),
    ("downlink.rate_dropped", "LINK_STATE_TLM", "RATE_DROPPED", "rate-cap drops", "frames"),
)
FCS_MODES = {0: "DISABLED", 1: "ENABLED", 2: "SAFE", 3: "DETUMBLE"}
#: Prefix of a limited ``[[telemetry.<vehicle>]]`` item in a vehicle's limits.
MODULE_PREFIX = "module:"

_EVS = re.compile(r"EVS Port\d+ \S+ \d+/\d+/(\w+) (\d+): (.*)$")
_LINK_TIME = re.compile(r"at sim ([0-9.]+) s|\(sim ([0-9.]+) s")
#: The PSP's boot line: the reset type the core starts with.
_BOOT = re.compile(r"CFE_PSP: Starting the cFE with a (PROCESSOR|POWER ON) reset")


@dataclass(frozen=True)
class Rule:
    """How one onboard event reads on the timeline."""

    category: str
    severity: str
    title: Callable[[str], str]


def _fixed(text: str) -> Callable[[str], str]:
    return lambda _message: text


def _message(prefix: str = "") -> Callable[[str], str]:
    return lambda message: f"{prefix}{message}"


#: Onboard events by (app, event id).
ONBOARD: dict[tuple[str, int], Rule] = {
    ("FCS", 3): Rule("mode", "info", _fixed("FCS control loop ENABLED")),
    ("FCS", 4): Rule("mode", "info", _fixed("FCS control loop DISABLED")),
    ("FCS", 6): Rule("reject", "warning", _message("FCS command refused: ")),
    ("FCS", 12): Rule("safe", "critical", _message("FCS wheel trip: ")),
    ("FCS", 13): Rule("reject", "warning", _message("FCS ENABLE refused: ")),
    ("FCS", 19): Rule("reject", "warning", _message("FCS burn refused: ")),
    ("FCS", 23): Rule("safe", "critical", _message("FCS sensor watchdog: ")),
    ("FCS", 29): Rule("reject", "warning", _message("FCS staged ENABLE refused: ")),
    ("FCS", 31): Rule("mode", "info", _message()),
    ("FCS", 35): Rule("table", "warning", _message("table refused: ")),
    ("FCS", 36): Rule("table", "info", _message()),
    ("FCS", 39): Rule("reject", "warning", _message()),
    ("FCS", 40): Rule("mode", "info", _message()),
    ("FCS", 41): Rule("mode", "warning", _message("pointing refused by the simulation: ")),
    ("FCS", 42): Rule("slew", "info", _message()),
    ("FCS", 43): Rule("slew", "warning", _message("slew not converging: ")),
    ("FCS", 44): Rule("safe", "critical", _message()),
    ("FCS", 45): Rule("safe", "warning", _message()),
    ("FCS", 46): Rule("mode", "info", _message()),
    ("FCS", 18): Rule("mode", "info", _message()),
    ("FCS", 21): Rule("mode", "info", _message()),
    ("FCS", 22): Rule("mode", "info", _message()),
    ("FCS", 49): Rule("mode", "warning", _message()),
    ("FCS", 50): Rule("reject", "warning", _message("FCS ")),
    ("FCS", 51): Rule("mode", "info", _message()),
    ("FCS", 52): Rule("momentum", "info", _message()),
    ("FCS", 53): Rule("momentum", "info", _message()),
    ("FCS", 54): Rule("reject", "warning", _message("FCS ")),
    ("FCS", 55): Rule("momentum", "info", _message()),
    ("FCS", 56): Rule("momentum", "critical", _message("FCS ")),
    ("LC", 28): Rule("protection", "info", _message("LC ")),
    ("LC", 33): Rule("protection", "info", _message("LC ")),
    ("LC", 58): Rule("protection", "warning", _message("LC ")),
    ("LC", 61): Rule("protection", "info", _message("LC ")),
    ("SC", 73): Rule("protection", "info", _message()),
    ("SC", 76): Rule("protection", "warning", _message()),
    ("SC", 86): Rule("protection", "info", _message()),
    ("GS_TCP", 6): Rule("reject", "warning", _message("uplink frame not delivered: ")),
    ("GS_TCP", 18): Rule("reject", "warning", _message()),
    ("GS_TCP", 19): Rule("reject", "warning", _message("ground command rejected: ")),
    ("GS_TCP", 20): Rule("command", "info", _message()),
    ("CFE_TBL", 37): Rule("table", "info", _message()),
    ("EPS", 9): Rule("power", "info", _message("EPS ")),
    ("EPS", 10): Rule("reject", "warning", _message("EPS ")),
    ("EPS", 11): Rule("power", "warning", _message()),
    ("EPS", 12): Rule("power", "info", _message("EPS ")),
    ("EPS", 13): Rule("power", "critical", _message()),
    ("EPS", 14): Rule("power", "info", _message("EPS ")),
    ("EPS", 16): Rule("power", "warning", _message("EPS ")),
    ("EPS", 17): Rule("power", "info", _message("EPS ")),
    ("EPS", 7): Rule("table", "warning", _message("table refused: ")),
    ("EPS", 8): Rule("table", "info", _message("EPS ")),
    ("THERMAL", 9): Rule("thermal", "info", _message("THERMAL ")),
    ("THERMAL", 10): Rule("thermal", "info", _message("THERMAL ")),
    ("THERMAL", 7): Rule("table", "warning", _message("table refused: ")),
    ("PAYLOAD", 8): Rule("table", "info", _message("PAYLOAD ")),
    ("PAYLOAD", 9): Rule("payload", "info", _message()),
    ("PAYLOAD", 10): Rule("payload", "warning", _message()),
    ("PAYLOAD", 11): Rule("payload", "info", _message()),
    ("PAYLOAD", 12): Rule("payload", "info", _message()),
    ("PAYLOAD", 13): Rule("payload", "warning", _message()),
    ("PAYLOAD", 14): Rule("payload", "info", _message()),
    ("PAYLOAD", 15): Rule("payload", "critical", _message()),
    ("GS_TCP", 25): Rule("table", "info", _message("GS_TCP ")),
    ("FCS", 57): Rule("reset", "info", _message("FCS ")),
    ("FCS", 58): Rule("reset", "warning", _message("FCS ")),
    ("HS", 37): Rule("health", "critical", _message("HS: ")),
    ("HS", 38): Rule("health", "warning", _message("HS: ")),
    ("HS", 39): Rule("health", "critical", _message("HS: ")),
    ("HS", 40): Rule("health", "critical", _message("HS: ")),
    ("HS", 41): Rule("health", "warning", _message("HS: ")),
    ("HS", 42): Rule("health", "critical", _message("HS: ")),
    ("HS", 43): Rule("health", "warning", _message("HS: ")),
}


def _onboard_rule(app: str, eid: int, message: str) -> Rule | None:
    if app == "LC" and eid >= AP_EVENT_BASE:
        return Rule("protection", "critical", _message("LC actionpoint fired: "))
    if app == "BSK_LINK" and message.startswith("instructor fault:"):
        return Rule("fault", "critical", _message())
    if app == "BSK_LINK" and "EQUIPMENT " in message:
        matched = "EQUIPMENT MATCHED" in message
        return Rule("equipment", "info" if matched else "critical", _message())
    return ONBOARD.get((app, eid))


def onboard_entries(vehicle: str, lines: list[str], origin_s: float) -> list[dict[str, Any]]:
    """Return the timeline entries an onboard event log holds.

    Events stamped before the mission clock follows the world (during a boot) take the
    last sim time seen, since their stamps are host time. Every boot after the first is a
    reset entry naming the reset type; it and its boot's events take the first sim time of
    that boot, since the world holds while the core is down.
    """
    out: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    booting = True
    boots = 0
    last = 0.0
    for line in lines:
        boot = _BOOT.search(line)
        if boot is not None:
            booting = True
            boots += 1
            if boots > 1:
                kind = boot.group(1).lower()
                title = f"flight software rebooted: {kind} reset"
                held.append(
                    _entry(last, vehicle, "reset", "critical", title, "onboard", line.strip())
                )
            continue
        match = _EVS.search(line)
        if match is None:
            continue
        app, eid, message = match.group(1), int(match.group(2)), match.group(3).strip()
        if app == "CFE_ES" and eid == 1:
            booting = True
        if app == "BSK_LINK" and message.startswith("mission clock slaved"):
            booting = False
            continue
        t = None if booting else _onboard_time(line, origin_s)
        if t is not None:
            last = max(last, t)
            for entry in held:
                entry["t"] = round(last, 6)
            out.extend(held)
            held = []
        rule = _onboard_rule(app, eid, message)
        if rule is None:
            continue
        entry = _entry(
            last if t is None else t,
            vehicle,
            rule.category,
            rule.severity,
            rule.title(message),
            source="onboard",
            detail=f"{app} {eid}: {message}",
        )
        (held if t is None and held else out).append(entry)
    return out + held


def link_entries(vehicle: str, lines: list[str], origin_s: float) -> list[dict[str, Any]]:
    """Return the timeline entries a link log holds.

    Each direction opening and closing, files delivered, rate changes and drops, delay
    overrides, and each command's send and arrival.
    """
    out: list[dict[str, Any]] = []
    for line in lines:
        text = line.split("] ", 1)[-1]
        match = _LINK_TIME.search(text)
        if match is None:
            continue
        t = float(match.group(1) or match.group(2)) - origin_s
        if " CLOSED at sim " in text:
            direction = text.split(" ", 1)[0]
            out.append(
                _entry(t, vehicle, "link", "warning", f"{direction} lost", "link", detail=text)
            )
        elif " OPEN at sim " in text:
            direction = text.split(" ", 1)[0]
            out.append(
                _entry(t, vehicle, "link", "info", f"{direction} acquired", "link", detail=text)
            )
        elif text.startswith("CFDP file delivered"):
            out.append(_entry(t, vehicle, "link", "info", "file delivered", "link", detail=text))
        elif text.startswith("downlink rate "):
            title = text.split(" at sim ", 1)[0]
            out.append(_entry(t, vehicle, "link", "info", title, "link", detail=text))
        elif text.startswith("transmitter buffer full"):
            title = "rate cap: telemetry dropped"
            out.append(_entry(t, vehicle, "link", "warning", title, "link", detail=text))
        elif text.startswith("uplink command ") and (" sent at " in text or " arrived at " in text):
            words = text.split()
            title = f"command {words[2]} {words[3]}"
            out.append(_entry(t, vehicle, "link", "info", title, "link", detail=text))
        elif text.startswith("delay "):
            title = text.split(" at sim ", 1)[0]
            out.append(_entry(t, vehicle, "link", "info", title, "link", detail=text))
    return out


def playback_entries(
    vehicle: str, rows: list[dict[str, Any]], origin_s: float
) -> list[dict[str, Any]]:
    """One entry per played-back recorder file, at the onboard time of its first packet."""
    out: list[dict[str, Any]] = []
    for name in summary(rows)["files"]:
        kept = [r for r in rows if r["file"] == name]
        first, last = kept[0]["t"] - origin_s, kept[-1]["t"] - origin_s
        packets = summary(kept)["packets"]
        detail = f"{name}: " + ", ".join(f"{n} x{c}" for n, c in packets.items())
        title = f"recorded {len(kept)} packets over {first:.0f}..{last:.0f} s, played back"
        out.append(_entry(first, vehicle, "playback", "info", title, "playback", detail=detail))
    return out


def _entry(
    t: float,
    vehicle: str | None,
    category: str,
    severity: str,
    title: str,
    source: str,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "t": round(t, 6),
        "vehicle": vehicle,
        "category": category,
        "severity": severity,
        "title": title,
        "detail": detail,
        "source": source,
    }


def _args_text(args: Mapping[str, Any]) -> str:
    return " ".join(f"{k}={json.dumps(v, separators=(',', ':'))}" for k, v in args.items())


def applied_entries(
    events: list[dict[str, Any]], origin_s: float, event_ids: list[str | None]
) -> list[dict[str, Any]]:
    """Return the timeline entries for what the scenario and the instructor applied."""
    out: list[dict[str, Any]] = []
    for record in events:
        kind = str(record.get("kind"))
        args = dict(record.get("args") or {})
        source = str(record.get("source") or "instructor")
        index = record.get("event")
        named = event_ids[index] if isinstance(index, int) and index < len(event_ids) else None
        who = f"{source} event {named!r}" if named else source
        vehicle = args.pop("vehicle", None)
        t = float(record.get("sim_time_s", 0.0)) - origin_s
        if kind == "fault" and source == "watchdog":
            entry = _entry(t, vehicle, "reset", "critical", "watchdog expired", "events")
        elif kind == "fault":
            title = f"fault: {args.get('component')} {args.get('fault')}"
            entry = _entry(t, vehicle, "fault", "critical", title, "events")
        elif kind == "clear":
            title = f"fault cleared: {args.get('component')}"
            entry = _entry(t, vehicle, "fault", "info", title, "events")
        elif kind == "link":
            mode = args.get("mode")
            severity = "info" if mode in ("enforce", "force-link") else "warning"
            entry = _entry(t, vehicle, "link", severity, f"link mode {mode}", "events")
        elif kind == "resync":
            entry = _entry(t, vehicle, "command", "info", "command count resync", "events")
        elif kind == "uplink":
            title = f"uplink {args.get('packet')}"
            inner = args.get("args")
            if isinstance(inner, Mapping) and inner:
                title += " " + " ".join(f"{k}={v}" for k, v in inner.items())
            entry = _entry(t, vehicle, "command", "info", title, "events")
        elif kind == "frame":
            title = f"uplink packet {str(args.get('data', ''))[:4]}"
            entry = _entry(t, vehicle, "command", "info", title, "events")
        elif kind == "pointing":
            entry = _entry(t, vehicle, "command", "info", f"pointing {args.get('mode')}", "events")
        elif kind in ("pause", "resume"):
            entry = _entry(t, None, "time", "info", f"run {kind}d", "events")
        elif kind == "pace":
            pace = args.get("pace")
            title = "pace unpaced" if pace is None else f"pace {pace:g}x"
            entry = _entry(t, None, "time", "info", title, "events")
        elif kind == "note":
            entry = _entry(t, vehicle, "note", "info", str(args.get("text", "")), "events")
        elif kind == "burn":
            refused = record.get("refused")
            title = f"plan {args.get('plan')} burn {args.get('maneuver', '')}".rstrip()
            if refused:
                entry = _entry(t, vehicle, "command", "warning", f"{title} refused", "events")
            else:
                entry = _entry(t, vehicle, "command", "info", title, "events")
        elif kind == "correct":
            result = record.get("result") or {}
            title = f"plan {args.get('plan')} {args.get('role')} to goal {args.get('goal')}"
            if record.get("refused"):
                title, severity = f"{title} refused", "warning"
            elif result.get("skipped"):
                title, severity = f"{title} not needed", "info"
            else:
                title, severity = f"{title}, {float(result.get('size_mps', 0.0)):.3f} m/s", "info"
            entry = _entry(t, vehicle, "command", severity, title, "events")
        elif kind == "decision":
            call = str(args.get("call"))
            title = f"{call} at goal {args.get('goal')} of plan {args.get('plan')}"
            severity = "info" if call == "go" else "warning"
            entry = _entry(t, vehicle, "command", severity, title, "events")
        elif kind == "abort":
            result = record.get("result") or {}
            retreat = result.get("retreat") or {}
            size = retreat.get("size_mps")
            title = "abort: " + (
                str(result.get("problem"))
                if size is None
                else f"retreat {size:g} m/s"
                if size
                else "burns stopped, the drift is clear"
            )
            entry = _entry(t, vehicle, "command", "critical", title, "events")
        elif kind == "later":
            action = args.get("action") or {}
            at = (record.get("result") or {}).get("at", args.get("at"))
            title = f"{action.get('kind')} set for {at:g} s"
            entry = _entry(t, action.get("vehicle"), "command", "info", title, "events")
        elif kind == "cancel":
            title = f"cancelled {args.get('id')}"
            entry = _entry(t, None, "command", "info", title, "events")
        else:
            entry = _entry(t, vehicle, "command", "info", kind, "events")
        if record.get("refused") and source != "plan":
            entry.update(title=f"{entry['title']} refused", severity="warning")
        entry["detail"] = f"{who}: {kind} {_args_text(args)}".rstrip()
        entry["by"] = source
        out.append(entry)
    return out


def grade_entries(result: dict[str, Any], end_s: float | None) -> list[dict[str, Any]]:
    """Return one entry per objective, at the time it was decided."""
    out: list[dict[str, Any]] = []
    for r in result.get("objectives", []):
        status = r["status"]
        severity = {"met": "info", "missed": "critical"}.get(status, "warning")
        when = r.get("decided_s")
        t = when if when is not None else (end_s or 0.0)
        flag = " (required)" if r.get("required") else ""
        detail = f"{r['description']}; target {r['target']}"
        if r.get("measured") is not None:
            detail += f", measured {r['measured']:.4g} {r.get('unit', '')}".rstrip()
        entry = _entry(t, r["vehicle"], "grade", severity, f"{r['id']} {status}{flag}", "grade")
        entry["detail"] = detail
        entry["objective"] = r["id"]
        out.append(entry)
    return out


def _zone(value: float, bounds: tuple[float, float, float, float]) -> str:
    red_low, yellow_low, yellow_high, red_high = bounds
    if value <= red_low or value >= red_high:
        return "red"
    if value <= yellow_low or value >= yellow_high:
        return "yellow"
    return "green"


def vehicle_limits(scenario: Mapping[str, Any], vehicle: str) -> dict[str, dict[str, Any]]:
    """Return the registry bounds of the sampled quantities for one spacecraft."""
    craft = next(
        (s for s in scenario.get("spacecraft", []) if s.get("name") == vehicle),
        {},
    )
    try:
        pdu = vehicle_pdu(scenario, vehicle)
    except PduError:
        pdu = None
    _colors, rules = load_registry()
    resolved = {(lim.packet, lim.item): lim for lim in resolve(rules, scenario_scales(craft, pdu))}
    out: dict[str, dict[str, Any]] = {}
    for field, packet, item, label, unit in LIMITED:
        limit = resolved.get((packet, item))
        if limit is not None:
            out[field] = {
                "bounds": list(limit.bounds),
                "label": label,
                "unit": unit,
                "source": limit.source,
            }
    for tset in _sets(scenario, vehicle):
        for field, bounds in tset.limits.items():
            out[f"{MODULE_PREFIX}{tset.name}.{field}"] = {
                "bounds": list(bounds),
                "label": f"{tset.name} {field}",
                "unit": tset.units.get(field, ""),
                "source": f"[[telemetry.{vehicle}]] {tset.name}",
            }
    return out


def _sets(scenario: Mapping[str, Any], vehicle: str) -> list[TelemetrySet]:
    """A vehicle's telemetry sets, or none when the section does not parse."""
    try:
        return vehicle_sets(scenario, vehicle)
    except TelemetryError:
        return []


def _limited(row: dict[str, Any], field: str) -> list[float | None]:
    """The sampled values a limit applies to: one, or each element of a module array field."""
    if not field.startswith(MODULE_PREFIX):
        return [_field(row, field)]
    item = field[len(MODULE_PREFIX) :]
    tset, name = item.split(".", 1)
    value = ((row.get("modules") or {}).get(tset) or {}).get(name)
    if isinstance(value, list):
        return [sampled_value(row, f"{item}[{i}]") for i in range(len(value))]
    return [sampled_value(row, item)]


def limit_entries(
    vehicle: str,
    times: list[float],
    rows: list[dict[str, Any]],
    limits: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return an entry each time a sampled quantity changes limit zone."""
    out: list[dict[str, Any]] = []
    for field, limit in limits.items():
        bounds = tuple(limit["bounds"])
        zone = "green"
        for t, row in zip(times, rows, strict=True):
            values = [float(v) for v in _limited(row, field) if v is not None]
            if not values:
                continue
            value = max(values, key=lambda v: abs(v - (bounds[1] + bounds[2]) / 2))
            now = _zone(value, bounds)
            if now == zone:
                continue
            severity = {"red": "critical", "yellow": "warning", "green": "info"}[now]
            title = (
                f"{limit['label']} back within limits"
                if now == "green"
                else f"{limit['label']} {now} limit"
            )
            detail = f"{limit['label']} {value:.4g} {limit['unit']}, bounds {list(bounds)}"
            out.append(_entry(t, vehicle, "limit", severity, title, "samples", detail=detail))
            zone = now
    return out


def _field(row: dict[str, Any], field: str) -> Any:  # noqa: ANN401 - a sampled value
    """A sample's field; ``a.b`` reads ``b`` of the table ``a``."""
    value: Any = row
    for part in field.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _thin(n: int) -> list[int]:
    if n <= SERIES_MAX:
        return list(range(n))
    step = n / SERIES_MAX
    picked = sorted({min(n - 1, int(i * step)) for i in range(SERIES_MAX)} | {n - 1})
    return picked


def _rate_dps(row: dict[str, Any]) -> float | None:
    omega = row.get("omega")
    return math.degrees(math.sqrt(sum(w * w for w in omega))) if omega else None


def _attitude_deg(row: dict[str, Any]) -> float | None:
    """The pointing error to the active mode's reference, or else the angle from identity."""
    if row.get("pointing_error_deg") is not None:
        return float(row["pointing_error_deg"])
    sigma = row.get("sigma")
    if not sigma:
        return None
    return math.degrees(_angle_gap_rad(_mrp_to_quat(tuple(sigma)), _mrp_to_quat((0.0, 0.0, 0.0))))


def unload_spans(times: list[float], rows: list[dict[str, Any]]) -> list[list[float]]:
    """Return ``[start, end]`` of every run of samples with the wheels unloading, unthinned."""
    spans: list[list[float]] = []
    start: float | None = None
    for t, row in zip(times, rows, strict=True):
        active = bool(_field(row, "momentum.unloading"))
        if active and start is None:
            start = t
        elif not active and start is not None:
            spans.append([round(start, 6), round(t, 6)])
            start = None
    if start is not None:
        spans.append([round(start, 6), round(times[-1], 6)])
    return spans


def vehicle_series(
    times: list[float], rows: list[dict[str, Any]], sets: list[TelemetrySet] | None = None
) -> dict[str, Any]:
    """Return the plotted quantities of one spacecraft, thinned to ``SERIES_MAX`` points.

    ``unload_spans`` is taken from every sample, so a short unload is never thinned away.
    """
    keep = _thin(len(times))
    picked = [rows[i] for i in keep]
    has_pointing = any(r.get("pointing_error_deg") is not None for r in rows)
    wheels = [r.get("wheels_rads") for r in picked]
    return {
        "t": [round(times[i], 6) for i in keep],
        "attitude_error_deg": [_attitude_deg(r) for r in picked],
        "attitude_reference": "pointing mode" if has_pointing else "inertial identity",
        "rate_dps": [_rate_dps(r) for r in picked],
        "wheel_rads": [r.get("wheel_rads") for r in picked],
        "wheels_rads": wheels if any(w is not None for w in wheels) else None,
        "battery_percent": [
            None if r.get("battery") is None else 100.0 * r["battery"] for r in picked
        ],
        "fcs_mode": [r.get("fcs_mode") for r in picked],
        "pointing_mode": [r.get("pointing_mode") for r in picked],
        "storage_fill_percent": [_field(r, "payload.storage_fill_percent") for r in picked],
        "downlink_utilisation": [_field(r, "downlink.utilisation") for r in picked],
        "downlink_rate_bps": [_field(r, "downlink.rate_bps") for r in picked],
        "momentum_nms": [_field(r, "momentum.wheels_nms") for r in picked],
        "unload_spans": unload_spans(times, rows),
        "modules": module_series(picked, sets) if sets else None,
    }


def module_series(rows: list[dict[str, Any]], sets: list[TelemetrySet]) -> dict[str, Any]:
    """Each telemetry set's items as series, with their units."""
    out: dict[str, Any] = {}
    for tset in sets:
        fields = next((f for r in rows if (f := (r.get("modules") or {}).get(tset.name))), {})
        items = [
            Item(field, i)
            for field, value in fields.items()
            for i in (range(len(value)) if isinstance(value, list) else [None])
        ]
        out[tset.name] = {
            "module": f"{tset.module}.{tset.message}",
            "items": {
                item.name: [sampled_value(r, f"{tset.name}.{item.name}") for r in rows]
                for item in items
            },
            "units": {item.name: tset.units.get(item.field, "") for item in items},
        }
    return out


def _stored_grade(flight_dir: Path) -> dict[str, Any] | None:
    path = flight_dir / "report.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text("utf-8")).get("grade")
    except ValueError:
        return None


def flight_timeline(flight_dir: Path) -> dict[str, Any]:
    """Return the debrief timeline of a flight record, with the plotted series and limits."""
    try:
        scenario_path = scenario_of(flight_dir)
        scenario = tomllib.loads(scenario_path.read_text("utf-8"))
        _objectives, events, vehicles = load(scenario_path)
    except (OSError, ValueError) as exc:
        return {"error": str(exc), "entries": [], "vehicles": [], "series": {}, "limits": {}}
    event_ids = [e.id for e in events]
    evidence = load_evidence(flight_dir, vehicles, event_ids)
    origin = evidence.time_origin_s
    entries = applied_entries(evidence.events, origin, event_ids)
    for name in vehicles:
        entries += onboard_entries(name, evidence.onboard.get(name, []), origin)
        entries += link_entries(name, evidence.link.get(name, []), origin)
    played = recorded(flight_dir)
    for name, rows in played.items():
        entries += playback_entries(name, rows, origin)
    grade = _stored_grade(flight_dir) or grade_flight(flight_dir)
    entries += grade_entries(grade, evidence.end_s)
    limits: dict[str, Any] = {}
    series: dict[str, Any] = {}
    for name in vehicles:
        rows = evidence.samples.get(name)
        if not rows:
            continue
        limits[name] = vehicle_limits(scenario, name)
        entries += limit_entries(name, evidence.times, rows, limits[name])
        series[name] = vehicle_series(evidence.times, rows, _sets(scenario, name))
    sources = ["events", "onboard", "link", "playback", "grade", "samples"]
    entries.sort(key=lambda e: (e["t"], sources.index(e["source"])))
    for i, entry in enumerate(entries):
        entry["id"] = i
    return {
        "flight": flight_dir.name,
        "scenario": scenario_path.stem,
        "vehicles": vehicles,
        "time_origin_s": origin,
        "span": [0.0, evidence.end_s] if evidence.end_s is not None else None,
        "entries": entries,
        "grade": {k: grade.get(k) for k in ("met", "total", "score", "passed", "error")},
        "series": series,
        "limits": limits,
        "recorded": {name: summary(rows) for name, rows in played.items()},
    }


def format_timeline(timeline: dict[str, Any]) -> list[str]:
    """Return a timeline as text lines for a terminal."""
    if timeline.get("error"):
        return [f"no timeline: {timeline['error']}"]
    out = []
    for e in timeline["entries"]:
        who = e["vehicle"] or "-"
        out.append(
            f"{e['t']:9.1f} s  {e['severity']:<8} {e['category']:<10} {who:<10} {e['title']}"
        )
    return out


def main(argv: list[str] | None = None) -> int:
    """Print a flight record's debrief timeline."""
    ap = argparse.ArgumentParser(prog="debrief", description=__doc__.splitlines()[0])
    ap.add_argument("flight", type=Path, help="a flight record directory")
    ap.add_argument("--json", action="store_true", help="print the timeline as JSON")
    args = ap.parse_args(argv)
    timeline = flight_timeline(args.flight)
    if args.json:
        print(json.dumps(timeline, indent=2))
    else:
        print("\n".join(format_timeline(timeline)))
    return 1 if timeline.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
