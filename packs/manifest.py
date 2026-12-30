"""A pack's ``pack.toml``, and the checks that admit a pack (docs/mission-packs.md).

A pack is a directory, or a zip of one. Every file a pack names is pinned by sha256, and a
pack orrery cannot fly is refused with the reason before anything of it is stored.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import re
import sys
import tarfile
import tomllib
import zipfile
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from packaging.tags import sys_tags
from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from packs.mapping import DEVICE_HOST, Mapping, MappingError, compile_map, parse_mapping
from sim.contract import CONTRACT_VERSION
from sim.pack_modules import CLASS, PackModule

MANIFEST = "pack.toml"
#: The table the link app reads, placed in the flight image's ``cf``.
MAP_NAME = "orrery_link.map"
#: The core and startup table every flight image carries.
CORE_PATH = "exe/cpu1/core-cpu1"
STARTUP_PATH = "exe/cpu1/cf/cfe_es_startup.scr"
NAME = r"^[a-z][a-z0-9-]{0,39}$"
VERSION = r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$"
SHA256 = r"^[0-9a-f]{64}$"
#: Largest pack orrery reads, whole.
MAX_PACK_BYTES = 512 * 1024 * 1024


class PackError(ValueError):
    """A pack orrery refuses, with the reason."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


#: The import path of a module class.


class Pinned(_Model):
    """A file of the pack and its sha256."""

    file: str = Field(min_length=1)
    sha256: str = Field(pattern=SHA256)


class Flight(_Model):
    """``[flight]``: the flight image and how it meets the link contract."""

    cfs: str = Field(min_length=1)
    image: Pinned
    mapping: str = "mapping.toml"


class Effector(_Model):
    """``[[world.effectors]]``: a module class the world attaches to its spacecraft's hub."""

    module: str = Field(pattern=CLASS)
    kind: Literal["dynamic", "state"]


