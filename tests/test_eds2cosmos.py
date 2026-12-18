"""Golden tests: eds2cosmos against the pinned cFS v7.0.1 checkout."""

import re
import shlex
import struct
from pathlib import Path

import pytest

from codegen.eds2cosmos import (
    build_eds,
    command_dictionary,
    emit_c_table,
    emit_cosmos,
    mission_packets,
)
from codegen.eds_model import Eds, Leaf, Packet
from sim.crosslinks import RELAY_SLOTS

REPO = Path(__file__).resolve().parents[1]
CFS = REPO / "cfs_mission/cFS"
MISSION_DEFS = REPO / "cfs_mission/mission/orrery_defs/eds"

pytestmark = pytest.mark.skipif(
    not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"
)


@pytest.fixture(scope="module")
def eds() -> Eds:
    """The loaded EDS model of the pinned checkout."""
    return build_eds(CFS, MISSION_DEFS)


@pytest.fixture(scope="module")
def packets(eds: Eds) -> list[Packet]:
    """All generated packet definitions."""
    return eds.packets()


def _pkt(packets: list[Packet], name: str) -> Packet:
    return next(p for p in packets if p.name == name)


def test_packet_coverage_threshold(packets: list[Packet]) -> None:
    """The model has at least 30 telemetry and 30 command packets."""
    tlm = [p for p in packets if p.direction == "tlm"]
    cmd = [p for p in packets if p.direction == "cmd"]
    assert len(tlm) >= 30
    assert len(cmd) >= 30


def test_no_skip_warnings(eds: Eds) -> None:
    """Every app package resolves without warnings."""
    assert eds.warnings == []


def test_msgid_mapping_matches_mission_defs(packets: list[Packet]) -> None:
    """Topic->msgid mirrors CFE_MissionLib_TryMapping (V1 header packing)."""
    assert _pkt(packets, "OBC_HK_TLM").msgid == 0x08CD  # 0x0800 | 0x0CD (TM topic)
    assert _pkt(packets, "FCS_CMD").msgid == 0x18C8  # 0x1800 | 0x0C8 (TC topic)
    assert _pkt(packets, "FCS_HK_TLM").msgid == 0x08CA  # 0x0800 | 0x0CA (TM topic)


def test_function_code_states(packets: list[Packet]) -> None:
    """CAM_CMD carries the EDS-constrained function-code dispatch table."""
    cam = _pkt(packets, "CAM_CMD")
    assert cam.function_codes == {"NoopCmd": 0, "SnapCmd": 2}
    cmd_text, _ = emit_cosmos(packets)
    assert 'STATE "SnapCmd" 2' in cmd_text


def test_header_layout_matches_c_structs(packets: list[Packet]) -> None:
    """Payloads start where the C structs place them.

    Telemetry: primary(6) + secondary header(6) + alignment pad(4) -> payload at 16.
    """
    assert _pkt(packets, "OBC_HK_TLM").byte_offset(".CommandCounter") == 16
    assert _pkt(packets, "CFE_EVS_LONG_EVENT_MSG").byte_offset(".AppName") == 16
    # command: primary(6) + FunctionCode + Checksum
    fcs_cmd = _pkt(packets, "FCS_CMD")
    assert fcs_cmd.byte_offset(".FunctionCode") == 6
    assert fcs_cmd.byte_offset(".Checksum") == 7
    assert fcs_cmd.total_bytes() == 8  # bare NOOP


def test_obc_hk_tlm_layout(packets: list[Packet]) -> None:
    """OBC_HK_TLM payload items reflect the EDS entry list."""
    names = [i.name.rsplit(".", 1)[-1] for i in _pkt(packets, "OBC_HK_TLM").items]
    assert "CommandCounter" in names
    assert "FcsMode" in names
    tlm_text = emit_cosmos(packets)[1]
    assert 'APPEND_ITEM COMMAND_COUNTER 8 UINT "valid commands received" LITTLE_ENDIAN' in tlm_text
    assert "TELEMETRY SAT_CHIEF OBC_HK_TLM" in tlm_text
    assert f"APPEND_ID_ITEM PKTID 16 UINT {0x08CD}" in tlm_text  # OBC_HK_TLM id


def test_command_def_syntax_v6(packets: list[Packet]) -> None:
    """Commands use PARAMETER keywords and id-valued PKTID (CE v6 parser)."""
    cmd_text = emit_cosmos(packets)[0]
    assert "APPEND_PARAMETER" in cmd_text
    assert "APPEND_ITEM" not in cmd_text
    assert f"APPEND_ID_PARAMETER PKTID 16 UINT 0 65535 {0x18C8}" in cmd_text  # FCS_CMD
    assert "APPEND_ID_PARAMETER FUNCCODE 8 UINT 0 255 0" in cmd_text


