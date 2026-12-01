"""Witnesses DERIVE packet addresses; they do not copy them (behavior registry, rung 2).

`registry/parts.toml` and the generated EDS defs are the only places a
part's numbers are written. A bench that hand-copies a telemetry mid into
a heredoc listens to the OLD number in perfect silence the day the mid
legitimately moves - the poisoning doctrine spoken at the telemetry layer,
where the poison is a stale constant instead of a foreign wake table. The
migration this guard pins: every bench witness resolves its packets by
name through `build_eds(CFS, MISSION_DEFS)`, so a def change is a crash
at startup or a green continuation, never a silent wrong-listener.

The pattern is deliberately narrow: exactly-4-hex literals, not glued to
a word character - `1280x1024x24` is a screen resolution, and a guard
that cries wolf trains people to ignore guards. The exemption list is a
RECORD, not an endorsement: each name is a decision somebody made and
keeps true, in the idiom of the sweep-membership guard.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"

HEX_ID = re.compile(r"(?<![0-9A-Za-z])0x[0-9A-Fa-f]{4}(?![0-9A-Fa-f])")

# Named exemptions, each a decision rather than an oversight:
EXEMPT: dict[str, set[str]] = {
    # A verbatim quotation of CFE_TBL's own refusal sentence. Paraphrasing
    # would make the quote a lie; the literal records what the core SAYS,
    # not what this bench listens for.
    "check_cf_put.sh": {"0x1804"},
}

# The benches the behavior-registry migration moved onto the defs. Their
# claim is not merely the absence of literals but the presence of the
# derivation, so the guard pins both halves.
DERIVED = (
    "check_startup_config.sh",
    "check_scenario_image.sh",
    "check_cam_downlink.sh",
    "check_cam_ack.sh",
    "check_factory_planes.sh",
    "check_part_landing.sh",
)


def test_no_bench_copies_a_packet_address() -> None:
    """Raw packet-address literals in scripts are the drift class this guard kills."""
    offenders = []
    for script in sorted(SCRIPTS.glob("*.sh")):
        allowed = {a.lower() for a in EXEMPT.get(script.name, set())}
        for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), start=1):
            for literal in HEX_ID.findall(line):
                if literal.lower() not in allowed:
                    offenders.append(f"  {script.name}:{number}: {literal}  {line.strip()[:72]}")
    assert not offenders, (
        "benches hand-copying packet addresses (derive from the defs instead):\n"
        + "\n".join(offenders)
    )


def test_the_migrated_witnesses_read_the_defs() -> None:
    """The migrated benches must still resolve through the defs, not merely be quiet."""
    for name in DERIVED:
        text = (SCRIPTS / name).read_text()
        assert "build_eds(CFS, MISSION_DEFS)" in text, f"{name} no longer resolves from the defs"
        assert "PACKETS" in text or "PKTS" in text or "ATT_HEX" in text, (
            f"{name} lost its derivation"
        )


def test_the_defs_still_speak_the_historic_ids() -> None:
    """The ONE place a copied expected value is the law: a golden pin.

    These four ids are what the migrated benches have always listened to.
    If a defs regen ever moves one, that is a decision with a receipt, and
    this test is where it stops and says so - which is also the only
    honest place a raw hex literal remains for these packets: a test that
    grades the source of truth, not a witness acting on it.
    """
    from codegen.eds2cosmos import build_eds
    from sim.ground_probe import CFS, MISSION_DEFS

    pkts = {p.name: p for p in build_eds(CFS, MISSION_DEFS).packets()}
    assert pkts["CAM_HK_TLM"].msgid == 0x08D2
    assert pkts["CAM_SEND_HK"].msgid == 0x18D3
    assert pkts["CF_EOT_TLM"].msgid == 0x08B3
    assert pkts["BSK_LINK_ATTITUDE_STATE_TLM"].msgid == 0x08D0
