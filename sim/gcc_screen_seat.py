"""COMMAND-COUNT C1d's operator seat: the count screen's promises, graded live.

`tests/test_cosmos_screens.py` proves the screen's rows resolve against the defs IN
THIS REPO. Three things it cannot know, and this seat is those three things:

  THE GEM THAT LOADED   a same-version `cli load` prints "No version change detected"
      and installs nothing (scripts/cosmos_stack.sh says why that verdict is not to be
      trusted). So the grade runs against the station's LOADED dictionary, and the
      shell checks the installed version against the gem this tree just built.
  THE ROW BEING LIVE    all twelve items decode with values, on both birds, from the
      standing fleet's own packets. A screen whose packet never lands is the blank
      cell this rung has been chasing since the link door.
  THE CURE BEING A DOOR an indicator that names a cure nobody can type is decoration.
      Every surface the screen mentions is exercised here, including the two that turn
      out NOT to be doors (below).

THE LEGS, in order (each prints its numbers):

  read       both birds: the loaded dictionary carries GS_TCP_VCC_TLM with every item
             `screens/command_count.txt` names, and the live row decodes them. The
             screen file is the source of the list, so a row added to the screen
             without a def - or a load that skipped the gem - fails HERE.
  cure       the door that answers, and it is not the one the design assumed: the
             station sends `GS_TCP_RESYNC`. Its tag IS the window and the tag is the
             number this ground has already reached, so RESYNCS ticks, VCC becomes
             that number, STATION_NEXT becomes VCC+1, and the NEXT command is OBEYED.
             One command, from the command sender or the API, no script needed.
  desync     a SECOND GROUND re-anchors the vehicle's model of a lawful writer: this
             seat's bench announces a count the station has not reached, and the row's
             STATION_NEXT follows the BENCH while the station keeps its own number.
             That is the row's model-vs-reality distinction, manufactured on purpose.
  refusal    the station's next frame dies OUT OF WINDOW for exactly that reason:
             GCC_LOST +1 while ACCEPTED and VCC do not move, REJECTED_TAGGED +1 with
             REJECTED_BARE unmoved (the station stamps since C2), LAST_BAD_GCC equal to
             the count PREDICTED from the station's own ledger, LAST_BAD_MSG_ID equal to
             the id the generated defs give for the command that was carried.
             And the station's own reply to that frame is a SUCCESS: `cmd` answers as
             soon as the bytes are written. A refusal and an obedience look identical in
             the reply - which is the entire reason this screen exists, measured rather
             than asserted.
  heal       the cure again, from the row: in step means VCC + 1 == STATION_NEXT, and
             the command after it lands. A cure that works once is a fluke.
  no-handles the two surfaces that look like doors and are not, both measured 2026-12-08
             rather than reasoned: `protocol_cmd` is refused outright by the JSON-RPC
             surface ("Cannot call unauthorized methods"), and `interface_cmd` with
             GCC_SYNC answers with a request id and moves NOTHING - graded by sending a
             sync to a wrong count and then having the next command OBEYED under the
             count the station already held. If this leg ever dies on a REFUSAL, the
             door has arrived and the screen's sentences must be retold.
  two lines  the deputy re-baselines through its own interface and the chief's window
             does not twitch; the deputy never once paid for the chief's desync.
  books      the chief's ledger against this seat's own arithmetic, exactly: accepted
             +3, refused-out-of-window +1, tagged refusals +1, bare refusals +0,
             re-baselines +3, and the row ends in step.

WHAT THIS SEAT DOES NOT PROVE, stated plainly:

  * It cannot render a screen - no surface on this station serves screen text - so the
    LAYOUT is graded by reading the file (tests/test_cosmos_screens.py) and the WIRING
    by the loaded dictionary. "An operator saw the box" is out of reach here.
  * The protocol's own door (`GCC_SYNC <count>` on the stamp protocol, which forfeits
    nothing) is reachable only from inside a COSMOS script, and the script runner's
    HTTP surface did not answer this seat (405 at /openc3-script-runner-api/execute).
    The seat grades the REFUSAL it can reach (the JSON-RPC one) and the no-op it can
    reach (`interface_cmd`); the script path itself stays unproven, and the screen says
    so in the same breath as it names the call.
  * The refusal here is a DESYNC under a second ground, not a replay: the door's replay
    law is flown by append-ats (C4), and the gap law by command-count (C1).
"""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path
from typing import Callable, cast

from codegen.eds2cosmos import build_eds
from sim.cosmos_api import login, rpc
from sim.fleet import ports
from sim.ground_probe import CFS, MISSION_DEFS, GroundClient

