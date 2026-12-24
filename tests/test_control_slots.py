"""Flight slot reservations: a run's consecutive slots fix the ground ports COSMOS dials."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from control.plan import plan_scenario
from control.slots import Block, NoSlots, SlotBook, UnknownReservation, slot_table
from sim.fleet import ports
from tests.test_control_api import FakeBackend, _app, _body, _wait_status

REPO = Path(__file__).resolve().parent.parent
PAIR = ("chief", "deputy")


class Clock:
    """A settable clock in seconds."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def __call__(self) -> float:
        """Return the time."""
        return self.now


def test_a_reservation_takes_the_lowest_block_that_fits() -> None:
    """Blocks are consecutive; a gap too small for the scenario is skipped."""
    book = SlotBook()
    first = book.reserve("a", PAIR, range(8), [Block(2, ("x",))])
    assert list(first.block.slots) == [0, 1]
    second = book.reserve("b", PAIR, range(8), [Block(2, ("x",))])
    assert list(second.block.slots) == [3, 4], "slot 2 flies a run and 0-1 are reserved"
    with pytest.raises(NoSlots, match="needs 3 consecutive free flight slots"):
        book.reserve("c", ("p", "q", "r"), range(8), [Block(2, ("x",)), Block(6, ("y", "z"))])


def test_a_reservation_lapses_and_a_claim_must_match_it() -> None:
    """A lapsed, released or mismatched reservation is refused; a claim uses it up."""
    clock = Clock()
    book = SlotBook(clock)
    held = book.reserve("pair_ops", PAIR, range(4), [])
    with pytest.raises(UnknownReservation, match="deputy, not pair_ops with chief:"):
        book.claim(held.id, "pair_ops", ("chief",))
    assert book.claim(held.id, "pair_ops", PAIR) == Block(0, PAIR)
    with pytest.raises(UnknownReservation):
        book.claim(held.id, "pair_ops", PAIR)
    late = book.reserve("pair_ops", PAIR, range(4), [])
    clock.now += 3600
    assert book.reservations() == []
    with pytest.raises(UnknownReservation, match="lapsed or was released"):
        book.claim(late.id, "pair_ops", PAIR)


def test_a_scenario_gets_its_last_block_back_when_it_is_free() -> None:
    """Ports stay the same from one flight to the next unless another run holds them."""
    book = SlotBook()
    first = book.reserve("pair_ops", PAIR, range(8), [Block(0, ("x",))])
    assert first.block.base == 1
    book.claim(first.id, "pair_ops", PAIR)
    again = book.reserve("pair_ops", PAIR, range(8), [], prefer=book.recent["pair_ops"])
    assert again.block.base == 1, "slot 0 is free but the scenario flew in 1-2"
    book.release(again.id)
    taken = book.reserve("pair_ops", PAIR, range(8), [Block(2, ("y",))], prefer=1)
    assert taken.block.base == 0, "slot 2 is taken, so the lowest free block fits"


def test_renewing_keeps_a_reservation_past_its_first_half_hour() -> None:
    """An open Fly dialog renews its hold; a lapsed one cannot be renewed."""
    clock = Clock()
    book = SlotBook(clock)
    held = book.reserve("pair_ops", PAIR, range(4), [])
    clock.now += 1700
    book.renew(held.id)
    clock.now += 1700
    assert [r.id for r in book.reservations()] == [held.id]
    clock.now += 1900
    with pytest.raises(UnknownReservation):
        book.renew(held.id)


def test_the_slot_table_names_what_holds_each_slot() -> None:
    """Free, reserved and flying slots each carry their ground ports."""
    book = SlotBook()
    book.reserve("pair_ops", PAIR, range(5), [Block(0, ("sparrow",))])
    run = {"id": "r1", "stem": "solo", "status": "flying"}
    rows = slot_table(range(5), book.reservations(), [(run, Block(0, ("sparrow",)))])
    assert [r["state"] for r in rows] == ["flying", "reserved", "reserved", "free", "free"]
    assert rows[0]["target"] == "SAT_SPARROW" and rows[0]["run"] == "r1"
    assert rows[2]["name"] == "deputy" and rows[2]["stem"] == "pair_ops"
    assert rows[2]["ports"] == {"downlink": 5054, "uplink": 5055, "cfdp": 5302, "truth": 5154}
    assert rows[4]["ports"]["downlink"] == ports(4).downlink


def test_a_plan_at_a_slot_base_moves_every_port_and_crosslink_end() -> None:
    """Spacecraft n flies in slot base + n, and the world is told the base."""
    plan = plan_scenario(REPO / "sim" / "scenarios" / "lesson_crosslink_relay.toml", 5)
    assert [v.slot for v in plan.vehicles] == [5, 6]
    assert plan.vehicles[0].ports == ports(5)
    assert plan.world_options["port_base"] == "5"
    assert {(x.tx_instance, x.rx_instance) for x in plan.crosslinks} <= {(5, 6), (6, 5)}
    assert plan.crosslinks, "the lesson declares a crosslink"


