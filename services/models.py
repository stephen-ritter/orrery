"""The spacecraft model store: uploaded OBJ sets, checked and kept by content hash.

A set is one ``.obj`` with the ``.mtl`` files and textures it names, all flat in one
directory, because scryer resolves ``mtllib`` and ``map_Kd`` beside the ``.obj``. Sets
are immutable under ``sets/<sha256>``; ``library.json`` maps names to them.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

from services import gltf
from services.agent import HttpError

#: A model name as a scenario's ``model_key`` gives it; scryer matches names lower-cased.
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
#: A file name in a set: flat, and free of spaces that ``mtllib`` would split.
FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
#: scryer refuses a mesh file larger than this.
MAX_BYTES = 64 * 1024 * 1024
#: Keys scryer draws from its own geometry, with no file: its satellites and primitives.
BUILTIN = ("bsksat", "6usat", "3usat", "cube", "cylinder", "sphere")
TEXTURES = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}
EXTENSIONS = {".obj", ".mtl", *TEXTURES, *gltf.SOURCES}
#: MTL statements whose last word names a texture file.
MAPS = (
    "map_kd",
    "map_ka",
    "map_ks",
    "map_ns",
    "map_d",
    "map_bump",
    "bump",
    "disp",
    "decal",
    "norm",
    "map_pr",
    "map_pm",
    "map_ke",
)
#: Widest a model may be, in metres, before the summary warns of a unit mistake.
WIDEST_M = 1000.0
#: Narrowest a model may be, in metres, before the summary warns of a unit mistake.
NARROWEST_M = 0.01


@dataclass
class Check:
    """What checking a set found: refusals, warnings and the summary of what parsed."""

    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


def _words(text: str) -> list[list[str]]:
    """Return each non-comment line of an OBJ or MTL file split into words."""
    rows = []
    for line in text.splitlines():
        words = line.split("#", 1)[0].split()
        if words:
            rows.append(words)
    return rows


def _reference(owner: str, directive: str, name: str, files: dict[str, bytes]) -> str | None:
    """Return why ``name``, as ``owner``'s ``directive`` writes it, names no file of the set."""
    if name in files:
        return None
    if "/" in name or "\\" in name or name.startswith(".."):
        flat = re.split(r"[\\/]", name)[-1]
        hint = f"; write it as {flat}" if flat in files else ""
        return f"{owner}: {directive} {name} is a path, and the set is one flat directory{hint}"
    return f"{owner}: {directive} names {name}, which is not in the set"


def _check_obj(name: str, data: bytes, files: dict[str, bytes], check: Check) -> list[str]:
    """Check the OBJ's geometry and references; return the MTL files it names."""
    vertices: list[tuple[float, float, float]] = []
    faces = triangles = 0
    libraries: list[str] = []
    for number, words in enumerate(_words(data.decode("utf-8", "replace")), 1):
        if words[0] == "v":
            try:
                xyz = tuple(float(w) for w in words[1:4])
            except ValueError:
                check.problems.append(f"{name} line {number}: a vertex that is not three numbers")
                continue
            if len(xyz) != 3 or not all(math.isfinite(c) for c in xyz):
                check.problems.append(f"{name} line {number}: a vertex that is not three numbers")
                continue
            vertices.append(xyz)  # type: ignore[arg-type]
        elif words[0] == "f":
            corners = words[1:]
            if len(corners) < 3:
                check.problems.append(f"{name} line {number}: a face with fewer than 3 corners")
                continue
            for corner in corners:
                index = corner.split("/", 1)[0]
                try:
                    i = int(index)
                except ValueError:
                    check.problems.append(f"{name} line {number}: face corner {corner!r}")
                    break
                count = len(vertices)
                if not (1 <= i <= count or -count <= i <= -1):
                    check.problems.append(
                        f"{name} line {number}: face names vertex {i} of {count} so far"
                    )
                    break
            faces += 1
            triangles += len(corners) - 2
        elif words[0] == "mtllib":
            libraries.extend(words[1:])
    if not faces:
        check.problems.append(f"{name} has no faces")
    named = []
    for library in libraries:
        why = _reference(name, "mtllib", library, files)
        if why:
            check.problems.append(why)
        else:
            named.append(library)
    if vertices:
        low = [min(v[i] for v in vertices) for i in range(3)]
        high = [max(v[i] for v in vertices) for i in range(3)]
        size = [h - lo for lo, h in zip(low, high, strict=True)]
        widest = max(size)
        check.summary.update(
            vertices=len(vertices),
            faces=faces,
            triangles=triangles,
            bounds_m={"min": low, "max": high},
            size_m=size,
        )
        if widest > WIDEST_M:
            check.warnings.append(
                f"{name} is {widest:.0f} m across; scryer reads metres, so an export in"
                " millimetres or centimetres draws that large"
            )
        elif widest < NARROWEST_M:
            check.warnings.append(f"{name} is {widest * 1000:.1f} mm across; scryer reads metres")
    return named


