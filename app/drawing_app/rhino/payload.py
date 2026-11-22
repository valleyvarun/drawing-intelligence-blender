"""Rhino live-sync messages decoded into arrays, without Blender.

The Rhino plug-in (rhino/ at the repository root) sends `rhino_sync` requests over the application's
bridge. A request carries meshes, the objects that use them, and the ids of what went away:

    session        one per press of the plug-in's play button
    begin, end     the first and last request of a full sync; what is not sent again in between is removed
    commit         the last request of one change in Rhino: it becomes one undo step
    close          the plug-in stopped syncing
    source         the Rhino document's name
    meshes         [{key, hash, v, n, f, e, slots, colors}]
    objects        [{id, hash, name, layer, mesh, matrix, colors}]
    remove         [object id], remove_meshes [mesh key]

`v` and `n` are float32 x, y, z triples (positions in metres, vertex normals), `f` int32 triangles, `e` int32
vertex pairs for curves and edges, and `slots` one uint16 colour index per triangle; each is base64 of
little-endian values. Colours are sRGB [r, g, b, alpha] from 0 to 1. A matrix is 16 numbers in row order,
with its translation in metres. `hash` identifies the content: the application reports what no longer
matches it (see scene.py).
"""

from __future__ import annotations

import base64
import binascii
import math
from dataclasses import dataclass
from importlib import import_module
from typing import Any

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

JsonObject = dict[str, object]
Rgba = tuple[float, float, float, float]


class PayloadError(ValueError):
    """A sync request that cannot be used; the plug-in is told and stops."""


@dataclass(frozen=True)
class MeshData:
    key: str
    digest: str
    # Arrays: float32 (n, 3) positions in metres, float32 (n, 3) normals or None, int32 (t, 3), int32 (e, 2),
    # and one material slot per triangle or None.
    vertices: Any
    normals: Any
    triangles: Any
    edges: Any
    slots: Any
    # One colour per material slot; empty when the objects using the mesh bring their own.
    colors: tuple[Rgba, ...]


@dataclass(frozen=True)
class ObjectData:
    id: str
    digest: str
    name: str
    # Rhino's layer path, parts joined by "::".
    layer: str
    mesh: str
    # Row-major 4 x 4 with a translation in metres, or None where the mesh is already in place.
    matrix: tuple[float, ...] | None
    colors: tuple[Rgba, ...]


@dataclass(frozen=True)
class Batch:
    session: str
    begin: bool
    end: bool
    commit: bool
    close: bool
    source: str
    meshes: tuple[MeshData, ...]
    objects: tuple[ObjectData, ...]
    remove: tuple[str, ...]
    remove_meshes: tuple[str, ...]


def _text(value: object, label: str, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value):
        raise PayloadError(f"{label} must be text")
    return value


def _items(value: object, label: str) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PayloadError(f"{label} must be a list")
    return value


def _names(value: object, label: str) -> tuple[str, ...]:
    names: list[str] = []
    entry: object
    for entry in _items(value, label):
        names.append(_text(entry, label, required=True))
    return tuple(names)


def _array(value: object, dtype: str, width: int, label: str) -> Any:
    """Rows of `width` little-endian values from base64 text; no rows for a missing entry."""
    if value is None or value == "":
        return np.zeros((0, width), dtype=dtype)
    if not isinstance(value, str):
        raise PayloadError(f"{label} must be base64 text")
    try:
        raw: bytes = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise PayloadError(f"{label} is not valid base64") from error
    if len(raw) % (int(np.dtype(dtype).itemsize) * width):
        raise PayloadError(f"{label} has an incomplete row")
    return np.frombuffer(raw, dtype=dtype).reshape(-1, width)


def _color(value: object, label: str) -> Rgba:
    if not isinstance(value, list) or len(value) != 4:
        raise PayloadError(f"{label} must be [r, g, b, alpha]")
    channels: list[float] = []
    channel: object
    for channel in value:
        if isinstance(channel, bool) or not isinstance(channel, (int, float)) or not math.isfinite(channel):
            raise PayloadError(f"{label} must hold numbers")
        channels.append(max(0.0, min(1.0, float(channel))))
    return channels[0], channels[1], channels[2], channels[3]


