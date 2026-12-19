"""Uploaded spacecraft models: checked, kept by hash, pinned per run, relayed by control."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient

from control.api import create_app
from control.backend import ServicesBackend
from control.plan import model_keys
from services import models, render
from services.agent import HttpError, Process, Request

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "docker" / "render-assets"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
OBJ = b"mtllib sat.mtl\nusemtl hull\nv 0 0 0\nv 2 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 3 4\n"
MTL = b"newmtl hull\nKd 1 1 1\nmap_Kd sat_kd.png\n"


def _set(**changes: bytes) -> dict[str, bytes]:
    files = {"sat.obj": OBJ, "sat.mtl": MTL, "sat_kd.png": PNG}
    files.update(changes)
    return files


def _examples(tmp_path: Path) -> Path:
    """An assets directory holding orrery's chief example and its MANIFEST line."""
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in ("chief.obj", "chief.mtl", "chief_kd.png"):
        (assets / name).write_bytes((EXAMPLES / name).read_bytes())
    digest = hashlib.sha256((assets / "chief.obj").read_bytes()).hexdigest()
    (assets / "MANIFEST").write_text(f"# assets\nchief\tchief.obj\t{digest}\tMIT\torrery\t-\n")
    (assets / "2k_moon.jpg").write_bytes(b"\xff\xd8\xff")
    return assets


def test_a_flat_set_passes_with_its_size_and_triangles() -> None:
    """One OBJ, its MTL and texture pass; the summary gives size in metres and triangles."""
    check = models.check_set(_set())
    assert check.problems == [] and check.warnings == []
    assert check.summary["size_m"] == [2.0, 1.0, 1.0]
    assert check.summary["triangles"] == 3, check.summary
    assert check.summary["textures"] == ["sat_kd.png"]


def test_orrery_chief_example_passes() -> None:
    """The model the render image ships for chief is a valid set, about 2 m across."""
    files = {p.name: p.read_bytes() for p in EXAMPLES.glob("chief*")}
    check = models.check_set(files)
    assert check.problems == [], check.problems
    assert 1.5 < max(check.summary["size_m"]) < 2.5, check.summary


def test_a_texture_named_by_path_is_refused_with_the_flat_name() -> None:
    """A Blender-style ``textures/sat_kd.png`` reference is refused, naming the fix."""
    check = models.check_set(_set(**{"sat.mtl": MTL.replace(b"sat_kd", b"textures/sat_kd")}))
    assert any("is a path" in p and "write it as sat_kd.png" in p for p in check.problems), check


def test_a_missing_material_library_is_refused() -> None:
    """An OBJ whose ``mtllib`` names no uploaded file is refused."""
    files = _set()
    del files["sat.mtl"], files["sat_kd.png"]
    check = models.check_set(files)
    assert any("mtllib names sat.mtl" in p for p in check.problems), check.problems


def test_a_millimetre_export_warns_of_its_width() -> None:
    """A model 2000 m across passes with a warning that names the unit mistake."""
    check = models.check_set(_set(**{"sat.obj": OBJ.replace(b"v 2 0 0", b"v 2000 0 0")}))
    assert check.problems == []
    assert any("2000 m across" in w and "millimetres" in w for w in check.warnings), check


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (_set(**{"sat_kd.png": b"GIF89a"}), "is not a PNG image"),
        (_set(**{"two.obj": OBJ}), "the set has 2"),
        (_set(**{"bad name.txt": b""}), "name files with"),
        (_set(**{"sat.obj": OBJ + b"f 1 2 9\n"}), "names vertex 9 of 4"),
        (_set(**{"sat.obj": b"mtllib sat.mtl\nv 0 0 0\n"}), "has no faces"),
    ],
)
def test_a_set_scryer_cannot_draw_is_refused(files: dict[str, bytes], expected: str) -> None:
    """Wrong image bytes, two OBJs, odd names, bad faces and no faces are refusals."""
    problems = models.check_set(files).problems
    assert any(expected in p for p in problems), (expected, problems)


def test_an_unused_file_warns() -> None:
    """A file nothing in the set names is kept with a warning that it is not drawn."""
    check = models.check_set(_set(**{"spare.png": PNG}))
    assert check.problems == []
    assert any("spare.png is named by no file" in w for w in check.warnings), check.warnings


