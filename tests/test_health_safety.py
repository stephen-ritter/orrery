"""HS on every flight computer: its generated tables, the world's watchdog, and resets.

The registry's ``health`` field becomes HS's app monitor, message action and execution
counter rows; the world times the watchdog HS services and logs a processor reset when it
expires; control turns each reset into cFE's reset type and subtype.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegen.emit_startup import HEALTH, AppRow, StartupTableError, load_apps
from codegen.emit_tables import (
    HS_APP_CYCLES,
    HS_MAX_MSG_ACT_TYPES,
    default_header,
    render_health_safety,
    vehicle_header,
)
from sim.debrief import applied_entries, onboard_entries
from sim.fsw_tables import TableError
from sim.watchdog import WATCHDOG_FMT, Watchdog, WatchdogReport, decode_watchdog

REPO = Path(__file__).resolve().parents[1]
SCENARIOS = REPO / "sim" / "scenarios"


def _row(name: str, health: str, **extra: Any) -> AppRow:  # noqa: ANN401 - AppRow fields
    fields: dict[str, Any] = {
        "name": name,
        "class_name": "CFE_APP",
        "entry": f"{name.upper()}_AppMain",
        "short": name.upper(),
        "priority": 60,
        "stack": 65536,
        "flags": "0x0",
        "load": 0,
        "baseline": True,
        "health": health,
        **extra,
    }
    return AppRow(**fields)


def _evs(stamp: str, app: str, eid: int, text: str) -> str:
    return f"EVS Port1 {stamp} 66/1/{app} {eid}: {text}"


# --- the registry and the generated rows ------------------------------------------------


def test_every_app_on_the_simulation_clock_names_a_health_action() -> None:
    """bsk_link, HS and the host-clock CF, cf_tcp and SBN go unwatched; the rest have actions."""
    rows = {row.name: row.health for row in load_apps()}
    unwatched = sorted(name for name, health in rows.items() if health == "none")
    assert unwatched == [
        "bsk_link",
        "cf",
        "cf_tcp",
        "cfe_assert",
        "hs",
        "sbn",
        "sbn_f_xlink",
        "sbn_link",
    ], unwatched
    assert set(rows.values()) <= set(HEALTH), rows


def test_apps_whose_sockets_outlive_them_reset_the_processor() -> None:
    """gs_tcp cannot rebind its ports in the same process, so HS resets the processor."""
    rows = {row.name: row.health for row in load_apps()}
    assert rows["gs_tcp"] == rows["fcs"] == rows["tick_sch"] == "processor_reset", rows


def test_an_unknown_health_action_is_refused(tmp_path: Path) -> None:
    """A registry row whose ``health`` HS cannot carry out is refused when the registry loads."""
    text = (REPO / "registry" / "apps.toml").read_text(encoding="utf-8")
    bad = tmp_path / "apps.toml"
    bad.write_text(text.replace('health = "restart"', 'health = "reboot"', 1), "utf-8")
    with pytest.raises(StartupTableError, match="reboot"):
        load_apps(bad)


def test_a_restartable_app_gets_a_start_app_action_with_its_boot_fields() -> None:
    """A ``restart`` row is a message action whose START_APP carries the ES name and module."""
    lines = render_health_safety(
        [
            _row("tick_sch", "processor_reset"),
            _row("obc_hk", "restart", priority=66),
            _row("eps", "event"),
            _row("cam", "restart", stack=32768),
            _row("bsk_link", "none"),
        ]
    )
    text = "\n".join(lines)
    assert 'ORRERY_HS_AMT("TICK_SCH", 10u, HS_AMTActType_PROC_RESET)' in text, text
    assert 'ORRERY_HS_AMT("OBC_HK", 10u, ORRERY_HS_RESTART_ACTION(0))' in text, text
    assert 'ORRERY_HS_AMT("EPS", 10u, HS_AMTActType_EVENT)' in text, text
    assert 'ORRERY_HS_AMT("CAM", 10u, ORRERY_HS_RESTART_ACTION(1))' in text, text
    assert '"BSK_LINK"' not in text, "an app with health none is monitored"
    assert 'ORRERY_HS_START_APP("OBC_HK", "obc_hk", "OBC_HK_AppMain", 66u, 65536u)' in text
    assert 'ORRERY_HS_START_APP("CAM", "cam", "CAM_AppMain", 60u, 32768u)' in text
    assert "#define ORRERY_HS_START_APPS_COUNT 2u" in text, text
    assert "#define ORRERY_HS_EXEC_COUNTERS_COUNT 4u" in text, text
    assert HS_APP_CYCLES == 10


def test_an_empty_list_is_still_a_valid_initializer() -> None:
    """A vehicle with no restartable app writes one zero row, not an empty brace."""
    text = "\n".join(render_health_safety([_row("tick_sch", "processor_reset")]))
    assert "#define ORRERY_HS_START_APPS_COUNT 0u" in text, text
    assert "ORRERY_HS_START_APPS \\\n    {0}, \\" in text, text


def test_more_restarts_than_hs_holds_are_refused() -> None:
    """Each restart takes one of HS's message actions; one too many is a table error."""
    rows = [_row(f"app{i}", "restart") for i in range(HS_MAX_MSG_ACT_TYPES + 1)]
    with pytest.raises(TableError, match="restarts"):
        render_health_safety(rows)


