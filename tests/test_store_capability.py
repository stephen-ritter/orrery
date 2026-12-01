"""The store law is capability-driven (behavior registry, FACTORY rung 2b).

`emit_store` must not know the camera exists. The old door detected
writers by reading `doc["camera"]` by name, which made "an organ that
keeps files" a fact about ONE part, written in Python - the first new
payload with a store would have needed new generator code. Now the
registry declares recorder outlets (`[part.store]`) and the door iterates
declarations: a writer with no sized recorder is refused, and a recorder
no part declares is refused the other way. These tests are the proof of
amnesia: a synthetic registry with a part the camera has never heard of
flights the whole law, and the real scenarios keep their exact rows.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from codegen.emit_store import StoreDoorError, store_rows
from sim.parts import REPO, load_registry

SCENARIOS = REPO / "sim" / "scenarios"

FAKE_REGISTRY = """
[[part]]
name = "reel"
display = "Synthetic tape recorder (this test's world only)"
zmq_topic = "REELSTATE"
eds_container = "BSK_LINK/ReelState"
container_bytes = 32
topic_offset = 900
topic_name = "BSK_LINK_REEL_STATE_TLM_TOPICID"
mid_name = "BSK_LINK_REEL_STATE_TLM"
consumer = "bsk_link"

[part.store]
payload = "tape"
rate_block = "recorder"
rate_field = "write_rate"
"""


def _registry(tmp_path: Path) -> Path:
    reg = tmp_path / "parts_fake.toml"
    reg.write_text(FAKE_REGISTRY, encoding="utf-8")
    return reg


def _scenario(tmp_path: Path, text: str) -> Path:
    scen = tmp_path / "fake_world.toml"
    scen.write_text(text, encoding="utf-8")
    return scen


def test_the_real_registry_declares_exactly_the_cam_outlet() -> None:
    """Today the camera is the only declared outlet - and it says so by row, not by name."""
    caps = {p.store.payload: p.store for p in load_registry() if p.store is not None}
    assert set(caps) == {"cam"}
    assert caps["cam"].rate_block == "camera"
    assert caps["cam"].rate_field == "record_rate"


def test_real_scenarios_keep_their_rows_exact(tmp_path: Path) -> None:
    """Byte-identical law: making the door generic moved no existing store."""
    golden = {
        "camera_record.toml": [("chief", "cam", 67108864, 512)],
        "camera_downlink.toml": [("chief", "cam", 67108864, 512)],
    }
    for name, expected in golden.items():
        assert store_rows(SCENARIOS / name) == expected
    # every scenario that declares stores must still pass the door at all
    for scen in sorted(SCENARIOS.glob("*.toml")):
        if "[[store]]" not in scen.read_text(encoding="utf-8"):
            continue
        rows = store_rows(scen)
        assert rows, f"{scen.name}: declares stores yet the door returns none"


def test_a_foreign_part_flights_the_whole_law(tmp_path: Path) -> None:
    """The generator's amnesia proof: a part named 'reel', a payload named 'tape'.

    Nothing here is a camera; if any code path still knew one, this world
    could not land its store row.
    """
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[recorder]]
parent = "probe"
write_rate = 2

[[store]]
parent = "probe"
payload = "tape"
capacity_bytes = 4096
capacity_files = 8
""",
        ),
    )
    assert store_rows(scen, registry=load_registry(reg)) == [("probe", "tape", 4096, 8)]


def test_a_writer_without_a_recorder_is_refused(tmp_path: Path) -> None:
    """The original law, now capability-driven: writing bytes demands a sized recorder."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[recorder]]
parent = "probe"
write_rate = 2
""",
        ),
    )
    with pytest.raises(StoreDoorError, match=r"tape.*no sized recorder.*probe"):
        store_rows(scen, registry=load_registry(reg))


def test_a_recorder_no_part_declares_is_refused(tmp_path: Path) -> None:
    """The second direction: an unclaimed recorder used to be a silent no-op."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[store]]
parent = "probe"
payload = "ghost"
capacity_bytes = 4096
capacity_files = 8
""",
        ),
    )
    with pytest.raises(StoreDoorError, match=r"no part declares.*ghost"):
        store_rows(scen, registry=load_registry(reg))


def test_two_parts_cannot_claim_one_payload(tmp_path: Path) -> None:
    """The ledger keys rows by payload, so one payload cannot have two owners."""
    reg = _registry(tmp_path)
    dupe = reg.read_text(encoding="utf-8") + FAKE_REGISTRY.replace(
        'name = "reel"', 'name = "spool"'
    ).replace("REEL", "SPOOL").replace("900", "901")
    reg.write_text(dupe, encoding="utf-8")
    with pytest.raises(ValueError, match="one recorder payload claimed by two parts"):
        load_registry(reg)


def test_sizing_laws_survive_the_generalization(tmp_path: Path) -> None:
    """LEDGER_REACH and the one-row-per-store law grade foreign payloads too."""
    reg, scen = (
        _registry(tmp_path),
        _scenario(
            tmp_path,
            """
[[store]]
parent = "probe"
payload = "tape"
capacity_bytes = 4096
capacity_files = 513
""",
        ),
    )
    with pytest.raises(StoreDoorError, match="beyond its own index"):
        store_rows(scen, registry=load_registry(reg))
    scen.write_text(
        """
[[store]]
parent = "probe"
payload = "tape"
capacity_bytes = 4096
capacity_files = 8

[[store]]
parent = "probe"
payload = "tape"
capacity_bytes = 8192
capacity_files = 8
""",
        encoding="utf-8",
    )
    with pytest.raises(StoreDoorError, match="two truths about one store"):
        store_rows(scen, registry=load_registry(reg))


def test_no_scenario_out_grows_the_camera_a_store() -> None:
    """Cross-check against the raw documents: every cam writer has its row.

    This recomputes the old camera-named rule straight from the TOML files
    and demands the generic door agrees with it for every scenario - the
    byte-identical law, checked as a set rather than sampled by golden.
    """
    for scen in sorted(SCENARIOS.glob("*.toml")):
        doc = tomllib.loads(scen.read_text(encoding="utf-8"))
        if not doc.get("store"):
            continue
        old_writers = {
            str(c["parent"]) for c in doc.get("camera", []) if int(c.get("record_rate", 0)) > 0
        }
        rows = store_rows(scen)
        cam_rows = {v for v, p, _n, _f in rows if p == "cam"}
        assert old_writers <= cam_rows, f"{scen.name}: a writer lost its recorder's row"
