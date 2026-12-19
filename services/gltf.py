"""glTF 2.0 to the OBJ, MTL and textures scryer reads, for the model store.

Axes: glTF is +Y up; a model built in body axes with +Z up and exported Y-up lands
in body axes, as glTF (x, y, z) -> body (x, -z, y). scryer mirrors an OBJ through
y = 0 as it loads it, so the OBJ holds body (x, -y, z) with each face's winding
reversed. Metal, roughness, normal and emissive maps go into the MTL's PBR fields.
"""

from __future__ import annotations

import base64
import json
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

#: Suffixes of the files a glTF model arrives as.
SOURCES = (".glb", ".gltf", ".bin")
#: (struct code, bytes) per accessor componentType.
COMPONENTS = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
#: Largest value of each normalized integer component type.
NORMALIZED = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}
WIDTHS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg"}
#: Extensions whose data this importer reads or can safely leave out.
UNDERSTOOD = {"KHR_materials_emissive_strength", "KHR_texture_transform", "KHR_materials_unlit"}
IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


class GltfError(ValueError):
    """A glTF the importer cannot turn into a model."""


@dataclass
class Converted:
    """The OBJ set made from a glTF, and what was left out on the way."""

    files: dict[str, bytes]
    obj: str
    warnings: list[str] = field(default_factory=list)


def _stem(name: str) -> str:
    """Return a file stem the model store accepts."""
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_") or "model"
    return stem if stem[0].isalnum() else f"m{stem}"


def _split_glb(data: bytes) -> tuple[dict[str, Any], bytes]:
    """Return a GLB's JSON and binary chunk."""
    if len(data) < 20 or data[:4] != b"glTF":
        raise GltfError("not a GLB file: the header lacks 'glTF'")
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise GltfError(f"glTF version {version}; only 2.0 is read")
    offset, document, binary = 12, None, b""
    while offset + 8 <= min(length, len(data)):
        size, kind = struct.unpack_from("<II", data, offset)
        chunk = data[offset + 8 : offset + 8 + size]
        if kind == 0x4E4F534A:
            document = json.loads(chunk.decode("utf-8"))
        elif kind == 0x004E4942 and not binary:
            binary = chunk
        offset += 8 + size
    if document is None:
        raise GltfError("the GLB has no JSON chunk")
    return document, binary


def _uri_bytes(uri: str, files: dict[str, bytes], what: str) -> bytes:
    """Return the bytes a buffer or image ``uri`` names: a data URI or a file of the set."""
    if uri.startswith("data:"):
        _, _, payload = uri.partition(",")
        return base64.b64decode(payload)
    uri = unquote(uri)
    if uri in files:
        return files[uri]
    flat = re.split(r"[\\/]", uri)[-1]
    hint = f"; upload it beside the .gltf and name it {flat}" if "/" in uri or "\\" in uri else ""
    raise GltfError(f"{what} names {uri}, which is not in the set{hint}")


class _Reader:
    """Typed access to one glTF document's buffers."""

    def __init__(self, doc: dict[str, Any], buffers: list[bytes]) -> None:
        """Read from ``doc`` with ``buffers`` loaded in its order."""
        self.doc = doc
        self.buffers = buffers

    def view(self, index: int) -> bytes:
        """Return a bufferView's bytes."""
        view = self.doc["bufferViews"][index]
        start = view.get("byteOffset", 0)
        return self.buffers[view["buffer"]][start : start + view["byteLength"]]

    def accessor(self, index: int) -> list[tuple[float, ...]]:
        """Return an accessor's elements as tuples, normalized integers scaled to 0..1."""
        acc = self.doc["accessors"][index]
        if "sparse" in acc:
            raise GltfError(f"accessor {index} is sparse, which this importer does not read")
        code, size = COMPONENTS[acc["componentType"]]
        width = WIDTHS[acc["type"]]
        count = acc["count"]
        if "bufferView" not in acc:
            return [(0.0,) * width] * count
        view = self.doc["bufferViews"][acc["bufferView"]]
        data = self.buffers[view["buffer"]]
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        element = size * width
        stride = view.get("byteStride") or element
        fmt = "<" + code * width
        if stride == element:
            values = list(struct.iter_unpack(fmt, data[start : start + element * count]))
        else:
            values = [struct.unpack_from(fmt, data, start + i * stride) for i in range(count)]
        if acc.get("normalized") and acc["componentType"] in NORMALIZED:
            top = NORMALIZED[acc["componentType"]]
            values = [tuple(max(v / top, -1.0) for v in row) for row in values]
        return values


