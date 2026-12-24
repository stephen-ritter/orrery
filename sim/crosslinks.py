"""Crosslinks: the scenario's ``[crosslink.<name>]`` sections and the link geometry.

A crosslink section names a bskforge ``[[comm_links]]`` crosslink and the transmitter's
telemetry it relays. Both ends run SBN; the transmitter sends each named packet over the
link, and the receiver publishes it under a relay message id its gs_tcp downlinks, so the
ground sees the transmitter's telemetry through the receiver.

    [[comm_links]]
    type = "crosslink"
    name = "isl"
    transmitter = "deputy"
    receiver = "chief"

    [crosslink.isl]
    relay = ["FCS_HK_TLM", "OBC_HK_TLM"]   # transmitter packets the receiver downlinks
    max_range_km = 2000.0                  # no link beyond this separation

The link is up while the ends are within ``max_range_km`` and the central body, a sphere of
its equatorial radius plus ``GRAZING_M`` at the inertial origin, does not block the line
between them.
"""

from __future__ import annotations

import math
import re
import struct
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

#: The scenario section that declares crosslinks, one table per ``[[comm_links]]`` crosslink.
SECTION = "crosslink"
#: Relay message ids on a receiver: telemetry topic ids ``RELAY_TOPIC_BASE`` onwards.
RELAY_TOPIC_BASE = 0x60
#: Relay message ids each receiver holds (gs_tcp's table carries them all).
RELAY_SLOTS = 16
#: Message id the transmitter's filter maps every unrelayed subscription to; nothing publishes it.
SINK_MID = 0x087F
#: cFE's telemetry message id base on cpu1.
TLM_MID_BASE = 0x0800
#: Height above the surface a line of sight must clear [m]: the atmosphere for Earth.
GRAZING_M = 100_000.0
#: Speed of light [m/s].
LIGHT_SPEED_M_S = 299_792_458.0
#: Instructor modes, in ``BSK_LINK/CrosslinkState`` ``Mode`` order.
MODES = ("enforce", "force-link", "outage")
#: ``XLINK_GEOMETRY``: sim time, frame, link index, range [m], one-way light time [s],
#: in range, occluded, instructor mode index.
GEOMETRY_FMT = "<dQQddQQQ"
_PACKET = re.compile(r"^[A-Z][A-Z0-9_]*_TLM$|^[A-Z][A-Z0-9_]*_MSG$")
_MID_ROW = re.compile(r'\{0x([0-9A-Fa-f]{4}), "([A-Z0-9_]+)"\}')
MID_TABLE = (
    Path(__file__).resolve().parent.parent
    / "cfs_mission"
    / "mission"
    / "apps"
    / "gs_tcp"
    / "fsw"
    / "src"
    / "rs_mid_table.h"
)


class CrosslinkError(ValueError):
    """A ``[crosslink.<name>]`` section that does not parse."""


class Crosslink(BaseModel):
    """One crosslink's relay list and range limit."""

    model_config = ConfigDict(extra="forbid")

    relay: list[str] = Field(min_length=1, max_length=RELAY_SLOTS)
    max_range_km: float = Field(default=2000.0, gt=0)


@dataclass(frozen=True)
class Relay:
    """One transmitter packet the receiver downlinks under a relay message id."""

    packet: str
    source_mid: int
    relay_mid: int
    name: str


@dataclass(frozen=True)
class Link:
    """One crosslink with its ends and what crosses it."""

    index: int
    name: str
    transmitter: str
    receiver: str
    tx_instance: int
    rx_instance: int
    tx_processor: int
    rx_processor: int
    max_range_m: float
    relays: tuple[Relay, ...]


def telemetry_mids(path: Path = MID_TABLE) -> dict[str, int]:
    """Return every telemetry packet gs_tcp knows, by name."""
    text = path.read_text(encoding="utf-8")
    return {name: int(mid, 16) for mid, name in _MID_ROW.findall(text)}


def relay_mid(slot: int) -> int:
    """Return the message id of relay slot ``slot`` on a receiver."""
    if not 0 <= slot < RELAY_SLOTS:
        raise ValueError(f"relay slot {slot} is outside 0..{RELAY_SLOTS - 1}")
    return TLM_MID_BASE + RELAY_TOPIC_BASE + slot


def relay_slot_names() -> list[tuple[int, str]]:
    """Return (message id, gs_tcp table name) for every relay slot."""
    return [(relay_mid(slot), f"XLINK_RELAY_{slot:02d}") for slot in range(RELAY_SLOTS)]


def _crosslink_rows(doc: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    rows = doc.get("comm_links", [])
    out: dict[str, tuple[str, str]] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, Mapping) and row.get("type", "crosslink") == "crosslink":
            out[str(row.get("name"))] = (str(row.get("transmitter")), str(row.get("receiver")))
    return out


