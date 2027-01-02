"""The terminal client for the control service: fly, watch, stop and inspect runs."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from auth.client import SignInError, TokenSource, claims, who
from control.crew import CrewError, parse_entry
from sim.grading import format_grade

#: Link modes the link emulator accepts (``sim.link_emulator.MODES``).
LINK_MODES = ("enforce", "force-link", "outage", "uplink-loss", "downlink-loss")
CROSSLINK_MODES = ("enforce", "force-link", "outage")

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"
TERMINAL = {"succeeded", "failed", "stopped", "interrupted"}
#: Wait before reopening a run's event stream that closed early.
REOPEN_S = 0.5


#: Seconds between looks at a firmware build in progress.
BUILD_POLL_S = 2.0


class CliError(Exception):
    """A request the client cannot carry out; the message is printed."""


class Client:
    """Requests to the control service; stdlib only, so it runs in any environment."""

    def __init__(self, url: str) -> None:
        """Talk to the service at ``url``."""
        self.url = url.rstrip("/")
        self.tokens = TokenSource(self.url)
        #: The run that verbs acting on "the active run" address, when several are active.
        self.run_id: str | None = None

    def _headers(self, data: bytes | None, kind: str = "application/json") -> dict[str, str]:
        headers = {"Content-Type": kind} if data is not None else {}
        try:
            token = self.tokens.bearer()
        except SignInError as exc:
            raise CliError(str(exc)) from exc
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _open(
        self, method: str, path: str, body: object, timeout: float | None
    ) -> http.client.HTTPResponse:
        raw = isinstance(body, bytes)
        data = body if isinstance(body, bytes) else None
        if body is not None and not raw:
            data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"{self.url}{path}",
            data=data,
            method=method,
            headers=self._headers(data, "application/zip" if raw else "application/json"),
        )
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(text).get("detail", text)
            except ValueError:
                detail = text
            if exc.code == 401:
                detail = f"{detail} (sign in with `python -m control login`)"
            raise CliError(f"{method} {path}: {exc.code} {detail}") from exc
        except OSError as exc:
            raise CliError(f"control does not answer at {self.url}: {exc}") from exc

    def call(self, method: str, path: str, body: object = None, timeout: float | None = 60) -> Any:  # noqa: ANN401 - a JSON answer
        """Send a request and return its JSON answer, raising the service's refusal."""
        with self._open(method, path, body, timeout) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def events(self, run_id: str) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield a run's events from its start until the run ends.

        A stream that closes while the run is still going is reopened after the last event.
        """
        last = 0
        while True:
            path = f"/api/runs/{run_id}/events?since={last}"
            with self._open("GET", path, None, None) as response:
                kind = "message"
                for raw in response:
                    line = raw.decode("utf-8").rstrip("\r\n")
                    if line.startswith("id: ") and line[4:].isdigit():
                        last = int(line[4:])
                    elif line.startswith("event: "):
                        kind = line[7:]
                    elif line.startswith("data: ") and kind != "end":
                        yield kind, json.loads(line[6:])
            if self.call("GET", f"/api/runs/{run_id}")["status"] in TERMINAL:
                return
            time.sleep(REOPEN_S)


def scenario_file(name: str) -> Path:
    """Resolve a scenario path or a stem under sim/scenarios/."""
    path = Path(name)
    if path.suffix == ".toml" and path.is_file():
        return path
    candidate = SCENARIOS / f"{name.removesuffix('.toml')}.toml"
    if candidate.is_file():
        return candidate
    raise CliError(f"no scenario {name!r} (a path, or a stem under {SCENARIOS})")


def _crew(entries: list[str]) -> dict[str, list[str]]:
    try:
        return dict(parse_entry(entry) for entry in entries)
    except CrewError as exc:
        raise CliError(str(exc)) from exc


def _body(args: argparse.Namespace) -> dict[str, Any]:
    path = scenario_file(args.scenario)
    return {
        "scenario_id": str(path),
        "stem": path.stem,
        "text": path.read_text(encoding="utf-8"),
        "duration": args.duration,
        "run_until_stopped": args.until_stopped,
        "pace": None if args.unpaced else args.pace,
        "equipment": {
            "equipment_declare": args.equipment_declare,
            "equipment_hide": args.equipment_hide,
            "equipment_declare_id": args.equipment_declare_id,
            "equipment_digest": args.equipment_digest,
        },
        "crew": _crew(args.crew),
    }


def _active(client: Client) -> dict[str, Any] | None:
    """Return the run chosen with --run, else the only active run; refuse when several are."""
    if client.run_id:
        return client.call("GET", f"/api/runs/{client.run_id}")
    active = client.call("GET", "/api/system").get("active_runs") or []
    if len(active) > 1:
        ids = ", ".join(f"{r['id']} ({r['stem']})" for r in active)
        raise CliError(f"{len(active)} runs are active: {ids}; choose one with --run ID")
    return active[0] if active else None


def _print_event(kind: str, data: dict[str, Any]) -> None:
    if kind == "log":
        print(f"{data.get('source', '?'):>10} | {data.get('line', '')}", flush=True)
    elif kind == "status":
        print(f"{'':>10} * {data.get('status')}", flush=True)


def _follow(client: Client, run_id: str, until_flying: bool) -> dict[str, Any]:
    try:
        for kind, data in client.events(run_id):
            _print_event(kind, data)
            if kind == "status" and until_flying and data.get("status") == "flying":
                break
    except KeyboardInterrupt:
        print("stopping the run (its flight record is kept)...", file=sys.stderr)
        client.call("POST", f"/api/runs/{run_id}/stop")
        for kind, data in client.events(run_id):
            if kind == "status":
                _print_event(kind, data)
    return client.call("GET", f"/api/runs/{run_id}")


def _grade_word(summary: dict[str, Any] | None) -> str:
    """Return a grade summary as a few words, or '' for a flight with no objectives."""
    if not summary or summary.get("passed") is None:
        return ""
    outcome = "PASSED" if summary["passed"] else "FAILED"
    return f"grade {outcome} {summary.get('met')}/{summary.get('total')}"


def _result(record: dict[str, Any]) -> int:
    flight = record.get("flight") or {}
    grade = _grade_word(flight.get("grade"))
    print(
        f"run {record['id']} {record['status']}"
        + (f": {record['error']}" if record.get("error") else "")
        + (f"; run status {flight.get('run_status')}" if flight else "")
        + (f"; {grade}" if grade else "")
        + (f"; record {record['flight_dir']}" if record.get("flight_dir") else "")
    )
    return 0 if record["status"] == "succeeded" else 1


def cmd_run(client: Client, args: argparse.Namespace) -> int:
    """Fly a scenario to its end."""
    record = client.call("POST", "/api/runs", _body(args))
    return _result(_follow(client, record["id"], until_flying=False))


def cmd_up(client: Client, args: argparse.Namespace) -> int:
    """Fly a scenario and return once it is flying."""
    record = client.call("POST", "/api/runs", _body(args))
    record = _follow(client, record["id"], until_flying=True)
    if record["status"] in TERMINAL:
        return _result(record)
    print(f"run {record['id']} is flying; 'python -m control wait' follows it")
    return 0


def cmd_wait(client: Client, _args: argparse.Namespace) -> int:
    """Follow the active run to its end."""
    active = _active(client)
    if active is None:
        raise CliError("no run is active")
    return _result(_follow(client, active["id"], until_flying=False))


def cmd_down(client: Client, _args: argparse.Namespace) -> int:
    """Stop the active run; it keeps its flight record."""
    active = _active(client)
    if active is None:
        print("no run is active")
        return 0
    client.call("POST", f"/api/runs/{active['id']}/stop")
    for kind, data in client.events(active["id"]):
        if kind == "status":
            _print_event(kind, data)
    return _result(client.call("GET", f"/api/runs/{active['id']}"))


def cmd_status(client: Client, _args: argparse.Namespace) -> int:
    """Show every service, every slot and every active run."""
    facts = client.call("GET", "/api/system")
    for name, health in facts["services"].items():
        state = "ok" if health.get("ok") else f"DOWN ({health.get('error', '?')})"
        print(f"{name:<10} {state}")
    for computer in facts["flight_computers"]:
        where = computer.get("slots") or computer.get("error")
        print(f"{'fsw':<10} {computer['url']} slots {where}")
    for slot in facts["slots"]:
        print(f"  slot {slot['slot']:<3} {slot['state']:<8} {slot.get('vehicle') or ''}")
    active = facts.get("active_runs") or []
    if not active:
        print("no run")
    for run in active:
        print(f"active run: {run['id']} {run['stem']} {run['status']}")
        if run["status"] == "flying":
            print(f"  clock: {_clock(run)}")
        for vehicle, seen in sorted((run.get("contact") or {}).items()):
            print(f"  contact {vehicle}: {_contact_text(seen)}")
        for vehicle, mode in sorted((run.get("links") or {}).items()):
            print(f"  link {vehicle}: {mode}")
        for vehicle, delay in sorted((run.get("link_delays") or {}).items()):
            override = (run.get("delays") or {}).get(vehicle)
            how = f" ({_delay_text(override)})" if override else ""
            print(f"  one-way delay {vehicle}: {delay:.3f} s{how}")
    return 0


def _contact_text(seen: dict[str, bool | None]) -> str:
    """Say whether commands and telemetry pass, and which way when only one does."""
    up, down = seen.get("uplink"), seen.get("downlink")
    if up and down:
        return "in contact"
    if up or down:
        return "commands only" if up else "telemetry only"
    return "out of contact"


def _delay_text(override: dict[str, float]) -> str:
    if "fixed_s" in override:
        return f"fixed {override['fixed_s']:g} s"
    scale = override.get("scale", 1.0)
    return "light time" if scale == 1.0 else f"light time x {scale:g}"


def cmd_plan(client: Client, args: argparse.Namespace) -> int:
    """Show where each spacecraft flies and whether its firmware is built."""
    path = scenario_file(args.scenario)
    body = {"scenario_id": str(path), "stem": path.stem, "text": path.read_text(encoding="utf-8")}
    plan = client.call("POST", "/api/plan", body)
    for v in plan["vehicles"]:
        fw = v["firmware"]
        where = f"{v['name']:<10} slot {v['slot']} on {v['computer'] or 'NO COMPUTER'}"
        if v.get("pack"):
            state = f"flight image {fw['stamp'][:12]}" if fw else "NOT INSTALLED"
            print(f"{where}  :{v['downlink']}/:{v['uplink']}  pack {v['pack']} {state}")
            continue
        state = "in the store" if fw["stored"] else "builds at launch"
        print(f"{where}  :{v['downlink']}/:{v['uplink']}  firmware {fw['stamp'][:12]} {state}")
        print(f"{'':<10} apps {' '.join(v['apps'])}")
    for addon in plan["addons"]:
        state = "installed" if addon["installed"] else "NOT INSTALLED"
        print(f"{'add-on':<10} {addon['pack']} {state}")
    return 0


def cmd_packs(client: Client, args: argparse.Namespace) -> int:
    """List, install or remove mission packs."""
    if args.action == "install":
        if not args.target:
            raise CliError("packs install takes a pack zip")
        data = Path(args.target).read_bytes()
        record = client.call("PUT", "/api/packs", data, timeout=600)
        stamp = record["flight_stamp"]
        holds = f"flight image {stamp[:12]}" if stamp else "Basilisk modules"
        print(f"installed {record['ref']}: {holds}")
        return 0
    if args.action == "remove":
        if not args.target:
            raise CliError("packs remove takes a pack name@version")
        client.call("DELETE", f"/api/packs/{args.target}")
        print(f"removed {args.target}")
        return 0
    packs = client.call("GET", "/api/packs")["packs"]
    if not packs:
        print("no pack is installed")
    for pack in packs:
        if pack["flight_stamp"] is None:
            print(f"{pack['ref']:<28} Basilisk modules for [addons]  by {pack['by']}")
            continue
        counts = pack["counts"]
        print(
            f"{pack['ref']:<28} contract {pack['contract']}  cFS {pack['cfs']}"
            f"  {counts['wheel']}/{counts['thruster']}/{counts['rod']} wheels/thrusters/rods"
            f"  by {pack['by']}"
        )
    return 0


def cmd_build(client: Client, args: argparse.Namespace) -> int:
    """Build the firmware scenarios fly, and wait for it."""
    for name in args.scenario:
        path = scenario_file(name)
        body = {"scenario_id": str(path), "stem": path.stem, "text": path.read_text("utf-8")}
        print(f"firmware for {path.stem} ...", flush=True)
        built = client.call("POST", "/api/builds", body)
        shown: dict[str, str] = {}
        while True:
            for vehicle, now in built["vehicles"].items():
                if shown.get(vehicle) != now["state"]:
                    shown[vehicle] = now["state"]
                    print(f"  {vehicle:<10} {now['state']}", flush=True)
            if built["state"] != "building":
                break
            time.sleep(BUILD_POLL_S)
            built = client.call("GET", f"/api/builds/{built['id']}")
        if built["state"] == "failed":
            tail = "\n".join(built["log"][-20:])
            raise CliError(f"firmware for {path.stem} failed: {built['error']}\n{tail}")
        for vehicle, stamp in built["stamps"].items():
            print(f"  {vehicle:<10} {stamp}")
    return 0


def cmd_flights(client: Client, _args: argparse.Namespace) -> int:
    """List flight records, newest first."""
    for flight in client.call("GET", "/api/flights")["flights"]:
        summary = flight.get("flight") or {}
        frames = sum(flight.get("cameras", {}).values())
        print(
            f"{flight['name']:<40} {summary.get('run_status', '?'):<8}"
            f" t={summary.get('sim_time_s')} frames={frames}"
            + (f"  {grade}" if (grade := _grade_word(summary.get("grade"))) else "")
        )
    return 0


def cmd_grade(client: Client, args: argparse.Namespace) -> int:
    """Show a flight's grade against its scenario's objectives; exit 1 when it fails."""
    name = args.flight
    if name is None:
        flights = client.call("GET", "/api/flights")["flights"]
        if not flights:
            raise CliError("no flight records")
        name = max((f["name"] for f in flights), key=lambda n: n.rsplit("-", 1)[-1])
    query = "?fresh=true" if args.regrade else ""
    result = client.call("GET", f"/api/flights/{name}/grade{query}")
    print(f"flight {name} ({result.get('source')})")
    print("\n".join(format_grade(result)))
    if args.regrade and result.get("matches_stored") is not None:
        same = "matches" if result["matches_stored"] else "DIFFERS FROM"
        print(f"regraded from the record: {same} the grade stored in report.json")
    return 1 if result.get("passed") is False else 0


def cmd_repeat(client: Client, args: argparse.Namespace) -> int:
    """Fly a flight record again, each command on its recorded tick; exit 1 unless they match."""
    made = client.call("POST", f"/api/flights/{args.flight}/repeat", {"pace": args.pace})
    for note in made["notes"]:
        print(f"note: {note}")
    record = _follow(client, made["run"]["id"], until_flying=False)
    failed = _result(record)
    result = (record.get("flight") or {}).get("repeat")
    if result is None:
        return 1
    print(f"repeat {result['summary']}")
    return failed or (0 if result["matches"] else 1)


def cmd_recorded(client: Client, args: argparse.Namespace) -> int:
    """Show the telemetry the recorder kept and the ground played back, from a flight record."""
    name = args.flight
    if name is None:
        flights = client.call("GET", "/api/flights")["flights"]
        if not flights:
            raise CliError("no flight records")
        name = max((f["name"] for f in flights), key=lambda n: n.rsplit("-", 1)[-1])
    query = "?rows=true" if args.rows else ""
    result = client.call("GET", f"/api/flights/{name}/recorded{query}")
    vehicles = result.get("vehicles", {})
    if not vehicles:
        print(f"flight {name}: nothing played back")
        return 0
    for vehicle, got in vehicles.items():
        span = (
            f"{got['first_s']:.0f}..{got['last_s']:.0f} s"
            if got.get("first_s") is not None
            else "no packets"
        )
        print(f"{vehicle}: {got['rows']} packets in {len(got['files'])} files, {span}")
        for packet, count in got["packets"].items():
            print(f"  {packet:<28} {count}")
        for row in got.get("decoded", []):
            print(json.dumps(row))
    return 0


def cmd_contact(client: Client, args: argparse.Namespace) -> int:
    """Set the link mode of a spacecraft of the active run, from its next tick."""
    active = _active(client)
    if active is None:
        raise CliError("no run is active: the link mode is set on a flying run")
    body = {"vehicle": args.vehicle, "state": args.state, "note": args.note}
    done = client.call("POST", f"/api/runs/{active['id']}/contact", body)
    print(f"contact {', '.join(done['vehicles'])} -> {done['state']}")
    return 0


def _active_id(client: Client, verb: str) -> str:
    active = _active(client)
    if active is None:
        raise CliError(f"no run is active: {verb} applies to a flying run")
    return str(active["id"])


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise CliError(f"a fault value is a number: {text!r}") from None


def _timed(args: argparse.Namespace, command: dict[str, Any]) -> dict[str, Any]:
    """Return ``command``, set for later when ``--at`` or ``--in`` was given."""
    if args.at is not None:
        return {"kind": "later", "at": args.at, "action": command}
    if args.in_s is not None:
        return {"kind": "later", "in_s": args.in_s, "action": command}
    return command


def _inject(client: Client, verb: str, command: dict[str, Any]) -> int:
    reply = client.call("POST", f"/api/runs/{_active_id(client, verb)}/inject", command)
    detail = " ".join(
        f"{k}={v}" for k, v in reply.items() if k not in ("ok", "kind", "tick", "sim_time_s")
    )
    if command["kind"] == "later":
        print(f"{verb} set for t={reply['at']:g} s as {reply['id']}")
        return 0
    print(f"{verb} applied at tick {reply['tick']} (t={reply['sim_time_s']:.3f} s) {detail}")
    return 0


def cmd_inject(client: Client, args: argparse.Namespace) -> int:
    """Inject a fault into a spacecraft component of the active run, now or later."""
    command: dict[str, Any] = {
        "kind": "fault",
        "vehicle": args.vehicle,
        "component": args.component,
        "fault": args.fault,
    }
    if args.value:
        values = [_number(v) for v in args.value]
        command["value"] = values[0] if len(values) == 1 else values
    if args.app:
        command["app"] = args.app
    for field in ("table", "offset", "bit"):
        if getattr(args, field) is not None:
            command[field] = getattr(args, field)
    return _inject(client, "inject", _timed(args, command))


def cmd_send(client: Client, args: argparse.Namespace) -> int:
    """Send a ground command to a spacecraft of the active run, now or later."""
    fields: dict[str, Any] = {}
    for entry in args.fields:
        name, sep, text = entry.partition("=")
        if not sep:
            raise CliError(f"{entry!r} is not FIELD=VALUE")
        values = [_field(v) for v in text.split(",")]
        fields[name] = values[0] if len(values) == 1 else values
    command: dict[str, Any] = {
        "kind": "uplink",
        "vehicle": args.vehicle,
        "packet": args.packet,
        "fc": args.fc,
    }
    if fields:
        command["args"] = fields
    return _inject(client, "send", _timed(args, command))


def _field(text: str) -> float | int | str:
    """Return a command field's value: a number when it reads as one, otherwise its text."""
    for kind in (int, float):
        with contextlib.suppress(ValueError):
            return kind(text)
    return text