def test_wire_endianness_matches_native_target(packets: list[Packet]) -> None:
    """Headers are network-order; payload is target-native (x86 = little)."""
    obc = _pkt(packets, "OBC_HK_TLM")
    data = bytearray(28)
    data[6:10] = (1001023).to_bytes(4, "big")  # time header: big-endian
    data[16] = 7  # CommandCounter (uint8, LE)
    assert obc.wire_get(bytes(data), ".Seconds") == 1001023
    assert obc.wire_get(bytes(data), ".CommandCounter") == 7
    evs = _pkt(packets, "CFE_EVS_LONG_EVENT_MSG")
    data = bytearray(64)
    data[36:38] = (4).to_bytes(2, "little")  # EventID: native little
    assert evs.wire_get(bytes(data), ".EventID") == 4


def test_model_drift_exclusion(packets: list[Packet]) -> None:
    """CF_HK_TLM is modeled by the EDS but excluded from every generated artifact.

    The CF EDS models 94 B while the runtime CF_HkPacket is 184 B.
    """
    from codegen.eds2cosmos import MODEL_DRIFT_EXCLUSIONS, mission_packets

    assert "CF_HK_TLM" in {p.name for p in packets}  # present in the model
    kept = mission_packets(packets)
    assert "CF_HK_TLM" not in {p.name for p in kept}
    assert "CF_HK_TLM" not in emit_c_table(kept, "088b2fa")
    cmd_text, tlm_text = emit_cosmos(kept)
    assert "CF_HK_TLM" not in tlm_text and "CF_HK_TLM" not in cmd_text
    assert MODEL_DRIFT_EXCLUSIONS  # list exists; each entry is honored above


def test_cf_eot_survives_the_vendor_typo(packets: list[Packet]) -> None:
    """CF_EOT_TLM is modeled despite the malformed topic id in upstream cf.xml.

    Eds.VENDOR_REPAIRS patches ``...TOPICID)}`` in memory. Layout: 180 B, a 16 B header,
    nine uint32s and two 64-byte names.
    """
    eot = _pkt(packets, "CF_EOT_TLM")
    assert eot.msgid == 0x08B3  # 0x0800 | (179-0): TM topic 179, cpu instance 1
    assert eot.total_bytes() == 180
    names = [i.name.rsplit(".", 1)[-1] for i in eot.items]
    for field in ("seq_num", "direction", "txn_stat", "peer_eid", "src_filename", "dst_filename"):
        assert field in names, f"measured EOT field missing from the def: {field}"
    assert names.index("direction") < names.index("txn_stat") < names.index("src_filename")
    from codegen.eds2cosmos import mission_packets

    assert "CF_EOT_TLM" in emit_c_table(mission_packets(packets), "088b2fa")


def test_cfdp_down_payload_is_a_real_packet(packets: list[Packet]) -> None:
    """FCS_CFDP_DOWN is 144 B: two 64-character strings and three pad bytes."""
    pkt = _pkt(packets, "FCS_CFDP_DOWN")
    assert pkt.total_bytes() == 144
    names = [i.name.rsplit(".", 1)[-1] for i in pkt.items]
    assert all(pad in names for pad in ("Pad_0", "Pad_1", "Pad_2"))
    for field in ("SrcPath", "DstName"):
        leaf = next(i for i in pkt.items if i.name.endswith(f".{field}"))
        assert isinstance(leaf, Leaf), f"{field} vanished behind a Padding"
        assert leaf.bits == 512 and leaf.cbase == "string", f"{field} is not a 64-char string"


def test_strings_reach_the_ground_as_text(packets: list[Packet]) -> None:
    """EDS-declared strings emit as STRING, not BLOCK."""
    cmd_text, tlm_text = emit_cosmos(packets)
    for name in ("SRC_PATH", "DST_NAME"):
        line = next(
            line
            for line in cmd_text.splitlines()
            if line.strip().startswith(f"APPEND_PARAMETER {name} 512 STRING")
        )
        desc = re.findall(r'"([^"]*)"', line)[-1]
        assert desc and "auto-generated" not in desc
    assert "APPEND_ITEM SRC_FILENAME 512 STRING" in tlm_text
    assert "SRC_FILENAME 512 BLOCK" not in tlm_text


def test_every_field_speaks_for_itself(packets: list[Packet]) -> None:
    """Every ITEM/PARAMETER line carries a real description, never "auto-generated"."""
    cmd_text, tlm_text = emit_cosmos(packets)
    offenders: list[str] = []
    for line in (cmd_text + tlm_text).splitlines():
        if not re.match(r"APPEND(_ID)?_(PARAMETER|ITEM)\b", line.strip()):
            continue
        quoted = re.findall(r'"([^"]*)"', line)
        desc = quoted[-1] if quoted else ""
        if not desc.strip() or "auto-generated" in desc:
            offenders.append(line.strip()[:88])
    assert not offenders, "fields without real descriptions:\n" + "\n".join(offenders[:10])


