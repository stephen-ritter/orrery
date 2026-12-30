"""An installed pack's parts reach the services that run them, and its spacecraft plan with it."""

from __future__ import annotations

import asyncio
import hashlib
import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from control.packs import Installed, PackServices, PackStore, PackStoreError, flight_image
from control.plan import PlanError, plan_scenario
from packs.manifest import Pack, load_pack
from services.firmware import Store
from services.pack_files import PackFileError, WheelStore, unpack_flight_image
from sim.pack_section import PackSectionError, sections
from tests.test_packs import FLIGHT, PYTHON, _pack, _tar

SCENARIOS = Path(__file__).resolve().parent.parent / "sim" / "scenarios"
REF = "demo-sat@1.0.0"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _wheel(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return out.getvalue()


class _Services(PackServices):
    """Stands in for the firmware store, world and model store."""

    def __init__(self) -> None:
        self.given: list[str] = []
        self.forgotten: list[str] = []
        self.held = True

    async def give(self, record: Installed, pack: Pack, image: bytes | None) -> None:
        assert image is not None and _sha(image) == record.flight_stamp
        self.given.append(record.ref)

    async def holds(self, record: Installed) -> bool:
        return self.held

    async def forget(self, ref: str) -> None:
        self.forgotten.append(ref)


def _zip_dir(root: Path) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(root).as_posix())
    return out.getvalue()


def test_the_stored_flight_image_is_reproducible_and_carries_the_start_script(
    tmp_path: Path,
) -> None:
    """Two builds of one pack give one stamp; the image holds the table and container-start."""
    pack = load_pack(_pack(tmp_path))
    first, second = flight_image(pack), flight_image(pack)
    assert first is not None and second is not None
    assert _sha(first) == _sha(second)
    with tarfile.open(fileobj=io.BytesIO(first)) as archive:
        names = set(archive.getnames())
        start = archive.getmember("exe/cpu1/container-start")
    assert {"exe/cpu1/cf/orrery_link.map", "exe/cpu1/core-cpu1"} <= names
    assert start.mode == 0o755


def test_the_firmware_store_admits_a_flight_image_under_its_sha256(tmp_path: Path) -> None:
    """The stamp is the image's sha256; the entry names the pack and the archive is served."""
    store = Store(tmp_path / "store", keep=4)
    image = _tar(FLIGHT)
    entry = store.admit(_sha(image), image, REF)
    assert entry["pack"] == REF and entry["stamp"] == _sha(image)
    assert store.tarball(_sha(image)).is_file()
    with pytest.raises(PackFileError, match="sha256"):
        store.admit("0" * 64, image, REF)


def test_a_flight_image_member_outside_exe_is_refused(tmp_path: Path) -> None:
    """Nothing in an image may land outside ``exe/``."""
    with pytest.raises(PackFileError, match="outside exe"):
        unpack_flight_image(_tar({**FLIGHT, "etc/passwd": b"x"}), tmp_path)
    with pytest.raises(PackFileError, match="leaves the pack"):
        unpack_flight_image(_tar({**FLIGHT, "exe/../../x": b"x"}), tmp_path)


def test_the_world_unpacks_a_wheel_per_pack_and_refuses_a_bad_one(tmp_path: Path) -> None:
    """A pinned wheel unpacks under its pack; a wrong pin or an escaping member is refused."""
    wheels = WheelStore(tmp_path)
    data = _wheel({"demo_ext/__init__.py": b"VALUE = 1\n", "demo_ext/_ext.so": b"\x7fELF"})
    described = wheels.put(REF, "demo_ext-1.0-cp312-cp312-linux_x86_64.whl", _sha(data), data)
    assert described["wheels"] == {"demo_ext-1.0-cp312-cp312-linux_x86_64.whl": _sha(data)}
    site = wheels.site(REF)
    assert site is not None and (site / "demo_ext" / "__init__.py").is_file()
    assert wheels.packs() == [REF]
    with pytest.raises(PackFileError, match="sha256"):
        wheels.put(REF, "x-1.0-py3-none-any.whl", "0" * 64, data)
    evil = _wheel({"../escape.py": b""})
    with pytest.raises(PackFileError, match="leaves the pack"):
        wheels.put(REF, "x-1.0-py3-none-any.whl", _sha(evil), evil)
    wheels.remove(REF)
    assert wheels.site(REF) is None


def test_control_installs_a_pack_once_per_version(tmp_path: Path) -> None:
    """Install gives the services their parts; other contents under one version are refused."""
    store = PackStore(tmp_path / "packs")
    services = _Services()
    data = _zip_dir(_pack(tmp_path / "a"))
    record = asyncio.run(store.install(data, services, "admin"))
    assert record.ref == REF and services.given == [REF]
    assert [r.ref for r in store.records()] == [REF]
    assert store.get(REF).flight_stamp == record.flight_stamp
    repeat = asyncio.run(store.install(data, services, "admin"))
    assert repeat.flight_stamp == record.flight_stamp
    rebuilt = _pack(tmp_path / "b")
    (rebuilt / "README.md").write_text("rebuilt\n")
    other = _zip_dir(rebuilt)
    with pytest.raises(PackStoreError, match="new version") as refused:
        asyncio.run(store.install(other, services, "admin"))
    assert refused.value.status == 409