def cmd_cancel(client: Client, args: argparse.Namespace) -> int:
    """Cancel a fault or command set for later; the timeline lists their ids."""
    return _inject(client, "cancel", {"kind": "cancel", "id": args.id})


def cmd_clear(client: Client, args: argparse.Namespace) -> int:
    """Clear one fault, or every fault, on a spacecraft component of the active run."""
    command = {"kind": "clear", "vehicle": args.vehicle, "component": args.component}
    if args.fault:
        command["fault"] = args.fault
    return _inject(client, "clear", _timed(args, command))


def cmd_crosslink(client: Client, args: argparse.Namespace) -> int:
    """Set the mode of a crosslink of the active run, from its next tick."""
    active = _active(client)
    if active is None:
        raise CliError("no run is active: a crosslink mode is set on a flying run")
    body = {"link": args.link, "state": args.state, "note": args.note}
    done = client.call("POST", f"/api/runs/{active['id']}/crosslink", body)
    print(f"crosslink {done['link']} -> {done['state']}")
    return 0


def cmd_delay(client: Client, args: argparse.Namespace) -> int:
    """Override a spacecraft's one-way link delay on the active run: fixed, scaled, or reset."""
    command: dict[str, Any] = {"kind": "delay", "vehicle": args.vehicle}
    if args.fixed is not None:
        command["fixed_s"] = args.fixed
    elif args.scale is not None:
        command["scale"] = args.scale
    return _inject(client, "delay", command)