class World(_Model):
    """``[world]``: Basilisk extension wheels, the release they were built for, and their use."""

    basilisk: str = Field(min_length=1)
    python: str = Field(pattern=r"^cp3\d+$")
    wheels: list[Pinned] = Field(default_factory=list)
    #: Classes a ``[[spacecraft.modules]]`` entry of a pack spacecraft is attached as.
    effectors: list[Effector] = Field(default_factory=list)
    #: Classes the world tells the renderer's address and every vehicle's state message.
    scene: list[Annotated[str, Field(pattern=CLASS)]] = Field(default_factory=list)
    #: What classes report and which faults they take, for telemetry and the instructor.
    modules: list[PackModule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_table_a_class(self) -> World:
        classes = [m.module for m in self.modules]
        twice = sorted({c for c in classes if classes.count(c) > 1})
        if twice:
            raise ValueError(f"two [[world.modules]] describe {twice[0]}")
        return self


class Model(_Model):
    """``[[models]]``: a spacecraft model the pack adds to the model store."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    files: list[Pinned] = Field(min_length=1)


class Command(_Model):
    """A command the radio sends the pack: its message ID and function code."""

    mid: int = Field(ge=0, le=0xFFFF)
    code: int = Field(ge=0, le=0x7F)


class Ground(_Model):
    """``[ground]``: the pack's UDP ground apps, which orrery's radio serves.

    Each port is a base: the app adds its processor id less one, as cFS's ci_lab and to_lab do.
    """

    tlm_port: int = Field(default=2234, ge=1024, le=65000)
    cmd_port: int = Field(default=1234, ge=1024, le=65000)
    #: Sent with the address ``127.0.0.1`` until telemetry flows, as to_lab's OUTPUT_ENABLE.
    enable_output: Command | None = None


class Manifest(_Model):
    """A whole ``pack.toml``: flight software, Basilisk extension wheels, or both."""

    name: str = Field(pattern=NAME)
    version: str = Field(pattern=VERSION)
    #: The link contract the flight image speaks; a pack without one states none.
    contract: int | None = None
    description: str = ""
    flight: Flight | None = None
    world: World | None = None
    ground: Ground | None = None
    models: list[Model] = Field(default_factory=list)

    @model_validator(mode="after")
    def _parts(self) -> Manifest:
        if self.flight is None:
            if self.world is None or not self.world.wheels:
                raise ValueError(
                    "a pack holds [flight] software, Basilisk extension wheels in [world], or both"
                )
            if self.ground is not None:
                raise ValueError("[ground] serves a flight image, and this pack has no [flight]")
        elif self.contract is None:
            raise ValueError("a pack with [flight] states the link contract its image speaks")
        if self.contract not in (None, CONTRACT_VERSION):
            raise ValueError(
                f"the pack speaks link contract {self.contract}; orrery runs {CONTRACT_VERSION}"
            )
        names = [m.name for m in self.models]
        if len(set(names)) != len(names):
            raise ValueError("two [[models]] share a name")
        return self

    @property
    def ref(self) -> str:
        """``name@version``, how a scenario names the pack."""
        return f"{self.name}@{self.version}"


@dataclass
class Pack:
    """A checked pack: its manifest and every file; with a flight image, its mapping and table."""

    manifest: Manifest
    mapping: Mapping | None
    link_map: str | None
    files: dict[str, bytes]
    warnings: list[str] = field(default_factory=list)

    def flight_image(self, extra: dict[str, tuple[bytes, int]] | None = None) -> bytes | None:
        """The flight image with the compiled table in its ``cf`` and ``extra`` files added."""
        if self.manifest.flight is None or self.link_map is None:
            return None
        return with_link_map(self.files[self.manifest.flight.image.file], self.link_map, extra)


def _safe(name: str) -> str:
    """A relative POSIX path inside the pack; refuse anything that could leave it."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or name.startswith("~"):
        raise PackError(f"{name}: a pack names files by relative paths inside it")
    return path.as_posix()


#: Folders of a pack directory that go into the pack whole.
PACK_FOLDERS = ("ground",)
#: Top-level notices that go into the pack.
NOTICE = re.compile(r"^(README|LICENSE|NOTICE)(\.[A-Za-z0-9]+)?$")


def _table(doc: dict[str, Any], key: str) -> dict[str, Any]:
    value = doc.get(key)
    return value if isinstance(value, dict) else {}


def _list(doc: dict[str, Any], key: str) -> list[Any]:
    value = doc.get(key)
    return value if isinstance(value, list) else []


def _named_files(root: Path) -> list[str]:
    """The files a pack directory's manifest names, its folders and notices; nothing else."""
    try:
        raw = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return [MANIFEST]
    names = [MANIFEST]
    flight = _table(raw, "flight")
    if flight:
        names.append(str(flight.get("mapping", "mapping.toml")))
    pins: list[Any] = [flight.get("image"), *_list(_table(raw, "world"), "wheels")]
    for model in _list(raw, "models"):
        if isinstance(model, dict):
            pins += _list(model, "files")
    names += [str(pin["file"]) for pin in pins if isinstance(pin, dict) and "file" in pin]
    for folder in PACK_FOLDERS:
        if (root / folder).is_dir():
            names += [p.relative_to(root).as_posix() for p in (root / folder).rglob("*")]
    names += [p.name for p in root.iterdir() if NOTICE.match(p.name)]
    return sorted(set(names))


def read_files(source: Path | bytes) -> dict[str, bytes]:
    """The files of a pack: from a directory those it names, from a zip every file."""
    files: dict[str, bytes] = {}
    if isinstance(source, Path) and source.is_dir():
        total = 0
        for name in _named_files(source):
            path = source / _safe(name)
            if path.is_symlink():
                raise PackError(f"{name}: a pack holds no links")
            if path.is_file():
                total += path.stat().st_size
                if total > MAX_PACK_BYTES:
                    raise PackError(f"the pack is over {MAX_PACK_BYTES} bytes")
                files[name] = path.read_bytes()
        return files
    data = source.read_bytes() if isinstance(source, Path) else source
    if len(data) > MAX_PACK_BYTES:
        raise PackError(f"the pack is over {MAX_PACK_BYTES} bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PackError("a pack is a directory or a zip of one") from exc
    with archive:
        entries = [info for info in archive.infolist() if not info.is_dir()]
        if sum(info.file_size for info in entries) > MAX_PACK_BYTES:
            raise PackError(f"the pack unpacks to over {MAX_PACK_BYTES} bytes")
        for info in entries:
            files[_safe(info.filename)] = archive.read(info)
    # A zip of the pack's directory: strip the one folder every path shares.
    tops = {name.split("/", 1)[0] for name in files}
    if MANIFEST not in files and len(tops) == 1 and all("/" in name for name in files):
        files = {name.split("/", 1)[1]: data for name, data in files.items()}
    return files


#: Where a pack keeps its own COSMOS target: one folder, named as the target.
COSMOS_DIR = "ground/cosmos/"
COSMOS_TARGET = re.compile(r"^[A-Z][A-Z0-9_]{0,29}$")


def cosmos_target(files: dict[str, bytes]) -> tuple[str, dict[str, bytes]] | None:
    """The pack's COSMOS target name and its files below the target folder, if it has one."""
    found = {n.removeprefix(COSMOS_DIR): d for n, d in files.items() if n.startswith(COSMOS_DIR)}
    if not found:
        return None
    tops = {name.split("/", 1)[0] for name in found}
    if len(tops) != 1 or any("/" not in name for name in found):
        raise PackError(f"{COSMOS_DIR} holds one target folder and nothing beside it")
    name = tops.pop()
    if not COSMOS_TARGET.match(name):
        raise PackError(f"{COSMOS_DIR}{name}: a COSMOS target name is A-Z, 0-9 and _")
    return name, {rel.split("/", 1)[1]: data for rel, data in found.items()}


def _pinned(files: dict[str, bytes], pin: Pinned, what: str) -> bytes:
    """The bytes of a pinned file, refused when absent or when its hash differs."""
    name = _safe(pin.file)
    if name not in files:
        raise PackError(f"{what} {name} is not in the pack")
    digest = hashlib.sha256(files[name]).hexdigest()
    if digest != pin.sha256:
        raise PackError(f"{what} {name} has sha256 {digest}, the manifest pins {pin.sha256}")
    return files[name]


def check_flight_image(data: bytes) -> list[str]:
    """Refuse a flight image orrery cannot start; return its member names."""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
    except tarfile.TarError as exc:
        raise PackError(f"the flight image is not a tar archive: {exc}") from exc
    with archive:
        names: list[str] = []
        for member in archive.getmembers():
            name = _safe(member.name.removeprefix("./"))
            if not (name == "exe" or name.startswith("exe/")):
                raise PackError(f"flight image member {name} is outside exe/")
            if member.islnk() or member.issym():
                target = PurePosixPath(name).parent / member.linkname
                if (
                    PurePosixPath(member.linkname).is_absolute()
                    or ".." in PurePosixPath(_normal(target)).parts
                ):
                    raise PackError(f"flight image link {name} points outside the image")
            elif not (member.isfile() or member.isdir()):
                raise PackError(f"flight image member {name} is not a file or directory")
            names.append(name)
    for needed in (CORE_PATH, STARTUP_PATH):
        if needed not in names:
            raise PackError(f"the flight image has no {needed}")
    return names


def _normal(path: PurePosixPath) -> str:
    """Collapse ``..`` in a relative path; one that climbs out keeps a leading ``..``."""
    parts: list[str] = []
    for part in path.parts:
        if part == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            else:
                parts.append("..")
        elif part != ".":
            parts.append(part)
    return "/".join(parts) or "."


def with_link_map(
    image: bytes, link_map: str, extra: dict[str, tuple[bytes, int]] | None = None
) -> bytes:
    """Return the flight image with ``link_map`` in its ``cf`` and ``extra`` files added.

    The archive is byte-for-byte reproducible: the same inputs give the same sha256.
    """
    added = {f"exe/cpu1/cf/{MAP_NAME}": (link_map.encode("ascii"), 0o644), **(extra or {})}
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(image), mode="r:*") as source,
        gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as sink,
    ):
        for member in sorted(source.getmembers(), key=lambda m: m.name):
            name = member.name.removeprefix("./")
            if name in added:
                continue
            member.name = name
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            member.mtime = 0
            member.pax_headers = {}
            sink.addfile(member, source.extractfile(member) if member.isfile() else None)
        for name, (body, mode) in sorted(added.items()):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            info.mode = mode
            sink.addfile(info, io.BytesIO(body))
    return out.getvalue()


