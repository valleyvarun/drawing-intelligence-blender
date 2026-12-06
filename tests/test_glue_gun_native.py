"""Glue gun inside a real Blender (background mode).

Pipes are read from the scene as they lie, what covers them is found with the scene's own rays, and a placed
stroke becomes a pipe object. The strokes are drawn through a camera of numpy, since a background Blender has
no drawn viewport; tests/test_glue_gun_ui.py draws them with the pointer in a window.
"""

from __future__ import annotations

import json
import math
import sys
import time
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, TypeAlias

from drawing_app.core.blender import Vector, bpy
from drawing_app.core.state import ROOT, Brush
from drawing_app.tools import drawing, glue_gun, layers
from drawing_app.tools.drawing import DrawingController
from drawing_app.tools.geometry import Sample, resample
from drawing_app.tools.glue_geometry import Curve, View
from drawing_app.tools.glue_gun import GlueGun, Placed, Trace

np: Any = import_module("numpy")

# The camera and the pointer's path are shared with the lightweight tests beside this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))
shared: ModuleType = import_module("test_glue_gun")

Point: TypeAlias = tuple[float, float, float]
Pixel: TypeAlias = tuple[float, float]


class Camera(Protocol):
    """The camera of tests/test_glue_gun.py, as far as it is used here."""

    matrix: Any
    width: float
    height: float
    perspective: bool
    target: Any
    forward: Any

    def ray(self, pixel: Pixel) -> tuple[Any, Any]: ...


RADIUS: float = 0.02


def pipe(context: Any, start: Point, end: Point, radius: float = RADIUS) -> Any:
    """A finished pipe from one place to another, made the way a drawn one is."""
    brush: Brush = Brush(radius=radius)
    samples: list[Sample] = [Sample(start, radius, 1.0, 1.0)]
    samples.extend(resample(samples[0], Sample(end, radius, 1.0, 1.0)))
    obj: Any = drawing.stroke_object(context, "pipe", brush)
    drawing.write_mesh(obj, samples, brush, "pipe")
    drawing.store_samples(obj, samples)
    return obj


def traced(context: Any, camera: Camera, pixels: list[Pixel], on_canvas: list[Sample] | None = None) -> Trace:
    """A stroke as the glue gun records it: the pointer's pixels and their lines of sight."""
    area: Any = next(item for item in context.screen.areas if item.type == "VIEW_3D")
    region: Any = next(item for item in area.regions if item.type == "WINDOW")
    result: Trace = Trace(
        context.scene,
        area,
        region,
        Brush(radius=RADIUS),
        View(camera.matrix, camera.width, camera.height),
        camera.perspective,
        RADIUS * 0.05,
        np.array(camera.target),
        np.array(camera.forward),
    )
    pixel: Pixel
    for pixel in pixels:
        origin: Any
        direction: Any
        origin, direction = camera.ray(pixel)
        result.pixels.append(pixel)
        result.origins.append((float(origin[0]), float(origin[1]), float(origin[2])))
        result.directions.append((float(direction[0]), float(direction[1]), float(direction[2])))
        result.sheet.append((float(origin[0]), float(origin[1]), float(origin[2])))
        result.marks.append(Sample((0.0, 0.0, 0.0), RADIUS, 1.0, 1.0))
    result.canvas = on_canvas if on_canvas is not None else []
    return result


def placed(gun: GlueGun, budget: float = math.inf) -> tuple[Placed, int]:
    """Run frames until the first waiting stroke has its place; returns it and the frames it took."""
    frames: int = 0
    while True:
        frames += 1
        found: Placed | None = gun.step(budget)
        if found is not None:
            return found, frames


def off_plane(samples: list[Sample], point: Point, normal: Any) -> float:
    """The farthest any sample lies from a plane."""
    worst: float = 0.0
    sample: Sample
    for sample in samples:
        worst = max(worst, abs(float((np.array(sample.position) - np.array(point)) @ normal)))
    return worst


def stored(obj: Any) -> list[Sample]:
    values: Any = obj["drawing_samples"]
    samples: list[Sample] = []
    index: int
    for index in range(0, len(values), 9):
        samples.append(
            Sample(
                (float(values[index]), float(values[index + 1]), float(values[index + 2])),
                float(values[index + 3]),
                float(values[index + 4]),
                float(values[index + 5]),
                (float(values[index + 6]), float(values[index + 7]), float(values[index + 8])),
            )
        )
    return samples


