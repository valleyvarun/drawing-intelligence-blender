"""Modal drawing gestures with Blender geometry, pressure, and native undo."""

from __future__ import annotations

import math
import struct
import time
from copy import deepcopy
from typing import Any

from ..core.blender import Vector, bpy
from ..core.state import NOZZLE_TOOLS, PIPE_TOOLS, STROKE_TOOLS, AppState, Brush, Vec3, get_state
from . import canvas, glue_gun, layers
from .canvas import Hit, place_cursor
from .geometry import Face, PaintCache, PipeCache, Sample, extend_pipe, paint_mesh, resample
from .glue_gun import GlueGun, Placed, Trace
from .live_pipe import LivePipe, upload_mesh
from .mesh_arrays import MeshArrays, mesh_arrays, pipe_arrays
from .preview import BrushPreview
from .surface import PaintSurface

# Marks a pipe drawn with Sketch Mesh; tools/sketch_mesh.py builds the surface through these lines.
SKETCH: str = "drawing_sketch"
# Sketch lines finished so far; the sketch is counted again when this changes.
_SKETCH_LINES: int = 0
# Marks an ink material with its colour and opacity level, so strokes of one colour share their materials.
INK: str = "drawing_ink"
# The name of the material last seen with each mark.
_INKS: dict[str, str] = {}
# Stands in for a canvas point where a glue-gun stroke has none yet.
_NOWHERE: Hit = Hit((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), "")


def sketch_lines_drawn() -> int:
    return _SKETCH_LINES


def _flat(location: Hit | None) -> Hit | None:
    """The same point, facing up: a nozzle tool's footprint is horizontal."""
    return Hit(location.position, (0.0, 0.0, 1.0), location.source) if location is not None else None


def _nozzle_start(tool: str, context: Any, area: Any, region: Any, location: Hit) -> bool:
    """Start the 3D Printer's pour or the 3D Extruder's tube at a canvas point."""
    from . import extruder, printer

    if tool == "extruder":
        return extruder.start(context, area, region, location)
    return printer.start(context, area, region, location)


def _nozzle_aim(tool: str, location: Hit | None) -> None:
    from . import extruder, printer

    if tool == "extruder":
        extruder.aim(location)
    else:
        printer.aim(location)


def _nozzle_release(tool: str) -> None:
    from . import extruder, printer

    if tool == "extruder":
        extruder.release()
    else:
        printer.release()


def material(brush: Brush) -> Any:
    result: Any = bpy.data.materials.new("Drawing Ink")
    result.diffuse_color = (*brush.color, brush.opacity)
    result.surface_render_method = "DITHERED"
    shader: Any = result.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Roughness"].default_value = 1.0
    attribute: Any = result.node_tree.nodes.new("ShaderNodeVertexColor")
    attribute.layer_name = "Ink"
    result.node_tree.links.new(attribute.outputs["Color"], shader.inputs["Base Color"])
    result.node_tree.links.new(attribute.outputs["Alpha"], shader.inputs["Alpha"])
    return result


def _ink_mark(color: Vec3, level: int) -> str:
    return f"{struct.pack('<3f', *color).hex()}:{level:02d}"


def _marked(item: Any, mark: str) -> bool:
    """Whether a material carries this mark and still has the colour it stands for."""
    if item.get(INK) != mark:
        return False
    color: Vec3 = (float(item.diffuse_color[0]), float(item.diffuse_color[1]), float(item.diffuse_color[2]))
    return _ink_mark(color, int(mark[-2:])) == mark


def _ink(mark: str) -> Any:
    """The shared material with this mark, unless it is gone or was given another colour since."""
    found: Any = bpy.data.materials.get(_INKS.get(mark, ""))
    return found if found is not None and _marked(found, mark) else None