def _check_mtl(name: str, data: bytes, files: dict[str, bytes], check: Check) -> list[str]:
    """Check the MTL's texture references; return the textures it names."""
    named = []
    for words in _words(data.decode("utf-8", "replace")):
        directive = words[0].lower()
        if directive not in MAPS or len(words) < 2:
            continue
        why = _reference(name, words[0], words[-1], files)
        if why is None:
            named.append(words[-1])
        elif directive == "map_kd":
            check.problems.append(why)
        else:
            check.warnings.append(f"{why}; that map is not drawn")
    return named


def check_set(files: dict[str, bytes]) -> Check:
    """Check one model's files for scryer: one OBJ, flat references, sane geometry.

    A set holding a glTF is converted first: the OBJ, MTL and textures made from it are
    added to ``files``, and the glTF's own files stay.
    """
    check = Check()
    source = next((n for n in sorted(files) if n.lower().endswith((".glb", ".gltf"))), None)
    if source is not None:
        try:
            converted = gltf.convert(files)
        except gltf.GltfError as exc:
            check.problems.append(str(exc))
            return check
        files.update(converted.files)
        check.warnings += converted.warnings
        check.summary["source"] = source
    total = sum(len(data) for data in files.values())
    drawn = sum(
        len(data) for name, data in files.items() if not name.lower().endswith(gltf.SOURCES)
    )
    if drawn > MAX_BYTES:
        check.problems.append(f"the model is {drawn} bytes; the most scryer reads is {MAX_BYTES}")
    for name in files:
        suffix = Path(name).suffix.lower()
        if not FILE.match(name):
            check.problems.append(f"{name!r}: name files with letters, digits, '.', '_' and '-'")
        elif suffix not in EXTENSIONS:
            check.problems.append(
                f"{name}: a model is .obj, .mtl, .png and .jpg files, or a .glb or .gltf"
            )
        elif suffix in TEXTURES and not files[name].startswith(TEXTURES[suffix]):
            check.problems.append(f"{name} is not a {suffix[1:].upper()} image")
    objs = sorted(n for n in files if n.lower().endswith(".obj"))
    if len(objs) != 1:
        check.problems.append(f"a model is one .obj file; the set has {len(objs)}")
        return check
    obj = objs[0]
    used = {obj}
    for library in _check_obj(obj, files[obj], files, check):
        used.add(library)
        if library.lower().endswith(".mtl"):
            used.update(_check_mtl(library, files[library], files, check))
    if source is not None:
        used |= {n for n in files if n.lower().endswith(gltf.SOURCES)}
    for unused in sorted(set(files) - used):
        check.warnings.append(f"{unused} is named by no file of the set and is not drawn")
    check.summary.update(
        obj=obj,
        files={n: len(files[n]) for n in sorted(files)},
        bytes=total,
        textures=sorted(n for n in used if Path(n).suffix.lower() in TEXTURES),
    )
    return check


def set_digest(files: dict[str, bytes]) -> str:
    """Return the set's content hash: over each file's name and sha256, in name order."""
    lines = [f"{n}\t{hashlib.sha256(files[n]).hexdigest()}\n" for n in sorted(files)]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def decode_upload(body: dict[str, Any]) -> dict[str, bytes]:
    """Return the files of an upload body ``{"files": {name: base64}}``, refusing others."""
    raw = body.get("files")
    if not isinstance(raw, dict) or not raw:
        raise HttpError(HTTPStatus.BAD_REQUEST, 'body must be {"files": {name: base64}}')
    files = {}
    for name, text in raw.items():
        if not isinstance(text, str):
            raise HttpError(HTTPStatus.BAD_REQUEST, f"{name}: content must be base64 text")
        try:
            files[str(name)] = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"{name}: content is not base64") from exc
    return files


