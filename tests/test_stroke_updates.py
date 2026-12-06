"""Incremental stroke geometry and upload scheduling without starting Blender."""

from __future__ import annotations

import importlib.util
import math
import sys
import unittest
from importlib import import_module
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from drawing_app.tools.drawing import DrawingController
    from drawing_app.tools.geometry import PipeCache, Sample
    from drawing_app.tools.live_pipe import LivePipe
    from drawing_app.tools.mesh_arrays import MeshArrays

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

ROOT: Path = Path(__file__).resolve().parents[1]


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


def load_geometry() -> ModuleType:
    state: ModuleType = ModuleType("_stroke_test.core.state")
    setattr(state, "Vec3", tuple[float, float, float])
    with patch.dict(sys.modules, {state.__name__: state}):
        return module("_stroke_test.tools.geometry", "app/drawing_app/tools/geometry.py")


def load_arrays(geometry: ModuleType) -> ModuleType:
    state: ModuleType = ModuleType("_stroke_test.core.state")
    setattr(state, "Vec3", tuple[float, float, float])
    with patch.dict(sys.modules, {state.__name__: state, geometry.__name__: geometry}):
        return module("_stroke_test.tools.mesh_arrays", "app/drawing_app/tools/mesh_arrays.py")


class StrokeUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.geometry: ModuleType = load_geometry()
        self.arrays: ModuleType = load_arrays(self.geometry)
        self.samples: list[Sample] = []
        index: int
        for index in range(90):
            self.samples.append(
                self.geometry.Sample(
                    (math.sin(index * 0.13), math.cos(index * 0.07), index * 0.03),
                    0.04 + index * 0.0001,
                    0.8,
                    0.4 + index * 0.003,
                )
            )

    def test_incremental_pipe_matches_full_geometry_with_pressure_and_turns(self) -> None:
        shape: str
        for shape in ("circle", "square", "triangle"):
            cache: PipeCache = self.geometry.PipeCache()
            count: int
            for count in (1, 2, 3, 15, 16, 45, 90):
                with self.subTest(shape=shape, samples=count):
                    self.assertEqual(
                        self.geometry.pipe_mesh(self.samples[:count], shape, cache),
                        self.geometry.pipe_mesh(self.samples[:count], shape),
                    )
            self.assertEqual(self.geometry.pipe_mesh([], shape, cache), ([], [], []))

    def test_pipe_cache_restarts_when_shape_or_stroke_changes(self) -> None:
        cache: PipeCache = self.geometry.PipeCache()
        self.geometry.pipe_mesh(self.samples, "circle", cache)
        self.assertEqual(
            self.geometry.pipe_mesh(self.samples, "triangle", cache), self.geometry.pipe_mesh(self.samples, "triangle")
        )
        self.assertEqual(
            self.geometry.pipe_mesh(self.samples[:10], "triangle", cache),
            self.geometry.pipe_mesh(self.samples[:10], "triangle"),
        )

    def assert_arrays(self, first: MeshArrays, second: MeshArrays) -> None:
        name: str
        for name in ("positions", "corners", "starts", "alphas"):
            self.assertTrue(np.array_equal(getattr(first, name), getattr(second, name)), name)

    def test_geometry_loads_without_numpy_for_the_fill_worker(self) -> None:
        self.assertFalse(hasattr(self.geometry, "np"))

    def test_pipe_arrays_are_the_pipe_mesh_without_a_list_entry_per_face(self) -> None:
        shape: str
        for shape in ("circle", "square", "triangle"):
            count: int
            for count in (0, 1, 2, 3, 45, 90):
                with self.subTest(shape=shape, samples=count):
                    cache: PipeCache = self.geometry.PipeCache()
                    self.geometry.extend_pipe(self.samples[:count], shape, cache)
                    whole: MeshArrays = self.arrays.pipe_arrays(self.samples[:count], shape, cache, 0, count - 1)
                    self.assert_arrays(
                        whole, self.arrays.mesh_arrays(*self.geometry.pipe_mesh(self.samples[:count], shape))
                    )
                    # Blender copies whole arrays only when their element types are exactly its own.
                    self.assertEqual(
                        (whole.positions.dtype, whole.corners.dtype.char, whole.starts.dtype.char),
                        (np.float32, "i", "i"),
                    )

    def test_pipe_sections_cap_only_the_strokes_own_ends(self) -> None:
        shape: str
        for shape in ("circle", "square"):
            sides: int = len(self.geometry.profile(shape))
            cap_faces: int = 6 * sides if shape == "circle" else 1
            cap_points: int = 5 * sides + 1 if shape == "circle" else 0
            cache: PipeCache = self.geometry.PipeCache()
            self.geometry.extend_pipe(self.samples, shape, cache)
            total: int = len(self.samples)
            first: int
            last: int
            for first, last in ((0, 30), (30, 60), (60, total - 1), (0, total - 1), (40, 40)):
                with self.subTest(shape=shape, first=first, last=last):
                    section: MeshArrays = self.arrays.pipe_arrays(self.samples, shape, cache, first, last)
                    ends: int = int(first == 0) + int(last == total - 1)
                    rings: int = last - first + 1
                    self.assertEqual(len(section.starts), (rings - 1) * sides + ends * cap_faces)
                    self.assertEqual(len(section.alphas), rings * sides + ends * cap_points)
                    # Its rings are the whole pipe's own rings, so neighbouring sections meet exactly.
                    self.assertTrue(
                        np.array_equal(
                            section.positions[: rings * sides * 3],
                            np.array(cache.points[first * sides : (last + 1) * sides], dtype=np.float32).reshape(-1),
                        )
                    )
                    # One ring partway along has no faces of its own.
                    self.assertEqual(len(section.corners) == 0, rings == 1 and ends == 0)
                    if len(section.corners):
                        self.assertLess(int(section.corners.max()), len(section.alphas))

    def test_minimum_spacing_keeps_a_faint_stylus_touch_from_packing_samples(self) -> None:
        heavy: Sample = self.geometry.Sample((0.0, 0.0, 0.0), 0.02, 1.0, 1.0)
        far: Sample = self.geometry.Sample((0.1, 0.0, 0.0), 0.02, 1.0, 1.0)
        faint: Sample = self.geometry.Sample((0.1, 0.0, 0.0), 1e-6, 1.0, 1.0)
        # Full pressure: a fifth of the radius apart, with or without the minimum.
        self.assertEqual(len(self.geometry.resample(heavy, far)), 25)
        self.assertEqual(self.geometry.resample(heavy, far, 0.001), self.geometry.resample(heavy, far))
        # Almost no pressure used to fill the 1,024-sample limit of one pointer move.
        self.assertEqual(len(self.geometry.resample(heavy, faint)), 1024)
        spaced: list[Sample] = self.geometry.resample(heavy, faint, 0.001)
        self.assertEqual(len(spaced), 100)
        # The stroke still thins to the touch's own radius where it ends.
        self.assertEqual(spaced[-1].position, faint.position)
        self.assertAlmostEqual(spaced[-1].radius, faint.radius, places=12)

    def load_live_pipe(self, objects: list[SimpleNamespace]) -> ModuleType:
        """tools/live_pipe.py with a stand-in Blender whose new objects are recorded."""

        def new_mesh(name: str) -> SimpleNamespace:
            return SimpleNamespace(name=name, materials=[], clear_geometry=MagicMock())

        def new_object(name: str, mesh: SimpleNamespace) -> MagicMock:
            obj: MagicMock = MagicMock()
            obj.name, obj.data = name, mesh
            objects.append(cast(SimpleNamespace, obj))
            return obj

        def remove_object(obj: SimpleNamespace, do_unlink: bool = False) -> None:
            objects.remove(obj)

        fake: MagicMock = MagicMock()
        fake.data.meshes.new.side_effect = new_mesh
        fake.data.objects.new.side_effect = new_object
        fake.data.objects.remove.side_effect = remove_object
        blender: ModuleType = ModuleType("_stroke_test.core.blender")
        setattr(blender, "bpy", fake)
        state: ModuleType = ModuleType("_stroke_test.core.state")
        setattr(state, "Vec3", tuple[float, float, float])
        setattr(state, "Brush", MagicMock())
        modules: dict[str, ModuleType] = {
            blender.__name__: blender,
            state.__name__: state,
            "_stroke_test.tools.geometry": self.geometry,
            "_stroke_test.tools.mesh_arrays": self.arrays,
        }
        with patch.dict(sys.modules, modules):
            return module("_stroke_test.tools.live_pipe", "app/drawing_app/tools/live_pipe.py")

    def test_live_pipe_rebuilds_only_its_newest_samples_and_writes_each_part_once(self) -> None:
        objects: list[SimpleNamespace] = []
        live_pipe: ModuleType = self.load_live_pipe(objects)
        tail: int = live_pipe.TAIL
        samples: list[Sample] = []
        index: int
        for index in range(tail * 40):
            samples.append(self.geometry.Sample((index * 0.01, math.sin(index * 0.05), 0.0), 0.03, 1.0, 1.0))
        stroke: SimpleNamespace = SimpleNamespace(data=SimpleNamespace(materials=["ink"]), color=(0.0, 0.0, 0.0, 1.0))
        brush: SimpleNamespace = SimpleNamespace(shape="circle", color=(0.1, 0.2, 0.3))
        live: LivePipe = cast("LivePipe", live_pipe.LivePipe(MagicMock(), stroke, brush))
        writes: list[tuple[object, int]] = []

        def record(mesh: object, arrays: MeshArrays, _color: object, _smooth: bool) -> None:
            writes.append((mesh, len(arrays.alphas) // 16))

        with patch.object(live_pipe, "upload_mesh", side_effect=record):
            shown: int
            for shown in range(1, len(samples) + 1, 7):
                live.update(samples[:shown])
                # However long the stroke, its own mesh holds the newest samples and little more.
                self.assertIs(writes[-1][0], stroke.data)
                self.assertLessEqual(writes[-1][1], tail + 7 + 12)
            parked: dict[int, int] = {}
            mesh: object
            for mesh, _rings in writes:
                if mesh is not stroke.data:
                    parked[id(mesh)] = parked.get(id(mesh), 0) + 1
            # Every settled length went into a spare object of its own, once.
            self.assertGreaterEqual(len(parked), 36)
            self.assertEqual(set(parked.values()), {1})
            # Spares come in batches, and carry what makes rays and tools pass them by.
            self.assertEqual(len(objects), 64)
            spare: SimpleNamespace = objects[0]
            self.assertEqual(spare.data.materials, ["ink"])
            cast(MagicMock, spare).__setitem__.assert_any_call("drawing_preview", True)
            cast(MagicMock, spare).__setitem__.assert_any_call(live_pipe.PART, True)
            # Finishing writes the whole pipe into the stroke's object and removes every spare.
            writes.clear()
            live.settle(samples)
            self.assertEqual(writes, [(stroke.data, len(samples) + 10)])
            self.assertEqual(objects, [])
            live.update(samples)
            self.assertGreater(len(objects), 0)
            live.cancel()
            self.assertEqual(objects, [])

    def test_pending_samples_flush_once_without_more_mouse_events(self) -> None:
        modules: dict[str, ModuleType] = {"_stroke_test.tools.geometry": self.geometry}
        name: str
        for name in (
            "core.blender",
            "core.state",
            "tools",
            "tools.canvas",
            "tools.glue_gun",
            "tools.live_pipe",
            "tools.mesh_arrays",
            "tools.preview",
            "tools.surface",
        ):
            modules["_stroke_test." + name] = ModuleType("_stroke_test." + name)
        for name in ("LivePipe", "upload_mesh"):
            setattr(modules["_stroke_test.tools.live_pipe"], name, MagicMock())
        for name in ("GlueGun", "Placed", "Trace"):
            setattr(modules["_stroke_test.tools.glue_gun"], name, MagicMock())
        for name in ("MeshArrays", "mesh_arrays", "pipe_arrays"):
            setattr(modules["_stroke_test.tools.mesh_arrays"], name, MagicMock())
        state: ModuleType = modules["_stroke_test.core.state"]
        setattr(state, "Vec3", tuple[float, float, float])
        setattr(state, "get_state", MagicMock(return_value=SimpleNamespace(fps_limit=60)))
        setattr(state, "NOZZLE_TOOLS", ("printer", "extruder"))
        setattr(state, "STROKE_TOOLS", ("paint", "pipe", "printer", "extruder", "sketch"))
        setattr(state, "PIPE_TOOLS", ("pipe", "sketch"))
        for name in ("AppState", "Brush"):
            setattr(state, name, MagicMock())
        blender: ModuleType = modules["_stroke_test.core.blender"]
        setattr(blender, "Vector", MagicMock())
        setattr(blender, "bpy", MagicMock())
        setattr(modules["_stroke_test.tools"], "canvas", modules["_stroke_test.tools.canvas"])
        setattr(modules["_stroke_test.tools"], "glue_gun", modules["_stroke_test.tools.glue_gun"])
        setattr(modules["_stroke_test.tools"], "layers", MagicMock())
        setattr(modules["_stroke_test.tools.canvas"], "Hit", MagicMock())
        setattr(modules["_stroke_test.tools.canvas"], "place_cursor", MagicMock())
        setattr(modules["_stroke_test.tools.preview"], "BrushPreview", MagicMock())
        setattr(modules["_stroke_test.tools.surface"], "PaintSurface", MagicMock())
        with patch.dict(sys.modules, modules):
            drawing: ModuleType = module("_stroke_test.tools.drawing", "app/drawing_app/tools/drawing.py")
            controller: DrawingController = cast("DrawingController", drawing.DrawingController())
        controller._object = MagicMock()
        controller._area = MagicMock()
        controller._samples = list(self.samples)
        upload: MagicMock
        with patch.object(drawing, "write_mesh") as upload, patch.object(drawing.time, "monotonic", return_value=1.0):
            controller.tick()
            controller.tick()
            controller._upload()
            upload.assert_called_once()
        controller._samples.append(self.samples[-1])
        with patch.object(drawing, "write_mesh") as upload, patch.object(drawing.time, "monotonic", return_value=1.02):
            controller.tick()
            upload.assert_called_once()


if __name__ == "__main__":
    unittest.main()
