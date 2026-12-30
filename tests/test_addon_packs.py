"""A pack of Basilisk modules alone installs, joins a run as an add-on and sees the scene."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from control.backend import _Flight
from control.packs import PackServices, PackStore
from control.plan import PlanError, plan_scenario
from packs.manifest import PackError, load_pack
from services.pack_files import importable
from sim.addons import AddonError, sections
from sim.scene_modules import ENV, SceneModuleError, connect, declared, without
from tests.test_pack_install import _basilisk, _sha, _wheel, _zip_dir
from tests.test_packs import PYTHON, _pack

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
REF = "sensors@0.1.0"
LIDAR = "sensors.lidar.Lidar"


def _modules_pack(tmp_path: Path, extra: str = "", world: str = "") -> Path:
    root = tmp_path / "sensors"
    (root / "world").mkdir(parents=True)
    wheel = _wheel({"sensors/__init__.py": b""})
    (root / "world" / "sensors-0.1.0-py3-none-any.whl").write_bytes(wheel)
    (root / "pack.toml").write_text(
        f"""\
name = "sensors"
version = "0.1.0"
{extra}
[world]
basilisk = "{_basilisk()}"
python = "{PYTHON}"
wheels = [{{ file = "world/sensors-0.1.0-py3-none-any.whl", sha256 = "{_sha(wheel)}" }}]
scene = ["{LIDAR}"]
{world}"""
    )
    return root


def test_a_pack_of_modules_alone_is_admitted(tmp_path: Path) -> None:
    """It has no flight image, mapping or link contract."""
    pack = load_pack(_modules_pack(tmp_path))
    assert pack.manifest.flight is None and pack.mapping is None and pack.flight_image() is None


def test_an_empty_pack_and_flight_parts_without_flight_are_refused(tmp_path: Path) -> None:
    """A pack holds something, and [ground] and a COSMOS target need a flight image."""
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "pack.toml").write_text('name = "empty"\nversion = "1.0.0"\n')
    with pytest.raises(PackError, match="or both"):
        load_pack(empty)
    with pytest.raises(PackError, match="ground"):
        load_pack(_modules_pack(tmp_path / "a", world="[ground]\ntlm_port = 2234\n"))
    cosmos = _modules_pack(tmp_path / "b")
    (cosmos / "ground" / "cosmos" / "SAT").mkdir(parents=True)
    (cosmos / "ground" / "cosmos" / "SAT" / "target.txt").write_text("")
    with pytest.raises(PackError, match="flight"):
        load_pack(cosmos)


def test_a_flight_image_states_its_link_contract(tmp_path: Path) -> None:
    """Only a pack without flight software may leave the contract out."""
    root = _pack(tmp_path)
    text = (root / "pack.toml").read_text()
    (root / "pack.toml").write_text(text.replace("contract = 1\n", ""))
    with pytest.raises(PackError, match="link contract"):
        load_pack(root)


def test_installing_modules_alone_reaches_only_the_world(tmp_path: Path) -> None:
    """The firmware store is neither given an image nor asked for one."""
    seen: list[str] = []
    held: dict[str, Any] = {"packs": []}

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.host}")
        return httpx.Response(200, json=held)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    services = PackServices(client, "http://firmware", "http://world", "http://render")
    store = PackStore(tmp_path / "packs")
    record = asyncio.run(store.install(_zip_dir(_modules_pack(tmp_path)), services, "admin"))
    assert record.flight_stamp is None and record.scene == [LIDAR]
    held["packs"] = [
        {"ref": REF, "wheels": {Path(f).name: sha for f, sha in record.wheels.items()}}
    ]
    assert asyncio.run(store.ensure(REF, services)) == store.get(REF)
    assert set(seen) == {"PUT world", "GET world"}


def test_the_addons_section_lists_references_once() -> None:
    """Only name@version, and one version of a pack."""
    assert sections({}) == []
    assert sections({"addons": {"packs": [REF, REF]}}) == [REF]
    for bad in ({"packs": ["sensors"]}, {"packs": REF}, {"pack": [REF]}):
        with pytest.raises(AddonError):
            sections({"addons": bad})
    with pytest.raises(AddonError, match="two versions"):
        sections({"addons": {"packs": [REF, "sensors@0.2.0"]}})


def test_an_addon_leaves_the_flight_software_alone(tmp_path: Path) -> None:
    """The plan carries the add-on; each spacecraft builds orrery's firmware as before."""
    text = (SCENARIOS / "pair_ops.toml").read_text(encoding="utf-8")
    path = tmp_path / "pair_addon.toml"
    path.write_text(text + f'\n[addons]\npacks = ["{REF}"]\n', encoding="utf-8")
    plan = plan_scenario(path)
    assert plan.addons == [REF]
    assert all(v.pack is None and "fcs" in v.apps for v in plan.vehicles)
    path.write_text(text + '\n[addons]\npacks = ["sensors"]\n', encoding="utf-8")
    with pytest.raises(PlanError, match="name@version"):
        plan_scenario(path)


