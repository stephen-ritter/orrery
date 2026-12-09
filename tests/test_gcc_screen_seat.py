"""Laws about the OPERATOR seat's honesty: the station seat and the gate around it.

The seat itself cannot be flown offline - it needs a station and two flying craft - so
these pins grade the shape of the demands it makes. Three failures are worth guarding,
all of them lessons this yard has already paid for:

  * a leg that MANUFACTURES its own condition instead of meeting it (a bench that
    invents a duplicate can prove nothing about a door that refuses one);
  * a needle typed from memory (a message id quoted as a literal will happily match the
    wrong frame, forever, in green);
  * a red that does not say what its silence means (an operator reading "no row" cannot
    tell a dark downlink from a dead app, and neither can a gate).

Plus the yard's standing law that a live check names a driver script, and the station
law that a load nobody forced installs nothing (scripts/cosmos_stack.sh).
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from sim import gcc_screen_seat as seat

REPO = Path(__file__).resolve().parents[1]
DRIVER = REPO / "scripts" / "phase_screen.sh"


def test_the_screen_is_the_source_of_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seat grades what the SCREEN promises, and both birds promise the whole book.

    If the list were only the seat's own constant, deleting a row from the screen would
    still pass. Reading the screen file is what makes the seat catch the screen - so the
    reader must also refuse a screen that shows nothing, rather than reporting a
    triumphant zero-row match.
    """
    for target in seat.BIRDS:
        promised = seat.screen_items(target)
        assert set(promised) == set(seat.NEEDLES), (
            f"{target}: the screen and the seat disagree about the count book - which one is wrong?"
        )
        assert len(promised) == len(set(promised)) == 12, (
            f"{target}: the count book is twelve rows, no fewer"
        )
    with pytest.raises(seat.SeatError, match="has no screens"):
        seat.screen_items("SAT_Nobody")
    (tmp_path / "SAT_CHIEF" / "screens").mkdir(parents=True)
    (tmp_path / "SAT_CHIEF" / "screens" / "command_count.txt").write_text(
        "# a screen that shows nothing\nSCREEN AUTO AUTO 1.0\nEND\n", encoding="utf-8"
    )
    monkeypatch.setattr(seat, "SCREENS", tmp_path)
    with pytest.raises(seat.SeatError, match="not one LABELVALUE"):
        seat.screen_items("SAT_CHIEF")


def test_the_seat_never_types_a_message_id_from_memory() -> None:
    """Every id the seat demands is read off the defs; a literal here would rot quietly.

    The refusal leg pins LAST_BAD_MSG_ID against the id the generated defs give for the
    command it sent. Hard-coding 6348 would survive a renumber only by lying.
    """
    source = inspect.getsource(seat)
    for typed in ("6348", "0x18cc", "2269", "0x08dd"):
        assert typed not in source.lower(), (
            f"the seat hard-codes a packet id ({typed}): read it off the defs"
        )
    assert 'pkts["OBC_CMD"].msgid' not in source  # via the CMD constant, not a re-typed name
    assert "cmd_mid = pkts[CMD].msgid" in source


def test_a_second_ground_announces_rather_than_smuggles() -> None:
    """The desync leg PLAYS another ground, and says so: it announces with a RESYNC.

    `send_replay` is the door's replay law and belongs to append-ats (C4);
    `send_unstamped` is the bare law. This seat's condition is a second writer whose
    number line is elsewhere, which a station announces with GS_TCP_RESYNC - so the leg
    must use the announcement, and the seat must not reach for the other two outlets.
    """
    source = inspect.getsource(seat)
    assert "client.resync(" in source, "the desync leg must ANNOUNCE its count, not slip a frame in"
    assert "send_replay" not in source, "the replay law belongs to append-ats, not to this seat"
    assert "send_unstamped" not in source, "the bare law belongs to command-count, not to this seat"


def test_waits_live_in_the_pollers_and_nowhere_else() -> None:
    """The row is on a cadence, so the seat polls until a demand holds.

    A fixed sleep is a coin flip with a nice log: it passes on a fast craft and fails on
    a slow one, and the failure looks like a law that broke. Every pause must therefore
    sit inside a poll that re-reads the row, where the deadline is the thing being
    waited FOR.
    """
    tree = ast.parse(inspect.getsource(seat))
    offenders: list[str] = []
    for func in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for node in ast.walk(func):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "time.sleep":
                if func.name not in ("wait_row", "wait_ready"):
                    offenders.append(f"{func.name}:{node.lineno}")
    assert not offenders, f"sleeps outside the pollers are guesses: {offenders}"


def test_silence_names_every_reading_it_could_have() -> None:
    """The phony-sync leg's timeout must name BOTH explanations.

    That leg demands a command be OBEYED (the station's counter was left where the
    window expects it). Nothing landing means either the station gained a real door - in
    which case the SCREEN is now wrong and must be retold - or the ground lost the window
    for a reason this seat did not create. A red that says only "timeout" hides the first
    of those, and the first is the one that changes what operators are told.
    """
    source = inspect.getsource(seat)
    assert "the door has ARRIVED" in source, (
        "a refusal here would mean the station gained a door: say so"
    )
    assert "reason this seat did not create" in source, (
        "name the second reading too, not just the convenient one"
    )