def test_a_vehicle_monitors_only_the_apps_it_runs() -> None:
    """lesson_health_safety's chief has no recorder, so HS watches no DS, FM or HK."""
    header = vehicle_header(SCENARIOS / "lesson_health_safety.toml", "chief")
    assert 'ORRERY_HS_AMT("EPS"' in header and 'ORRERY_HS_AMT("GS_TCP"' in header, header
    assert '"DS"' not in header and '"FM"' not in header, header
    assert 'ORRERY_HS_AMT("TICK_SCH"' in default_header()


# --- the world's watchdog ---------------------------------------------------------------


def _report(services: int, enabled: bool = True, timeout_s: float = 10.0) -> WatchdogReport:
    return WatchdogReport(enabled, timeout_s, services)


def test_a_report_decodes_from_the_bsk_link_layout() -> None:
    """The frame is three little-endian words: enabled, timeout in ms, services."""
    body = struct.pack(WATCHDOG_FMT, 1, 10000, 42)
    assert decode_watchdog(body) == WatchdogReport(True, 10.0, 42)
    with pytest.raises(ValueError, match="watchdog report"):
        decode_watchdog(body[:-1])


def test_an_unserviced_watchdog_expires_once_after_its_timeout() -> None:
    """With the service count stuck, the watchdog expires past the timeout, and only once."""
    dog = Watchdog()
    dog.note(_report(5), 100.0)
    dog.note(_report(5), 105.0)
    assert not dog.expires(110.0), "expired at exactly the timeout"
    assert dog.expires(110.5)
    assert not dog.expires(130.0), "expired twice"
    assert dog.expiries == 1


def test_a_service_or_a_new_boot_rearms_the_watchdog() -> None:
    """Each service restarts the timer; a fresh boot's count restarts it after an expiry."""
    dog = Watchdog()
    for t in range(100, 130):
        dog.note(_report(t), float(t))
        assert not dog.expires(float(t) + 0.5), f"expired at {t} while serviced"
    assert dog.expires(141.0)
    dog.note(_report(0, enabled=False), 145.0)
    dog.note(_report(0), 148.0)
    assert not dog.expires(150.0)
    assert dog.expires(158.5), "a new boot's watchdog never expired"


def test_a_disabled_watchdog_never_expires() -> None:
    """Before HS enables it, or when HS disables it, no amount of time expires it."""
    dog = Watchdog()
    assert not dog.expires(1e6), "expired before any report"
    dog.note(_report(3, enabled=False), 0.0)
    assert not dog.expires(1e6)


def test_an_expired_watchdog_logs_a_processor_reset_from_the_watchdog() -> None:
    """The instructor's tick turns an expiry into a fault record with source watchdog."""
    from sim.instructor import Instructor

    applied: list[tuple[dict[str, Any], str]] = []
    channel = SimpleNamespace(watchdog=Watchdog())
    channel.watchdog.note(_report(1), 0.0)
    instructor: Any = Instructor.__new__(Instructor)
    instructor.bodies = [SimpleNamespace(name="chief", fire_stuck_thrusters=lambda: None)]
    instructor.driver = SimpleNamespace(channels=[channel], frame=12)
    instructor.control = SimpleNamespace(
        apply=lambda command, tick, t, source: applied.append((command, source))
    )
    instructor._watch_next = 1e9
    instructor._tick(5.0)
    assert applied == []
    instructor._tick(11.0)
    instructor._tick(12.0)
    assert applied == [
        (
            {
                "kind": "fault",
                "vehicle": "chief",
                "component": "fsw",
                "fault": "processor_reset",
            },
            "watchdog",
        )
    ], applied


