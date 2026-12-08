"""ATS APPEND: the second door into a stored ladder (ground law + craft law pins).

Append is a TABLE wearing a different label: compose an image for
``SC.APPEND_TBL`` (registered at 8 000 B - half the ATS, read from the craft's
headers), walk the SAME put/LOAD/VALIDATE/ACTIVATE ladder, and upon activation
the table services themselves send sc a Manage-Table request that runs
``SC_UpdateAppend`` (EID 97). Then ``SC_APPEND_ATS {AtsNum}`` (CC 11) merges it
into the target ATS (EID 98), or refuses the whole thing with words:

  * 100 - the target ATS is empty;
  * 101 - the append table is empty (a load cannot even VALIDATE empty:
    the shared verifier says "table is empty" first);
  * 102 - it does not fit, naming all four numbers.

The merge (``SC_ProcessAppend``) copies the segment to the end of the ATS
buffer, grows AtsSize (AtpFreeBytes follows), rebuilds the TIME-SORTED index -
appended rows interleave by time, they do not have to come after - and if the
target was executing, restarts it from NOW: every past entry is marked SKIPPED,
the already-executed ones included (upstream's own comment says so), and the
graft's skip voice (EID 140) names the whole range the restart lost. Refused
whole, fired whole; the bench (sim/append_flight.py) flies it.

Numbering is the ground's duty: the merge keys rows by COMMAND NUMBER, and a
reused number silently replaces the live entry's offset record ("count only
new commands, not replaced commands") - so an append image numbers from
``cmd_start`` clear of the running ladder's used numbers.
"""

from __future__ import annotations

import re
import struct

from sim.ats_compose import (
    APPEND_BUFF_BYTES,
    APPEND_TABLE_NAME,
    ATS_BUFF_BYTES,
    ATS_HDR_BYTES,
    ATS_TAG_FRAC_SCALE,
    ATS_TAG_MAX_SECS,
    AtsComposeError,
    AtsSequence,
    build_command,
    pack_tag,
)
from sim.parts import REPO

SC_DIR = REPO / "cfs_mission/mission/apps/sc"
FCNCODES = (SC_DIR / "fsw/inc/sc_fcncodes.h").read_text(encoding="utf-8")
EVENTS = (SC_DIR / "fsw/inc/sc_events.h").read_text(encoding="utf-8")
LOADS = (SC_DIR / "fsw/src/sc_loads.c").read_text(encoding="utf-8")
ATSRQ = (SC_DIR / "fsw/src/sc_atsrq.c").read_text(encoding="utf-8")
INT_CFG = (SC_DIR / "fsw/inc/sc_internal_cfg.h").read_text(encoding="utf-8")
IFACE_CFG = (SC_DIR / "fsw/inc/sc_interface_cfg.h").read_text(encoding="utf-8")
APP_H = (SC_DIR / "fsw/src/sc_app.h").read_text(encoding="utf-8")
FLIGHT = (REPO / "sim/append_flight.py").read_text(encoding="utf-8")

APPEND_NAME = APPEND_TABLE_NAME  # the composer owns the name; this file just uses it

# Every .c the SC graft builds from: an event id's meaning lives in the call that
# sends it, not only in the number.
SC_SRC = {p.name: p.read_text(encoding="utf-8") for p in (SC_DIR / "fsw/src").glob("*.c")}


def _event_messages(symbol: str) -> list[str]:
    """Every message the craft sends with this event id, from its own SendEvent calls.

    Adjacent literals are ONE message in C (the skip voice is written across two),
    so every literal inside the call is joined.
    """
    found: list[str] = []
    for text in SC_SRC.values():
        for hit in re.finditer(rf"CFE_EVS_SendEvent\(\s*{symbol}\b", text):
            depth, index = 1, hit.end()
            while index < len(text) and depth:
                if text[index] == "(":
                    depth += 1
                elif text[index] == ")":
                    depth -= 1
                index += 1
            call = text[hit.start() : index]
            literals = re.findall(r'"((?:[^"\\]|\\.)*)"', call)
            if literals:
                # the symbol is an identifier, not a literal: every literal in the
                # call belongs to the message (adjacent ones are concatenated by C)
                found.append("".join(literals))
    if not found:
        raise AssertionError(
            f"nothing sends {symbol}: the bench grades an event that does not exist"
        )
    return found