REPO = Path(__file__).resolve().parents[1]
SCREENS = REPO / "cosmos_plugin" / "targets"
ROW = "GS_TCP_VCC_TLM"
CMD = "OBC_CMD"  # the frame this seat spends: one NOOP, nothing else, nothing physical
# target -> the interface that owns that bird's number line (two satellites, two lines)
BIRDS = {"SAT_CHIEF": "GS_TCP_INT", "SAT_DEPUTY": "GS_TCP2_INT"}
NEEDLES = (
    "VCC",
    "ACCEPTED",
    "REJECTED_TAGGED",
    "REJECTED_BARE",
    "STATION_NEXT",
    "GCC_STATION",
    "GCC_LOST",
    "LAST_BAD_GCC",
    "LAST_BAD_MSG_ID",
    "RESYNCS",
    "MET_SECS_AT_BOOT",
    "ENFORCEMENT",
)


class SeatError(RuntimeError):
    """A demand the craft did not meet. The message names the demand and the row."""


def screen_items(target: str) -> list[str]:
    """Every GS_TCP_VCC_TLM item the hand-written screen promises, in screen order.

    The screen is the source of truth on purpose: this seat exists to catch the screen
    promising something the station cannot deliver, so it must not read a list that
    someone kept in step with the screen by hand.
    """
    path = SCREENS / target / "screens" / "command_count.txt"
    if not path.is_file():
        raise SeatError(f"{target} has no screens/command_count.txt: the count is invisible")
    rows = [
        match.group(1)
        for match in (
            re.match(rf"\s*LABELVALUE\s+{target}\s+{ROW}\s+([A-Z0-9_]+)", line)
            for line in path.read_text(encoding="utf-8").splitlines()
        )
        if match
    ]
    if not rows:
        raise SeatError(f"{path}: not one LABELVALUE row - nothing to grade")
    return rows


def dictionary_items(tok: str, target: str) -> set[str]:
    """The item names in the dictionary the station has LOADED right now."""
    packets = cast("list[dict[str, object]]", rpc(tok, "get_all_telemetry", target))
    for packet in packets:
        if packet.get("packet_name") != ROW:
            continue
        items = cast("list[dict[str, object]]", packet.get("items") or [])
        return {str(item["name"]) for item in items}
    raise SeatError(f"{target}: the LOADED dictionary has no {ROW} - is that gem the one on disk?")


def read_row(tok: str, target: str) -> dict[str, int]:
    """The station's cached row as item -> int, with the craft's own names."""
    rows = cast("list[list[object]]", rpc(tok, "get_tlm_packet", target, ROW))
    raw = {str(name): value for name, value, *_ in rows}
    row: dict[str, int] = {}
    for needle in NEEDLES:
        value = raw.get(needle)
        if value is None:
            raise SeatError(f"{target}: the row does not decode {needle} at all")
        row[needle] = int(str(value))
    row["received"] = int(str(raw.get("RECEIVED_COUNT", 0)))
    return row


def brief(row: dict[str, int]) -> str:
    """The numbers an operator reads, in one line, in the row's own order."""
    return " ".join(f"{key.lower()}={row[key]}" for key in NEEDLES)


def wait_row(
    tok: str,
    target: str,
    demand: Callable[[dict[str, int]], bool],
    what: str,
    timeout: float = 45.0,
) -> dict[str, int]:
    """Poll the row until the demand holds. The row is on a cadence, so waiting is honest.

    The deadline is the craft's `GS_TCP_VCC_ROW_SECS` plus slack for a command crossing
    the bridge: a row reporting a command can only arrive after the command did.
    """
    last: dict[str, int] | None = None
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        last = read_row(tok, target)
        if demand(last):
            return last
        time.sleep(1.0)
    seen = brief(last) if last else "no row at all"
    raise SeatError(
        f"{target}: waited {timeout:.0f}s for {what} and never saw it. Last row: {seen}"
    )


def station_send(tok: str, target: str, command: str) -> object:
    """Write one command through the station and return its reply.

    The reply is `cmd`'s receipt for WRITING: it carries no verdict on whether the
    vehicle obeyed (the `refusal` leg makes that claim with numbers, not adjectives).
    """
    return rpc(tok, "cmd", target, command, {})


