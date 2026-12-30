"""A pack is admitted only whole and pinned, and its mapping compiles to the link app's table."""

from __future__ import annotations

import hashlib
import io
import re
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

from codegen.eds_sources import CFS
from packs import __main__ as cli
from packs.manifest import PackError, check_flight_image, load_pack, with_link_map
from packs.mapping import MappingError, compile_map, parse_mapping, resolve
from sim.pack_section import load as load_packs
from sim.scenario_events import load_config

pytestmark = pytest.mark.skipif(
    not CFS.is_dir(), reason="cFS is not fetched: run scripts/fetch_cfs.sh"
)

REPO = Path(__file__).resolve().parents[1]
PYTHON = f"cp{sys.version_info.major}{sys.version_info.minor}"

MAPPING = """\
contract = 1

[step]
end = 0x0899

[[wakeup]]
mid = 0x1899
code = 1

[[ingress]]
mid = 0x0898
size = 32

  [[ingress.field]]
  source = "SENSOR.OmegaBnB[0]"
  offset = 0
  type = "f32"

  [[ingress.field]]
  source = "ONBOARD.WheelSpeeds[2]"
  offset = 8
  type = "f64"
  scale = 0.5
  bias = -1.0

  [[ingress.field]]
  source = "STEP.Frame"
  offset = 16
  type = "u32"

[[egress]]
mid = 0x0899

  [[egress.field]]
  offset = 0
  type = "f32"
  target = "wheel[0]"

  [[egress.field]]
  offset = 4
  type = "f32"
  target = "wheel[2]"

  [[egress.field]]
  offset = 8
  type = "f64"
  target = "torque[1]"
"""


def _tar(members: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
    return out.getvalue()


FLIGHT = {
    "exe/cpu1/core-cpu1": b"\x7fELF core",
    "exe/cpu1/cf/cfe_es_startup.scr": b"CFE_APP, orrery_link, ORRERY_LINK_AppMain, LINK, 50;\n!\n",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pack(tmp_path: Path, *, flight: bytes | None = None, manifest_extra: str = "") -> Path:
    """Write a whole, pinned pack directory and return it."""
    root = tmp_path / "demo-sat"
    (root / "flight").mkdir(parents=True)
    image = flight if flight is not None else _tar(FLIGHT)
    (root / "flight" / "fsw.tar.gz").write_bytes(image)
    (root / "mapping.toml").write_text(MAPPING)
    (root / "pack.toml").write_text(
        f"""\
name = "demo-sat"
version = "1.0.0"
contract = 1

[flight]
cfs = "7.0.1"
image = {{ file = "flight/fsw.tar.gz", sha256 = "{_sha(image)}" }}
{manifest_extra}"""
    )
    return root


def test_a_whole_pinned_pack_is_admitted_with_its_compiled_table(tmp_path: Path) -> None:
    """The manifest, mapping and image check out and the table compiles."""
    pack = load_pack(_pack(tmp_path))
    assert pack.manifest.ref == "demo-sat@1.0.0"
    assert pack.mapping is not None and pack.link_map is not None
    assert pack.mapping.counts() == {"wheel": 3, "thruster": 0, "rod": 0}
    assert pack.link_map.splitlines()[:3] == ["orrery-link-map 1", "counts 3 0 0", "end 2201"]


def test_the_compiled_table_carries_each_directive_with_resolved_offsets() -> None:
    """Sources resolve to the contract's byte offsets; targets keep their slot."""
    text = compile_map(parse_mapping(MAPPING))
    assert text.splitlines() == [
        "orrery-link-map 1",
        "counts 3 0 0",
        "end 2201",
        "wake 6297 cmd 1 1 0",
        "msg 0 2200 tlm 32 0",
        "in 0 SENSOR 8 f64 0 f32 1.0 0.0",
        "in 0 ONBOARD 40 f64 8 f64 0.5 -1.0",
        "in 0 STEP 8 u64 16 u32 1.0 0.0",
        "out 2201 0 f32 wheel 0 1.0 0.0",
        "out 2201 4 f32 wheel 2 1.0 0.0",
        "out 2201 8 f64 torque 1 1.0 0.0",
    ]


def test_a_multi_instance_source_carries_its_instance_selector() -> None:
    """The camera frame is one per camera: the table names the id field and the id wanted."""
    source = resolve("CAMSTATE.RenderRateS", instance=2)
    assert (source.topic, source.instance_type) == ("CAMSTATE", "u64")
    assert source.instance_offset is not None


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ('source = "SENSOR.OmegaBnB[0]"', "SENSOR.Nope"),
        ('source = "SENSOR.OmegaBnB[0]"', "NOTOPIC.X"),
        ('source = "SENSOR.OmegaBnB[0]"', "SENSOR.OmegaBnB"),
    ],
)
def test_a_source_the_frames_lack_is_refused_by_name(edit: str, message: str) -> None:
    """Unknown topics, fields and whole arrays are refused before anything compiles."""
    text = MAPPING.replace(edit, f'source = "{message}"', 1)
    with pytest.raises(MappingError, match=message.split(".")[0]):
        compile_map(parse_mapping(text))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("contract = 1", "contract = 2", "link contract 2"),
        ("size = 32", "size = 18", "past its size 18"),
        ('target = "wheel[2]"', 'target = "wheel[0]"', "mapped twice"),
        ('target = "wheel[2]"', 'target = "wheel[8]"', "8 wheel slots"),
        ("mid = 0x0898", "mid = 0x0899", "builds is also one it reads"),
    ],
)
def test_an_inconsistent_mapping_is_refused(old: str, new: str, message: str) -> None:
    """Each mistake is named."""
    with pytest.raises(MappingError, match=message):
        parse_mapping(MAPPING.replace(old, new, 1))


