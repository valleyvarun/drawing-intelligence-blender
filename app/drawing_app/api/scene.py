"""Scene tools: inspect the drawing, and add, transform, select, or delete objects."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from ..core.blender import Vector, bmesh, bpy
from ..core.state import DRAWING_TOOLS, AppState, Vec3, get_state
from .common import (
    find_object,
    group_of,
    hex_color,
    kind,
    meters,
    number,
    position,
    rounded,
    to_units,
    unit_scale,
    vector,
)
from .registry import JsonObject, ToolError, tool

# Larger scenes are summarized; object_info gives the details of any one object.
SCENE_LIMIT: int = 300
# Most paths and points one stroke_paths call returns; a larger sketch is read by naming its strokes.
PATH_LIMIT: int = 200
POINT_LIMIT: int = 2000
# A path longer than this is thinned evenly before it is simplified.
SAMPLE_LIMIT: int = 20000
# A simplified path stays at least this close to the drawn line, as a share of the line's extent.
PATH_TOLERANCE: float = 0.004


@dataclass
class StrokePath:
    """One drawn line: its centre line in world space and metres, and how it was drawn."""

    obj: Any
    # Its number in a Grease Pencil object; None for a paint or pipe stroke, which is one object.
    stroke: int | None
    points: list[Vec3]
    radius: float
    closed: bool
    color: str


def _locked(obj: Any) -> bool:
    from ..tools.layers import object_locked

    return bool(object_locked(bpy.context, obj))


def _grease_strokes(obj: Any) -> int:
    count: int = 0
    layer: Any
    for layer in obj.data.layers:
        frame: Any = layer.current_frame()
        if frame is not None:
            count += len(frame.drawing.strokes)
    return count


def _summary(obj: Any) -> JsonObject:
    entry: JsonObject = {
        "name": str(obj.name),
        "kind": kind(obj),
        "group": group_of(obj),
        "location": meters(obj.matrix_world.translation),
        "dimensions": meters(obj.dimensions),
        "visible": bool(obj.visible_get()),
        "locked": _locked(obj),
        "selected": bool(obj.select_get()),
    }
    if obj.get("drawing_stroke") and obj.type == "MESH":
        entry["color"] = hex_color(obj.color)
    if obj.type == "GREASEPENCIL":
        entry["strokes"] = _grease_strokes(obj)
    return entry


@tool(read_only=True)
def scene_info() -> JsonObject:
    """Summarize the drawing: groups, objects, selection, active tool, colours, units, and canvas options.

    Positions and sizes are in metres. Strokes are paint/pipe meshes or a group's Grease Pencil object;
    stroke_paths gives their lines. Objects of kind "rhino" are a Rhino model's live copies (rhino_sync_info).
    """
    from ..rhino import scene as rhino_scene

    state: AppState = get_state()
    scene: Any = bpy.context.scene
    # World matrices follow edits only after an evaluation.
    bpy.context.view_layer.update()
    objects: list[JsonObject] = []
    selection: list[str] = []
    obj: Any
    for obj in scene.objects:
        if obj.select_get():
            selection.append(str(obj.name))
        if len(objects) < SCENE_LIMIT:
            objects.append(_summary(obj))
    groups: list[JsonObject] = []
    collection: Any
    for collection in bpy.data.collections:
        if collection.get("drawing_group"):
            count: int = len(collection.all_objects)
            groups.append(
                {
                    "name": str(collection.name),
                    "visible": not collection.hide_viewport,
                    "locked": bool(collection.hide_select),
                    "active": collection.name == state.active_group,
                    "objects": count,
                }
            )
    colors: JsonObject = {"toolbox": hex_color(state.color)}
    name: str
    for name in DRAWING_TOOLS:
        colors[name] = hex_color(state.brushes[name].color)
    active: Any = bpy.context.view_layer.objects.active
    summary: JsonObject = {
        "file": bpy.data.filepath or "(unsaved)",
        "units": {"display": state.units, "metres_per_blender_unit": unit_scale()},
        "tool": state.tool,
        "colors": colors,
        "active_group": state.active_group,
        "groups": groups,
        "objects": objects,
        "object_count": len(scene.objects),
        "selection": selection,
        "active_object": str(active.name) if active is not None else None,
        "canvas": {
            "drawing_plane": state.drawing_plane,
            "active_plane": state.active_plane,
            "draw_on_objects": state.on_object,
            "cursor": state.cursor_active,
            "cursor_location": meters(scene.cursor.location),
        },
    }
    synced: rhino_scene.Status = rhino_scene.status()
    if synced.live or synced.objects:
        # Only drawings that hold a Rhino model say so; rhino_sync_info has the details.
        summary["rhino_sync"] = {"live": synced.live, "objects": synced.objects}
    return summary


@tool(read_only=True)
def object_info(name: str) -> JsonObject:
    """Describe one object: transform, size, world bounds, colour, geometry, and stroke data.

    Args:
        name: Object name, as listed by scene_info.
    """
    obj: Any = find_object(name)
    bpy.context.view_layer.update()
    info: JsonObject = _summary(obj)
    low: list[float] = [math.inf, math.inf, math.inf]
    high: list[float] = [-math.inf, -math.inf, -math.inf]
    corner: Any
    axis: int
    for corner in obj.bound_box:
        point: Any = obj.matrix_world @ Vector(corner)
        for axis in range(3):
            low[axis] = min(low[axis], float(point[axis]))
            high[axis] = max(high[axis], float(point[axis]))
    angles: list[float] = []
    value: float
    for value in obj.rotation_euler:
        angles.append(math.degrees(value))
    children: list[str] = []
    child: Any
    for child in obj.children:
        children.append(str(child.name))
    info.update(
        {
            "type": str(obj.type),
            "rotation_degrees": rounded(angles, 3),
            "scale": rounded(obj.scale),
            "bounds": {"min": meters(low), "max": meters(high)},
            "parent": str(obj.parent.name) if obj.parent is not None else None,
            "children": children,
        }
    )
    if obj.type == "MESH":
        info["mesh"] = {"vertices": len(obj.data.vertices), "faces": len(obj.data.polygons)}
        material: Any = obj.active_material
        if material is not None and not obj.get("drawing_stroke"):
            info["color"] = hex_color(material.diffuse_color)
    samples: Any = obj.get("drawing_samples")
    if samples is not None and len(samples) >= 9:
        total: float = 0.0
        index: int
        for index in range(3, len(samples), 9):
            total += float(samples[index])
        count: int = len(samples) // 9
        info["stroke"] = {
            "samples": count,
            "shape": str(obj.get("drawing_shape", "circle")),
            "opacity": round(float(obj.color[3]), 4),
            "average_radius": round(total / count * unit_scale() * max(obj.scale), 5),
        }
    if obj.type == "GREASEPENCIL":
        layers: list[JsonObject] = []
        layer: Any
        for layer in obj.data.layers:
            frame: Any = layer.current_frame()
            layers.append({"name": str(layer.name), "strokes": len(frame.drawing.strokes) if frame else 0})
        info["grease_pencil"] = {"layers": layers}
    identifier: object = obj.get("rhino_id")
    if isinstance(identifier, str) and identifier:
        # The same object in Rhino: its id there, and its layer path.
        info["rhino"] = {"id": identifier, "layer": str(obj.get("rhino_layer") or "")}
    return info


def _simplify(points: list[Vec3], tolerance: float) -> list[Vec3]:
    """The points a path needs to stay within `tolerance` of the given one (Ramer-Douglas-Peucker)."""
    count: int = len(points)
    if count < 3:
        return list(points)
    keep: list[bool] = [False] * count
    keep[0] = keep[-1] = True
    limit: float = tolerance * tolerance
    spans: list[tuple[int, int]] = [(0, count - 1)]
    while spans:
        first: int
        last: int
        first, last = spans.pop()
        start: Vec3 = points[first]
        along: Vec3 = (points[last][0] - start[0], points[last][1] - start[1], points[last][2] - start[2])
        length: float = along[0] * along[0] + along[1] * along[1] + along[2] * along[2]
        farthest: int = -1
        worst: float = limit
        index: int
        for index in range(first + 1, last):
            x: float = points[index][0] - start[0]
            y: float = points[index][1] - start[1]
            z: float = points[index][2] - start[2]
            if length > 1e-24:
                # Distance to the segment, so a line that doubles back or closes on itself keeps its shape.
                share: float = max(0.0, min(1.0, (x * along[0] + y * along[1] + z * along[2]) / length))
                x -= share * along[0]
                y -= share * along[1]
                z -= share * along[2]
            distance: float = x * x + y * y + z * z
            if distance > worst:
                worst, farthest = distance, index
        if farthest >= 0:
            keep[farthest] = True
            spans.append((first, farthest))
            spans.append((farthest, last))
    result: list[Vec3] = []
    for index in range(count):
        if keep[index]:
            result.append(points[index])
    return result


def _fit(points: list[Vec3], tolerance: float, most: int) -> list[Vec3]:
    """A path simplified to `tolerance`, and further until it has at most `most` points."""
    if len(points) > SAMPLE_LIMIT:
        step: int = math.ceil(len(points) / SAMPLE_LIMIT)
        points = [*points[:-1:step], points[-1]]
    result: list[Vec3] = _simplify(points, tolerance)
    # A tolerance of zero still has to grow.
    least: float = _extent(points) * 1e-4
    _attempt: int
    for _attempt in range(40):
        if len(result) <= most:
            return result
        tolerance = max(tolerance * 1.6, least)
        result = _simplify(points, tolerance)
    stride: int = math.ceil(len(result) / max(most - 1, 1))
    return [*result[:-1:stride], result[-1]]


def _extent(points: list[Vec3]) -> float:
    """Diagonal of the box around the points."""
    total: float = 0.0
    axis: int
    for axis in range(3):
        low: float = math.inf
        high: float = -math.inf
        point: Vec3
        for point in points:
            low = min(low, point[axis])
            high = max(high, point[axis])
        total += (high - low) ** 2
    return math.sqrt(total)


def _length(points: list[Vec3]) -> float:
    total: float = 0.0
    index: int
    for index in range(1, len(points)):
        total += math.dist(points[index - 1], points[index])
    return total


def _meets(points: list[Vec3], radius: float) -> bool:
    """Whether a line's ends touch, as those of a hand-drawn loop do."""
    return len(points) >= 4 and math.dist(points[0], points[-1]) <= 2.0 * radius < _length(points)


