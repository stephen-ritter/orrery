"""Build and summarise a finished flight's record: the run status, digests and stores.

The control service collects the world's exit code, log and camera stores and calls
``build_report``; ``report.json`` is written last, so its presence means the record is
complete. The run status follows the exit code; the log's closing lines are kept as context.
Camera store paths come from ``mkdtemp`` and may contain uppercase letters.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

#: Number of closing log lines kept verbatim in the summary.
CLOSING_KEEP = 12

_STORE = re.compile(r"camera(\S+) store outlet ON \(.* -> ([^)\s]+)\)?\s*$")
_LINK = re.compile(r"link: stale=(\d+) foreign=(\d+) bad=(\d+) retransmits=(\d+)")
_DIGEST = re.compile(r"^(?:(?P<vehicle>\S+) )?trajectory sha256 (?P<sha>[0-9a-f]{64})$")
_PACE = re.compile(r"pace: declared (\S+), achieved (\S+) sim-s per wall-s")
_STOPPED = re.compile(r"stopped on request at sim time (\d+) s")
_MARKERS = ("FLEET RUN OK", "DETUMBLE OK", "DETUMBLE FAILED", "LOCKSTEP STALL")
_LINK_KEYS = ("stale", "foreign", "bad", "retransmits")
#: Flight-record folders holding each spacecraft's flight software and space link logs.
ONBOARD_DIR = "onboard"
LINK_DIR = "link"
#: The crosslink router's log in the record, under LINK_DIR, and its run log source.
CROSSLINK_LOG = "crosslink"


def parse_closing(text: str) -> dict[str, Any]:
    """Parse the structured end-of-run lines from the world log."""
    lines = [line for line in text.splitlines() if line.strip()]
    stores: list[dict[str, str]] = []
    seen: set[str] = set()
    digests: dict[str, str] = {}
    facts: dict[str, Any] = {
        "markers": [marker for marker in _MARKERS if marker in text],
        "link": None,
        "digests": digests,
        "stores": stores,
        "pace": None,
        "sim_time_s": None,
        "msg_error_lines": sum(1 for line in lines if "MSG_ERROR" in line),
        "closing": lines[-CLOSING_KEEP:],
    }
    for line in lines:
        stripped = line.strip()
        if (match := _STORE.search(line)) is not None:
            if match.group(2) not in seen:
                seen.add(match.group(2))
                stores.append({"camera": match.group(1), "source": match.group(2)})
        elif (match := _LINK.search(line)) is not None:
            facts["link"] = dict(zip(_LINK_KEYS, (int(v) for v in match.groups()), strict=True))
        elif (match := _DIGEST.match(stripped)) is not None:
            digests[match.group("vehicle") or "world"] = match.group("sha")
        elif (match := _PACE.search(line)) is not None:
            facts["pace"] = {"declared": match.group(1), "achieved": match.group(2)}
        elif (match := _STOPPED.search(line)) is not None:
            facts["sim_time_s"] = int(match.group(1))
    return facts


def run_status_for(exit_code: int | None, markers: list[str]) -> str:
    """Map the exit code to a run status; a hung run is reported as `stalled`."""
    if exit_code == 0:
        return "ok"
    if any("LOCKSTEP STALL" in marker for marker in markers):
        return "stalled"
    return "failed"


def healthy_for(run_status: str, link: dict[str, int] | None) -> bool | None:
    """Return True when the run exited ok with zero stale, foreign and bad lockstep frames.

    The world exits 0 regardless of these counters. None when no counters were printed.
    """
    if link is None:
        return None
    return run_status == "ok" and link["stale"] == 0 and link["foreign"] == 0 and link["bad"] == 0


def sim_sha256(path: Path) -> str:
    """Hash the scenario file so the summary identifies the exact configuration run."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def split_run_log(run_log: Path, out: Path, vehicles: list[str]) -> None:
    """Write each spacecraft's flight software and space link lines from a run log.

    Lines go to ``onboard/<vehicle>.log`` and ``link/<vehicle>.log`` in the record.
    """
    sources = {name: (ONBOARD_DIR, name) for name in vehicles}
    sources.update({f"link-{name}": (LINK_DIR, name) for name in vehicles})
    sources[CROSSLINK_LOG] = (LINK_DIR, CROSSLINK_LOG)
    lines: dict[tuple[str, str], list[str]] = {where: [] for where in sources.values()}
    if run_log.is_file():
        for line in run_log.read_text("utf-8", errors="replace").splitlines():
            source, _, text = line.partition("\t")
            if source in sources:
                lines[sources[source]].append(text)
    for (folder, name), kept in lines.items():
        if name == CROSSLINK_LOG and not kept:
            continue
        (out / folder).mkdir(parents=True, exist_ok=True)
        (out / folder / f"{name}.log").write_text(
            "".join(f"{text}\n" for text in kept), encoding="utf-8"
        )


