"""COMMAND-COUNT C4: the duplicate APPEND, and the pins that keep its leg honest.

The count law exists for one harm: a command that reaches the craft twice is obeyed
twice. C1 proved the door refuses a replayed frame, C2 put a stamper on the operator's
wire and C3 paired the door with the horizon - all of it on housekeeping pulls, where a
duplicate costs nothing but a number. This leg runs where a duplicate costs a MISSION:
the append seat, with a ladder loaded, running, and freshly merged. The bench replays
the very ``APPEND_ATS`` the craft obeyed, under the count that frame already carried,
and grades the harm that did not happen.

A leg like this can go soft in four ways, and each is pinned here rather than trusted:

  * **it could send a NEW command and call it a replay.** Only ``send_replay`` writes the
    same bytes under the count they already carried, and the tag it writes has to be the
    one the obeyed frame actually used - read off the client after the send, never typed;
  * **it could refuse to say WHICH door said no.** One copy of a segment is what BOTH an
    ``gs_tcp`` refusal and an sc guard produce. The frame dies before the software bus, so
    sc must show nothing at all - no charge, no second "entries appended" - while the
    bridge's own account moves by exactly one;
  * **it could grade words the craft does not own.** Every needle is pinned to the
    ``CFE_EVS_SendEvent`` that prints it (C3's grammar: a value counts as spoken only when
    the call itself spells it), and every ledger field the bench decodes has to be a
    member of the C struct that publishes it;
  * **it could relax the seat to make room for itself.** The append rung's own arithmetic
    - four FCS commands, four fired rows, ``AtpFreeBytes`` down by exactly one segment -
    is the harm witness, because a duplicate that OBEYED would move every one of them.

And the limit is part of the law, so it is pinned too: the door refuses a REPLAYED
STREAM. A deliberate re-issue carries a fresh count and is obeyed; deciding whether a
maneuver runs twice stays the ladder's job, not the bridge's.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FLIGHT = REPO / "sim/append_flight.py"
GATE_C = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp.c"
GS_APP_H = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_app.h"
SC_ATSRQ_C = REPO / "cfs_mission/mission/apps/sc/fsw/src/sc_atsrq.c"
BUS_MSG_H = REPO / "cfs_mission/mission/orrery_defs/inc/orrery_bus_msg.h"
SEAT_SH = REPO / "scripts/fly_append.sh"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _event_calls(source: str, file: str) -> list[tuple[str, list[str]]]:
    """Per console event in `source`: the format string's static text, and the values it spells.

    The static text is the leading run of adjacent C string literals - what the craft
    prints verbatim. A `%s`/`%lu` filled from a literal in the same call contributes a
    value a bench may rely on; one filled from a function does not (C3 measured this on
    "LINK GATE bypass ENGAGED"). Same rule, applied to C4's needles.
    """
    calls: list[tuple[str, list[str]]] = []
    for body in re.findall(r"CFE_EVS_SendEvent\((.*?)\);", source, re.DOTALL):
        literals = list(re.finditer(r'"((?:[^"\\]|\\.)*)"', body))
        if not literals:
            continue
        static = [literals[0].group(1)]
        pos = literals[0].end()
        for match in literals[1:]:
            while pos < len(body) and body[pos].isspace():
                pos += 1
            if match.start() != pos:
                break  # the format string is over; what follows fills its holes
            static.append(match.group(1))
            pos = match.end()
        spelled = [v for pair in re.findall(r'\?\s*"([^"]*)"\s*:\s*"([^"]*)"', body) for v in pair]
        calls.append(("".join(static), spelled))
    assert calls, f"no console events found in {file}: the pin itself is broken"
    return calls


def _phrase_is_spoken(needle: str, source: Path) -> None:
    """A verdict may rest only on words a `CFE_EVS_SendEvent` actually prints."""
    words = [word for word in re.split(r"[^A-Za-z0-9=_]+", needle) if word]
    assert words, f"{needle!r} carries no word to look for"
    for static, spelled in _event_calls(_source(source), source.name):
        haystack = f"{static} {' '.join(spelled)}"
        if words[0] in static and all(word in haystack for word in words):
            return
    raise AssertionError(
        f"{needle!r} is graded off the console, but no CFE_EVS_SendEvent in {source.name} prints it"
    )


def test_the_leg_replays_the_frame_rather_than_issuing_a_new_one() -> None:
    """The replay must be the same bytes under the tag the obeyed frame carried.

    `send_packet` numbers the frame it writes, so a second call is a NEW command - which
    is a legitimate thing to send and a completely different question. The count the
    replay stamps has to be the number the craft already spent, read off the client after
    the append went out, or the leg would be testing a gap in the window instead of a
    retransmission.
    """
    flight = _source(FLIGHT)
    assert '.send_replay(rungs["append"], fl.append_gcc)' in flight, (
        "the C4 leg no longer replays the append frame: it must send THESE bytes under THIS tag"
    )
    assert flight.count('send(rungs["append"])') == 1, (
        "the seat sends APPEND_ATS twice through the counting path: the second send is a "
        "fresh command, and a fresh command is not a retransmission"
    )
    taken = re.search(r"send\(rungs\[\"append\"\]\)\n\s*fl\.append_gcc = client\.gcc", flight)
    assert taken, (
        "the replayed tag is not taken from the client immediately after the obeyed send: "
        "a typed constant would let the leg replay a count the craft never saw"
    )
    assert len(re.findall(r"fl\.append_gcc\s*=", flight)) == 1, (
        "the replayed tag is written more than once: the number a retransmission carries "
        "has exactly one honest source, the send that the craft obeyed"
    )


def test_the_leg_reads_its_own_receipt_before_it_replays() -> None:
    """A replay is graded against the window AS REPORTED, and the report lags the frame.

    The bridge emits its row on ITS cadence, so the newest row the bench holds can predate
    the merge. Flight one did exactly that: baseline vcc=8 while the obeyed append was
    gcc=9, so the merge's own accept looked like the duplicate's work and the leg called an
    obeyed command a refusal. C3 learned the same lesson on the door bench - wait for the
    row that reports YOUR command - and it is pinned here because the mistake is invisible
    offline and costs a live flight.
    """
    flight = _source(FLIGHT)
    arm = flight[flight.index('fl.stage == "replay" and') : flight.index('fl.stage == "replayed"')]
    assert 'row["vcc"] == fl.append_gcc' in arm, (
        "the leg arms from whatever row is newest: a baseline older than the merge charges "
        "the merge's own accept to the replay"
    )
    assert "fl.ledger_rows[-1]" not in arm, (
        "the baseline is the last row off the wire again - the stale-baseline mistake, with "
        "a cadence the ground does not own underneath it"
    )
    assert "fl.ledger_mark = index + 1" in arm, (
        "the refusal search does not start strictly after the baseline row, so it can be "
        "satisfied by the very row it was measured from"
    )
    verify = flight[flight.index("def _verify") :]
    assert "another ground spent a count" in verify or "second ground" in verify, (
        "a moved window is blamed on the duplicate without naming the other explanation: "
        "a station and a bench can share one vehicle, and those two need different answers"
    )


def test_the_refusal_is_attributed_to_the_bridge_not_to_a_downstream_guard() -> None:
    """One copy of a segment is what BOTH answers look like, so the leg must say which.

    `gs_tcp` throws the frame away before it reaches the software bus: the bridge's
    account moves by exactly one lost frame, its `Accepted` and `Vcc` do not move at all,
    and sc shows nothing - no error charge, no second "entries appended". If a future
    change moved the check downstream (or the frame reached sc), this leg is the thing
    that would notice, so each of those claims is written down as a grade.
    """
    flight = _source(FLIGHT)
    verify = flight[flight.index("def _verify") :]
    for needle, claim in [
        ('now_row["gcc_lost"] != was["gcc_lost"] + 1', "exactly one frame lost, not a batch"),
        ('now_row["accepted"] != was["accepted"]', "the duplicate bought no accept"),
        ('now_row["vcc"] != was["vcc"]', "the window did not move on a refused frame"),
        ('sc["err"] != fl.replay_sc_err', "sc was never reached (no error charge)"),
        ("fl.free_after != fl.replay_free", "a refused append took no room in the ladder"),
        ("if extra:", "no second 'entries appended' after the replay"),
        ('"CMD REJECTED gcc="', "the refusal is on the console, not only in a counter"),
        ('now_row["bad_gcc"] != fl.append_gcc', "the refusal names THIS bench's frame"),
        ('now_row["bad_msgid"] != sc_msgid', "and the message id it threw away"),
        ("fl.recovery_row is None", "the next lawful frame still lands"),
    ]:
        assert needle in verify, f"C4 no longer grades {claim}: {needle!r}"


def test_the_ledger_fields_the_bench_decodes_are_declared_by_the_craft() -> None:
    """Python reads `GS_TCP_VCC_TLM` by name; the names belong to the C struct.

    The row is the evidence for every C4 claim, so a rename in `orrery_bus_msg.h` has to
    break a test rather than silently decode a neighbor's bytes.
    """
    header = _source(BUS_MSG_H)
    body = header[header.index("GsTcpVccTlm_Payload_t") - 2000 : header.index("} GsTcpVccTlm_t")]
    declared = set(re.findall(r"\b(uint\d+|uint8)\s+(\w+);", body))
    declared_names = {name for _type, name in declared}
    assert declared_names, "the VCC row's payload struct no longer parses: re-derive this pin"

    flight = _source(FLIGHT)
    decode = flight[flight.index("def _ledger_row") : flight.index("def _fits")]
    read = {name.lstrip(".") for name in re.findall(r'get\(pkt,\s*"(\.\w+)"\)', decode)}
    assert read, "_ledger_row no longer names the fields it reads: the decode is untestable"
    missing = sorted(read - declared_names)
    assert not missing, f"the bench decodes fields the craft never declared: {missing}"


def test_the_command_the_recovery_sends_is_the_one_the_craft_dispatches() -> None:
    """`SEND_VCC_FC = 1` is a quote, not a memory: it must match gs_tcp's dispatch."""
    gate = _source(GATE_C)
    ask = re.search(r"if \(FcnCode == (\d+)\)\s*/\*\s*SEND_VCC", gate)
    assert ask, "gs_tcp no longer dispatches SEND_VCC by a commented FcnCode: re-derive the ask"
    flight = _source(FLIGHT)
    bench = re.search(r"^SEND_VCC_FC = (\d+)", flight, re.MULTILINE)
    assert bench, "the append seat no longer states the ask's function code where it can be read"
    assert bench.group(1) == ask.group(1), (
        f"the bench asks with FcnCode {bench.group(1)}, gs_tcp answers SEND_VCC at "
        f"{ask.group(1)}: the recovery frame would be refused for the wrong reason"
    )