def cmd_resync(client: Client, args: argparse.Namespace) -> int:
    """Resync a spacecraft's ground command count at its ground station, from the next tick."""
    return _inject(client, "resync", {"kind": "resync", "vehicle": args.vehicle})


def cmd_note(client: Client, args: argparse.Namespace) -> int:
    """Put an instructor note on the active run's timeline."""
    return _inject(client, "note", {"kind": "note", "text": " ".join(args.text)})


def cmd_components(client: Client, _args: argparse.Namespace) -> int:
    """List the active run's faultable components and the faults each takes."""
    got = client.call("GET", f"/api/runs/{_active_id(client, 'components')}/components")
    for vehicle, components in got["vehicles"].items():
        print(vehicle)
        for component in components:
            faults = ", ".join(
                f["fault"] + (f" <{f['unit']}>" if f["unit"] else "") for f in component["faults"]
            )
            print(f"  {component['name']:<10} {component['kind']:<13} {faults}")
        apps = got["apps"].get(vehicle)
        if apps:
            print(f"  apps: {' '.join(apps)}")
    return 0


def cmd_crew(client: Client, args: argparse.Namespace) -> int:
    """Show a run's crew, or set it: NAME flies every spacecraft, NAME:a,b flies a and b."""
    run_id = args.run or _active_id(client, "crew")
    if args.entries or args.clear:
        record = client.call("PUT", f"/api/runs/{run_id}/crew", {"crew": _crew(args.entries)})
    else:
        record = client.call("GET", f"/api/runs/{run_id}")
    crew = record.get("crew") or {}
    if not crew:
        print(f"run {run_id}: no crew")
    for user, vehicles in crew.items():
        print(f"{user:<20} {', '.join(vehicles) or 'every spacecraft'}")
    return 0


