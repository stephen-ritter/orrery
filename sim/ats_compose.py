"""Ground-side composer for ATS (Absolute Time Sequence) command tables.

Commands are packed against the same command_dictionary() that emits the
flight dictionary, so a command the composer packs is one the craft accepts.
Time tags are absolute SCT seconds with a 1/65536 s fraction, encoded by floor.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field

from codegen.eds2cosmos import build_eds, command_dictionary, mission_packets
from codegen.eds_model import Leaf, Packet, Padding
from sim.ground_probe import CFS, MISSION_DEFS

# Table limits from the mission's EDS config (orrery_defs/eds/config.xml)
SC_MAX_ATS_CMDS = 1000
# SC_ATS_BUFF_SIZE counts uint16s; LOAD's NumBytes must equal the size the
# craft registers.
ATS_BUFF_BYTES = 8000 * 2
ATS_HDR_BYTES = 8  # SC_AtsEntryHeader_t: TimeTag_Secs(u32), CmdNumber(u16), TimeTag_Frac(u16)
ATS_TAG_MAX_SECS = 2**32 - 1  # u32 ceiling of the seconds half (~136 years of MET)
# The craft registers the Append ATS table (SC.APPEND_TBL) at
# SC_APPEND_BUFF_SIZE32 * 4 bytes; LOAD's NumBytes must equal that registration.
APPEND_BUFF_BYTES = 4000 * 2
# Table name as the craft registers it: the ATS pair gets an index suffix at
# registration (ATS_TBL1, ATS_TBL2), the append table is a singleton - no
# suffix. "SC." is the prefix of a fully qualified table name in CFE_TBL
# LOAD/VALIDATE/ACTIVATE.
APPEND_TABLE_NAME = "SC.APPEND_TBL"
ATS_TAG_FRAC_SCALE = 65536  # units of the fraction half: 1/65536 s per count

# CFE table image header
_CFE_MAGIC = 0x63464531  # 'cFE1'
_CFE_SUBTYPE_TBL = 8
_CFE_HDR_LEN = 64
_CFE_SPACECRAFT_ID = 66  # this mission's ID, as elf2cfetbl stamps it
_CFE_PROCESSOR_ID = 1
_DESC_BYTES = 32
_TBL_NAME_BYTES = 40
_IMAGE_HDR_BYTES = 116  # FS header(64) + Reserved + Offset + NumBytes + Name(40)


class AtsComposeError(Exception):
    """A sequence the ground refuses to build. Nothing ships to the craft."""


def cfe_fold(image: bytes) -> int:
    """The cFE checksum fold: 0xFF XOR every byte; a good image folds to 0.

    The craft re-folds every stored command at the fire
    (CFE_MSG_ValidateChecksum on SC's ATS path); a failed fold skips that
    command and aborts the sequence.
    """
    fold = 0xFF
    for byte in image:
        fold ^= byte
    return fold


def load_dictionary() -> tuple[dict[tuple[int, int], tuple[str, int]], dict[str, Packet]]:
    """(dictionary rows, command packets by name) from the live EDS.

    Built through the same input chain that emits the flight dictionary, so
    ground and flight dictionaries cannot drift.
    """
    packets = mission_packets(build_eds(CFS, MISSION_DEFS).packets())
    rows = command_dictionary(packets)
    by_name: dict[str, Packet] = {}
    for pkt in packets:
        if pkt.direction == "cmd":
            by_name.setdefault(pkt.name, pkt)
    return rows, by_name


def _payload_leaves(packet: Packet) -> list[Leaf | Padding]:
    """Payload items of a command packet: everything past the checksum."""
    idx = next(
        k
        for k, item in enumerate(packet.items)
        if isinstance(item, Leaf) and item.name.endswith("Checksum")
    )
    return packet.items[idx + 1 :]


def _pack_items(
    items: list[Leaf | Padding], name: str, args: dict[str, float | int] | None
) -> bytes:
    """Encode payload items in EDS order: kwargs per leaf, padding zeroed."""
    if not items:
        if args:
            raise AtsComposeError(f"{name} takes no arguments, got {sorted(args)}")
        return b""
    if args is None:
        missing = [i.name.rsplit(".", 1)[-1] for i in items if not _is_padding(i)]
        raise AtsComposeError(f"{name} needs arguments {missing}")
    args = dict(args)
    # ApplyFrame defaults to 0 ("on arrival"): a stored command is composed
    # offline, so its author cannot know which frame the craft is flying when
    # it fires.
    for item in items:
        _key = item.name.rsplit(".", 1)[-1]
        if _key.upper().replace("_", "").endswith("APPLYFRAME") and _key not in args:
            args[_key] = 0
    out = bytearray()
    for item in items:
        key = item.name.rsplit(".", 1)[-1]
        if _is_padding(item):
            bits = item.bits * getattr(item, "array_count", 1)
            if bits % 8:
                raise AtsComposeError(f"{name}: {key} padding is not byte aligned")
            out += b"\x00" * (bits // 8)
            continue
        if key not in args:
            raise AtsComposeError(f"{name}: missing argument {key!r}")
        if not isinstance(item, Leaf):  # padding was handled above; only leaves encode
            raise AtsComposeError(f"{name}: {key} is not an encodable leaf")
        out += _encode_leaf(item, args.pop(key))
    if args:
        raise AtsComposeError(f"{name}: arguments not in the EDS: {sorted(args)}")
    return bytes(out)


def _is_padding(item: Leaf | Padding) -> bool:
    """True for struct slack the EDS names either way.

    A Padding item, a leaf named "Padding"/"Pad", or the indexed leaves a
    uint8 "Pad" array expands into (Pad_0, Pad_1...).
    """
    if isinstance(item, Padding):
        return True
    key = item.name.rsplit(".", 1)[-1]
    if key in {"Padding", "Pad"}:
        return True
    base = re.sub(r"_\d+$", "", key)
    return base in {"Padding", "Pad"}


def _encode_leaf(leaf: Leaf, value: float | int | bool) -> bytes:
    """Encode one leaf value target-native, refusing values the width cannot hold."""
    suffix = leaf.name.rsplit(".", 1)[-1]
    if leaf.cbase == "float":
        fmt = {32: "f", 64: "d"}.get(leaf.bits)
        if fmt is None:
            raise AtsComposeError(f"{suffix}: unsupported float width {leaf.bits} bits")
        endian = ">" if leaf.big_endian else "<"
        try:
            return struct.pack(endian + fmt, value)
        except (TypeError, struct.error) as exc:
            raise AtsComposeError(f"{suffix}: {value!r} is not a float") from exc
    if leaf.cbase in ("uint", "int"):
        if leaf.bits % 8 or not isinstance(value, int) or isinstance(value, bool):
            raise AtsComposeError(f"{suffix}: needs an integer, got {value!r}")
        nbytes = leaf.bits // 8
        try:
            endian = "little" if not leaf.big_endian else "big"
            return value.to_bytes(nbytes, endian, signed=leaf.cbase == "int")
        except OverflowError as exc:
            raise AtsComposeError(f"{suffix}: {value} does not fit in {leaf.bits} bits") from exc
    raise AtsComposeError(f"{suffix}: payload type {leaf.cbase} not schedulable from the ground")


def build_command(
    name: str,
    args: dict[str, float | int] | None = None,
    *,
    seq: int = 0,
    rows: dict[tuple[int, int], tuple[str, int]] | None = None,
    by_name: dict[str, Packet] | None = None,
) -> bytes:
    """Complete wire image (header, FC, checksum, payload) of one named command.

    Names are dictionary names: "FCS_CMD.EnableCmd" for FC-dispatched packets,
    "FCS_SET_GAIN" for payload packets.
    """
    if rows is None or by_name is None:
        rows, by_name = load_dictionary()

    # dictionary name -> (msgid, fc): exact for FC-dispatch ("PKT.Sub"), or
    # the whole packet at FC 0 when a name is itself a packet.
    hit = [(mid, fc) for (mid, fc), (dname, _n) in rows.items() if dname == name]
    if not hit:
        token = name.upper().split("_")[-1]
        near = sorted(d for (_m, _f), (d, _n) in rows.items() if token in d.upper())[:6]
        hint = f" (near: {near})" if near else ""
        raise AtsComposeError(f"unknown command {name!r}; the dictionary knows none of that{hint}")
    msgid, fc = hit[0]
    want = rows[hit[0]][1]

    packet = by_name.get(name)
    if packet is not None:  # a packet is its own command (FC 0, or a bare send)
        items = _payload_leaves(packet)
    else:  # FC-dispatch subtype: the parent carries it in subtype_payloads
        parent, _, subtype = name.partition(".")
        packet = by_name[parent]
        items = packet.subtype_payloads.get(subtype, [])

    payload = _pack_items(items, name, args)
    if len(payload) != want:
        raise AtsComposeError(f"{name}: packed {len(payload)} B, the dictionary demands {want} B")
    if (8 + len(payload)) % 4:
        raise AtsComposeError(
            f"{name}: image {8 + len(payload)} B is not word-aligned; ATS entries cannot carry it"
        )

    # imported here: the composer must not drag the socket client to import
    from sim.ground_probe import build_cmd

    return build_cmd(msgid, fc, payload, seq=seq)


@dataclass
class AtsSequence:
    """An ordered ATS ladder: (absolute SCT second, wire image) per entry.

    The second may carry a fraction, encoded by floor at 1/65536 s in image().
    """

    entries: list[tuple[float, bytes]] = field(default_factory=list)
    table_name: str = "SC.ATS_TBL1"
    buffer_bytes: int = ATS_BUFF_BYTES
    cmd_start: int = 1
    """The table an image claims to be, and the buffer it must fill.

    The DEFAULTS are the flown ATS: name SC.ATS_TBL1, 16 000 B of data,
    commands numbered from 1. An APPEND image is the same format wearing a
    different label: name SC.APPEND_TBL, buffer_bytes=APPEND_BUFF_BYTES (the
    craft registers 8 000 B), and cmd_start MUST clear the running ATS's used
    numbers - SC_ProcessAppend keys each merged row by its command number, so
    a reused number REPLACES the live entry's offset record rather than
    adding a row (sc_loads.c: "count only new commands, not replaced
    commands"). Unique numbering is the ground's duty.
    """

    def add(self, time_s: float, image: bytes) -> None:
        """Append (absolute SCT second, wire image), checking the tag and the fold.

        Tags run to the u32 ceiling of the seconds half; the wire cannot
        express more. The image must pass cfe_fold: the craft checks it at the
        fire, and a failed fold skips that command and aborts the sequence.
        Ties are legal (same-instant FIFO as SC walks the sorted list).
        """
        if isinstance(time_s, bool) or not isinstance(time_s, (int, float)):
            raise AtsComposeError(f"time tag {time_s!r} is not a number of seconds")
        if not math.isfinite(time_s):
            raise AtsComposeError(f"time tag {time_s!r} is not finite")
        if time_s < 0:
            raise AtsComposeError(f"time tag {time_s} is before the epoch")
        if time_s > ATS_TAG_MAX_SECS:
            raise AtsComposeError(
                f"time tag {time_s} is past the {ATS_TAG_MAX_SECS} s ceiling of the "
                "seconds half (u32, ~136 y): the tag law cannot express it"
            )
        if len(image) < 8:
            raise AtsComposeError(f"entry image is {len(image)} B: shorter than a command header")
        if cfe_fold(image) != 0:
            raise AtsComposeError(
                "entry image fails the cFE checksum fold "
                f"(0x{cfe_fold(image):02x}, must be 0): sc would skip it and abort the ATS"
            )
        if self.entries and time_s < self.entries[-1][0]:
            last = self.entries[-1][0]
            raise AtsComposeError(
                f"times must not decrease: {last} then {time_s} (SC rejects the whole table)"
            )
        if len(self.entries) >= SC_MAX_ATS_CMDS:
            raise AtsComposeError(f"ATS is full at {SC_MAX_ATS_CMDS} commands")
        self.entries.append((time_s, image))

    def add_command(
        self, time_s: float, name: str, args: dict[str, float | int] | None = None, *, seq: int = 0
    ) -> None:
        """Compose the named command at time_s and append it (composer-checked)."""
        self.add(time_s, build_command(name, args, seq=seq))

    @staticmethod
    def _encode_tag(time_s: float) -> tuple[int, int]:
        """The (seconds, fraction) pair the entry header holds.

        Encoded by floor, never rounded up, so a tag never encodes later than
        requested and fires on the first frame at or past its own instant.
        """
        secs = math.floor(time_s)
        frac = math.floor((time_s - secs) * ATS_TAG_FRAC_SCALE)
        return secs, frac

    def segment_bytes(self) -> int:
        """Bytes the craft merges from these rows: headers, images, word padding.

        SC_ProcessAppend grows AtsSize by the segment it copies, so
        AtpFreeBytes must fall by exactly this.
        """
        total = 0
        for _time_s, packet in self.entries:
            total += ATS_HDR_BYTES + len(packet) + (-len(packet) % 4)
        return total

    def image(self, description: str = "orrery ground-composed ATS") -> bytes:
        """CFE table file for this sequence, padded to the full ATS buffer."""
        body = bytearray()
        for num, (time_s, packet) in enumerate(self.entries, start=self.cmd_start):
            if len(packet) % 4:
                raise AtsComposeError(f"entry {num}: image not word-aligned")
            secs, frac = self._encode_tag(time_s)
            body += struct.pack("<IHH", secs, num, frac)  # entry header, 8 B
            body += packet
            body += b"\x00" * (-len(packet) % 4)
        if len(body) > self.buffer_bytes:
            raise AtsComposeError(
                f"sequence is {len(body)} B, the {self.table_name} buffer "
                f"holds {self.buffer_bytes} B"
            )
        if len(body) > self.buffer_bytes - ATS_HDR_BYTES:
            raise AtsComposeError("sequence leaves no room for the terminating entry")
        body += b"\x00" * (self.buffer_bytes - len(body))

        desc = description.encode()[:_DESC_BYTES].ljust(_DESC_BYTES, b"\x00")
        name = self.table_name.encode()[:_TBL_NAME_BYTES].ljust(_TBL_NAME_BYTES, b"\x00")
        head = struct.pack(
            ">8I",
            _CFE_MAGIC,
            _CFE_SUBTYPE_TBL,
            _CFE_HDR_LEN,
            _CFE_SPACECRAFT_ID,
            _CFE_PROCESSOR_ID,
            0,  # ApplicationID
            0,  # TimeSeconds
            0,  # TimeSubSeconds
        )
        head += desc
        assert len(head) == _CFE_HDR_LEN, "FS header drifted from the measured image"
        tbl = struct.pack(">3I", 0, 0, self.buffer_bytes) + name
        return head + tbl + body


def pack_tag(time_s: float) -> int:
    """The packed u64 tag the craft compares against (SC_PackAbsTime).

        tag = (secs << 16) | (subseconds >> 16)

    with the fraction in 1/65536 s. Past ATS_TAG_MAX_SECS the pair saturates:
    a wrapped tag would read as a time in the past and be skipped.
    """
    secs, frac = AtsSequence._encode_tag(time_s)
    if secs > ATS_TAG_MAX_SECS:
        return (ATS_TAG_MAX_SECS << 16) | (ATS_TAG_FRAC_SCALE - 1)
    return (secs << 16) | frac