def _multiply(a: list[float], b: list[float]) -> list[float]:
    """Return column-major ``a @ b``."""
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _local(node: dict[str, Any]) -> list[float]:
    """Return a node's column-major transform from ``matrix`` or T * R * S."""
    if "matrix" in node:
        return [float(v) for v in node["matrix"]]
    tx, ty, tz = node.get("translation", (0.0, 0.0, 0.0))
    x, y, z, w = node.get("rotation", (0.0, 0.0, 0.0, 1.0))
    sx, sy, sz = node.get("scale", (1.0, 1.0, 1.0))
    r = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]
    scale = (sx, sy, sz)
    out = [0.0] * 16
    for c in range(3):
        for row in range(3):
            out[c * 4 + row] = r[row][c] * scale[c]
    out[12:16] = [tx, ty, tz, 1.0]
    return out


def _normal_matrix(m: list[float]) -> tuple[list[list[float]], float]:
    """Return the inverse transpose of ``m``'s 3x3 part, row-major, and its determinant."""
    a = [[m[c * 4 + r] for c in range(3)] for r in range(3)]
    det = (
        a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
        - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
        + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0])
    )
    if abs(det) < 1e-30:
        return [[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]], det
    cof = [
        [
            (a[(r + 1) % 3][(c + 1) % 3] * a[(r + 2) % 3][(c + 2) % 3])
            - (a[(r + 1) % 3][(c + 2) % 3] * a[(r + 2) % 3][(c + 1) % 3])
            for c in range(3)
        ]
        for r in range(3)
    ]
    return [[cof[r][c] / det for c in range(3)] for r in range(3)], det


def _srgb(linear: float) -> float:
    """Encode one linear colour component as sRGB."""
    c = min(max(linear, 0.0), 1.0)
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _triangles(mode: int, indices: list[int]) -> list[tuple[int, int, int]]:
    """Return counter-clockwise triangles for a primitive's ``mode``."""
    if mode == 4:
        return [tuple(indices[i : i + 3]) for i in range(0, len(indices) - 2, 3)]  # type: ignore[misc]
    if mode == 5:
        return [
            (indices[i], indices[i + 1], indices[i + 2])
            if i % 2 == 0
            else (indices[i + 1], indices[i], indices[i + 2])
            for i in range(len(indices) - 2)
        ]
    return [(indices[0], indices[i], indices[i + 1]) for i in range(1, len(indices) - 1)]


