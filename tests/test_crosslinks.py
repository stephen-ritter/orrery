"""Crosslinks: the scenario section, the link geometry, the router and the relay objective."""

from __future__ import annotations

import math
import socket
import struct
import tomllib
from pathlib import Path

import pytest

from codegen.emit_plugin import relay_block
from codegen.emit_tables import render_crosslinks
from sim import crosslink_router as router
from sim.crosslinks import (
    CrosslinkError,
    geometry,
    link_up,
    links,
    occluded,
    pack_geometry,
    relay_mid,
    unpack_geometry,
)
from sim.faults import check_command
from sim.grading import Evidence, grade
from sim.link_emulator import LinkOrder, pack_link_order
from sim.objectives import RelayObjective, load

REPO = Path(__file__).resolve().parents[1]
LESSON = REPO / "sim" / "scenarios" / "lesson_crosslink_relay.toml"
EARTH_M = 6_378_136.3
MIDS = {"FCS_HK_TLM": 0x08CA, "OBC_HK_TLM": 0x08CD}


def _doc(section: dict[str, object]) -> dict[str, object]:
    return {
        "spacecraft": [{"name": "chief"}, {"name": "deputy"}],
        "comm_links": [
            {"type": "crosslink", "name": "isl", "transmitter": "deputy", "receiver": "chief"}
        ],
        "crosslink": {"isl": section},
    }


def test_a_section_gives_each_relayed_packet_a_slot_on_the_receiver() -> None:
    """Relayed packets take the receiver's relay ids in order, named after the transmitter."""
    (link,) = links(_doc({"relay": ["FCS_HK_TLM", "OBC_HK_TLM"]}), MIDS)
    assert (link.tx_instance, link.rx_instance) == (1, 0)
    assert [(r.source_mid, r.relay_mid, r.name) for r in link.relays] == [
        (0x08CA, 0x0860, "RELAY_DEPUTY_FCS_HK_TLM"),
        (0x08CD, 0x0861, "RELAY_DEPUTY_OBC_HK_TLM"),
    ]
    assert link.max_range_m == 2_000_000.0


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ({"relay": ["NOPE_TLM"]}, "not a telemetry packet"),
        ({"relay": ["FCS_HK_TLM", "FCS_HK_TLM"]}, "repeats"),
        ({"relay": []}, "relay"),
        ({"relay": ["FCS_HK_TLM"], "max_range_km": 0}, "max_range_km"),
        ({"relay": ["FCS_HK_TLM"], "colour": "red"}, "colour"),
    ],
)
def test_a_bad_section_is_refused(section: dict[str, object], message: str) -> None:
    """A section with an unknown packet, a repeat, no relay or a bad field is refused."""
    with pytest.raises(CrosslinkError, match=message):
        links(_doc(section), MIDS)


def test_a_section_without_its_comm_link_is_refused() -> None:
    """A ``[crosslink.<name>]`` needs the ``[[comm_links]]`` crosslink of that name."""
    doc = _doc({"relay": ["FCS_HK_TLM"]})
    doc["comm_links"] = []
    with pytest.raises(CrosslinkError, match="names no"):
        links(doc, MIDS)


def test_the_earth_blocks_a_line_through_it_and_not_one_beside_it() -> None:
    """The Earth blocks ends on opposite sides or 90 degrees apart in LEO, not 30 degrees."""
    leo = EARTH_M + 500e3
    assert occluded([leo, 0, 0], [-leo, 0, 0], EARTH_M)
    assert not occluded([leo, 0, 0], [leo, 100e3, 0], EARTH_M)
    apart = [leo * math.cos(math.radians(30)), leo * math.sin(math.radians(30)), 0.0]
    range_m, delay_s, in_range, blocked = geometry([leo, 0, 0], apart, 2e7, EARTH_M)
    assert in_range and not blocked
    assert geometry([leo, 0, 0], [0, leo, 0], 2e7, EARTH_M)[3], "90 degrees apart in LEO"
    assert delay_s == pytest.approx(range_m / 299_792_458.0)


