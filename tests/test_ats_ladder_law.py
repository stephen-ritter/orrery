"""The upload ladder's own law: it may only climb on words the craft can speak.

scheduled_flight drives the ATS upload as a ladder of rungs, each gated on an EVS line
rather than on a stopwatch, because flight one measured that 0.4 s sleeps are tighter than
the table services they command and flight two measured that the words the ground expects
are not the words the craft speaks (LOAD says nothing about validity; the app's validator
answers VALIDATE; the image is not sc's ATS until "Successfully Updated"). A ladder whose
evidence is invented is worse than a stopwatch: it looks like proof. So every word below is
checked against the pinned core's own source, and the rung graph is checked to be a path
that ends at START.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sim.ground_probe import build_cmd
from sim.scheduled_flight import ATS_NAME, BAD_FILE, LADDER, Rung, bad_ats_image

CFS = Path(__file__).resolve().parents[1] / "cfs_mission/cFS"


def _core_words() -> str:
    """Every string the pinned flight code can put in an event, as one haystack."""
    return "\n".join(path.read_text(errors="replace") for path in CFS.rglob("*.c"))


@pytest.fixture(scope="module")
def haystack() -> str:
    """The whole pinned core's C source, walked once per test module."""
    return _core_words()


def test_the_ladder_waits_only_for_measured_words(haystack: str) -> None:
    """Each rung's evidence is a literal the craft's source can emit.

    Three flights paid for this list. The fragments are the tails of format strings, so
    the haystack test looks for the literal, not the whole line: cfe_tbl_load.c appends
    "Successful load into working buffer" to "%s,app=%s,file=%s,tbl=%s:%s", and sc_loads.c
    opens "Verify ATS Table error: invalid command number".
    """
    assert CFS.is_dir(), f"pinned core not where the tripwire expects: {CFS}"
    for rung in LADDER.values():
        for word in rung.words:
            assert word in haystack, f"rung {rung.name} waits on words no source can say: {word!r}"
        if rung.stuck_word:
            assert rung.stuck_word in haystack, f"rung {rung.name}: stuck word {rung.stuck_word!r}"


def test_start_and_the_app_names_are_not_invented(haystack: str) -> None:
    """The two words the terminal rung reads, and who speaks them.

    The table service names itself CFE_TBL on the wire, not TBL: a rung matcher that
    filters on a guessed app name loses the evidence it was built to read, which is exactly
    how flight three reported a successful LOAD as silence.
    """
    assert "Execution Started" in haystack  # sc_atsrq.c: "ATS %c Execution Started"
    assert "Not Loaded" in haystack
    assert "CFE_TBL" in haystack or "CFE_TBL" in ATS_NAME


def test_the_ladder_is_a_path_that_ends_at_start() -> None:
    """From the malformed image to START, each rung names a command and a successor."""
    assert set(LADDER) == {
        "load-bad",
        "verdict",
        "abort",
        "load-good",
        "verified",
        "updated",
    }
    seen = []
    stage = "load-bad"
    while stage in LADDER:
        rung: Rung = LADDER[stage]
        assert rung.command, f"rung {stage} sends no command"
        assert rung.words, f"rung {stage} waits for nothing at all"
        assert rung.refusal, f"rung {stage} cannot explain its own silence"
        seen.append(stage)
        assert stage not in seen[:-1], f"rung graph loops at {stage}"
        stage = rung.after
    assert stage == "start", f"ladder ends at {stage}, not at START_ATS"
    assert len(seen) == len(LADDER), "a rung is unreachable from the first step"


def test_the_malformed_image_dies_on_form_not_on_bytes() -> None:
    """The bench's lie is a command number, so the refusal must come from sc's validator.

    If the malformed image failed the file header or the checksum fold, the craft would
    refuse it for the wrong reason and the bench would report sc's validator as working on
    evidence it never exercised.
    """
    image = bad_ats_image()
    assert image[:4] == b"cFE1"  # the loader's file magic: the load itself must succeed
    assert b"SC.ATS_TBL1" in image[64:116]  # the table it claims to be
    entry_len = 8 + 8  # ATS entry header (8 B under law v2) + an 8-byte command image
    entry = image[116 : 116 + entry_len]
    # ORRERY law v2 wire shape: [Secs u32][CmdNumber u16][Frac u16] - the command
    # number moved from offset 2 (v1, behind a pad) to offset 4 (v2, behind the
    # widened seconds). This offset IS the wire; when the law moves, this pin moves
    # with it or the bench starts reading the wrong half and lying confidently.
    assert int.from_bytes(entry[0:4], "little") == 10  # the honest tag (secs, frac 0)
    cmd_number = int.from_bytes(entry[4:6], "little")
    assert cmd_number == 7000  # outside sc's 1..1000: the one thing that is wrong
    fold = 0xFF
    for byte in entry[8:]:
        fold ^= byte
    assert fold == 0  # the wire image inside the bad table is itself honest bytes
    assert entry[8:] == build_cmd(0x18C8, 0)


def test_the_broken_filename_is_what_the_bench_stages() -> None:
    """The malformed image is offered under the name the ladder loads."""
    assert BAD_FILE.endswith(".tbl")
    assert ATS_NAME == "SC.ATS_TBL1"  # sc's first ATS, the one START_ATS starts
