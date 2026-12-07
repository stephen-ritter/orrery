"""COMMAND-COUNT C3: the door bench speaks only words the craft owns.

The contact-door bench is where the two airgap laws meet: the horizon (GROUND-LINK)
and the ground command count (COMMAND-COUNT). Its verdict has two halves - the probe's
grades off the craft's own ledger, and the shell's counted greps of the mission console -
and both are strings. A bench that greps a phrase the firmware stopped printing, or that
grades a receipt the craft never issues, passes while meaning nothing: the append rung
learned that with EID 82, and C1 relearned it with a topic number. So the words are
pinned against the C that prints them, and the legs' arithmetic is pinned against the
law in `sim/gcc_link.py`.

One subtlety the pin had to learn before it could be trusted: the craft assembles some
lines at run time. The bypass event is one format string with `%s` filled from a
ternary - `"LINK GATE bypass %s (%s): %s"`, `Bypass ? "ENGAGED" : "released"` - so a
dumb literal search calls a live console line "never printed" (it failed on exactly
this, its first run). A value therefore counts as spoken when the CALL ITSELF spells
it; a value that arrives from a function (`GS_TCP_DarkWord`, the reason-note) is a
wildcard, and a bench may not build its verdict on the words inside one.

What is proved here, rather than asserted:

  * every console phrase `scripts/check_contact.sh` counts - the door's and the count
    law's alike - is speakable by some `CFE_EVS_SendEvent` in `gs_tcp.c`;
  * the count law's minima (one first-stamped read, one reject out of the dark, two
    heals) are the numbers the probe's legs design, and the resync minimum is TWO
    because the third heal is aimed at a blackout and must not appear;
  * a housekeeping row is NOT a receipt: the mission scheduler polls FCS_SEND_HK
    onboard every 7.8 s, so the stream flows with the ground silent and the ledger at
    `Accepted=0`; the ledger is the receipt, and the probe is pinned to that rule;
  * the door probe is a lawful ground: it never writes a bare frame, never replays a
    count, and heals only through `GroundClient.resync`;
  * the flight got longer because it carries more legs - the geometry the legs are
    scripted against is the geometry the world predicts, and the door's thresholds
    are recorded here so moving one is a deliberate act.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GATE_C = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp.c"
GS_APP_H = REPO / "cfs_mission/mission/apps/gs_tcp/fsw/src/gs_tcp_app.h"
FCS_C = REPO / "cfs_mission/mission/apps/fcs/fsw/src/fcs_app.c"
SCH_TABLE = REPO / "cfs_mission/mission/orrery_defs/tables/sch_lab_table.c"
DOOR_SH = REPO / "scripts/check_contact.sh"
PROBE = REPO / "sim/contact_door_probe.py"

#: The console phrase each count law event prints, and the minimum the bench claims.
#: These minima are the probe's DESIGN: one first stamped frame read per boot, one
#: refusal (the frame that comes out of the dark out of window), two re-baselines.
#: The probe fires three heals; only two can land, because LEG 3 aims one at a
#: blackout - the swallow must leave no resync on the console, which is the leg's
#: whole point. So TWO here is not a typo for three.
COUNT_CLAIMS: dict[str, int] = {
    "ground command count: first stamped uplink frame read": 1,
    "CMD REJECTED gcc=": 1,
    "ground command count re-baselined: vcc=": 2,
}


def _event_calls() -> list[tuple[str, list[str]]]:
    """Per console event: the format string's static text, and the values the call spells.

    The static text is the leading run of adjacent C string literals - everything the
    craft prints verbatim. A `%s` filled from a literal in the same call (`Bypass ?
    "ENGAGED" : "released"`) contributes a value the bench may rely on; a `%s` filled
    from a function does not, so a verdict cannot be built on words the craft chose at
    run time in some other file.
    """
    source = GATE_C.read_text(encoding="utf-8")
    calls: list[tuple[str, list[str]]] = []
    for body in re.findall(r"CFE_EVS_SendEvent\((.*?)\);", source, re.DOTALL):
        literals = list(re.finditer(r'"((?:[^"\\]|\\.)*)"', body))
        if not literals:
            continue
        # the format string is the first literal of the call (the EID and the event
        # type precede it), and it continues for as long as literals sit side by side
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
    assert calls, "no console events found in gs_tcp.c: the pin itself is broken"
    return calls


def _is_spoken(phrase: str, calls: list[tuple[str, list[str]]]) -> bool:
    """Could some event print this phrase? A `%s` word counts only when the call spells it."""
    words = [word for word in re.split(r"[^A-Za-z0-9=_]+", phrase) if word]
    assert words, f"{phrase!r} carries no word to look for"
    for static, spelled in calls:
        if words[0] not in static:
            continue
        haystack = f"{static} {' '.join(spelled)}"
        if all(word in haystack for word in words):
            return True
    return False


def _door_phrases() -> list[str]:
    """The LINK GATE edges the bench counts, read off its own loop header."""
    script = DOOR_SH.read_text(encoding="utf-8")
    block = re.search(r"for PHRASE in ([^\n;]*); do", script)
    assert block, "check_contact.sh no longer counts door edges by name"
    return re.findall(r'"([^"]+)"', block.group(1))


def _claimed_minima() -> dict[str, int]:
    """The count law's claims, as the SHELL states them: PHRASE=MINIMUM."""
    script = DOOR_SH.read_text(encoding="utf-8")
    block = re.search(r"for CLAIM in (.*?)do\n", script, re.DOTALL)
    assert block, "check_contact.sh no longer counts the count law's edges by name"
    claims: dict[str, int] = {}
    for item in re.findall(r'"([^"]+)"', block.group(1)):
        phrase, _, want = item.rpartition("=")
        assert phrase and want.isdigit(), f"claim {item!r} is not spelled PHRASE=MINIMUM"
        claims[phrase] = int(want)
    return claims