def cmd_mine(client: Client, args: argparse.Namespace) -> int:
    """List the runs you are crew on, or show one: its objectives, and your result once over."""
    if not args.run:
        runs = client.call("GET", "/api/me/runs")["runs"]
        if not runs:
            print("no runs name you as crew")
        for r in runs:
            targets = ", ".join(r["targets"].values())
            print(f"{r['id']}  {r['status']:<11} {r.get('title') or r['stem']}  [{targets}]")
        return 0
    brief = client.call("GET", f"/api/me/runs/{args.run}/briefing")
    print(f"{brief.get('title') or brief['stem']}: {brief['status']}")
    seen = client.call("GET", f"/api/me/runs/{args.run}")
    for name, target in brief["targets"].items():
        p = (seen.get("ports") or {}).get(name)
        where = f", downlink {p['downlink']} uplink {p['uplink']} CFDP {p['cfdp']}" if p else ""
        print(f"  {name}: COSMOS target {target}{where}")
    for o in brief["objectives"]:
        flag = " (required)" if o["required"] else ""
        print(f"  - {o['id']} [{o['vehicle']}]{flag}: {o['description']}")
    if brief["status"] in TERMINAL:
        for line in format_grade(client.call("GET", f"/api/me/runs/{args.run}/result")):
            print(line)
    return 0


