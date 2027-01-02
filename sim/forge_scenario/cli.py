"""Command line: run a scenario TOML as one vehicle or a fleet and report the outcome."""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from sim.detumble_scenario import CONVERGENCE_RATIO
from sim.fleet import add_link_args, resolve_endpoints, scenario_spacecraft, scenario_vehicles
from sim.forge_scenario.common import DEFAULT_SCENARIO
from sim.forge_scenario.equipment import announce_equipment_injections, resolve_equipment_knobs
from sim.forge_scenario.world import ForgeFleet, ForgeScenario
from sim.lockstep import (
    ACK_TIMEOUT_S,
    LockStalled,
    bind_link,
    connect_link_state,
    install_stop_handlers,
    trajectory_sha256,
)
from sim.parts import REPO
from sim.run_control import RunControl
from sim.samples import SampleRecorder
from sim.viz_record import write_manifest

if TYPE_CHECKING:
    from sim.instructor import Instructor

DESCRIPTION = "A bskforge TOML simulation driven by the orrery lockstep loop."

#: Present at the repo root, this file makes a run print the series each digest hashes.
RATE_DUMP = REPO / ".rate-dump"


def _parser() -> argparse.ArgumentParser:
    """Return the command-line parser."""
    ap = argparse.ArgumentParser(prog="forge_scenario", description=DESCRIPTION)
    ap.add_argument("--scenario", default=str(DEFAULT_SCENARIO), help="bskforge TOML path")
    ap.add_argument(
        "--duration",
        type=float,
        default=120.0,
        help="sim seconds to run; inf = perpetual (stop with Ctrl-C/SIGTERM at a boundary)",
    )
    ap.add_argument(
        "--control-period",
        type=float,
        default=None,
        help="override; must match the scenario's [simulation.dt] fsw (default: the TOML)",
    )
    ap.add_argument(
        "--port-base",
        type=int,
        default=0,
        help="fleet only: shift every derived port slot (two scenario fleets "
        "on one box; block ORDER and names are untouched)",
    )
    ap.add_argument(
        "--zmq",
        action="store_true",
        help="lockstep link: publish EDS frames, own the torque to fcs, check on step acks",
    )
    ap.add_argument(
        "--pace",
        nargs="?",
        type=float,
        const=1.0,
        default=0.0,
        metavar="RATE",
        help=(
            "align sim seconds to wall seconds (human watch mode; the check stays in force). "
            "An optional RATE runs the world at that many sim seconds per wall second: bare "
            "--pace means 1x, --pace 4 means four. Only sleeping is available, so a RATE above "
            "the sustained round-trip ceiling runs flat-out and says so in the pace line."
        ),
    )
    ap.add_argument("--ack-timeout", type=float, default=ACK_TIMEOUT_S, help="check timeout [s]")
    ap.add_argument(
        "--equipment-declare",
        action="append",
        default=[],
        metavar="PART",
        help="claim a part this vehicle does NOT declare (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-hide",
        action="append",
        default=[],
        metavar="PART",
        help="conceal a part this vehicle DOES declare (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-declare-id",
        action="append",
        default=[],
        metavar="ROW=ID",
        help="claim an instance id the vehicle does not carry (acceptance injection)",
    )
    ap.add_argument(
        "--equipment-digest",
        metavar="HEX8",
        help="claim this registry digest instead of the world's own (stale-firmware injection)",
    )
    add_link_args(ap)
    ap.add_argument(
        "--pointing",
        type=str,
        default=None,
        metavar="CHASER:TARGET[:ENGAGE_S]",
        help="fleet worlds only: steer CHASER's -Z boresight onto TARGET from ENGAGE_S "
        "onward (sim/pointing.py; the ground plan's pointing_engage_s is the single source)",
    )
    ap.add_argument(
        "--viz-record",
        type=Path,
        default=None,
        metavar="PATH",
        help="record the world's scene stream to PATH (.bin + .manifest.json sidecar);"
        " a recording world NEEDS the renderer on the socket - boot it first",
    )
    ap.add_argument(
        "--link-host",
        default="",
        metavar="HOST",
        help="host of the link emulators; the transponder follows their instructor mode",
    )
    ap.add_argument(
        "--track",
        type=Path,
        default=None,
        metavar="DIR",
        help="record every spacecraft's truth at every dynamics step into DIR (sim/track.py)",
    )
    ap.add_argument(
        "--control",
        default="",
        metavar="ENDPOINT",
        help="bind the run-control socket here (pause, resume, pace), served between ticks",
    )
    ap.add_argument(
        "--hold",
        action="store_true",
        help="pause after the first tick until --control gets a resume",
    )
    ap.add_argument(
        "--events",
        type=Path,
        default=None,
        metavar="PATH",
        help="append every applied run-control command to PATH as JSON lines",
    )
    ap.add_argument(
        "--devices",
        type=Path,
        default=None,
        metavar="PATH",
        help="write each mission pack device's bus traffic to PATH (sim/pack_devices.py)",
    )
    ap.add_argument(
        "--samples",
        type=Path,
        default=None,
        metavar="PATH",
        help="write each spacecraft's truth and FCS mode at every tick to PATH (sim/samples.py)",
    )
    ap.add_argument(
        "--predictions",
        type=Path,
        default=None,
        metavar="DIR",
        help="serve the snapshot command, writing DIR/<id>/state.json (sim/predict.py)",
    )
    ap.add_argument(
        "--clock-offset",
        type=float,
        default=0.0,
        help="start the timecodes at this origin (labels only; physics integrates "
        "from 0). Fire monitor: ~2.59e6 makes a 30-day ATS tag ordinary",
    )
    ap.add_argument("--quiet", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the bskforge-built scenario(s) and report whether they damped out."""
    ap = _parser()
    args = ap.parse_args(argv)
    try:
        args.equipment_override, args.equipment_id_inject, args.equipment_digest = (
            resolve_equipment_knobs(
                args.equipment_declare,
                args.equipment_hide,
                args.equipment_digest,
                args.equipment_declare_id,
            )
        )
    except ValueError as exc:
        ap.error(str(exc))
    if args.viz_record is not None:
        # Printed before init, which blocks until the renderer connects.
        print(
            f"recording ordered: {args.viz_record} - the renderer on the viz socket"
            " is this mode's peer; the render service starts it for runs with cameras",
            flush=True,
        )

    names = scenario_spacecraft(args.scenario)
    if args.pointing is not None:
        try:
            args.pointing_spec = _parse_pointing(args.pointing)
        except ValueError as exc:
            ap.error(str(exc))
        if len(names) == 1:
            ap.error("--pointing is a fleet option; a single vehicle has nothing to stare at")
    else:
        args.pointing_spec = None
    if len(names) > 1:
        if args.instance != 0 or args.sensor_endpoint or args.cmd_endpoint or args.truth_endpoint:
            ap.error(
                "--instance/--*-endpoint apply to single-vehicle scenarios only; "
                f"a fleet derives every block from the scenario ({', '.join(names)})"
            )
        return _main_fleet(args)
    if args.port_base:
        ap.error("--port-base is a fleet option; a single vehicle uses --instance")
    return _main_single(args)


def _parse_pointing(spec: str) -> tuple[str, str, float]:
    """Parse ``CHASER:TARGET[:ENGAGE_S]``; ENGAGE_S defaults to 0.0 (from the start)."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or not all(parts[:2]):
        raise ValueError(f"--pointing wants CHASER:TARGET[:ENGAGE_S], got {spec!r}")
    try:
        engage = float(parts[2]) if len(parts) == 3 else 0.0
    except ValueError as exc:
        raise ValueError(f"--pointing engage second is not a number: {parts[2]!r}") from exc
    return parts[0], parts[1], engage


def _pace_line(world: Any) -> None:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Print the lockstep driver's pace report, if any."""
    driver = getattr(world, "driver", None)
    report = driver.pace_report() if driver is not None else None
    if report:
        print(report, flush=True)


def _stamp_recording(world: Any, args: argparse.Namespace, completed: bool) -> None:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Write the recording's manifest after close; a stalled run gets ``completed=false``."""
    recording = getattr(world, "viz_recording", None)
    if recording is None:
        return
    duration = float(args.duration)
    side = write_manifest(
        recording, args.scenario, duration if math.isfinite(duration) else None, completed
    )
    if not args.quiet:
        print(f"recording = {recording} (+ {side.name})", flush=True)


def _attach_track(world: Any, args: argparse.Namespace) -> None:  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    """Start the flight track when ``--track`` names a file."""
    if args.track is None:
        return
    world.attach_track(args.track)
    if not args.quiet:
        print(f"track = {args.track} at every dynamics step", flush=True)


def _retreats(world: Any, scenario: Path) -> Callable[[str], dict[str, Any]] | None:  # noqa: ANN401
    """Return what an abort asks for its burn, or None for a scenario without approach rules."""
    from sim.approach import pairs, retreat
    from sim.predict import capture
    from sim.scenario_events import load_document

    document = load_document(scenario)
    if not pairs(document):
        return None

    def find(vehicle: str) -> dict[str, Any]:
        states = {
            v.name: np.array([*v.r_N, *v.v_N, *v.sigma_BN], dtype=float)
            for v in capture(world).vehicles
        }
        return retreat(document, states, vehicle)

    return find


def _corrections(
    world: Any,  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    scenario: Path,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Return what sizes a correction due now, from what the ground knows of the world."""
    from sim.corrections import CorrectionError, Corrector
    from sim.ground_model import sensing
    from sim.predict import capture
    from sim.scenario_events import load_document

    sensors = sensing(world.config.spacecraft)
    corrector = Corrector(load_document(scenario), sensors)

    def size(order: dict[str, Any]) -> dict[str, Any]:
        now = capture(world)
        corrector.sensors = now.sensors(sensors)
        known, sources = now.estimated(corrector.model)
        for name in (order["vehicle"], order["around"]):
            if sources[name]["orbit"] == "truth":
                raise CorrectionError(f"the ground has no estimate of {name}'s orbit")
        states = {
            v.name: np.array([*v.r_N, *v.v_N, *v.sigma_BN], dtype=float) for v in known.vehicles
        }
        return corrector.size(order, states, known.elapsed_s)

    return size


def _attach_control(
    world: Any,  # noqa: ANN401 - ForgeScenario or ForgeFleet, duck-typed
    args: argparse.Namespace,
    uplinks: dict[str, int],
) -> tuple[RunControl | None, Instructor]:
    """Check the scenario's ``[[events]]`` and, when ``--control`` names one, serve run control.

    Without ``--control`` the timeline runs, on a control channel with no socket.
    ``uplinks`` maps each spacecraft to its ground uplink port on ``--link-host``.
    """
    from sim.instructor import Instructor

    instructor = Instructor(
        world.track_bodies(),
        world.driver,
        world.events,
        {name: (args.link_host, port) for name, port in uplinks.items()} if args.link_host else {},
    )
    control = RunControl(args.control or None, args.events)
    world.driver.attach_control(control, hold=args.hold and bool(args.control))
    instructor.attach(control)
    if args.predictions is not None:
        from sim.predict import register

        register(control, world, args.predictions)
    instructor.retreats = _retreats(world, Path(args.scenario))
    instructor.corrections = _corrections(world, Path(args.scenario))
    if args.devices is not None and world.devices:
        world.record_device_trace(args.devices)
    if args.samples is not None:
        driver = world.driver
        recorder = SampleRecorder(
            args.samples,
            world.track_bodies(),
            lambda: [ch.fcs_mode for ch in driver.channels],
            driver.time_origin_s,
        )
        driver.tick_listeners.append(recorder.tick)
    if not args.quiet:
        if args.control:
            print(f"run control on {args.control}", flush=True)
        if world.events:
            print(f"scenario timeline: {len(world.events)} event(s)", flush=True)
    return control, instructor


def _dump_rates(name: str, history: list[tuple[float, float]]) -> None:
    """Print the series a trajectory digest hashes when ``RATE_DUMP`` exists, for diffing runs."""
    if RATE_DUMP.exists():
        for tick_time, rate in history:
            print(f"RATESERIES {name} {tick_time:.6f} {rate!r}")


def _main_fleet(args: argparse.Namespace) -> int:
    """Run a multi-vehicle scenario with ports derived per spacecraft block."""
    vehicles = scenario_vehicles(args.scenario, port_base=args.port_base)

    fleet = ForgeFleet(
        args.scenario,
        control_period_s=args.control_period,
        clock_offset_s=args.clock_offset,
        equipment_override=args.equipment_override or None,
        equipment_digest=args.equipment_digest,
        equipment_declare_ids=args.equipment_id_inject or None,
        lockstep=args.zmq,
        ack_timeout_s=args.ack_timeout,
        pace=args.pace,
        port_base=args.port_base,
        viz_record=args.viz_record,
        pointing=args.pointing_spec,
    )
    if args.zmq:
        socket_sets = [
            bind_link(
                v.ports.sensor_endpoint,
                v.ports.link_cmd_endpoint,
                v.ports.truth_endpoint,
                v.ports.echo_endpoint,
            )
            for v in vehicles
        ]
        if args.link_host:
            for v, sockets in zip(vehicles, socket_sets, strict=True):
                sockets["link"] = connect_link_state(f"tcp://{args.link_host}:{v.ports.link_state}")
        fleet.attach_links(socket_sets)
        fleet.flush_link()

    start_rates = fleet.rate_norms()
    if not args.quiet:
        mode = "lockstep fleet" if args.zmq else "standalone fleet"
        print(f"scenario = {args.scenario}, world = {len(vehicles)} vehicles, {mode}")
        for v in vehicles:
            print(
                f"vehicle {v.name}: instance {v.instance} downlink :{v.ports.downlink}/"
                f":{v.ports.uplink} sensor={v.ports.sensor} link_cmd={v.ports.link_cmd} "
                f"truth={v.ports.truth} echo={v.ports.echo} target={v.cosmos_target}"
            )
        print(
            "initial |omega| = "
            + ", ".join(f"{n}={r:.6f}" for n, r in start_rates.items())
            + f", running {args.duration:.0f} s"
        )

    announce_equipment_injections(args, args.quiet)
    _attach_track(fleet, args)
    install_stop_handlers(fleet.driver)
    control, instructor = _attach_control(fleet, args, {v.name: v.ports.uplink for v in vehicles})
    try:
        # run_to takes labeled time, so add the clock offset to the elapsed duration.
        fleet.run_to(args.clock_offset + args.duration)
    except LockStalled as exc:
        print(f"LOCKSTEP STALL: {exc}", flush=True)
        fleet.close()
        _stamp_recording(fleet, args, completed=False)
        return 2
    finally:
        instructor.close()
        if control is not None:
            control.close()
    if fleet.driver.stop_requested and not args.quiet:
        print(f"perpetual: stopped on request at sim time {fleet.sim_time_s:.0f} s", flush=True)

    final_rates = fleet.rate_norms()
    fleet.close()
    _stamp_recording(fleet, args, completed=True)
    if not args.quiet:
        for name, start in start_rates.items():
            final = final_rates[name]
            ratio = final / start if start else 0.0
            print(f"final   |omega| {name} = {final:.6f} rad/s ({ratio:.3%} of initial)")
    for name in start_rates:
        print(f"{name} trajectory sha256 {trajectory_sha256(fleet.rate_history(name))}")
    for name in start_rates:
        _dump_rates(name, fleet.rate_history(name))
    _pace_line(fleet)
    if args.zmq:
        print(
            f"link: stale={fleet.stale_torques} foreign={fleet.foreign_frames} "
            f"bad={fleet.bad_frames} retransmits={fleet.sensor_retransmits} "
            "(stale/foreign/bad must be 0 in a healthy lockstep run)"
        )
    packs_ok = all(
        [
            _pack_report(b, fleet.packs[b.name], args.zmq)
            for b in fleet.bodies
            if b.name in fleet.packs
        ]
    )
    if not packs_ok:
        print("PACK RUN FAILED", flush=True)
        return 1
    print("FLEET RUN OK", flush=True)
    return 0


def _main_single(args: argparse.Namespace) -> int:
    """Run a single-vehicle scenario."""
    block = resolve_endpoints(args)

    scenario = ForgeScenario(
        args.scenario,
        control_period_s=args.control_period,
        clock_offset_s=args.clock_offset,
        equipment_override=args.equipment_override or None,
        equipment_digest=args.equipment_digest,
        equipment_declare_ids=args.equipment_id_inject or None,
        lockstep=args.zmq,
        ack_timeout_s=args.ack_timeout,
        pace=args.pace,
        viz_record=args.viz_record,
    )
    if args.zmq:
        sockets = bind_link(
            args.sensor_endpoint,
            args.cmd_endpoint,
            args.truth_endpoint,
            args.echo_endpoint,
        )
        if args.link_host:
            sockets["link"] = connect_link_state(f"tcp://{args.link_host}:{block.link_state}")
        scenario.attach_link(sockets)
        scenario.flush_link()

    start_rate = scenario.rate_norm()
    if not args.quiet:
        mode = "lockstep" if args.zmq else "standalone"
        print(f"sim = {args.scenario}, spacecraft = {scenario.name}, {mode}")
        print(
            f"ports: instance {args.instance} "
            f"sensor={block.sensor} cmd={block.link_cmd} truth={block.truth} echo={block.echo}"
        )
        print(f"initial |omega| = {start_rate:.6f} rad/s, running {args.duration:.0f} s")

    announce_equipment_injections(args, args.quiet)
    _attach_track(scenario, args)
    install_stop_handlers(scenario.driver)
    control, instructor = _attach_control(scenario, args, {scenario.name: block.uplink})
    try:
        scenario.run_to(args.clock_offset + args.duration)
    except LockStalled as exc:
        print(f"LOCKSTEP STALL: {exc}", flush=True)
        scenario.close()
        _stamp_recording(scenario, args, completed=False)
        return 2
    finally:
        instructor.close()
        if control is not None:
            control.close()
    if scenario.driver.stop_requested and not args.quiet:
        print(f"perpetual: stopped on request at sim time {scenario.sim_time_s:.0f} s", flush=True)

    final_rate = scenario.rate_norm()
    peak_torque = max(np.linalg.norm(t) for _, t in scenario.torque_history)
    scenario.close()
    _stamp_recording(scenario, args, completed=True)

    ratio = final_rate / start_rate if start_rate else 0.0
    if not args.quiet:
        print(f"final   |omega| = {final_rate:.6f} rad/s ({ratio:.3%} of initial)")
        print(f"ticks = {len(scenario.rate_history)}, peak torque = {peak_torque:.4f} N m")
        _pace_line(scenario)
        if scenario.wheel_speeds is not None:
            print(f"wheel speeds = {np.array2string(scenario.wheel_speeds, precision=1)} rad/s")
        if args.zmq:
            print(
                f"link: stale={scenario.stale_torques} foreign={scenario.foreign_frames} "
                f"bad={scenario.bad_frames} retransmits={scenario.sensor_retransmits} "
                "(stale/foreign/bad must be 0 in a healthy lockstep run)"
            )
    _dump_rates(scenario.name, scenario.rate_history)
    # Parsed by the parity and determinism checks; matches DetumbleScenario's output.
    print(f"trajectory sha256 {trajectory_sha256(scenario.rate_history)}")
    pack = scenario.packs.get(scenario.name)
    if pack is not None:
        clean = scenario.stale_torques == scenario.foreign_frames == scenario.bad_frames == 0
        ok = clean and _pack_report(scenario.body, pack, args.zmq)
        print("PACK RUN OK" if ok else "PACK RUN FAILED", flush=True)
        return 0 if ok else 1
    print("DETUMBLE OK" if ratio < CONVERGENCE_RATIO else "DETUMBLE FAILED", flush=True)
    return 0 if ratio < CONVERGENCE_RATIO else 1


def _pack_report(body: Any, pack: str, lockstep: bool) -> bool:  # noqa: ANN401 - ForgeBody
    """Print what a pack's flight image commanded; True when it commanded and nothing was refused.

    A pack flies its own control law, so its run is judged by its link, not its attitude.
    """
    stats = body.actuator_stats
    refused = {k: v for k, v in stats.items() if k.startswith("refused") and v}
    print(
        f"{body.name} flies {pack}: {stats['frames']} ACTUATORS frames, refused {refused or 'none'}"
    )
    return (stats["frames"] > 0 or not lockstep) and not refused
