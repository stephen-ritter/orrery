"""glTF uploads become the OBJ scryer reads: body axes, outward faces, materials kept."""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from services import gltf, models

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
#: A triangle facing glTF +Z (counter-clockwise seen from +Z).
TRIANGLE = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]


def _floats(rows: Sequence[Sequence[float]]) -> bytes:
    return b"".join(struct.pack(f"<{len(r)}f", *r) for r in rows)


def _doc(
    positions: list[tuple[float, float, float]],
    *,
    nodes: list[dict[str, Any]] | None = None,
    material: dict[str, Any] | None = None,
    uvs: list[tuple[float, float]] | None = None,
    mode: int = 4,
    image: bytes | None = None,
) -> tuple[dict[str, Any], bytes]:
    """A one-mesh glTF document and its binary buffer."""
    binary = _floats(positions)
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(binary)}]
    accessors = [{"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3"}]
    attributes = {"POSITION": 0}
    if uvs is not None:
        data = _floats(uvs)
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data)})
        accessors.append(
            {"bufferView": 1, "componentType": 5126, "count": len(uvs), "type": "VEC2"}
        )
        attributes["TEXCOORD_0"] = 1
        binary += data
    doc: dict[str, Any] = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": nodes or [{"mesh": 0, "name": "bus"}],
        "meshes": [{"primitives": [{"attributes": attributes, "mode": mode}]}],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }
    if material is not None:
        doc["materials"] = [material]
        doc["meshes"][0]["primitives"][0]["material"] = 0
    if image is not None:
        while len(binary) % 4:
            binary += b"\0"
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(image)})
        doc["images"] = [{"bufferView": len(views) - 1, "mimeType": "image/png"}]
        doc["textures"] = [{"source": 0}]
        binary += image
    doc["buffers"][0]["byteLength"] = len(binary)
    return doc, binary


def _glb(doc: dict[str, Any], binary: bytes) -> bytes:
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    body = struct.pack("<II", len(text), 0x4E4F534A) + text
    body += struct.pack("<II", len(binary), 0x004E4942) + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def _as_scryer_draws(converted: gltf.Converted) -> list[list[tuple[float, float, float]]]:
    """Each triangle in body axes, as scryer loads the OBJ: y mirrored, corners 2 and 3 swapped."""
    text = converted.files[converted.obj].decode()
    vertices = [
        tuple(float(w) for w in line.split()[1:4]) for line in text.splitlines() if line[:2] == "v "
    ]
    faces = []
    for line in text.splitlines():
        if line.startswith("f "):
            a, b, c = (vertices[int(w.split("/")[0]) - 1] for w in line.split()[1:])
            faces.append([(x, -y, z) for x, y, z in (a, c, b)])
    return faces


def _facing(face: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = face
    u, v = (bx - ax, by - ay, bz - az), (cx - ax, cy - ay, cz - az)
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def test_gltf_axes_land_in_body_axes() -> None:
    """A glTF point (x, y, z) draws at body (x, -z, y): +Y up becomes body +Z."""
    doc, binary = _doc([(1.0, 2.0, 3.0), (1.0, 2.0, 4.0), (2.0, 2.0, 3.0)])
    face = _as_scryer_draws(gltf.convert({"sat.glb": _glb(doc, binary)}))[0]
    assert set(face) == {(1.0, -3.0, 2.0), (1.0, -4.0, 2.0), (2.0, -3.0, 2.0)}


def test_a_face_keeps_facing_outward() -> None:
    """A face toward glTF +Z faces body -Y once scryer has loaded it."""
    doc, binary = _doc(TRIANGLE)
    face = _as_scryer_draws(gltf.convert({"sat.glb": _glb(doc, binary)}))[0]
    nx, ny, nz = _facing(face)
    assert ny < 0 and abs(nx) < 1e-9 and abs(nz) < 1e-9, (nx, ny, nz)


def test_a_mirroring_node_keeps_faces_outward() -> None:
    """A node scaled by -1 in x mirrors the geometry, and its face points outward."""
    doc, binary = _doc(TRIANGLE, nodes=[{"mesh": 0, "scale": [-1.0, 1.0, 1.0]}])
    face = _as_scryer_draws(gltf.convert({"sat.glb": _glb(doc, binary)}))[0]
    assert _facing(face)[1] < 0, "a mirrored face must face body -Y"


def test_node_transforms_compose_down_the_tree() -> None:
    """A child scaled by 2 under a parent moved 10 m along glTF +X lands at body x 10 to 12."""
    nodes = [
        {"children": [1], "translation": [10.0, 0.0, 0.0]},
        {"mesh": 0, "scale": [2.0, 2.0, 2.0]},
    ]
    doc, binary = _doc(TRIANGLE, nodes=nodes)
    face = _as_scryer_draws(gltf.convert({"sat.glb": _glb(doc, binary)}))[0]
    assert sorted(p[0] for p in face) == [10.0, 10.0, 12.0]
    assert sorted(p[2] for p in face) == [0.0, 0.0, 2.0], "glTF y 2 is body z 2"


STRIP = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 1.0, 0.0)]
FAN = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]