def cmd_ports(client: Client, _args: argparse.Namespace) -> int:
    """List every flight slot: its ground ports, and the run or reservation holding it."""
    rows = client.call("GET", "/api/ports")["slots"]
    if not rows:
        print("no flight computer answers")
    print(f"{'slot':>4}  {'downlink':>8} {'uplink':>6} {'cfdp':>5} {'truth':>5}  holder")
    for r in rows:
        p = r["ports"]
        holder = "free"
        if r["state"] != "free":
            what = f"run {r['run']}" if r["state"] == "flying" else f"reserved {r['reservation']}"
            holder = f"{r['target']} ({r['stem']}, {what})"
        print(
            f"{r['slot']:>4}  {p['downlink']:>8} {p['uplink']:>6} {p['cfdp']:>5} {p['truth']:>5}"
            f"  {holder}"
        )
    return 0


def cmd_timeline(client: Client, args: argparse.Namespace) -> int:
    """Show a run's applied commands with their ticks, then its pending scenario events."""
    run_id = args.run or _active_id(client, "timeline")
    got = client.call("GET", f"/api/runs/{run_id}/timeline")
    for event in got["events"]:
        what = " ".join(f"{k}={v}" for k, v in event.get("args", {}).items())
        result = " ".join(f"{k}={v}" for k, v in (event.get("result") or {}).items())
        print(
            f"tick {event['tick']:>6}  t={event['sim_time_s']:>9.3f} s  {event['source']:<10}"
            f" {event['kind']:<6} {what}" + (f" -> {result}" if result else "")
        )
    for entry in got["scheduled"]:
        if entry.get("fired"):
            continue
        when = f"at {entry['at']:g} s" if "at" in entry else f"when {entry.get('when')}"
        print(f"{'pending':>11}  {when:<24} {entry['action']}")
    for entry in got.get("queued", []):
        if entry["state"] == "waiting":
            print(f"{entry['id']:>11}  at {entry['at']:<21g} {entry['action']}")
    return 0