def test_crosslink_ends_keep_their_processor_ids_in_every_slot() -> None:
    """Each core boots with the id its peer's firmware holds, on its own slot's crosslink port."""
    path = REPO / "sim" / "scenarios" / "lesson_crosslink_relay.toml"
    for base in (0, 2, 5):
        plan = plan_scenario(path, base)
        envs = [v.core_env("world") for v in plan.vehicles]
        ids = [env["ORRERY_PROCESSOR_ID"] for env in envs]
        assert ids == ["1", "2"], f"slot base {base} boots processors {ids}"
        listening = [env["ORRERY_XLINK_PORT"] for env in envs]
        want = [str(ports(base + n).radio_xlink) for n in range(2)]
        assert listening == want, f"slot base {base} listens on {listening}, want {want}"
        for link in plan.crosslinks:
            held = (link.tx_processor, link.rx_processor)
            assert held == (link.tx_instance - base + 1, link.rx_instance - base + 1), held
            for v in plan.vehicles:
                assert f"ORRERY_SBN_PEER({v.processor}u" in v.tables_header, v.name


def test_a_lone_spacecraft_at_a_slot_base_is_placed_by_instance() -> None:
    """A single-spacecraft world takes the slot as its instance, not as a fleet base."""
    plan = plan_scenario(REPO / "sim" / "scenarios" / "camera_snap.toml", 3)
    assert [v.slot for v in plan.vehicles] == [3]
    assert plan.vehicles[0].ports == ports(3)
    assert plan.world_options.get("instance") == "3", plan.world_options
    assert "port_base" not in plan.world_options, plan.world_options


def test_a_run_flies_in_its_reserved_slots(tmp_path: Path) -> None:
    """Reserve, see the ports, fly in them; a reservation is used once."""
    with _app(tmp_path, FakeBackend(hold=True)) as client:
        first = client.post("/api/reservations", json={"stem": "other", "vehicles": ["solo"]})
        assert first.status_code == 201, first.text
        pair = {"stem": "pair_cam", "vehicles": ["chief", "deputy"]}
        held = client.post("/api/reservations", json=pair)
        assert held.json()["base"] == 1, held.text
        assert held.json()["vehicles"][0]["ports"]["downlink"] == ports(1).downlink
        rows = client.get("/api/ports").json()["slots"]
        assert [r["state"] for r in rows] == ["reserved", "reserved", "reserved", "free"]
        run = client.post("/api/runs", json=_body(reservation=held.json()["id"])).json()
        assert run["slot_base"] == 1, run
        _wait_status(client, run["id"], {"flying"})
        rows = client.get("/api/ports").json()["slots"]
        assert rows[1]["state"] == "flying" and rows[1]["run"] == run["id"], rows[1]
        client.post(f"/api/runs/{run['id']}/stop")
        _wait_status(client, run["id"], {"stopped"})
        again = client.post("/api/runs", json=_body(reservation=held.json()["id"]))
        assert again.status_code == 409 and "prepare again" in again.text, again.text
        assert client.delete(f"/api/reservations/{first.json()['id']}").status_code == 204
        states = [r["state"] for r in client.get("/api/ports").json()["slots"]]
        assert states == ["free"] * 4, states


def test_a_scenario_flies_again_in_the_slots_it_last_flew_in(tmp_path: Path) -> None:
    """The second flight of a scenario reserves its first flight's block, even after release."""
    with _app(tmp_path, FakeBackend()) as client:
        other = client.post("/api/reservations", json={"stem": "other", "vehicles": ["solo"]})
        run = client.post("/api/runs", json=_body()).json()
        _wait_status(client, run["id"], {"succeeded"})
        client.delete(f"/api/reservations/{other.json()['id']}")
        pair = {"stem": "pair_cam", "vehicles": ["chief", "deputy"]}
        held = client.post("/api/reservations", json=pair).json()
        assert held["base"] == run["slot_base"] == 1, (held, run["slot_base"])
        renewed = client.put(f"/api/reservations/{held['id']}")
        assert renewed.status_code == 200 and renewed.json()["expires"] >= held["expires"]
        assert client.put("/api/reservations/nope").status_code == 404


def test_a_run_without_a_reservation_takes_the_first_free_block(tmp_path: Path) -> None:
    """The CLI and API callers that do not reserve still get slots."""
    with _app(tmp_path, FakeBackend()) as client:
        client.post("/api/reservations", json={"stem": "other", "vehicles": ["solo"]})
        run = client.post("/api/runs", json=_body()).json()
        assert run["slot_base"] == 1, run