@pytest.mark.parametrize(("mode", "quad"), [(5, STRIP), (6, FAN)])
def test_strips_and_fans_become_outward_triangles(
    mode: int, quad: list[tuple[float, float, float]]
) -> None:
    """A square facing glTF +Z as a strip or a fan makes two triangles facing body -Y."""
    doc, binary = _doc(quad, mode=mode)
    faces = _as_scryer_draws(gltf.convert({"sat.glb": _glb(doc, binary)}))
    assert len(faces) == 2
    assert all(_facing(f)[1] < 0 for f in faces), [_facing(f) for f in faces]


def test_texture_coordinates_flip_to_the_obj_origin() -> None:
    """Texture v runs down the image in glTF and up it in OBJ."""
    doc, binary = _doc(TRIANGLE, uvs=[(0.0, 0.0), (1.0, 0.25), (0.0, 1.0)])
    text = gltf.convert({"sat.glb": _glb(doc, binary)}).files["sat.obj"].decode()
    assert [line for line in text.splitlines() if line.startswith("vt")] == [
        "vt 0 1",
        "vt 1 0.75",
        "vt 0 0",
    ]


def test_materials_carry_colour_metal_roughness_normal_and_emission() -> None:
    """A linear base colour is written as sRGB; each PBR map gets its MTL field."""
    material = {
        "name": "foil",
        "pbrMetallicRoughness": {
            "baseColorFactor": [0.5, 0.5, 0.5, 1.0],
            "baseColorTexture": {"index": 0},
            "metallicFactor": 0.8,
            "roughnessFactor": 0.3,
            "metallicRoughnessTexture": {"index": 0},
        },
        "normalTexture": {"index": 0},
        "emissiveFactor": [1.0, 0.0, 0.0],
    }
    doc, binary = _doc(TRIANGLE, material=material, uvs=[(0, 0), (1, 0), (0, 1)], image=PNG)
    converted = gltf.convert({"sat.glb": _glb(doc, binary)})
    mtl = converted.files["sat.mtl"].decode().splitlines()
    assert mtl[:2] == ["newmtl m0_foil", "Kd 0.735357 0.735357 0.735357"]
    assert {"map_Kd sat_image0.png", "Pr 0.300000", "Pm 0.800000"} <= set(mtl)
    assert {"map_Pr sat_image0.png", "map_Pm sat_image0.png", "norm sat_image0.png"} <= set(mtl)
    assert "Ke 1.000000 0.000000 0.000000" in mtl
    assert converted.files["sat_image0.png"] == PNG
    assert any("multiplies its base colour image" in w for w in converted.warnings)


def test_a_gltf_with_its_buffer_beside_it_converts() -> None:
    """A .gltf reads its .bin from the set; a buffer named by path names the fix."""
    doc, binary = _doc(TRIANGLE)
    doc["buffers"][0]["uri"] = "sat.bin"
    files = {"sat.gltf": json.dumps(doc).encode(), "sat.bin": binary}
    assert len(_as_scryer_draws(gltf.convert(files))) == 1
    doc["buffers"][0]["uri"] = "my%20sat.bin"
    assert (
        len(
            _as_scryer_draws(
                gltf.convert({"sat.gltf": json.dumps(doc).encode(), "my sat.bin": binary})
            )
        )
        == 1
    )
    doc["buffers"][0]["uri"] = "data/sat.bin"
    with pytest.raises(gltf.GltfError, match=r"upload it beside the \.gltf and name it sat\.bin"):
        gltf.convert({"sat.gltf": json.dumps(doc).encode(), "sat.bin": binary})


def test_a_gltf_with_an_embedded_buffer_converts() -> None:
    """A data URI buffer needs no other file."""
    doc, binary = _doc(TRIANGLE)
    doc["buffers"][0]["uri"] = "data:application/octet-stream;base64," + base64.b64encode(
        binary
    ).decode("ascii")
    assert len(_as_scryer_draws(gltf.convert({"sat.gltf": json.dumps(doc).encode()}))) == 1


def test_compressed_meshes_are_refused_with_the_fix() -> None:
    """A required extension the importer cannot read refuses the upload, saying why."""
    doc, binary = _doc(TRIANGLE)
    doc["extensionsRequired"] = ["KHR_draco_mesh_compression"]
    with pytest.raises(gltf.GltfError, match="KHR_draco_mesh_compression; export it without"):
        gltf.convert({"sat.glb": _glb(doc, binary)})


def test_the_store_keeps_the_gltf_beside_the_obj_made_from_it(tmp_path: Path) -> None:
    """An upload of one .glb is stored as its OBJ set plus the .glb, with no unused warning."""
    store = models.ModelStore(tmp_path / "models", tmp_path / "assets")
    doc, binary = _doc(TRIANGLE, material={"name": "hull"}, uvs=[(0, 0), (1, 0), (0, 1)])
    stored = store.put("my_sat", {"sat.glb": _glb(doc, binary)})
    assert stored["summary"]["obj"] == "sat.obj"
    assert stored["summary"]["source"] == "sat.glb"
    assert sorted(stored["summary"]["files"]) == ["sat.glb", "sat.mtl", "sat.obj"]
    assert stored["warnings"] == []
    assert store.file("my_sat", "sat.obj").read_text().startswith("mtllib sat.mtl")


def test_a_gltf_beside_an_obj_is_refused() -> None:
    """A set is one model: a .glb with an .obj of its own name is refused."""
    doc, binary = _doc(TRIANGLE)
    check = models.check_set({"sat.glb": _glb(doc, binary), "sat.obj": b"v 0 0 0\n"})
    assert any("upload the glTF on its own" in p for p in check.problems), check.problems