def main() -> None:
    report: dict[str, object] = {"passed": False}
    checks: Path = ROOT / ".checks"
    context: Any = bpy.context
    scene: Any = context.scene
    layers.ensure_scene(context)
    camera: Camera = shared.Camera((0.0, -6.0, 5.0), (0.0, 0.0, 0.0))
    try:
        # --- 1) READING: a pipe's centre line as it lies in the scene, moved, turned, and scaled ---

        assert not glue_gun.has_pipes(context)
        line: Any = pipe(context, (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0))
        post: Any = pipe(context, (1.0, 0.0, 0.0), (1.0, 0.0, 2.0))
        context.view_layer.update()
        assert glue_gun.has_pipes(context)
        moved: Any = pipe(context, (0.0, 0.0, 0.0), (0.5, 0.0, 0.0))
        moved.location = (5.0, 6.0, 1.0)
        moved.rotation_euler = (0.3, 0.2, 0.5)
        moved.scale = (2.0, 2.0, 2.0)
        context.view_layer.update()
        curve: Curve | None = glue_gun._curve(moved)
        assert curve is not None and curve.name == moved.name
        kept: list[Sample] = stored(moved)
        assert len(curve.points) == len(kept) > 100
        index: int
        for index in (0, len(kept) // 2, len(kept) - 1):
            expected: Any = moved.matrix_world @ Vector(kept[index].position)
            assert float(np.abs(curve.points[index] - np.array(expected)).max()) < 1e-6, index
            assert abs(float(curve.radii[index]) - 2.0 * RADIUS) < 1e-6
        # Hidden pipes and strokes still being drawn are nothing to glue to.
        moved.hide_set(True)
        unfinished: Any = drawing.stroke_object(context, "pipe", Brush())
        search: Any = glue_gun._curves()
        names: list[str] = []
        done: StopIteration
        try:
            while True:
                next(search)
        except StopIteration as done:
            names = [item.name for item in done.value]
        assert sorted(names) == sorted([line.name, post.name]), names
        bpy.data.objects.remove(unfinished, do_unlink=True)
        report["pipes_are_read_as_they_lie"] = True

        # --- 2) PLACING: from the line on the ground to the post, on the plane through both ---

        gun: GlueGun = GlueGun()
        pixels: list[Pixel] = shared.drawn(camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        gun.submit(traced(context, camera, pixels))
        result: Placed
        frames: int
        result, frames = placed(gun)
        assert result.glued == (line.name, post.name), result.glued
        assert not gun.waiting
        normal: Any = np.cross((0.0, 1.0, 0.0), (2.0, 0.0, 1.5))
        normal = normal / np.linalg.norm(normal)
        assert off_plane(result.samples, (-1.0, 0.0, 0.0), normal) < 2e-2
        assert math.dist(result.samples[0].position, (-1.0, 0.0, 0.0)) < 3e-2
        assert math.dist(result.samples[-1].position, (1.0, 0.0, 1.5)) < 3e-2
        report["a_stroke_between_two_pipes_lies_on_their_plane"] = True

        # --- 3) COVERED: a wall in front of the post hides it, so the stroke keeps to the canvas ---

        wall_mesh: Any = bpy.data.meshes.new("Wall")
        wall_mesh.from_pydata(
            [(0.6, -0.4, 0.0), (1.4, -0.4, 0.0), (1.4, -0.4, 2.2), (0.6, -0.4, 2.2)], [], [(0, 1, 2, 3)]
        )
        wall: Any = bpy.data.objects.new("Wall", wall_mesh)
        scene.collection.objects.link(wall)
        context.view_layer.update()
        ground: list[Sample] = [Sample((-1.0, 0.0, 0.0), RADIUS, 1.0, 1.0), Sample((0.0, 0.0, 0.0), RADIUS, 1.0, 1.0)]
        gun.submit(traced(context, camera, pixels, ground))
        result, frames = placed(gun)
        assert result.glued is None and result.samples == ground
        # A drawing plane or a stroke still being drawn in front of it hides nothing.
        wall["drawing_plane"] = True
        gun.submit(traced(context, camera, pixels, ground))
        result, frames = placed(gun)
        assert result.glued == (line.name, post.name)
        bpy.data.objects.remove(wall, do_unlink=True)
        report["a_covered_pipe_is_not_glued_to"] = True

        # --- 4) THE CONTROLLER: the placed stroke becomes a pipe object, and the next can be glued to it ---

        controller: DrawingController = DrawingController()
        before: set[str] = {item.name for item in bpy.data.objects}
        controller._glue.submit(traced(context, camera, pixels, ground))
        # A second stroke released before the first is placed: it crosses the first, then reaches the post.
        second: list[Pixel] = shared.drawn(camera, (0.0, 0.0, 0.75), (1.0, 0.0, 0.3))
        controller._glue.submit(traced(context, camera, second, ground))
        while controller._glue.waiting:
            controller.resolve(context)
        added: list[Any] = [item for item in bpy.data.objects if item.name not in before]
        assert len(added) == 2, [item.name for item in added]
        first_stroke: Any = added[0]
        second_stroke: Any = added[1]
        item: Any
        for item in added:
            assert item.get("drawing_kind") == "pipe" and not item.get("drawing_preview")
            assert len(item.data.polygons) > 100 and len(item.data.materials) == 16
            assert item.name in layer_objects(context)
        assert off_plane(stored(first_stroke), (-1.0, 0.0, 0.0), normal) < 2e-2
        # The first stroke and the post both lie in the upright plane y = 0, and so does the second stroke.
        assert off_plane(stored(second_stroke), (0.0, 0.0, 0.0), np.array((0.0, 1.0, 0.0))) < 3e-2
        assert math.dist(stored(second_stroke)[-1].position, (1.0, 0.0, 0.3)) < 4e-2
        assert first_stroke.name in drawing.get_state().status and post.name in drawing.get_state().status
        controller.destroy()
        # The next part draws the first stroke's path again; only the line and the post are to be passed.
        for item in added:
            bpy.data.objects.remove(item, do_unlink=True)
        report["placed_strokes_are_pipes_and_can_be_glued_to"] = True

        # --- 5) A CROWDED DRAWING: the search is spread over frames, and survives a stroke being removed ---

        crowd: list[Any] = []
        row: int
        for row in range(300):
            x: float = -3.0 + (row % 60) * 0.1
            y: float = 3.0 + (row // 60) * 0.5
            crowd.append(pipe(context, (x, y, 0.0), (x, y + 0.4, 0.0)))
        context.view_layer.update()
        gun.submit(traced(context, camera, pixels, ground))
        started: float = time.perf_counter()
        result, frames = placed(gun, glue_gun.BUDGET)
        spent: float = time.perf_counter() - started
        assert result.glued == (line.name, post.name) and frames > 1, frames
        report["crowded_pipes"] = len(crowd) + 4
        report["crowded_frames"] = frames
        report["crowded_seconds"] = round(spent, 4)
        gun.submit(traced(context, camera, pixels, ground))
        started = time.perf_counter()
        result, frames = placed(gun)
        report["crowded_seconds_in_one_go"] = round(time.perf_counter() - started, 4)
        # One slice in, a pipe not yet read is removed: the rest are still read, and the stroke is placed.
        gun.submit(traced(context, camera, pixels, ground))
        assert gun.step(0.0) is None and gun.waiting
        bpy.data.objects.remove(crowd[-1], do_unlink=True)
        result, frames = placed(gun)
        assert result.glued == (line.name, post.name)
        # With the post itself gone mid-search, the stroke goes on the canvas instead.
        gun.submit(traced(context, camera, pixels, ground))
        assert gun.step(0.0) is None
        bpy.data.objects.remove(post, do_unlink=True)
        result, frames = placed(gun)
        assert result.glued is None and result.samples == ground
        gun.destroy()
        report["search_is_spread_over_frames"] = True
        report["passed"] = True
    finally:
        (checks / "glue-gun-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Glue gun passed")


def layer_objects(context: Any) -> set[str]:
    """Names the Layers panel lists."""
    names: set[str] = set()
    row: layers.LayerRow
    for row in layers.layer_rows(context):
        if row.key.startswith("object:"):
            names.add(row.key.removeprefix("object:"))
    return names


main()
