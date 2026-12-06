"""A pipe while it is drawn, array mesh uploads, and shared ink materials inside a real Blender (background mode)."""

from __future__ import annotations

import json
import math
import random
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from drawing_app.core.blender import bpy
from drawing_app.core.state import ROOT, Brush, Vec3, get_state
from drawing_app.tools import canvas, drawing, layers
from drawing_app.tools.canvas import Hit
from drawing_app.tools.drawing import DrawingController
from drawing_app.tools.geometry import Face, Sample, pipe_mesh, resample
from drawing_app.tools.live_pipe import PART, TAIL, LivePipe

np: Any = import_module("numpy")

FaceKey = tuple[tuple[float, float, float], ...]


def stroke(count: int, seed: int, pressure: bool) -> list[Sample]:
    """A wandering stroke; with pressure its radius and opacity change along it."""
    rng: random.Random = random.Random(seed)
    samples: list[Sample] = []
    x: float = 0.0
    y: float = 0.0
    heading: float = 0.0
    _index: int
    for _index in range(count):
        heading += rng.uniform(-0.4, 0.4)
        x += math.cos(heading) * 0.01
        y += math.sin(heading) * 0.01
        radius: float = 0.03 * (rng.uniform(0.2, 1.0) if pressure else 1.0)
        opacity: float = rng.uniform(0.0, 1.0) if pressure else 0.7
        samples.append(Sample((x, y, rng.uniform(-0.002, 0.002)), radius, 0.8, opacity))
    return samples


