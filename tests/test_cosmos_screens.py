"""Hand-written COSMOS screens resolve against the generated defs and only display data.

COSMOS does not flag a `LABELVALUE` naming an unknown packet or item; it shows a blank cell.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from codegen import emit_plugin

REPO = Path(__file__).resolve().parents[1]
TARGETS = REPO / "cosmos_plugin" / "targets"
PLUGIN_TXT = (REPO / "cosmos_plugin" / "plugin.txt").read_text(encoding="utf-8")

# `LABELVALUE TARGET PACKET ITEM ["label"] [options...]`: the only packet-referencing widget in use.
LABELVALUE = re.compile(r"^\s*LABELVALUE\s+([A-Z0-9_]+)\s+([A-Z0-9_]+)\s+([A-Z0-9_.]+)")
TELEMETRY = re.compile(r"^TELEMETRY\s+([A-Z0-9_]+)\s+([A-Z0-9_]+)\b")
ITEM = re.compile(r"^\s*APPEND_(?:ID_)?(?:PARAMETER|ITEM)\s+([A-Z0-9_]+)\b")


def installed(screen: Path) -> str:
    """Return a screen with its target names filled from the plugin's defaults."""
    return emit_plugin.fill(screen.read_text(encoding="utf-8"), PLUGIN_TXT)


def def_index(target: str) -> dict[str, set[str]]:
    """Return {packet: items} for one target from its generated defs."""
    packets: dict[str, set[str]] = {}
    for path in sorted((TARGETS / target / "cmd_tlm").glob("*_def.txt")):
        current: str | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            tlm = TELEMETRY.match(line)
            if tlm and tlm.group(1) == target:
                current = tlm.group(2)
                packets.setdefault(current, set())
                continue
            if current is None:
                continue
            item = ITEM.match(line)
            if item:
                packets[current].add(item.group(1))
    assert packets, f"no generated telemetry defs for {target}"
    return packets


def screen_files() -> list[Path]:
    """Every hand-written screen in the plugin."""
    files = sorted(TARGETS.glob("*/screens/*.txt"))
    assert files, "no hand-written screens found at all"
    return files


@pytest.fixture(scope="module")
def defs_by_target() -> dict[str, dict[str, set[str]]]:
    """Generated defs of every target, indexed once per module."""
    return {d.name: def_index(d.name) for d in TARGETS.iterdir() if d.is_dir()}


def unknown_row(line: str, defs: dict[str, dict[str, set[str]]]) -> str | None:
    """Return None if a `LABELVALUE` line resolves (or the line is not one), else the problem."""
    hit = LABELVALUE.match(line)
    if not hit:
        return None
    target, packet, item = hit.groups()
    base = item.split(".")[0]  # array items print as ITEM_0[2] etc.
    packets = defs.get(target)
    if packets is None:
        return f"target {target} has no defs"
    if packet not in packets:
        return f"{target}/{packet} is not a def packet"
    if base not in packets[packet]:
        return f"{target}/{packet} carries no {base}"
    return None


def test_every_screen_row_resolves(defs_by_target: dict[str, dict[str, set[str]]]) -> None:
    """Every LABELVALUE names a packet and item the defs carry."""
    unknown: list[str] = []
    rows = 0
    for screen in screen_files():
        for line in installed(screen).splitlines():
            hit = LABELVALUE.match(line)
            if not hit:
                continue
            rows += 1
            bad = unknown_row(line, defs_by_target)
            if bad:
                unknown.append(f"{screen.name}: {bad}")
    assert not unknown, "screens promise rows the defs do not have:\n  " + "\n  ".join(unknown)
    assert rows > 100, f"the resolver graded only {rows} rows: the screens moved?"


def test_the_resolver_actually_refuses(defs_by_target: dict[str, dict[str, set[str]]]) -> None:
    """`unknown_row` rejects an unknown target, packet and item."""
    good = 'LABELVALUE TRUTH_CHIEF LINK_STATE_TLM MODE "x"'
    assert unknown_row(good, defs_by_target) is None
    assert "no defs" in str(unknown_row("LABELVALUE NOPE_TGT PKT ITEM", defs_by_target))
    assert "not a def packet" in str(
        unknown_row("LABELVALUE TRUTH_CHIEF LINK_STAET_TLM MODE", defs_by_target)
    )
    assert "carries no" in str(
        unknown_row("LABELVALUE TRUTH_CHIEF LINK_STATE_TLM MODES", defs_by_target)
    )


