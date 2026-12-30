"""Installed mission packs: control keeps each whole and gives every service its part.

The firmware store holds the flight image, the world holds the extension wheels and the render
service holds the models. Control's copy is the source: before a run flies a pack, each
service is given whatever part it lacks. A ``name@version`` never changes once
installed; a new build of a pack is a new version.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shutil
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from packs.manifest import Pack, PackError, load_pack
from services.pack_files import PACK_REF
from sim.addons import sections as addon_sections
from sim.pack_modules import PackModule, PackModules, by_class
from sim.pack_section import sections as pack_sections

#: The script a flight slot runs in a core's directory; a pack's image gets orrery's.
CONTAINER_START = (
    Path(__file__).resolve().parents[1] / "cfs_mission/mission/orrery_defs/cpu1/container-start"
)
REF = re.compile(f"^{PACK_REF}$")


class PackStoreError(ValueError):
    """A pack control refuses to install, or one it does not have."""

    def __init__(self, message: str, status: int = 422) -> None:
        """Carry the HTTP status the API answers with."""
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Installed:
    """What control records of an installed pack."""

    ref: str
    name: str
    version: str
    description: str
    contract: int | None
    #: The flight image's cFS release and stamp; None in a pack of Basilisk modules alone.
    cfs: str | None
    flight_stamp: str | None
    wheels: dict[str, str]
    models: list[str]
    installed: float
    by: str
    counts: dict[str, int]
    #: The pack's ``[ground]`` ports and output-enable command, when it flies its own ground.
    ground: dict[str, Any] | None = None
    #: ``[kind, module class]`` of each effector the world attaches for the pack.
    effectors: list[list[str]] = field(default_factory=list)
    #: The module classes that look at the rendered scene.
    scene: list[str] = field(default_factory=list)
    #: What the pack says of its module classes (sim/pack_modules.py), as JSON.
    modules: list[dict[str, Any]] = field(default_factory=list)
    #: The devices the pack's mapping places, in mapping order.
    devices: list[str] = field(default_factory=list)

    def describe(self) -> dict[str, Any]:
        """The record as the API answers it."""
        return dict(self.__dict__)


def flight_image(pack: Pack) -> bytes | None:
    """The pack's flight image as the firmware store keeps it: table and start script added."""
    return pack.flight_image({"exe/cpu1/container-start": (CONTAINER_START.read_bytes(), 0o755)})


class PackStore:
    """Packs under ``root``: ``<ref>/pack.zip`` as uploaded and ``<ref>/record.json``."""

    def __init__(self, root: Path) -> None:
        """Keep packs under ``root``."""
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()

    def records(self) -> list[Installed]:
        """Every installed pack, by name then version."""
        found = []
        for path in sorted(self.root.glob("*/record.json")):
            found.append(self._record(path))
        return found

    def get(self, ref: str) -> Installed:
        """One installed pack; 404 when control has none by that reference."""
        path = self.root / ref / "record.json" if REF.match(ref) else None
        if path is None or not path.is_file():
            raise PackStoreError(f"no pack {ref} is installed", 404)
        return self._record(path)

    @staticmethod
    def _record(path: Path) -> Installed:
        """Read a record; one written without device names takes them from its pack."""
        raw = json.loads(path.read_text(encoding="utf-8"))
        if "devices" not in raw:
            pack = load_pack((path.parent / "pack.zip").read_bytes())
            raw["devices"] = [d.name for d in pack.mapping.device] if pack.mapping else []
            path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        return Installed(**raw)

    def modules(self, doc: Mapping[str, Any]) -> PackModules | None:
        """What a scenario's packs say of their Basilisk modules; None while one is missing."""
        refs = [*addon_sections(doc), *pack_sections(doc).values()]
        found: dict[str, PackModule] = {}
        for ref in dict.fromkeys(refs):
            if not (self.root / ref / "record.json").is_file():
                return None
            found.update(by_class(self.get(ref).modules))
        return found

    def pack(self, ref: str) -> Pack:
        """The whole installed pack, read back from control's copy."""
        self.get(ref)
        return load_pack((self.root / ref / "pack.zip").read_bytes())

    async def install(self, data: bytes, services: PackServices, by: str) -> Installed:
        """Check an uploaded pack, give each service its part, then record it."""
        try:
            pack = load_pack(data)
        except PackError as exc:
            raise PackStoreError(str(exc)) from exc
        manifest = pack.manifest
        ref = manifest.ref
        async with self._lock:
            digest = hashlib.sha256(data).hexdigest()
            stored = self.root / ref / "pack.zip"
            if stored.is_file() and hashlib.sha256(stored.read_bytes()).hexdigest() != digest:
                raise PackStoreError(
                    f"{ref} is installed with other contents; give the new build a new version",
                    409,
                )
            image = flight_image(pack)
            world, flight, mapping = manifest.world, manifest.flight, pack.mapping
            record = Installed(
                ref=ref,
                name=manifest.name,
                version=manifest.version,
                description=manifest.description,
                contract=manifest.contract,
                cfs=flight.cfs if flight else None,
                flight_stamp=hashlib.sha256(image).hexdigest() if image is not None else None,
                wheels={w.file: w.sha256 for w in world.wheels} if world else {},
                models=[m.name for m in manifest.models],
                installed=time.time(),
                by=by,
                counts=mapping.counts() if mapping else {"wheel": 0, "thruster": 0, "rod": 0},
                ground=manifest.ground.model_dump() if manifest.ground else None,
                effectors=[[e.kind, e.module] for e in world.effectors] if world else [],
                scene=list(world.scene) if world else [],
                modules=[m.model_dump() for m in world.modules] if world else [],
                devices=[d.name for d in mapping.device] if mapping else [],
            )
            await services.give(record, pack, image)
            staged = self.root / f".{ref}"
            shutil.rmtree(staged, ignore_errors=True)
            staged.mkdir(parents=True)
            (staged / "pack.zip").write_bytes(data)
            (staged / "record.json").write_text(json.dumps(record.describe(), indent=2))
            shutil.rmtree(self.root / ref, ignore_errors=True)
            staged.rename(self.root / ref)
            return record

    async def ensure(self, ref: str, services: PackServices) -> Installed:
        """Give every service whatever part of ``ref`` it lacks; return the record."""
        record = self.get(ref)
        if await services.holds(record):
            return record
        pack = self.pack(ref)
        await services.give(record, pack, flight_image(pack))
        return record

    async def remove(self, ref: str, services: PackServices) -> None:
        """Forget a pack here and its wheels on the world; its flight image ages out."""
        self.get(ref)
        await services.forget(ref)
        shutil.rmtree(self.root / ref, ignore_errors=True)