def ink_materials(color: Vec3) -> list[Any]:
    """One material for each of the sixteen opacity levels of an ink colour.

    Every stroke of that colour shares them: a set apiece made each scene update slower as a drawing filled up.
    """
    marks: list[str] = []
    level: int
    for level in range(16):
        marks.append(_ink_mark(color, level))
    mark: str
    for mark in marks:
        if _ink(mark) is None:
            # A file load or an undo may have brought inks this session has not met.
            item: Any
            for item in bpy.data.materials:
                found: Any = item.get(INK)
                if isinstance(found, str):
                    _INKS[found] = item.name
            break
    result: list[Any] = []
    for level, mark in enumerate(marks):
        entry: Any = _ink(mark)
        if entry is None:
            entry = material(Brush(color=color, opacity=level / 15.0))
            entry.name = f"Drawing Ink {level:02d}"
            entry[INK] = mark
            _INKS[mark] = entry.name
        result.append(entry)
    return result


def _private_ink(item: Any, level: int) -> bool:
    """Whether a material is an untouched ink of this level from before inks were shared."""
    if not str(item.name).startswith("Drawing Ink") or item.get(INK) is not None:
        return False
    if str(item.surface_render_method) != "DITHERED" or abs(float(item.diffuse_color[3]) - level / 15.0) > 1e-4:
        return False
    tree: Any = item.node_tree
    if tree is None or len(tree.nodes) != 3 or len(tree.links) != 3:
        return False
    node: Any
    for node in tree.nodes:
        if node.bl_idname == "ShaderNodeVertexColor" and node.layer_name == "Ink":
            return True
    return False


def share_inks() -> int:
    """Move strokes drawn before inks were shared onto shared materials; returns how many materials went.

    A drawing saved with sixteen materials for each stroke updates several times slower than it needs to.
    """
    # Looked up here, not by name: a search of thousands of materials for every slot would take minutes.
    shared: dict[str, Any] = {}
    item: Any
    for item in bpy.data.materials:
        found: Any = item.get(INK)
        if isinstance(found, str) and found not in shared and _marked(item, found):
            shared[found] = item
    removed: dict[int, Any] = {}
    seen: set[int] = set()
    obj: Any
    for obj in bpy.data.objects:
        if obj.type != "MESH" or not obj.get("drawing_stroke") or obj.get("drawing_kind") not in ("paint", "pipe"):
            continue
        mesh: Any = obj.data
        key: int = int(mesh.as_pointer())
        if key in seen or len(mesh.materials) != 16:
            continue
        seen.add(key)
        level: int
        for level in range(16):
            item = mesh.materials[level]
            if item is None or not _private_ink(item, level):
                continue
            color: Vec3 = (float(item.diffuse_color[0]), float(item.diffuse_color[1]), float(item.diffuse_color[2]))
            mark: str = _ink_mark(color, level)
            kept: Any = shared.get(mark)
            if kept is None:
                # The first of its kind becomes the shared one.
                item[INK] = mark
                shared[mark] = item
                _INKS[mark] = item.name
            else:
                mesh.materials[level] = kept
                removed[int(item.as_pointer())] = item
    count: int = 0
    for item in removed.values():
        if item.users == 0:
            # Nothing uses it, and no editor shows a drawing that is only now opening: skip those slow searches.
            bpy.data.materials.remove(item, do_unlink=False, do_ui_user=False)
            count += 1
    return count


def write_mesh(
    obj: Any,
    samples: list[Sample],
    brush: Brush,
    kind: str,
    cache: PaintCache | None = None,
    surface: PaintSurface | None = None,
    pipe_cache: PipeCache | None = None,
) -> None:
    arrays: MeshArrays
    if surface is None and kind != "paint":
        body: PipeCache = pipe_cache if pipe_cache is not None else PipeCache()
        extend_pipe(samples, brush.shape, body)
        arrays = pipe_arrays(samples, brush.shape, body, 0, len(samples) - 1)
    else:
        points: list[tuple[float, float, float]]
        faces: list[Face]
        alphas: list[float]
        points, faces, alphas = (
            surface.paint(samples, brush.shape) if surface is not None else paint_mesh(samples, brush.shape, cache)
        )
        arrays = mesh_arrays(points, faces, alphas)
    upload_mesh(obj.data, arrays, brush.color, kind == "pipe" and brush.shape == "circle")