def test_every_string_and_block_parameter_default_fits_its_field(
    packets: list[Packet],
) -> None:
    """A STRING or BLOCK parameter's default fits its width, as COSMOS checks at install."""
    cmd_text, _ = emit_cosmos(packets)
    offenders: list[str] = []
    for line in cmd_text.splitlines():
        words = shlex.split(line)
        if words[:1] != ["APPEND_PARAMETER"] or words[3] not in ("STRING", "BLOCK"):
            continue
        assert len(words) >= 6, f"no default before the description: {line.strip()}"
        if len(words[4].encode()) > int(words[2]) // 8:
            offenders.append(line.strip()[:88])
    assert not offenders, "defaults wider than their field:\n" + "\n".join(offenders[:10])


def test_dictionary_knows_the_request_length(packets: list[Packet]) -> None:
    """The command dictionary lists FCS_CFDP_DOWN with its 136-byte payload."""
    rows = command_dictionary(packets)
    assert rows[(0x18D6, 0)] == ("FCS_CFDP_DOWN", 136)


def test_the_retired_inventory_command_stays_retired(packets: list[Packet]) -> None:
    """CAM_CMD has no FC 1 in the EDS, defs or command dictionary; NOOP is 0 and SNAP is 2."""
    pkt = _pkt(packets, "CAM_CMD")
    assert pkt.msgid == 0x18D2
    cmd_text, _ = emit_cosmos(packets)
    assert "ManifestCmd" not in cmd_text
    assert 'STATE "NoopCmd" 0' in cmd_text
    assert 'STATE "SnapCmd" 2' in cmd_text
    rows = command_dictionary(packets)
    assert "ManifestCmd" not in {name for name, _ in rows.values()}
    assert (0x18D2, 1) not in rows
    assert (0x18D2, 2) in rows


def test_vendor_repair_reports_a_fixed_upstream(tmp_path: Path) -> None:
    """A vendor repair that finds nothing to patch reports a warning."""
    xml = tmp_path / "apps/cf/eds/cf.xml"
    xml.parent.mkdir(parents=True)
    xml.write_text(
        '<?xml version="1.0"?><PackageFile xmlns="http://www.ccsds.org/schema/sois/seds"/>'
    )
    eds = Eds()
    eds.load_xml(xml)
    assert any("no longer present" in w for w in eds.warnings)


def test_c_table_telemetry_only(packets: list[Packet]) -> None:
    """The gs_tcp table lists every telemetry MsgId, the crosslink relay slots and no commands."""
    text = emit_c_table(packets, "088b2fa")
    n_tlm = sum(1 for p in packets if p.direction == "tlm")
    assert 0 < n_tlm < len(packets)
    assert f"#define ORRERY_MID_COUNT {n_tlm + RELAY_SLOTS}" in text
    assert '{0x0860, "XLINK_RELAY_00"}' in text
    assert '{0x08CA, "FCS_HK_TLM"}' in text
    assert "FCS_CMD" not in text
    assert not any(line.lstrip().startswith("{0x18") for line in text.splitlines())


def test_command_dictionary_is_the_schedulable_rule(packets: list[Packet]) -> None:
    """The command dictionary has one row per schedulable (MsgId, Fc) with its EDS payload size.

    The ATS composer validates entries against these rows.
    """
    rows = command_dictionary(packets)
    # FC-dispatch packets contribute one row per declared subtype.
    assert rows[(0x18C8, 1)] == ("FCS_CMD.EnableCmd", 0)
    assert rows[(0x18C8, 2)] == ("FCS_CMD.DisableCmd", 0)
    assert rows[(0x18C8, 3)] == ("FCS_CMD.BurnStopCmd", 0)
    # Payload packets contribute one row at FC 0. Burn: force, duration, 3-axis.
    assert rows[(0x18D7, 0)] == ("FCS_BURN", 40)
    # Authority: mode byte, alignment pad, frame stamp.
    assert rows[(0x18D8, 0)] == ("FCS_SET_AUTHORITY", 16)
    # SC subtypes use their own size; sc_dispatch checks exact struct length.
    assert rows[(0x18A9, 2)] == ("SC_CMD.StartAtsCmd", 4)

    n_cmd = sum(1 for p in packets if p.direction == "cmd")
    assert len(rows) >= n_cmd  # every packet contributes at least one row
    names = {name for name, _ in rows.values()}
    assert "FCS_HK_TLM" not in names
    assert not [name for name in names if name.startswith("SPS")]


def test_the_retired_sequencer_leaves_every_surface(packets: list[Packet]) -> None:
    """No SPS packet appears in the model, ground defs or downlink table."""
    assert not [p.name for p in packets if p.name.startswith("SPS")]
    cmd_text, tlm_text = emit_cosmos(mission_packets(packets))
    assert "SPS" not in cmd_text and "SPS" not in tlm_text
    downlink = emit_c_table(mission_packets(packets), "088b2fa")
    assert "SPS" not in downlink