def test_the_door_bench_counts_only_speech_the_craft_owns() -> None:
    """No counted grep against a phrase the firmware cannot print - door or count."""
    calls = _event_calls()
    for phrase in _door_phrases():
        assert _is_spoken(phrase, calls), (
            f"check_contact.sh counts {phrase!r}, and no gs_tcp event can print it: "
            "the console grep is a rubber stamp"
        )
    for phrase in _claimed_minima():
        assert _is_spoken(phrase, calls), (
            f"check_contact.sh counts {phrase!r} for the count law, "
            "and no gs_tcp event can print it"
        )


def test_the_count_laws_minima_are_the_legs_that_are_fired() -> None:
    """The shell claims exactly what the probe designs - including the heal that must NOT."""
    claims = _claimed_minima()
    assert claims == COUNT_CLAIMS, (
        f"the bench's count-law claims moved to {claims}; the minima are the legs' design, "
        "so move them by changing this pin too, in the same commit, with a reason"
    )
    probe = PROBE.read_text(encoding="utf-8")
    heals = re.findall(r"doors\.heal\(\"([^\"]+)\"", probe)
    assert len(heals) == 3, f"the probe fires {len(heals)} heals; the legs design three"
    dark = [note for note in heals if "dark" in note]
    assert len(dark) == 1, f"exactly one heal is aimed at a blackout, saw {dark}"
    assert claims["ground command count re-baselined: vcc="] == len(heals) - len(dark), (
        "the console counts every heal that LANDED: a blackout swallows one, so the "
        "minimum is the landing count, not the firing count"
    )