def test_the_station_reply_is_never_the_verdict() -> None:
    """Measured on the live station: `cmd` answers SUCCESS for a frame the craft refused.

    So the seat's grades come from the row, and the finding itself is pinned - the seat
    prints the reply precisely to show it means nothing. If someone later makes a leg
    trust a command reply, the rung's operator-facing claim goes back to being a guess.
    """
    doc = " ".join((seat.__doc__ or "").split())
    assert "the station's own reply to that frame is a SUCCESS" in doc
    assert "`cmd` answers as soon as the bytes are written" in doc


def test_the_books_close_exactly_and_leave_the_ground_in_step() -> None:
    """No "roughly", and no seat that walks away having lost the window.

    Bare refusals and the station's bill must be demanded as ZERO: the station stamps
    since C2, so a nonzero there is C2's bill coming due, and the count screen's two
    columns are wrong until it is paid. And the seat leaves the fleet with
    STATION_NEXT == VCC + 1 - a gate that desyncs the vehicle it tested has damaged the
    yard for the next check, which is the mistake this yard made with flag files.
    """
    source = inspect.getsource(seat)
    assert '"REJECTED_BARE": 0' in source and '"GCC_STATION": 0' in source
    assert "C2's bill" in source, "say what a nonzero bare tally would mean, in the failure text"
    assert 'end["STATION_NEXT"] != end["VCC"] + 1' in source, (
        "the seat must leave the station IN STEP"
    )


def test_the_screen_s_claim_about_its_own_doors_is_regraded_live() -> None:
    """The screen says `protocol_cmd` is refused and `interface_cmd` moves nothing.

    Those sentences are the difference between an operator healing a window and an
    operator typing into the void, so they may not rest on a note in a file: the seat
    re-grades both, and fails loudly if either stops being true.
    """
    source = inspect.getsource(seat)
    assert '"unauthorized"' in source, (
        "the API's refusal of protocol_cmd is the screen's claim about the script door"
    )
    assert "protocol_cmd is now callable over the API" in source, (
        "gain-of-door must fail, not pass quietly"
    )
    assert "interface_cmd" in source and "moved nothing" in source


@pytest.mark.parametrize("bird", sorted(seat.BIRDS))
def test_each_birds_screen_names_its_own_door(bird: str) -> None:
    """Two satellites, two number lines: the screen names the interface that owns it."""
    text = (REPO / "cosmos_plugin" / "targets" / bird / "screens" / "command_count.txt").read_text(
        encoding="utf-8"
    )
    own = seat.BIRDS[bird]
    other = "GS_TCP2_INT" if own == "GS_TCP_INT" else "GS_TCP_INT"
    assert own in text, (
        f"{bird}: its screen never names {own}, the interface holding this bird's counter"
    )
    assert other not in text, (
        f"{bird}: its screen names {other} - a number line that is not this bird's"
    )


def test_the_gate_is_registered_with_a_driver_and_a_station_probe() -> None:
    """The yard's standing law: a live check names a script, or it is not a check.

    The `ground` tag is not decoration either - verify.sh probes COSMOS with one
    JSON-RPC call before the first station seat, so a station that is up but has no
    orrery gem loaded fails at once instead of three minutes into a wrap.
    """
    registry = (REPO / "scripts" / "verify.sh").read_text(encoding="utf-8")
    line = next((entry for entry in registry.splitlines() if '"live|count-screen|' in entry), None)
    assert line is not None, "the operator seat is not in the ladder: it would never be flown"
    fields = line.split("|")
    assert fields[0].strip().lstrip('"') == "live"
    want_cmd = (
        "bash scripts/yard_ensure.sh sim/scenarios/twin_ops.toml && bash scripts/phase_screen.sh 0"
    )
    assert fields[-2].strip() == want_cmd, (
        "the folded gate must ensure a plant it can prove, then grade through the phase"
    )
    assert fields[-1].strip().rstrip('"') == "ground", (
        "the station probe is what makes a missing gem fail fast"
    )


def test_the_phase_grades_a_standing_yard_and_boots_nothing() -> None:
    """A phase is not a seat: it borrows the yard, it never raises one.

    Measured on the folded seat's first flight: it brought the standing scenario up
    (both birds, as its two-number-lines leg needs), passed, and verify.sh's restore
    then refused - `fleet.sh` will not start a world while its renderer port has a
    listener, and the listener was this seat's own camera. A seat therefore had to
    sweep what it started. A phase removes the hazard instead of mopping it up: the
    registry line raises the yard ONCE for the whole phase family, and the phase
    refuses outright when nothing stands, so it can never empty the operator's yard
    on its way out - nor quietly grade a bench that is not there.
    """
    shell = DRIVER.read_text(encoding="utf-8")
    assert "fleet.sh" not in shell, "a phase grades a standing yard; it never boots one"
    assert "orrery-world" in shell, "and it refuses outright when no world stands"


def test_the_driver_refuses_a_station_that_is_not_running_this_tree() -> None:
    """The cached-load trap, guarded in the shell: loaded version != built version = red.

    The screens are INSIDE the gem. A station quietly running last week's 0.1.36 would
    grade a screen that is not installed, in green, forever - the same silent no-op that
    froze telemetry when the v7 store moved (scripts/cosmos_stack.sh).
    """
    shell = DRIVER.read_text(encoding="utf-8")
    assert "GEM_VERSION" in shell and "cli list" in shell
    assert "REFUSES TO FLY" in shell, (
        "say what the version mismatch means, not just that numbers differ"
    )
    assert "sim.gcc_screen_seat" in shell
    assert "refuses to run" in shell, (
        "say why the yard is missing - never grade an absent instrument as a pass"
    )