def test_a_flight_image_differing_from_its_pin_is_refused(tmp_path: Path) -> None:
    """One changed byte refuses the pack and names both hashes."""
    root = _pack(tmp_path)
    (root / "flight" / "fsw.tar.gz").write_bytes(_tar({**FLIGHT, "exe/cpu1/extra": b"x"}))
    with pytest.raises(PackError, match="the manifest pins"):
        load_pack(root)


@pytest.mark.parametrize(
    ("members", "links", "message"),
    [
        ({"exe/cpu1/cf/cfe_es_startup.scr": b""}, None, "no exe/cpu1/core-cpu1"),
        ({**FLIGHT, "etc/passwd": b""}, None, "outside exe/"),
        ({**FLIGHT, "exe/../../x": b""}, None, "relative paths"),
        (FLIGHT, {"exe/cpu1/cf/escape": "../../../../etc"}, "points outside"),
        (FLIGHT, {"exe/cpu1/cf/abs": "/etc/passwd"}, "points outside"),
    ],
)
def test_a_flight_image_orrery_cannot_start_safely_is_refused(
    members: dict[str, bytes], links: dict[str, str] | None, message: str
) -> None:
    """Missing cores, paths and links leaving exe/ are refused."""
    with pytest.raises(PackError, match=message):
        check_flight_image(_tar(members, links))


def test_a_link_inside_the_image_is_admitted() -> None:
    """exe/cpu1/core-cpu1 may link to a sibling."""
    check_flight_image(_tar(FLIGHT, {"exe/cpu1/core": "core-cpu1"}))


def test_the_stored_image_carries_the_compiled_table(tmp_path: Path) -> None:
    """The table lands in cf/, replacing any the image carried."""
    pack = load_pack(_pack(tmp_path))
    stored = pack.flight_image()
    assert stored is not None and pack.link_map is not None
    stale = _tar({**FLIGHT, "exe/cpu1/cf/orrery_link.map": b"stale"})
    for image in (stored, with_link_map(stale, pack.link_map)):
        with tarfile.open(fileobj=io.BytesIO(image)) as archive:
            names = archive.getnames()
            body = archive.extractfile("exe/cpu1/cf/orrery_link.map")
            assert body is not None and body.read().decode() == pack.link_map
            assert names.count("exe/cpu1/cf/orrery_link.map") == 1


