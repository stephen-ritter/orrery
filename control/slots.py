"""Flight slot reservations: each run flies in a block of consecutive slots.

A spacecraft's ports follow its slot (``sim/fleet.py``), so a run's block fixes the
ground ports COSMOS dials. The Fly dialog reserves a block before the run starts, so the
COSMOS plugin it offers carries the ports the run will use. A scenario gets the block it
had last when that block is free, so a COSMOS set up for it keeps working. Active runs
hold their block until they end; a reservation nobody flies or renews lapses after
``RESERVE_S``.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sim.fleet import ports, sat_target, truth_target

#: How long a reservation holds its slots without a run [s].
RESERVE_S = 1800.0


class NoSlots(Exception):
    """No block of free slots is large enough."""


class UnknownReservation(Exception):
    """The reservation lapsed, was released, or never existed."""


@dataclass(frozen=True)
class Block:
    """Consecutive slots ``base`` … ``base + len(vehicles) - 1``, one per spacecraft."""

    base: int
    vehicles: tuple[str, ...]

    @property
    def slots(self) -> range:
        """The block's slots."""
        return range(self.base, self.base + len(self.vehicles))


@dataclass
class Reservation:
    """A block held for a scenario that has not flown yet."""

    id: str
    stem: str
    block: Block
    owner: str | None
    expires: float

    def to_json(self) -> dict[str, Any]:
        """Return the reservation with every spacecraft's ports."""
        return {
            "id": self.id,
            "stem": self.stem,
            "base": self.block.base,
            "slots": [self.block.base, self.block.slots[-1]],
            "owner": self.owner,
            "expires": self.expires,
            "vehicles": vehicle_ports(self.block),
        }


def vehicle_ports(block: Block) -> list[dict[str, Any]]:
    """Return each spacecraft of ``block`` with its slot, COSMOS targets and ground ports."""
    rows = []
    for slot, name in zip(block.slots, block.vehicles, strict=True):
        p = ports(slot)
        sat = sat_target(name)
        rows.append(
            {
                "name": name,
                "slot": slot,
                "target": sat,
                "truth_target": truth_target(sat),
                "ports": {
                    "downlink": p.downlink,
                    "uplink": p.uplink,
                    "cfdp": p.cfdp,
                    "truth": p.truth_tcp,
                },
            }
        )
    return rows


class SlotBook:
    """Reservations, and the choice of a free block given the blocks runs fly in."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        """Start with no reservations; ``clock`` gives the time in seconds."""
        self.clock = clock
        self._held: dict[str, Reservation] = {}
        #: Each scenario's most recent block base, preferred when it reserves again.
        self.recent: dict[str, int] = {}
        self._lock = threading.Lock()

    def reservations(self) -> list[Reservation]:
        """Return the reservations that have not lapsed or flown."""
        with self._lock:
            self._lapse()
            return sorted(self._held.values(), key=lambda r: r.block.base)

    def reserve(
        self,
        stem: str,
        vehicles: Iterable[str],
        offered: Iterable[int],
        flying: Iterable[Block],
        owner: str | None = None,
        prefer: int | None = None,
    ) -> Reservation:
        """Hold a free block for ``vehicles`` among the ``offered`` slots.

        The block at ``prefer`` when it is free, else the lowest free block that fits.
        """
        names = tuple(vehicles)
        if not names:
            raise NoSlots(f"{stem} names no spacecraft")
        with self._lock:
            self._lapse()
            taken = {s for b in flying for s in b.slots}
            taken |= {s for r in self._held.values() for s in r.block.slots}
            free = set(offered) - taken
            starts = sorted(free)
            if prefer is not None:
                starts.insert(0, prefer)
            base = next(
                (b for b in starts if all(b + i in free for i in range(len(names)))),
                None,
            )
            if base is None:
                raise NoSlots(
                    f"{stem} needs {len(names)} consecutive free flight slots;"
                    f" {len(free)} are free: stop a run, release a reservation, or add"
                    " flight computers"
                )
            held = Reservation(
                id=secrets.token_hex(6),
                stem=stem,
                block=Block(base, names),
                owner=owner,
                expires=self.clock() + RESERVE_S,
            )
            self._held[held.id] = held
            self.recent[stem] = base
            return held

    def renew(self, reservation_id: str) -> Reservation:
        """Hold a reservation's block for another ``RESERVE_S`` from now."""
        with self._lock:
            self._lapse()
            held = self._held.get(reservation_id)
            if held is None:
                raise UnknownReservation(
                    f"reservation {reservation_id} has lapsed or was released: prepare again"
                )
            held.expires = self.clock() + RESERVE_S
            return held

    def claim(self, reservation_id: str, stem: str, vehicles: Iterable[str]) -> Block:
        """Hand a reservation's block to a run; the run then holds it until it ends."""
        names = tuple(vehicles)
        with self._lock:
            self._lapse()
            held = self._held.get(reservation_id)
            if held is None:
                raise UnknownReservation(
                    f"reservation {reservation_id} has lapsed or was released: prepare again"
                )
            if held.stem != stem or held.block.vehicles != names:
                raise UnknownReservation(
                    f"reservation {reservation_id} holds {held.stem} with"
                    f" {', '.join(held.block.vehicles)}, not {stem} with {', '.join(names)}:"
                    " prepare again"
                )
            del self._held[reservation_id]
            return held.block

    def release(self, reservation_id: str) -> bool:
        """Drop a reservation; return whether it was held."""
        with self._lock:
            return self._held.pop(reservation_id, None) is not None

    def _lapse(self) -> None:
        now = self.clock()
        for key in [k for k, r in self._held.items() if r.expires <= now]:
            del self._held[key]


def slot_table(
    offered: Iterable[int],
    reservations: Iterable[Reservation],
    flying: Iterable[tuple[dict[str, Any], Block]],
) -> list[dict[str, Any]]:
    """Return one row per offered slot: free, reserved for a scenario, or flying a run."""
    rows: dict[int, dict[str, Any]] = {
        s: {"slot": s, "state": "free", "ports": _ports(s)} for s in offered
    }
    for held in reservations:
        for row in vehicle_ports(held.block):
            rows.setdefault(row["slot"], {"slot": row["slot"]}).update(
                state="reserved",
                stem=held.stem,
                reservation=held.id,
                owner=held.owner,
                expires=held.expires,
                **row,
            )
    for run, block in flying:
        for row in vehicle_ports(block):
            rows.setdefault(row["slot"], {"slot": row["slot"]}).update(
                state="flying", stem=run["stem"], run=run["id"], status=run["status"], **row
            )
    return [rows[s] for s in sorted(rows)]


def _ports(slot: int) -> dict[str, int]:
    p = ports(slot)
    return {"downlink": p.downlink, "uplink": p.uplink, "cfdp": p.cfdp, "truth": p.truth_tcp}