def test_hs_reaches_the_ground_dictionary(packets: list[Packet]) -> None:
    """HS runs on every spacecraft, so its housekeeping and commands are in the defs."""
    cmd_text, tlm_text = emit_cosmos(mission_packets(packets))
    assert "HS_HK_TLM" in tlm_text
    assert "HS_CMD" in cmd_text


def test_memory_management_reaches_the_ground_dictionary(packets: list[Packet]) -> None:
    """MM, MD and CS run where a scenario declares memory, so their packets are in the defs."""
    cmd_text, tlm_text = emit_cosmos(mission_packets(packets))
    for name in ("MM_HK_TLM", "MD_HK_TLM", "MD_DWELL_TLM", "CS_HK_TLM"):
        assert f"TELEMETRY SAT_CHIEF {name} " in tlm_text, name
    for name in ("MM_PEEK", "MM_POKE", "MD_START_DWELL", "CS_CMD", "CS_BACKGROUND_CYCLE"):
        assert f"COMMAND SAT_CHIEF {name} " in cmd_text, name


def test_the_prebaked_apps_stay_purged(packets: list[Packet]) -> None:
    """Packets of excluded cFS bundle apps appear nowhere in the model, defs or command dictionary.

    Excluded: ci_lab to_lab sample_app sample_lib (see registry/apps.toml).
    """
    assert not [p.name for p in packets if p.name.startswith("CI_LAB_")]
    assert not [p.name for p in packets if p.name.startswith(("TO_LAB_", "SAMPLE_"))]
    cmd_text, tlm_text = emit_cosmos(mission_packets(packets))
    names = {name for name, _ in command_dictionary(packets).values()}
    for name in ("CI_LAB_HK_TLM", "TO_LAB_HK_TLM", "SAMPLE_APP_TLM"):
        assert name not in cmd_text, name
        assert name not in tlm_text, name
        assert name not in names, name


def test_sc_revival_is_on_the_wire(packets: list[Packet]) -> None:
    """SC_HK_TLM (0x08AA) is in the defs and downlink table; SC_CMD (0x18A9) is in the cmd defs."""
    byname = {p.name: p for p in packets}
    assert byname["SC_HK_TLM"].msgid == 0x08AA
    assert byname["SC_CMD"].msgid == 0x18A9
    cmd_text, tlm_text = emit_cosmos(mission_packets(packets))
    downlink = emit_c_table(mission_packets(packets), "088b2fa")
    assert "SC_HK_TLM" in tlm_text and '{0x08AA, "SC_HK_TLM"}' in downlink
    assert "SC_CMD" in cmd_text


def test_custom_app_packets(packets: list[Packet]) -> None:
    """The bsk_link and fcs packets carry the expected MsgIds and function codes."""
    assert _pkt(packets, "BSK_LINK_SENSOR_FRAME_TLM").msgid == 0x08C8
    assert _pkt(packets, "BSK_LINK_TORQUE_COMMAND_TLM").msgid == 0x08C9
    assert _pkt(packets, "FCS_HK_TLM").msgid == 0x08CA
    assert _pkt(packets, "BSK_LINK_STEP_ACK_TLM").msgid == 0x08CB
    assert _pkt(packets, "BSK_LINK_EQUIPMENT_STATE_TLM").msgid == 0x08D9
    assert _pkt(packets, "FCS_CMD").msgid == 0x18C8
    assert _pkt(packets, "FCS_SEND_HK").msgid == 0x18C9
    assert not [p.name for p in packets if p.name in ("FCS_SET_GAIN", "FCS_SET_WHEEL_LIMIT")]
    assert _pkt(packets, "FCS_CMD").function_codes == {
        "NoopCmd": 0,
        "EnableCmd": 1,
        "DisableCmd": 2,
        "BurnStopCmd": 3,
        "SafeCmd": 4,
        "DetumbleCmd": 5,
        "UnloadStartCmd": 6,
        "UnloadStopCmd": 7,
        "PropArmCmd": 8,
        "PropSafeCmd": 9,
    }


def test_truth_never_a_bus_packet(packets: list[Packet]) -> None:
    """No truth packet has a cFS TopicId, so flight software cannot receive truth."""
    assert not any("TRUTH" in p.name for p in packets)


def test_fcs_tables_are_declared_in_the_eds(eds: Eds) -> None:
    """FCS/GainsTable and FCS/LimitsTable flatten to the fields sim/fsw_tables.py packs."""
    from sim.fsw_tables import TABLES

    for spec in TABLES.values():
        leaves = [item for item in eds.leaf(spec.eds_type, "T") if isinstance(item, Leaf)]
        names = [leaf.name.removeprefix("T.") for leaf in leaves]
        want = [
            f"{field.name}_{i}" if field.count > 1 else field.name
            for field in spec.fields
            for i in range(field.count)
        ]
        assert names == want, f"{spec.eds_type} flattens to {names}, the spec packs {want}"
        assert sum(leaf.bits for leaf in leaves) == 8 * spec.size
        assert not any(leaf.big_endian for leaf in leaves), f"{spec.eds_type} must be little-endian"