def _mesh_path(obj: Any) -> StrokePath | None:
    """The centre line a paint or pipe stroke keeps with its mesh."""
    values: Any = obj.get("drawing_samples")
    if values is None or len(values) < 18 or obj.get("drawing_preview"):
        return None
    numbers: list[float] = values.to_list() if hasattr(values, "to_list") else list(values)
    scale: float = unit_scale()
    matrix: Any = obj.matrix_world
    points: list[Vec3] = []
    total: float = 0.0
    offset: int
    for offset in range(0, len(numbers) - 8, 9):
        world: Any = matrix @ Vector((numbers[offset], numbers[offset + 1], numbers[offset + 2]))
        points.append((float(world.x) * scale, float(world.y) * scale, float(world.z) * scale))
        total += float(numbers[offset + 3])
    stretch: float = max(abs(float(obj.scale[0])), abs(float(obj.scale[1])), abs(float(obj.scale[2])))
    radius: float = total / len(points) * stretch * scale
    return StrokePath(obj, None, points, radius, _meets(points, radius), hex_color(obj.color))


def _grease_paths(obj: Any, room: int) -> tuple[list[StrokePath], int]:
    """A Grease Pencil object's strokes on its visible layers, up to `room` of them, and how many were left out."""
    scale: float = unit_scale()
    paths: list[StrokePath] = []
    skipped: int = 0
    number_in_object: int = 0
    layer: Any
    for layer in obj.data.layers:
        frame: Any = layer.current_frame()
        if frame is None:
            continue
        if layer.hide:
            # Hidden strokes keep their numbers.
            number_in_object += len(frame.drawing.strokes)
            continue
        # A layer's drawing space to world space, through its parent when it has one.
        matrix: Any = (
            layer.parent.matrix_world @ layer.matrix_parent_inverse @ layer.matrix_local
            if layer.parent is not None
            else obj.matrix_world @ layer.matrix_local
        )
        stretch: float = sum(abs(float(value)) for value in matrix.to_scale()) / 3.0
        stroke: Any
        for stroke in frame.drawing.strokes:
            number_in_object += 1
            if len(paths) >= room:
                skipped += 1
                continue
            points: list[Vec3] = []
            total: float = 0.0
            point: Any
            for point in stroke.points:
                world: Any = matrix @ point.position
                points.append((float(world.x) * scale, float(world.y) * scale, float(world.z) * scale))
                total += float(point.radius)
            if len(points) < 2:
                continue
            radius: float = max(total / len(points) * stretch + float(layer.radius_offset), 0.0) * scale
            slot: int = int(stroke.material_index)
            material: Any = obj.material_slots[slot].material if 0 <= slot < len(obj.material_slots) else None
            style: Any = material.grease_pencil if material is not None else None
            color: str = ""
            if style is not None:
                # A fill-only material shows its fill colour.
                color = hex_color(style.color if style.is_stroke_visible else style.fill_color)
            closed: bool = bool(stroke.cyclic) or _meets(points, radius)
            paths.append(StrokePath(obj, number_in_object - 1, points, radius, closed, color))
    return paths, skipped