def write_report(out: Path, payload: dict[str, Any]) -> Path:
    """Write report.json; written last, so its presence means collection finished."""
    out.mkdir(parents=True, exist_ok=True)
    side = out / "report.json"
    staged = side.with_name(f".{side.name}.tmp")
    staged.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(staged, side)
    return side


def build_report(
    *,
    scenario: Path,
    world: dict[str, Any],
    log: str,
    stores: list[dict[str, Any]],
    spacecraft: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return a flight's report from the world's facts, its log, its stores and its spacecraft.

    ``world`` carries ``id``, ``exit_code``, ``finished_utc`` and ``declared_duration``.
    """
    closing = parse_closing(log)
    run_status = run_status_for(world.get("exit_code"), closing["markers"])
    return {
        "flight": {
            "sim": str(scenario),
            "sim_sha256": sim_sha256(scenario) if scenario.is_file() else None,
            "declared_duration": world.get("declared_duration", ""),
            "sim_time_s": closing["sim_time_s"],
            "world_id": world.get("id", ""),
            "exit_code": world.get("exit_code"),
            "finished_utc": world.get("finished_utc", ""),
            "run_status": run_status,
            "healthy": healthy_for(run_status, closing["link"]),
            "stamp_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        },
        "world": closing,
        "store": stores,
        "spacecraft": spacecraft,
    }


def summary_line(payload: dict[str, Any]) -> str:
    """Format a one-line summary of the run and where its results are."""
    flight = payload["flight"]
    frames = sum(int(store.get("files", 0)) for store in payload["store"])
    size = sum(int(store.get("bytes", 0)) for store in payload["store"])
    link = payload["world"]["link"] or {}
    parts = [f"rc={flight['exit_code']}", f"run_status={flight['run_status']}"]
    if flight.get("healthy") is False:
        parts.append("UNHEALTHY")
    if flight["sim_time_s"] is not None:
        parts.append(f"t={flight['sim_time_s']}s")
    if frames:
        parts.append(f"frames={frames} ({size // 1024} KiB)")
    parts += [f"{key}={value}" for key, value in link.items()]
    parts.append(f"digests={len(payload['world']['digests'])}")
    grade = payload.get("grade") or {}
    if grade.get("passed") is not None:
        outcome = "PASSED" if grade["passed"] else "FAILED"
        parts.append(f"grade={outcome}({grade['met']}/{grade['total']})")
    return " ".join(parts)


def show(out: Path) -> int:
    """Print a flight record's one-line summary."""
    side = out / "report.json"
    if not side.is_file():
        print(f"flight_report: no report.json under {out}", file=sys.stderr)
        return 2
    payload: dict[str, Any] = json.loads(side.read_text(encoding="utf-8"))
    ended = str(payload["flight"].get("finished_utc", ""))[:19].replace("T", " ")
    print(f"[{out.name}] {summary_line(payload)} ended {ended}Z  {side}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Print a flight record's one-line summary."""
    ap = argparse.ArgumentParser(prog="flight_report", description=__doc__.splitlines()[0])
    ap.add_argument("flight", type=Path, help="a flight record directory")
    return show(ap.parse_args(argv).flight)


if __name__ == "__main__":
    raise SystemExit(main())