def _colors(value: object, label: str) -> tuple[Rgba, ...]:
    colors: list[Rgba] = []
    entry: object
    for entry in _items(value, label):
        colors.append(_color(entry, label))
    return tuple(colors)


def _indices(value: object, width: int, count: int, label: str) -> Any:
    rows: Any = _array(value, "<i4", width, label)
    if len(rows) and (int(rows.min()) < 0 or int(rows.max()) >= count):
        raise PayloadError(f"{label} refers to a vertex the mesh does not have")
    return rows


def _mesh(value: object) -> MeshData:
    if not isinstance(value, dict):
        raise PayloadError("meshes must hold objects")
    key: str = _text(value.get("key"), "mesh key", required=True)
    label: str = f"mesh {key}"
    vertices: Any = _array(value.get("v"), "<f4", 3, f"{label} vertices")
    if not bool(np.isfinite(vertices).all()):
        raise PayloadError(f"{label} has a vertex that is not a finite number")
    count: int = len(vertices)
    normals: Any = _array(value.get("n"), "<f4", 3, f"{label} normals")
    if len(normals) != count or not count or not bool(np.isfinite(normals).all()):
        normals = None
    triangles: Any = _indices(value.get("f"), 3, count, f"{label} triangles")
    colors: tuple[Rgba, ...] = _colors(value.get("colors"), f"{label} colours")
    slots: Any = _array(value.get("slots"), "<u2", 1, f"{label} slots").reshape(-1)
    if len(slots) != len(triangles) or not len(slots):
        slots = None
    # A triangle that names a vertex twice has no area, and Blender does not accept it as a face.
    whole: Any = (
        (triangles[:, 0] != triangles[:, 1])
        & (triangles[:, 1] != triangles[:, 2])
        & (triangles[:, 0] != triangles[:, 2])
    )
    if not bool(whole.all()):
        triangles = triangles[whole]
        slots = slots[whole] if slots is not None else None
    if slots is not None:
        # Every slot must name one of the colours.
        slots = np.minimum(slots, max(len(colors) - 1, 0))
    edges: Any = _indices(value.get("e"), 2, count, f"{label} edges")
    edges = edges[edges[:, 0] != edges[:, 1]]
    return MeshData(key, _text(value.get("hash"), f"{label} hash"), vertices, normals, triangles, edges, slots, colors)


def _matrix(value: object, label: str) -> tuple[float, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 16:
        raise PayloadError(f"{label} must hold 16 numbers")
    numbers: list[float] = []
    number: object
    for number in value:
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            raise PayloadError(f"{label} must hold finite numbers")
        numbers.append(float(number))
    return tuple(numbers)


def _object(value: object) -> ObjectData:
    if not isinstance(value, dict):
        raise PayloadError("objects must hold objects")
    identifier: str = _text(value.get("id"), "object id", required=True)
    label: str = f"object {identifier}"
    return ObjectData(
        identifier,
        _text(value.get("hash"), f"{label} hash"),
        _text(value.get("name"), f"{label} name"),
        _text(value.get("layer"), f"{label} layer"),
        _text(value.get("mesh"), f"{label} mesh") or identifier,
        _matrix(value.get("matrix"), f"{label} matrix"),
        _colors(value.get("colors"), f"{label} colours"),
    )


def decode(params: JsonObject) -> Batch:
    """One `rhino_sync` request, checked: every index names a vertex and every number is finite."""
    meshes: list[MeshData] = []
    objects: list[ObjectData] = []
    entry: object
    for entry in _items(params.get("meshes"), "meshes"):
        meshes.append(_mesh(entry))
    for entry in _items(params.get("objects"), "objects"):
        objects.append(_object(entry))
    return Batch(
        session=_text(params.get("session"), "session", required=True),
        begin=params.get("begin") is True,
        end=params.get("end") is True,
        commit=params.get("commit") is True,
        close=params.get("close") is True,
        source=_text(params.get("source"), "source"),
        meshes=tuple(meshes),
        objects=tuple(objects),
        remove=_names(params.get("remove"), "remove"),
        remove_meshes=_names(params.get("remove_meshes"), "remove_meshes"),
    )