def wait_ready(tok: str, target: str, timeout: float = 180.0) -> dict[str, int]:
    """The first row that decodes, or an honest complaint about the silence.

    A mission boot emits the row before anything else, but the station has to connect,
    extract the gem and decode it first, so the seat waits rather than guessing at a
    number. Absence here is the WIRE being dark, which is the same reading the screen
    teaches an operator: never received is never a zero.
    """
    last = "no answer at all"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            row = read_row(tok, target)
            if row["received"] > 0:
                return row
            last = (
                "the dictionary decodes the row but RECEIVED_COUNT is 0: nothing has landed on it"
            )
        except Exception as exc:  # "not yet" has many shapes, one message
            last = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
        time.sleep(2.0)
    raise SeatError(f"{target}: no {ROW} decoded within {timeout:.0f}s ({last}) - the row is dark")


def main(argv: list[str] | None = None) -> int:
    """Fly the operator seat; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", type=int, default=0, help="fleet port block the bench dials")
    args = ap.parse_args(argv)

    chief, deputy = "SAT_CHIEF", "SAT_DEPUTY"
    try:
        tok = login()

        # --- read: the loaded dictionary, then a live row, on both birds ------------
        for target in (chief, deputy):
            promised = screen_items(target)
            loaded = dictionary_items(tok, target)
            missing = [item for item in promised if item not in loaded]
            if missing:
                raise SeatError(
                    f"{target}: the screen reads {missing} but the LOADED dictionary does not "
                    f"decode them - the station is not running the defs on disk "
                    f"(a cached load of an unchanged gem installs nothing)"
                )
            if set(promised) != set(NEEDLES):
                raise SeatError(
                    f"{target}: the screen and this seat disagree about the count book: "
                    f"screen {sorted(promised)} vs seat {sorted(NEEDLES)}"
                )
            print(f"dictionary {target}: the loaded gem decodes all {len(promised)} screen rows")
        for target in (chief, deputy):
            row = wait_ready(tok, target)
            print(f"read {target}: {brief(row)}")
            if row["ENFORCEMENT"] != 1:
                raise SeatError(
                    f"{target}: ENFORCEMENT={row['ENFORCEMENT']} - the bridge is not enforcing the "
                    "count, so every demand below would pass for the wrong reason"
                )

        block = ports(args.instance)
        eds = build_eds(CFS, MISSION_DEFS)
        pkts = {packet.name: packet for packet in eds.packets()}
        resync_mid = pkts["GS_TCP_RESYNC"].msgid
        cmd_mid = pkts[CMD].msgid

        start = read_row(tok, chief)

        # --- cure: the door that actually answers ----------------------------------
        # GS_TCP_RESYNC is exempt from the window law BY MSGID: its tag IS the new
        # baseline, and the tag is the number this ground already spent, so the window
        # comes to the station and the next command is the one the window wants.
        rpc(tok, "cmd", chief, "GS_TCP_RESYNC", {})
        cured = wait_row(
            tok,
            chief,
            lambda row: row["RESYNCS"] > start["RESYNCS"],
            "the RESYNC frame to re-baseline the window (RESYNCS +1)",
        )
        if cured["STATION_NEXT"] != cured["VCC"] + 1:
            raise SeatError(
                f"after the re-baseline the window is not in step: vcc={cured['VCC']} "
                f"but a lawful station would write {cured['STATION_NEXT']}"
            )
        station_send(tok, chief, CMD)
        landed = wait_row(
            tok,
            chief,
            lambda row: row["ACCEPTED"] > cured["ACCEPTED"],
            "the next station command to be OBEYED",
        )
        if landed["VCC"] != cured["VCC"] + 1 or landed["GCC_LOST"] != cured["GCC_LOST"]:
            raise SeatError(
                f"the command after the cure did not land as the law says: {brief(landed)}"
            )
        print(
            f"cure GS_TCP_RESYNC: vcc {start['VCC']}->{cured['VCC']}, resyncs "
            f"{start['RESYNCS']}->{cured['RESYNCS']}, next {landed['STATION_NEXT']}, and the "
            f"command after it was OBEYED (accepted {cured['ACCEPTED']}->{landed['ACCEPTED']})"
        )

        # --- desync: a second ground re-anchors the vehicle's MODEL of the station ---
        # The bench announces a count the station has not reached. It moves the
        # station's shadow and nothing else: the station keeps writing its own numbers,
        # which is exactly the divergence the screen has a line about. Setting the
        # bench's counter by hand is the point - this seat is PLAYING a ground whose
        # number line is elsewhere, and announcing that, not smuggling a frame in.
        before_desync = read_row(tok, chief)
        station_count = before_desync["VCC"]  # in step: the station has spent exactly this
        client = GroundClient(tlm_port=block.beacon, cmd_port=block.uplink)
        try:
            client.gcc = station_count + 10
            announced = client.resync(resync_mid)
            desynced = wait_row(
                tok,
                chief,
                lambda row: row["RESYNCS"] > before_desync["RESYNCS"],
                f"the bench's announcement (gcc={announced}) to re-baseline the window",
            )
            if desynced["VCC"] != announced or desynced["STATION_NEXT"] != announced + 1:
                raise SeatError(
                    f"a second ground's re-baseline did not take as the law says: {brief(desynced)}"
                )
            print(
                f"desync second ground: the vehicle now expects {desynced['STATION_NEXT']} from "
                f"'the station', while this station has spent {station_count} - STATION_NEXT is "
                "a MODEL, and a second writer just moved it"
            )

            # --- refusal: the station's own frame dies, and the station says nothing --
            refused_from = read_row(tok, chief)
            reply = station_send(tok, chief, CMD)
            refused = wait_row(
                tok,
                chief,
                lambda row: row["GCC_LOST"] > refused_from["GCC_LOST"],
                "this station's command to be refused OUT OF WINDOW",
            )
            expected_gcc = station_count + 1  # the count the station had to write next
            if refused["LAST_BAD_GCC"] != expected_gcc:
                raise SeatError(
                    f"the refusal named gcc={refused['LAST_BAD_GCC']}, but the station's ledger "
                    f"says it spent {expected_gcc} (it had reached {station_count})"
                )
            if refused["LAST_BAD_MSG_ID"] != cmd_mid:
                raise SeatError(
                    f"the refusal named msgid={refused['LAST_BAD_MSG_ID']:#06x}, not what I sent "
                    f"({CMD} = {cmd_mid:#06x} per the generated defs)"
                )
            if (
                refused["ACCEPTED"] != refused_from["ACCEPTED"]
                or refused["VCC"] != refused_from["VCC"]
            ):
                raise SeatError(f"a refused frame bought something: {brief(refused)}")
            if refused["REJECTED_BARE"] != refused_from["REJECTED_BARE"]:
                raise SeatError(
                    f"the station wrote a frame with NO count (bare "
                    f"{refused_from['REJECTED_BARE']}->{refused['REJECTED_BARE']}): C2's bill came "
                    "due, and this screen's columns lie until it is paid"
                )
            print(
                f"refusal station frame: vcc held at {refused['VCC']}, accepted at "
                f"{refused['ACCEPTED']}, lost {refused_from['GCC_LOST']}->{refused['GCC_LOST']}, "
                f"gcc={refused['LAST_BAD_GCC']} msgid={refused['LAST_BAD_MSG_ID']:#06x} - and "
                f"the station reported SUCCESS ({str(reply)[:32]})"
            )

            # --- heal: the same cure again, read off the row --------------------------
            rpc(tok, "cmd", chief, "GS_TCP_RESYNC", {})
            healed = wait_row(
                tok,
                chief,
                lambda row: row["RESYNCS"] > refused["RESYNCS"],
                "the second re-baseline (RESYNCS +1)",
            )
            station_send(tok, chief, CMD)
            again = wait_row(
                tok,
                chief,
                lambda row: row["ACCEPTED"] > healed["ACCEPTED"],
                "a command to land after the second cure",
            )
            if again["VCC"] != healed["VCC"] + 1 or again["STATION_NEXT"] != again["VCC"] + 1:
                raise SeatError(
                    f"the second cure did not leave the station in step: {brief(again)}"
                )
            print(
                f"heal again: vcc {refused['VCC']}->{again['VCC']}, accepted "
                f"{healed['ACCEPTED']}->{again['ACCEPTED']}, and the row ends in step "
                f"(vcc+1 = station_next = {again['STATION_NEXT']})"
            )
        finally:
            client.close()

        # --- no-handles: the two surfaces that look like doors -----------------------
        # 1. protocol_cmd is the stamper's real door and the JSON-RPC surface refuses
        #    it. If that ever stops being true, the screen gains a door and must say so.
        try:
            rpc(tok, "protocol_cmd", BIRDS[chief], 1, "GCC_STATUS")
        except Exception as exc:  # the refusal IS the grade
            if "unauthorized" not in str(exc).lower():
                raise SeatError(
                    f"protocol_cmd failed for a NEW reason - the screen may be wrong: {exc}"
                ) from exc
            print(
                f"no-handle protocol_cmd: the API refuses the stamper's own door ({str(exc)[:60]})"
            )
        else:
            raise SeatError(
                "protocol_cmd is now callable over the API: the stamper's GCC_SYNC/GCC_STATUS door "
                "reachable by scripts that are not COSMOS scripts - retell the screen and this seat"
            )
        # 2. interface_cmd answers with a request id and moves the counter NOTHING.
        #    Graded forward rather than by eye: sync to a count 5 BEHIND the window and
        #    send. If the door worked, the frame is refused; it is not, so the sync was a
        #    no-op and the operator's reply meant nothing.
        in_step = read_row(tok, chief)
        reply = rpc(tok, "interface_cmd", BIRDS[chief], "GCC_SYNC", str(in_step["VCC"] - 5))
        station_send(tok, chief, CMD)
        try:
            after = wait_row(
                tok,
                chief,
                lambda row: row["ACCEPTED"] > in_step["ACCEPTED"],
                "the command after a phony sync to be OBEYED",
            )
        except SeatError as exc:
            raise SeatError(
                "this leg demanded OBEY because the station's counter was left where the window "
                f"expected it (vcc={in_step['VCC']}). Nothing landed, so either interface_cmd "
                "reached the stamp protocol and moved the counter to "
                f"{in_step['VCC'] - 5} - the door has ARRIVED, retell the screen and this seat - "
                "or the station lost the window for a reason this seat did not create. "
                f"{exc}"
            ) from exc
        print(
            f"no-handle interface_cmd: replied {reply!r} and moved nothing - the next frame "
            f"still carried the count the station held (gcc={after['VCC']}) and was obeyed"
        )

        # --- two lines: each bird's window is its own -------------------------------
        chief_now = read_row(tok, chief)
        dep_start = read_row(tok, deputy)
        rpc(tok, "cmd", deputy, "GS_TCP_RESYNC", {})
        dep_synced = wait_row(
            tok,
            deputy,
            lambda row: row["RESYNCS"] > dep_start["RESYNCS"],
            "the deputy's own window to re-baseline",
        )
        chief_after = read_row(tok, chief)
        for needle in ("VCC", "RESYNCS", "STATION_NEXT", "GCC_LOST"):
            if chief_after[needle] != chief_now[needle]:
                raise SeatError(
                    f"the deputy's re-baseline moved the chief's {needle}: {chief_now[needle]} -> "
                    f"{chief_after[needle]} - two satellites must never share a number line"
                )
        if (
            dep_synced["GCC_LOST"] != dep_start["GCC_LOST"]
            or dep_synced["ACCEPTED"] != dep_start["ACCEPTED"]
        ):
            raise SeatError(f"the deputy paid for the chief's traffic: {brief(dep_synced)}")
        print(
            f"two lines: {BIRDS[deputy]} re-baselined the deputy (vcc {dep_start['VCC']}->"
            f"{dep_synced['VCC']}, resyncs {dep_start['RESYNCS']}->{dep_synced['RESYNCS']}) and "
            f"the chief held (vcc={chief_after['VCC']} resyncs={chief_after['RESYNCS']}); the "
            f"deputy paid nothing (lost={dep_synced['GCC_LOST']} accepted={dep_synced['ACCEPTED']})"
        )

        # --- books: the chief's ledger against this seat's own arithmetic -------------
        end = read_row(tok, chief)
        wanted = {
            "ACCEPTED": 3,  # the cure's, the heal's, the phony-sync's
            "GCC_LOST": 1,  # the second ground's doing
            "REJECTED_TAGGED": 1,
            "REJECTED_BARE": 0,  # the station stamps: C2's bill stays closed
            "GCC_STATION": 0,
            "RESYNCS": 3,  # cure, bench announcement, heal
        }
        moved = {key: end[key] - start[key] for key in wanted}
        wrong = {key: (value, wanted[key]) for key, value in moved.items() if value != wanted[key]}
        if wrong:
            raise SeatError(
                "the books do not close against what this seat sent: "
                + ", ".join(
                    f"{key} moved {got}, expected {want}" for key, (got, want) in wrong.items()
                )
                + f". First row {brief(start)} / last row {brief(end)}"
            )
        if end["STATION_NEXT"] != end["VCC"] + 1:
            raise SeatError(
                f"left the station OUT OF STEP: vcc={end['VCC']} next={end['STATION_NEXT']}"
            )
        print(
            f"books: accepted +{moved['ACCEPTED']}, out-of-window +{moved['GCC_LOST']}, tagged "
            f"+{moved['REJECTED_TAGGED']}, bare +{moved['REJECTED_BARE']}, re-baselines "
            f"+{moved['RESYNCS']}, in step at the end (vcc={end['VCC']} next={end['STATION_NEXT']})"
        )
    except SeatError as exc:
        print(f"GCC SCREEN SEAT FAILED: {exc}")
        return 1

    print(
        "GCC SCREEN SEAT OK: the screen's twelve rows decode on both birds, the cure answers, "
        "a second ground's desync dies out of window and names its frame, the station's reply is "
        "no verdict, the two fake doors stay fake, and each bird keeps its own number line"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