def _basilisk_version() -> str | None:
    """The Basilisk release this process runs, or None without one."""
    try:
        return metadata.version("bsk")
    except metadata.PackageNotFoundError:
        return None


def check_world(world: World, files: dict[str, bytes]) -> list[str]:
    """Refuse extension wheels this world cannot import; return warnings."""
    warnings: list[str] = []
    running = _basilisk_version()
    if running is not None and world.basilisk != running:
        raise PackError(
            f"the pack's extensions are built for Basilisk {world.basilisk}; "
            f"this world runs {running}"
        )
    here = f"cp{sys.version_info.major}{sys.version_info.minor}"
    if world.python != here:
        raise PackError(f"the pack's extensions are for {world.python}; this world runs {here}")
    supported = set(sys_tags())
    for pin in world.wheels:
        _pinned(files, pin, "wheel")
        try:
            _name, _version, _build, tags = parse_wheel_filename(PurePosixPath(pin.file).name)
        except InvalidWheelFilename as exc:
            raise PackError(f"{pin.file} is not a wheel filename") from exc
        if not tags & supported:
            built = ", ".join(sorted(str(t) for t in tags))
            raise PackError(f"{pin.file} is built for {built}, which this world cannot import")
    if running is None:
        warnings.append("Basilisk is not installed here, so its release was not compared")
    return warnings


