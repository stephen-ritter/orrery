"""One finished flight, landed outside the containers that held it.

`fleet.sh wait` calls this once the world has exited: the exit code, the world
log and the camera store stop being a stopped container's private property, and
``receipt.json`` records that the flight is over. A `down` after this point is a
teardown rather than an erasure.

The world mounts its state read-only, so the host is the receipt's only writer.
A verdict follows the container's exit code; the log's closing lines are carried
beside it as evidence, never as the decision. Camera store paths come from
``mkdtemp`` and may contain uppercase letters.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

#: Verbatim closing lines kept in the receipt, so a claim has its text beside it.
CLOSING_KEEP = 12

_STORE = re.compile(r"camera(\S+) store outlet ON \(.* -> ([^)\s]+)\)?\s*$")
_LINK = re.compile(r"link: stale=(\d+) foreign=(\d+) bad=(\d+) retransmits=(\d+)")
_DIGEST = re.compile(r"^(?:(?P<vehicle>\S+) )?trajectory sha256 (?P<sha>[0-9a-f]{64})$")
_PACE = re.compile(r"pace: declared (\S+), achieved (\S+) sim-s per wall-s")
_STOPPED = re.compile(r"stopped on request at sim time (\d+) s")
_MARKERS = ("FLEET RUN OK", "DETUMBLE OK", "DETUMBLE FAILED", "LOCKSTEP STALL")
_LINK_KEYS = ("stale", "foreign", "bad", "retransmits")


class ReceiptError(RuntimeError):
    """The evidence could not be read: never write a receipt without it."""


def sh(*args: str) -> subprocess.CompletedProcess[str]:
    """Run one host command, capturing everything, never raising on a bad rc."""
    return subprocess.run(args, capture_output=True, text=True, check=False)


def container_facts(runtime: str, container: str) -> dict[str, Any]:
    """Read one container's account of its end: exit code, time, id, declared run."""
    proc = sh(runtime, "inspect", "--format", "{{json .}}", container)
    if proc.returncode != 0:
        raise ReceiptError(f"{runtime} cannot inspect {container}: {proc.stderr.strip()}")
    return facts_from_inspect(container, json.loads(proc.stdout))


