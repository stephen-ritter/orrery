"""Crew: who flies a run, and what a crew member sees of it through /api/me."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from auth.api import Auth
from control import crew
from control.api import create_app
from control.backend import ServicesBackend
from control.runs import Outcome, RunContext
from tests.test_auth import SETTINGS, _validator, token
from tests.test_control_api import FakeBackend
from tests.test_control_api import _settings as control_settings

REPO = Path(__file__).resolve().parents[1]
RELAY = REPO / "sim" / "scenarios" / "lesson_crosslink_relay.toml"
GRADE = {
    "objectives": [
        {"id": "a", "vehicle": "chief", "status": "met", "weight": 1.0, "required": False},
        {"id": "b", "vehicle": "chief", "status": "missed", "weight": 1.0, "required": True},
        {"id": "c", "vehicle": "deputy", "status": "met", "weight": 2.0, "required": False},
    ],
    "met": 2,
    "total": 3,
    "score": 75.0,
    "passed": False,
}


class GradedBackend(FakeBackend):
    """Flies like FakeBackend and leaves a flight record holding GRADE."""

    async def fly(self, ctx: RunContext) -> Outcome:
        """Fly, then write a flight record beside the run."""
        outcome = await super().fly(ctx)
        record = ctx.run_dir / "flight"
        record.mkdir()
        (record / "report.json").write_text(json.dumps({"flight": {}, "grade": GRADE}), "utf-8")
        return Outcome(outcome.status, outcome.exit_code, str(record))


def _as(user: str, *roles: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(roles, preferred_username=user)}"}


# Minted per request: a token minted at import expires before a long suite reaches it.
def _instructor() -> dict[str, str]:
    return _as("ines", "instructor", "observer", "author")


def _ada() -> dict[str, str]:
    return _as("ada", "trainee")


def _bob() -> dict[str, str]:
    return _as("bob", "trainee")


@pytest.fixture()
def secured(tmp_path: Path) -> Iterator[TestClient]:
    """Control with sign-in on and a backend that leaves a graded flight record."""
    app = create_app(
        control_settings(tmp_path),
        cast(ServicesBackend, GradedBackend()),
        Auth(SETTINGS, _validator()),
    )
    with TestClient(app) as client:
        yield client


def _fly(client: TestClient, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 - request fields
    body = {
        "scenario_id": "examples/lesson_crosslink_relay",
        "stem": "lesson_crosslink_relay",
        "text": RELAY.read_text(encoding="utf-8"),
        "duration": 5,
        **extra,
    }
    started = client.post("/api/runs", json=body, headers=_instructor())
    assert started.status_code == 201, started.text
    return started.json()


def _ended(client: TestClient, run_id: str) -> dict[str, Any]:
    for _ in range(100):
        record = client.get(f"/api/runs/{run_id}", headers=_instructor()).json()
        if record["status"] in ("succeeded", "failed", "stopped"):
            return record
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never ended")


# ---- the rules ---------------------------------------------------------------------------


def test_a_crew_entry_names_a_user_and_optionally_spacecraft() -> None:
    """``NAME`` flies every spacecraft; ``NAME:a,b`` flies a and b."""
    assert crew.parse_entry("ada") == ("ada", [])
    assert crew.parse_entry("ada:chief,deputy") == ("ada", ["chief", "deputy"])
    with pytest.raises(crew.CrewError, match="NAME"):
        crew.parse_entry("ada:chief:deputy")


def test_a_crew_naming_an_unknown_spacecraft_is_refused() -> None:
    """Every spacecraft a crew member is given must fly in the run."""
    with pytest.raises(crew.CrewError, match="no spacecraft ghost"):
        crew.check({"ada": ["ghost"]}, ["chief", "deputy"])


def test_without_sign_in_every_run_is_everyones() -> None:
    """With no user, a run is assigned with all its spacecraft."""
    record = {"vehicles": ["chief", "deputy"], "crew": {}}
    assert crew.assigned(record, None) == ["chief", "deputy"]
    assert crew.assigned(record, "ada") is None


def test_a_crew_view_lists_its_spacecrafts_ground_ports_without_truth() -> None:
    """Ports follow the run's slots; the truth port stays out of a crew member's view."""
    record = {"vehicles": ["chief", "deputy"], "slot_base": 3}
    seen = crew.view(record, ["deputy"])
    assert seen["ports"] == {"deputy": {"downlink": 5058, "uplink": 5059, "cfdp": 5304}}


def test_the_briefing_keeps_objectives_for_the_crews_spacecraft_only() -> None:
    """Chief's crew gets chief's objectives; deputy's crew gets none of them."""
    chief = crew.briefing(RELAY, ["chief"])["objectives"]
    assert [o["id"] for o in chief] == ["relay-flows", "outage-stops-relay", "relay-resumes"]
    assert set(chief[0]) == {"id", "description", "vehicle", "required", "weight"}
    assert crew.briefing(RELAY, ["deputy"])["objectives"] == []