def test_the_ledger_is_the_receipt_and_housekeeping_is_not() -> None:
    """A housekeeping row arrives with the ground silent: the scheduler pulls FCS HK.

    `orrery_defs/tables/sch_lab_table.c` schedules `FCS_SEND_HK` onboard every 7.8 s,
    the craft answers, `gs_tcp` forwards the row - all without a frame from the ground
    and therefore without a ledger entry. FCS itself still publishes housekeeping from
    one site reached by one command, and that is what the first version of this pin
    proved; proving THAT and reading it as a receipt is exactly how the door bench flew
    green while the count law refused its traffic. Both halves are pinned now: the
    stream runs on a schedule, the ledger runs on a schedule too (so an operator reads
    the account before healing, even out of window), and a leg may take an answer only
    from `Accepted`.
    """
    table = SCH_TABLE.read_text(encoding="utf-8")
    entry = re.search(r"\{CFE_SB_MSGID_WRAP_VALUE\(FCS_SEND_HK_MID\),\s*(\d+)", table)
    assert entry, "the scheduler no longer polls FCS_SEND_HK: re-derive what an HK row means"
    assert int(entry.group(1)) > 0, (
        "the FCS poll entry is inert, so the stream has no period to reason about"
    )

    source = FCS_C.read_text(encoding="utf-8")
    published = re.findall(
        r"CFE_SB_TransmitMsg\(CFE_MSG_PTR\(FCS_AppData\.HkTlm\.TelemetryHeader\)", source
    )
    assert len(published) == 1, (
        f"FCS publishes HK from {len(published)} sites: the author is no longer one app"
    )
    assert re.search(r"case FCS_SEND_HK_MID:\s*\n\s*FCS_SendHk\(\);", source), (
        "the single FCS_SendHk call is not the FCS_SEND_HK command's handler"
    )

    header = GS_APP_H.read_text(encoding="utf-8")
    cadence = re.search(r"^#define\s+GS_TCP_VCC_ROW_SECS\s+(\d+)u?", header, re.MULTILINE)
    assert cadence and int(cadence.group(1)) >= 1, (
        "the ledger must stream on a cadence: the ground reads VCC before it heals, "
        "including while it is out of window"
    )

    probe = PROBE.read_text(encoding="utf-8")
    assert "hk_replies" not in probe, "the old counter name lied about what it counted"
    assert probe.count('["accepted"]') >= 3, (
        "receipts come from the ledger; the probe hardly consults it"
    )
    for match in re.finditer(r"require\(", probe):
        window = probe[match.end() : match.end() + 600]
        if "hk_rows" in window.split(")", 1)[0]:
            assert re.search(r"liveness|silenc|silent", window), (
                "a leg takes its answer from the housekeeping stream; the scheduler drives "
                "that stream too, so the receipt has to be the ledger's Accepted"
            )


def test_the_door_probe_is_a_lawful_ground() -> None:
    """The bench writes counted frames and heals through the door's own exempt command.

    `send_unstamped` and `send_replay` exist so a bench can prove the vehicle NOTICES
    an accident; the door bench is not that bench (COMMAND-COUNT's own witness is),
    and its verdict depends on behaving like an ordinary operator. Its msgids come
    from the EDS for the same reason the yard never types an event id from memory.
    """
    probe = PROBE.read_text(encoding="utf-8")
    for outlet in ("send_unstamped", "send_on_beacon"):
        assert f".{outlet}(" not in probe, (
            f"the door probe calls {outlet}: it must behave like a station"
        )
    assert ".send_replay(" not in probe, (
        "the door probe replays a count; duplicates belong to command_count.py"
    )
    assert ".resync(" in probe, (
        "the door probe must heal through GroundClient.resync, not a hand-built frame"
    )
    for packet in ("GS_TCP_RESYNC", "GS_TCP_CMD", "GS_TCP_VCC_TLM", "FCS_HK_TLM"):
        assert f'pkts["{packet}"]' in probe, (
            f"the door probe does not dial {packet} through the EDS"
        )
    assert not re.search(r"msgid\s*=\s*0x[0-9A-Fa-f]{4}", probe), (
        "the door probe hardcodes a message id: read it off the generated model instead"
    )


def test_the_flight_grew_for_legs_not_for_thresholds() -> None:
    """The geometry the legs are scripted against is the geometry the world predicts.

    C3 lengthened the flight (more legs to fly) and touched no threshold: AOS, LOS,
    the bypass engage and release are the same numbers the door bench has always
    flown. A red gate is answered by a new leg or a fix, never by moving one of these,
    so they are recorded here and the duration is checked against the script.
    """
    probe = PROBE.read_text(encoding="utf-8")
    for flag, want in (
        ("--aos-s", "19.8"),
        ("--los-s", "67.0"),
        ("--engage-s", "76.0"),
        ("--release-s", "95.0"),
    ):
        found = re.search(rf'ap\.add_argument\("{flag}".*?default=([\d.]+)', probe, re.DOTALL)
        assert found and found.group(1) == want, (
            f"{flag} moved off {want}: a threshold moved, not a leg"
        )
    script = DOOR_SH.read_text(encoding="utf-8")
    durations = set(re.findall(r"--duration (\d+)", script))
    assert durations and all(int(d) >= 130 for d in durations), (
        "the door plant no longer runs long enough for the C3 legs (130 sim-s)"
    )