@tool(read_only=True)
def stroke_paths(names: list[str] | None = None, tolerance: float | None = None, max_points: int = 64) -> JsonObject:
    """Read drawn strokes as 3D paths, to know exactly where a sketch is and what shape it has.

    Each paint or pipe stroke, Sketch Mesh line, and Grease Pencil stroke gives its centre line as
    points in metres, in drawing order. Paths are simplified: a straight stroke comes back as its two
    ends, and a curve keeps the points that hold its shape. `closed` means the line's ends meet.

    Args:
        names: Stroke objects to read, as named by scene_info (a Grease Pencil object holds many strokes).
            Omit to read every visible stroke.
        tolerance: How far a simplified path may leave the drawn centre line, in metres. By default a
            path stays within its stroke's own width.
        max_points: Most points per path, from 2 to 500; a longer path is simplified further.
    """
    most: int = round(number(max_points, "max_points"))
    if not 2 <= most <= 500:
        raise ToolError("max_points must be between 2 and 500")
    allowed: float | None = None
    if tolerance is not None:
        allowed = number(tolerance, "tolerance")
        if allowed < 0.0:
            raise ToolError("tolerance must not be negative")
    bpy.context.view_layer.update()
    sources: list[Any] = []
    other: list[str] = []
    obj: Any
    if names is None:
        for obj in bpy.context.scene.objects:
            if obj.visible_get() and (obj.type == "GREASEPENCIL" or obj.get("drawing_samples") is not None):
                sources.append(obj)
    else:
        name: str
        for name in names:
            obj = find_object(name)
            if obj.type == "GREASEPENCIL" or obj.get("drawing_samples") is not None:
                sources.append(obj)
            else:
                other.append(name)
    paths: list[JsonObject] = []
    used: int = 0
    omitted: int = 0
    for obj in sources:
        found: list[StrokePath] = []
        if obj.type == "GREASEPENCIL":
            skipped: int
            found, skipped = _grease_paths(obj, max(PATH_LIMIT - len(paths), 0))
            omitted += skipped
        else:
            single: StrokePath | None = _mesh_path(obj)
            if single is not None:
                found.append(single)
        path: StrokePath
        for path in found:
            if len(paths) >= PATH_LIMIT or used >= POINT_LIMIT:
                omitted += 1
                continue
            # Within the stroke's own width, and never so tight that hand wobble fills the answer.
            slack: float = allowed if allowed is not None else max(path.radius, PATH_TOLERANCE * _extent(path.points))
            simplified: list[Vec3] = _fit(path.points, slack, most)
            used += len(simplified)
            entry: JsonObject = {"object": str(path.obj.name)}
            if path.stroke is not None:
                entry["stroke"] = path.stroke
            entry.update(
                {
                    "kind": kind(path.obj),
                    "group": group_of(path.obj),
                    "radius": round(path.radius, 5),
                    "closed": path.closed,
                    "length": round(_length(path.points), 4),
                }
            )
            if path.color:
                entry["color"] = path.color
            points: list[list[float]] = []
            point: Vec3
            for point in simplified:
                points.append(rounded(point))
            entry["points"] = points
            paths.append(entry)
    result: JsonObject = {"paths": paths}
    if omitted:
        result["omitted"] = omitted
        result["note"] = "Not every stroke fits one answer: name the strokes to read, or lower max_points."
    if other:
        result["not_strokes"] = other
    return result