def links(doc: Mapping[str, Any], mids: Mapping[str, int] | None = None) -> list[Link]:
    """Every crosslink a scenario document declares; raises CrosslinkError."""
    raw = doc.get(SECTION, {})
    if not isinstance(raw, Mapping):
        raise CrosslinkError("[crosslink] holds one table per crosslink: [crosslink.<name>]")
    if not raw:
        return []
    known = _crosslink_rows(doc)
    vehicles = [str(s.get("name")) for s in doc.get("spacecraft", []) if isinstance(s, Mapping)]
    table = telemetry_mids() if mids is None else mids
    slots: dict[str, int] = {}
    out: list[Link] = []
    for name, section in raw.items():
        if name not in known:
            raise CrosslinkError(
                f"[crosslink.{name}] names no [[comm_links]] crosslink; this scenario has "
                f"{', '.join(sorted(known)) or 'none'}"
            )
        tx, rx = known[name]
        for end in (tx, rx):
            if end not in vehicles:
                raise CrosslinkError(f"[crosslink.{name}] end {end!r} is not a [[spacecraft]]")
        try:
            config = Crosslink.model_validate(section)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise CrosslinkError(f"[crosslink.{name}] {where}: {first['msg']}") from None
        if len(set(config.relay)) != len(config.relay):
            raise CrosslinkError(f"[crosslink.{name}] relay repeats a packet: {config.relay}")
        relays = []
        for packet in config.relay:
            if _PACKET.match(packet) is None or packet not in table:
                raise CrosslinkError(
                    f"[crosslink.{name}] relay: {packet!r} is not a telemetry packet "
                    "(names as in COSMOS, e.g. FCS_HK_TLM)"
                )
            slot = slots.get(rx, 0)
            if slot >= RELAY_SLOTS:
                raise CrosslinkError(
                    f"[crosslink.{name}] {rx} receives more than {RELAY_SLOTS} relayed packets"
                )
            slots[rx] = slot + 1
            relays.append(
                Relay(packet, table[packet], relay_mid(slot), f"RELAY_{tx.upper()}_{packet}")
            )
        out.append(
            Link(
                index=len(out),
                name=str(name),
                transmitter=tx,
                receiver=rx,
                tx_instance=vehicles.index(tx),
                rx_instance=vehicles.index(rx),
                tx_processor=processor_id(vehicles.index(tx)),
                rx_processor=processor_id(vehicles.index(rx)),
                max_range_m=config.max_range_km * 1000.0,
                relays=tuple(relays),
            )
        )
    return out


def vehicle_links(doc: Mapping[str, Any], vehicle: str) -> list[Link]:
    """The crosslinks with ``vehicle`` at either end."""
    return [link for link in links(doc) if vehicle in (link.transmitter, link.receiver)]


def load(path: str | Path) -> list[Link]:
    """Every crosslink of a scenario file; raises CrosslinkError."""
    return links(tomllib.loads(Path(path).read_text(encoding="utf-8")))


def processor_id(index: int) -> int:
    """Return the cFE processor id of the scenario's spacecraft ``index``, in any slot.

    SBN tells peers apart by it, and each core's firmware holds its peers' ids.
    """
    return index + 1


def occluded(r_a: Sequence[float], r_b: Sequence[float], radius_m: float) -> bool:
    """Return whether a sphere of ``radius_m`` at the origin blocks the segment from a to b."""
    ax, ay, az = (float(v) for v in r_a)
    bx, by, bz = (float(v) for v in r_b)
    dx, dy, dz = bx - ax, by - ay, bz - az
    length2 = dx * dx + dy * dy + dz * dz
    t = 0.0 if length2 == 0.0 else max(0.0, min(1.0, -(ax * dx + ay * dy + az * dz) / length2))
    cx, cy, cz = ax + t * dx, ay + t * dy, az + t * dz
    return cx * cx + cy * cy + cz * cz < radius_m * radius_m


def geometry(
    r_tx: Sequence[float], r_rx: Sequence[float], max_range_m: float, body_radius_m: float
) -> tuple[float, float, bool, bool]:
    """Return (range [m], one-way light time [s], in range, occluded) between two ends."""
    range_m = math.dist([float(v) for v in r_tx], [float(v) for v in r_rx])
    blocked = occluded(r_tx, r_rx, body_radius_m + GRAZING_M)
    return range_m, range_m / LIGHT_SPEED_M_S, range_m <= max_range_m, blocked


def link_up(mode: str, in_range: bool, blocked: bool) -> bool:
    """Return whether frames cross the link under an instructor mode."""
    if mode == "force-link":
        return True
    if mode == "outage":
        return False
    return in_range and not blocked


def pack_geometry(
    sim_time_s: float,
    frame: int,
    index: int,
    range_m: float,
    delay_s: float,
    in_range: bool,
    blocked: bool,
    mode: str,
) -> bytes:
    """Pack one ``XLINK_GEOMETRY`` row."""
    return struct.pack(
        GEOMETRY_FMT,
        sim_time_s,
        frame,
        index,
        range_m,
        delay_s,
        int(in_range),
        int(blocked),
        MODES.index(mode),
    )


def unpack_geometry(payload: bytes) -> tuple[float, int, int, float, float, bool, bool, str]:
    """Unpack one ``XLINK_GEOMETRY`` row."""
    t, frame, index, range_m, delay_s, in_range, blocked, mode = struct.unpack(
        GEOMETRY_FMT, payload
    )
    return t, frame, index, range_m, delay_s, bool(in_range), bool(blocked), MODES[mode]