def _clock(record: dict[str, Any]) -> str:
    clock = record.get("clock") or {}
    pace = clock.get("pace")
    state = "paused" if clock.get("paused") else "running"
    where = f" at tick {clock['tick']} (t={clock['sim_time_s']:.3f} s)" if clock.get("tick") else ""
    return f"{state}, {'unpaced' if pace is None else f'pace {pace:g}x'}{where}"


def _time(client: Client, verb: str, body: object = None) -> int:
    active = _active(client)
    if active is None:
        raise CliError(f"no run is active: {verb} applies to a flying run")
    record = client.call("POST", f"/api/runs/{active['id']}/{verb}", body)
    print(f"run {record['id']} {_clock(record)}")
    return 0


def cmd_pause(client: Client, _args: argparse.Namespace) -> int:
    """Pause the active run: the world holds the next tick until resumed."""
    return _time(client, "pause")


def cmd_resume(client: Client, _args: argparse.Namespace) -> int:
    """Resume a paused run at the tick it held."""
    return _time(client, "resume")


def cmd_pace(client: Client, args: argparse.Namespace) -> int:
    """Set the active run's pace, from its next tick."""
    pace = None if args.pace == "unpaced" else _pace_value(args.pace)
    return _time(client, "pace", {"pace": pace})


def _pace_value(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise CliError(f"pace is sim seconds per wall second, or 'unpaced': {text!r}") from None


def cmd_reset(client: Client, _args: argparse.Namespace) -> int:
    """Return every service to idle."""
    print(client.call("POST", "/api/system/reset")["output"])
    return 0


def cmd_login(client: Client, _args: argparse.Namespace) -> int:
    """Sign in with the device grant and keep the token for later commands."""
    try:
        name = client.tokens.login()
    except SignInError as exc:
        raise CliError(str(exc)) from exc
    print(f"signed in as {name}")
    return 0


def cmd_logout(client: Client, _args: argparse.Namespace) -> int:
    """Forget the signed-in token."""
    try:
        had = client.tokens.logout()
    except SignInError as exc:
        raise CliError(str(exc)) from exc
    print("signed out" if had else "nobody was signed in")
    return 0


def cmd_auth_check(client: Client, _args: argparse.Namespace) -> int:
    """Check the service's sign-in settings, the issuer and the current token's roles."""
    try:
        config = client.tokens.config()
        if not config.get("enabled"):
            print(f"sign-in is off at {client.url}: every route is open")
            return 0
        print(f"issuer      {config['issuer']}")
        endpoints = client.tokens.endpoints()
        print(f"discovery   ok ({endpoints.get('token_endpoint')})")
        device = endpoints.get("device_authorization_endpoint")
        print(f"device      {'ok' if device else 'MISSING: the issuer offers no device grant'}")
        token = client.tokens.bearer()
    except SignInError as exc:
        raise CliError(str(exc)) from exc
    if token is None:
        print("token       none: run `python -m control login` or set ORRERY_CLIENT_ID")
        return 1
    held = claims(token)
    audience = held.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    wanted = config.get("audience")
    roles = sorted(held.get("resource_access", {}).get(wanted, {}).get("roles", []))
    print(f"token       {who(token)} via {held.get('azp')}")
    mapper = "ok" if wanted in audiences else f"MISSING {wanted}: add the audience mapper"
    print(f"audience    {mapper}")
    print(f"roles       {', '.join(roles) or f'none on {wanted}'}")
    problems = wanted not in audiences or not roles
    try:
        client.call("GET", "/api/runs")
        print("GET /api/runs  ok")
    except CliError as exc:
        print(f"GET /api/runs  {exc}")
        problems = True
    return 1 if problems else 0


def _later(p: argparse.ArgumentParser) -> None:
    """Add the options that set a command for later."""
    when = p.add_mutually_exclusive_group()
    when.add_argument("--at", type=float, metavar="S", help="at this many simulated seconds")
    when.add_argument(
        "--in", dest="in_s", type=float, metavar="S", help="this many simulated seconds from now"
    )


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m control", description=__doc__)
    ap.add_argument(
        "--run",
        dest="chosen_run",
        default=os.environ.get("ORRERY_RUN") or None,
        help="the run that verbs on the active run address when several are active"
        " (default $ORRERY_RUN)",
    )
    sub = ap.add_subparsers(dest="verb", required=True)
    for verb, func in (("run", cmd_run), ("up", cmd_up)):
        p = sub.add_parser(verb, help=func.__doc__)
        p.add_argument("scenario", help="a scenario path, or a stem under sim/scenarios/")
        p.add_argument("--duration", type=float, help="simulated seconds (default: the file's)")
        p.add_argument("--until-stopped", action="store_true", help="fly until stopped")
        p.add_argument("--pace", type=float, default=1.0, help="simulated s per wall s")
        p.add_argument("--unpaced", action="store_true", help="fly as fast as possible")
        equipment = p.add_argument_group("equipment-handshake tests")
        equipment.add_argument("--equipment-declare", action="append", default=[], metavar="PART")
        equipment.add_argument("--equipment-hide", action="append", default=[], metavar="PART")
        equipment.add_argument(
            "--equipment-declare-id", action="append", default=[], metavar="ROW=ID"
        )
        equipment.add_argument("--equipment-digest", metavar="HEX")
        p.add_argument(
            "--crew",
            action="append",
            default=[],
            metavar="NAME[:VEHICLE,...]",
            help="a user who flies the run, optionally limited to spacecraft (repeatable)",
        )
        p.set_defaults(func=func)
    for verb, func in (
        ("wait", cmd_wait),
        ("down", cmd_down),
        ("status", cmd_status),
        ("ports", cmd_ports),
        ("flights", cmd_flights),
        ("reset", cmd_reset),
        ("pause", cmd_pause),
        ("resume", cmd_resume),
    ):
        sub.add_parser(verb, help=func.__doc__).set_defaults(func=func)
    sub.add_parser("login", help=cmd_login.__doc__).set_defaults(func=cmd_login)
    sub.add_parser("logout", help=cmd_logout.__doc__).set_defaults(func=cmd_logout)
    p = sub.add_parser("auth", help="sign-in checks")
    auth_sub = p.add_subparsers(dest="auth_verb", required=True)
    auth_sub.add_parser("check", help=cmd_auth_check.__doc__).set_defaults(func=cmd_auth_check)
    p = sub.add_parser("grade", help=cmd_grade.__doc__)
    p.add_argument("flight", nargs="?", help="a flight record name; the newest by default")
    p.add_argument(
        "--regrade", action="store_true", help="grade the record again, not read report.json"
    )
    p.set_defaults(func=cmd_grade)
    p = sub.add_parser("repeat", help=cmd_repeat.__doc__)
    p.add_argument("flight", help="a flight record name")
    p.add_argument("--pace", type=float, help="simulated s per wall s (default: unpaced)")
    p.set_defaults(func=cmd_repeat)
    p = sub.add_parser("recorded", help=cmd_recorded.__doc__)
    p.add_argument("flight", nargs="?", help="a flight record name; the newest by default")
    p.add_argument("--rows", action="store_true", help="print every decoded packet as JSON")
    p.set_defaults(func=cmd_recorded)
    p = sub.add_parser("plan", help=cmd_plan.__doc__)
    p.add_argument("scenario")
    p.set_defaults(func=cmd_plan)
    p = sub.add_parser("packs", help=cmd_packs.__doc__)
    p.add_argument("action", nargs="?", choices=("list", "install", "remove"), default="list")
    p.add_argument("target", nargs="?", help="a pack zip to install, or name@version to remove")
    p.set_defaults(func=cmd_packs)
    p = sub.add_parser("build", help=cmd_build.__doc__)
    p.add_argument("scenario", nargs="+")
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("pace", help=cmd_pace.__doc__)
    p.add_argument("pace", help="simulated seconds per wall second, or 'unpaced'")
    p.set_defaults(func=cmd_pace)
    p = sub.add_parser("inject", help=cmd_inject.__doc__)
    p.add_argument("vehicle")
    p.add_argument(
        "component", help="as the scenario names it: rw1, imu, battery, fsw, device:<name>, ..."
    )
    p.add_argument(
        "fault",
        help="fail, friction, bias, noise, dropout, silent, corrupt, app_kill, memory_upset, ...",
    )
    p.add_argument("value", nargs="*", help="the fault's size: one number, or three")
    p.add_argument("--app", help="the cFS app for app_kill")
    p.add_argument("--table", help="the table memory_upset flips a bit of, e.g. FCS.Limits")
    p.add_argument("--offset", type=int, help="the byte of the table memory_upset flips")
    p.add_argument("--bit", type=int, help="the bit of that byte, 0 to 7")
    _later(p)
    p.set_defaults(func=cmd_inject)
    p = sub.add_parser("send", help=cmd_send.__doc__)
    p.add_argument("vehicle")
    p.add_argument("packet", help="the command packet's EDS name, e.g. FCS_CMD")
    p.add_argument("fields", nargs="*", metavar="FIELD=VALUE", help="a list's values by comma")
    p.add_argument("--fc", type=int, default=0, help="the function code, e.g. 1 for FCS enable")
    _later(p)
    p.set_defaults(func=cmd_send)
    p = sub.add_parser("cancel", help=cmd_cancel.__doc__)
    p.add_argument("id")
    p.set_defaults(func=cmd_cancel)
    p = sub.add_parser("clear", help=cmd_clear.__doc__)
    p.add_argument("vehicle")
    p.add_argument("component")
    p.add_argument("fault", nargs="?", help="one fault; every fault on the component if omitted")
    _later(p)
    p.set_defaults(func=cmd_clear)
    p = sub.add_parser("note", help=cmd_note.__doc__)
    p.add_argument("text", nargs="+")
    p.set_defaults(func=cmd_note)
    sub.add_parser("components", help=cmd_components.__doc__).set_defaults(func=cmd_components)
    p = sub.add_parser("crew", help=cmd_crew.__doc__)
    p.add_argument("entries", nargs="*", metavar="NAME[:VEHICLE,...]")
    p.add_argument("--run", help="a run id; the active run by default")
    p.add_argument("--clear", action="store_true", help="leave the run with no crew")
    p.set_defaults(func=cmd_crew)
    p = sub.add_parser("mine", help=cmd_mine.__doc__)
    p.add_argument("run", nargs="?", help="a run id")
    p.set_defaults(func=cmd_mine)
    p = sub.add_parser("timeline", help=cmd_timeline.__doc__)
    p.add_argument("run", nargs="?", help="a run id; the active run by default")
    p.set_defaults(func=cmd_timeline)
    p = sub.add_parser("contact", help=cmd_contact.__doc__)
    p.add_argument("vehicle", help="a spacecraft name, or 'all'")
    p.add_argument("state", choices=LINK_MODES)
    p.add_argument("note", nargs="?", default="")
    p.set_defaults(func=cmd_contact)
    p = sub.add_parser("crosslink", help=cmd_crosslink.__doc__)
    p.add_argument("link", help="a [crosslink.<name>] link of the run's scenario")
    p.add_argument("state", choices=CROSSLINK_MODES)
    p.add_argument("note", nargs="?", default="")
    p.set_defaults(func=cmd_crosslink)
    p = sub.add_parser("delay", help=cmd_delay.__doc__)
    p.add_argument("vehicle", help="a spacecraft name, or 'all'")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--fixed", type=float, help="one-way delay in seconds, for any range")
    how.add_argument("--scale", type=float, help="light time multiplier; 0 turns the delay off")
    p.set_defaults(func=cmd_delay)
    p = sub.add_parser("resync", help=cmd_resync.__doc__)
    p.add_argument("vehicle", help="a spacecraft name, or 'all'")
    p.set_defaults(func=cmd_resync)
    return ap


def main(argv: list[str]) -> int:
    """Run one client verb."""
    args = _parser().parse_args(argv)
    client = Client(os.environ.get("ORRERY_CONTROL_URL", "http://localhost:8400"))
    client.run_id = args.chosen_run
    try:
        return int(args.func(client, args))
    except CliError as exc:
        print(f"control: {exc}", file=sys.stderr)
        return 2