def test_set_authority_carries_its_rule(packets: list[Packet]) -> None:
    """FCS_SET_AUTHORITY carries the mode and the frame stamp it applies on."""
    auth = _pkt(packets, "FCS_SET_AUTHORITY")
    names = [item.name for item in auth.items]
    assert any(n.endswith(".Mode") for n in names)
    assert any(n.endswith(".ApplyFrame") for n in names)
    assert auth.total_bytes() == 24  # 8 B header + 1 B mode + 7 B pad + 8 B stamp
    cmd_text, _ = emit_cosmos(packets)
    assert "APPEND_PARAMETER MODE 8 UINT" in cmd_text


def test_bus_struct_header_matches_model(packets: list[Packet]) -> None:
    """Packet sizes equal the orrery_bus_msg.h _Static_assert payload sizes plus the 16 B header."""
    header = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_bus_msg.h").read_text()
    pinned = dict(
        (match[1], int(match[0]))
        for match in [
            (s.split("==")[1].split(",")[0].strip(), s.split("sizeof(")[1].split(")")[0])
            for s in header.splitlines()
            if "_Static_assert(sizeof(" in s
        ]
    )
    payload_bytes = {
        "BSK_LINK_SENSOR_FRAME_TLM": pinned["BskSensorFrame_Payload_t"],
        "BSK_LINK_ONBOARD_STATE_TLM": pinned["BskOnboardState_Payload_t"],
        "BSK_LINK_TORQUE_COMMAND_TLM": pinned["BskTorqueCmd_Payload_t"],
        "BSK_LINK_STEP_ACK_TLM": pinned["BskStepAck_Payload_t"],
        "BSK_LINK_EQUIPMENT_STATE_TLM": pinned["BskEquipmentState_Payload_t"],
        "BSK_LINK_BURN_COMMAND_TLM": pinned["BskBurnCmd_Payload_t"],
        "FCS_HK_TLM": pinned["FcsHkTlm_Payload_t"],
        "OBC_HK_TLM": pinned["ObcHk_Payload_t"],
    }
    for name, payload in payload_bytes.items():
        total = _pkt(packets, name).total_bytes()
        # CFE_MSG_TelemetryHeader_t is 16 B: primary (6) + time (6) + alignment (4).
        assert total == payload + 16, (
            f"{name}: defs {total} != C header {payload} + 16 B tlm header"
        )


def test_time_command_pairs_match_the_model(packets: list[Packet]) -> None:
    """BSK_LINK_TIME_SET and TIME_SYNC match orrery_bus_msg.h sizes plus the 8 B header."""
    header = (MISSION_DEFS.parent / "inc" / "orrery_bus_msg.h").read_text()
    pinned = dict(
        (match[1], int(match[0]))
        for match in [
            (s.split("==")[1].split(",")[0].strip(), s.split("sizeof(")[1].split(")")[0])
            for s in header.splitlines()
            if "_Static_assert(sizeof(" in s
        ]
    )
    pairs = (
        ("BSK_LINK_TIME_SET", "BskTimeSet_Payload_t"),
        ("BSK_LINK_TIME_SYNC", "BskTimeSync_Payload_t"),
    )
    for name, pair in pairs:
        assert _pkt(packets, name).total_bytes() == pinned[pair] + 8, (
            f"{name}: defs != C pair {pinned[pair]} + 8 B cmd header"
        )
    t_set = _pkt(packets, "BSK_LINK_TIME_SET")
    assert t_set.byte_offset(".Seconds") == 8
    assert t_set.byte_offset(".MicroSeconds") == 12
    assert _pkt(packets, "BSK_LINK_TIME_SYNC").byte_offset(".Mode") == 8


# Upstream app pairs that share MsgIds because only one of each pair is ever built.
SHARED_TOPIC_ALIASES: dict[str, set[frozenset[str]]] = {
    "TELECOMMAND_BASE_TOPICID": {
        frozenset({"TO_CMD", "TO_LAB_CMD"}),
        frozenset({"TO_SEND_HK", "TO_LAB_SEND_HK"}),
        frozenset({"CI_CMD", "CI_LAB_CMD"}),
        frozenset({"CI_SEND_HK", "CI_LAB_SEND_HK"}),
        frozenset({"CI_READ_UPLINK", "CI_LAB_READ_UPLINK"}),
    },
    "TELEMETRY_BASE_TOPICID": {
        frozenset({"TO_HK_TLM", "TO_LAB_HK_TLM"}),
        frozenset({"TO_DATA_TYPES", "TO_LAB_DATA_TYPES"}),
        frozenset({"CI_HK_TLM", "CI_LAB_HK_TLM"}),
        frozenset({"ES_SHELL_TLM", "TESTCASE_HK_TLM"}),
    },
}