def stroke_object(context: Any, kind: str, brush: Brush, sketch: bool = False) -> Any:
    """A new paint or pipe stroke in the active group, with its ink's material for each opacity level.

    A Sketch Mesh line is a pipe marked as part of the sketch waiting to become a surface.
    """
    data: Any = bpy.data.meshes.new("Sketch Line" if sketch else "Paint Stroke" if kind == "paint" else "Pipe Stroke")
    obj: Any = bpy.data.objects.new(data.name, data)
    layers.link_stroke(obj, context)
    obj["drawing_preview"] = True
    obj["drawing_kind"] = kind
    if sketch:
        obj[SKETCH] = True
    obj["drawing_shape"] = brush.shape
    obj.color = (*brush.color, brush.opacity)
    entry: Any
    for entry in ink_materials(brush.color):
        obj.data.materials.append(entry)
    obj.show_wire = False
    return obj


def store_samples(obj: Any, samples: list[Sample]) -> None:
    """Finish a stroke: keep its pressure samples for Trim, Fill, and rebuilding its mesh."""
    obj["drawing_preview"] = False
    values: list[float] = []
    sample: Sample
    for sample in samples:
        values.extend((*sample.position, sample.radius, sample.hardness, sample.opacity, *sample.normal))
    obj["drawing_samples"] = values


