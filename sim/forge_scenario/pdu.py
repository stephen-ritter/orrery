"""The simulated power distribution unit: switched loads, the undervoltage cutoff, heaters.

Each ``[pdu.<vehicle>]`` switch carries Basilisk power nodes (their ``powerStatus``) and a
function: an open wheels switch leaves the wheels unpowered (no torque, spin-down under
friction), torquers produce no dipole, a camera keeps its shutter closed, a transponder
leaves the link dark, and a heater stops warming its thermal node. A switch on one of the
scenario's modules writes its ``nodeStatusInMsg``, and the module turns itself off.

Changes apply at tick boundaries only. A switch command stamped with frame F applies at
the boundary after frame F + 1's barrier, so an EPS decision taken on frame F lands on the
same tick whichever barrier carried it. At a boundary the cutoff is judged first: a battery
at zero charge with negative net power opens every non-essential switch; the cutoff
releases once the charge reaches ``cutoff_release`` and the opened switches stay open
until commanded.
"""

from __future__ import annotations

from typing import Any

from Basilisk.architecture import messaging

from sim.eds_link import PduCommand, encode_container
from sim.forge_scenario.common import ForgeError, VehicleBase
from sim.pdu import MAX_SWITCHES, SOURCES, Pdu
from sim.pdu import problems as pdu_problems

#: Switch-state numbers in ``BSK_LINK/PduState`` masks are bit positions by slot.
OFF, ON = 0, 1


