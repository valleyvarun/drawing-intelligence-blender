"""Glue gun, a 3D Pipe method: a stroke drawn across two other pipes lies on the plane through them.

While it is drawn the stroke is only recorded, and shown as a flat line over the viewport. After release the
pipes it passed are looked for a few milliseconds at a time, so drawing and navigation go on meanwhile. Then
the stroke takes its place: on the plane through the first two pipes it passed or, when it passed fewer, on
the canvas where 3D Pipe would have drawn it. tools/glue_geometry.py holds the geometry.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Generator
from dataclasses import dataclass, field, replace
from importlib import import_module
from typing import Any

from ..core.blender import Vector, batch_for_shader, bpy, gpu
from ..core.state import AppState, Brush, Vec3, linear_to_srgb
from . import canvas
from .geometry import Sample, resample
from .glue_geometry import SLICE, Contact, Curve, Glue, View, glue, lay, ribbon, scan

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

# Seconds of one frame that placing strokes may take.
BUDGET: float = 0.004
# The thinnest the flat line is shown: half its width in pixels.
THIN: float = 0.75
# Points of a flat line that are built once; only the rest is built again as the stroke grows.
RUN: int = 256


@dataclass
class Trace:
    """A stroke as it was drawn over the viewport, before it has a place in the scene."""

    scene: Any
    area: Any
    region: Any
    brush: Brush
    # The view it was drawn in.
    view: View
    perspective: bool
    # The closest two samples may be, as for any pipe.
    spacing: float
    # The flat line is shown on a sheet through `anchor` that faces along `forward`: float64, three each.
    anchor: Any
    forward: Any
    # False once the view moved while it was drawn; the pixels then belong to no one view, and it is not glued.
    steady: bool = True
    # Pointer positions in region pixels, the line of sight through each, and its point on the sheet.
    pixels: list[tuple[float, float]] = field(default_factory=list)
    origins: list[Vec3] = field(default_factory=list)
    directions: list[Vec3] = field(default_factory=list)
    sheet: list[Vec3] = field(default_factory=list)
    # Each position's radius, hardness, and opacity; where it lies in the scene is not known yet.
    marks: list[Sample] = field(default_factory=list)
    # The stroke as 3D Pipe draws it on the canvas, used when it passes fewer than two pipes.
    canvas: list[Sample] = field(default_factory=list)
    # The flat line's triangles: finished runs of points, then the growing end.
    runs: list[Any] = field(default_factory=list)
    batch: Any = None
    # The view they were built for, and the points they cover.
    looked: tuple[bytes, float, float] | None = None
    covered: int = 0


@dataclass
class Placed:
    """A stroke whose place is known: its samples, and the two strokes it was glued to (None: on the canvas)."""

    trace: Trace
    samples: list[Sample]
    glued: tuple[str, str] | None


def wanted(state: AppState) -> bool:
    """Whether strokes are drawn with the glue gun: a 3D Pipe method, and one method at a time."""
    return state.glue_gun and not state.axes_spokes and state.tool == "pipe"


def _pipe(obj: Any) -> bool:
    """A finished pipe that shows: a stroke another can be glued to."""
    return bool(obj.get("drawing_kind") == "pipe" and not obj.get("drawing_preview") and obj.visible_get())


def has_pipes(context: Any) -> bool:
    """Whether there is any stroke to glue to; without one the glue gun draws like 3D Pipe."""
    obj: Any
    for obj in context.view_layer.objects:
        if _pipe(obj):
            return True
    return False


def _view(area: Any, region: Any) -> View:
    matrix: Any = np.array(area.spaces.active.region_3d.perspective_matrix, dtype=np.float64)
    return View(matrix, float(region.width), float(region.height))


def start(context: Any, area: Any, region: Any, brush: Brush, spacing: float, anchor: Vec3 | None) -> Trace:
    """Begin recording a stroke. `anchor` is where the pointer meets the canvas, when it does."""
    view: Any = area.spaces.active.region_3d
    forward: Any = view.view_rotation @ Vector((0.0, 0.0, -1.0))
    return Trace(
        context.scene,
        area,
        region,
        brush,
        _view(area, region),
        bool(view.is_perspective),
        spacing,
        np.array(anchor if anchor is not None else view.view_location, dtype=np.float64),
        np.array(forward, dtype=np.float64),
    )


def record(trace: Trace, event: Any, mark: Sample) -> None:
    """Add the pointer's position to a stroke being drawn; `mark` carries its radius, hardness, and opacity."""
    region: Any = trace.region
    pixel: tuple[float, float] = (float(event.mouse_x) - float(region.x), float(event.mouse_y) - float(region.y))
    if trace.pixels and trace.pixels[-1] == pixel:
        return
    if trace.steady and not trace.view.same(_view(trace.area, region)):
        trace.steady = False
    origin: Any
    direction: Any
    origin, direction = canvas.ray(event, trace.area, region)
    eye: Any = np.array(origin, dtype=np.float64)
    way: Any = np.array(direction, dtype=np.float64)
    reach: float = float((trace.anchor - eye) @ trace.forward) / max(1e-9, float(way @ trace.forward))
    spot: Any = eye + way * reach
    trace.pixels.append(pixel)
    trace.origins.append((float(eye[0]), float(eye[1]), float(eye[2])))
    trace.directions.append((float(way[0]), float(way[1]), float(way[2])))
    trace.sheet.append((float(spot[0]), float(spot[1]), float(spot[2])))
    trace.marks.append(mark)