def _bench_eids(text: str) -> dict[str, int]:
    """The EID constants a bench declares at module level (single or tuple form)."""
    declared: dict[str, int] = {}
    pattern = re.compile(
        r"^(EID[A-Z_]+(?:\s*,\s*EID[A-Z_]+)*)\s*=\s*(\d+(?:\s*,\s*\d+)*)\s*(?:#.*)?$"
    )
    for line in text.splitlines():
        hit = pattern.match(line)
        if hit:
            names = [n.strip() for n in hit.group(1).split(",")]
            numbers = [int(n) for n in hit.group(2).split(",")]
            declared.update(zip(names, numbers, strict=True))
    return declared


# bench constant -> (the craft's own symbol, the phrase that bench listens for)
FLIGHT_IDS = {
    "EID_SKIP_VOICE": ("SC_ATS_SKIPPED_ROWS_INF_EID", "overtaken by the clock"),
}
REFUSAL_IDS = {
    "EID_TGT_EMPTY": ("SC_APPEND_CMD_TGT_ERR_EID", "ATS table is empty"),
    "EID_SRC_EMPTY": ("SC_APPEND_CMD_SRC_ERR_EID", "Append table is empty"),
    "EID_FIT": ("SC_APPEND_CMD_FIT_ERR_EID", "ATS size ="),
    "EID_COUNTED": ("SC_UPDATE_APPEND_EID", "Update Append ATS Table"),
    "EID_MERGED": ("SC_APPEND_CMD_INF_EID", "ATS entries appended"),
}
DRAIN_IDS = {
    "EID_NOT_LDED": ("SC_SWITCH_ATS_CMD_NOT_LDED_ERR_EID", "Destination ATS Not Loaded"),
    "EID_PEND": ("SC_SWITCH_ATS_CMD_INF_EID", "Switch ATS is Pending"),
    "EID_IDLE": ("SC_SWITCH_ATS_CMD_IDLE_ERR_EID", "Switch ATS Rejected"),
    "EID_SWITCHED": ("SC_ATS_SERVICE_SWTCH_INF_EID", "ATS Switched from"),
    "EID_COMPLETED": ("SC_ATS_COMPL_INF_EID", "Execution Completed"),
    "EID_SKIP_VOICE": ("SC_ATS_SKIPPED_ROWS_INF_EID", "overtaken by the clock"),
}
JUMP_IDS = {
    "EID_STOPPED": ("SC_JUMPATS_CMD_STOPPED_ERR_EID", "All ATS commands were skipped"),
    "EID_RESUMED": ("SC_JUMP_ATS_INF_EID", "Next ATS command time in the ATP"),
    "EID_NOT_ACT": ("SC_JUMPATS_CMD_NOT_ACT_ERR_EID", "ATS Jump Failed"),
    "EID_LIST_ENTRY": ("SC_JUMPATS_CMD_LIST_INF_EID", "Jump time less than or equal"),
    # the same voice the restart law uses, at its OTHER site: a jump that passes rows
    "EID_SKIP_VOICE": ("SC_ATS_SKIPPED_ROWS_INF_EID", "row(s) passed by"),
}
ROLLOVER_IDS = {
    "EID_SWITCH_PEND": ("SC_SWITCH_ATS_CMD_INF_EID", "Switch ATS is Pending"),
    "EID_SWITCHED": ("SC_ATS_SERVICE_SWTCH_INF_EID", "ATS Switched from"),
    "EID_APPEND_MERGED": ("SC_APPEND_CMD_INF_EID", "ATS entries appended"),
    "EID_COUNTED": ("SC_UPDATE_APPEND_EID", "Update Append ATS Table"),
    "EID_SKIP_VOICE": ("SC_ATS_SKIPPED_ROWS_INF_EID", "overtaken by the clock"),
}


def _define(header: str, name: str) -> str:
    hit = re.search(rf"#define {name}\s+(\S+)", header)
    if hit is None:
        raise AssertionError(f"{name} is gone from the craft header")
    return hit.group(1)


