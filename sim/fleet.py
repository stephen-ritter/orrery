"""Fleet addressing: port blocks and derived identity.

Instance N = ``[[spacecraft]]`` block index. Ground (the link emulator): telemetry
5050+2N, uplink 5051+2N, skipping 5060-5061 (slot 0's CFDP port), CFDP 5060 for instance
0 and 5300+N for the rest; truth TCP 5150+2N. Radio (reached only by the link emulator):
gs_tcp downlink 5400+2N, uplink 5401+2N, cf_tcp 5500+N, SBN crosslinks 5540+N. Link: sensor
5580+20N, cmd 5581+20N, truth 5590+20N, echo 5591+20N, link emulator state 5592+20N,
crosslink state 5593+20N. COSMOS targets:
SAT_<NAME>, TRUTH_<NAME> and CFDP_<NAME>, each with an interface named ``<target>_INT``;
the vehicle's ground CFDP engine answers on 2910+N.
"""

from __future__ import annotations

import argparse
import tomllib
from dataclasses import dataclass
from pathlib import Path

GROUND_BASE = 5050
# Instance 0's ground CFDP port, which COSMOS's CFDP interface dials.
CFDP_GROUND_PORT = 5060
# Ground CFDP ports of every other instance.
CFDP_BASE = 5300
LINK_BASE = 5580
# Above the highest flight ground port (5115 for 32 vehicles).
TRUTH_GROUND_BASE = 5150
# gs_tcp's own ports on the flight computer, between the CFDP and link blocks.
RADIO_BASE = 5400
# cf_tcp's port on the flight computer, unique so cores sharing a computer never clash.
RADIO_CFDP_BASE = 5500
# sbn_link's crosslink port on the flight computer, below the link block for 32 vehicles.
RADIO_XLINK_BASE = 5540
GROUND_STRIDE = 2
LINK_STRIDE = 20
#: Port of instance 0's ground CFDP engine inside COSMOS; instance N uses CFDP_ENGINE_BASE+N.
CFDP_ENGINE_BASE = 2910
#: CFDP entity ids: the ground engine and every spacecraft's CF.
GROUND_ENTITY = 23
SPACECRAFT_ENTITY = 25


@dataclass(frozen=True)
class Ports:
    """One vehicle's ports: ground, radio, simulation link and truth."""

    downlink: int
    uplink: int
    sensor: int
    link_cmd: int
    truth: int
    echo: int
    truth_tcp: int
    cfdp: int
    radio_downlink: int
    radio_uplink: int
    link_state: int
    radio_cfdp: int
    radio_xlink: int
    xlink_state: int

    @property
    def sensor_endpoint(self) -> str:
        """Bind endpoint for the sensor PUB."""
        return f"tcp://*:{self.sensor}"

    @property
    def link_cmd_endpoint(self) -> str:
        """Bind endpoint for the link PULL (torque and lockstep acks)."""
        return f"tcp://*:{self.link_cmd}"

    @property
    def truth_endpoint(self) -> str:
        """Bind endpoint for the truth PUB (ground tools only, never cFS)."""
        return f"tcp://*:{self.truth}"

    @property
    def echo_endpoint(self) -> str:
        """Bind endpoint for the applied-torque echo PUB."""
        return f"tcp://*:{self.echo}"

    @property
    def echo_dial(self) -> str:
        """Return the localhost endpoint a ground client connects to."""
        return f"tcp://127.0.0.1:{self.echo}"


def ports(instance: int) -> Ports:
    """Return the port block for one instance."""
    if instance < 0:
        raise ValueError(f"instance must be >= 0, got {instance}")
    ground = GROUND_BASE + GROUND_STRIDE * instance
    if ground >= CFDP_GROUND_PORT:
        ground += GROUND_STRIDE
    link = LINK_BASE + LINK_STRIDE * instance
    return Ports(
        downlink=ground,
        uplink=ground + 1,
        sensor=link,
        link_cmd=link + 1,
        truth=link + 10,
        echo=link + 11,
        # Separate block so a truth port never collides with a flight port.
        truth_tcp=TRUTH_GROUND_BASE + GROUND_STRIDE * instance,
        cfdp=CFDP_GROUND_PORT if instance == 0 else CFDP_BASE + instance,
        radio_downlink=RADIO_BASE + GROUND_STRIDE * instance,
        radio_uplink=RADIO_BASE + GROUND_STRIDE * instance + 1,
        link_state=link + 12,
        radio_cfdp=RADIO_CFDP_BASE + instance,
        radio_xlink=RADIO_XLINK_BASE + instance,
        xlink_state=link + 13,
    )


