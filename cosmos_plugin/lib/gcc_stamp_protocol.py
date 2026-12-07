"""COMMAND-COUNT C2: the operator's station numbers its own commands.

The vehicle enforces the count (accept iff gcc == vcc + 1; no count, no obey -
owner ruling 2026-12-07), and until this file the yard's probe was the only
ground that could satisfy the law while the station wrote bare and was refused.
That refusal was the ruling working, not a bug; this protocol is the cure.

The law it implements is the yard's own, mirrored from sim/gcc_link.py (the
golden vectors are pinned against it in tests/test_gcc_stamp.py, because a
stamper and a witness that disagree on endianness produce a bench that grades
a fiction): four bytes, big-endian, leading nibble 0xA, 28-bit counter.

ORDER IS LOAD-BEARING. This protocol runs AFTER length_protocol in the WRITE
chain (the PROTOCOL lines declare length first, then this one, and the runtime
applies WRITE protocols in declaration order). The length field is filled
inside the packet before a single byte of the tag exists, so the tag rides
OUTSIDE the counted frame - exactly what the vehicle's peel site expects:
strip four bytes, then parse a packet whose length says nothing about them.
Declared in the other order the length would count the tag, and every stamped
frame would fail the craft's boundary law: one line swapped, every command
dead. The pin in tests/test_gcc_stamp.py reads plugin.txt and refuses that.

The counter is per-interface (per vehicle): two satellites are two windows and
must never share a number line. It is deliberately NOT persisted: a station
restart resets the session's counter, the craft refuses the disagreement
LOUD, and the operator heals it with one announced sync - the same story as a
probe reconnect, with the same cure. Silent amnesia on restart is the accident
this whole rung exists to refuse.
"""

try:  # the operator container has openc3; the yard's offline tests do not
    from openc3.interfaces.protocols.protocol import Protocol
except ImportError:  # pragma: no cover - test host fallback
    from typing import Any

    Protocol: Any = object

TAG_NIBBLE = 0xA
PREFIX_BYTES = 4
GCC_MAX = 0x0FFFFFFF  # 28-bit window; mirrors GS_TCP_GCC_MAX in gs_tcp_app.h


def stamp(counter: int) -> bytes:
    """The four tag bytes for ``counter``: big-endian, tag in the leading nibble."""
    return ((TAG_NIBBLE << 28) | (counter & GCC_MAX)).to_bytes(PREFIX_BYTES, "big")


class GccStampProtocol(Protocol):
    """Prepend the ground command count to every frame this interface writes.

    The counter advances once per WRITE, whatever becomes of the frame: the
    vehicle's own shadow law (a refused command still costs its writer a
    count). ``protocol_cmd("GCC_SYNC", count)`` sets it, and the operator's
    cure is the two-step the vehicle's design names: sync to the VCC the row
    reports, then let the next command carry count + 1. SYNC is state, not a
    packet - GS_TCP_RESYNC itself is a command like any other and rides this
    same path stamped, because for the exempt command the tag IS the argument.

    There is no configuration that writes bare - an option to skip the stamp
    is an option someone eventually enables, and a command written unnumbered
    is a command no window can ever see.
    """

    def __init__(self) -> None:
        """Start at count 0: the session's first frame is 1, as at every boot."""
        super().__init__()
        self.counter = 0
        self.syncs = 0

    def write_data(self, data: bytes, extra: object = None) -> tuple[bytes, object]:
        """Stamp, then hand the bytes on: the tag is written, never patched."""
        self.counter = (self.counter + 1) & GCC_MAX
        return stamp(self.counter) + data, extra

    def protocol_cmd(self, cmd_name: str, *cmd_args: object) -> object:
        """The operator's door into the counter: GCC_SYNC <count> | GCC_STATUS."""
        if cmd_name == "GCC_SYNC":
            if len(cmd_args) != 1:
                raise ValueError("GCC_SYNC takes exactly one count")
            self.counter = int(str(cmd_args[0])) & GCC_MAX
            self.syncs += 1
            return True
        if cmd_name == "GCC_STATUS":
            return str({"counter": self.counter, "syncs": self.syncs})
        return False  # unknown commands stay nobody's business, unanswered

    def write_details(self) -> dict[str, object]:
        """The console's view: the counter the operator is betting each command on."""
        return {"name": self.__class__.__name__, "counter": self.counter, "syncs": self.syncs}