def _manifest_models(assets: Path) -> dict[str, str]:
    """Return the OBJ entries of ``assets/MANIFEST`` as name to file."""
    manifest = assets / "MANIFEST"
    if not manifest.is_file():
        return {}
    found = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        fields = line.split("\t")
        if line.startswith("#") or len(fields) < 3:
            continue
        if fields[1].lower().endswith(".obj"):
            found[fields[0].lower()] = fields[1]
    return found


def _set_files(directory: Path, obj: str) -> dict[str, bytes]:
    """Return ``obj`` and the files it names in ``directory``, read as a set."""
    files: dict[str, bytes] = {}
    pending = [obj]
    while pending:
        name = pending.pop()
        path = directory / name
        if name in files or "/" in name or not path.is_file():
            continue
        files[name] = path.read_bytes()
        suffix = path.suffix.lower()
        if suffix in (".obj", ".mtl"):
            for words in _words(files[name].decode("utf-8", "replace")):
                if suffix == ".obj" and words[0] == "mtllib":
                    pending.extend(words[1:])
                elif suffix == ".mtl" and words[0].lower() in MAPS and len(words) > 1:
                    pending.append(words[-1])
    return files


@dataclass(frozen=True)
class Resolved:
    """Where a run finds one model: an uploaded set, an image asset, or scryer's own."""

    name: str
    library: str
    sha256: str
    directory: Path | None = None
    obj: str = ""

    def record(self) -> dict[str, str]:
        """Return what the flight record keeps of the model."""
        return {"library": self.library, "sha256": self.sha256}