def _curve(obj: Any) -> Curve | None:
    """A pipe's centre line and radii in world space, from the samples it keeps."""
    values: Any = obj.get("drawing_samples")
    if values is None or len(values) < 18 or len(values) % 9:
        return None
    data: Any = np.array(values, dtype=np.float64).reshape(-1, 9)
    matrix: Any = np.array(obj.matrix_world, dtype=np.float64)
    turn: Any = matrix[:3, :3]
    scale: float = float(np.linalg.norm(turn, axis=0).max())
    return Curve(str(obj.name), data[:, :3] @ turn.T + matrix[:3, 3], data[:, 3] * scale)


def _curves() -> Generator[None, None, list[Curve]]:
    """The centre lines of every pipe that shows, read a slice at a time."""
    # A stroke placed a moment ago shows once the view layer has taken it in.
    bpy.context.view_layer.update()
    names: list[str] = []
    obj: Any
    for obj in bpy.context.view_layer.objects:
        if _pipe(obj):
            names.append(str(obj.name))
    curves: list[Curve] = []
    number: int
    name: str
    for number, name in enumerate(names):
        if number and number % SLICE == 0:
            yield
        # By name: an undo between two slices replaces the objects.
        obj = bpy.data.objects.get(name)
        curve: Curve | None = _curve(obj) if obj is not None else None
        if curve is not None:
            curves.append(curve)
    return curves


def _seen(trace: Trace, name: str, contact: Contact) -> bool:
    """Whether a stroke shows where the path passes it: the line of sight to its centre line meets it first."""
    point: Any = Vector(contact.point)
    origin: Any = Vector(trace.origins[0])
    direction: Any
    if trace.perspective:
        direction = (point - origin).normalized()
    else:
        direction = Vector(trace.directions[0])
        origin = point - direction * float((point - origin).dot(direction))
    hit: canvas.Hit | None = canvas.object_hit(bpy.context, origin, direction)
    return hit is not None and hit.source == name


def _laid(trace: Trace, found: Glue) -> list[Sample]:
    """The stroke's samples on the plane, spaced as 3D Pipe spaces them."""
    places: Any = lay(
        np.array(trace.origins, dtype=np.float64),
        np.array(trace.directions, dtype=np.float64),
        np.array(found.point, dtype=np.float64),
        np.array(found.normal, dtype=np.float64),
    )
    samples: list[Sample] = []
    index: int
    mark: Sample
    for index, mark in enumerate(trace.marks):
        place: Any = places[index]
        sample: Sample = replace(
            mark, position=(float(place[0]), float(place[1]), float(place[2])), normal=found.normal
        )
        if samples:
            samples.extend(resample(samples[-1], sample, trace.spacing))
        else:
            samples.append(sample)
    return samples


def _place(trace: Trace) -> Generator[None, None, Placed]:
    """Find a stroke's place. Yields between slices of the work and returns the placed stroke."""
    if bpy.context.scene != trace.scene:
        # Another drawing is open.
        return Placed(trace, [], None)
    if not trace.steady or len(trace.pixels) < 2:
        return Placed(trace, trace.canvas, None)
    curves: list[Curve] = yield from _curves()
    if len(curves) < 2:
        return Placed(trace, trace.canvas, None)
    radius: float = max(mark.radius for mark in trace.marks)
    contacts: list[Contact] = yield from scan(np.array(trace.pixels, dtype=np.float64), curves, trace.view, radius)
    if len(contacts) < 2:
        return Placed(trace, trace.canvas, None)
    yield

    def visible(contact: Contact) -> bool:
        return _seen(trace, curves[contact.curve].name, contact)

    found: Glue | None = glue(
        contacts,
        curves,
        np.array(trace.origins, dtype=np.float64),
        np.array(trace.directions, dtype=np.float64),
        visible,
    )
    if found is None:
        return Placed(trace, trace.canvas, None)
    return Placed(trace, _laid(trace, found), (curves[found.first.curve].name, curves[found.second.curve].name))