def load_pack(source: Path | bytes) -> Pack:
    """Read and check a whole pack; raises PackError naming the first problem."""
    files = read_files(source)
    if MANIFEST not in files:
        raise PackError(f"a pack has {MANIFEST} at its top")
    try:
        manifest = Manifest.model_validate(tomllib.loads(files[MANIFEST].decode("utf-8")))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackError(f"{MANIFEST}: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or MANIFEST
        raise PackError(f"{MANIFEST}: {where}: {first['msg']}") from exc
    mapping = link_map = None
    if manifest.flight is not None:
        mapping, link_map = _check_flight(manifest.flight, files)
    if cosmos_target(files) is not None and manifest.flight is None:
        raise PackError(f"{COSMOS_DIR} describes a flight image, and this pack has no [flight]")
    warnings = check_world(manifest.world, files) if manifest.world is not None else []
    for model in manifest.models:
        for pin in model.files:
            _pinned(files, pin, f"model {model.name} file")
    return Pack(manifest, mapping, link_map, files, warnings)


def _check_flight(flight: Flight, files: dict[str, bytes]) -> tuple[Mapping, str]:
    """The mapping and compiled table of a pack's flight image, both checked against it."""
    mapping_name = _safe(flight.mapping)
    if mapping_name not in files:
        raise PackError(f"the mapping {mapping_name} is not in the pack")
    try:
        mapping = parse_mapping(files[mapping_name].decode("utf-8"), mapping_name)
        link_map = compile_map(mapping)
    except (MappingError, UnicodeDecodeError) as exc:
        raise PackError(str(exc)) from exc
    image = _pinned(files, flight.image, "flight image")
    members = set(check_flight_image(image))
    if mapping.device:
        for needed in [DEVICE_HOST, *sorted({d.library for d in mapping.device})]:
            if f"exe/cpu1/{needed}" not in members:
                raise PackError(
                    f"the mapping places devices, but the flight image has no exe/cpu1/{needed}"
                )
    return mapping, link_map