@tool(undo="Add shape")
def add_primitive(
    shape: Literal["cube", "sphere", "cylinder", "cone", "plane"],
    location: list[float] | None = None,
    size: float = 1.0,
    name: str = "",
) -> JsonObject:
    """Add a basic shape to the active drawing group, styled like shapes from the Create menu.

    Args:
        shape: "cube", "sphere", "cylinder", "cone", or "plane".
        location: Centre as [x, y, z] in metres; defaults to the 3D cursor when it is on, else the origin.
        size: Overall size (edge length or diameter) in metres.
        name: Object name; defaults to the shape's name.
    """
    from ..core import controller
    from ..tools import layers

    edge: float = number(size, "size")
    if edge <= 0.0:
        raise ToolError("size must be a positive number of metres")
    extent: float = to_units(edge)
    mesh: Any = bpy.data.meshes.new(name.strip() or shape.title())
    shapes: Any = bmesh.new()
    try:
        if shape == "cube":
            bmesh.ops.create_cube(shapes, size=extent)
        elif shape == "sphere":
            bmesh.ops.create_uvsphere(shapes, u_segments=24, v_segments=12, radius=extent / 2.0)
        elif shape in ("cylinder", "cone"):
            bmesh.ops.create_cone(
                shapes,
                cap_ends=True,
                cap_tris=False,
                segments=24,
                radius1=extent / 2.0,
                radius2=extent / 2.0 if shape == "cylinder" else 0.0,
                depth=extent,
            )
        elif shape == "plane":
            bmesh.ops.create_grid(shapes, x_segments=1, y_segments=1, size=extent / 2.0)
        else:
            raise ToolError("shape must be cube, sphere, cylinder, cone, or plane")
        shapes.to_mesh(mesh)
    finally:
        shapes.free()
    controller.leave_pencil()
    obj: Any = bpy.data.objects.new(mesh.name, mesh)
    layers.active_collection(bpy.context).objects.link(obj)
    if location is not None:
        obj.location = position(location, "location")
    elif get_state().cursor_active:
        obj.location = bpy.context.scene.cursor.location
    obj.color = (0.55, 0.55, 0.55, 1.0)
    obj.show_wire = True
    obj.show_all_edges = True
    bpy.context.view_layer.update()
    return _summary(obj)