class _Writer:
    """The OBJ and MTL text and the textures of one conversion."""

    def __init__(self, reader: _Reader, files: dict[str, bytes], stem: str) -> None:
        """Write for ``reader``'s document; ``files`` is the uploaded set."""
        self.reader = reader
        self.doc = reader.doc
        self.files = files
        self.stem = stem
        self.obj = [f"mtllib {stem}.mtl"]
        self.mtl: list[str] = []
        self.textures: dict[str, bytes] = {}
        self.image_names: dict[int, str] = {}
        self.materials: dict[int, str] = {}
        self.vertices = 0
        self.warnings: list[str] = []

    def warn(self, message: str) -> None:
        """Keep ``message`` once."""
        if message not in self.warnings:
            self.warnings.append(message)

    def image(self, texture: dict[str, Any] | None, slot: str) -> str | None:
        """Return the file name of the image a textureInfo names, writing it out once."""
        if not texture:
            return None
        if texture.get("texCoord", 0):
            self.warn(
                f"{slot} reads texture coordinates set {texture['texCoord']}; only set 0 is read"
            )
        if "KHR_texture_transform" in texture.get("extensions", {}):
            self.warn(f"{slot} has a KHR_texture_transform, which is not applied")
        source = self.doc["textures"][texture["index"]].get("source")
        if source is None:
            self.warn(f"{slot} names a texture with no PNG or JPEG source; it is left out")
            return None
        if source in self.image_names:
            return self.image_names[source]
        image = self.doc["images"][source]
        if "bufferView" in image:
            suffix = IMAGE_TYPES.get(image.get("mimeType", ""))
            if suffix is None:
                self.warn(f"image {source} is {image.get('mimeType')}; only PNG and JPEG are read")
                return None
            name = f"{self.stem}_image{source}{suffix}"
            self.textures[name] = self.reader.view(image["bufferView"])
        elif image.get("uri", "").startswith("data:"):
            kind = image["uri"][5:].split(";", 1)[0]
            suffix = IMAGE_TYPES.get(kind)
            if suffix is None:
                self.warn(f"image {source} is {kind}; only PNG and JPEG are read")
                return None
            name = f"{self.stem}_image{source}{suffix}"
            self.textures[name] = _uri_bytes(image["uri"], self.files, f"image {source}")
        else:
            uri = unquote(image.get("uri", ""))
            _uri_bytes(uri, self.files, f"image {source}")
            if Path(uri).suffix.lower() not in (".png", ".jpg", ".jpeg"):
                self.warn(f"image {uri} is not PNG or JPEG; it is left out")
                return None
            name = uri
        self.image_names[source] = name
        return name

    def material(self, index: int | None) -> str:
        """Return the MTL name for a glTF material, writing its MTL entry once."""
        key = -1 if index is None else index
        if key in self.materials:
            return self.materials[key]
        if index is None:
            name = "default"
            self.mtl += [
                f"newmtl {name}",
                "Kd 1.000000 1.000000 1.000000",
                "Pr 1.000000",
                "Pm 1.000000",
                "",
            ]
            self.materials[key] = name
            return name
        material = self.doc["materials"][index]
        name = f"m{index}_" + re.sub(r"[^A-Za-z0-9_-]+", "_", material.get("name", "")).strip("_")
        name = name.rstrip("_")
        pbr = material.get("pbrMetallicRoughness", {})
        r, g, b, a = pbr.get("baseColorFactor", (1.0, 1.0, 1.0, 1.0))
        lines = [f"newmtl {name}", "Kd " + " ".join(f"{_srgb(c):.6f}" for c in (r, g, b))]
        if a < 1.0:
            lines.append(f"d {a:.6f}")
        base = self.image(pbr.get("baseColorTexture"), f"material {name} base colour")
        if base:
            lines.append(f"map_Kd {base}")
            if (r, g, b) != (1.0, 1.0, 1.0):
                self.warn(f"material {name} multiplies its base colour image by a factor")
        lines += [
            f"Pr {pbr.get('roughnessFactor', 1.0):.6f}",
            f"Pm {pbr.get('metallicFactor', 1.0):.6f}",
        ]
        orm = self.image(
            pbr.get("metallicRoughnessTexture"), f"material {name} metal and roughness"
        )
        if orm:
            # Roughness reads the image's green channel and metal its blue, as glTF packs them.
            lines += [f"map_Pr {orm}", f"map_Pm {orm}"]
        normal = self.image(material.get("normalTexture"), f"material {name} normal")
        if normal:
            lines.append(f"norm {normal}")
        emissive = material.get("emissiveFactor", (0.0, 0.0, 0.0))
        strength = material.get("extensions", {}).get("KHR_materials_emissive_strength", {})
        gain = strength.get("emissiveStrength", 1.0)
        if any(emissive):
            lines.append("Ke " + " ".join(f"{_srgb(c * gain):.6f}" for c in emissive))
        glow = self.image(material.get("emissiveTexture"), f"material {name} emissive")
        if glow:
            lines.append(f"map_Ke {glow}")
        if "occlusionTexture" in material:
            self.warn(f"material {name}'s occlusion map is left out")
        if material.get("alphaMode", "OPAQUE") != "OPAQUE":
            self.warn(f"material {name} is {material['alphaMode']}; scryer draws it opaque")
        self.mtl += [*lines, ""]
        self.materials[key] = name
        return name

    def mesh(self, index: int, world: list[float], label: str) -> None:
        """Write every primitive of a mesh placed by ``world``."""
        normals_to, det = _normal_matrix(world)
        for primitive in self.doc["meshes"][index].get("primitives", []):
            mode = primitive.get("mode", 4)
            if mode not in (4, 5, 6):
                self.warn(f"{label} has points or lines, which are not drawn")
                continue
            attributes = primitive.get("attributes", {})
            if "POSITION" not in attributes:
                continue
            positions = self.reader.accessor(attributes["POSITION"])
            normals = self.reader.accessor(attributes["NORMAL"]) if "NORMAL" in attributes else None
            uvs = (
                self.reader.accessor(attributes["TEXCOORD_0"])
                if "TEXCOORD_0" in attributes
                else None
            )
            if "indices" in primitive:
                indices = [int(row[0]) for row in self.reader.accessor(primitive["indices"])]
            else:
                indices = list(range(len(positions)))
            self.obj.append(f"usemtl {self.material(primitive.get('material'))}")
            base = self.vertices + 1
            for x, y, z in (p[:3] for p in positions):
                wx = world[0] * x + world[4] * y + world[8] * z + world[12]
                wy = world[1] * x + world[5] * y + world[9] * z + world[13]
                wz = world[2] * x + world[6] * y + world[10] * z + world[14]
                # glTF (x, y, z) is body (x, -z, y); the OBJ holds body mirrored through y = 0.
                self.obj.append(f"v {wx:.6g} {wz:.6g} {wy:.6g}")
            if uvs is not None:
                self.obj += [f"vt {u:.6g} {1.0 - v:.6g}" for u, v in (t[:2] for t in uvs)]
            if normals is not None:
                for x, y, z in (n[:3] for n in normals):
                    nx, ny, nz = (row[0] * x + row[1] * y + row[2] * z for row in normals_to)
                    length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                    self.obj.append(f"vn {nx / length:.6g} {nz / length:.6g} {ny / length:.6g}")
            self.vertices += len(positions)
            uv = uvs is not None
            normal = normals is not None
            for a, b, c in _triangles(mode, indices):
                # Mirroring reverses the winding, and a mirroring node transform reverses it back.
                order = (a, b, c) if det < 0 else (a, c, b)
                self.obj.append("f " + " ".join(self.corner(base + i, uv, normal) for i in order))

    @staticmethod
    def corner(index: int, uv: bool, normal: bool) -> str:
        """Return one OBJ face corner."""
        if uv and normal:
            return f"{index}/{index}/{index}"
        if normal:
            return f"{index}//{index}"
        return f"{index}/{index}" if uv else str(index)

    def node(self, index: int, parent: list[float], seen: set[int]) -> None:
        """Write a node's mesh and its children's."""
        if index in seen:
            raise GltfError(f"node {index} is its own ancestor")
        seen = seen | {index}
        node = self.doc["nodes"][index]
        world = _multiply(parent, _local(node))
        if "skin" in node:
            self.warn("skinned meshes are drawn in their rest pose")
        if "mesh" in node:
            label = node.get("name") or f"node{index}"
            self.obj.append("o " + re.sub(r"\s+", "_", label))
            self.mesh(node["mesh"], world, label)
        for child in node.get("children", []):
            self.node(child, world, seen)


