"""Stroke meshes written from arrays, and a pipe kept light while it is drawn."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from ..core.blender import bpy
from ..core.state import Brush, Vec3
from .geometry import PipeCache, Sample, extend_pipe
from .mesh_arrays import MeshArrays, pipe_arrays

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

# Samples the stroke's own mesh may hold before the settled ones are parked.
TAIL: int = 256
# Spare objects made the first time a length is parked; later the number doubles when they run out.
SPARES: int = 16
# Marks an object that holds part of a pipe still being drawn.
PART: str = "drawing_live_part"


def _shade(mesh: Any, faces: int, smooth: bool) -> None:
    sharp: Any = mesh.attributes.get("sharp_face") or mesh.attributes.new("sharp_face", "BOOLEAN", "FACE")
    sharp.data.foreach_set("value", np.full(faces, not smooth, dtype=bool))


def upload_mesh(mesh: Any, arrays: MeshArrays, color: Vec3, smooth: bool) -> None:
    """Replace a stroke mesh's geometry, its ink, and the opacity level of each face.

    Whole arrays go into the mesh's attributes: Blender copies those at once, while its per-vertex and
    per-face properties take a call for each value.
    """
    vertices: int = len(arrays.alphas)
    faces: int = len(arrays.starts)
    mesh.clear_geometry()
    mesh.vertices.add(vertices)
    mesh.loops.add(len(arrays.corners))
    mesh.polygons.add(faces)
    attributes: Any = mesh.attributes
    if vertices:
        attributes["position"].data.foreach_set("vector", arrays.positions)
    if faces:
        mesh.polygons.foreach_set("loop_start", arrays.starts)
        attributes[".corner_vert"].data.foreach_set("value", arrays.corners)
        if not smooth:
            _shade(mesh, faces, smooth)
        mesh.update(calc_edges=True)
    ink: Any = mesh.color_attributes.get("Ink") or mesh.color_attributes.new(
        name="Ink", type="FLOAT_COLOR", domain="POINT"
    )
    rgba: Any = np.empty((vertices, 4), dtype=np.float32)
    rgba[:, :3] = color
    rgba[:, 3] = arrays.alphas
    ink.data.foreach_set("color", rgba.reshape(-1))
    if faces:
        # A face takes the material of its corners' mean opacity, one of sixteen levels.
        sizes: Any = np.diff(arrays.starts, append=len(arrays.corners))
        means: Any = np.add.reduceat(arrays.alphas[arrays.corners], arrays.starts) / np.maximum(sizes, 1)
        levels: Any = np.clip(np.rint(means * 15.0), 0, 15).astype(np.intc)
        slots: Any = attributes.get("material_index") or attributes.new("material_index", "INT", "FACE")
        slots.data.foreach_set("value", levels)
        if smooth:
            _shade(mesh, faces, smooth)
    mesh.update()


class LivePipe:
    """A pipe while it is drawn.

    Rebuilding the whole pipe on every frame gets slower as the stroke grows, and so does finding the surface
    under the pointer, because Blender indexes a changed mesh again before a ray can pass it. So the stroke's
    own object holds only its newest samples. Each settled length behind them is parked, once, in a spare
    object. Finishing writes the whole pipe into the stroke's object and removes the spares.
    """

    def __init__(self, scene: Any, obj: Any, brush: Brush) -> None:
        self._scene: Any = scene
        self._object: Any = obj
        self._brush: Brush = brush
        self._cache: PipeCache = PipeCache()
        # Spare objects; the first `_parked` of them hold a length of the pipe.
        self._spares: list[Any] = []
        self._parked: int = 0
        # The first sample in the stroke's own mesh; the parked length ends on the same ring.
        self._tail: int = 0

    def _write(self, mesh: Any, samples: list[Sample], first: int, last: int) -> None:
        shape: str = self._brush.shape
        upload_mesh(mesh, pipe_arrays(samples, shape, self._cache, first, last), self._brush.color, shape == "circle")

    def _spare(self) -> Any:
        """An empty object that looks like the stroke; rays and tools pass it by."""
        mesh: Any = bpy.data.meshes.new("Pipe Stroke Part")
        obj: Any = bpy.data.objects.new(mesh.name, mesh)
        material: Any
        for material in self._object.data.materials:
            mesh.materials.append(material)
        obj.color = self._object.color
        obj.show_wire = False
        obj.hide_select = True
        obj["drawing_preview"] = True
        obj["drawing_helper"] = True
        obj[PART] = True
        # Outside the drawing groups, so the Layers panel does not list it.
        self._scene.collection.objects.link(obj)
        return obj

    def _park(self, samples: list[Sample], end: int) -> None:
        """Move the stroke's own samples up to `end` into the next spare object."""
        if self._parked == len(self._spares):
            # Adding objects costs a scene rebuild, so they come in batches.
            _index: int
            for _index in range(max(SPARES, len(self._spares))):
                self._spares.append(self._spare())
        self._write(self._spares[self._parked].data, samples, self._tail, end)
        self._parked += 1
        self._tail = end

    def _remove_spares(self) -> None:
        obj: Any
        for obj in self._spares:
            try:
                mesh: Any = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                bpy.data.meshes.remove(mesh)
            except ReferenceError:
                # A file load already freed it.
                pass
        self._spares = []
        self._parked = 0
        self._tail = 0

    def update(self, samples: list[Sample]) -> None:
        """Show the stroke as it is now, rebuilding only its newest samples."""
        extend_pipe(samples, self._brush.shape, self._cache)
        if len(samples) - 1 < self._tail:
            # The stroke started over.
            self._remove_spares()
        # The last ring still turns with the next sample; the ones before it are settled.
        settled: int = len(samples) - 2
        if settled - self._tail >= TAIL:
            self._park(samples, settled)
        self._write(self._object.data, samples, self._tail, len(samples) - 1)

    def settle(self, samples: list[Sample]) -> None:
        """Write the whole pipe into the stroke's object and remove the spares; drawing may go on."""
        self._remove_spares()
        extend_pipe(samples, self._brush.shape, self._cache)
        self._write(self._object.data, samples, 0, len(samples) - 1)

    def cancel(self) -> None:
        """Remove the spares; the stroke's object is the caller's to remove."""
        self._remove_spares()
