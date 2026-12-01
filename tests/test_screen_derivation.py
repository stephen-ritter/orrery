"""Derived screens: catalog from rows, widgets only from defs (FACTORY 3b).

`codegen/emit_screens.py` writes each vehicle's `carries.txt` from the
scenario's mounts, the registry rows, and - as the law of what a widget
may reference - the target's GENERATED defs. Three families of proof:

* the pair catalogs its own mounts (heterogeneity readable on the face),
* every widget references an item that EXISTS in the defs (the screen
  cannot advertise a widget that would error on open - the
  execute-or-refuse doctrine at the operator layer),
* a synthetic reel/tape world with nothing named "camera" flights the
  whole generator (the amnesia proof, rung 2's idiom), and a mounted row
  whose frame is absent REFUSES rather than draws a quiet hole.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from codegen.emit_screens import PLUGIN, ScreenDoorError, read_tlm_packets, write_screens
from sim.parts import REPO, Part, StoreCapability

SCENARIOS = REPO / "sim" / "scenarios"


def _part(**over: Any) -> Part:  # noqa: ANN401 - the field zoo is the point
    base: dict[str, Any] = dict(
        name="reel",
        display="Synthetic tape drive (this test's world only)",
        kind="opinion",
        landed=True,
        bskforge_types=("reeldrive",),
        plant_output="",
        zmq_topic="REELSTATE",
        eds_container="BSK_LINK/ReelState",
        container_bytes=32,
        topic_offset=900,
        topic_name="BSK_LINK_REEL_STATE_TLM_TOPICID",
        mid_name="BSK_LINK_REEL_STATE_TLM",
        evs_info="",
        evs_info_id=0,
        evs_label="",
        consumer="bsk_link",
    )
    base.update(over)
    return Part(**base)  # type: ignore[arg-type]


REEL_DEFS = """TELEMETRY SAT_PROBE BSK_LINK_REEL_STATE_TLM BIG_ENDIAN "reel state"
  APPEND_ID_ITEM PKTID 16 UINT 2260 "the packet id the stream classifies on"
  APPEND_ITEM SECONDS 32 UINT "auto-generated from EDS"
  APPEND_ITEM PAD_ALIGN 16 UINT "alignment padding"
  APPEND_ITEM TAPE_WRITES 32 UINT "auto-generated from EDS"
"""


def _scratch_world(tmp_path: Path, scenario_text: str) -> tuple[Path, Path]:
    scen = tmp_path / "world.toml"
    scen.write_text(scenario_text, encoding="utf-8")
    defs = tmp_path / "plugin" / "targets" / "SAT_PROBE" / "cmd_tlm"
    defs.mkdir(parents=True)
    (defs / "probe_tlm_def.txt").write_text(REEL_DEFS, encoding="utf-8")
    return scen, tmp_path / "plugin"


def test_read_tlm_parses_the_real_defs() -> None:
    """The def-reader speaks the shipped files: known packets, real items."""
    pkts = read_tlm_packets(PLUGIN / "targets" / "SAT_CHIEF" / "cmd_tlm")
    assert "BSK_LINK_ATTITUDE_STATE_TLM" in pkts
    items = pkts["BSK_LINK_ATTITUDE_STATE_TLM"].items
    assert items and "SIM_TIME_S" in items


def test_padding_never_shows(tmp_path: Path) -> None:
    """Wire layout keeps its padding; the operator's catalog does not."""
    defs = tmp_path / "cmd_tlm"
    defs.mkdir()
    (defs / "x_tlm_def.txt").write_text(REEL_DEFS, encoding="utf-8")
    pkts = read_tlm_packets(defs)
    items = pkts["BSK_LINK_REEL_STATE_TLM"].items
    assert "TAPE_WRITES" in items and "PAD_ALIGN" not in items


def test_a_reel_world_forgets_the_camera(tmp_path: Path) -> None:
    """The amnesia proof: unknown row, unknown type, unknown packet - lands.

    Nothing in this world is a camera; the recorder line proves the
    store-capability path is part-agnostic too (rung 2b's law, spoken at
    the operator layer).
    """
    scen, plugin = _scratch_world(
        tmp_path,
        """
[[spacecraft]]
name = "probe"

[[spacecraft.effectors]]
type = "reeldrive"
name = "tape1"

[[store]]
parent = "probe"
payload = "tape"
capacity_bytes = 4096
capacity_files = 9
""",
    )
    parts = [
        _part(store=StoreCapability(payload="tape", rate_block="recorder", rate_field="write_rate"))
    ]
    landed = write_screens(scen, parts=parts, plugin=plugin)
    text = landed[0].read_text(encoding="utf-8")
    assert "SAT_PROBE BSK_LINK_REEL_STATE_TLM TAPE_WRITES" in text
    assert "[reel]" in text
    assert "recorder outlet: tape payload, 4096 bytes / 9 files" in text
    # bytes-stable: the second call lands the same words
    again = write_screens(scen, parts=parts, plugin=plugin)
    assert again[0].read_text(encoding="utf-8") == text