def test_the_console_flags_a_bad_addon(tmp_path: Path) -> None:
    """The error is at the [addons] section."""
    from console.validation import validate_text

    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    good = validate_text(text + f'\n[addons]\npacks = ["{REF}"]\n', stem="chief", scratch=tmp_path)
    assert good.ok, [d.message for d in good.diagnostics if d.severity == "error"]
    bad = validate_text(text + '\n[addons]\npacks = ["x"]\n', stem="chief", scratch=tmp_path)
    assert [d.path for d in bad.diagnostics if d.severity == "error"] == [["addons"]]


def test_an_addon_effector_goes_to_the_spacecraft_that_places_it() -> None:
    """The other spacecraft is not told of it."""
    record: Any = SimpleNamespace(
        ref=REF, wheels={"w": ""}, effectors=[["dynamic", "sensors.Plate"]], scene=[LIDAR]
    )
    plan: Any = SimpleNamespace(
        vehicles=[SimpleNamespace(name=n, pack=None) for n in ("chief", "deputy")],
        modules={"chief": ["sensors.Plate"], "deputy": []},
    )
    flight = _Flight(addons=[record])
    assert flight.effectors(plan) == {"chief": [["dynamic", "sensors.Plate"]]}
    assert flight.scene() == {LIDAR}


def test_the_names_a_site_imports(tmp_path: Path) -> None:
    """Packages and modules count; a wheel's metadata does not."""
    for folder in ("sensors", "sensors-0.1.0.dist-info", "sensors.libs"):
        (tmp_path / folder).mkdir()
    (tmp_path / "helper.py").write_text("")
    (tmp_path / "fast.cpython-314-x86_64-linux-gnu.so").write_bytes(b"")
    assert importable(tmp_path) == ["fast", "helper", "sensors"]


class _Lidar:
    """Has what the world gives a scene module."""

    def __init__(self) -> None:
        self.endpoint = self.carrier = ""
        self.vehicles: list[tuple[str, str]] = []

    def addVehicle(self, name: str, message: str) -> None:
        self.vehicles.append((name, message))


def _world(module: object, *, camera: bool = True) -> tuple[Any, Any]:
    entry = SimpleNamespace(name="lidar", module=LIDAR)
    crafts = [
        SimpleNamespace(name="chief", modules=[]),
        SimpleNamespace(name="deputy", modules=[entry]),
    ]
    ctx = SimpleNamespace(
        viz=SimpleNamespace(reqComAddress="render", reqPortNumber="5601"),
        modules_by_tag={"deputy_lidar": module},
        bundles={
            name: SimpleNamespace(sc=SimpleNamespace(scStateOutMsg=f"{name} state"), viz_parts=p)
            for name, p in (("chief", [("arm", "arm state", None)]), ("deputy", []))
        },
        mujoco_scenes={},
    )
    return ctx, SimpleNamespace(spacecraft=crafts, camera=[1] if camera else [])


def test_a_scene_module_is_told_its_renderer_carrier_and_every_vehicle() -> None:
    """A drawn part counts, since the renderer places it by a state of its own."""
    module = _Lidar()
    ctx, config = _world(module)
    lines = connect(ctx, config, {LIDAR})
    assert (module.endpoint, module.carrier) == ("tcp://render:5601", "deputy")
    assert [name for name, _ in module.vehicles] == ["chief", "arm", "deputy"]
    assert len(lines) == 1 and "chief, arm, deputy" in lines[0]
    assert connect(ctx, config, set()) == []


def test_a_scene_module_without_a_scene_or_its_members_is_refused() -> None:
    """The reason names the missing camera or member."""
    with pytest.raises(SceneModuleError, match="camera"):
        connect(*_world(_Lidar(), camera=False), {LIDAR})
    with pytest.raises(SceneModuleError, match="endpoint"):
        connect(*_world(object()), {LIDAR})


def test_the_scene_classes_come_from_the_environment() -> None:
    """Control's JSON list; anything else is refused."""
    assert declared({ENV: json.dumps([LIDAR])}) == {LIDAR}
    assert declared({}) == set()
    with pytest.raises(SceneModuleError):
        declared({ENV: '{"a": 1}'})


def test_a_prediction_flies_without_the_scene_module_and_its_readers() -> None:
    """What reads the lidar goes, and what reads that; the rest stays."""

    def entry(name: str, module: str = "x.Y", **inputs: str) -> dict[str, Any]:
        return {"name": name, "module": module, "inputs": inputs}

    doc: dict[str, Any] = {
        "modules": [entry("judge", trackInMsg="chief_tracker.outMsg"), entry("other")],
        "spacecraft": [
            {
                "name": "chief",
                "modules": [
                    entry("tracker", scanInMsg="chief_lidar.scanOutMsg"),
                    entry("lidar", LIDAR),
                    entry("nav", inMsg="chief_gps.outMsg"),
                ],
            },
            {"name": "deputy"},
        ],
    }
    loads = {"modules": ["lidar", "nav"]}
    chief: dict[str, Any] = doc["spacecraft"][0]
    chief["power"] = {"loads": loads}
    dock = {"type": "dock", "sensor": "tracker", "sensor_attitude": True}
    chief["fsw"] = {"translation": dock}
    without(doc, {LIDAR})
    assert loads["modules"] == ["nav"]
    assert chief["fsw"]["translation"] == {"type": "dock"}
    assert [m["name"] for m in doc["modules"]] == ["other"]
    assert [m["name"] for m in doc["spacecraft"][0]["modules"]] == ["nav"]
    assert "modules" not in doc["spacecraft"][1]