def test_the_instructor_mode_overrides_the_geometry() -> None:
    """Outage closes an available link and force-link opens a blocked one."""
    assert link_up("enforce", True, False)
    assert not link_up("enforce", True, True)
    assert not link_up("enforce", False, False)
    assert not link_up("outage", True, False)
    assert link_up("force-link", False, True)


def test_a_geometry_row_round_trips() -> None:
    """The world's row unpacks to what it packed."""
    row = pack_geometry(12.5, 7, 0, 1234.0, 4.1e-6, True, False, "outage")
    assert unpack_geometry(row) == (12.5, 7, 0, 1234.0, 4.1e-6, True, False, "outage")


def test_each_end_gets_its_own_listen_port_and_its_side_of_the_rows() -> None:
    """The transmitter's rows send; the receiver's rows receive; only its own row listens."""
    (link,) = links(_doc({"relay": ["FCS_HK_TLM"]}), MIDS)
    deputy = "\n".join(render_crosslinks("deputy", [link]))
    chief = "\n".join(render_crosslinks("chief", [link]))
    assert 'ORRERY_SBN_PEER(2u, "0.0.0.0:5541")' in deputy
    assert 'ORRERY_SBN_PEER(1u, "0.0.0.0:0")' in deputy
    assert "{1u, 0x08cau, 0x0860u, true}" in deputy
    assert 'ORRERY_SBN_PEER(1u, "0.0.0.0:5540")' in chief
    assert "{2u, 0x08cau, 0x0860u, false}" in chief
    alone = "\n".join(render_crosslinks(None, []))
    assert "ORRERY_SBN_PEER_COUNT 0u" in alone and "ORRERY_XLINK_ROWS_COUNT 0u" in alone


def test_the_receiver_target_gets_a_copy_of_the_packet_under_its_relay_id() -> None:
    """COSMOS decodes a relayed packet as the transmitter's, keyed by the relay id."""
    (link,) = links(_doc({"relay": ["FCS_HK_TLM"]}), MIDS)
    tlm = (
        'TELEMETRY SAT_DEPUTY OTHER_TLM BIG_ENDIAN "x"\n  APPEND_ID_ITEM PKTID 16 UINT 1 "id"\n'
        'TELEMETRY SAT_DEPUTY FCS_HK_TLM BIG_ENDIAN "FCS housekeeping"\n'
        '  APPEND_ID_ITEM PKTID 16 UINT 2250 "CCSDS packet ID (=MsgId 0x08CA)"\n'
        '  APPEND_ITEM MODE 8 UINT "mode"\n'
    )
    block = relay_block(tlm, "SAT_DEPUTY", "SAT_CHIEF", link.relays[0])
    lines = block.strip().splitlines()
    assert lines[0].startswith("TELEMETRY SAT_CHIEF RELAY_DEPUTY_FCS_HK_TLM BIG_ENDIAN")
    assert f"APPEND_ID_ITEM PKTID 16 UINT {relay_mid(0)} " in lines[1]
    assert lines[2] == '  APPEND_ITEM MODE 8 UINT "mode"'


def test_a_crosslink_command_is_checked() -> None:
    """The instructor's crosslink command names a link and one of three modes."""
    command = {"kind": "crosslink", "link": "isl", "mode": "outage"}
    assert check_command(command, {})["mode"] == "outage"
    with pytest.raises(ValueError, match="crosslink mode"):
        check_command({**command, "mode": "uplink-loss"}, {})


def test_frames_split_on_their_length() -> None:
    """The router cuts whole SBN frames from a stream and keeps the remainder."""
    one = router.SBN_HEADER.pack(2, 3, 2, 0x42) + b"\x08\x60"
    two = router.SBN_HEADER.pack(1, 1, 2, 0x42) + b"\x00"
    buf = bytearray(one + two[:5])
    assert router.split_frames(buf) == [one]
    buf.extend(two[5:])
    assert router.split_frames(buf) == [two]
    assert router.relay_msgid(one) == 0x0860
    assert router.hello(2)[4] == router.SBN_LINK_HELLO
    assert struct.unpack(">IBII", router.hello(2)) == (0, 0xA1, 2, 0x42)


