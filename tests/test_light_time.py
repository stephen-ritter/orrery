"""Light time on the space link: the plan-time round-trip bound and the CFDP timers it sets."""

from __future__ import annotations

from pathlib import Path

from bskforge import validate_scenario

from codegen.emit_plugin import cfdp_plugin_lines, scenario_cfdp_timers
from codegen.emit_tables import default_header, render_cfdp
from sim.fleet import scenario_vehicles
from sim.light_time import (
    CF_INACTIVITY_S,
    CF_TIMER_S,
    LIGHT_SPEED_M_S,
    cfdp_timers,
    farthest_range_m,
    max_round_trip_s,
)
from sim.samples import last_sample, link_delays

SCENARIOS = Path(__file__).resolve().parents[1] / "sim" / "scenarios"
EARTH_RADIUS_M = 6378136.6


def _config(orbit: dict, stations: list[str] | None = None, duration: float = 600.0):  # noqa: ANN202
    return validate_scenario(
        {
            "simulation": {"name": "t", "duration": duration},
            "ground_station": [{"name": "hq", "lat": 0.0, "long": 0.0}],
            "spacecraft": [
                {
                    "name": "sc",
                    "orbit": orbit,
                    "ground_stations": ["hq"] if stations is None else stations,
                }
            ],
        }
    )


def test_a_bound_orbit_is_bounded_by_apoapsis_plus_the_body_radius() -> None:
    """Elements and an equivalent position and velocity give the same farthest range."""
    elements = {"type": "elements", "elements": {"a": 2.0e7, "e": 0.5}}
    assert farthest_range_m(_config(elements), "sc") == 3.0e7 + EARTH_RADIUS_M
    mu = 3.986004415e14
    periapsis = 1.0e7
    speed = (mu * (2.0 / periapsis - 1.0 / 2.0e7)) ** 0.5
    rv = {"type": "rv", "rv": {"position": [periapsis, 0, 0], "velocity": [0, speed, 0]}}
    assert abs(farthest_range_m(_config(rv), "sc") - (3.0e7 + EARTH_RADIUS_M)) < 1.0


def test_an_unbound_orbit_is_bounded_by_its_speed_over_the_run() -> None:
    """A departing spacecraft can be no farther than its start plus speed times duration."""
    rv = {"type": "rv", "rv": {"position": [7.0e6, 0, 0], "velocity": [0, 12000.0, 0]}}
    assert farthest_range_m(_config(rv, duration=100.0), "sc") == 7.0e6 + 1.2e6 + EARTH_RADIUS_M


def test_a_spacecraft_without_a_station_has_no_round_trip() -> None:
    """No station, no access row and no light time: the timers keep their defaults."""
    config = _config({"type": "elements", "elements": {"a": 4.0e8}}, stations=[])
    assert max_round_trip_s(config, "sc") == 0.0


def test_cfdp_timers_grow_by_twice_the_round_trip_and_leo_keeps_the_defaults() -> None:
    """LEO rounds to no change; a lunar distance adds about 5 s to every timer."""
    assert cfdp_timers(0.09) == cfdp_timers(0.0)
    assert (cfdp_timers(0.0).ack_s, cfdp_timers(0.0).inactivity_s) == (CF_TIMER_S, CF_INACTIVITY_S)
    lunar = cfdp_timers(2.0 * 3.85e8 / LIGHT_SPEED_M_S)
    assert (lunar.ack_s, lunar.nak_s, lunar.inactivity_s) == (10, 10, 125)


def test_the_flight_and_ground_engines_get_the_same_timers() -> None:
    """CF's header and the COSMOS engine carry the timers the scenario's round trip sets."""
    lunar = SCENARIOS / "lesson_lunar_delay.toml"
    timers = scenario_cfdp_timers(lunar)
    lines = "\n".join(cfdp_plugin_lines(scenario_vehicles(lunar), "/root", timers))
    chief = timers["chief"]
    assert chief.ack_s > CF_TIMER_S
    assert f"OPTION ack_timer_interval {chief.ack_s}" in lines
    assert f"OPTION nak_timer_expiration_limit {chief.limit}" in lines
    assert f"#define ORRERY_CF_ACK_TIMER_S {chief.ack_s}u" in render_cfdp(chief)
    assert f"#define ORRERY_CF_ACK_TIMER_S {CF_TIMER_S}u" in default_header()


def test_the_last_sample_names_each_spacecraft_delay(tmp_path: Path) -> None:
    """The world reports the newest tick's one-way delay per spacecraft."""
    path = tmp_path / "samples.jsonl"
    assert last_sample(path) is None
    path.write_text(
        '{"format": "orrery-samples"}\n'
        '{"t": 1.0, "chief": {"link": {"delay_s": 1.2}}}\n'
        '{"t": 2.0, "chief": {"link": {"delay_s": 1.25}}, "deputy": {"link": null}}\n',
        encoding="utf-8",
    )
    assert link_delays(last_sample(path)) == {"chief": 1.25}


def test_a_tick_line_gives_each_spacecrafts_contact() -> None:
    """Access and both directions come through; a craft with no link report is left out."""
    from sim.samples import link_contact

    open_link = {"delay_s": 0.1, "access": None, "uplink": True, "downlink": True}
    row = {"t": 1.0, "chief": {"link": open_link}, "deputy": {"link": None}}
    assert link_contact(row) == {"chief": {"access": None, "uplink": True, "downlink": True}}
    assert link_contact(None) == {}
