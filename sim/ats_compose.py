"""Ground-side ATS composer: the heir of the sps command dictionary.

sps judged every schedule at upload against the generated EDS dictionary; SC judges
FORM too, but later and on its own: the table loader checks entry sizes, its validator
walks the entries at VALIDATE, and at the FIRE sc folds a checksum over every stored
command before transmitting it. So the upload verdict the owner kept as mission law
lives here, on the ground, before bytes ever aim at the craft: a sequence is composed
against the SAME command_dictionary() that emits the flight dictionary, so a command the
composer can pack is by construction one the EDS describes, and one whose header the
craft will accept. Meaning - a gain vector that makes the loop spin - stays the target
app's refusal, measured on the wire when it fires.

The image is upstream's, byte for byte in shape (the mission graft's
sc/fsw/tables/sc_ats1.c is the law text): a CFE table file (FS header +
table header, big-endian, the fields measured from the fleet's own
sch_lab_table.tbl) carrying ATS entries of [Pad u16, CmdNumber u16,
TimeTag_Secs u16, TimeTag_Frac u16] (target-native little-endian) followed
by the complete wire command image - CCSDS primary, FC, checksum, payload -
the same bytes ground_probe.build_cmd puts on the TC socket and the target
app parses.

Times are absolute SCT seconds and may carry a fraction - the ORRERY tag
law (mission graft, 2026-12): the entry header's two u16 halves hold
(seconds, fraction of a second in 1/65536 s), not the halves of a u32
second count, so a tag of T+0.3 fires on the frame whose timecode reads
T+0.3 instead of the one after it. The fraction is encoded by FLOOR: a tag
never encodes later than requested, and whole-second tags - every legacy
client - are the fraction-zero case, unchanged in meaning from the old
law's integers. LAW v2 (2026-12-07): the seconds half is a u32 - CFE_TIME's
own width - so the ceiling is 2^32-1 s (~136 y) and a stored ladder spans
weeks-to-months, the owner's reach. A tag past even THAT is refused here,
the only door that can refuse it, because the wire cannot express it.

The Phase 0 clock law still makes SCT equal sim seconds on this testbed
(STCF pinned 0, MET set to the frame timecode with microsecond resolution
every frame), so a composed tag fires on the first frame whose timecode
is at or past it - frame-exact for tags on the frame grid, which is every
tag this yard composes.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field

from codegen.eds2cosmos import build_eds, command_dictionary, mission_packets
from codegen.eds_model import Leaf, Packet, Padding
from sim.ground_probe import CFS, MISSION_DEFS

# table limits, from the mission's own EDS config (orrery_defs/eds/config.xml)
SC_MAX_ATS_CMDS = 1000
# SC_ATS_BUFF_SIZE counts uint16s, so the buffer is 8000 * 2 bytes - and the
# registered size is what a LOAD's NumBytes must equal, so this number is not
# a guess: upstream's staged sc_ats1.tbl is 16116 B = 116 header + 16000 data.
ATS_BUFF_BYTES = 8000 * 2
ATS_HDR_BYTES = 8  # SC_AtsEntryHeader_t v2: TimeTag_Secs(u32), CmdNumber(u16), TimeTag_Frac(u16)
ATS_TAG_MAX_SECS = 2**32 - 1  # the seconds half's own u32 limit (~136 y of MET, ORRERY law v2)
# The Append ATS table (SC.APPEND_TBL): the craft registers it at
# SC_APPEND_BUFF_SIZE32 * 4 bytes, where SC_APPEND_BUFF_SIZE32 = SC_APPEND_BUFF_SIZE / 2
# and the mission's DEFAULT_SC_INTERFACE_APPEND_BUFF_SIZE = 4000 uint16s (half the ATS,
# mission/apps/sc/fsw/inc/sc_interface_cfg.h). LOAD's NumBytes must equal the
# registration, so - like ATS_BUFF_BYTES - this number is read from the craft, not guessed.
APPEND_BUFF_BYTES = 4000 * 2
# The table object's name, exactly as the craft registers it: the ATS pair gets
# an index suffix at registration (ATS_TBL1, ATS_TBL2), the append table is a
# singleton - no suffix. "SC." is the ground's prefix for a fully qualified
# table name in CFE_TBL LOAD/VALIDATE/ACTIVATE.
APPEND_TABLE_NAME = "SC.APPEND_TBL"
ATS_TAG_FRAC_SCALE = 65536  # the fraction half's units: 1/65536 s per count

# CFE table image header, measured from the fleet's own table files
_CFE_MAGIC = 0x63464531  # 'cFE1'
_CFE_SUBTYPE_TBL = 8
_CFE_HDR_LEN = 64
_CFE_SPACECRAFT_ID = 66  # the 'B' of this mission, as elf2cfetbl stamps it
_CFE_PROCESSOR_ID = 1
_DESC_BYTES = 32
_TBL_NAME_BYTES = 40
_IMAGE_HDR_BYTES = 116  # FS header(64) + Reserved + Offset + NumBytes + Name(40)


class AtsComposeError(Exception):
    """A sequence the ground refuses to build. Nothing ships to the craft."""


def cfe_fold(image: bytes) -> int:
    """The cFE checksum fold: 0xFF XOR every byte; a good image folds to 0.

    This is what the craft runs over a stored command at the fire
    (CFE_MSG_ComputeCheckSum, called by CFE_MSG_ValidateChecksum from
    SC_StartAtsCmd's path), and it is why the composer checks it rather than trusting
    whoever built the bytes: a failed fold is not a warning, it is that command skipped
    AND the whole sequence aborted ("ATS Command Failed Checksum", then "ATS A
    Aborted" - measured on the second ATS flight, where the ground had stamped the
    classic sum and this core folds XOR).
    """
    fold = 0xFF
    for byte in image:
        fold ^= byte
    return fold


def load_dictionary() -> tuple[dict[tuple[int, int], tuple[str, int]], dict[str, Packet]]:
    """(dictionary rows, command packets by name) from the live EDS.

    The identical input chain the flight dictionary is emitted from
    (eds2cosmos main), so ground and flight dictionaries cannot drift:
    the same call that builds a command validates the composer's right
    to build it.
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
    """Encode payload items in EDS order: kwargs per leaf, padding zeroed.

    Padding (all three shapes the EDS uses - a PaddingEntry, a leaf named
    "Padding", and an explicit uint8 array named "Pad") carries no meaning
    to refuse or to lie with; it is the struct's own slack and ships zeroed,
    exactly as the C initializers in upstream's sample tables leave it.
    """
    if not items:
        if args:
            raise AtsComposeError(f"{name} takes no arguments, got {sorted(args)}")
        return b""
    if args is None:
        missing = [i.name.rsplit(".", 1)[-1] for i in items if not _is_padding(i)]
        raise AtsComposeError(f"{name} needs arguments {missing}")
    args = dict(args)
    # A frame stamp defaults to "on arrival": a stored ceremony is written
    # offline, and its author cannot know which frame the craft will be
    # flying when it fires. The stamped form belongs to the anchored flight
    # client, which knows its own frame and sends with a frame of lead.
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

    A Padding item (PaddingEntry, whatever it is called), a leaf named
    "Padding"/"Pad" (the named filler), or the indexed leaves a uint8 "Pad"
    array expands into (Pad_0, Pad_1...).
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

    Names are dictionary names: "FCS_CMD.EnableCmd" for FC-dispatched
    packets, "FCS_SET_GAIN" for payload packets. Refusals are the sps
    upload law relocated: unknown name, or an argument set that does not
    pack to the dictionary's exact payload length.
    """
    if rows is None or by_name is None:
        rows, by_name = load_dictionary()

    # dictionary name -> (msgid, fc): exact for FC-dispatch ("PKT.Sub"), or
    # the whole packet at FC 0 when a name IS a packet.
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

    The second may carry a fraction (ORRERY tag law - see the module
    docstring); encoding happens in image(), by floor, at 1/65536 s.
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
        """Append (absolute SCT second, wire image); the time law is checked here.

        The time law (ORRERY tag law v2): a tag is absolute seconds and may
        carry a fraction; the seconds half is a u32, so the ceiling is
        2^32-1 s (~136 y) and a tag past it is refused here - the wire cannot
        express it and the craft cannot misread it, but a ground that
        shipped it would be shipping a lie. Negative tags and non-numbers
        are refused the same way. Ties remain legal (same-instant FIFO,
        as SC walks the sorted list).

        The image is checked as a WIRE image, not as a suggestion: sc folds a checksum
        over each stored command at the fire, and a failed fold skips that command and
        aborts the whole ATS - so a byte sequence that does not carry the craft's own
        checksum never leaves the ground. The deliberate lies this bench flies are about
        MEANING (an unknown function code, a gain that spins the loop), which is the
        target app's refusal to make; corrupting an image is nobody's law and the
        composer says so.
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
        """The (seconds u16, fraction u16) pair the entry header holds.

        FLOOR by law: the fraction never rounds up, so a tag never
        encodes later than requested - it fires on the first frame at or
        past its own instant, never before it. Whole seconds are the
        fraction-zero case: every legacy client's table is bit-identical
        in meaning to the old law's integers.

        The fraction cannot overflow the u16: time_s - floor(time_s) is
        exact (Sterbenz - the two are within a factor of two, and the
        floor is a small integer), and scaling by 65536 is a power-of-two
        scale that stays exact, so the product lands in [0, 65536) and its
        floor is a legal u16. No clamp is carried for a case the arithmetic
        cannot reach.
        """
        secs = math.floor(time_s)
        frac = math.floor((time_s - secs) * ATS_TAG_FRAC_SCALE)
        return secs, frac

    def segment_bytes(self) -> int:
        """Bytes the CRAFT merges from these rows: headers, images, word padding.

        The number an APPEND is graded by: SC_ProcessAppend grows AtsSize by the
        segment it copies, so AtpFreeBytes must fall by exactly this - no
        terminator (the craft writes its own), no table header (the ground's).
        The arithmetic is image()'s, kept in one place so the two can never
        disagree about what a row costs.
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
            body += struct.pack("<IHH", secs, num, frac)  # ORRERY law v2 wire shape, 8 B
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
    """The PACKED u64 tag the craft compares against - ``SC_PackAbsTime`` in Python.

    Rows carry ``[Secs u32][CmdNum u16][Frac u16]`` on the wire, but the sequencer's
    own arithmetic - the comparison a JUMP_ATS is decided by, ``NextAtsTime`` in
    housekeeping, the time-index list - runs on ONE 64-bit value:

        tag = (secs << 16) | (subseconds >> 16)

    with the fraction in 1/65536 s (``sc_utils.c``; the unpack is the exact inverse).
    So a ground that speaks a jump in plain seconds, or in ``CFE_TIME``'s own 2^-32
    fraction, is off by a factor of 65536 - and the craft would accept the command
    and jump to a year nobody asked for. Saturation is the craft's law too: past
    ``ATS_TAG_MAX_SECS`` the pair becomes (max, 65535), because a tag that wrapped
    would read as a time in the past and silently become a skipped row.

    The (secs, frac) pair comes from the SAME encoder that stamps the rows, so a
    jump aimed at a row lands on that row's tag by construction, not by two bits of
    arithmetic agreeing by luck.
    """
    secs, frac = AtsSequence._encode_tag(time_s)
    if secs > ATS_TAG_MAX_SECS:
        return (ATS_TAG_MAX_SECS << 16) | (ATS_TAG_FRAC_SCALE - 1)
    return (secs << 16) | frac