def test_a_mounted_row_without_a_frame_refuses(tmp_path: Path) -> None:
    """Execute-or-refuse: absence of the FRAME under a mount is a sentence."""
    scen, plugin = _scratch_world(
        tmp_path,
        """
[[spacecraft]]
name = "probe"

[[spacecraft.effectors]]
type = "ghostdrive"
name = "g1"
""",
    )
    ghost = _part(
        name="ghost",
        display="Phantom",
        bskforge_types=("ghostdrive",),
        mid_name="BSK_LINK_GHOST_STATE_TLM",
    )
    with pytest.raises(ScreenDoorError, match=r"ghost.*BSK_LINK_GHOST_STATE_TLM.*stale"):
        write_screens(scen, parts=[ghost], plugin=plugin)
    unlanded = dataclasses.replace(ghost, landed=False)
    with pytest.raises(ScreenDoorError, match="not landed"):
        write_screens(scen, parts=[unlanded], plugin=plugin)


def test_missing_defs_refuse(tmp_path: Path) -> None:
    """No defs = no item law = no screen; the cure names regen_defs.sh."""
    scen = tmp_path / "world.toml"
    scen.write_text('[[spacecraft]]\nname = "probe"\n', encoding="utf-8")
    with pytest.raises(ScreenDoorError, match=r"regen_defs\.sh"):
        write_screens(scen, parts=[], plugin=tmp_path / "plugin")


def _ship_scratch(tmp_path: Path, *targets: str) -> Path:
    """A scratch plugin dir carrying only the tlm defs the generator reads."""
    plugin = tmp_path / "plugin"
    for target in targets:
        src = PLUGIN / "targets" / target / "cmd_tlm"
        dst = plugin / "targets" / target / "cmd_tlm"
        dst.mkdir(parents=True)
        for f in src.glob("*_tlm_def.txt"):
            (dst / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    return plugin


def test_twin_pair_and_the_eye_catalog_their_own_mounts(tmp_path: Path) -> None:
    """Heterogeneity readable on the face.

    The camera rows appear where a camera is mounted, and the recorder
    line only beside a sized store.
    """
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF", "SAT_DEPUTY")
    write_screens(SCENARIOS / "twin_ops.toml", plugin=plugin)  # the real registry
    chief = (plugin / "targets" / "SAT_CHIEF" / "screens" / "carries.txt").read_text()
    deputy = (plugin / "targets" / "SAT_DEPUTY" / "screens" / "carries.txt").read_text()
    # TWIN-MISSION: both GEO birds carry an eye AND a sized store, so the
    # camera rows and the recorder line must appear on BOTH - and the sun
    # box (FACTORY 4b) reads on both too: every widget below is one row's
    # fact about a mount, never a hand-told story.
    assert "[attitude]" in chief
    for name, text in (("chief", chief), ("deputy", deputy)):
        assert "[opnav]" in text and "[camstate]" in text, f"{name} mounted an eye unseen"
        assert "[sunaspect]" in text, f"{name} sun cells missing from its carries"
        assert "recorder outlet: cam payload, 33554432 bytes / 256 files" in text, (
            f"{name} store not sized on its own screen"
        )

    write_screens(SCENARIOS / "camera_record.toml", plugin=plugin)
    chief_eye = (plugin / "targets" / "SAT_CHIEF" / "screens" / "carries.txt").read_text()
    assert "[opnav]" in chief_eye and "[camstate]" in chief_eye
    assert "recorder outlet: cam payload, 67108864 bytes / 512 files" in chief_eye


def test_every_widget_references_a_real_item(tmp_path: Path) -> None:
    """THE anti-lie law: each LABELVALUE's packet+item exists in the defs.

    The screen is generated from those files, so a failure here means the
    generator invented a widget - which is precisely the class of operator
    lie (a button that errors, a row that lies) rung 2 swore to end.
    """
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF", "SAT_DEPUTY")
    for scen in (SCENARIOS / "twin_ops.toml", SCENARIOS / "camera_record.toml"):
        write_screens(scen, plugin=plugin)
    for target in ("SAT_CHIEF", "SAT_DEPUTY"):
        defs = read_tlm_packets(PLUGIN / "targets" / target / "cmd_tlm")
        screen = plugin / "targets" / target / "screens" / "carries.txt"
        n = 0
        for line in screen.read_text(encoding="utf-8").splitlines():
            if not line.strip().startswith("LABELVALUE"):
                continue
            _verb, tgt, packet, item = line.split()
            assert tgt == target, f"{target}: screen references {tgt}"
            assert packet in defs, f"{target}: invented packet {packet}"
            assert item in defs[packet].items, f"{target}.{packet}: invented item {item}"
            n += 1
        assert n > 10, f"{target}: a screen with {n} widgets is barely a catalog"


def test_the_store_line_follows_the_scenario(tmp_path: Path) -> None:
    """The recorder line is the SCENARIO's sizing, not a registry constant."""
    plugin = _ship_scratch(tmp_path, "SAT_CHIEF")
    text = (SCENARIOS / "camera_record.toml").read_text(encoding="utf-8")
    text = text.replace("capacity_bytes = 67108864", "capacity_bytes = 4096")
    text = text.replace("capacity_files = 512", "capacity_files = 9")
    scen = tmp_path / "small_store.toml"
    scen.write_text(text, encoding="utf-8")
    write_screens(scen, plugin=plugin)
    screen = (plugin / "targets" / "SAT_CHIEF" / "screens" / "carries.txt").read_text()
    assert "recorder outlet: cam payload, 4096 bytes / 9 files" in screen
    assert "67108864" not in screen