def test_the_needles_the_leg_grades_are_words_the_craft_owns() -> None:
    """Both console claims the C4 leg rests on are printed by the firmware, verbatim."""
    _phrase_is_spoken("CMD REJECTED gcc=", GATE_C)
    _phrase_is_spoken("entries appended", SC_ATSRQ_C)


def test_the_wait_is_sized_to_the_rafts_own_cadence() -> None:
    """The leg waits for a row the craft emits on ITS clock, so the clock is the ruler.

    `gs_tcp` emits the ledger every `GS_TCP_VCC_ROW_SECS` (C3's finding: the account
    streams without being asked). A wait shorter than a couple of periods would fail a
    healthy craft, and a much longer one would only hide that nothing is coming.
    """
    header = _source(GS_APP_H)
    cadence = re.search(r"^#define\s+GS_TCP_VCC_ROW_SECS\s+(\d+)u?", header, re.MULTILINE)
    assert cadence, "the ledger no longer streams on a documented cadence: re-derive the wait"
    secs = int(cadence.group(1))
    flight = _source(FLIGHT)
    wait = re.search(r"^REPLAY_WAIT = ([\d.]+)", flight, re.MULTILINE)
    assert wait, "the replay leg no longer states its wait where a reader can check it"
    seconds = float(wait.group(1))
    assert 2 * secs <= seconds <= 8 * secs, (
        f"the leg waits {seconds:.0f} s for a row emitted every {secs} s: below two periods "
        "is a flake, above eight is a seat that has stopped believing its own law"
    )