def facts_from_inspect(container: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Pick the receipt's fields out of `inspect`'s report of one container."""
    env = dict(e.split("=", 1) for e in raw.get("Config", {}).get("Env", []) if "=" in e)
    argv = [str(a) for a in raw.get("Args", [])]
    duration = argv[argv.index("--duration") + 1] if "--duration" in argv else ""
    state: dict[str, Any] = raw.get("State", {})
    return {
        "name": container,
        "id": str(raw.get("Id", ""))[:12],
        "exit_code": state.get("ExitCode"),
        "finished_utc": str(state.get("FinishedAt", "")),
        "declared_scenario": env.get("ORRERY_SCENARIO", ""),
        "declared_duration": duration,
    }


def read_log(runtime: str, container: str) -> str:
    """The world's whole log, stdout and stderr as one stream: this file is the evidence."""
    proc = sh(runtime, "logs", container)
    if proc.returncode != 0:
        raise ReceiptError(f"{runtime} cannot read {container}'s log: {proc.stderr.strip()}")
    return proc.stdout + proc.stderr


def parse_closing(text: str) -> dict[str, Any]:
    """Pull every structured fact the world prints on its way out from its log."""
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


def verdict_for(exit_code: int | None, markers: list[str]) -> str:
    """Decide on the exit code, naming a wedge `stalled` so it is never called a finish."""
    if exit_code == 0:
        return "ok"
    if any("LOCKSTEP STALL" in marker for marker in markers):
        return "stalled"
    return "failed"


def healthy_for(verdict: str, link: dict[str, int] | None) -> bool | None:
    """Apply the yard's own ledger rule: a healthy lockstep run carries no stale frame.

    The world prints that rule and exits 0 whatever the counters say, so a verdict
    on the exit code alone would call a run with a stale torque clean. None when
    the run never printed a ledger at all: no counters, no claim either way.
    """
    if link is None:
        return None
    return verdict == "ok" and link["stale"] == 0 and link["foreign"] == 0 and link["bad"] == 0


def copy_store(runtime: str, container: str, source: str, parent: Path) -> dict[str, Any]:
    """Carry one in-container camera directory into `parent`; a loss is recorded."""
    parent.mkdir(parents=True, exist_ok=True)
    proc = sh(runtime, "cp", f"{container}:{source}", str(parent))
    if proc.returncode != 0:
        return {"source": source, "error": proc.stderr.strip() or f"{runtime} cp refused"}
    landed = parent / Path(source).name
    files = [p for p in landed.rglob("*") if p.is_file()]
    return {
        "source": source,
        "path": str(landed),
        "files": len(files),
        "bytes": sum(p.stat().st_size for p in files),
    }


def plant_sha256(path: Path) -> str:
    """Digest the flying plant, so a receipt is about one version of one scenario."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_receipt(out: Path, payload: dict[str, Any]) -> Path:
    """Land the receipt last, so a half-written flight is never read as a finished one."""
    out.mkdir(parents=True, exist_ok=True)
    side = out / "receipt.json"
    side.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return side


def collect(
    runtime: str,
    world: str,
    scenario: Path,
    out: Path,
    craft: tuple[str, ...] = (),
    keep_store: bool = True,
) -> dict[str, Any]:
    """Read a finished flight, move its frames out, and land its receipt under `out`."""
    facts = container_facts(runtime, world)
    log = read_log(runtime, world)
    closing = parse_closing(log)
    out.mkdir(parents=True, exist_ok=True)
    (out / "world.log").write_text(log, encoding="utf-8")
    stores: list[dict[str, Any]] = []
    for store in closing["stores"]:
        if keep_store:
            entry = copy_store(runtime, world, store["source"], out / "store")
            stores.append({**entry, "camera": store["camera"]})
        else:
            stores.append(dict(store))
    verdict = verdict_for(facts["exit_code"], closing["markers"])
    payload: dict[str, Any] = {
        "flight": {
            "plant": str(scenario),
            "plant_sha256": plant_sha256(scenario) if scenario.is_file() else None,
            "declared_duration": facts["declared_duration"],
            "sim_time_s": closing["sim_time_s"],
            "world_id": facts["id"],
            "exit_code": facts["exit_code"],
            "finished_utc": facts["finished_utc"],
            "verdict": verdict,
            "healthy": healthy_for(verdict, closing["link"]),
            "stamp_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        },
        "world": closing,
        "store": stores,
        "craft": [container_facts(runtime, name) for name in craft],
    }
    write_receipt(out, payload)
    return payload


def summary_line(payload: dict[str, Any]) -> str:
    """Say on one line what the flight cost and where its evidence landed."""
    flight = payload["flight"]
    frames = sum(int(store.get("files", 0)) for store in payload["store"])
    size = sum(int(store.get("bytes", 0)) for store in payload["store"])
    link = payload["world"]["link"] or {}
    parts = [f"rc={flight['exit_code']}", f"verdict={flight['verdict']}"]
    if flight.get("healthy") is False:
        parts.append("UNHEALTHY")
    if flight["sim_time_s"] is not None:
        parts.append(f"t={flight['sim_time_s']}s")
    if frames:
        parts.append(f"frames={frames} ({size // 1024} KiB)")
    parts += [f"{key}={value}" for key, value in link.items()]
    parts.append(f"digests={len(payload['world']['digests'])}")
    return " ".join(parts)


def show(out: Path) -> int:
    """Print one finished flight from its receipt, the line `fleet.sh status` says."""
    side = out / "receipt.json"
    if not side.is_file():
        print(f"flight_receipt: no receipt.json under {out}", file=sys.stderr)
        return 2
    payload: dict[str, Any] = json.loads(side.read_text(encoding="utf-8"))
    ended = str(payload["flight"].get("finished_utc", ""))[:19].replace("T", " ")
    print(f"[{out.name}] {summary_line(payload)} ended {ended}Z  {side}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI door: collect one finished world's evidence into `--out`."""
    ap = argparse.ArgumentParser(prog="flight_receipt", description=__doc__.splitlines()[0])
    ap.add_argument("--runtime", default="docker")
    ap.add_argument("--container", default="orrery-world")
    ap.add_argument("--scenario", type=Path, help="the plant that flew")
    ap.add_argument("--out", type=Path, help="where this flight's evidence lands")
    ap.add_argument("--show", type=Path, metavar="DIR", help="print a flight from its receipt")
    ap.add_argument("--craft", action="append", default=[], help="craft container (repeatable)")
    ap.add_argument("--no-store", action="store_true", help="name the frame store, do not copy it")
    args = ap.parse_args(argv)
    if args.show is not None:
        return show(args.show)
    if args.scenario is None or args.out is None:
        ap.error("--scenario and --out are both needed to collect a flight")
    try:
        payload = collect(
            runtime=args.runtime,
            world=args.container,
            scenario=args.scenario,
            out=args.out,
            craft=tuple(args.craft),
            keep_store=not args.no_store,
        )
    except (ReceiptError, OSError) as exc:
        print(f"flight_receipt: {exc}", file=sys.stderr)
        return 2
    print(f"[{args.scenario.stem}] receipt: {summary_line(payload)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