def test_the_store_lists_uploads_examples_and_scryers_own(tmp_path: Path) -> None:
    """An upload is listed first, then the image's examples, then scryer's built-in keys."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    store.put("my_sat", _set())
    listed = [(m["name"], m["library"]) for m in store.entries()]
    assert listed[:2] == [("my_sat", "mine"), ("chief", "examples")], listed
    assert ("bsksat", "builtin") in listed
    assert store.file("my_sat", "sat_kd.png").read_bytes() == PNG
    assert store.file("chief", "chief.mtl").is_file()


def test_replacing_an_upload_removes_the_old_set(tmp_path: Path) -> None:
    """A new set under a used name takes its place; the old set's files go."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    first = store.put("my_sat", _set())["sha256"]
    second = store.put("my_sat", _set(**{"sat.obj": OBJ + b"f 2 3 4\n"}))["sha256"]
    assert first != second
    assert sorted(p.name for p in (tmp_path / "models" / "sets").iterdir()) == [second]
    store.delete("my_sat")
    assert list((tmp_path / "models" / "sets").iterdir()) == []


@pytest.mark.parametrize(
    ("name", "status"), [("chief", 409), ("bsksat", 409), ("My Sat", 400), ("9sat", 400)]
)
def test_a_name_that_is_built_in_or_malformed_is_refused(
    tmp_path: Path, name: str, status: int
) -> None:
    """Examples and scryer's keys keep their names; names follow the model_key rule."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    with pytest.raises(HttpError) as refused:
        store.put(name, _set())
    assert refused.value.status == status, refused.value.message


def test_an_invalid_set_is_refused_with_every_problem(tmp_path: Path) -> None:
    """The store refuses a set its check refuses, with each problem in the message."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    files = _set(**{"sat_kd.png": b"GIF89a", "two.obj": OBJ})
    with pytest.raises(HttpError) as refused:
        store.put("my_sat", files)
    assert refused.value.status == 422
    assert "not a PNG" in refused.value.message and "the set has 2" in refused.value.message
    assert store.entries()[0]["name"] == "chief"


def test_resolving_a_name_the_store_lacks_is_refused(tmp_path: Path) -> None:
    """A run naming a model nobody uploaded is refused before scryer starts."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    with pytest.raises(HttpError) as refused:
        store.resolve(["chief", "ghost"])
    assert refused.value.status == 422 and "ghost" in refused.value.message


class Sleeper(Process):
    """A Process that sleeps whatever it was asked to run, keeping the argv it was given."""

    def __init__(self, name: str, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
        """Keep the asked-for argv; run a sleeper."""
        super().__init__(name, [sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        self.asked = argv


def _service(tmp_path: Path) -> render.RenderService:
    settings = render.Settings(
        scryer=tmp_path / "scryer",
        assets=_examples(tmp_path),
        scene_port=5556,
        scenes=2,
        device="test",
        work=tmp_path / "work",
        host="127.0.0.1",
        port=0,
    )
    return render.RenderService(settings)


def _assets_of(renderer: render.Renderer) -> Path:
    process = cast(Sleeper, renderer.process)
    return Path(process.asked[process.asked.index("--assets") + 1])


def test_a_run_naming_an_upload_gets_its_own_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's assets hold the upload, hashed in MANIFEST, beside the base assets."""
    monkeypatch.setattr(render, "Process", Sleeper)
    free = iter([False])
    monkeypatch.setattr(render, "listening", lambda port: next(free, True))
    service = _service(tmp_path)
    service.models.put("my_sat", _set())
    try:
        state = service.start("r1", ["my_sat", "chief"])
        assets = _assets_of(service.get("r1"))
        assert assets == tmp_path / "work" / "runs" / "r1" / "assets"
        line = (assets / "MANIFEST").read_text().splitlines()[-1].split("\t")
        assert line[:2] == ["my_sat", "models/my_sat/sat.obj"]
        assert line[2] == hashlib.sha256(OBJ).hexdigest()
        assert (assets / "models" / "my_sat" / "sat_kd.png").read_bytes() == PNG
        assert (assets / "chief.obj").is_file() and (assets / "2k_moon.jpg").is_file()
        pinned = state["record"]["models"]
        assert pinned["my_sat"]["library"] == "mine" and pinned["chief"]["library"] == "examples"
    finally:
        service.reset()