def test_the_append_door_reads_its_numbers_from_the_craft() -> None:
    """CC, EIDs, name, size: the ground's constants are the craft's constants."""
    assert _define(FCNCODES, "SC_APPEND_ATS_CC") == "11"
    for name, want in {
        "SC_UPDATE_APPEND_EID": "97",
        "SC_APPEND_CMD_INF_EID": "98",
        "SC_APPEND_CMD_ARG_ERR_EID": "99",
        "SC_APPEND_CMD_TGT_ERR_EID": "100",
        "SC_APPEND_CMD_SRC_ERR_EID": "101",
        "SC_APPEND_CMD_FIT_ERR_EID": "102",
    }.items():
        assert _define(EVENTS, name) == want, name

    # the registered name is the singleton APPEND_TBL (no %d suffix - unlike
    # ATS_TBL1/2, there is exactly one append table), prefixed by the app.
    assert 'DEFAULT_SC_INTERNAL_APPEND_TABLE_NAME "APPEND_TBL"' in INT_CFG
    registered = _define(INT_CFG, "DEFAULT_SC_INTERNAL_APPEND_TABLE_NAME").strip('"')
    assert APPEND_TABLE_NAME == f"SC.{registered}"  # the ground's name IS the craft's
    # ... and the size the craft REGISTERS is what a LOAD's NumBytes must equal:
    # SC_APPEND_BUFF_SIZE32 * 4, SC_APPEND_BUFF_SIZE32 = SC_APPEND_BUFF_SIZE / 2.
    default = int(_define(IFACE_CFG, "DEFAULT_SC_INTERFACE_APPEND_BUFF_SIZE"))
    assert (default // 2) * 4 == APPEND_BUFF_BYTES == 8000
    # the craft's header says the append buffer is "Half of ATS_BUFF_SIZE"; the
    # ground's two constants must keep that ratio or one door is lying about its size.
    assert default * 2 == int(_define(IFACE_CFG, "DEFAULT_SC_INTERFACE_ATS_BUFF_SIZE"))
    assert APPEND_BUFF_BYTES * 2 == ATS_BUFF_BYTES


def test_an_append_image_is_the_same_format_wearing_another_label() -> None:
    """8116 B total, the label claims SC.APPEND_TBL, the v2 header wire is unchanged."""
    seq = AtsSequence(table_name=APPEND_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=4)
    seq.add_command(20.5, "FCS_CMD.EnableCmd")
    img = seq.image(description="append law pin")
    assert len(img) == 116 + APPEND_BUFF_BYTES
    assert img[:4] == b"cFE1"  # the loader's magic is the file's, not the app's
    # the measured image layout: 64 B FS header, then a 12 B table preamble
    # (three u32s: 0, 0, data length), then the 40 B table name. 64+12+40 = 116.
    assert img[76:116].rstrip(b"\x00") == b"SC.APPEND_TBL"
    # the v2 wire shape at the same offset as the ATS door: [Secs u32][CmdNumber u16][Frac u16]
    secs, num, frac = struct.unpack_from("<IHH", img, 116)
    assert (secs, num, frac) == (20, 4, 32768)
    # the table header's data length equals the REGISTERED size, as ATS taught:
    # a LOAD whose length disagrees with CFE_TBL_Register is refused on the craft.
    assert struct.unpack_from(">I", img, 72)[0] == APPEND_BUFF_BYTES


def test_the_numbering_door_is_the_grounds_duty() -> None:
    """cmd_start numbers rows clear of the live ladder; the default numbers from 1.

    The replace law is the reason (pinned from the craft's own comment): the
    merge keys by command number and a reused number REPLACES the live entry's
    offset record rather than adding a row. So the append image above starts
    at 4, and the ATS door - flown by every bench - still starts at 1.
    """
    assert "count only new commands, not replaced commands" in LOADS
    base = AtsSequence()
    base.add_command(20.0, "FCS_CMD.NoopCmd")
    assert struct.unpack_from("<IHH", base.image(), 116)[1] == 1
    append = AtsSequence(table_name=APPEND_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=2)
    append.add_command(30.5, "FCS_CMD.NoopCmd")
    assert struct.unpack_from("<IHH", append.image(), 116)[1] == 2  # would replace live row 1!


def test_capacity_is_honest_per_door() -> None:
    """The append door refuses at ITS 8 000 B, and names which buffer it means.

    A row is 16 B here (8 B v2 header + an 8 B FCS Noop image), so 500 rows land
    exactly on the buffer: the door must hear "no room for the terminator" one
    row before it hears "past the buffer", and the second refusal must say
    WHICH table it means - an append that silently sized itself as an ATS would
    sail through here and be refused on the craft with a stranger message.
    """
    room = (APPEND_BUFF_BYTES - ATS_HDR_BYTES) // (ATS_HDR_BYTES + 8)  # 499 rows of 16 B
    seq = AtsSequence(table_name=APPEND_NAME, buffer_bytes=APPEND_BUFF_BYTES)
    for k in range(room):
        seq.add_command(10.0 + k, "FCS_CMD.NoopCmd")
    assert len(seq.image()) == 116 + APPEND_BUFF_BYTES

    seq.add_command(9000.0, "FCS_CMD.NoopCmd")  # body lands on 8 000 B exactly
    try:
        seq.image()
    except AtsComposeError as held:
        assert "terminating entry" in str(held)
    else:
        raise AssertionError("a full-to-the-last-byte append composed: no terminator room?")

    seq.add_command(9999.0, "FCS_CMD.NoopCmd")  # one row more: past the buffer itself
    try:
        seq.image()
    except AtsComposeError as held:
        assert APPEND_NAME in str(held) and "8000" in str(held)
    else:
        raise AssertionError("an over-buffer append composed: the append door is open")


def test_the_segment_measure_is_what_the_craft_merges() -> None:
    """AtpFreeBytes falls by the rows' own cost: no table header, no terminator, padding counted.

    The live bench grades the merge on this number, so it is pinned against the
    IMAGE the ground sends rather than against a constant someone typed: the
    image is the segment followed by pure zero padding to the registered size.
    """
    gains = {"Kp_0": 25.0, "Kp_1": 25.0, "Kp_2": 25.0}
    seq = AtsSequence(table_name=APPEND_NAME, buffer_bytes=APPEND_BUFF_BYTES, cmd_start=3)
    seq.add_command(150.0, "FCS_SET_GAIN", gains)
    seq.add_command(200.0, "FCS_CMD.NoopCmd")
    segment = seq.segment_bytes()

    gain_img = build_command("FCS_SET_GAIN", gains)
    noop_img = build_command("FCS_CMD.NoopCmd")
    assert segment == (ATS_HDR_BYTES + len(gain_img)) + (ATS_HDR_BYTES + len(noop_img))

    body = seq.image()[116:]
    assert body[segment:] == b"\x00" * (APPEND_BUFF_BYTES - segment)
    assert body[:segment].rstrip(b"\x00") == body[:segment]  # no hole inside the segment


def test_the_jump_door_speaks_the_crafts_packed_tag() -> None:
    """``pack_tag`` IS ``SC_PackAbsTime`` - the aim of a JUMP_ATS is that arithmetic.

    JUMP_ATS carries ONE number and the craft compares it against entry tags
    (``SC_CompareAbsTime``), so the ground's encoding is not a detail, it IS the
    aim: send plain seconds and the jump lands 65536x away, where the ladder
    "happily" accepts it, skips everything and stops. Three things are pinned
    together here for that reason - the craft's own pack and saturation law, the
    widened payload the struct actually carries, and the fact that the ground's
    jump encoder and its ROW encoder are the same one, so a jump aimed at a row
    lands on that row's tag by construction rather than by two formulas agreeing
    by luck.
    """
    utils = (SC_DIR / "fsw/src/sc_utils.c").read_text(encoding="utf-8")
    assert "(Seconds << 16)" in utils, "SC_PackAbsTime no longer shifts seconds by 16"
    # the inverse is exact at the same 1/65536 s scale, so a packed tag round-trips
    assert "Time.Seconds    = (uint32)(Tag >> 16)" in utils
    assert "Time.Subseconds = (uint32)(Tag & 0xFFFF) << 16" in utils
    assert "Seconds  = SC_ATS_TAG_MAX_SECS;" in utils, "the pack's saturation law is gone"
    # and the jump's payload is wide enough to carry it (v2 widened u32 -> u64)
    msgdefs = (SC_DIR / "config/default_sc_msgdefs.h").read_text(encoding="utf-8")
    jump = msgdefs.split("SC_JumpAtsCmd_Payload_t", 1)[0]
    assert "uint64 NewTime;" in jump, "the jump payload is not carrying the widened tag"

    # the ground agrees with itself: the jump's tag and the row's tag come from ONE
    # encoder, and the pair really is in the image the craft would load - so a jump
    # aimed at a row lands on that row's tag by construction, not by luck
    for moment in (0.0, 22.0, 22.5, 90.25, 60.0 - 1.0 / ATS_TAG_FRAC_SCALE):
        secs, frac = AtsSequence._encode_tag(moment)
        assert pack_tag(moment) == (secs << 16) | frac, f"tag drift at {moment}"
        row = AtsSequence()
        row.add_command(moment, "FCS_CMD.NoopCmd")
        assert struct.pack("<IHH", secs, 1, frac) in row.image(description="t"), (
            f"a row tagged {moment} does not carry the pair pack_tag({moment}) sends"
        )

    # ordering survives packing: the craft compares packed values, so a pack that
    # inverted time would silently reorder the whole plan
    assert pack_tag(90.0) < pack_tag(90.0 + 1.0 / ATS_TAG_FRAC_SCALE) < pack_tag(91.0)

    # saturation, not wraparound: a tag that wrapped would read as the past and be
    # skipped, so the craft clamps and so must the ground
    ceiling = (ATS_TAG_MAX_SECS << 16) | (ATS_TAG_FRAC_SCALE - 1)
    assert pack_tag(float(ATS_TAG_MAX_SECS)) == (ATS_TAG_MAX_SECS << 16)
    assert pack_tag(float(ATS_TAG_MAX_SECS + 1)) == ceiling
    assert pack_tag(5e9) == ceiling, "a beyond-ceiling jump must saturate, never wrap"


def test_no_bench_grades_an_invented_event_id() -> None:
    """Every EID the append benches hardcode is the craft's number AND its words.

    The rollover bench's first flight came back "switch ledger wrong: pend=1,
    switched=0" while the console plainly read ``SC 34: ATS Switched from A to B``:
    the bench had been written from memory and graded EID 82, a number invented
    for a switch that never had one. The failure was loud only because the bench
    counts identities rather than substrings - and it should not take a flight to
    catch a number that was never true. So the number is read from the header that
    builds, and the WORDS from the ``CFE_EVS_SendEvent`` call that carries it: a
    renamed event, a renumbered one, or a bench listening for phrasing the craft
    stopped saying all stop the ladder here, offline, in seconds.

    The teeth are exercised inline, because a pin nobody has seen fail is a rumour:
    the number that shipped wrong (82) must be rejected by this very law.
    """
    for bench, law in (
        ("sim/append_flight.py", FLIGHT_IDS),
        ("sim/append_refusals.py", REFUSAL_IDS),
        ("sim/append_rollover.py", ROLLOVER_IDS),
        ("sim/append_jump.py", JUMP_IDS),
        ("sim/switch_drain.py", DRAIN_IDS),
    ):
        declared = _bench_eids((REPO / bench).read_text(encoding="utf-8"))
        for const, (symbol, phrase) in law.items():
            if const not in declared:
                raise AssertionError(f"{bench} no longer declares {const}: the pin is adrift")
            want = int(_define(EVENTS, symbol))
            got = declared[const]
            if got != want:
                raise AssertionError(
                    f"{bench} grades {const}={got} but the craft's {symbol} is {want}"
                )
            speeches = _event_messages(symbol)
            if not any(phrase in words for words in speeches):
                raise AssertionError(
                    f"{bench} listens for {phrase!r}, but {symbol} ({want}) says {speeches!r}"
                )

    # the mistake this pin exists to make impossible
    wrong = dict(ROLLOVER_IDS)
    wrong["EID_SWITCHED"] = ("SC_ATS_SERVICE_SWTCH_INF_EID", "ATS Switched from")
    assert _bench_eids("EID_SWITCHED = 82")["EID_SWITCHED"] == 82
    assert _bench_eids("EID_SWITCHED = 82")["EID_SWITCHED"] != int(
        _define(EVENTS, wrong["EID_SWITCHED"][0])
    )


def test_the_refusal_law_is_pinned_where_the_bench_reads_it() -> None:
    """Guard order, and the one comment the whole units finding rests on.

    The refusal bench (sim/append_refusals.py) grades three things offline-first:
    that the TARGET guard precedes the SOURCE guard in the craft's own function -
    an operator told "append table is empty" when the real problem is that there
    is no ladder would be sent to the wrong screen - and that the numbers EID 102
    quotes are documented as WORDS. The second is the sentence that makes the
    flight's receipt legible: the craft prints 3960/108/4000 where the ground
    moved 15840/432/16000 bytes, and housekeeping's AtpFreeBytes speaks bytes.
    """
    handler = ATSRQ.split("SC_AppendAtsCmd", 1)[1]
    target = handler.find("ATS table is empty")
    source = handler.find("Append table is empty")
    fit = handler.find("ATS size = %d, Append size = %d, ATS buffer = %d")
    assert 0 < target < source < fit, "the append guards changed order"

    # the craft's own documentation of the number it prints: words, not bytes
    assert "size in 32-bit WORDS" in LOADS
    # and the buffer it prints against is the same buffer the ground sized its image by
    size32 = re.search(r"#define SC_ATS_BUFF_SIZE32\s+\(SC_ATS_BUFF_SIZE\s*/\s*2\)", APP_H)
    assert size32 is not None, "ATS_BUFF_SIZE32 no longer derives from ATS_BUFF_SIZE"
    # DEFAULT 8000 (uint16 units) -> 4000 words -> 16 000 B, which is ATS_BUFF_BYTES
    assert int(_define(IFACE_CFG, "DEFAULT_SC_INTERFACE_ATS_BUFF_SIZE")) * 2 == ATS_BUFF_BYTES


def test_the_merge_law_is_what_the_bench_grades_against() -> None:
    """ProcessAppend's promises, pinned at the source: interleave, restart, re-skip.

    The flight (sim/append_flight.py) is the proof; these strings are the law it
    proves - if the source changes under the bench, these pins stop the change
    quietly becoming a different law.
    """
    assert "rebuild time sorted list of commands" in LOADS  # interleave by time
    assert "re-start the ats" in LOADS  # a running ATP is restarted from NOW
    # the restart's own comment, quoted as it is written (wrapped in the source)
    assert "past due entries" in LOADS
    assert "been executed and all of the new entries with an old time" in LOADS
    # the fit refusal names all four numbers (the bench quotes them back on a refusal)
    assert "Append ATS %c error: ATS size = %d, Append size = %d, ATS buffer = %d" in ATSRQ
    # the empty-target refusal, which the bench flies as its refusal rung
    assert "Append ATS %c error: ATS table is empty" in ATSRQ


def test_the_append_waits_for_a_row_that_actually_fired() -> None:
    """The restart swallows rows the clock passed - fired or not - and the voice says neither.

    `SC_BeginAts(now)` re-marks every past row SKIPPED. Two flights of
    `sim/append_flight.py`, identical code before the merge, decided differently: a restart
    at MET 23.002 re-marked an ENABLE that HAD fired (four FCS commands, the appended
    SET_GAIN found a shut loop at frame 152); a restart at MET 22.517 - half a second
    earlier, between the row's tag 22.000 and the ATP's next poll - swallowed the row
    instead (three FCS commands, the loop never shut, and the gain witness went red). EID
    140 spoke the same sentence in both, because the voice names the RANGE, not what the
    rows did.

    So the ordering the seat's own docstring demands - "an append that means to overtake a
    fired row has to arrive after it" - cannot rest on schedule arithmetic over a measured
    ~19 s table climb. The bench waits for the frame that says the row was obeyed (torque
    fitting the DEFAULT gains: the loop is shut) before it offers the segment, and grades
    the ordering afterwards. A seat that loses a command must say so; a seat that files the
    loss as a skip is the thing this yard distrusts.
    """
    assert "been executed and all of the new entries with an old time" in LOADS
    assert "def _loop_closed(" in FLIGHT, "the precondition is gone: the race is back"
    arm = FLIGHT[FLIGHT.index('fl.stage == "merge" and') : FLIGHT.index('fl.stage == "merging"')]
    assert "_loop_closed(log)" in arm, "the merge stage no longer asks whether the loop shut"
    assert "fl.enabled_at = shut" in arm, "the shut frame is not recorded, so it cannot be graded"
    assert arm.index("_loop_closed(log)") < arm.index('send(rungs["append"])'), (
        "the append goes up before the bench has seen the first row obeyed: that is exactly "
        "the half-second that eats a command"
    )
    verify = FLIGHT[FLIGHT.index("def _verify") :]
    assert "fl.enabled_at < 0" in verify, "an append sent blind is not refused by the report"
    assert "fl.merged_at < fl.enabled_at" in verify, "a merge that overtook an unfired row passes"
    assert "the loss as a skip" in arm, (
        "the wait's failure text must say what the silence means: a swallowed row, filed as a skip"
    )