def test_wheels_for_another_python_or_basilisk_are_refused(tmp_path: Path) -> None:
    """The world imports only wheels built for its own Python and Basilisk release."""
    from importlib import metadata

    running = metadata.version("bsk")
    wheel = b"PK wheel"
    for python, basilisk, message in (
        ("cp39", running, "for cp39"),
        (PYTHON, "1.0.0", "Basilisk 1.0.0"),
    ):
        name = f"demo_ext-1.0-{python}-{python}-manylinux_2_28_x86_64.whl"
        root = _pack(
            tmp_path / python / basilisk,
            manifest_extra=f"""
[world]
basilisk = "{basilisk}"
python = "{python}"
wheels = [{{ file = "world/{name}", sha256 = "{_sha(wheel)}" }}]
""",
        )
        (root / "world").mkdir()
        (root / "world" / name).write_bytes(wheel)
        with pytest.raises(PackError, match=message):
            load_pack(root)


def test_a_zip_of_the_pack_directory_is_the_same_pack(tmp_path: Path) -> None:
    """The one folder a zip's paths share is stripped."""
    root = _pack(tmp_path)
    out = tmp_path / "demo-sat.zip"
    with zipfile.ZipFile(out, "w") as archive:
        for path in root.rglob("*"):
            if path.is_file():
                archive.write(path, f"demo-sat/{path.relative_to(root).as_posix()}")
    assert load_pack(out.read_bytes()).manifest.ref == "demo-sat@1.0.0"


def test_a_zip_entry_leaving_the_pack_is_refused() -> None:
    """Zip-slip paths never reach a store."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("../pack.toml", "x")
    with pytest.raises(PackError, match="relative paths"):
        load_pack(out.getvalue())


def test_the_cli_pins_zips_and_checks_a_pack(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """A stale pin fails check, pin fixes it, and the zip it writes is admitted too."""
    root = _pack(tmp_path)
    (root / "flight" / "fsw.tar.gz").write_bytes(_tar({**FLIGHT, "exe/cpu1/extra": b"x"}))
    assert cli.main(["check", str(root)]) == 1
    assert cli.main(["pin", str(root)]) == 0
    assert cli.main(["check", str(root)]) == 0
    out = tmp_path / "out.zip"
    assert cli.main(["zip", str(root), "-o", str(out)]) == 0
    assert cli.main(["check", str(out)]) == 0
    assert cli.main(["map", str(root / "mapping.toml")]) == 0
    assert "admitted: demo-sat@1.0.0" in capsys.readouterr().out


DEVICE = """
[[device]]
name = "wheels"
bus = "can"
path = "can0"
library = "devices/models.so"
model = "wheels"
closes_step = true
config = { rate = 10, flip = true, gain = 0.5 }

  [[device.input]]
  name = "speed"
  source = "ONBOARD.WheelSpeeds[1]"
  scale = 2.0

  [[device.output]]
  name = "torque"
  target = "wheel[1]"