def test_the_command_count_screen_is_the_account(
    defs_by_target: dict[str, dict[str, set[str]]],
) -> None:
    """Both command_count screens show all twelve GS_TCP_VCC_TLM items and the operator notes.

    The notes name the station as the one numbering every command, both resync paths, and
    the reply that says written, not obeyed.
    """
    account = {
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
    }
    for target in ("SAT_CHIEF", "SAT_DEPUTY"):
        screen = TARGETS / target / "screens" / "command_count.txt"
        assert screen.is_file(), (
            f"{target} has no command_count screen: the count is invisible to operators"
        )
        text = installed(screen)
        shown = {
            hit.group(3)
            for hit in (LABELVALUE.match(line) for line in text.splitlines())
            if hit and hit.group(2) == "GS_TCP_VCC_TLM"
        }
        assert shown == account, (
            f"{target}: the count screen shows {sorted(account - shown)} too little"
        )
        assert "GS_TCP_VCC_TLM" in defs_by_target[target], "the defs do not carry the count row"
        for needle, claim in [
            ("GS_TCP_RESYNC", "the resync is a real command, per vehicle via the defs"),
            ("control resync", "the instructor's resync is named"),
            ("numbers every command", "the station, not COSMOS, owns the count"),
            ("NEVER RECEIVED", "absence is read as the downlink, not as zero"),
            (
                "WRITTEN, never OBEYED",
                "the command reply is no result: it says bytes left, not that the vehicle obeyed",
            ),
        ]:
            assert needle in text, f"{target}: {claim} ({needle!r})"
        assert "GCC_SYNC" not in text, f"{target}: names a COSMOS-side count that is gone"


def test_screens_stay_the_indicator() -> None:
    """No screen contains a command widget; commands go through the shell or script runner.

    A stray click on `GS_TCP_RESYNC` would re-baseline the count for every writer on that vehicle.
    """
    acting = re.compile(r"^\s*(?!.*LABEL)([A-Z_]*BUTTON|[A-Z_]*COMMAND|[A-Z_]*SET_PARAMETER)\b")
    # The pattern matches a command button and not LABELVALUE.
    assert acting.match('  COMMAND_BUTTON SAT_CHIEF OBC_NOOP "send"'), (
        "the rule cannot see a command button"
    )
    assert not acting.match('  LABELVALUE SAT_CHIEF GS_TCP_VCC_TLM VCC "x"'), (
        "the rule bites the widget we use"
    )
    offenders: list[str] = []
    for screen in screen_files():
        for number, line in enumerate(installed(screen).splitlines(), start=1):
            if acting.match(line):
                offenders.append(f"{screen.name}:{number}: {line.strip()[:60]}")
    assert not offenders, "screens that act need their own safety rule first:\n  " + "\n  ".join(
        offenders
    )


def test_the_link_contact_screen_is_the_indicator(
    defs_by_target: dict[str, dict[str, set[str]]],
) -> None:
    """Both truth targets have a link_contact screen showing the link emulator's rows."""
    wanted = {
        "MODE",
        "ACCESS",
        "UPLINK_OPEN",
        "DOWNLINK_OPEN",
        "UPLINK_DROPPED",
        "DOWNLINK_DROPPED",
    }
    for target in ("TRUTH_CHIEF", "TRUTH_DEPUTY"):
        screen = TARGETS / target / "screens" / "link_contact.txt"
        assert screen.is_file(), f"{target} has no link_contact screen"
        shown = {
            hit.group(3)
            for hit in (LABELVALUE.match(line) for line in installed(screen).splitlines())
            if hit and hit.group(2) == "LINK_STATE_TLM"
        }
        assert wanted <= shown, f"{target}: the link screen lost {wanted - shown}"
        assert "LINK_STATE_TLM" in defs_by_target[target], "the defs do not carry the link row"
