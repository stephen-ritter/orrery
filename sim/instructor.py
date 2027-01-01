"""The world's instructor commands: faults, clears, link modes, notes, uplinks, pointing, burns.

Registered on the run-control channel (``sim/run_control.py``), so each applies at a tick
boundary and is logged with its tick, whether the instructor sent it or the scenario's
``[[events]]`` timeline did. Hardware faults change the world; an ``app_kill`` deletes a
cFS app and a ``memory_upset`` flips a bit of a table through the vehicle's simulation link; a
``processor_reset`` or ``power_on_reset``
is logged here and carried out by control, which owns the flight computers. Each tick the
world times every flight computer's watchdog, and an expired one logs a processor reset
with source ``watchdog``. ``schedule`` adds a plan's burns to the timeline (``sim/predict.py``)
and ``withdraw`` drops those not yet fired; a ``correct`` among them is sized when it is due
(``sim/corrections.py``). ``decision`` logs a go or no-go, and ``abort`` drops every plan's
burns, stops the one in progress and flies a retreat (``sim/approach.py``). ``later`` sets an
instructor's command for a later time and ``cancel`` drops one that has not fired.
"""

from __future__ import annotations

import math
import socket
import struct
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from sim import ground_commands
from sim.faults import (
    RESETS,
    Catalogue,
    check_cancel,
    check_clear,
    check_crosslink,
    check_delay,
    check_fault,
    check_frame,
    check_later,
    check_link,
    check_note,
    check_pointing,
    check_resync,
    check_uplink,
)
from sim.forge_scenario.common import ForgeError
from sim.pointing_modes import PointingError, by_name, set_pointing_payload
from sim.run_control import Refused, RunControl
from sim.scenario_events import ScenarioEvent, Timeline, check

if TYPE_CHECKING:
    from sim.forge_scenario.body import ForgeBody
    from sim.lockstep import LockstepDriver

#: World-to-flight-software topic that deletes one cFS app (bsk_link).
TOPIC_SIM_FAULT = b"SIM_FAULT"
#: ``SIM_FAULT`` payload: the app name, NUL-padded to cFE's API name length.
SIM_FAULT_NAME_BYTES = 20
#: World-to-flight-software topic that flips one bit of a table (bsk_link).
TOPIC_SIM_UPSET = b"SIM_UPSET"
#: ``SIM_UPSET`` payload: table name (cFE's full table name length), byte offset and bit.
SIM_UPSET = struct.Struct("<40sIB3x")
#: ``FCS_CMD`` BurnStopCmd: closes the burn in progress.
FC_BURN_STOP = 3
#: Simulated seconds between status lines for a spacecraft with active faults.
WATCH_S = 10.0