def test_a_run_naming_only_examples_reads_the_image_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no upload named, scryer reads the image's assets directory itself."""
    monkeypatch.setattr(render, "Process", Sleeper)
    free = iter([False])
    monkeypatch.setattr(render, "listening", lambda port: next(free, True))
    service = _service(tmp_path)
    try:
        service.start("r1", ["chief"])
        assert _assets_of(service.get("r1")) == tmp_path / "assets"
    finally:
        service.reset()


def test_a_run_naming_a_missing_model_is_refused_over_http(tmp_path: Path) -> None:
    """``PUT /runs/<id>`` answers 422 naming the model, and starts nothing."""
    service = _service(tmp_path)
    server = render.build_server(service)
    body = json.dumps({"models": ["ghost"]}).encode()
    reply = server.dispatch(Request("PUT", "/runs/r1", {}, {}, body, {}))
    assert reply.status == 422 and "ghost" in reply.json["error"]
    assert service.runs == {}


def test_scenario_model_keys_are_listed_once_each() -> None:
    """The run plan names each spacecraft's model key once, skipping blanks."""
    doc = {
        "spacecraft": [
            {"viz": {"model_key": "chief"}},
            {"viz": {"model_key": "chief"}},
            {"viz": {"model_key": ""}},
            {"name": "bare"},
            {"viz": {"model_key": "my_sat"}},
        ]
    }
    assert model_keys(doc) == ["chief", "my_sat"]


def test_part_models_are_listed_with_their_spacecraft_model() -> None:
    """A hinge's, a stage's and a panel's ``viz.model`` reach the run plan, once each."""
    doc = {
        "spacecraft": [
            {
                "viz": {"model_key": "bus"},
                "hinge": [{"name": "array", "viz": {"model": "panel"}}],
                "bodies": [
                    {"name": "gimbal", "axes": [{"viz": {"model": "cube"}}, {}]},
                    {"name": "arm", "panels": [{"viz": {"model": "panel"}}]},
                    {"name": "antenna", "viz": {"model": "dish"}},
                ],
            }
        ]
    }
    assert model_keys(doc) == ["bus", "panel", "cube", "dish"]


def test_scryer_primitives_resolve_as_its_own_models(tmp_path: Path) -> None:
    """CUBE, CYLINDER and SPHERE need no upload: scryer draws them itself."""
    store = models.ModelStore(tmp_path / "models", _examples(tmp_path))
    resolved = store.resolve(["CUBE", "cylinder", "Sphere"])
    assert [(r.name, r.library) for r in resolved] == [
        ("cube", "builtin"),
        ("cylinder", "builtin"),
        ("sphere", "builtin"),
    ]


def test_control_relays_uploads_and_previews_to_the_render_service(tmp_path: Path) -> None:
    """An upload through control lands in the store; a file and a refusal come back as sent."""
    from tests.test_control_api import FakeBackend, _settings

    server = render.build_server(_service(tmp_path))

    def handle(request: httpx.Request) -> httpx.Response:
        reply = server.dispatch(
            Request(request.method, request.url.path, {}, {}, request.read(), {})
        )
        if reply.file is not None:
            content = reply.file.read_bytes()
        else:
            content = json.dumps(reply.json).encode()
        return httpx.Response(
            reply.status, content=content, headers={"content-type": reply.content_type}
        )

    app = create_app(_settings(tmp_path), cast(ServicesBackend, FakeBackend()))
    app.state.models_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://render.invalid"
    )
    files = {name: base64.b64encode(data).decode() for name, data in _set().items()}
    with TestClient(app) as client:
        stored = client.put("/api/models/my_sat", json={"files": files})
        assert stored.status_code == 200, stored.text
        names = [m["name"] for m in client.get("/api/models").json()["models"]]
        assert names[:2] == ["my_sat", "chief"], names
        texture = client.get("/api/models/my_sat/files/sat_kd.png")
        assert texture.content == PNG and texture.headers["content-type"] == "image/png"
        refused = client.put("/api/models/chief", json={"files": files})
        assert refused.status_code == 409 and "built-in" in refused.json()["detail"]
        assert client.delete("/api/models/my_sat").status_code == 200