# --- control and the debrief ------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "source", "expected"),
    [
        ("processor_reset", "instructor", ("processor", 5)),
        ("processor_reset", "watchdog", ("processor", 4)),
        ("power_on_reset", "scenario", ("power_on", 1)),
    ],
)
def test_control_restarts_the_core_with_the_reset_cfe_reports(
    fault: str, source: str, expected: tuple[str, int]
) -> None:
    """A logged reset reaches the flight computer as cFE's reset type and subtype."""
    import asyncio

    from control.backend import ServicesBackend
    from sim.faults import RESETS

    calls: list[tuple[int, str, int]] = []

    class Computer:
        async def restart(self, slot: int, reset: str, subtype: int) -> dict[str, Any]:
            calls.append((slot, reset, subtype))
            return {}

    record = {
        "kind": "fault",
        "source": source,
        "tick": 7,
        "args": {"vehicle": "chief", "component": "fsw", "fault": fault},
        "result": {"route": "fsw", "reset": RESETS[fault]},
    }

    class World:
        def of(self, _run_id: str) -> World:
            return self

        async def events(self) -> bytes:
            return (json.dumps(record) + "\n").encode()

    backend: Any = ServicesBackend.__new__(ServicesBackend)
    backend.world = World()
    plan: Any = SimpleNamespace(vehicles=[SimpleNamespace(name="chief", slot=3)])
    flight: Any = SimpleNamespace(events_seen=0, computers={"chief": Computer()})
    ctx: Any = SimpleNamespace(log=lambda *_args: None, record=SimpleNamespace(id="r1"))
    asyncio.run(backend._act_on_events(ctx, plan, flight))
    assert calls == [(3, *expected)], calls


def test_the_debrief_shows_hs_actions_and_each_reboot() -> None:
    """HS's restart and reset events, and every boot after the first, reach the timeline."""
    lines = [
        "CFE_PSP: Starting the cFE with a POWER ON reset.",
        _evs("1980-012-14:00:00.00000", "BSK_LINK", 13, "mission clock slaved to link timecode"),
        _evs("1980-001-00:00:40.00000", "HS", 43, "App Monitor Failure: APP:(OBC_HK): Action: "),
        _evs("1980-001-00:01:00.00000", "HS", 42, "App Monitor Failure: APP:(GS_TCP): Action: "),
        "CFE_PSP: Starting the cFE with a PROCESSOR reset.",
        _evs("1980-012-14:03:20.50000", "FCS", 36, "FCS.Gains recovered from the critical data"),
    ]
    got = [(e["t"], e["category"], e["severity"]) for e in onboard_entries("chief", lines, 0)]
    assert got == [
        (40.0, "health", "warning"),
        (60.0, "health", "critical"),
        (60.0, "reset", "critical"),
        (60.0, "table", "info"),
    ], got
    titles = [e["title"] for e in onboard_entries("chief", lines, 0)]
    assert titles[2] == "flight software rebooted: processor reset", titles


def test_the_debrief_names_a_watchdog_reset() -> None:
    """A fault record from the watchdog reads as an expired watchdog, not an instructor fault."""
    record = {
        "kind": "fault",
        "source": "watchdog",
        "sim_time_s": 141.0,
        "args": {"vehicle": "chief", "component": "fsw", "fault": "processor_reset"},
    }
    (entry,) = applied_entries([record], 0.0, [])
    assert (entry["t"], entry["category"], entry["title"]) == (141.0, "reset", "watchdog expired")
    assert entry["by"] == "watchdog", entry


def test_a_reboot_takes_the_first_sim_time_of_its_boot() -> None:
    """The world holds while the core is down, so a reboot reads at its boot's first sim time."""
    lines = [
        "CFE_PSP: Starting the cFE with a POWER ON reset.",
        _evs("1980-012-14:00:00.00000", "BSK_LINK", 13, "mission clock slaved to link timecode"),
        _evs("1980-001-00:02:12.00000", "BSK_LINK", 45, "instructor fault: app HS deleted"),
        "CFE_PSP: Starting the cFE with a PROCESSOR reset.",
        _evs("1980-001-00:02:12.00000", "FCS", 36, "FCS.Gains recovered from the critical data"),
        _evs("1980-001-00:02:12.00000", "BSK_LINK", 13, "mission clock slaved to link timecode"),
        _evs("1980-001-00:02:23.00000", "BSK_LINK", 8, "step ack forwarded t=143.0s"),
    ]
    got = [(e["t"], e["category"]) for e in onboard_entries("chief", lines, 0)]
    assert (143.0, "reset") in got and (143.0, "table") in got, got