class GroundSession:
    """A scripted ground client on one spacecraft's uplink port; the station numbers its frames."""

    def __init__(self, host: str, port: int) -> None:
        """Dial nothing until the first command."""
        self.host = host
        self.port = port
        self.sock: socket.socket | None = None
        self.sent = 0

    def send(self, packet: bytes) -> int:
        """Send one unnumbered command frame; return how many this session has sent."""
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.sendall(packet)
        self.sent += 1
        return self.sent

    def close(self) -> None:
        """Hang up."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def _command(msgid: int, fc: int, payload: bytes = b"") -> bytes:
    from sim.ground_probe import build_cmd

    return build_cmd(msgid, fc, payload)


class Instructor:
    """Applies instructor commands to a world's spacecraft and runs its scenario timeline."""

    def __init__(
        self,
        bodies: list[ForgeBody],
        driver: LockstepDriver,
        events: list[ScenarioEvent],
        uplinks: dict[str, tuple[str, int]] | None = None,
    ) -> None:
        """Check ``events`` against ``bodies`` (channel order); refuse a scenario that misnames.

        ``uplinks`` maps a spacecraft to its ground uplink (host, port), for ``uplink``.
        """
        self.bodies = bodies
        self.driver = driver
        self.index = {body.name: i for i, body in enumerate(bodies)}
        self.found: Catalogue = {body.name: body.components for body in bodies}
        problems = check(events, self.found)
        for i, event in enumerate(events):
            if event.when is not None and event.when.vehicle in self.index:
                body = bodies[self.index[event.when.vehicle]]
                if self.measure(body.name, event.when.quantity) is None:
                    problems.append((i, f"{body.name} has no {event.when.field} to test"))
            link = getattr(event.action, "link", None)
            if link is not None and link not in driver.crosslink_modes:
                problems.append((i, f"no crosslink {link!r} in this scenario"))
        if problems:
            raise ForgeError(
                "[[events]]: " + "; ".join(f"event {i + 1}: {message}" for i, message in problems)
            )
        self.timeline = Timeline(events)
        self.uplinks = uplinks or {}
        self.sessions: dict[str, GroundSession] = {}
        self._watch_next = 0.0
        self.control: RunControl | None = None
        #: ``retreats(vehicle)``: the burn an abort flies, or None without approach rules.
        self.retreats: Callable[[str], dict[str, Any]] | None = None
        #: ``corrections(order)``: the Δv of a correction due now (``sim/corrections.py``).
        self.corrections: Callable[[dict[str, Any]], dict[str, Any]] | None = None

    def attach(self, control: RunControl) -> None:
        """Register the instructor commands and the timeline on ``control``."""
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "fault": self._fault,
            "clear": self._clear,
            "link": self._link,
            "crosslink": self._crosslink,
            "delay": self._delay,
            "resync": self._resync,
            "note": self._note,
            "uplink": self._uplink,
            "frame": self._frame,
            "pointing": self._pointing,
            "burn": self._burn,
            "correct": self._correct,
            "schedule": self._schedule,
            "withdraw": self._withdraw,
            "decision": self._decision,
            "abort": self._abort,
            "later": self._later,
            "cancel": self._cancel,
        }
        for kind, handler in handlers.items():
            control.register(kind, handler)
        control.timeline = self.timeline
        control.measure = self.measure
        self.control = control
        self.driver.tick_listeners.append(self._tick)

    def close(self) -> None:
        """Hang up every scripted ground session."""
        for session in self.sessions.values():
            session.close()

    # ---- conditions ------------------------------------------------------------------

    def measure(self, vehicle: str, field: str) -> float | None:
        """Return the quantity a timeline condition tests, or None when the vehicle lacks it."""
        body = self.bodies[self.index[vehicle]]
        if field == "rate_dps":
            return math.degrees(body.rate_norm())
        if field == "wheel_speed_rads":
            speeds = body.wheel_speeds
            return None if speeds is None else float(np.max(np.abs(speeds)))
        if field == "battery_fraction":
            return body.battery_fraction()
        if field == "fuel_kg":
            return body.fuel_remaining_kg()
        if field.startswith("range_m:"):
            other = self.bodies[self.index[field.partition(":")[2]]]
            return float(np.linalg.norm(body.place_N - other.place_N))
        return None

    # ---- handlers --------------------------------------------------------------------

    def _fault(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_fault, command)
        body = self.bodies[self.index[cmd["vehicle"]]]
        if cmd["component"] == "fsw":
            if cmd["fault"] in RESETS:
                return {"route": "fsw", "reset": RESETS[cmd["fault"]]}
            if cmd["fault"] == "memory_upset":
                self._upset(self.index[cmd["vehicle"]], cmd["table"], cmd["offset"], cmd["bit"])
                return {"route": "onboard"}
            self._kill_app(self.index[cmd["vehicle"]], cmd["app"])
            return {"route": "onboard"}
        result = body.inject_fault(cmd["component"], cmd["fault"], cmd.get("value"))
        return {k: v for k, v in result.items() if k not in ("vehicle", "component", "fault")}

    def _clear(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_clear, command)
        body = self.bodies[self.index[cmd["vehicle"]]]
        result = body.clear_fault(cmd["component"], cmd.get("fault"))
        return {k: v for k, v in result.items() if k not in ("vehicle", "component")}

    def _link(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_link, command)
        names = list(self.index) if cmd["vehicle"] == "all" else [cmd["vehicle"]]
        for name in names:
            self.driver.set_link_mode(self.index[name], cmd["mode"])
        return {"vehicles": names}

    def _crosslink(self, command: dict[str, Any]) -> dict[str, Any]:
        try:
            cmd = check_crosslink(command)
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        self._known_crosslink(cmd["link"])
        self.driver.crosslink_modes[cmd["link"]] = cmd["mode"]
        return {"link": cmd["link"], "mode": cmd["mode"]}

    def _known_crosslink(self, link: str) -> None:
        modes = self.driver.crosslink_modes
        if link not in modes:
            known = ", ".join(modes) or "none"
            raise Refused(f"this scenario has no crosslink {link!r}; it has {known}")

    def _delay(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_delay, command)
        names = list(self.index) if cmd["vehicle"] == "all" else [cmd["vehicle"]]
        scale, fixed = float(cmd.get("scale", 1.0)), float(cmd.get("fixed_s", -1.0))
        for name in names:
            self.driver.set_link_delay(self.index[name], scale, fixed)
        return {"vehicles": names}

    def _resync(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_resync, command)
        names = list(self.index) if cmd["vehicle"] == "all" else [cmd["vehicle"]]
        marks = {name: self.driver.uplink_mark(self.index[name]) for name in names}
        orders = {name: self.driver.request_resync(self.index[name]) for name in names}
        # The resync reaches the spacecraft before the next tick, as an uplink does.
        for name in names:
            self.driver.await_uplink(self.index[name], marks[name])
        return {"vehicles": names, "resyncs": orders}

    def _note(self, command: dict[str, Any]) -> dict[str, Any]:
        self._checked(lambda c, _found: check_note(c), command)
        return {}

    def _later(self, command: dict[str, Any]) -> dict[str, Any]:
        """Set a command for a later time, refusing now what would be refused then."""
        cmd = self._checked(check_later, command)
        action = cmd["action"]
        elapsed = self.control.elapsed_s if self.control is not None else 0.0
        at = cmd["at"] if "at" in cmd else elapsed + cmd["in_s"]
        if at <= elapsed:
            raise Refused(f"{at:g} s has passed; the run is at {elapsed:g} s")
        if action["kind"] == "uplink":
            self._uplink_packet(action)
        elif action["kind"] == "pointing":
            self._pointing_packet(action)
        elif action["kind"] == "crosslink":
            self._known_crosslink(action["link"])
        if action["kind"] in ("uplink", "frame", "pointing"):
            self._needs_uplink(action["vehicle"])
        entry = self.timeline.queue(at, action)
        return {"id": entry.id, "at": at}

    def _cancel(self, command: dict[str, Any]) -> dict[str, Any]:
        """Drop a command set for later that has not fired."""
        cmd = self._checked(lambda c, _found: check_cancel(c), command)
        if not self.timeline.cancel(cmd["id"]):
            raise Refused(f"no command {cmd['id']!r} is waiting")
        return {}

    def _uplink(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_uplink, command)
        return self._send(cmd["vehicle"], self._uplink_packet(cmd))

    @staticmethod
    def _uplink_packet(cmd: dict[str, Any]) -> bytes:
        """The command packet of a checked ``uplink``."""
        try:
            packet, payload = ground_commands.encode(cmd["packet"], cmd["fc"], cmd.get("args", {}))
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        return _command(packet.msgid, cmd["fc"], payload)

    def _frame(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_frame, command)
        return self._send(cmd["vehicle"], bytes.fromhex(cmd["data"]))

    def _pointing(self, command: dict[str, Any]) -> dict[str, Any]:
        cmd = self._checked(check_pointing, command)
        frame, mode_id, values = self._pointing_packet(cmd)
        return {**self._send(cmd["vehicle"], frame), "mode_id": mode_id, "values": values}

    def _pointing_packet(self, cmd: dict[str, Any]) -> tuple[bytes, int, list[float]]:
        """The command packet of a checked ``pointing``, its mode id and parameter values."""
        body = self.bodies[self.index[cmd["vehicle"]]]
        if not body.has_sim_guidance:
            raise Refused(f"{body.name} declares no [[spacecraft.fsw.modes]]")
        try:
            mode = by_name(body.pointing_catalogue, cmd["mode"])
            values = mode.pack(cmd.get("params", {}), [b.name for b in self.bodies])
        except PointingError as exc:
            raise Refused(f"{body.name}: {exc}") from exc
        packet = ground_commands.packets()["FCS_SET_POINTING"]
        payload = set_pointing_payload(mode.id, values)
        return _command(packet.msgid, 0, payload), mode.id, values

    def _burn(self, command: dict[str, Any]) -> dict[str, Any]:
        """Arm propulsion and command a burn that gives ``dv_N`` at the vehicle's attitude now.

        ``mass_kg`` and ``thrust_scale`` are the ground's numbers, which size its duration.
        """
        vehicle = command.get("vehicle")
        if vehicle not in self.index:
            raise Refused(f"no spacecraft {vehicle!r}; this scenario has {', '.join(self.index)}")
        dv = command.get("dv_N")
        if not isinstance(dv, list) or len(dv) != 3:
            raise Refused("a burn's dv_N is three numbers [m/s]")
        cap = float(command.get("max_force_n", math.inf))
        longest = float(command.get("max_duration_s", math.inf))
        try:
            force, duration, axis = self.bodies[self.index[vehicle]].burn_order(
                np.asarray(dv, dtype=float),
                cap,
                command.get("mass_kg"),
                float(command.get("thrust_scale", 1.0)),
            )
        except ForgeError as exc:
            raise Refused(str(exc)) from exc
        if duration > longest:
            raise Refused(
                f"{vehicle}'s burn needs {duration:.1f} s at {force:.2f} N; "
                f"FCS accepts at most {longest:.0f} s"
            )
        arm = self._uplink({"kind": "uplink", "vehicle": vehicle, "packet": "FCS_CMD", "fc": 8})
        burn = self._uplink(
            {
                "kind": "uplink",
                "vehicle": vehicle,
                "packet": "FCS_BURN",
                "args": {"ForceN": force, "DurationS": duration, "AxisB": axis},
            }
        )
        return {
            "force_n": force,
            "duration_s": duration,
            "axis_B": axis,
            "sent": [arm.get("sent"), burn.get("sent")],
        }

    def _correct(self, command: dict[str, Any]) -> dict[str, Any]:
        """Size a correction from what the ground knows now and command it, or say why not.

        One that stands for a planned burn is flown by its ``dv_N`` when it cannot be sized.
        """
        if self.corrections is None:
            raise Refused("this world sizes no corrections")
        try:
            found = self.corrections(command)
        except ValueError as exc:
            if command.get("role") == "correction":
                raise Refused(str(exc)) from exc
            planned = float(np.linalg.norm(command["dv_N"]))
            found = {"dv_N": command["dv_N"], "size_mps": planned, "problem": str(exc)}
        if found["dv_N"] is None:
            return found
        return {**found, **self._burn({**command, "dv_N": found["dv_N"]})}

    def _schedule(self, command: dict[str, Any]) -> dict[str, Any]:
        """Add a plan's burns to the timeline, each at its simulated second from the start."""
        tag = command.get("plan")
        burns = command.get("burns")
        if not isinstance(tag, str) or not tag:
            raise Refused("a schedule names its plan")
        if not isinstance(burns, list):
            raise Refused("a schedule carries its burns")
        if any(s.tag == tag and not s.fired for s in self.timeline.scheduled):
            raise Refused(f"{tag} is already scheduled")
        now = self.bodies[0].sim_time_s
        for n, burn in enumerate(burns, start=1):
            if burn.get("kind", "burn") not in ("burn", "correct"):
                raise Refused(f"burn {n}: a plan does not hold {burn['kind']!r}")
            if burn.get("vehicle") not in self.index:
                raise Refused(f"burn {n}: no spacecraft {burn.get('vehicle')!r}")
            if not self.bodies[self.index[burn["vehicle"]]].has_thrusters:
                raise Refused(f"burn {n}: {burn['vehicle']} has no thrusters")
            if float(burn.get("at", -1.0)) <= now:
                raise Refused(f"burn {n} is due at or before the run's time now")
        for burn in burns:
            order = {k: v for k, v in burn.items() if k != "at"}
            self.timeline.schedule(tag, float(burn["at"]), {"kind": "burn", **order})
        return {"plan": tag, "burns": len(burns)}

    def _withdraw(self, command: dict[str, Any]) -> dict[str, Any]:
        """Drop a plan's burns that have not fired."""
        tag = command.get("plan")
        if not isinstance(tag, str) or not tag:
            raise Refused("a withdrawal names its plan")
        return {"plan": tag, "withdrawn": self.timeline.withdraw(tag)}

    def _decision(self, command: dict[str, Any]) -> dict[str, Any]:
        """Log the call made at a plan's hold point; control sends or drops the burns after it."""
        if command.get("call") not in ("go", "no-go"):
            raise Refused("a decision is go or no-go")
        if not isinstance(command.get("plan"), str) or type(command.get("goal")) is not int:
            raise Refused("a decision names its plan and goal")
        return {}

    def _abort(self, command: dict[str, Any]) -> dict[str, Any]:
        """Drop every plan's burns, stop the vehicle's burn and fly its retreat from here.

        The burns are dropped and stopped even where no retreat is found.
        """
        vehicle = command.get("vehicle")
        if vehicle not in self.index:
            raise Refused(f"no spacecraft {vehicle!r}; this scenario has {', '.join(self.index)}")
        tags = {s.tag for s in self.timeline.scheduled if not s.fired}
        dropped = sum(self.timeline.withdraw(tag) for tag in tags)
        stop = {"kind": "uplink", "vehicle": vehicle, "packet": "FCS_CMD", "fc": FC_BURN_STOP}
        stopped = self.bodies[self.index[vehicle]].burning
        if stopped:
            self._uplink(stop)
        done = {"dropped": dropped, "stopped": stopped}
        if self.retreats is None:
            return {**done, "retreat": None, "problem": "this scenario has no approach rules"}
        try:
            retreat = self.retreats(vehicle)
            if retreat["dv_N"] is not None:
                limits = {k: command[k] for k in ("max_force_n", "max_duration_s") if k in command}
                order = {"kind": "burn", "vehicle": vehicle, "dv_N": retreat["dv_N"], **limits}
                retreat = {**retreat, **self._burn(order)}
        except ValueError as exc:
            return {**done, "retreat": None, "problem": str(exc)}
        return {**done, "retreat": retreat, "problem": None}

    def _send(self, vehicle: str, frame: bytes) -> dict[str, Any]:
        """Uplink one command through ``vehicle``'s ground station, which numbers it.

        The result names the frame, so a repeat of the run can tell it in the command record.
        """
        self._needs_uplink(vehicle)
        session = self.sessions.get(vehicle)
        if session is None:
            session = self.sessions[vehicle] = GroundSession(*self.uplinks[vehicle])
        mark = self.driver.uplink_mark(self.index[vehicle])
        try:
            sent = session.send(frame)
        except OSError as exc:
            session.close()
            raise Refused(f"the ground link of {vehicle} refused the uplink: {exc}") from exc
        # The command is in flight or on the bus before the next tick, so the run repeats.
        self.driver.await_uplink(self.index[vehicle], mark)
        return {"sent": sent, "frame": frame.hex()}

    def _needs_uplink(self, vehicle: str) -> None:
        if vehicle not in self.uplinks:
            raise Refused(f"{vehicle} has no ground link in this world")

    def _checked(
        self,
        checker: Callable[[dict[str, Any], Catalogue], dict[str, Any]],
        command: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return checker(command, self.found)
        except ValueError as exc:
            raise Refused(str(exc)) from exc

    def _kill_app(self, index: int, app: str) -> None:
        """Ask the spacecraft's bsk_link to delete ``app``; cFE names it in capitals."""
        sockets = self.driver.channels[index].sockets
        if not sockets:
            raise Refused(f"{self.bodies[index].name} has no flight software link in this world")
        name = app.upper().encode("ascii")[:SIM_FAULT_NAME_BYTES].ljust(SIM_FAULT_NAME_BYTES, b"\0")
        sockets["sensor"].send_multipart([TOPIC_SIM_FAULT, name])

    def _upset(self, index: int, table: str, offset: int, bit: int) -> None:
        """Ask the spacecraft's bsk_link to flip ``bit`` of byte ``offset`` of ``table``."""
        sockets = self.driver.channels[index].sockets
        if not sockets:
            raise Refused(f"{self.bodies[index].name} has no flight software link in this world")
        payload = SIM_UPSET.pack(table.encode("ascii"), offset, bit)
        sockets["sensor"].send_multipart([TOPIC_SIM_UPSET, payload])

    def _watchdog_reset(self, vehicle: str, sim_time_s: float) -> None:
        """Log an expired watchdog's processor reset for control to carry out."""
        command = {
            "kind": "fault",
            "vehicle": vehicle,
            "component": "fsw",
            "fault": "processor_reset",
        }
        print(f"{vehicle}: watchdog expired at sim {sim_time_s:.1f} s: processor reset", flush=True)
        if self.control is not None:
            self.control.apply(command, self.driver.frame, sim_time_s, source="watchdog")

    # ---- every tick ------------------------------------------------------------------

    def _tick(self, sim_time_s: float) -> None:
        """Fire stuck thrusters, expire watchdogs and, every ``WATCH_S``, log faulted craft."""
        for body in self.bodies:
            body.fire_stuck_thrusters()
        for index, body in enumerate(self.bodies):
            if self.driver.channels[index].watchdog.expires(sim_time_s):
                self._watchdog_reset(body.name, sim_time_s)
        if sim_time_s + 1e-9 < self._watch_next:
            return
        self._watch_next = sim_time_s + WATCH_S
        for body in self.bodies:
            active = body.active_faults
            if not active:
                continue
            faults = ", ".join(f"{c} {'+'.join(f)}" for c, f in sorted(active.items()))
            speeds = body.wheel_speeds
            wheels = (
                ""
                if speeds is None
                else " wheels [" + " ".join(f"{s:+.1f}" for s in speeds) + "] rad/s"
            )
            charge = body.battery_charge()
            battery = "" if charge is None else f" battery {charge[0]:.0f}/{charge[1]:.0f} J"
            fuel_kg = body.fuel_remaining_kg()
            fuel = "" if fuel_kg is None else f" fuel {fuel_kg * 1e3:.3f} g"
            print(
                f"fault watch t={sim_time_s:.1f} s {body.name}: {faults};"
                f" |omega| {body.rate_norm():.5f} rad/s{wheels}{battery}{fuel}",
                flush=True,
            )