def test_the_seats_own_arithmetic_is_still_the_harm_witness() -> None:
    """C4 borrows the rung's numbers instead of softening them.

    A duplicate that OBEYED would add rows: FCS would take five commands, sc would fire
    five entries, and `AtpFreeBytes` would fall by two segments. Those three grades are
    the harm witness, so they stay exactly as the append rung wrote them - and the
    flight's end condition stays where the last row's tag puts it.
    """
    flight = _source(FLIGHT)
    verify = flight[flight.index("def _verify") :]
    assert "fcs_ctr.command != 4" in verify, (
        "the four-command witness is gone: a fifth fire is invisible"
    )
    assert 'sc["ats"] != 4' in verify, (
        "the four-fired-entry witness is gone: a doubled row is invisible"
    )
    assert "spent != segment" in verify, (
        "the exact segment cost is gone: a second merge is invisible"
    )
    assert "log.max_frame >= T_APPEND_NOOP + 8" in flight, (
        "the flight's end condition moved: it is set by the last row's tag, not by a leg "
        "that needs more time"
    )


def test_a_red_leg_names_the_harm_it_saw() -> None:
    """A timeout here means the uplink is at-least-once; the report has to say so."""
    flight = _source(FLIGHT)
    assert "the uplink is still at-least-once" in flight, (
        "the replay timeout no longer names the defect it is the witness for"
    )
    assert "an outage, not a law" in flight, (
        "the recovery timeout no longer says what a refusal that jams the door costs"
    )


def test_the_seat_that_flies_the_leg_is_the_seat_the_registry_describes() -> None:
    """The registry sentence and the script must agree about what the flight does.

    `verify.sh` is how a stranger chooses what to run; a seat that quietly grew its law
    without saying so in the plan line is how a live gate stops meaning its name.
    """
    registry = _source(REPO / "scripts/verify.sh")
    line = next(ln for ln in registry.splitlines() if "|append-ats|" in ln)
    assert "REPLAYED" in line or "replay" in line.lower(), (
        f"the append-ats seat now replays a live APPEND at the door, and its registry "
        f"description does not say so: {line[:120]}..."
    )
    script = _source(SEAT_SH)
    assert "sim.append_flight" in script, "the seat's client moved; the registry line is stale"


def test_the_bench_never_invents_the_condition_it_grades() -> None:
    """C4 grades a duplicate. It may not manufacture one the honest way instead.

    `send_unstamped` (a bare frame) would be refused too - by the BARE rule, which is a
    different law with a different counter (`RejectedBare`) and a different cure. A leg
    that reached for it would pass without ever testing recurrence.
    """
    flight = _source(FLIGHT)
    assert "send_unstamped" not in flight, (
        "the append seat writes bare frames: that refuses a frame for WANT of a count, "
        "not for repeating one"
    )
    tree = ast.parse(flight)
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "send_packet" in calls and "send_replay" in calls, (
        "the seat must send counted frames AND replay one: the leg needs both sides"
    )