def truth_target(cosmos_target: str) -> str:
    """Return the truth COSMOS target for a flight target (``SAT_CHIEF -> TRUTH_CHIEF``)."""
    return "TRUTH_" + cosmos_target.removeprefix("SAT_")


def sat_target(spacecraft_name: str) -> str:
    """Return the COSMOS flight target for a spacecraft name (``"chief" -> "SAT_CHIEF"``)."""
    return "SAT_" + spacecraft_name.upper()


@dataclass(frozen=True)
class Vehicle:
    """One ``[[spacecraft]]`` block with its derived ports and targets."""

    name: str
    instance: int  # 0-based block index
    cosmos_target: str
    truth_target: str

    @property
    def ports(self) -> Ports:
        """Return the vehicle's port block."""
        return ports(self.instance)


def scenario_spacecraft(path: str | Path) -> list[str]:
    """Return spacecraft names of a scenario file in block order, without importing Basilisk."""
    with Path(path).open("rb") as fh:
        raw = tomllib.load(fh)
    return [str(sc["name"]) for sc in raw.get("spacecraft", [])]


def scenario_vehicles(path: str | Path, port_base: int = 0) -> list[Vehicle]:
    """Return every vehicle of a scenario file with its ports.

    Ports follow block order. ``port_base`` offsets all instances so two fleets can share a host.
    """
    return [
        Vehicle(
            name=name,
            instance=port_base + index,
            cosmos_target=sat_target(name),
            truth_target=truth_target(sat_target(name)),
        )
        for index, name in enumerate(scenario_spacecraft(path))
    ]


def flight_interface(vehicle: Vehicle) -> str:
    """Return the COSMOS flight interface name (``SAT_CHIEF_INT``)."""
    return f"{vehicle.cosmos_target}_INT"


def truth_interface(vehicle: Vehicle) -> str:
    """Return the COSMOS interface name for a vehicle's truth relay."""
    return f"{vehicle.truth_target}_INT"


@dataclass(frozen=True)
class CfdpRoute:
    """One vehicle's ground CFDP engine: COSMOS target, interface and microservice."""

    target: str
    interface: str
    microservice: str
    prefix: str
    port: int
    entity: int = SPACECRAFT_ENTITY


def cfdp_route(vehicle: Vehicle) -> CfdpRoute:
    """Return the ground CFDP engine that carries a vehicle's files (``CFDP_CHIEF``)."""
    target = "CFDP_" + vehicle.cosmos_target.removeprefix("SAT_")
    return CfdpRoute(
        target=target,
        interface=f"{target}_INT",
        microservice=target,
        prefix="/" + target.lower().replace("_", "-"),
        port=CFDP_ENGINE_BASE + vehicle.instance,
    )


def add_link_args(parser: argparse.ArgumentParser) -> None:
    """Add endpoint arguments; explicit endpoint flags override ``--instance``."""
    parser.add_argument(
        "--instance",
        type=int,
        default=0,
        help="fleet port block: downlink 5050+2N (skipping 5060), link farm 5580+20N",
    )
    parser.add_argument(
        "--sensor-endpoint", default=None, help="default: this instance's sensor port"
    )
    parser.add_argument(
        "--cmd-endpoint", default=None, help="default: this instance's link-cmd port"
    )
    parser.add_argument(
        "--truth-endpoint", default=None, help="default: this instance's truth port"
    )
    parser.add_argument("--echo-endpoint", default=None, help="default: this instance's echo port")


def resolve_endpoints(args: argparse.Namespace) -> Ports:
    """Fill unset endpoint fields from args.instance and return the port block."""
    block = ports(args.instance)
    args.sensor_endpoint = args.sensor_endpoint or block.sensor_endpoint
    args.cmd_endpoint = args.cmd_endpoint or block.link_cmd_endpoint
    args.truth_endpoint = args.truth_endpoint or block.truth_endpoint
    args.echo_endpoint = args.echo_endpoint or block.echo_endpoint
    return block