def test_a_result_scores_only_the_crews_spacecraft() -> None:
    """Deputy's crew is scored on deputy alone; chief's crew fails on chief's required miss."""
    deputy = crew.result(GRADE, ["deputy"])
    assert (deputy["met"], deputy["total"], deputy["score"], deputy["passed"]) == (
        1,
        1,
        100.0,
        True,
    )
    chief = crew.result(GRADE, ["chief"])
    assert (chief["met"], chief["total"], chief["score"], chief["passed"]) == (1, 2, 50.0, False)


# ---- the routes --------------------------------------------------------------------------


def test_a_trainee_sees_only_runs_they_are_crew_on(secured: TestClient) -> None:
    """Ada sees her run with her spacecraft; Bob sees nothing and gets 404 for it."""
    run = _fly(secured, crew={"ada": ["deputy"]})
    mine = secured.get("/api/me/runs", headers=_ada()).json()["runs"]
    assert [r["id"] for r in mine] == [run["id"]]
    assert mine[0]["vehicles"] == ["deputy"]
    assert mine[0]["targets"] == {"deputy": "SAT_DEPUTY"}
    assert secured.get("/api/me/runs", headers=_bob()).json()["runs"] == []
    for path in ("", "/briefing", "/result", "/events"):
        answer = secured.get(f"/api/me/runs/{run['id']}{path}", headers=_bob())
        assert answer.status_code == 404, f"{path}: {answer.status_code}"


def test_a_trainee_view_carries_no_paths_logs_or_instructor_settings(secured: TestClient) -> None:
    """The record a trainee reads has no flight directory, options, links, crew or errors."""
    run = _fly(secured, crew={"ada": []})
    _ended(secured, run["id"])
    seen = secured.get(f"/api/me/runs/{run['id']}", headers=_ada()).json()
    hidden = {"flight_dir", "options", "links", "delays", "crew", "error", "firmware", "builds"}
    assert not hidden & set(seen), sorted(hidden & set(seen))
    assert seen["vehicles"] == ["chief", "deputy"]


def test_trainees_cannot_reach_the_observer_routes(secured: TestClient) -> None:
    """Runs, logs, timelines, frames and flights stay closed to the trainee role."""
    run = _fly(secured, crew={"ada": []})
    for path in ("/api/runs", f"/api/runs/{run['id']}", f"/api/runs/{run['id']}/timeline"):
        assert secured.get(path, headers=_ada()).status_code == 403, path
    assert secured.get("/api/flights", headers=_ada()).status_code == 403


def test_the_status_stream_carries_status_only(secured: TestClient) -> None:
    """A trainee's stream of an ended run replays status events, without log lines."""
    run = _fly(secured, crew={"ada": ["chief"]})
    _ended(secured, run["id"])
    text = secured.get(f"/api/me/runs/{run['id']}/events", headers=_ada()).text
    kinds = {line.split(": ", 1)[1] for line in text.splitlines() if line.startswith("event: ")}
    assert "status" in kinds and kinds <= {"status", "end"}, kinds
    assert "world up" not in text and "flight_dir" not in text


def test_the_result_waits_for_the_end_and_scores_the_crews_spacecraft(tmp_path: Path) -> None:
    """Before the end the result is 409; after it, Ada on deputy gets deputy's result."""
    app = create_app(
        control_settings(tmp_path),
        cast(ServicesBackend, GradedBackend(hold=True)),
        Auth(SETTINGS, _validator()),
    )
    with TestClient(app) as client:
        run = _fly(client, crew={"ada": ["deputy"]})
        assert client.get(f"/api/me/runs/{run['id']}/result", headers=_ada()).status_code == 409
        client.post(f"/api/runs/{run['id']}/stop", headers=_instructor())
        _ended(client, run["id"])
        result = client.get(f"/api/me/runs/{run['id']}/result", headers=_ada()).json()
    assert [r["id"] for r in result["objectives"]] == ["c"]
    assert result["passed"] is True


def test_an_instructor_sets_the_crew_after_launch(secured: TestClient) -> None:
    """A crew set after the run starts admits Bob; a trainee cannot set it."""
    run = _fly(secured)
    assert secured.get("/api/me/runs", headers=_bob()).json()["runs"] == []
    refused = secured.put(f"/api/runs/{run['id']}/crew", json={"crew": {}}, headers=_bob())
    assert refused.status_code == 403
    _ended(secured, run["id"])
    answer = secured.put(
        f"/api/runs/{run['id']}/crew", json={"crew": {"bob": ["chief"]}}, headers=_instructor()
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["crew"] == {"bob": ["chief"]}
    mine = secured.get("/api/me/runs", headers=_bob()).json()["runs"]
    assert [r["id"] for r in mine] == [run["id"]]
    bad = secured.put(
        f"/api/runs/{run['id']}/crew", json={"crew": {"bob": ["ghost"]}}, headers=_instructor()
    )
    assert bad.status_code == 400 and "ghost" in bad.json()["detail"]