class PduMixin(VehicleBase):
    """The ``ForgeBody`` part that owns its PDU switches and applies them to the physics."""

    _power: dict[str, Any] | None
    _cameras: list[Any]
    _faults: dict[str, dict[str, dict[str, Any]]]
    _pdu: Pdu | None = None
    _switch_on: list[bool]
    _tripped: list[bool]
    _switch_nodes: list[list[Any]]
    #: The status message a module reads its switch from, by slot.
    _switch_told: dict[int, Any]
    _switch_subs: list[list[Any]]
    _heater_zone: dict[int, tuple[Any, float, float]]
    _zone_nodes: dict[str, Any]
    _pdu_queue: list[PduCommand]
    _pdu_frame: int
    _undervoltage: bool
    _pdu_stats: dict[str, int]
    _pdu_changes: list[dict[str, Any]]

    def _wire_pdu(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        sc_cfg: Any,  # noqa: ANN401 - bskforge SpacecraftSection
        pdu: Pdu | None,
    ) -> None:
        """Find each switch's power nodes and heated thermal node; refuse what is missing."""
        self._pdu = pdu
        self._switch_on = []
        self._tripped = []
        self._switch_nodes = []
        self._switch_told = {}
        self._switch_subs = []
        self._heater_zone = {}
        self._zone_nodes = {}
        self._pdu_queue = []
        self._pdu_frame = 0
        self._undervoltage = False
        self._pdu_stats = {"applied": 0, "refused": 0, "late": 0, "trips": 0}
        self._pdu_changes = []
        section = sc_cfg.thermal
        for node in section.sensors if section is not None else []:
            self._zone_nodes[node.name] = ctx.modules_by_tag[f"{self.name}_{node.name}"]
        if pdu is None:
            return
        found = pdu_problems(pdu, sc_cfg)
        if found:
            raise ForgeError(found[0])
        tags = ctx.modules_by_tag
        for slot, switch in enumerate(pdu.switch):
            if switch.kind == "housekeeping":
                nodes = [tags[f"{self.name}_hk"]]
            elif switch.kind == "wheels":
                nodes = []
                while (load := tags.get(f"{self.name}_rwp{len(nodes)}")) is not None:
                    nodes.append(load)
            elif switch.module is not None:
                nodes = [tags[f"{self.name}_{switch.module}"]]
                if not hasattr(nodes[0], "nodeStatusInMsg"):
                    raise ForgeError(
                        f"{self.name} switch {switch.name!r}: {switch.module} reads no "
                        "nodeStatusInMsg, so it cannot be switched"
                    )
                self._switch_told[slot] = messaging.DeviceStatusMsg()
                nodes[0].nodeStatusInMsg.subscribeTo(self._switch_told[slot])
            else:
                nodes = [tags[f"{self.name}_dev_{switch.device}"]]
            self._switch_nodes.append(nodes)
            self._switch_subs.append([n.nodePowerOutMsg.addSubscriber() for n in nodes])
            self._switch_on.append(bool(switch.initially_on))
            self._tripped.append(False)
            if switch.kind == "heater":
                assert switch.zone is not None
                node = self._zone_nodes[switch.zone]
                watts = -float(nodes[0].nodePowerOut)
                self._heater_zone[slot] = (node, float(node.sensorPowerDraw), watts)
        self._push_switches()
        print(
            f"{self.name}: PDU with {len(pdu.switch)} switches "
            f"({', '.join(f'{s.name}={s.kind}' for s in pdu.switch)}); "
            f"undervoltage cutoff releases at {pdu.cutoff_release:.0%} charge",
            flush=True,
        )

    # ---- queries ---------------------------------------------------------------------

    @property
    def has_pdu(self) -> bool:
        """Whether the scenario declares ``[pdu.<vehicle>]`` for this vehicle."""
        return self._pdu is not None

    def powered(self, kind: str) -> bool:
        """Whether the switch of ``kind`` is closed; True without a PDU or such a switch."""
        if self._pdu is None:
            return True
        for slot, switch in enumerate(self._pdu.switch):
            if switch.kind == kind:
                return self._switch_on[slot]
        return True

    @property
    def undervoltage(self) -> bool:
        """Whether the undervoltage cutoff is holding the non-essential switches open."""
        return self._undervoltage

    def switch_states(self) -> dict[str, bool]:
        """Each switch's position by name."""
        if self._pdu is None:
            return {}
        return dict(zip(self._pdu.names, self._switch_on, strict=True))

    def zone_temperatures(self) -> dict[str, float]:
        """Each body-mounted thermal node's true temperature [deg C] by node name."""
        return {
            name: float(node.temperatureOutMsg.read().temperature)
            for name, node in self._zone_nodes.items()
        }

    def _switch_power_w(self, slot: int) -> float:
        """The draw through one switch on the last step [W], positive."""
        return -sum(float(sub().netPower) for sub in self._switch_subs[slot])

    def _soc_and_net(self) -> tuple[float, float, float]:
        """(stored charge [J], state of charge, net power [W]) from the battery's report."""
        assert self._power is not None
        status = self._power["battery"]()
        capacity = float(status.storageCapacity)
        if capacity <= 0.0:
            declared = self._power["battery_declared"]
            level = float(declared.storedCharge_Init)
            return level, level / float(declared.storageCapacity), 0.0
        level = float(status.storageLevel)
        return level, level / capacity, float(status.currentNetPower)

    # ---- commands ------------------------------------------------------------------

    def apply_pdu_command(self, cmd: PduCommand) -> None:
        """Queue one switch command from the flight software for its tick boundary."""
        if self._pdu is None:
            self._pdu_stats["refused"] += 1
            return
        if cmd.frame < self._pdu_frame:
            self._pdu_stats["late"] += 1
        self._pdu_queue.append(cmd)

    def _switch_fault(self, slot: int) -> str | None:
        """The fault holding a switch (``stuck_on`` wins over ``stuck``), or None."""
        assert self._pdu is not None
        active = self._faults.get(self._pdu.switch[slot].name, {})
        if "stuck_on" in active:
            return "stuck_on"
        if "stuck" in active:
            return "stuck"
        return None

    def _set(self, slot: int, on: bool, why: str) -> None:
        assert self._pdu is not None
        if self._switch_on[slot] == on:
            return
        self._switch_on[slot] = on
        if on:
            self._tripped[slot] = False
        name = self._pdu.switch[slot].name
        self._pdu_changes.append(
            {"t": self.sim_time_s, "switch": name, "on": on, "why": why, "frame": self._pdu_frame}
        )
        print(
            f"{self.name}: pdu {name} {'ON' if on else 'OFF'} ({why}) "
            f"at frame {self._pdu_frame} (sim {self.sim_time_s:.1f} s)",
            flush=True,
        )

    def _apply_command(self, cmd: PduCommand) -> None:
        assert self._pdu is not None
        slot = cmd.switch - 1
        source = SOURCES.get(cmd.source, f"source {cmd.source}")
        if not 0 <= slot < len(self._pdu.switch):
            self._refuse(f"switch {cmd.switch} is not fitted", source)
            return
        switch = self._pdu.switch[slot]
        on = bool(cmd.state)
        if switch.kind == "housekeeping" and not on:
            self._refuse(f"{switch.name} feeds the flight computer", source)
            return
        if self._undervoltage and on and not switch.essential:
            self._refuse(f"{switch.name} held open by the undervoltage cutoff", source)
            return
        fault = self._switch_fault(slot)
        if fault is not None:
            self._refuse(f"{switch.name} does not move ({fault})", source)
            return
        self._pdu_stats["applied"] += 1
        self._set(slot, on, source)

    def _refuse(self, why: str, source: str) -> None:
        self._pdu_stats["refused"] += 1
        print(f"{self.name}: pdu command refused ({source}): {why}", flush=True)

    # ---- the tick boundary -----------------------------------------------------------

    def pdu_boundary(self) -> None:
        """Judge the cutoff, apply due commands and faults, then set the physics."""
        self._pdu_frame += 1
        if self._pdu is None:
            return
        self._judge_cutoff()
        due = [c for c in self._pdu_queue if c.frame + 1 <= self._pdu_frame]
        self._pdu_queue = [c for c in self._pdu_queue if c.frame + 1 > self._pdu_frame]
        for cmd in due:
            self._apply_command(cmd)
        for slot in range(len(self._pdu.switch)):
            if self._switch_fault(slot) == "stuck_on":
                self._set(slot, True, "stuck on")
        self._push_switches()

    def _judge_cutoff(self) -> None:
        assert self._pdu is not None
        level, soc, net = self._soc_and_net()
        if not self._undervoltage and level <= 0.0 and net < 0.0:
            self._undervoltage = True
            self._pdu_stats["trips"] += 1
            opened = []
            for slot, switch in enumerate(self._pdu.switch):
                if switch.essential or not self._switch_on[slot] or self._switch_fault(slot):
                    continue
                self._set(slot, False, "undervoltage cutoff")
                self._tripped[slot] = True
                opened.append(switch.name)
            print(
                f"{self.name}: UNDERVOLTAGE CUTOFF at sim {self.sim_time_s:.1f} s "
                f"(battery empty, net {net:.1f} W): opened {', '.join(opened) or 'nothing'}; "
                "the essential bus stays on",
                flush=True,
            )
        elif self._undervoltage and soc >= self._pdu.cutoff_release:
            self._undervoltage = False
            print(
                f"{self.name}: undervoltage cutoff released at sim {self.sim_time_s:.1f} s "
                f"({soc:.0%} charge); opened switches stay open until commanded",
                flush=True,
            )

    def _push_switches(self) -> None:
        """Write every switch's position into the Basilisk modules it governs."""
        assert self._pdu is not None
        for slot, switch in enumerate(self._pdu.switch):
            on = self._switch_on[slot]
            told = self._switch_told.get(slot)
            if told is not None:
                told.write(messaging.DeviceStatusMsgPayload(deviceStatus=int(on)))
            else:
                for node in self._switch_nodes[slot]:
                    node.powerStatus = 1 if on else 0
            if switch.kind == "camera":
                for camera in self._cameras:
                    camera[1].cameraIsOn = self.powered_shutter(camera) if on else 0
        for node, base_w, _ in self._heater_zone.values():
            node.sensorPowerDraw = base_w
        for slot, (node, _, watts) in self._heater_zone.items():
            if self._switch_on[slot]:
                node.sensorPowerDraw = float(node.sensorPowerDraw) + watts
        self._apply_wheel_power()

    # ---- telemetry -------------------------------------------------------------------

    def pdu_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``PduState``: switch positions and currents, the cutoff, bus voltage."""
        assert self._pdu is not None, "pdu_state_bytes without a PDU"
        _level, soc, net = self._soc_and_net()
        volts = self._pdu.bus_voltage(soc)
        currents = [0.0] * MAX_SWITCHES
        on_mask = tripped_mask = faulted_mask = 0
        for slot in range(len(self._pdu.switch)):
            currents[slot] = self._switch_power_w(slot) / volts
            on_mask |= int(self._switch_on[slot]) << slot
            tripped_mask |= int(self._tripped[slot]) << slot
            faulted_mask |= int(self._switch_fault(slot) is not None) << slot
        return encode_container(
            "BSK_LINK/PduState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "SwitchCount": len(self._pdu.switch),
                "OnMask": on_mask,
                "TrippedMask": tripped_mask,
                "FaultedMask": faulted_mask,
                "Undervoltage": int(self._undervoltage),
                "CutoffTrips": self._pdu_stats["trips"],
                "BusVoltageV": volts,
                "SocFrac": soc,
                "NetPowerW": net,
                "SwitchCurrentA": tuple(currents),
                "CommandsApplied": self._pdu_stats["applied"],
                "CommandsRefused": self._pdu_stats["refused"],
            },
        )

    @property
    def pdu_stats(self) -> dict[str, int]:
        """Switch commands applied, refused and late, and cutoff trips."""
        return dict(self._pdu_stats)
