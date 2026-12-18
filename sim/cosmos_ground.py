"""Make COSMOS match a scenario: install its plugin variant and CFDP engines, clear old limits.

``prepare`` generates the scenario's plugin (``codegen.emit_plugin``), and installs it
only when COSMOS serves a different one: the gem name carries a digest of the generated
files, so the same scenario costs one plugin listing. Installing replaces every target,
which empties COSMOS's current values. On a cached plugin, ``clear_limits`` resets the
limits state of every item still out of limits, so a value from an earlier flight is not
reported against this one. CF numbers its transactions from 1 at every boot, so
``cancel_open_transfers`` cancels every transaction an engine holds open from an earlier
flight; a reused id then starts a new transaction. Talks only to the COSMOS HTTP API
(``OPENC3_URL``).

    python -m sim.cosmos_ground prepare SCENARIO [--force]
    python -m sim.cosmos_ground status
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from codegen import emit_plugin
from sim.cosmos_api import BASE, SCOPE, login, rpc
from sim.fleet import GROUND_ENTITY, Vehicle, cfdp_route, flight_interface, truth_interface

ORRERY_GEM = emit_plugin.GEM_NAME
CFDP_GEM = "openc3-cosmos-cfdp"
#: The CFDP plugin gem orrery installs (OpenC3's, unmodified).
CFDP_GEM_FILE = Path(
    os.environ.get("ORRERY_CFDP_GEM", emit_plugin.PLUGIN / "openc3-cosmos-cfdp-0.1.0.gem")
)
#: Bucket path the CFDP engines stage uploads in and write downlinked files to.
CFDP_ROOT = "/DEFAULT/targets_modified/CFDP/tmp"
INSTALL_TIMEOUT_S = 600.0


class GroundError(RuntimeError):
    """COSMOS refused or failed a step; the message says which."""


@dataclass
class Readiness:
    """What ``prepare`` found and did, for the run record."""

    state: str = "absent"
    plugin: str | None = None
    targets: list[str] = field(default_factory=list)
    installed: bool = False
    cfdp: bool = False
    cleared: int = 0
    canceled: int = 0
    seconds: float = 0.0
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        """Return the readiness as JSON-ready data."""
        return dict(self.__dict__)


def _request(
    token: str, method: str, path: str, body: bytes | None = None, ctype: str | None = None
) -> Any:  # noqa: ANN401 - JSON
    sep = "&" if "?" in path else "?"
    headers = {"Authorization": token}
    if ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(
        f"{BASE}/openc3-api{path}{sep}scope={SCOPE}", method=method, data=body, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            text = resp.read().decode()
    except urllib.error.HTTPError as exc:
        raise GroundError(
            f"{method} {path}: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')[:300]}"
        ) from exc
    try:
        return json.loads(text)
    except ValueError:
        return text


def installed(token: str) -> list[str]:
    """Return the names of every installed plugin (``<gem file>__<n>``)."""
    return [str(n) for n in _request(token, "GET", "/plugins")]


def plugin_info(token: str, name: str) -> dict[str, Any]:
    """Return one installed plugin's record: variables and plugin.txt lines."""
    return dict(_request(token, "GET", "/plugins/" + urllib.parse.quote(name, safe="")))


def upload(token: str, gem: Path) -> dict[str, Any]:
    """Upload a gem; return COSMOS's install proposal (name, variables, plugin.txt lines)."""
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="plugin"; filename="{gem.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body += gem.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    reply = _request(token, "POST", "/plugins", body, f"multipart/form-data; boundary={boundary}")
    if not isinstance(reply, dict) or "name" not in reply:
        raise GroundError(f"COSMOS refused {gem.name}: {reply}")
    return reply


def wait_process(token: str, process: str, timeout: float = INSTALL_TIMEOUT_S) -> None:
    """Wait for a COSMOS install or uninstall process; raise unless it completes."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        status = _request(token, "GET", "/process_status/" + urllib.parse.quote(process, safe=""))
        state = str((status or {}).get("state", ""))
        if state in ("Complete", "Warning"):
            return
        if state in ("Crashed", "Error"):
            tail = str(status.get("output", ""))[-400:]
            raise GroundError(f"{process} {state.lower()}: {tail}")
        time.sleep(1.0)
    raise GroundError(f"{process} did not finish in {timeout:.0f} s")


def install(token: str, proposal: dict[str, Any]) -> None:
    """Install an uploaded gem with the given plugin hash and wait for it."""
    name = urllib.parse.quote(str(proposal["name"]), safe="")
    body = json.dumps({"plugin_hash": json.dumps(proposal)}).encode()
    process = _request(token, "POST", f"/plugins/install/{name}", body, "application/json")
    wait_process(token, str(process))


def uninstall(token: str, name: str) -> None:
    """Remove an installed plugin and wait for it."""
    process = _request(token, "DELETE", "/plugins/" + urllib.parse.quote(name, safe=""))
    wait_process(token, str(process))


def _of_gem(names: list[str], gem: str) -> list[str]:
    return [n for n in names if n.split("__")[0].rsplit("-", 1)[0] == gem]


def cfdp_wanted(
    vehicles: list[Vehicle], timers: dict[str, emit_plugin.CfdpTimers] | None = None
) -> list[str]:
    """Return the CFDP plugin's plugin.txt lines for a fleet."""
    return emit_plugin.cfdp_plugin_lines(vehicles, CFDP_ROOT, timers)