def _document(files: dict[str, bytes]) -> tuple[str, dict[str, Any], list[bytes]]:
    """Return the source file's name, its JSON and its buffers."""
    sources = sorted(n for n in files if n.lower().endswith((".glb", ".gltf")))
    if len(sources) != 1:
        raise GltfError(f"a glTF model is one .glb or .gltf file; the set has {len(sources)}")
    name = sources[0]
    binary = b""
    if name.lower().endswith(".glb"):
        doc, binary = _split_glb(files[name])
    else:
        try:
            doc = json.loads(files[name].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise GltfError(f"{name} is not glTF JSON: {exc}") from exc
    version = str(doc.get("asset", {}).get("version", ""))
    if not version.startswith("2."):
        raise GltfError(f"{name} is glTF {version or 'of no version'}; only 2.0 is read")
    required = set(doc.get("extensionsRequired", [])) - UNDERSTOOD
    if required:
        raise GltfError(
            f"{name} needs {', '.join(sorted(required))}; export it without mesh compression"
            " or texture formats other than PNG and JPEG"
        )
    buffers = []
    for i, buffer in enumerate(doc.get("buffers", [])):
        if "uri" in buffer:
            buffers.append(_uri_bytes(buffer["uri"], files, f"buffer {i}"))
        elif i == 0 and binary:
            buffers.append(binary)
        else:
            raise GltfError(f"buffer {i} has no data")
    return name, doc, buffers


def convert(files: dict[str, bytes]) -> Converted:
    """Turn the glTF in ``files`` into an OBJ set; the glTF's own files stay in it."""
    name, doc, buffers = _document(files)
    stem = _stem(name)
    writer = _Writer(_Reader(doc, buffers), files, stem)
    scenes = doc.get("scenes", [])
    if scenes:
        roots = scenes[doc.get("scene", 0)].get("nodes", [])
    else:
        children = {c for node in doc.get("nodes", []) for c in node.get("children", [])}
        roots = [i for i in range(len(doc.get("nodes", []))) if i not in children]
    try:
        for root in roots:
            writer.node(root, IDENTITY, set())
    except (KeyError, IndexError, struct.error) as exc:
        raise GltfError(
            f"{name} refers to data it does not hold ({type(exc).__name__}: {exc})"
        ) from exc
    if writer.vertices == 0:
        raise GltfError(f"{name} draws no triangles in its scene")
    if doc.get("animations"):
        writer.warn(f"{name} has animations; the model is drawn as it stands at rest")
    obj, mtl = f"{stem}.obj", f"{stem}.mtl"
    if obj in files or mtl in files:
        raise GltfError(f"the set already has {obj} or {mtl}; upload the glTF on its own")
    out = dict(files)
    out[obj] = ("\n".join(writer.obj) + "\n").encode()
    out[mtl] = ("\n".join(writer.mtl) + "\n").encode()
    out.update(writer.textures)
    return Converted(out, obj, writer.warnings)