def test_no_two_packets_share_a_topic() -> None:
    """No two packets share a topic id except the listed upstream alias pairs."""
    xml = (MISSION_DEFS / "cfe-topicids.xml").read_text()
    per_base: dict[str, dict[int, list[str]]] = {}
    for name, base, value in re.findall(
        r'<Define name="([A-Z0-9_]+)_TOPICID"\s+'
        r'value="\$\{CFE_MISSION/(TELE\w+_BASE_TOPICID)\} \+ (\d+)"',
        xml,
    ):
        per_base.setdefault(base, {}).setdefault(int(value), []).append(name)

    for base, by_value in per_base.items():
        allowed = SHARED_TOPIC_ALIASES.get(base, set())
        for number, names in sorted(by_value.items()):
            if len(names) > 1:
                assert frozenset(names) in allowed, (
                    f"{base} + {number} is claimed by {sorted(names)}: not a listed alias pair. "
                    "Renumber the newer packet (a retired id stays retired - the field remembers)"
                )


def test_topicids_header_mirrors_xml() -> None:
    """orrery_topicids.h == the topic <Define> values in cfe-topicids.xml."""
    xml = (MISSION_DEFS / "cfe-topicids.xml").read_text()
    xml_topics = {
        f"{pkg}_{topic}": int(value)
        for pkg, topic, value in re.findall(
            r'Define name="(BSK_LINK|FCS|OBC|CAM|EPS|THERMAL|PAYLOAD|GS_TCP|TICK_SCH)'
            r'_(\w+)_TOPICID"'
            r'\s+value="\$\{CFE_MISSION/\w+\} \+ (\d+)"',
            xml,
        )
    }
    header = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_topicids.h").read_text()
    # Registered part topics live in the generated include.
    header += (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_part_topicids.h").read_text()
    c_topics = {
        name.removeprefix("CFE_MISSION_").removesuffix("_TOPICID"): int(value)
        for name, value in re.findall(r"#define (CFE_MISSION_\w+_TOPICID) (\d+)", header)
    }
    assert c_topics
    for name, value in xml_topics.items():
        assert c_topics.get(name) == value, (
            f"topic {name}: XML {value} != C header {c_topics.get(name)}"
        )
    # Update this count when adding a topic.
    assert len(xml_topics) == len(c_topics) == 68
    assert not [n for n in c_topics if n.startswith("SPS")]


def test_time_cmd_mid_derives_from_topicids() -> None:
    """ORRERY_TIME_CMD_MID is the command MID base plus the cFE TIME topic 5.

    bsk_link sends SET_MET on it; no EDS packet describes it.
    """
    topicids = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_topicids.h").read_text()
    msgids = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_msgids.h").read_text()
    assert re.search(r"#define ORRERY_TIME_CMD_TOPICID 5\b", topicids), (
        "TIME_CMD topic must be the cFE service's block-relative id (5)"
    )
    mid_line = "ORRERY_TIME_CMD_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_TIME_CMD_TOPICID)"
    assert mid_line in msgids


def test_the_wake_is_scs_own_message_not_the_frame() -> None:
    """SC_WAKEUP uses upstream's TC+171 topic, and bsk_link sends it once per sensor frame.

    SC rejects any wakeup that is not its own 8-byte message, so it cannot share a MsgId.
    """
    xml = (MISSION_DEFS / "cfe-topicids.xml").read_text()
    seat = re.search(
        r'Define name="SC_WAKEUP_TOPICID"\s+value="\$\{CFE_MISSION/'
        r"TELECOMMAND_BASE_TOPICID} \+ (\d+)\"",
        xml,
    )
    assert seat and int(seat.group(1)) == 171, "sc's wake seat is upstream's TC+171"

    topicids = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_topicids.h").read_text()
    assert re.search(r"#define ORRERY_SC_WAKEUP_TOPICID 171\b", topicids), (
        "the link mirrors sc's wake port; a wrong mirror wakes nothing"
    )
    msgids = (REPO / "cfs_mission/mission/orrery_defs/inc/orrery_msgids.h").read_text()
    wake_mid = "ORRERY_SC_WAKEUP_MID (SAMPLE_CPU1_CMD_MID_BASE + ORRERY_SC_WAKEUP_TOPICID)"
    assert wake_mid in msgids

    # The override header does not map the wakeup to the sensor frame.
    hook = (REPO / "cfs_mission/mission/orrery_defs/config/sc_msgid_values.h").read_text()
    assert "BSK_LINK_SENSOR_FRAME_TLM_MID" not in hook
    assert (
        "#define SC_ORRERY_CMD_MID_WAKEUP  "
        "CFE_PLATFORM_CMD_TOPICID_TO_MIDV(CFE_MISSION_SC_WAKEUP_TOPICID)" in hook
    )

    # bsk_link sends the wakeup.
    src = REPO / "cfs_mission/mission/apps/bsk_link/fsw/src"
    link = "".join(path.read_text() for path in sorted(src.glob("*.c")))
    assert "BSK_Link_WakeSequencer();" in link
    assert "BSK_Link_InitCommand(&Wake, sizeof(Wake), ORRERY_SC_WAKEUP_MID)" in link


def test_downlink_table_streams_the_control_loop(packets: list[Packet]) -> None:
    """The downlink table carries the sensor frame, torque command and FCS HK, but no commands."""
    text = emit_c_table(packets, "088b2fa")
    assert '{0x08C8, "BSK_LINK_SENSOR_FRAME_TLM"}' in text
    assert '{0x08C9, "BSK_LINK_TORQUE_COMMAND_TLM"}' in text
    assert '{0x08CA, "FCS_HK_TLM"}' in text
    assert "FCS_CMD" not in text and "FCS_BURN" not in text


def test_step_ack_never_reaches_ground(packets: list[Packet]) -> None:
    """``BSK_LINK_STEP_ACK_TLM`` is a bus packet excluded from the defs and downlink table."""
    from codegen.eds2cosmos import TLM_EXCLUSIONS, mission_packets

    ack = _pkt(packets, "BSK_LINK_STEP_ACK_TLM")
    assert ack.msgid == 0x08CB
    assert "BSK_LINK_STEP_ACK_TLM" in TLM_EXCLUSIONS
    kept = mission_packets(packets)
    assert not any(p.name == "BSK_LINK_STEP_ACK_TLM" for p in kept)
    _, tlm_text = emit_cosmos(kept)
    assert "STEP_ACK" not in tlm_text
    assert "STEP_ACK" not in emit_c_table(kept, "088b2fa")


def test_equipment_report_never_reaches_ground(packets: list[Packet]) -> None:
    """``BSK_LINK_EQUIPMENT_STATE_TLM`` is bus-only: absent from the ground defs and downlink table.

    Operators read the equipment state from OBC_HK.
    """
    from codegen.eds2cosmos import TLM_EXCLUSIONS, mission_packets

    fit = _pkt(packets, "BSK_LINK_EQUIPMENT_STATE_TLM")
    assert "BSK_LINK_EQUIPMENT_STATE_TLM" in TLM_EXCLUSIONS
    kept = mission_packets(packets)
    assert not any(p.name == "BSK_LINK_EQUIPMENT_STATE_TLM" for p in kept)
    _, tlm_text = emit_cosmos(kept)
    assert "EQUIPMENT_STATE" not in tlm_text
    assert "EQUIPMENT_STATE" not in emit_c_table(kept, "088b2fa")
    assert fit.msgid == 0x08D9


def test_target_is_an_input_not_a_fork(eds: Eds) -> None:
    """--target changes only the COSMOS target name, byte for byte."""
    from codegen.eds2cosmos import mission_packets

    packets = mission_packets(eds.packets())
    default = emit_cosmos(packets)
    explicit = emit_cosmos(packets, target="SAT_CHIEF")
    renamed = emit_cosmos(packets, target="SAT_CHIEF2")

    for text in (*default, *explicit, *renamed):
        assert text.splitlines()[0].startswith(
            "# AUTO-GENERATED by codegen/eds2cosmos from cFS EDS content "
        ), "a generated def must name the content it was built from"

    assert default == explicit, "the default target must be SAT_CHIEF byte-identical"
    for original, swapped in zip(default, renamed, strict=True):
        expected = [line.replace("SAT_CHIEF ", "SAT_CHIEF2 ") for line in original.splitlines()]
        assert swapped.splitlines() == expected


def test_seds_states_reach_the_generated_def(eds: Eds) -> None:
    """EDS ``<States>`` enumerations become STATE lines in the generated truth defs."""
    from codegen.eds2cosmos import (
        TRUTH_CONTACT_CONTAINER,
        TRUTH_CONTAINER,
        TRUTH_LINK_CONTAINER,
        emit_cosmos_truth,
    )

    link = {
        i.name.rsplit(".", 1)[-1]: i
        for i in eds.leaf(TRUTH_LINK_CONTAINER, "BSK_LINK")
        if isinstance(i, Leaf)
    }
    assert link["Mode"].states == {
        0: "ENFORCE",
        1: "FORCE-LINK",
        2: "OUTAGE",
        3: "UPLINK LOSS",
        4: "DOWNLINK LOSS",
    }
    assert link["Access"].states == {0: "OUT OF CONTACT", 1: "IN CONTACT"}
    assert link["UplinkOpen"].states == {0: "CLOSED", 1: "OPEN"}
    assert link["RowsSeen"].states == {}, "counters carry no words"

    contact = {
        i.name.rsplit(".", 1)[-1]: i
        for i in eds.leaf(TRUTH_CONTACT_CONTAINER, "BSK_LINK")
        if isinstance(i, Leaf)
    }
    assert contact["Visible"].states == {0: "OUT OF CONTACT", 1: "IN CONTACT"}
    assert contact["DarkCode"].states == {
        0: "LINK",
        1: "BELOW HORIZON",
        2: "BELOW MARGIN",
        3: "NO TRANSPONDER",
    }

    text = emit_cosmos_truth(
        eds.leaf(TRUTH_CONTAINER, "BSK_LINK"),
        target="TRUTH_CHIEF",
        contact_items=eds.leaf(TRUTH_CONTACT_CONTAINER, "BSK_LINK"),
        link_items=eds.leaf(TRUTH_LINK_CONTAINER, "BSK_LINK"),
    )
    for line in (
        'STATE "FORCE-LINK" 1',
        'STATE "DOWNLINK LOSS" 4',
        'STATE "OUT OF CONTACT" 0',
        'STATE "IN CONTACT" 1',
    ):
        assert line in text


def test_link_state_writer_packs_the_eds_layout_field_for_field(eds: Eds) -> None:
    """`pack_link_state` matches the EDS LinkState layout field for field."""
    from sim.link_emulator import MODES, pack_link_state

    items = [i for i in eds.leaf("BSK_LINK/LinkState", "BSK_LINK") if isinstance(i, Leaf)]
    assert len(items) == 19
    blob = pack_link_state(
        "uplink-loss",
        True,
        False,
        True,
        42.5,
        111,
        (5, 6, 7, 8),
        (9600.0, 300, 2, 0.75),
        (1.25, 3, 40, 44.0),
        2,
    )
    assert len(blob) == 152
    expected = {
        "Mode": MODES.index("uplink-loss"),
        "Access": 1,
        "UplinkOpen": 0,
        "DownlinkOpen": 1,
        "ResultSimTimeS": 42.5,
        "RowsSeen": 111,
        "UplinkPassed": 5,
        "UplinkDropped": 6,
        "DownlinkPassed": 7,
        "DownlinkDropped": 8,
        "DownlinkRateBps": 9600.0,
        "TxQueuedBytes": 300,
        "RateDropped": 2,
        "DownlinkUtilisation": 0.75,
        "DelayS": 1.25,
        "UplinkInFlight": 3,
        "DownlinkInFlight": 40,
        "UplinkDueS": 44.0,
        "UplinkUnconfirmed": 2,
    }
    mode = next(i for i in items if i.name.endswith(".Mode"))
    assert [mode.states[k] for k in range(len(MODES))] == [
        m.upper().replace("-LOSS", " LOSS") for m in MODES
    ], "the emulator's mode order is not the EDS state order"
    bit_off = 0
    for item in items:
        assert item.bits == 64, f"{item.name} is not an 8-byte scalar"
        assert bit_off % 8 == 0
        short = item.name.rsplit(".", 1)[-1]
        floats = (
            "ResultSimTimeS",
            "DownlinkRateBps",
            "DownlinkUtilisation",
            "DelayS",
            "UplinkDueS",
        )
        fmt = "<d" if short in floats else "<Q"
        got = struct.unpack_from(fmt, blob, bit_off // 8)[0]
        assert got == expected[short], item.name
        bit_off += item.bits
    assert bit_off == 152 * 8


def test_truth_defs_generated_from_the_bare_containers(eds: Eds) -> None:
    """Truth defs are generated from BSK_LINK's headerless containers as tlm-only packets."""
    from codegen.eds2cosmos import _cosmos_name, emit_cosmos_truth

    items = eds.leaf("BSK_LINK/TruthState", "BSK_LINK")
    assert len(items) == 22, "TruthState is 22 float64s (176 B: 14 orbit + burn + fuel)"
    contact_items = eds.leaf("BSK_LINK/ContactState", "BSK_LINK")
    assert len(contact_items) == 12, (
        "ContactState is 12 scalars (96 B: result, RF tail, rate, light time)"
    )
    link_items = eds.leaf("BSK_LINK/LinkState", "BSK_LINK")
    assert len(link_items) == 19, "LinkState is 19 scalars (152 B, the link emulator's row)"
    text = emit_cosmos_truth(
        items, target="TRUTH_CHIEF", contact_items=contact_items, link_items=link_items
    )
    assert "APPEND_ID_ITEM PACKET_ID 8 UINT 1" in text
    assert "APPEND_ID_ITEM PACKET_ID 8 UINT 2" in text
    assert "APPEND_ID_ITEM PACKET_ID 8 UINT 3" in text
    assert "APPEND_ITEM PACKET_LENGTH 16 UINT" in text
    assert text.count("APPEND_ITEM") == 3 * 2 + 22 + 12 + 19  # per packet: reserved + length
    for item in items + contact_items + link_items:
        assert f"APPEND_ITEM {_cosmos_name(item.name)}" in text
    assert "COMMAND" not in text