def cfdp_engines(lines: list[str]) -> dict[str, list[str]]:
    """Return each engine in CFDP plugin.txt lines with its ``sequence_number_length`` values."""
    engines: dict[str, list[str]] = {}
    current = None
    for line in lines:
        words = line.split()
        if words[:2] == ["MICROSERVICE", "CFDP"] and len(words) == 3:
            current = engines.setdefault(words[2], [])
        elif current is not None and words[:2] == ["OPTION", "sequence_number_length"]:
            current.append(words[2])
    return engines


def ensure_cfdp(
    token: str,
    vehicles: list[Vehicle],
    log: Callable[[str], None],
    timers: dict[str, emit_plugin.CfdpTimers] | None = None,
) -> bool:
    """Install the CFDP plugin with one engine per vehicle unless it is in place."""
    lines = cfdp_wanted(vehicles, timers)
    have = _of_gem(installed(token), CFDP_GEM)
    if len(have) == 1 and plugin_info(token, have[0]).get("plugin_txt_lines") == lines:
        return False
    for name in have:
        log(f"removing {name}")
        uninstall(token, name)
    proposal = upload(token, CFDP_GEM_FILE)
    proposal["plugin_txt_lines"] = lines
    variables = proposal.get("variables") or {}
    if "source_entity_id" in variables:
        variables["source_entity_id"]["value"] = str(GROUND_ENTITY)
    log(f"installing {proposal['name']}: {', '.join(cfdp_route(v).target for v in vehicles)}")
    install(token, proposal)
    return True


def ensure_orrery(token: str, gem: Path, log: Callable[[str], None], force: bool = False) -> bool:
    """Install the orrery plugin gem unless COSMOS serves exactly that gem."""
    have = _of_gem(installed(token), ORRERY_GEM)
    if not force and have == [f"{gem.name}__0"]:
        return False
    for name in have:
        log(f"removing {name}")
        uninstall(token, name)
    log(f"installing {gem.name}")
    install(token, upload(token, gem))
    return True


def wait_served(
    token: str, targets: list[str], interfaces: list[str], timeout: float = 180.0
) -> None:
    """Wait until COSMOS serves every named target and interface."""
    end = time.monotonic() + timeout
    missing: list[str] = []
    while time.monotonic() < end:
        served = set(rpc(token, "get_target_names")) | set(rpc(token, "get_interface_names"))  # ty: ignore[invalid-argument-type]
        missing = [name for name in [*targets, *interfaces] if name not in served]
        if not missing:
            return
        time.sleep(2.0)
    raise GroundError(f"COSMOS does not serve {missing} after {timeout:.0f} s")


def clear_limits(token: str, targets: list[str]) -> int:
    """Reset the limits state of every out-of-limits item of ``targets``; return the count.

    Disabling an item's limits sets its state to none; enabling them again leaves it
    there until the item's packet next arrives.
    """
    rows = rpc(token, "get_out_of_limits")
    cleared = 0
    for row in rows if isinstance(rows, list) else []:
        target, packet, item = str(row[0]), str(row[1]), str(row[2])
        if target not in targets:
            continue
        rpc(token, "disable_limits", target, packet, item)
        rpc(token, "enable_limits", target, packet, item)
        cleared += 1
    return cleared