def face_keys(mesh: Any) -> list[FaceKey]:
    """Each face as its rounded corner positions, whatever the vertex numbering."""
    co: Any = np.zeros(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    points: Any = np.round(co.reshape(-1, 3).astype(np.float64), 6)
    keys: list[FaceKey] = []
    face: Any
    for face in mesh.polygons:
        corners: list[tuple[float, float, float]] = []
        vertex: int
        for vertex in face.vertices:
            corners.append((float(points[vertex][0]), float(points[vertex][1]), float(points[vertex][2])))
        keys.append(tuple(sorted(corners)))
    return keys


def parts() -> list[Any]:
    found: list[Any] = []
    obj: Any
    for obj in bpy.data.objects:
        if obj.get(PART):
            found.append(obj)
    return found


def expect_mesh(mesh: Any, samples: list[Sample], brush: Brush, label: str) -> None:
    """The mesh holds exactly the pipe's vertices, faces, ink, opacity levels, and shading."""
    points: list[Vec3]
    faces: list[Face]
    alphas: list[float]
    points, faces, alphas = pipe_mesh(samples, brush.shape)
    assert len(mesh.vertices) == len(points) and len(mesh.polygons) == len(faces), label
    co: Any = np.zeros(len(points) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    assert np.array_equal(co, np.array(points, dtype=np.float32).reshape(-1)), label
    loops: Any = np.zeros(len(mesh.loops), dtype=np.intc)
    mesh.loops.foreach_get("vertex_index", loops)
    flat: list[int] = []
    levels: list[int] = []
    face: Face
    for face in faces:
        flat.extend(face)
        total: float = 0.0
        index: int
        for index in face:
            total += alphas[index]
        levels.append(min(15, max(0, round(total / max(1, len(face)) * 15.0))))
    assert loops.tolist() == flat, label
    slots: Any = np.zeros(len(faces), dtype=np.intc)
    mesh.polygons.foreach_get("material_index", slots)
    assert slots.tolist() == levels, label
    smooth: Any = np.zeros(len(faces), dtype=bool)
    mesh.polygons.foreach_get("use_smooth", smooth)
    assert bool(smooth.all()) == (brush.shape == "circle") and bool(smooth.any()) == (brush.shape == "circle"), label
    ink: Any = np.zeros(len(points) * 4, dtype=np.float32)
    mesh.color_attributes["Ink"].data.foreach_get("color", ink)
    expected: Any = np.empty((len(points), 4), dtype=np.float32)
    expected[:, :3] = brush.color
    expected[:, 3] = alphas
    assert np.array_equal(ink, expected.reshape(-1)), label


def main() -> None:
    report: dict[str, object] = {"passed": False}
    checks: Path = ROOT / ".checks"
    context: Any = bpy.context
    scene: Any = context.scene
    layers.ensure_scene(context)
    try:
        # --- 1) UPLOADS: the arrays leave the mesh the pipe's lists describe ---

        shape: str
        for shape in ("circle", "square", "triangle"):
            count: int
            for count in (1, 2, 3, 40):
                samples: list[Sample] = stroke(count, count, pressure=True)
                brush: Brush = Brush(shape=shape, color=(0.2, 0.4, 0.6), opacity=0.7)
                obj: Any = drawing.stroke_object(context, "pipe", brush)
                drawing.write_mesh(obj, samples, brush, "pipe")
                expect_mesh(obj.data, samples, brush, f"{shape} {count}")
                # A used mesh is replaced, not added to.
                drawing.write_mesh(obj, samples[: max(1, count // 2)], brush, "pipe")
                drawing.write_mesh(obj, samples, brush, "pipe")
                expect_mesh(obj.data, samples, brush, f"{shape} {count} again")
        report["array_upload_matches_the_pipe"] = True

        # --- 2) LIVE PIPE: the parked parts and the stroke's own mesh are the whole pipe, no more ---

        for shape in ("circle", "square"):
            samples = stroke(TAIL * 7, 99, pressure=True)
            brush = Brush(shape=shape, color=(0.2, 0.4, 0.6))
            obj = drawing.stroke_object(context, "pipe", brush)
            live: LivePipe = LivePipe(scene, obj, brush)
            rng: random.Random = random.Random(5)
            shown: int = 1
            largest: int = 0
            while True:
                live.update(samples[:shown])
                whole: Any = bpy.data.meshes.new("Whole")
                holder: Any = SimpleNamespace(data=whole)
                drawing.write_mesh(holder, samples[:shown], brush, "pipe")
                found: list[FaceKey] = face_keys(obj.data)
                largest = max(largest, len(obj.data.polygons))
                part: Any
                for part in parts():
                    found.extend(face_keys(part.data))
                    assert part.get("drawing_preview") and part.hide_select and part.name not in layer_objects(context)
                assert sorted(found) == sorted(face_keys(whole)), (shape, shown)
                bpy.data.meshes.remove(whole)
                if shown == len(samples):
                    break
                shown = min(len(samples), shown + rng.choice((1, 2, 5, 37, 60)))
            assert len(parts()) > 0, "a long stroke parks its settled length"
            # The stroke's own mesh stays short however long the stroke is.
            sides: int = 16 if shape == "circle" else 4
            assert largest <= (TAIL + 60 + 12) * sides, (largest, shape)
            # Shorter samples restart the stroke: nothing is left parked.
            live.update(samples[:3])
            assert not parts()
            live.update(samples)
            # A save writes the whole pipe into the stroke's object, and drawing goes on.
            live.settle(samples[:-40])
            assert not parts()
            expect_mesh(obj.data, samples[:-40], brush, f"settled early {shape}")
            live.update(samples)
            live.settle(samples)
            assert not parts()
            expect_mesh(obj.data, samples, brush, f"settled {shape}")
            live.update(samples)
            assert parts()
            live.cancel()
            assert not parts()
        report["live_pipe_is_the_whole_pipe"] = True

        # --- 3) THE CONTROLLER: a long stroke, its finish, and a cancelled one ---

        def fake_hit(_context: Any, _event: Any, _area: Any, _region: Any, placing: bool = False) -> Hit:
            return Hit((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), "ground")

        original_hit: Any = canvas.hit
        canvas.hit = fake_hit
        try:
            state: Any = get_state()
            state.tool = "pipe"
            state.brush.shape = "circle"
            state.brush.radius = 0.02
            state.brush.pressure_size = False
            area: Any = next(item for item in context.screen.areas if item.type == "VIEW_3D")
            region: Any = next(item for item in area.regions if item.type == "WINDOW")
            press: Any = SimpleNamespace(
                type="LEFTMOUSE", value="PRESS", pressure=1.0, is_tablet=False, mouse_x=100, mouse_y=100
            )
            controller: DrawingController = DrawingController()
            before: int = len(bpy.data.objects)
            assert controller.begin(context, press, area, region)
            drawn: Any = controller._object
            end: Sample = Sample((0.004 * TAIL * 3, 0.0, 0.0), 0.02, 1.0, 1.0)
            controller._samples.extend(resample(controller._samples[-1], end))
            controller._upload()
            assert len(parts()) > 0 and len(drawn.data.polygons) < (TAIL + 12) * 16
            controller.flush()
            assert not parts() and len(bpy.data.objects) == before + 1
            controller._upload()
            controller._finish(context)
            assert not parts() and len(bpy.data.objects) == before + 1 and not drawn.get("drawing_preview")
            expect_mesh(drawn.data, list_samples(drawn), Brush(shape="circle", color=state.brush.color), "finished")
            assert controller.begin(context, press, area, region)
            controller._samples.extend(resample(controller._samples[-1], end))
            controller._upload()
            assert parts()
            controller.cancel()
            assert not parts() and len(bpy.data.objects) == before + 1
            controller.destroy()
        finally:
            canvas.hit = original_hit
        report["controller_finishes_and_cancels_long_strokes"] = True

        # --- 4) INKS: strokes of one colour share sixteen materials; old drawings are moved onto them ---

        red: Brush = Brush(color=(0.9, 0.1, 0.1))
        blue: Brush = Brush(color=(0.1, 0.1, 0.9))
        materials: int = len(bpy.data.materials)
        first: Any = drawing.stroke_object(context, "pipe", red)
        assert len(bpy.data.materials) == materials + 16
        second: Any = drawing.stroke_object(context, "paint", red)
        other: Any = drawing.stroke_object(context, "pipe", blue)
        assert len(bpy.data.materials) == materials + 32
        level: int
        for level in range(16):
            item: Any = first.data.materials[level]
            assert item == second.data.materials[level] and item != other.data.materials[level]
            assert tuple(round(float(value), 4) for value in item.diffuse_color) == (
                0.9,
                0.1,
                0.1,
                round(level / 15, 4),
            )
            assert item.name.startswith(f"Drawing Ink {level:02d}") and item.surface_render_method == "DITHERED"
        # As a drawing saved before inks were shared: every stroke with sixteen materials of its own.
        legacy: list[Any] = []
        colors: list[Vec3] = [(0.3, 0.6, 0.2), (0.3, 0.6, 0.2), (0.3, 0.6, 0.2), (0.7, 0.2, 0.5)]
        color: Vec3
        for color in colors:
            old: Any = drawing.stroke_object(context, "pipe", Brush(color=color))
            for level in range(16):
                private: Any = drawing.material(Brush(color=color, opacity=level / 15.0))
                private.name = f"Drawing Ink {level:02d}"
                old.data.materials[level] = private
            legacy.append(old)
        # Such a drawing has no shared inks of these colours yet.
        for item in tuple(bpy.data.materials):
            if item.users == 0 and item.get(drawing.INK):
                bpy.data.materials.remove(item)
        # One that a script changed keeps its own material.
        edited: Any = legacy[1].data.materials[9]
        edited.node_tree.nodes.new("ShaderNodeRGB")
        looks: list[list[tuple[float, ...]]] = []
        for old in legacy:
            looks.append([tuple(float(value) for value in entry.diffuse_color) for entry in old.data.materials])
        orphans: int = len(bpy.data.materials)
        went: int = drawing.share_inks()
        # The first stroke of each colour keeps its materials for all to share; the changed one stays too.
        assert went == 2 * 16 - 1, went
        assert len(bpy.data.materials) == orphans - went
        index: int
        for index, old in enumerate(legacy):
            assert [tuple(float(value) for value in entry.diffuse_color) for entry in old.data.materials] == looks[
                index
            ]
        assert legacy[1].data.materials[9] == edited and legacy[0].data.materials[9] == legacy[2].data.materials[9]
        assert legacy[0].data.materials[3] == legacy[1].data.materials[3] != legacy[3].data.materials[3]
        # A new stroke of an old colour joins the same materials, and a second pass finds nothing to do.
        joined: Any = drawing.stroke_object(context, "pipe", Brush(color=colors[0]))
        assert joined.data.materials[3] == legacy[0].data.materials[3]
        assert drawing.share_inks() == 0
        report["inks_are_shared_and_old_drawings_join_them"] = True
        report["passed"] = True
    finally:
        (checks / "live-pipe-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Live pipe passed")


def layer_objects(context: Any) -> set[str]:
    """Names the Layers panel lists."""
    names: set[str] = set()
    row: layers.LayerRow
    for row in layers.layer_rows(context):
        if row.key.startswith("object:"):
            names.add(row.key.removeprefix("object:"))
    return names


def list_samples(obj: Any) -> list[Sample]:
    """A finished stroke's stored samples."""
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


main()