class ModelStore:
    """Uploaded models under ``root``, beside the examples in the image's assets."""

    def __init__(self, root: Path, assets: Path) -> None:
        """Keep sets and the library under ``root``; read examples from ``assets``."""
        self.root = root
        self.assets = assets
        self.lock = threading.Lock()

    @property
    def _library_path(self) -> Path:
        return self.root / "library.json"

    def _library(self) -> dict[str, dict[str, Any]]:
        path = self._library_path
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_library(self, library: dict[str, dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=self.root, suffix=".tmp", delete=False, encoding="utf-8"
        ) as out:
            json.dump(library, out, indent=2, sort_keys=True)
        os.replace(out.name, self._library_path)

    def _examples(self) -> dict[str, str]:
        return _manifest_models(self.assets)

    def _example(self, name: str, obj: str) -> dict[str, Any]:
        files = _set_files(self.assets, obj)
        check = check_set(files)
        return {
            "name": name,
            "library": "examples",
            "writable": False,
            "sha256": set_digest(files),
            "summary": check.summary,
            "warnings": check.warnings,
        }

    def entries(self) -> list[dict[str, Any]]:
        """Return every model a scenario may name: uploads, examples, then scryer's own."""
        with self.lock:
            library = self._library()
        mine = [{"name": n, **library[n]} for n in sorted(library)]
        examples = [self._example(n, f) for n, f in sorted(self._examples().items())]
        builtin = [
            {"name": n, "library": "builtin", "writable": False, "sha256": "", "summary": {}}
            for n in BUILTIN
        ]
        return mine + examples + builtin

    def get(self, name: str) -> dict[str, Any]:
        """Return one model's description, refusing with 404 when there is none."""
        for model in self.entries():
            if model["name"] == name.lower():
                return model
        raise HttpError(HTTPStatus.NOT_FOUND, f"no model named {name!r}")

    def file(self, name: str, file: str) -> Path:
        """Return the path of one file of a model's set, for a preview."""
        model = self.get(name)
        if model["library"] == "mine":
            directory = self.root / "sets" / model["sha256"]
        elif model["library"] == "examples":
            directory = self.assets
        else:
            raise HttpError(HTTPStatus.NOT_FOUND, f"{name} is drawn by scryer and has no files")
        if file not in model["summary"].get("files", {}):
            raise HttpError(HTTPStatus.NOT_FOUND, f"{name} has no file {file!r}")
        return directory / file

    def put(self, name: str, files: dict[str, bytes]) -> dict[str, Any]:
        """Check and store a set under ``name``, replacing any upload of that name."""
        if not NAME.match(name):
            raise HttpError(
                HTTPStatus.BAD_REQUEST,
                f"{name!r}: a model name is lower-case letters, digits, '_' and '-',"
                " starting with a letter",
            )
        if name in BUILTIN or name in self._examples():
            raise HttpError(HTTPStatus.CONFLICT, f"{name} is a built-in model; pick another name")
        check = check_set(files)
        if check.problems:
            raise HttpError(HTTPStatus.UNPROCESSABLE_ENTITY, "; ".join(check.problems))
        digest = set_digest(files)
        target = self.root / "sets" / digest
        with self.lock:
            if not target.is_dir():
                self.root.mkdir(parents=True, exist_ok=True)
                staging = Path(tempfile.mkdtemp(dir=self.root, prefix=".set-"))
                for file, data in files.items():
                    (staging / file).write_bytes(data)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staging, target)
            library = self._library()
            library[name] = {
                "library": "mine",
                "writable": True,
                "sha256": digest,
                "uploaded": time.time(),
                "summary": check.summary,
                "warnings": check.warnings,
            }
            self._write_library(library)
            self._collect(library)
        return {"name": name, **library[name]}

    def delete(self, name: str) -> None:
        """Remove an upload; examples and scryer's own models are refused."""
        with self.lock:
            library = self._library()
            if name not in library:
                if name in BUILTIN or name in self._examples():
                    raise HttpError(HTTPStatus.CONFLICT, f"{name} is built in and stays")
                raise HttpError(HTTPStatus.NOT_FOUND, f"no model named {name!r}")
            del library[name]
            self._write_library(library)
            self._collect(library)

    def _collect(self, library: dict[str, dict[str, Any]]) -> None:
        """Remove sets no name points at; runs copy theirs, so none is in use."""
        sets = self.root / "sets"
        if not sets.is_dir():
            return
        kept = {entry["sha256"] for entry in library.values()}
        for directory in sets.iterdir():
            if directory.name not in kept:
                shutil.rmtree(directory, ignore_errors=True)

    def resolve(self, names: list[str]) -> list[Resolved]:
        """Return where each named model comes from, refusing with 422 a name none has."""
        with self.lock:
            library = self._library()
        examples = self._examples()
        found, missing = [], []
        for raw in dict.fromkeys(n.lower() for n in names if n):
            if raw in library:
                entry = library[raw]
                found.append(
                    Resolved(
                        raw,
                        "mine",
                        entry["sha256"],
                        self.root / "sets" / entry["sha256"],
                        entry["summary"]["obj"],
                    )
                )
            elif raw in examples:
                files = _set_files(self.assets, examples[raw])
                found.append(Resolved(raw, "examples", set_digest(files)))
            elif raw in BUILTIN:
                found.append(Resolved(raw, "builtin", ""))
            else:
                missing.append(raw)
        if missing:
            raise HttpError(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                "no model named " + ", ".join(missing) + " in the model store; upload it first",
            )
        return found


def build_assets(base: Path, target: Path, uploads: list[Resolved]) -> Path:
    """Lay out a run's assets: ``base`` linked in, each upload copied under ``models/``."""
    target.mkdir(parents=True)
    for entry in base.iterdir():
        if entry.name != "MANIFEST":
            (target / entry.name).symlink_to(entry.resolve())
    lines = []
    manifest = base / "MANIFEST"
    if manifest.is_file():
        lines.append(manifest.read_text(encoding="utf-8").rstrip("\n"))
    for model in uploads:
        assert model.directory is not None
        directory = target / "models" / model.name
        shutil.copytree(model.directory, directory)
        digest = hashlib.sha256((directory / model.obj).read_bytes()).hexdigest()
        lines.append(f"{model.name}\tmodels/{model.name}/{model.obj}\t{digest}\t-\tuploaded\t-")
    (target / "MANIFEST").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target
