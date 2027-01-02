"""The console HTTP API: scenario library, edits, validation and the run lifecycle.

A fake fleet backend stands in for Docker; it writes frames and log lines like a real flight.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("tomlkit")

import httpx
from fastapi.testclient import TestClient

from console.api import create_app
from console.config import Settings
from console.firmware import FirmwarePlan, FirmwarePlanner
from console.schema import scenario_schema

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "console" / "web" / "src" / "schema" / "__fixtures__" / "scenario-schema.json"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakeControl:
    """Answers the console's forwarded requests as the control service would."""

    def __init__(self, *, down: bool = False) -> None:
        """Answer every request, or refuse every connection when ``down``."""
        self.down = down
        self.started: list[dict[str, Any]] = []
        self.seen: list[str] = []
        self.reserved: list[dict[str, Any]] = []
        self.finished: str | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Record the request and answer it."""
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        self.seen.append(f"{request.method} {request.url.path}")
        if request.method == "POST" and request.url.path == "/api/runs":
            body = json.loads(request.content)
            self.started.append(body)
            return httpx.Response(201, json={"id": "r1", "status": "queued", "stem": body["stem"]})
        if request.method == "POST" and request.url.path == "/api/reservations":
            self.reserved.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "h1", "base": 3})
        if request.url.path == "/api/runs/live":
            record = {"stem": "pair_ops", "slot_base": 3, "finished": self.finished}
            return httpx.Response(200, json=record)
        if request.url.path == "/api/runs/live/scenario":
            text = (REPO / "sim" / "scenarios" / "pair_ops.toml").read_text("utf-8")
            return httpx.Response(200, json={"text": text})
        if request.url.path == "/api/runs/gone":
            return httpx.Response(404, json={"detail": "no run gone"})
        if request.url.path == "/api/runs/r1/frames/001-cam1.png":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        return httpx.Response(
            200, json={"path": request.url.path, "query": request.url.query.decode()}
        )


class NoFirmware(FirmwarePlanner):
    """A planner with no firmware service: every spacecraft reads as current."""

    def __init__(self) -> None:
        """Need no service."""

    def plan(self, text: str, stem: str, scratch: Path) -> FirmwarePlan:
        """Return an empty plan."""
        return FirmwarePlan(vehicles=[], cfs_pin=None, core_fetched=True)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo=REPO,
        data_dir=tmp_path / "console",
        library_dir=tmp_path / "console" / "scenarios",
        examples_dir=REPO / "sim" / "scenarios",
        examples_writable=False,
        control_url="http://control.invalid:8400",
        firmware_url="http://firmware.invalid:8480",
        host="127.0.0.1",
        port=0,
        web_dist=tmp_path / "no-dist",
    )


@pytest.fixture()
def control() -> FakeControl:
    """A control service that accepts every run."""
    return FakeControl()


def _console(tmp_path: Path, control: FakeControl) -> TestClient:
    upstream = httpx.AsyncClient(
        transport=httpx.MockTransport(control.handle), base_url="http://control.invalid:8400"
    )
    return TestClient(create_app(_settings(tmp_path), upstream, NoFirmware()))


@pytest.fixture()
def client(tmp_path: Path, control: FakeControl) -> Iterator[TestClient]:
    """The console on a scratch data directory, with the shipped scenarios as examples."""
    with _console(tmp_path, control) as c:
        yield c


def test_the_version_is_the_version_files_text(tmp_path: Path, control: FakeControl) -> None:
    """The version follows the file while the console runs, and is unknown without one."""
    settings = replace(_settings(tmp_path), repo=tmp_path)
    upstream = httpx.AsyncClient(
        transport=httpx.MockTransport(control.handle), base_url="http://control.invalid:8400"
    )
    with TestClient(create_app(settings, upstream, NoFirmware())) as client:
        assert client.get("/api/version").json() == {"version": "unknown"}
        for text in ("1.2.3", "1.2.3+fork"):
            (tmp_path / "VERSION").write_text(f"{text}\n", encoding="utf-8")
            answer = client.get("/api/version")
            assert answer.json() == {"version": text}, answer.text


def test_the_repository_states_a_version(client: TestClient) -> None:
    """The checked-in VERSION file reaches the API."""
    assert client.get("/api/version").json()["version"] not in ("", "unknown")


def test_the_examples_are_listed_read_only(client: TestClient) -> None:
    """Shipped scenarios appear under 'examples' and refuse writes."""
    listed = client.get("/api/scenarios").json()
    examples = [s for s in listed["scenarios"] if s["library"] == "examples"]
    assert any(s["stem"] == "pair_cam" for s in examples), examples
    found = client.get("/api/scenarios/examples/pair_cam").json()
    put = client.put(
        "/api/scenarios/examples/pair_cam", json={"text": found["text"], "etag": found["etag"]}
    )
    assert put.status_code == 403, put.text


def test_a_copy_saves_with_its_etag_and_refuses_a_stale_one(client: TestClient) -> None:
    """Saving needs the tag the text was read with; a second writer gets 409."""
    made = client.post("/api/scenarios", json={"stem": "mine1", "source": "examples/pair_cam"})
    assert made.status_code == 201, made.text
    first = client.get("/api/scenarios/mine/mine1").json()
    edited = first["text"].replace("duration = 240.0", "duration = 30.0")
    saved = client.put("/api/scenarios/mine/mine1", json={"text": edited, "etag": first["etag"]})
    assert saved.status_code == 200, saved.text
    stale = client.put("/api/scenarios/mine/mine1", json={"text": edited, "etag": first["etag"]})
    assert stale.status_code == 409, stale.text


@pytest.mark.parametrize("stem", ["../escape", "", "a" * 65, ".hidden"])
def test_an_unsafe_scenario_name_is_refused(client: TestClient, stem: str) -> None:
    """Names that could leave the library or hide a file are rejected."""
    made = client.post("/api/scenarios", json={"stem": stem, "blank": True})
    assert made.status_code in (400, 404, 422), made.text


def test_an_edit_coerces_numbers_and_reports_orrery_rules(client: TestClient) -> None:
    """Integer input for a float field lands as a float; a second magnetometer is flagged."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    ops = [
        {"op": "set", "path": ["spacecraft", 0, "hub", "mass"], "value": 450},
        {
            "op": "append",
            "path": ["spacecraft", 1, "sensors"],
            "value": {"type": "magnetometer", "name": "mag2"},
        },
    ]
    out = client.post("/api/edit", json={"text": text, "stem": "pair_cam", "ops": ops}).json()
    assert "mass = 450.0" in out["text"], out["text"]
    messages = [d["message"] for d in out["report"]["diagnostics"]]
    assert any("magnetometer" in m for m in messages), messages


