"""A skipped ATS row must have a voice, and the voice must name what it skipped.

Stock SC counts overtaken rows at DEBUG ("ATS started, skipped %d commands") -
a level a console may not show, with a count and no names. To an operator that
made three situations identical: the plan ran, the plan was partly overtaken by
the clock, the plan never ran at all. The ORRERY graft answers a skipped row
with SC_ATS_SKIPPED_ROWS_INF_EID at INFORMATION, naming the ATS, the count and
the first and last tags lost (cfs_mission/.../sc/fsw/inc/sc_events.h).

These offline pins hold the shape of that promise - the id agrees across header,
client and probe; both skip paths speak; the text names tags through orrery's
own tag rule, not a private re-derivation of it. That the event actually arrives
is flown live by the scheduled-ladder chapter of the mission, whose past-tagged
NOOP is the deliberate skipped row the voice is graded against.
"""

from __future__ import annotations

import re

from sim.parts import REPO

EVENTS_H = REPO / "cfs_mission" / "mission" / "apps" / "sc" / "fsw" / "inc" / "sc_events.h"
ATSRQ_C = REPO / "cfs_mission" / "mission" / "apps" / "sc" / "fsw" / "src" / "sc_atsrq.c"
CLIENT = REPO / "sim" / "scheduled_flight.py"


def _header_eid(name: str) -> int:
    hit = re.search(rf"#define {name} (\d+)", EVENTS_H.read_text(encoding="utf-8"))
    assert hit, f"{name} is not defined in sc_events.h"
    return int(hit.group(1))


def test_the_skip_voice_id_agrees_across_header_and_bench() -> None:
    """The bench grades EID 140; a silent renumber must not split them apart."""
    from sim.scheduled_flight import EID_SC_ATS_SKIPPED

    assert _header_eid("SC_ATS_SKIPPED_ROWS_INF_EID") == EID_SC_ATS_SKIPPED


def test_the_skip_voice_id_is_unique() -> None:
    """Two events sharing a number make every console grep ambiguous."""
    ids = re.findall(r"#define (SC_\w+_EID) (\d+)", EVENTS_H.read_text(encoding="utf-8"))
    seen: dict[int, list[str]] = {}
    for name, value in ids:
        seen.setdefault(int(value), []).append(name)
    dupes = {num: names for num, names in seen.items() if len(names) > 1}
    assert not dupes, f"sc_events.h numbers these events twice: {dupes}"


def test_both_skip_paths_speak_at_a_delivered_level() -> None:
    """ATS-start and JUMPCMD both pass rows by; neither may stay silent."""
    src = ATSRQ_C.read_text(encoding="utf-8")
    sites = re.findall(r"CFE_EVS_SendEvent\(\s*SC_ATS_SKIPPED_ROWS_INF_EID,\s*(CFE_EVS_\w+)", src)
    assert len(sites) == 2, (
        f"expected the skip voice at the ATS-start and jump skip paths, found {len(sites)}"
    )
    assert set(sites) == {"CFE_EVS_EventType_INFORMATION"}, (
        "an overtaken tag is the plan meeting the clock, not a fault: INFORMATION - "
        "and never DEBUG, which is the silence this event exists to replace"
    )


def test_the_voice_names_tags_through_the_yards_own_tag_law() -> None:
    """The tag decode goes through SC_UnpackAbsTime, the rule's single source.

    sc_utils.c owns what a tag MEANS (secs u16, frac u16 @ 1/65536 s). A voice
    that hand-rolls its own shifts is a second rule that can drift from the first
    - the boot line would say one rule and the skip text another.
    """
    src = ATSRQ_C.read_text(encoding="utf-8")
    voice_spans = re.findall(
        r"CFE_EVS_SendEvent\(\s*SC_ATS_SKIPPED_ROWS_INF_EID.*?\);", src, re.DOTALL
    )
    assert len(voice_spans) == 2
    for span in voice_spans:
        assert "SC_UnpackAbsTime" in span, f"skip voice re-derives the tag law by hand: {span[:80]}"
        assert ".Seconds" in span and ".Subseconds" in span
        # the range's tail is the last row ACTUALLY passed by. ListCmdTime is the
        # loop's exit tag - the first SURVIVOR - and fly_scheduled proved the
        # difference live: "tags 1.000 through 60.000 SKIPPED" accused the ENABLE
        # row that fired on time. A voice must never accuse a row the craft honored.
        assert "LastSkippedTag" in span, "the skip voice has no honest tail for its range"
        assert "ListCmdTime" not in span, f"skip voice names a survivor as skipped: {span[:60]}"


def test_the_live_bench_grades_the_voice_against_the_ledger() -> None:
    """fly_scheduled's past NOOP must produce exactly one voice per START."""
    src = CLIENT.read_text(encoding="utf-8")
    assert "EID_SC_ATS_SKIPPED" in src and "log.evs_events" in src, (
        "scheduled_flight must cross-check the skip voice against its own ledger: "
        "ATS_ENTRIES - ATS_FIRES rows are skipped every flight and the bus must carry it"
    )
