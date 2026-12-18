"""The live smoke flight: fly chief, pair_ops and a graded lesson unpaced, and check each record.

Each flight must end with run status ok, and every spacecraft's onboard log must report
EQUIPMENT MATCHED; the lesson must also pass its grade. chief flies with a scheduled FCS
ENABLE uplink, since its controller stays off until the ground enables it. Needs the services:

    uv run python -m control.smoke [--only chief,pair_ops,lesson]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from control.cli import TERMINAL, Client, CliError, scenario_file

#: Uplinked at this sim time to enable chief's FCS.
ENABLE_AT_S = 2.0


@dataclass(frozen=True)
class Flight:
    """One smoke flight: the scenario, how long to fly it, and whether it is graded."""

    key: str
    scenario: str
    duration: float | None
    graded: bool = False
    enable: str | None = None


FLIGHTS = (
    Flight("chief", "chief", 60.0, enable="chief"),
    Flight("pair_ops", "pair_ops", 60.0),
    Flight("lesson", "lesson_wheel_failure_pyramid", None, graded=True),
)


def with_enable(text: str, vehicle: str, at_s: float = ENABLE_AT_S) -> str:
    """Return scenario text with an ``[[events]]`` uplink of FCS ENABLE to ``vehicle``."""
    if "external_sections" in text:
        raise ValueError("the scenario already declares external_sections")
    return (
        'external_sections = ["events"]\n'
        + text.rstrip()
        + f'\n\n[[events]]\nid = "smoke-fcs-enable"\nat = {at_s}\n\n'
        + f'[events.action]\nkind = "uplink"\nvehicle = "{vehicle}"\n'
        + 'packet = "FCS_CMD"\nfc = 1\n'
    )


def problems(flight: Flight, record: dict[str, Any], timeline: dict[str, Any] | None) -> list[str]:
    """Return what the finished run and its debrief timeline fail to show; empty when clean."""
    out: list[str] = []
    if record.get("status") != "succeeded":
        out.append(f"run {record.get('status')}: {record.get('error') or 'no error given'}")
    summary = record.get("flight") or {}
    if summary.get("run_status") != "ok":
        out.append(f"run status {summary.get('run_status')!r}, not 'ok'")
    if timeline is None:
        return [*out, "no flight record to read"]
    if timeline.get("error"):
        out.append(f"the record does not read: {timeline['error']}")
    entries = timeline.get("entries", [])
    for vehicle in timeline.get("vehicles", []):
        seen = [
            e["title"] for e in entries if e["category"] == "equipment" and e["vehicle"] == vehicle
        ]
        if not any(t.startswith("EQUIPMENT MATCHED") for t in seen):
            out.append(f"{vehicle}: no EQUIPMENT MATCHED onboard ({seen or 'no equipment event'})")
    if flight.graded:
        grade = timeline.get("grade") or {}
        if grade.get("passed") is not True:
            out.append(f"grade {grade} did not pass")
    return out


def fly(client: Client, flight: Flight) -> dict[str, Any]:
    """Fly one smoke flight unpaced to its end; return the finished run record."""
    path = scenario_file(flight.scenario)
    text = path.read_text(encoding="utf-8")
    stem = path.stem
    if flight.enable is not None:
        text = with_enable(text, flight.enable)
        stem = f"{stem}_smoke"
    body = {
        "scenario_id": f"smoke/{flight.key}",
        "stem": stem,
        "text": text,
        "duration": flight.duration,
        "pace": None,
    }
    run = client.call("POST", "/api/runs", body)
    for kind, data in client.events(run["id"]):
        if kind == "status":
            print(f"  * {data.get('status')}", flush=True)
    record = client.call("GET", f"/api/runs/{run['id']}")
    while record["status"] not in TERMINAL:
        time.sleep(0.5)
        record = client.call("GET", f"/api/runs/{run['id']}")
    return record


def main(argv: list[str] | None = None) -> int:
    """Fly the smoke flights in order; exit 1 at the first that shows a problem."""
    ap = argparse.ArgumentParser(prog="control.smoke", description=__doc__.splitlines()[0])
    ap.add_argument("--only", help="comma-separated flights: chief, pair_ops, lesson")
    ap.add_argument("--url", default=os.environ.get("ORRERY_CONTROL_URL", "http://127.0.0.1:8400"))
    args = ap.parse_args(argv)
    wanted = set(args.only.split(",")) if args.only else {f.key for f in FLIGHTS}
    client = Client(args.url)
    if client.call("GET", "/api/system").get("active_runs"):
        print("control.smoke: a run is active; stop it first (python -m control down)")
        return 1
    failed = 0
    for flight in (f for f in FLIGHTS if f.key in wanted):
        print(f"--- {flight.key}: {flight.scenario}, unpaced", flush=True)
        try:
            record = fly(client, flight)
            name = Path(record["flight_dir"]).name if record.get("flight_dir") else None
            timeline = client.call("GET", f"/api/flights/{name}/timeline") if name else None
        except CliError as exc:
            print(f"FAIL {flight.key}: {exc}")
            return 1
        found = problems(flight, record, timeline)
        grade = (timeline or {}).get("grade") or {}
        verdict = "FAIL" if found else "PASS"
        extra = f", grade {grade.get('met')}/{grade.get('total')}" if flight.graded else ""
        print(f"{verdict} {flight.key}: record {name}{extra}")
        for line in found:
            print(f"  - {line}")
        failed += bool(found)
        if found:
            break
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