class GlueGun:
    """Released strokes waiting for their place, and the flat lines shown until they have one."""

    def __init__(self) -> None:
        self._handler: Any = bpy.types.SpaceView3D.draw_handler_add(self._draw, (), "WINDOW", "POST_PIXEL")
        self._waiting: deque[Trace] = deque()
        # The search for the first waiting stroke's place.
        self._search: Generator[None, None, Placed] | None = None
        # The stroke being drawn, shown with the waiting ones.
        self.live: Trace | None = None
        self._shader: Any = None
        self._last_error: str = ""

    @property
    def waiting(self) -> bool:
        return bool(self._waiting)

    def submit(self, trace: Trace) -> None:
        """A released stroke: its place is looked for after those released before it."""
        self._waiting.append(trace)

    def step(self, budget: float = BUDGET) -> Placed | None:
        """Go on placing the first waiting stroke for `budget` seconds; returns it once its place is known.

        One stroke at a time: the caller adds it to the scene before the next is looked at, which may pass it.
        """
        if not self._waiting:
            return None
        trace: Trace = self._waiting[0]
        deadline: float = time.monotonic() + budget
        placed: Placed | None = None
        done: StopIteration
        error: ReferenceError | RuntimeError | ValueError | TypeError | AttributeError | IndexError
        try:
            if self._search is None:
                self._search = _place(trace)
            while placed is None:
                try:
                    next(self._search)
                except StopIteration as done:
                    placed = done.value
                    break
                if time.monotonic() >= deadline:
                    return None
        except (ReferenceError, RuntimeError, ValueError, TypeError, AttributeError, IndexError) as error:
            # A stroke it passed is gone, or its data cannot be read: it goes on the canvas.
            self._report(error)
            placed = Placed(trace, trace.canvas, None)
        self._waiting.popleft()
        self._search = None
        return placed

    def cancel(self) -> None:
        """Forget the stroke being drawn and those waiting."""
        self._waiting.clear()
        self._search = None
        self.live = None

    def _report(self, error: Exception) -> None:
        if str(error) != self._last_error:
            self._last_error = str(error)
            print(f"Glue gun: {error}")

    def _line(self, trace: Trace) -> None:
        """Draw one stroke's flat line where its sheet shows in the view now."""
        if bpy.context.area != trace.area or bpy.context.region != trace.region or not trace.sheet:
            return
        view: View = _view(trace.area, trace.region)
        looked: tuple[bytes, float, float] = (view.matrix.tobytes(), view.width, view.height)
        if trace.looked != looked:
            trace.runs.clear()
            trace.batch = None
            trace.covered = 0
            trace.looked = looked
        count: int = len(trace.sheet)
        if trace.covered != count:
            first: int = len(trace.runs) * RUN
            while count - first > RUN:
                # Neighbouring runs share a point, so the line has no break between them.
                trace.runs.append(self._ribbon(trace, view, first, first + RUN + 1))
                first += RUN
            trace.batch = self._ribbon(trace, view, first, count)
            trace.covered = count
        # Viewport overlays take display colours; brush colours are linear.
        self._shader.uniform_float("color", (*linear_to_srgb(trace.brush.color), 1.0))
        batch: Any
        for batch in (*trace.runs, trace.batch):
            if batch is not None:
                batch.draw(self._shader)

    def _ribbon(self, trace: Trace, view: View, first: int, last: int) -> Any:
        """Triangles for part of a flat line; None where the view has turned away from it."""
        pixels: Any
        depth: Any
        pixels, depth = view.project(np.array(trace.sheet[first:last], dtype=np.float64))
        if float(depth.min()) <= 1e-9:
            return None
        radii: Any = np.fromiter(
            (mark.radius for mark in trace.marks[first:last]), dtype=np.float64, count=last - first
        )
        points: Any
        corners: Any
        points, corners = ribbon(pixels, np.maximum(THIN, view.scale(depth) * radii))
        return batch_for_shader(self._shader, "TRIS", {"pos": points}, indices=corners)

    def _draw(self) -> None:
        traces: list[Trace] = list(self._waiting)
        if self.live is not None:
            traces.append(self.live)
        if not traces:
            return
        depth: str = str(gpu.state.depth_test_get())
        blend: str = str(gpu.state.blend_get())
        error: ReferenceError | RuntimeError | TypeError | ValueError | AttributeError
        try:
            if self._shader is None:
                self._shader = gpu.shader.from_builtin("UNIFORM_COLOR")
            gpu.state.depth_test_set("NONE")
            gpu.state.blend_set("NONE")
            self._shader.bind()
            trace: Trace
            for trace in traces:
                self._line(trace)
        except (ReferenceError, RuntimeError, TypeError, ValueError, AttributeError) as error:
            self._report(error)
        finally:
            gpu.state.depth_test_set(depth)
            gpu.state.blend_set(blend)

    def destroy(self) -> None:
        self.cancel()
        if self._handler is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._handler, "WINDOW")
            self._handler = None