def _link() -> router.Crosslink:
    link = router.parse_link("0:isl:1:2:fsw-1:0:1:fsw-0")
    link.seen, link.in_range, link.delay_s = True, True, 2.0
    return link


def test_a_relayed_packet_waits_its_light_time_and_drops_while_the_link_is_down() -> None:
    """Up: a packet arrives a light time later by sim time. Down: it drops; control waits."""
    link = _link()
    app = router.SBN_HEADER.pack(2, router.SBN_APP_MSG, 2, 0x42) + b"\x08\x60"
    sub = router.SBN_HEADER.pack(0, 1, 2, 0x42)
    r = router.Router.__new__(router.Router)
    r._carry(link, app, to_tx=False)
    assert [f.arrive_s for f in link.flights] == [2.0]
    link.mode = "outage"
    r._carry(link, app, to_tx=False)
    r._carry(link, sub, to_tx=False)
    assert link.relay_dropped == 1
    assert len(link.held) == 1
    assert len(link.flights) == 1


def test_the_router_delivers_by_sim_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tick releases what is due and nothing early; held control goes once the link is up."""
    link = _link()
    a, b = socket.socketpair()
    link.rx.sock = a
    r = router.Router.__new__(router.Router)
    r.links, r.paused = [link], False
    monkeypatch.setattr(r, "_publish", lambda _link: None, raising=False)
    monkeypatch.setattr(r, "_log", lambda _m: None, raising=False)
    app = router.SBN_HEADER.pack(2, router.SBN_APP_MSG, 2, 0x42) + b"\x08\x60"
    r._carry(link, app, to_tx=False)
    r._tick(pack_link_order(LinkOrder(sim_time_s=1.0)))
    assert link.relay_passed == 0
    r._tick(pack_link_order(LinkOrder(sim_time_s=2.0, landing=True)))
    assert link.relay_passed == 0, "a landing order delivered ahead of its tick's geometry"
    r._tick(pack_link_order(LinkOrder(sim_time_s=2.0)))
    assert link.relay_passed == 1
    assert b.recv(64) == app
    a.close()
    b.close()


def test_the_lesson_loads_with_its_relay_objectives() -> None:
    """The crosslink lesson declares the link and judges the relay before, during and after."""
    objectives, events, vehicles = load(LESSON)
    relays = [o for o in objectives if isinstance(o, RelayObjective)]
    assert {o.link for o in relays} == {"isl"} and len(relays) == 3
    assert {e.id for e in events} >= {"crosslink-out", "crosslink-back"}
    doc = tomllib.loads(LESSON.read_text(encoding="utf-8"))
    assert links(doc)[0].relays[0].name == "RELAY_DEPUTY_FCS_HK_TLM"
    assert vehicles == ["chief", "deputy"]


def test_a_relay_objective_counts_deliveries_in_its_window() -> None:
    """Deliveries in the window count; a quiet outage window meets an at_most of zero."""
    lines = [f"crosslink: isl: relay 0x0860 delivered at sim {t:.3f} s" for t in range(10, 50)]
    evidence = Evidence(times=[float(t) for t in range(0, 100)], crosslink=lines)
    flows = RelayObjective(id="a", description="d", link="isl", until_s=40.0, at_least=25)
    quiet = RelayObjective(id="b", description="d", link="isl", from_s=60.0, at_most=0)
    busy = RelayObjective(id="c", description="d", link="isl", from_s=20.0, at_most=5)
    result = grade([flows, quiet, busy], ["chief"], evidence)
    assert [r["status"] for r in result["objectives"]] == ["met", "met", "missed"]
    assert result["objectives"][0]["measured"] == 31.0
    none = grade([flows], ["chief"], Evidence(times=[0.0, 1.0]))
    assert none["objectives"][0]["status"] == "no data"