@tool(undo="Transform object")
def transform_object(
    name: str,
    location: list[float] | None = None,
    rotation: list[float] | None = None,
    scale: list[float] | None = None,
) -> JsonObject:
    """Move, rotate, or scale an object. Values replace the current ones; omitted ones are kept.

    Args:
        name: Object name.
        location: New position as [x, y, z] in metres.
        rotation: New rotation as [x, y, z] Euler angles in degrees.
        scale: New scale factors as [x, y, z].
    """
    obj: Any = find_object(name)
    if _locked(obj):
        raise ToolError(f"{name} is locked; unlock it or its group first")
    if location is not None:
        obj.location = position(location, "location")
    if rotation is not None:
        angles: tuple[float, float, float] = vector(rotation, "rotation")
        obj.rotation_euler = (math.radians(angles[0]), math.radians(angles[1]), math.radians(angles[2]))
    if scale is not None:
        obj.scale = vector(scale, "scale")
    bpy.context.view_layer.update()
    return _summary(obj)


@tool(undo="Delete objects")
def delete_objects(names: list[str]) -> JsonObject:
    """Delete objects by name. Locked objects are kept.

    Args:
        names: Names of the objects to delete.
    """
    from ..core import controller

    controller.leave_pencil()
    deleted: list[str] = []
    locked: list[str] = []
    missing: list[str] = []
    name: str
    for name in names:
        obj: Any = bpy.data.objects.get(name)
        if obj is None:
            missing.append(name)
        elif _locked(obj):
            locked.append(name)
        else:
            bpy.data.objects.remove(obj, do_unlink=True)
            deleted.append(name)
    return {"deleted": deleted, "locked": locked, "missing": missing}


@tool(undo="Select objects")
def select_objects(names: list[str]) -> JsonObject:
    """Replace the selection with the named objects; an empty list clears it. The first becomes active.

    Args:
        names: Names of the objects to select.
    """
    from ..core import controller

    controller.leave_pencil()
    view_layer: Any = bpy.context.view_layer
    obj: Any
    for obj in view_layer.objects:
        obj.select_set(False)
    selected: list[str] = []
    skipped: list[str] = []
    name: str
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is None or _locked(obj) or not obj.visible_get():
            skipped.append(name)
            continue
        obj.select_set(True)
        if not selected:
            view_layer.objects.active = obj
        selected.append(name)
    return {"selected": selected, "skipped": skipped}