def _engine(token: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401 - JSON
    """One request to a CFDP engine's own route (``/cfdp-chief/...``)."""
    data = None if body is None else json.dumps(body).encode()
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(
        f"{BASE}{path}{sep}scope={SCOPE}",
        method=method,
        data=data,
        headers={"Authorization": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = resp.read().decode()
    except urllib.error.HTTPError as exc:
        raise GroundError(f"{method} {path}: HTTP {exc.code}") from exc
    try:
        return json.loads(text)
    except ValueError:
        return text


def cancel_open_transfers(token: str, prefixes: list[str], log: Callable[[str], None]) -> int:
    """Cancel every transaction the engines hold open; return how many were canceled."""
    canceled = 0
    for prefix in prefixes:
        rows = _engine(token, "GET", f"{prefix}/transactions?active=true")
        for row in rows if isinstance(rows, list) else []:
            tid = str(row.get("id", "")) if isinstance(row, dict) else ""
            if not tid:
                continue
            _engine(token, "POST", f"{prefix}/cancel", {"transaction_id": tid})
            log(f"canceled open CFDP transaction {tid} on {prefix}")
            canceled += 1
    return canceled


def prepare(
    scenario: Path,
    log: Callable[[str], None] = print,
    work: Path | None = None,
    force: bool = False,
    truth: bool = True,
) -> Readiness:
    """Make COSMOS serve ``scenario``'s targets, CFDP engines and limits; never raises.

    Without ``truth`` the plugin carries SAT_<NAME> targets only.
    """
    started = time.monotonic()
    ready = Readiness()
    try:
        token = login()
    except (OSError, urllib.error.URLError) as exc:
        ready.detail = f"COSMOS does not answer at {BASE}: {exc}"
        return ready
    try:
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out = Path(tmp) / "plugin"
            vehicles = emit_plugin.write_plugin(scenario, out, truth=truth)
            gem = emit_plugin.build_gem(out, Path(tmp))
            ready.plugin = gem.name
            ready.targets = [
                t for v in vehicles for t in (v.cosmos_target, v.truth_target)[: 2 if truth else 1]
            ]
            ready.cfdp = CFDP_GEM_FILE.is_file()
            routes = [cfdp_route(v) for v in vehicles] if ready.cfdp else []
            interfaces = [
                i
                for v in vehicles
                for i in (flight_interface(v), truth_interface(v))[: 2 if truth else 1]
            ]
            interfaces += [r.interface for r in routes]
            new_cfdp = False
            if ready.cfdp:
                timers = emit_plugin.scenario_cfdp_timers(scenario)
                new_cfdp = ensure_cfdp(token, vehicles, log, timers)
            else:
                ready.detail = f"no CFDP plugin gem at {CFDP_GEM_FILE}: no CFDP from COSMOS"
                log(ready.detail)
            new_orrery = ensure_orrery(token, gem, log, force=force)
        ready.installed = new_cfdp or new_orrery
        wait_served(token, ready.targets + [r.target for r in routes], interfaces)
        if not new_orrery:
            ready.cleared = clear_limits(token, ready.targets)
        try:
            ready.canceled = cancel_open_transfers(token, [r.prefix for r in routes], log)
        except (GroundError, OSError, urllib.error.URLError) as exc:
            log(f"open CFDP transactions not canceled: {exc}")
        ready.state = "ready"
    except (GroundError, emit_plugin.PluginError, RuntimeError, OSError) as exc:
        ready.state = "failed"
        ready.detail = str(exc)
    ready.seconds = round(time.monotonic() - started, 1)
    return ready


def main(argv: list[str] | None = None) -> int:
    """CLI entry: prepare COSMOS for a scenario, or list what it serves."""
    ap = argparse.ArgumentParser(prog="cosmos_ground", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="install the scenario's plugin variant if needed")
    p.add_argument("scenario", type=Path)
    p.add_argument("--force", action="store_true", help="reinstall even when unchanged")
    p.add_argument("--no-truth", action="store_true", help="install SAT_ targets only")
    sub.add_parser("status", help="list the orrery and CFDP plugins COSMOS serves")
    sub.add_parser("cfdp", help="list the CFDP engines; exit 1 unless every id is 2 bytes")
    args = ap.parse_args(argv)
    if args.cmd == "cfdp":
        token = login()
        engines: dict[str, list[str]] = {}
        for name in _of_gem(installed(token), CFDP_GEM):
            engines.update(cfdp_engines(plugin_info(token, name).get("plugin_txt_lines") or []))
        for engine, widths in engines.items():
            print(f"DEFAULT__USER__{engine} sequence_number_length={','.join(widths) or 'default'}")
        return 0 if engines and all(w and set(w) == {"1"} for w in engines.values()) else 1
    if args.cmd == "status":
        token = login()
        names = installed(token)
        for name in _of_gem(names, ORRERY_GEM) + _of_gem(names, CFDP_GEM):
            print(name)
        return 0
    ready = prepare(args.scenario, force=args.force, truth=not args.no_truth)
    print(json.dumps(ready.to_json(), indent=1))
    return 0 if ready.state == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