[[device]]
name = "gyro"
bus = "i2c"
path = "/dev/i2c-1"
address = 0x68
library = "devices/models.so"
model = "gyro"
"""


def test_devices_compile_to_their_lines_and_count_their_outputs() -> None:
    """Placement, config, inputs and outputs follow the other directives, in order."""
    mapping = parse_mapping(MAPPING + DEVICE)
    lines = compile_map(mapping).splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("device "))
    assert lines[first:] == [
        "device 0 wheels can can0 0 1 devices/models.so wheels",
        "dcfg 0 flip true",
        "dcfg 0 gain 0.5",
        "dcfg 0 rate 10",
        "device 1 gyro i2c /dev/i2c-1 104 0 devices/models.so gyro",
        "din 0 0 speed ONBOARD 32 f64 2.0 0.0",
        "dout 0 0 torque wheel 1 1.0 0.0",
    ]
    assert mapping.counts() == {"wheel": 3, "thruster": 0, "rod": 0}


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('target = "wheel[1]"', 'target = "wheel[0]"', "mapped twice"),
        ('name = "gyro"', 'name = "wheels"', "devices repeat"),
        ("address = 0x68\n", "", "takes an address"),
        ('path = "can0"', 'path = "/dev/can0"', "interface name"),
        ('path = "/dev/i2c-1"', 'path = "i2c 1"', "absolute path"),
        ('library = "devices/models.so"', 'library = "../models.so"', "below exe/cpu1"),
        ('library = "devices/models.so"', 'library = "orrery_devices.so"', "below exe/cpu1"),
        ("rate = 10", 'rate = "a b"', "one word"),
        (
            'name = "torque"',
            'name = "speed"\n  target = "wheel[2]"\n\n  [[device.output]]\n  name = "speed"',
            "repeats",
        ),
        (
            'model = "gyro"\n',
            'model = "gyro"\n\n[[device]]\nname = "line"\nbus = "serial"\npath = "/dev/i2c-1"\n'
            'library = "devices/models.so"\nmodel = "line"\n',
            "two kinds of bus",
        ),
    ],
)
def test_a_device_the_host_cannot_place_is_refused(old: str, new: str, message: str) -> None:
    """Each device mistake is named before the image is built."""
    with pytest.raises(MappingError, match=message):
        parse_mapping((MAPPING + DEVICE).replace(old, new, 1))


def test_a_closing_device_without_outputs_is_refused() -> None:
    """Nothing could close the step."""
    with pytest.raises(MappingError, match="closes the step"):
        parse_mapping(
            MAPPING
            + DEVICE.replace(
                '[[device]]\nname = "gyro"', '[[device]]\nname = "gyro"\ncloses_step = true'
            )
        )


def test_a_pack_placing_devices_needs_the_host_and_its_models(tmp_path: Path) -> None:
    """The image carries orrery_devices.so and every model library the mapping names."""
    root = _pack(tmp_path)
    (root / "mapping.toml").write_text(MAPPING + DEVICE)
    with pytest.raises(PackError, match=re.escape("no exe/cpu1/orrery_devices.so")):
        load_pack(root)
    image = _tar({**FLIGHT, "exe/cpu1/orrery_devices.so": b"\x7fELF"})
    root = _pack(tmp_path / "again", flight=image)
    (root / "mapping.toml").write_text(MAPPING + DEVICE)
    with pytest.raises(PackError, match=re.escape("no exe/cpu1/devices/models.so")):
        load_pack(root)
    image = _tar({**FLIGHT, "exe/cpu1/orrery_devices.so": b"", "exe/cpu1/devices/models.so": b""})
    root = _pack(tmp_path / "whole", flight=image)
    (root / "mapping.toml").write_text(MAPPING + DEVICE)
    mapping = load_pack(root).mapping
    assert mapping is not None and [d.name for d in mapping.device] == ["wheels", "gyro"]


def test_the_demo_scenario_flies_the_demo_pack_version_and_its_wheels() -> None:
    """demo-sat's scenario names the pack's version and mounts every wheel the mapping commands."""
    demo = REPO / "examples" / "packs" / "demo-sat"
    manifest = tomllib.loads((demo / "pack.toml").read_text())
    ref = f"{manifest['name']}@{manifest['version']}"
    scenario = demo / "scenario.toml"
    packs = load_packs(scenario)
    assert packs == {"chief": ref}, f"scenario.toml flies {packs}, the pack is {ref}"
    mapping = parse_mapping((demo / "mapping.toml").read_text())
    targets = {out.target for device in mapping.device for out in device.output} | {
        field.target for egress in mapping.egress for field in egress.field
    }
    commanded = sum(1 for target in targets if target.startswith("wheel["))
    (config, *_) = load_config(scenario)
    (chief,) = config.spacecraft
    rw = chief.reaction_wheels()
    mounted = len(rw.wheels) if rw is not None else 0
    assert mounted == commanded, (
        f"the chief mounts {mounted} wheels, the mapping commands {commanded}"
    )