class DrawingController:
    def __init__(self) -> None:
        self._object: Any = None
        self._area: Any = None
        self._region: Any = None
        self._scene: Any = None
        self._samples: list[Sample] = []
        self._brush: Brush = Brush()
        self._kind: str = "paint"
        # The app tool the stroke is drawn with; Sketch Mesh draws pipes.
        self._tool: str = "paint"
        self._source: str = "ground"
        self._axis: int | None = None
        self._axis_origin: Vec3 = (0.0, 0.0, 0.0)
        self._axis_offset: float = 0.0
        self._axis_pointer: tuple[float, float] = (0.0, 0.0)
        self._axis_previous: tuple[float, float] = (0.0, 0.0)
        self._axis_tip: Sample | None = None
        self._last_upload: float = 0.0
        self._undo_started: bool = False
        self._preview: BrushPreview = BrushPreview()
        self._last_hover: float = 0.0
        self._paint_cache: PaintCache | None = None
        self._paint_surface: PaintSurface | None = None
        # A pipe being drawn: only its newest samples are rebuilt each frame.
        self._live: LivePipe | None = None
        # The closest two samples may be, whatever the stylus pressure.
        self._spacing: float = 0.0
        self._uploaded_samples: int = 0
        # 3D Printer or 3D Extruder: the button is held and material is flowing; the start is the canvas it follows.
        self._pouring: bool = False
        self._pour_tool: str = ""
        self._pour_start: Hit | None = None
        # A glue-gun stroke being drawn: recorded flat, with no object until its place is found after release.
        self._trace: Trace | None = None
        self._glue: GlueGun = GlueGun()

    @property
    def is_drawing(self) -> bool:
        return self._object is not None or self._pouring or self._trace is not None

    @property
    def viewport_context(self) -> tuple[Any, Any] | None:
        return (self._area, self._region) if self.is_drawing else None

    def _sample(self, context: Any, event: Any, hit: Hit) -> Sample:
        brush: Brush = self._brush
        pressure: float = max(0.0, min(1.0, float(event.pressure))) if bool(getattr(event, "is_tablet", False)) else 1.0
        unit_scale: float = max(1e-12, float(context.scene.unit_settings.scale_length))
        return Sample(
            hit.position,
            max(1e-6, brush.radius / unit_scale * (pressure if brush.pressure_size else 1.0)),
            brush.hardness * (pressure if brush.pressure_hardness else 1.0),
            brush.opacity * (pressure if brush.pressure_opacity else 1.0),
            hit.normal,
        )

    def _target(self, context: Any, event: Any, area: Any, region: Any) -> Hit | None:
        state: AppState = get_state()
        radius: float = state.brush.radius / max(1e-12, float(context.scene.unit_settings.scale_length))
        location: Hit | None = canvas.hit(context, event, area, region, placing=state.cursor_placing)
        recognized: str = ""
        if state.tool in NOZZLE_TOOLS and not state.cursor_placing:
            # Material falls straight down, so the nozzle's footprint lies flat.
            self._preview.update(area, region, _flat(location), radius)
            return location
        gluing: bool = glue_gun.wanted(state)
        if (state.axes_spokes or gluing) and not state.cursor_placing:
            pipe: Hit | None = canvas.pipe_hit(context, event, area, region, radius)
            if pipe is not None and gluing:
                # The footprint shows on the pipe; the canvas is still where an unglued stroke would go.
                self._preview.update(area, region, pipe, radius, pipe.source)
                return location
            if pipe is not None:
                location, recognized = pipe, pipe.source
        self._preview.update(area, region, location, radius, recognized)
        return location

    def begin(self, context: Any, event: Any, area: Any, region: Any) -> bool:
        if self.is_drawing or get_state().tool not in STROKE_TOOLS:
            return False
        location: Hit | None = self._target(context, event, area, region)
        if glue_gun.wanted(get_state()) and glue_gun.has_pipes(context):
            # With no other pipe to glue to, the glue gun draws as 3D Pipe does, below.
            return self._begin_trace(context, event, area, region, location)
        if location is None:
            get_state().status = "No drawing surface under the pointer"
            return True
        if not self._ready(context):
            return True
        if get_state().tool in NOZZLE_TOOLS:
            self._area, self._region, self._scene = area, region, context.scene
            self._pour_start = location
            self._pour_tool = get_state().tool
            self._pouring = _nozzle_start(self._pour_tool, context, area, region, location)
            return True
        self._brush = deepcopy(get_state().brush)
        self._tool = get_state().tool
        self._kind = "pipe" if self._tool in PIPE_TOOLS else self._tool
        if self._tool == "sketch":
            # Sketch lines are plain round pipes of one width.
            self._brush.shape = "circle"
            self._brush.hardness = self._brush.opacity = 1.0
            self._brush.pressure_size = self._brush.pressure_hardness = self._brush.pressure_opacity = False
        self._uploaded_samples = 0
        radius: float = self._brush.radius / max(1e-12, float(context.scene.unit_settings.scale_length))
        self._spacing = radius * 0.05
        self._paint_cache = PaintCache(max(1e-6, radius * 0.125)) if self._kind == "paint" else None
        self._area, self._region, self._scene = area, region, context.scene
        self._samples = [self._sample(context, event, location)]
        self._source = location.source
        self._axis = None
        self._axis_origin = location.position
        self._axis_offset = 0.0
        self._axis_pointer = self._axis_previous = (float(event.mouse_x), float(event.mouse_y))
        self._axis_tip = self._samples[0]
        source: Any = bpy.data.objects.get(location.source)
        self._paint_surface = (
            PaintSurface(context, source, self._samples[0].radius, self._paint_cache.cell)
            if self._paint_cache is not None and source is not None and not get_state().axes_spokes
            else None
        )
        self._object = stroke_object(context, self._kind, self._brush, sketch=self._tool == "sketch")
        self._live = LivePipe(context.scene, self._object, self._brush) if self._kind == "pipe" else None
        self._upload()
        return True

    def _ready(self, context: Any) -> bool:
        """Whether a stroke can start in the active group; the first one opens the drawing session's undo step."""
        layers.ensure_scene(context)
        if not layers.can_draw(context):
            get_state().status = "The active drawing group is hidden or locked"
            return False
        if not self._undo_started and bpy.ops.ed.undo_push.poll():
            bpy.ops.ed.undo_push(message="Drawing session")
            self._undo_started = True
        return True

    def _begin_trace(self, context: Any, event: Any, area: Any, region: Any, location: Hit | None) -> bool:
        """Start a glue-gun stroke: recorded flat until release, whether or not the pointer is on the canvas."""
        if not self._ready(context):
            return True
        self._brush = deepcopy(get_state().brush)
        self._tool = self._kind = "pipe"
        radius: float = self._brush.radius / max(1e-12, float(context.scene.unit_settings.scale_length))
        self._spacing = radius * 0.05
        self._area, self._region, self._scene = area, region, context.scene
        # The stroke as 3D Pipe draws it on the canvas, for when it passes fewer than two pipes.
        self._samples = [self._sample(context, event, location)] if location is not None else []
        self._source = location.source if location is not None else ""
        self._axis = None
        self._axis_tip = None
        self._trace = glue_gun.start(
            context, area, region, self._brush, self._spacing, location.position if location is not None else None
        )
        glue_gun.record(self._trace, event, self._sample(context, event, _NOWHERE))
        self._glue.live = self._trace
        area.tag_redraw()
        return True

    def _trace_move(self, context: Any, event: Any) -> None:
        """Follow the pointer with a glue-gun stroke: its flat path, and its samples on the canvas."""
        trace: Trace | None = self._trace
        if trace is None:
            return
        location: Hit | None = self._canvas_target(context, event) if self._samples else None
        if location is not None:
            self._samples.extend(resample(self._samples[-1], self._sample(context, event, location), self._spacing))
        mark: Sample = self._sample(context, event, _NOWHERE)
        glue_gun.record(trace, event, mark)
        self._preview.update(self._area, self._region, location, mark.radius)

    def _release_trace(self) -> None:
        """Hand a glue-gun stroke over to be placed; drawing goes on while its place is found."""
        trace: Trace | None = self._trace
        if trace is None:
            return
        trace.canvas = self._samples
        self._glue.live = None
        self._glue.submit(trace)
        self._trace = None
        self._samples = []
        get_state().status = "Glue gun: placing the stroke"

    def _add_placed(self, context: Any, placed: Placed) -> None:
        """Add a glue-gun stroke to the scene where it was placed, as one undo step."""
        from ..core.project import persist_scene

        trace: Trace = placed.trace
        try:
            if context.scene != trace.scene:
                # Another drawing was opened since.
                return
            if not placed.samples:
                get_state().status = "No drawing surface under the pointer"
                trace.area.tag_redraw()
                return
            obj: Any = stroke_object(context, "pipe", trace.brush)
            write_mesh(obj, placed.samples, trace.brush, "pipe")
            store_samples(obj, placed.samples)
            get_state().status = (
                f"Pipe stroke glued to {placed.glued[0]} and {placed.glued[1]} · {len(placed.samples)} samples"
                if placed.glued is not None
                else f"Pipe stroke · {len(placed.samples)} samples"
            )
            if placed.glued is not None:
                self._preview.flash(placed.glued)
            if bpy.ops.ed.undo_push.poll():
                persist_scene()
                bpy.ops.ed.undo_push(message="3D pipe stroke")
            trace.area.tag_redraw()
        except ReferenceError:
            # Its scene or viewport is gone.
            pass

    def resolve(self, context: Any) -> None:
        """Go on finding places for released glue-gun strokes: a few milliseconds a frame, one stroke at most."""
        if self._object is not None or self._pouring or not self._glue.waiting:
            # A stroke with an object of its own is being drawn; an undo step now would keep it half drawn.
            return
        placed: Placed | None = self._glue.step()
        if placed is not None:
            self._add_placed(context, placed)

    def _settle(self, context: Any) -> None:
        """Place every released glue-gun stroke now, oldest first."""
        while self._glue.waiting:
            placed: Placed | None = self._glue.step(math.inf)
            if placed is not None:
                self._add_placed(context, placed)

    def _canvas_target(self, context: Any, event: Any) -> Hit | None:
        """Where the pointer meets the canvas the stroke began on."""
        if self._source in ("ground", "plane", "cursor"):
            origin: Any
            direction: Any
            origin, direction = canvas.ray(event, self._area, self._region)
            return canvas.intersect(
                origin,
                direction,
                Vector(self._samples[0].position),
                Vector(self._samples[0].normal),
                self._source,
            )
        location: Hit | None = canvas.hit(context, event, self._area, self._region)
        return location if location is not None and location.source == self._source else None

    def _upload(self) -> None:
        if self._object is None or self._uploaded_samples == len(self._samples):
            return
        started: float = time.monotonic()
        if self._live is not None:
            self._live.update(self._samples)
        else:
            write_mesh(self._object, self._samples, self._brush, self._kind, self._paint_cache, self._paint_surface)
        self._uploaded_samples = len(self._samples)
        self._last_upload = started
        self._area.tag_redraw()

    def tick(self) -> None:
        """Flush pending samples at display cadence, even when mouse movement stops."""
        fps: int = min(60, get_state().fps_limit or 60)
        if self.is_drawing and time.monotonic() - self._last_upload >= 1.0 / fps:
            self._upload()

    def _axis_target(self, context: Any, event: Any, area: Any, region: Any) -> Hit | None:
        """Continue a constrained segment or turn onto another axis at its current tip."""
        tip: Sample | None = self._axis_tip
        if tip is None:
            return None
        pointer: tuple[float, float] = (float(event.mouse_x), float(event.mouse_y))
        motion: tuple[float, float] = (pointer[0] - self._axis_pointer[0], pointer[1] - self._axis_pointer[1])
        threshold: float = 6.0 * max(1.0, float(context.preferences.system.ui_scale))
        chosen: int | None = canvas.choose_axis(
            tip.position, event, area, region, current=self._axis, motion=motion, minimum=threshold
        )
        reference: tuple[float, float] = self._axis_pointer if self._axis is None else self._axis_previous
        self._axis_previous = pointer
        if math.hypot(*motion) >= threshold:
            self._axis_pointer = pointer
        if chosen is not None and chosen != self._axis:
            baseline: Vec3 | None = canvas.axis_position(tip.position, chosen, event, area, region, pointer=reference)
            if baseline is not None:
                # Commit the corner even when it is shorter than normal sample spacing.
                if tip.position != self._samples[-1].position:
                    self._samples.append(tip)
                self._axis = chosen
                self._axis_origin = tip.position
                self._axis_offset = baseline[chosen] - tip.position[chosen]
        if self._axis is None:
            return None
        position: Vec3 | None = canvas.axis_position(self._axis_origin, self._axis, event, area, region)
        if position is None:
            return None
        adjusted: list[float] = list(position)
        adjusted[self._axis] -= self._axis_offset
        return Hit((adjusted[0], adjusted[1], adjusted[2]), tip.normal, "axis")

    def _pour_location(self, context: Any, event: Any) -> Hit | None:
        """Where the nozzle is now: on the canvas the pour started on, like a paint stroke."""
        start: Hit | None = self._pour_start
        if start is None:
            return None
        if start.source in ("ground", "plane", "cursor"):
            origin: Any
            direction: Any
            origin, direction = canvas.ray(event, self._area, self._region)
            return canvas.intersect(origin, direction, Vector(start.position), Vector(start.normal), start.source)
        return canvas.hit(context, event, self._area, self._region)

    def _stop_pour(self) -> None:
        """Stop the flow; material already falling still lands and the print or tube keeps forming."""
        if self._pouring:
            _nozzle_release(self._pour_tool)
        self._pouring = False
        self._pour_start = None

    def handle(self, context: Any, event: Any, area: Any, region: Any) -> bool:
        if self._pouring:
            if context.scene != self._scene or get_state().tool != self._pour_tool:
                self._stop_pour()
                return False
            if (event.type == "ESC" and event.value == "PRESS") or (
                event.type == "LEFTMOUSE" and event.value == "RELEASE"
            ):
                self._stop_pour()
                return True
            if event.type in ("MOUSEMOVE", "INBETWEEN_MOUSEMOVE"):
                location: Hit | None = self._pour_location(context, event)
                _nozzle_aim(self._pour_tool, location)
                radius: float = get_state().brush.radius / max(1e-12, float(context.scene.unit_settings.scale_length))
                self._preview.update(self._area, self._region, _flat(location), radius)
                return True
            return event.type in ("LEFTMOUSE", "RIGHTMOUSE")
        if self.is_drawing:
            if context.scene != self._scene:
                self.cancel()
                return False
            if get_state().tool != self._tool:
                self._finish(context)
                return False
            area, region = self._area, self._region
            if event.type == "ESC" and event.value == "PRESS":
                self.cancel()
                return True
            if event.type == "LEFTMOUSE" and event.value == "RELEASE":
                self._finish(context)
                return True
            if event.type in ("MOUSEMOVE", "INBETWEEN_MOUSEMOVE"):
                if self._trace is not None:
                    self._trace_move(context, event)
                    return True
                location: Hit | None = (
                    self._axis_target(context, event, area, region)
                    if get_state().axes_spokes
                    else self._canvas_target(context, event)
                )
                if location is not None:
                    sample: Sample = self._sample(context, event, location)
                    if get_state().axes_spokes:
                        self._axis_tip = sample
                    self._samples.extend(resample(self._samples[-1], sample, self._spacing))
                    self._preview.update(area, region, location, self._samples[-1].radius)
                    self.tick()
                return True
            return event.type in ("LEFTMOUSE", "RIGHTMOUSE")
        state: AppState = get_state()
        if state.cursor_placing and event.type == "ESC" and event.value == "PRESS":
            state.cursor_placing = False
            state.status = "Cursor placement cancelled"
            self._preview.clear()
            return True
        if event.type in ("MOUSEMOVE", "INBETWEEN_MOUSEMOVE") and (state.tool in STROKE_TOOLS or state.cursor_placing):
            now: float = time.monotonic()
            if now - self._last_hover >= 1.0 / 60.0:
                self._target(context, event, area, region)
                self._last_hover = now
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            if state.cursor_active and state.cursor_placing:
                if place_cursor(context, event, area, region) and bpy.ops.ed.undo_push.poll():
                    from ..core.project import persist_scene

                    persist_scene()
                    bpy.ops.ed.undo_push(message="Place 3D cursor")
                return True
            return self.begin(context, event, area, region)
        return False

    def flush(self) -> None:
        """Before a save: a pipe being drawn is written whole, and released glue-gun strokes take their places."""
        if self._object is not None and self._live is not None:
            self._live.settle(self._samples)
        self._settle(bpy.context)

    def finish(self, context: Any) -> None:
        if self._pouring:
            self._stop_pour()
        elif self.is_drawing:
            self._finish(context)
        self._settle(context)

    def _finish(self, context: Any) -> None:
        global _SKETCH_LINES
        from ..core.project import persist_scene

        if self._trace is not None:
            self._release_trace()
            return
        if get_state().axes_spokes and self._axis_tip is not None and self._samples:
            if self._axis_tip.position != self._samples[-1].position:
                self._samples.append(self._axis_tip)
        obj: Any = self._object
        if obj is None:
            return
        if self._live is not None:
            self._live.settle(self._samples)
        else:
            self._upload()
        store_samples(obj, self._samples)
        if self._tool == "sketch":
            _SKETCH_LINES += 1
        get_state().status = (
            "Sketch line added · Enter builds the mesh, Esc puts the brush down"
            if self._tool == "sketch"
            else f"{self._kind.title()} stroke · {len(self._samples)} samples"
        )
        self._object = None
        self._samples = []
        self._paint_cache = None
        self._paint_surface = None
        self._live = None
        self._axis = None
        self._axis_tip = None
        if bpy.ops.ed.undo_push.poll():
            persist_scene()
            bpy.ops.ed.undo_push(message=f"3D {self._kind} stroke")

    def cancel(self) -> None:
        self._stop_pour()
        # A glue-gun stroke being drawn has no object yet; released ones still take their places.
        self._trace = None
        self._glue.live = None
        if self._live is not None:
            self._live.cancel()
        obj: Any = self._object
        if obj is not None:
            data: Any = obj.data
            materials: list[Any] = list(data.materials)
            bpy.data.objects.remove(obj, do_unlink=True)
            if data.users == 0:
                bpy.data.meshes.remove(data)
            item: Any
            for item in materials:
                if item.users == 0:
                    bpy.data.materials.remove(item)
        self._object = None
        self._samples = []
        self._paint_cache = None
        self._paint_surface = None
        self._live = None
        self._axis = None
        self._axis_tip = None
        self._preview.clear()
        get_state().status = "Stroke cancelled"

    def clear_hover(self) -> None:
        self._preview.clear()

    def destroy(self) -> None:
        self.cancel()
        self._glue.destroy()
        self._preview.destroy()