def test_validation_locates_a_misspelt_field(client: TestClient) -> None:
    """An unknown key is reported at its line with a suggestion."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    broken = text.replace("duration = 240.0", "duraton = 240.0")
    report = client.post("/api/validate", json={"text": broken, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "did you mean 'duration'" in errors[0]["message"], errors
    assert broken.splitlines()[errors[0]["line"] - 1].startswith("duraton"), errors[0]


def test_sections_declared_external_pass_the_schema_check(client: TestClient) -> None:
    """``docking`` validates with ``[[telemetry]]`` and ``[[commands]]`` in external_sections."""
    text = client.get("/api/scenarios/examples/docking").json()["text"]
    report = client.post("/api/validate", json={"text": text, "stem": "docking"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert not errors, f"expected no errors for docking, saw {errors}"
    bad = text.replace("[[telemetry.chaser]]", "[[telemetry.ghost]]", 1)
    report = client.post("/api/validate", json={"text": bad, "stem": "docking"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "ghost" in errors[0]["message"], (
        f"expected a ghost-vehicle error, saw {errors}"
    )


def test_events_validate_and_a_misnamed_target_is_located(client: TestClient) -> None:
    """``[[events]]`` passes bskforge's check; an event naming a missing wheel is an error there."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    good = text + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "note"\ntext = "go"\n'
    report = client.post("/api/validate", json={"text": good, "stem": "pair_cam"}).json()
    assert not [d for d in report["diagnostics"] if d["severity"] == "error"], report
    bad = (
        text + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "fault"\n'
        'vehicle = "chief"\ncomponent = "rw9"\nfault = "fail"\n'
    )
    report = client.post("/api/validate", json={"text": bad, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "rw9" in errors[0]["message"] and "rw1" in errors[0]["message"], errors
    assert errors[0]["path"][:2] == ["events", 0], errors[0]
    assert bad.splitlines()[errors[0]["line"] - 1] == "[[events]]", errors[0]
    unknown = text + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "warp"\n'
    report = client.post("/api/validate", json={"text": unknown, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and errors[0]["path"][:2] == ["events", 0], errors


def test_an_uplink_event_naming_a_missing_field_is_an_error_at_its_event(
    client: TestClient,
) -> None:
    """The problems panel shows an uplink whose payload field the mission EDS lacks."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    bad = (
        text + '\n[[events]]\nat = 5.0\n\n[events.action]\nkind = "uplink"\nvehicle = "chief"\n'
        'packet = "FCS_SET_CONTROL_MODE"\n\n[events.action.args]\nOwner = 1\n'
    )
    report = client.post("/api/validate", json={"text": bad, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "no payload field 'Owner'" in errors[0]["message"], errors
    assert errors[0]["path"][:2] == ["events", 0], errors[0]


def test_objectives_validate_and_a_bad_reference_is_located(client: TestClient) -> None:
    """``[[objectives]]`` passes the editor's check; one naming a missing event is an error."""
    text = client.get("/api/scenarios/examples/pair_cam").json()["text"]
    objective = (
        '\n[[objectives]]\nid = "calm"\ndescription = "Stay calm"\nvehicle = "chief"\n'
        'kind = "limit"\nquantity = "rate_dps"\nat_most = 1.0\n'
    )
    report = client.post("/api/validate", json={"text": text + objective, "stem": "pair_cam"})
    assert not [d for d in report.json()["diagnostics"] if d["severity"] == "error"], report.json()
    bad = objective.replace("at_most = 1.0\n", 'at_most = 1.0\nafter_event = "kick"\n')
    report = client.post("/api/validate", json={"text": text + bad, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and "kick" in errors[0]["message"], errors
    assert errors[0]["path"][:2] == ["objectives", 0], errors[0]
    wrong = objective.replace('kind = "limit"', 'kind = "vibes"')
    report = client.post("/api/validate", json={"text": text + wrong, "stem": "pair_cam"}).json()
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert errors and errors[0]["path"][:2] == ["objectives", 0], errors


def test_a_launch_sends_control_the_saved_text_and_the_firmware_plan(
    client: TestClient, control: FakeControl
) -> None:
    """The console validates the saved scenario, then hands control its text and options."""
    started = client.post(
        "/api/runs", json={"scenario_id": "examples/pair_cam", "duration": 5, "pace": None}
    )
    assert started.status_code == 201, started.text
    assert started.json()["id"] == "r1"
    [sent] = control.started
    assert sent["text"] == (REPO / "sim" / "scenarios" / "pair_cam.toml").read_text("utf-8")
    assert (sent["stem"], sent["duration"], sent["pace"]) == ("pair_cam", 5, None)
    assert sent["firmware"]["vehicles"] == []


def test_a_reservation_sends_control_the_scenarios_spacecraft(
    client: TestClient, control: FakeControl
) -> None:
    """The console reads the spacecraft from the text; the launch carries the reservation."""
    text = (REPO / "sim" / "scenarios" / "pair_ops.toml").read_text("utf-8")
    held = client.post("/api/reservations", json={"text": text, "stem": "pair_ops"})
    assert held.status_code == 201 and held.json()["id"] == "h1", held.text
    assert control.reserved == [{"stem": "pair_ops", "vehicles": ["chief", "deputy"]}]
    assert client.post("/api/reservations", json={"text": "x = 1"}).status_code == 422
    assert client.delete("/api/reservations/h1").status_code == 200
    assert client.get("/api/ports").json()["path"] == "/api/ports"
    client.post(
        "/api/runs",
        json={"scenario_id": "examples/pair_cam", "duration": 5, "reservation": "h1", "plan": "p2"},
    )
    assert control.started[-1]["reservation"] == "h1"
    assert control.started[-1]["plan"] == "p2"


def test_the_cosmos_setup_downloads_as_a_zip(client: TestClient) -> None:
    """The plugin zip comes from the editor's text, named for the scenario."""
    text = (REPO / "sim" / "scenarios" / "pair_ops.toml").read_text("utf-8")
    got = client.post("/api/cosmos/plugin", json={"text": text, "stem": "pair_ops"})
    assert got.status_code == 200, got.text
    assert got.headers["content-disposition"] == 'attachment; filename="pair_ops-cosmos.zip"'
    names = zipfile.ZipFile(io.BytesIO(got.content)).namelist()
    assert "README.txt" in names and "cfdp-plugin.txt" in names, names
    bad = client.post("/api/cosmos/plugin", json={"text": "[simulation", "stem": "x"})
    assert bad.status_code == 422, bad.text


def test_an_active_runs_cosmos_setup_downloads_on_its_own_slots(
    client: TestClient, control: FakeControl
) -> None:
    """The zip follows the flown scenario and the run's slots, until the run ends."""
    got = client.get("/api/runs/live/cosmos-plugin", params={"truth": "false"})
    assert got.status_code == 200, got.text
    assert got.headers["content-disposition"] == 'attachment; filename="pair_ops-cosmos.zip"'
    readme = zipfile.ZipFile(io.BytesIO(got.content)).read("README.txt").decode()
    assert "5057 (commands), 5056 (telemetry)" in readme, readme
    assert "TRUTH_CHIEF" not in readme
    assert client.get("/api/runs/gone/cosmos-plugin").status_code == 404
    control.finished = "2026-01-01T00:00:00Z"
    ended = client.get("/api/runs/live/cosmos-plugin")
    assert ended.status_code == 409, ended.text


def test_a_scenario_with_errors_does_not_fly(client: TestClient, control: FakeControl) -> None:
    """Launching an invalid scenario answers 422 with the report and sends control nothing."""
    client.post("/api/scenarios", json={"stem": "bad", "text": "[simulation]\nduraton = 1\n"})
    refused = client.post("/api/runs", json={"scenario_id": "mine/bad"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["report"]["diagnostics"], refused.json()
    assert control.started == []


def test_scenario_text_opens_for_planning_unsaved_but_not_with_errors(
    client: TestClient, control: FakeControl
) -> None:
    """The text as edited reaches control; text with errors answers 422 and does not."""
    text = client.get("/api/scenarios/examples/approach").json()["text"] + "\n# edited\n"
    opened = client.post("/api/drafts", json={"scenario_id": "examples/approach", "text": text})
    assert opened.status_code == 200, opened.text
    bad = {"scenario_id": "mine/bad", "text": "[simulation]\nduraton = 1\n"}
    refused = client.post("/api/drafts", json=bad)
    assert refused.status_code == 422 and refused.json()["report"]["diagnostics"], refused.text
    assert control.seen == ["POST /api/drafts"], control.seen


def test_a_stale_etag_does_not_fly(client: TestClient, control: FakeControl) -> None:
    """A launch naming an older version of the file is refused before control hears of it."""
    refused = client.post("/api/runs", json={"scenario_id": "examples/pair_cam", "etag": "0"})
    assert refused.status_code == 409, refused.text
    assert control.started == []


@pytest.mark.parametrize("pace", [0, -1, 5000])
def test_an_impossible_pace_is_refused(
    client: TestClient, control: FakeControl, pace: float
) -> None:
    """A pace that is not a positive rate up to 1000 is rejected before control hears of it."""
    refused = client.post("/api/runs", json={"scenario_id": "examples/pair_cam", "pace": pace})
    assert refused.status_code == 422, refused.text
    assert control.started == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/runs"),
        ("GET", "/api/runs/r1"),
        ("GET", "/api/runs/r1/draft"),
        ("GET", "/api/drafts/draft-0123456789abcdef"),
        ("POST", "/api/runs/r1/stop"),
        ("GET", "/api/flights"),
        ("GET", "/api/flights/pair_cam-20261216T000000Z/log"),
        ("POST", "/api/runs/r1/predictions"),
        ("DELETE", "/api/runs/r1/predictions/p1"),
        ("GET", "/api/predictions/r1.p1/track/path"),
        ("GET", "/api/system"),
        ("POST", "/api/system/reset"),
    ],
)
def test_runs_flights_predictions_and_system_are_control_s(
    client: TestClient, control: FakeControl, method: str, path: str
) -> None:
    """The console forwards run, flight, prediction and system requests to control unchanged."""
    answer = client.request(method, path, params={"since": "3"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": path, "query": "since=3"}
    assert control.seen == [f"{method} {path}"]


def test_a_frame_passes_through_as_an_image(client: TestClient) -> None:
    """Frames forwarded from control keep their bytes and content type."""
    frame = client.get("/api/runs/r1/frames/001-cam1.png")
    assert frame.content == PNG and frame.headers["content-type"] == "image/png"


def test_an_uploaded_record_reaches_control_whole(tmp_path: Path) -> None:
    """The console streams a flight record's zip to control byte for byte."""
    sent = bytes(range(256)) * 4096
    got: list[bytes] = []

    async def control(request: httpx.Request) -> httpx.Response:
        got.append(await request.aread())
        return httpx.Response(201, json={"name": "drill-20261217T000000Z"})

    upstream = httpx.AsyncClient(
        transport=httpx.MockTransport(control), base_url="http://control.invalid:8400"
    )
    with TestClient(create_app(_settings(tmp_path), upstream, NoFirmware())) as client:
        answer = client.post("/api/flights", content=sent)
    assert answer.status_code == 201, answer.text
    assert got == [sent]


def test_control_down_is_a_502_that_names_it(tmp_path: Path) -> None:
    """When control does not answer, the console says so instead of failing blankly."""
    with _console(tmp_path, FakeControl(down=True)) as client:
        answer = client.get("/api/runs")
        assert answer.status_code == 502, answer.text
        assert "control does not answer" in answer.json()["detail"]


def test_the_frontend_schema_fixture_matches_bskforge() -> None:
    """The web tests' schema copy equals the live schema; regenerate it when bskforge changes."""
    live = json.loads(json.dumps(scenario_schema()))
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == live, (
        "console/web/src/schema/__fixtures__/scenario-schema.json is stale: regenerate with "
        "uv run --group console python -c 'import json; from console.schema import "
        "scenario_schema; print(json.dumps(scenario_schema(), indent=2))' > <that file>"
    )
