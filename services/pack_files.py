"""What a service keeps of an installed mission pack: pinned files, unpacked safely.

Standard library only, so every image can hold it. Control checks a pack whole
(``packs.manifest``); a service checks only that each file is the one control pinned.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

#: ``name@version`` of a pack, as a scenario names it.
PACK_REF = r"(?P<ref>[a-z][a-z0-9-]{0,39}@\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)"
WHEEL_NAME = re.compile(r"^[A-Za-z0-9_.+-]+\.whl$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")


class PackFileError(ValueError):
    """A pack file a service refuses."""


def check_sha256(data: bytes, expected: str) -> None:
    """Refuse bytes whose sha256 is not ``expected``."""
    if not SHA256.match(expected):
        raise PackFileError("a pack file is named by its 64-hex sha256")
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise PackFileError(f"the file has sha256 {actual}, not {expected}")


def _inside(name: str) -> str:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise PackFileError(f"{name} leaves the pack")
    return path.as_posix()


class WheelStore:
    """Basilisk extension wheels by pack, each pack's unpacked into its own ``site``."""

    def __init__(self, root: Path) -> None:
        """Keep packs under ``root``."""
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def put(self, ref: str, name: str, sha256: str, data: bytes) -> dict[str, Any]:
        """Store one wheel of ``ref`` and unpack it into the pack's site directory."""
        if not re.fullmatch(PACK_REF, ref):
            raise PackFileError(f"{ref} is not a pack name@version")
        if not WHEEL_NAME.match(name):
            raise PackFileError(f"{name} is not a wheel filename")
        check_sha256(data, sha256)
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise PackFileError(f"{name} is not a wheel: {exc}") from exc
        pack = self.root / ref
        site = pack / "site"
        site.mkdir(parents=True, exist_ok=True)
        with archive:
            for info in archive.infolist():
                target = site / _inside(info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info))
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    target.chmod(mode & 0o755)
        (pack / "wheels").mkdir(exist_ok=True)
        (pack / "wheels" / name).write_bytes(data)
        return self.describe(ref)

    def describe(self, ref: str) -> dict[str, Any]:
        """The wheels a pack has here, by name and sha256."""
        wheels = self.root / ref / "wheels"
        found = sorted(wheels.glob("*.whl")) if wheels.is_dir() else []
        return {
            "ref": ref,
            "wheels": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in found},
        }

    def site(self, ref: str) -> Path | None:
        """The directory a run puts on its import path for ``ref``, or None without wheels."""
        site = self.root / ref / "site"
        return site if re.fullmatch(PACK_REF, ref) and site.is_dir() else None

    def packs(self) -> list[str]:
        """Every pack with wheels here."""
        return sorted(p.name for p in self.root.iterdir() if (p / "site").is_dir())

    def remove(self, ref: str) -> None:
        """Forget a pack's wheels."""
        if re.fullmatch(PACK_REF, ref):
            shutil.rmtree(self.root / ref, ignore_errors=True)


def importable(site: Path) -> list[str]:
    """The top-level names Python would import from an unpacked site directory."""
    names = {
        path.name.split(".", 1)[0]
        for path in site.iterdir()
        if not path.name.endswith((".dist-info", ".data", ".libs"))
        and (path.is_dir() or path.suffix in (".py", ".so"))
    }
    return sorted(names)


def unpack_flight_image(data: bytes, staged: Path) -> None:
    """Unpack a flight image's ``exe/`` into ``staged``, refusing members that leave it."""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
    except tarfile.TarError as exc:
        raise PackFileError(f"the flight image is not a tar archive: {exc}") from exc
    with archive:
        for member in archive.getmembers():
            name = _inside(member.name.removeprefix("./"))
            if not (name == "exe" or name.startswith("exe/")):
                raise PackFileError(f"flight image member {name} is outside exe/")
        try:
            archive.extractall(staged, filter="data")
        except tarfile.FilterError as exc:
            raise PackFileError(f"the flight image is unsafe to unpack: {exc}") from exc
    if not (staged / "exe" / "cpu1" / "core-cpu1").is_file():
        raise PackFileError("the flight image has no exe/cpu1/core-cpu1")