def test_ensure_gives_a_part_only_to_a_service_that_lacks_it(tmp_path: Path) -> None:
    """A run's pack reaches a service that lacks it; one that holds it is left alone."""
    store = PackStore(tmp_path / "packs")
    services = _Services()
    asyncio.run(store.install(_zip_dir(_pack(tmp_path)), services, "admin"))
    asyncio.run(store.ensure(REF, services))
    assert services.given == [REF]
    services.held = False
    asyncio.run(store.ensure(REF, services))
    assert services.given == [REF, REF]
    with pytest.raises(PackStoreError, match="no pack") as missing:
        store.get("other@1.0.0")
    assert missing.value.status == 404


def test_a_bad_pack_is_refused_before_any_service_sees_it(tmp_path: Path) -> None:
    """A pack that does not load reaches no service."""
    store = PackStore(tmp_path / "packs")
    services = _Services()
    with pytest.raises(PackStoreError, match=r"pack\.toml"):
        asyncio.run(store.install(_zip_dir(tmp_path), services, "admin"))
    assert services.given == []


def test_the_pack_section_names_spacecraft_and_references() -> None:
    """Only a [[spacecraft]] may fly a pack, and only by name@version."""
    doc = {"spacecraft": [{"name": "chief"}, {"name": "deputy"}]}
    assert sections({**doc, "pack": {"chief": REF}}) == {"chief": REF}
    with pytest.raises(PackSectionError, match="not a \\[\\[spacecraft\\]\\]"):
        sections({**doc, "pack": {"tug": REF}})
    with pytest.raises(PackSectionError, match="name@version"):
        sections({**doc, "pack": {"chief": "demo-sat"}})


def test_a_pack_spacecraft_plans_without_build_inputs(tmp_path: Path) -> None:
    """The pack spacecraft carries its reference; its partner builds as before."""
    text = (SCENARIOS / "pair_ops.toml").read_text(encoding="utf-8")
    path = tmp_path / "pair_pack.toml"
    path.write_text(text + f'\n[pack]\nchief = "{REF}"\n', encoding="utf-8")
    plan = plan_scenario(path)
    by_name = {v.name: v for v in plan.vehicles}
    assert by_name["chief"].pack == REF and by_name["chief"].apps == []
    assert by_name["deputy"].pack is None and "fcs" in by_name["deputy"].apps
    path.write_text(text + f'\n[pack]\ntug = "{REF}"\n', encoding="utf-8")
    with pytest.raises(PlanError, match="tug"):
        plan_scenario(path)


def test_the_console_flags_a_pack_naming_no_spacecraft(tmp_path: Path) -> None:
    """A [pack] entry for a missing spacecraft is an error at its section."""
    from console.validation import validate_text

    text = (SCENARIOS / "chief.toml").read_text(encoding="utf-8")
    good = validate_text(text + f'\n[pack]\nchief = "{REF}"\n', stem="chief", scratch=tmp_path)
    assert good.ok, [d.message for d in good.diagnostics if d.severity == "error"]
    bad = validate_text(text + f'\n[pack]\ntug = "{REF}"\n', stem="chief", scratch=tmp_path)
    errors = [d for d in bad.diagnostics if d.severity == "error"]
    assert [d.path for d in errors] == [["pack"]] and "tug" in errors[0].message


def test_install_gives_each_service_its_part(tmp_path: Path) -> None:
    """The image goes to the firmware store, wheels to the world and models to the renderer."""
    import json

    import httpx

    from control.packs import PackServices

    root = _pack(tmp_path)
    (root / "models").mkdir()
    obj = b"v 0 0 0\n"
    (root / "models" / "sat.obj").write_bytes(obj)
    wheel = _wheel({"demo_ext/__init__.py": b""})
    (root / "world").mkdir()
    (root / "world" / "demo_ext-1.0-py3-none-any.whl").write_bytes(wheel)
    manifest = (root / "pack.toml").read_text()
    manifest += f"""
[world]
basilisk = "{_basilisk()}"
python = "{PYTHON}"
wheels = [{{ file = "world/demo_ext-1.0-py3-none-any.whl", sha256 = "{_sha(wheel)}" }}]

[[world.effectors]]
module = "demo_ext.plate.Plate"
kind = "dynamic"

[[models]]
name = "demo_sat"
files = [{{ file = "models/sat.obj", sha256 = "{_sha(obj)}" }}]
"""
    (root / "pack.toml").write_text(manifest)
    seen: list[tuple[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.startswith("/models/"):
            assert set(json.loads(request.content)["files"]) == {"sat.obj"}
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    services = PackServices(client, "http://firmware", "http://world", "http://render")
    record = asyncio.run(PackStore(tmp_path / "packs").install(_zip_dir(root), services, "admin"))
    assert seen == [
        ("PUT", f"/firmware/{record.flight_stamp}.tar.gz"),
        ("PUT", f"/packs/{REF}/wheels/demo_ext-1.0-py3-none-any.whl"),
        ("PUT", "/models/demo_sat"),
    ]
    assert record.effectors == [["dynamic", "demo_ext.plate.Plate"]]


def _basilisk() -> str:
    from importlib import metadata

    return metadata.version("bsk")