@dataclass
class PackServices:
    """The services a pack's parts go to."""

    client: httpx.AsyncClient
    firmware_url: str
    world_url: str
    render_url: str

    async def _check(self, answer: httpx.Response, what: str) -> None:
        if answer.status_code >= 400:
            try:
                detail = answer.json().get("error", answer.text)
            except ValueError:
                detail = answer.text
            raise PackStoreError(f"{what}: {detail}", 502)

    async def give(self, record: Installed, pack: Pack, image: bytes | None) -> None:
        """Put the flight image, the wheels and the models where they are used."""
        if image is not None:
            answer = await self.client.put(
                f"{self.firmware_url}/firmware/{record.flight_stamp}.tar.gz",
                params={"pack": record.ref},
                content=image,
                timeout=120,
            )
            await self._check(answer, "the firmware store refused the flight image")
        for file, sha256 in record.wheels.items():
            name = PurePosixPath(file).name
            answer = await self.client.put(
                f"{self.world_url}/packs/{record.ref}/wheels/{name}",
                params={"sha256": sha256},
                content=pack.files[file],
                timeout=120,
            )
            await self._check(answer, f"the world refused {name}")
        for model in pack.manifest.models:
            files = {
                PurePosixPath(pin.file).name: base64.b64encode(pack.files[pin.file]).decode()
                for pin in model.files
            }
            answer = await self.client.put(
                f"{self.render_url}/models/{model.name}", json={"files": files}, timeout=120
            )
            await self._check(answer, f"the model store refused {model.name}")

    async def holds(self, record: Installed) -> bool:
        """Whether the firmware store and the world hold every part of the pack."""
        if record.flight_stamp is not None:
            firmware = await self.client.get(
                f"{self.firmware_url}/firmware/{record.flight_stamp}", timeout=10
            )
            if firmware.status_code != 200:
                return False
        if not record.wheels:
            return True
        world = await self.client.get(f"{self.world_url}/packs", timeout=10)
        if world.status_code != 200:
            return False
        held = {p["ref"]: p["wheels"] for p in world.json().get("packs", [])}
        wanted = {PurePosixPath(f).name: sha for f, sha in record.wheels.items()}
        return held.get(record.ref) == wanted

    async def forget(self, ref: str) -> None:
        """Drop a pack's wheels on the world."""
        answer = await self.client.delete(f"{self.world_url}/packs/{ref}", timeout=10)
        await self._check(answer, f"the world could not forget {ref}")
