"""Glue gun: strokes passed in the view, the plane through them, and the controller's deferred stroke, without Blender."""

from __future__ import annotations

import importlib.util
import math
import sys
import unittest
from importlib import import_module
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, TypeAlias, cast
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from drawing_app.core.state import AppState
    from drawing_app.tools.drawing import DrawingController
    from drawing_app.tools.geometry import Sample
    from drawing_app.tools.glue_geometry import Contact, Curve, Glue, View

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

ROOT: Path = Path(__file__).resolve().parents[1]
Point: TypeAlias = tuple[float, float, float]
Pixel: TypeAlias = tuple[float, float]


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


def load_geometry() -> ModuleType:
    state: ModuleType = ModuleType("_glue_test.core.state")
    setattr(state, "Vec3", tuple[float, float, float])
    with patch.dict(sys.modules, {state.__name__: state}):
        return module("_glue_test.tools.glue_geometry", "app/drawing_app/tools/glue_geometry.py")


class Camera:
    """A viewport looking at a target: its projection, the pixel of a point, and the line of sight of a pixel."""

    def __init__(self, eye: Point, target: Point, perspective: bool = True) -> None:
        self.width: float = 1200.0
        self.height: float = 800.0
        self.perspective: bool = perspective
        self.eye: Any = np.array(eye, dtype=np.float64)
        self.target: Any = np.array(target, dtype=np.float64)
        forward: Any = self.target - self.eye
        self.forward: Any = forward / np.linalg.norm(forward)
        right: Any = np.cross(self.forward, (0.0, 0.0, 1.0))
        self.right: Any = right / np.linalg.norm(right)
        self.up: Any = np.cross(self.right, self.forward)
        view: Any = np.identity(4)
        view[:3, :3] = np.stack((self.right, self.up, -self.forward))
        view[:3, 3] = -view[:3, :3] @ self.eye
        aspect: float = self.width / self.height
        # Perspective: the focal factor of a 50° lens. Orthographic: half the view's height in world units.
        self.focal: float = 1.0 / math.tan(math.radians(25.0))
        self.half: float = 3.0
        window: Any = np.zeros((4, 4))
        if perspective:
            window[0, 0], window[1, 1] = self.focal / aspect, self.focal
            window[2, 2], window[2, 3], window[3, 2] = -1.0002, -0.02, -1.0
        else:
            window[0, 0], window[1, 1] = 1.0 / (self.half * aspect), 1.0 / self.half
            window[2, 2], window[2, 3], window[3, 3] = -0.002, -1.0, 1.0
        self.matrix: Any = window @ view

    def pixel(self, point: Point) -> Pixel:
        clip: Any = self.matrix @ np.array((*point, 1.0))
        return (
            float((clip[0] / clip[3] + 1.0) * 0.5 * self.width),
            float((clip[1] / clip[3] + 1.0) * 0.5 * self.height),
        )

    def ray(self, pixel: Pixel) -> tuple[Any, Any]:
        x: float = 2.0 * pixel[0] / self.width - 1.0
        y: float = 2.0 * pixel[1] / self.height - 1.0
        aspect: float = self.width / self.height
        if self.perspective:
            direction: Any = self.forward + self.right * (x * aspect / self.focal) + self.up * (y / self.focal)
            return self.eye.copy(), direction / np.linalg.norm(direction)
        return self.eye + self.right * (x * self.half * aspect) + self.up * (y * self.half), self.forward.copy()

    def rays(self, pixels: list[Pixel]) -> tuple[Any, Any]:
        origins: list[Any] = []
        directions: list[Any] = []
        pixel: Pixel
        for pixel in pixels:
            origin: Any
            direction: Any
            origin, direction = self.ray(pixel)
            origins.append(origin)
            directions.append(direction)
        return np.array(origins), np.array(directions)


def line(start: Point, end: Point, count: int = 200) -> Any:
    """Evenly spaced points from one place to another."""
    return np.linspace(np.array(start, dtype=np.float64), np.array(end, dtype=np.float64), count)


def drawn(camera: Camera, start: Point, end: Point, count: int = 30) -> list[Pixel]:
    """The pixels a pointer passes when it moves straight across the view between two places."""
    first: Pixel = camera.pixel(start)
    last: Pixel = camera.pixel(end)
    pixels: list[Pixel] = []
    index: int
    for index in range(count):
        share: float = index / (count - 1)
        pixels.append((first[0] + (last[0] - first[0]) * share, first[1] + (last[1] - first[1]) * share))
    return pixels


def always(_contact: object) -> bool:
    return True


class GlueGeometryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.geometry: ModuleType = load_geometry()
        self.camera: Camera = Camera((0.0, -6.0, 5.0), (0.0, 0.0, 0.0))

    def view(self, camera: Camera | None = None) -> View:
        used: Camera = camera if camera is not None else self.camera
        return cast("View", self.geometry.View(used.matrix, used.width, used.height))

    def curve(self, name: str, start: Point, end: Point, radius: float = 0.02) -> Curve:
        points: Any = line(start, end)
        return cast("Curve", self.geometry.Curve(name, points, np.full(len(points), radius)))

    def glued(self, pixels: list[Pixel], curves: list[Curve], camera: Camera | None = None) -> Glue | None:
        used: Camera = camera if camera is not None else self.camera
        contacts: list[Contact] = self.geometry.find(np.array(pixels), curves, self.view(used), 0.02)
        origins: Any
        directions: Any
        origins, directions = used.rays(pixels)
        return cast("Glue | None", self.geometry.glue(contacts, curves, origins, directions, always))

    def test_view_projects_points_to_the_pixels_their_lines_of_sight_pass(self) -> None:
        perspective: bool
        for perspective in (True, False):
            camera: Camera = Camera((2.0, -7.0, 4.0), (0.3, 0.2, 0.5), perspective)
            view: View = self.view(camera)
            point: Point
            for point in ((0.0, 0.0, 0.0), (1.5, -0.5, 0.7), (-2.0, 1.0, 1.5)):
                pixels: Any
                depth: Any
                pixels, depth = view.project(np.array([point]))
                expected: Pixel = camera.pixel(point)
                self.assertAlmostEqual(float(pixels[0][0]), expected[0], places=6)
                self.assertAlmostEqual(float(pixels[0][1]), expected[1], places=6)
                origin: Any
                direction: Any
                origin, direction = camera.ray(expected)
                # The point lies on the line of sight through its own pixel.
                offset: Any = np.array(point) - origin
                self.assertLess(float(np.linalg.norm(offset - direction * float(offset @ direction))), 1e-6)
                # A world unit across the view covers `scale` pixels there.
                beside: Pixel = camera.pixel((point[0] + camera.right[0], point[1] + camera.right[1], point[2]))
                self.assertAlmostEqual(float(view.scale(depth)[0]), beside[0] - expected[0], delta=1e-3)

    def test_a_view_is_the_same_when_only_its_clip_distances_change(self) -> None:
        view: View = self.view()
        matrix: Any = self.camera.matrix.copy()
        matrix[2] *= 3.0
        self.assertTrue(view.same(self.geometry.View(matrix, self.camera.width, self.camera.height)))
        self.assertFalse(view.same(self.view(Camera((0.01, -6.0, 5.0), (0.0, 0.0, 0.0)))))
        self.assertFalse(view.same(self.geometry.View(self.camera.matrix, self.camera.width + 1.0, self.camera.height)))

    def test_a_pipe_with_many_samples_to_a_pixel_is_passed_where_a_coarse_one_is(self) -> None:
        pixels: list[Pixel] = drawn(self.camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0))
        # The path is straight on the ground, so it crosses x = -1 at a known place.
        crossing: float = 0.3 - 0.5 * (0.6 / 3.3)
        count: int
        for count in (40, 400, 40000):
            points: Any = line((-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0), count)
            curves: list[Curve] = [cast("Curve", self.geometry.Curve("left", points, np.full(count, 0.02)))]
            contacts: list[Contact] = self.geometry.find(np.array(pixels), curves, self.view(), 0.02)
            self.assertEqual(len(contacts), 1, count)
            self.assertAlmostEqual(contacts[0].point[0], -1.0, places=9)
            self.assertAlmostEqual(contacts[0].point[1], crossing, delta=2e-3)
            self.assertLess(contacts[0].gap, 0.5)
            # The sample named is the one nearest the place.
            self.assertLess(abs(float(points[contacts[0].index][1]) - crossing), 4.0 / (count - 1) + 2e-3)

    def test_a_fast_stroke_is_checked_every_few_pixels(self) -> None:
        path: Any = self.geometry.dense(np.array([(0.0, 0.0), (300.0, 0.0), (300.0, 90.0)]))
        steps: Any = np.linalg.norm(np.diff(path, axis=0), axis=1)
        self.assertLessEqual(float(steps.max()), self.geometry.STEP + 1e-9)
        self.assertEqual((tuple(path[0]), tuple(path[-1])), ((0.0, 0.0), (300.0, 90.0)))
        # A very long stroke is checked at a bounded number of points.
        self.assertEqual(len(self.geometry.dense(np.array([(0.0, 0.0), (90000.0, 0.0)]))), self.geometry.POINTS)
        self.assertEqual(len(self.geometry.dense(np.array([(5.0, 5.0)]))), 1)

    def test_a_stroke_across_two_ground_pipes_lies_on_the_ground(self) -> None:
        perspective: bool
        for perspective in (True, False):
            camera: Camera = Camera((0.0, -6.0, 5.0), (0.0, 0.0, 0.0), perspective)
            curves: list[Curve] = [
                self.curve("right", (1.0, -2.0, 0.0), (1.0, 2.0, 0.0)),
                self.curve("left", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)),
            ]
            pixels: list[Pixel] = drawn(camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0))
            found: Glue | None = self.glued(pixels, curves, camera)
            assert found is not None
            # Passed in the order drawn, whatever order the strokes are stored in.
            self.assertEqual((curves[found.first.curve].name, curves[found.second.curve].name), ("left", "right"))
            self.assertAlmostEqual(found.first.point[0], -1.0, places=6)
            self.assertAlmostEqual(found.second.point[0], 1.0, places=6)
            # The centre lines are passed where the path crosses them.
            self.assertLess(found.first.gap, 1.5)
            self.assertLess(found.second.gap, 1.5)
            # The plane is the ground, facing the viewer above it.
            index: int
            for index in range(3):
                self.assertAlmostEqual(found.normal[index], (0.0, 0.0, 1.0)[index], places=6)
            origins: Any
            directions: Any
            origins, directions = camera.rays(pixels)
            laid: Any = self.geometry.lay(origins, directions, np.array(found.point), np.array(found.normal))
            self.assertLess(float(np.abs(laid[:, 2]).max()), 1e-9)
            self.assertLess(float(np.abs(laid[0] - (-1.6, 0.3, 0.0)).max()), 1e-6)
            self.assertLess(float(np.abs(laid[-1] - (1.7, -0.2, 0.0)).max()), 1e-6)

    def test_the_plane_holds_both_places_and_the_first_stroke_where_it_is_passed(self) -> None:
        # A line on the ground and the top of a post: the plane tilts up from the line to the post.
        curves: list[Curve] = [
            self.curve("line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)),
            self.curve("post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)),
        ]
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        found: Glue | None = self.glued(pixels, curves)
        assert found is not None
        self.assertEqual((curves[found.first.curve].name, curves[found.second.curve].name), ("line", "post"))
        normal: Any = np.array(found.normal)
        expected: Any = np.cross((0.0, 1.0, 0.0), (2.0, 0.0, 1.5))
        expected = expected / np.linalg.norm(expected)
        self.assertGreater(abs(float(normal @ expected)), 1.0 - 1e-6)
        # It faces the viewer.
        self.assertLess(float(normal @ self.camera.forward), 0.0)
        origins: Any
        directions: Any
        origins, directions = self.camera.rays(pixels)
        laid: Any = self.geometry.lay(origins, directions, np.array(found.point), normal)
        # The stroke runs from the line to the post, through both centre lines.
        self.assertLess(float(np.abs(laid[0] - (-1.0, 0.0, 0.0)).max()), 2e-2)
        self.assertLess(float(np.abs(laid[-1] - (1.0, 0.0, 1.5)).max()), 2e-2)
        self.assertLess(float(np.abs((laid - np.array(found.point)) @ normal).max()), 1e-9)
        # Each point still shows at the pixel it was drawn at.
        view: View = self.view()
        self.assertLess(float(np.abs(view.project(laid)[0] - np.array(pixels)).max()), 1e-6)

    def test_fewer_than_two_strokes_leave_the_stroke_to_the_canvas(self) -> None:
        only: list[Curve] = [self.curve("one", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0))]
        self.assertIsNone(self.glued(drawn(self.camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0)), only))
        # Crossing the same stroke twice is still one stroke.
        bent: Any = np.concatenate((line((-1.0, -1.0, 0.0), (0.0, 1.0, 0.0)), line((0.0, 1.0, 0.0), (1.0, -1.0, 0.0))))
        vee: list[Curve] = [cast("Curve", self.geometry.Curve("vee", bent, np.full(len(bent), 0.02)))]
        pixels: list[Pixel] = drawn(self.camera, (-1.5, 0.0, 0.0), (1.5, 0.0, 0.0))
        self.assertEqual(len(self.geometry.find(np.array(pixels), vee, self.view(), 0.02)), 2)
        self.assertIsNone(self.glued(pixels, vee))
        # Strokes the path stays clear of are not passed.
        apart: list[Curve] = [
            self.curve("near", (-1.0, 0.5, 0.0), (1.0, 0.5, 0.0)),
            self.curve("far", (-1.0, -1.0, 0.0), (1.0, -1.0, 0.0)),
        ]
        between: list[Pixel] = drawn(self.camera, (-1.0, -0.25, 0.0), (1.0, -0.25, 0.0))
        self.assertEqual(self.geometry.find(np.array(between), apart, self.view(), 0.02), [])
        self.assertEqual(self.geometry.find(np.array(between), [], self.view(), 0.02), [])

    def test_the_brush_footprint_reaches_a_stroke_the_path_only_comes_close_to(self) -> None:
        # The pipe runs away from the viewer, so a step to its side shows at its full size.
        curves: list[Curve] = [self.curve("pipe", (0.0, -1.0, 0.0), (0.0, 1.0, 0.0), radius=0.05)]
        view: View = self.view()
        # 0.1 to the side: a 0.02 brush misses the 0.05 pipe, a 0.08 brush overlaps it.
        beside: list[Pixel] = drawn(self.camera, (0.1, -0.5, 0.0), (0.1, 0.5, 0.0))
        self.assertEqual(self.geometry.find(np.array(beside), curves, view, 0.02), [])
        contacts: list[Contact] = self.geometry.find(np.array(beside), curves, view, 0.08)
        self.assertEqual(len(contacts), 1)
        self.assertAlmostEqual(contacts[0].point[0], 0.0, places=6)
        self.assertGreater(contacts[0].gap, 4.0)
        # A thin, distant line is still found within a few pixels, and no farther.
        thin: list[Curve] = [self.curve("thin", (0.0, -1.0, 0.0), (0.0, 1.0, 0.0), radius=1e-5)]
        close: list[Pixel] = drawn(self.camera, (0.02, -0.5, 0.0), (0.02, 0.5, 0.0))
        self.assertEqual(len(self.geometry.find(np.array(close), thin, view, 1e-5)), 1)
        self.assertEqual(self.geometry.find(np.array(beside), thin, view, 1e-5), [])

    def test_strokes_behind_the_eye_are_not_passed(self) -> None:
        behind: list[Curve] = [
            self.curve("behind", (-1.0, -12.0, 10.0), (1.0, -12.0, 10.0)),
            self.curve("also behind", (0.0, -13.0, 9.0), (0.0, -13.0, 11.0)),
        ]
        pixels: list[Pixel] = drawn(self.camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0))
        self.assertEqual(self.geometry.find(np.array(pixels), behind, self.view(), 0.02), [])

    def test_a_hidden_stroke_is_passed_over_for_the_next_one(self) -> None:
        curves: list[Curve] = [
            self.curve("a", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)),
            self.curve("b", (0.0, -2.0, 0.0), (0.0, 2.0, 0.0)),
            self.curve("c", (1.0, -2.0, 0.0), (1.0, 2.0, 0.0)),
        ]
        pixels: list[Pixel] = drawn(self.camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0))
        contacts: list[Contact] = self.geometry.find(np.array(pixels), curves, self.view(), 0.02)
        self.assertEqual([curves[contact.curve].name for contact in contacts], ["a", "b", "c"])
        origins: Any
        directions: Any
        origins, directions = self.camera.rays(pixels)
        hidden: str
        expected: tuple[str, str]
        for hidden, expected in (("", ("a", "b")), ("a", ("b", "c")), ("b", ("a", "c"))):

            def visible(contact: Contact, hidden: str = hidden) -> bool:
                return curves[contact.curve].name != hidden

            found: Glue | None = self.geometry.glue(contacts, curves, origins, directions, visible)
            assert found is not None
            self.assertEqual((curves[found.first.curve].name, curves[found.second.curve].name), expected)

    def test_a_first_stroke_that_runs_toward_the_second_leaves_the_plane_to_the_second(self) -> None:
        # The first line points straight at the place on the second: three points in a row span no plane.
        curves: list[Curve] = [
            self.curve("toward", (-2.0, 0.0, 0.0), (-0.5, 0.0, 0.0)),
            self.curve("post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)),
        ]
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        found: Glue | None = self.glued(pixels, curves)
        assert found is not None
        # The post and the line between the places span the upright plane y = 0.
        self.assertAlmostEqual(abs(found.normal[1]), 1.0, places=6)

    def test_a_plane_seen_edge_on_gives_way_to_one_that_can_be_drawn_on(self) -> None:
        # Two posts seen from the side, one behind the other's line: their own plane holds the lines of sight.
        camera: Camera = Camera((0.0, -8.0, 1.0), (0.0, 0.0, 1.0))
        first: Contact = cast(
            "Contact", self.geometry.Contact(0, 0, 100, (0.0, 0.0, 0.5), camera.pixel((0.0, 0.0, 0.5)), 0.0)
        )
        second: Contact = cast(
            "Contact", self.geometry.Contact(1, 9, 100, (0.5, 2.0, 1.5), camera.pixel((0.5, 2.0, 1.5)), 0.0)
        )
        curves: list[Curve] = [
            self.curve("near post", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
            self.curve("far post", (0.5, 2.0, 1.0), (0.5, 2.0, 2.0)),
        ]
        pixels: list[Pixel] = drawn(camera, (0.0, 0.0, 0.5), (0.5, 2.0, 1.5), count=10)
        origins: Any
        directions: Any
        origins, directions = camera.rays(pixels)
        found: tuple[Any, Any] | None = self.geometry.plane(first, second, curves, origins, directions)
        assert found is not None
        normal: Any = found[1]
        chord: Any = np.array((0.5, 2.0, 1.0))
        # Still through both places, facing the viewer, and open enough to every line of sight.
        self.assertAlmostEqual(float(normal @ chord), 0.0, places=9)
        self.assertLess(float((directions @ normal).max()), -self.geometry.FACING)
        # Places in one line of sight span no plane that can be drawn on.
        ahead: Point = (0.0, 2.0, 1.0)
        along: Contact = cast("Contact", self.geometry.Contact(1, 9, 100, ahead, camera.pixel(ahead), 0.0))
        start: Contact = cast("Contact", self.geometry.Contact(0, 0, 100, (0.0, 0.0, 1.0), camera.pixel(ahead), 0.0))
        self.assertIsNone(self.geometry.plane(start, along, curves, origins, directions))

    def test_the_search_can_be_spread_over_frames(self) -> None:
        curves: list[Curve] = []
        index: int
        for index in range(150):
            x: float = -1.5 + index * 0.02
            curves.append(self.curve(f"pipe {index}", (x, -2.0, 0.0), (x, 2.0, 0.0), radius=0.004))
        pixels: list[Pixel] = drawn(self.camera, (-1.6, 0.3, 0.0), (1.7, -0.2, 0.0), count=400)
        search: Any = self.geometry.scan(np.array(pixels), curves, self.view(), 0.004)
        slices: int = 0
        contacts: list[Contact] = []
        done: StopIteration
        while True:
            try:
                next(search)
                slices += 1
            except StopIteration as done:
                contacts = done.value
                break
        self.assertGreaterEqual(slices, 4)
        self.assertEqual(contacts, self.geometry.find(np.array(pixels), curves, self.view(), 0.004))
        # Every stroke is passed once, in the order the path reaches them.
        self.assertEqual([contact.curve for contact in contacts], list(range(150)))

    def test_the_flat_line_covers_the_path_at_its_width(self) -> None:
        pixels: Any = np.array([(10.0, 10.0), (110.0, 10.0), (110.0, 60.0), (110.0, 60.0)])
        halves: Any = np.array([4.0, 6.0, 2.0, 2.0])
        points: Any
        corners: Any
        points, corners = self.geometry.ribbon(pixels, halves)
        self.assertEqual((str(points.dtype), str(corners.dtype)), ("float32", "int32"))
        self.assertEqual((points.shape[1], corners.shape[1]), (2, 3))
        self.assertTrue(0 <= int(corners.min()) and int(corners.max()) < len(points))
        # A disc of sixteen triangles on each point and two triangles along each segment.
        self.assertEqual(len(corners), 4 * 16 + 3 * 2)
        self.assertAlmostEqual(float(points[:, 0].min()), 6.0, places=4)
        self.assertAlmostEqual(float(points[:, 0].max()), 116.0, places=4)
        self.assertAlmostEqual(float(points[:, 1].min()), 4.0, places=4)
        self.assertAlmostEqual(float(points[:, 1].max()), 62.0, places=4)
        single: Any
        single, corners = self.geometry.ribbon(np.array([(5.0, 5.0)]), np.array([3.0]))
        self.assertEqual((len(single), len(corners)), (17, 16))
        empty: Any
        empty, corners = self.geometry.ribbon(np.zeros((0, 2)), np.zeros(0))
        self.assertEqual((len(empty), len(corners)), (0, 0))


class Vec(np.ndarray):
    """Stands in for Blender's Vector over a numpy array."""

    def __new__(cls, values: object) -> Vec:
        return np.asarray(values, dtype=np.float64).view(cls)

    def normalized(self) -> Vec:
        return Vec(np.asarray(self) / float(np.linalg.norm(self)))

    @property
    def length_squared(self) -> float:
        return float(np.asarray(self) @ np.asarray(self))


class Rotation:
    """Stands in for a view's rotation: it turns the view's own forward axis into the camera's."""

    def __init__(self, camera: Camera) -> None:
        self.camera: Camera = camera

    def __matmul__(self, vector: Any) -> Vec:
        return Vec(self.camera.right * vector[0] + self.camera.up * vector[1] - self.camera.forward * vector[2])


class Pipe:
    """Stands in for a finished pipe object: the samples it keeps, its name, and its place."""

    def __init__(self, name: str, start: Point, end: Point, radius: float = 0.02) -> None:
        self.name: str = name
        values: list[float] = []
        point: Any
        for point in line(start, end):
            values.extend((float(point[0]), float(point[1]), float(point[2]), radius, 1.0, 1.0, 0.0, 0.0, 1.0))
        self.properties: dict[str, object] = {"drawing_kind": "pipe", "drawing_samples": values}
        self.matrix_world: list[list[float]] = np.identity(4).tolist()
        self.shown: bool = True

    def get(self, key: str, default: object = None) -> object:
        return self.properties.get(key, default)

    def visible_get(self) -> bool:
        return self.shown


class GlueGunControllerTests(unittest.TestCase):
    """tools/drawing.py and tools/glue_gun.py with a stand-in Blender and a camera of numpy."""

    def setUp(self) -> None:
        self.camera: Camera = Camera((0.0, -6.0, 5.0), (0.0, 0.0, 0.0))
        state: ModuleType = module("_glue.core.state", "app/drawing_app/core/state.py")
        self.state: AppState = cast("AppState", state.get_state())
        self.state.tool = "pipe"
        self.state.glue_gun = True
        self.pipes: list[Pipe] = []
        self.scene: SimpleNamespace = SimpleNamespace(unit_settings=SimpleNamespace(scale_length=1.0))
        self.context: SimpleNamespace = SimpleNamespace(
            scene=self.scene,
            view_layer=SimpleNamespace(objects=self.pipes, update=MagicMock()),
            preferences=SimpleNamespace(system=SimpleNamespace(ui_scale=1.0)),
        )
        self.bpy: MagicMock = MagicMock()
        self.bpy.context = self.context
        self.bpy.data.objects.get.side_effect = self.find_pipe
        self.bpy.ops.ed.undo_push.poll.return_value = True
        blender: ModuleType = ModuleType("_glue.core.blender")
        setattr(blender, "Vector", Vec)
        setattr(blender, "bpy", self.bpy)
        setattr(blender, "gpu", MagicMock())
        # The flat lines' triangles, as they are handed to the graphics card.
        self.batches: MagicMock = MagicMock()
        setattr(blender, "batch_for_shader", self.batches)
        setattr(
            blender,
            "view3d_utils",
            SimpleNamespace(
                region_2d_to_origin_3d=self.ray_origin,
                region_2d_to_vector_3d=self.ray_direction,
                location_3d_to_region_2d=MagicMock(),
            ),
        )
        layers: ModuleType = ModuleType("_glue.tools.layers")
        name: str
        for name in ("plane_equation", "selected_plane", "ensure_scene", "can_draw", "link_stroke"):
            setattr(layers, name, MagicMock())
        preview: ModuleType = ModuleType("_glue.tools.preview")
        shown: MagicMock = MagicMock()
        setattr(preview, "BrushPreview", shown)
        # The strokes the preview is asked to light up.
        self.flash: MagicMock = shown.return_value.flash
        surface: ModuleType = ModuleType("_glue.tools.surface")
        setattr(surface, "PaintSurface", MagicMock())
        live_pipe: ModuleType = ModuleType("_glue.tools.live_pipe")
        setattr(live_pipe, "LivePipe", MagicMock())
        setattr(live_pipe, "upload_mesh", MagicMock())
        arrays: ModuleType = ModuleType("_glue.tools.mesh_arrays")
        for name in ("MeshArrays", "mesh_arrays", "pipe_arrays"):
            setattr(arrays, name, MagicMock())
        project: ModuleType = ModuleType("_glue.core.project")
        setattr(project, "persist_scene", MagicMock())
        tools: ModuleType = ModuleType("_glue.tools")
        setattr(tools, "layers", layers)
        modules: dict[str, ModuleType] = {}
        item: ModuleType
        for item in (state, blender, layers, preview, surface, live_pipe, arrays, tools, project):
            modules[item.__name__] = item
        self.modules: dict[str, ModuleType] = modules
        path: str
        for name, path in (
            ("geometry", "app/drawing_app/tools/geometry.py"),
            ("canvas", "app/drawing_app/tools/canvas.py"),
            ("glue_geometry", "app/drawing_app/tools/glue_geometry.py"),
            ("glue_gun", "app/drawing_app/tools/glue_gun.py"),
            ("drawing", "app/drawing_app/tools/drawing.py"),
        ):
            with patch.dict(sys.modules, modules):
                loaded: ModuleType = module(f"_glue.tools.{name}", path)
            setattr(tools, name, loaded)
            modules[loaded.__name__] = loaded
        self.canvas: ModuleType = modules["_glue.tools.canvas"]
        self.glue_gun: ModuleType = modules["_glue.tools.glue_gun"]
        self.drawing: ModuleType = modules["_glue.tools.drawing"]
        # Nothing stands between the viewer and a stroke unless a test says so.
        self.covered: set[str] = set()
        setattr(self.canvas, "object_hit", self.object_hit)
        setattr(self.canvas, "pipe_hit", MagicMock(return_value=None))
        self.view: SimpleNamespace = SimpleNamespace(
            perspective_matrix=self.camera.matrix.tolist(),
            view_rotation=Rotation(self.camera),
            is_perspective=True,
            view_location=Vec(self.camera.target),
        )
        self.area: MagicMock = MagicMock()
        self.area.spaces.active.region_3d = self.view
        self.region: SimpleNamespace = SimpleNamespace(x=0, y=0, width=self.camera.width, height=self.camera.height)
        self.controller: DrawingController = cast("DrawingController", self.drawing.DrawingController())
        # Strokes added to the scene: the samples each was stored with.
        self.stored: list[list[Sample]] = []
        # Whether a stroke joins the scene's pipes as soon as it is placed, as it does in the application.
        self.joins: bool = False
        self.created: MagicMock = MagicMock()

    def find_pipe(self, name: str) -> Pipe | None:
        pipe: Pipe
        for pipe in self.pipes:
            if pipe.name == name:
                return pipe
        return None

    def ray_origin(self, _region: object, _view: object, pixel: Pixel) -> Vec:
        return Vec(self.camera.ray(pixel)[0])

    def ray_direction(self, _region: object, _view: object, pixel: Pixel) -> Vec:
        return Vec(self.camera.ray(pixel)[1])

    def object_hit(self, _context: object, origin: Any, direction: Any) -> object:
        """The first pipe along a line of sight, unless something covers it."""
        best: tuple[float, str] | None = None
        pipe: Pipe
        for pipe in self.pipes:
            values: Any = np.array(pipe.properties["drawing_samples"]).reshape(-1, 9)
            offsets: Any = values[:, :3] - np.asarray(origin)
            along: Any = offsets @ np.asarray(direction)
            away: Any = np.linalg.norm(offsets - along[:, None] * np.asarray(direction), axis=1)
            nearest: int = int(np.argmin(away))
            if float(away[nearest]) <= 0.03 and (best is None or float(along[nearest]) < best[0]):
                best = (float(along[nearest]), pipe.name)
        if best is None:
            return None
        source: str = "cover" if best[1] in self.covered else best[1]
        return self.canvas.Hit((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), source)

    def event(self, kind: str, value: str, pixel: Pixel) -> SimpleNamespace:
        return SimpleNamespace(type=kind, value=value, mouse_x=pixel[0], mouse_y=pixel[1], is_tablet=False)

    def store(self, _obj: object, samples: list[Sample]) -> None:
        self.stored.append(list(samples))
        if self.joins:
            self.pipes.append(Pipe(f"Glued {len(self.stored)}", samples[0].position, samples[-1].position))

    def draw(self, pixels: list[Pixel]) -> None:
        """Press, drag along the pixels, and release."""
        with (
            patch.dict(sys.modules, self.modules),
            patch.object(self.drawing, "stroke_object", self.created),
            patch.object(self.drawing, "write_mesh"),
            patch.object(self.drawing, "store_samples", side_effect=self.store),
        ):
            self.assertTrue(
                self.controller.handle(
                    self.context, self.event("LEFTMOUSE", "PRESS", pixels[0]), self.area, self.region
                )
            )
            pixel: Pixel
            for pixel in pixels[1:]:
                self.assertTrue(
                    self.controller.handle(
                        self.context, self.event("MOUSEMOVE", "NOTHING", pixel), self.area, self.region
                    )
                )
            self.assertTrue(
                self.controller.handle(
                    self.context, self.event("LEFTMOUSE", "RELEASE", pixels[-1]), self.area, self.region
                )
            )

    def place(self, limit: int = 200) -> int:
        """Run frames until every released stroke has its place; returns how many frames that took."""
        frames: int = 0
        with (
            patch.dict(sys.modules, self.modules),
            patch.object(self.drawing, "stroke_object", self.created),
            patch.object(self.drawing, "write_mesh"),
            patch.object(self.drawing, "store_samples", side_effect=self.store),
        ):
            while self.controller._glue.waiting and frames < limit:
                self.controller.resolve(self.context)
                frames += 1
        self.assertFalse(self.controller._glue.waiting)
        return frames

    def test_without_other_pipes_the_glue_gun_draws_as_3d_pipe_does(self) -> None:
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        self.draw(pixels)
        # The stroke had its object from the press and was finished at release, with nothing left to place.
        self.created.assert_called_once()
        self.assertEqual(len(self.stored), 1)
        self.assertFalse(self.controller._glue.waiting)
        self.assertFalse(self.controller.is_drawing)
        self.assertAlmostEqual(self.stored[0][-1].position[0], 1.0, places=6)
        self.assertAlmostEqual(self.stored[0][-1].position[2], 0.0, places=9)
        self.assertEqual(self.state.status, f"Pipe stroke · {len(self.stored[0])} samples")

    def test_a_stroke_from_one_pipe_to_another_is_placed_on_their_plane_after_release(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        self.draw(pixels)
        # Released, the stroke has no object yet: it is only shown flat while its place is found.
        self.created.assert_not_called()
        self.assertFalse(self.controller.is_drawing)
        self.assertTrue(self.controller._glue.waiting)
        self.assertIsNone(self.controller._glue.live)
        self.bpy.ops.ed.undo_push.assert_called_once_with(message="Drawing session")
        self.place()
        self.created.assert_called_once_with(self.context, "pipe", self.controller._brush)
        self.assertEqual(len(self.stored), 1)
        samples: list[Sample] = self.stored[0]
        # From the line to the post's upper part, on the plane through both and along the line.
        self.assertLess(max(abs(samples[0].position[i] - (-1.0, 0.0, 0.0)[i]) for i in range(3)), 2e-2)
        self.assertLess(max(abs(samples[-1].position[i] - (1.0, 0.0, 1.5)[i]) for i in range(3)), 2e-2)
        normal: Any = np.cross((0.0, 1.0, 0.0), (2.0, 0.0, 1.5))
        normal = normal / np.linalg.norm(normal)
        sample: Sample
        for sample in samples:
            self.assertLess(abs(float((np.array(sample.position) - (-1.0, 0.0, 0.0)) @ normal)), 2e-2)
            self.assertAlmostEqual(abs(float(np.array(sample.normal) @ normal)), 1.0, places=6)
            self.assertEqual(sample.radius, 0.02)
        # Spaced as any pipe is: a fifth of the radius.
        gaps: list[float] = [math.dist(a.position, b.position) for a, b in zip(samples, samples[1:])]
        self.assertLess(max(gaps), 0.02 * 0.2 + 1e-9)
        self.assertEqual(self.state.status, f"Pipe stroke glued to Line and Post · {len(samples)} samples")
        self.flash.assert_called_once_with(("Line", "Post"))
        self.assertEqual(self.bpy.ops.ed.undo_push.call_args.kwargs, {"message": "3D pipe stroke"})

    def test_a_stroke_past_fewer_than_two_pipes_lands_where_3d_pipe_would_draw_it(self) -> None:
        self.pipes.append(Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)))
        self.pipes.append(Pipe("Far", (4.0, 3.0, 0.0), (4.0, 3.5, 0.0)))
        pixels: list[Pixel] = drawn(self.camera, (-1.5, 0.5, 0.0), (0.5, 0.0, 0.0))
        self.draw(pixels)
        self.created.assert_not_called()
        self.place()
        self.created.assert_called_once()
        samples: list[Sample] = self.stored[0]
        self.assertLess(max(abs(sample.position[2]) for sample in samples), 1e-9)
        self.assertAlmostEqual(samples[0].position[0], -1.5, places=6)
        self.assertAlmostEqual(samples[-1].position[0], 0.5, places=6)
        self.assertEqual(self.state.status, f"Pipe stroke · {len(samples)} samples")
        self.flash.assert_not_called()

    def test_a_covered_pipe_is_not_glued_to(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        self.covered.add("Post")
        self.draw(drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5)))
        self.place()
        # Something stands in front of the post, so the stroke stays on the ground.
        self.assertLess(max(abs(sample.position[2]) for sample in self.stored[0]), 1e-9)

    def test_strokes_wait_their_turn_and_a_later_one_can_be_glued_to_an_earlier_one(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        self.joins = True
        # Two strokes drawn before either is placed: the second crosses the first, then reaches the post lower.
        self.draw(drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5)))
        self.draw(drawn(self.camera, (0.0, 0.0, 0.75), (1.0, 0.0, 0.3)))
        self.created.assert_not_called()
        self.place()
        self.assertEqual(self.created.call_count, 2)
        self.assertEqual(self.state.status, f"Pipe stroke glued to Glued 1 and Post · {len(self.stored[1])} samples")
        # Both glued strokes and the post lie in the upright plane y = 0, so the second stays in it too.
        last: Sample = self.stored[1][-1]
        self.assertLess(abs(last.position[0] - 1.0) + abs(last.position[1]) + abs(last.position[2] - 0.3), 3e-2)

    def test_a_stroke_begun_off_the_canvas_can_still_be_glued_or_else_is_dropped(self) -> None:
        # Seen from below the ground, no line of sight meets the ground plane's upper side.
        self.camera = Camera((0.0, -6.0, -3.0), (0.0, 0.0, 1.0))
        self.view.perspective_matrix = self.camera.matrix.tolist()
        self.view.view_rotation = Rotation(self.camera)
        self.pipes.extend(
            (Pipe("Low", (-1.0, 0.0, 0.5), (-1.0, 0.0, 2.5)), Pipe("High", (1.0, 0.0, 0.5), (1.0, 0.0, 2.5)))
        )
        with patch.object(self.canvas, "hit", return_value=None):
            self.draw(drawn(self.camera, (-1.0, 0.0, 1.0), (1.0, 0.0, 2.0)))
            self.assertTrue(self.controller._glue.waiting)
            self.place()
            self.assertEqual(len(self.stored), 1)
            self.assertLess(max(abs(sample.position[1]) for sample in self.stored[0]), 2e-2)
            # Past no second pipe, such a stroke has nowhere to go.
            self.draw(drawn(self.camera, (-1.0, 0.0, 1.0), (0.0, 0.0, 1.2)))
            self.place()
        self.assertEqual(len(self.stored), 1)
        self.assertEqual(self.state.status, "No drawing surface under the pointer")

    def test_a_view_that_moved_during_the_stroke_is_not_glued(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        with patch.dict(sys.modules, self.modules):
            self.controller.handle(self.context, self.event("LEFTMOUSE", "PRESS", pixels[0]), self.area, self.region)
            self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixels[10]), self.area, self.region)
            moved: Camera = Camera((0.5, -6.0, 5.0), (0.0, 0.0, 0.0))
            self.view.perspective_matrix = moved.matrix.tolist()
            self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixels[20]), self.area, self.region)
            trace: Any = self.controller._trace
            self.assertFalse(trace.steady)
            self.controller.handle(self.context, self.event("LEFTMOUSE", "RELEASE", pixels[-1]), self.area, self.region)
        self.place()
        self.assertLess(max(abs(sample.position[2]) for sample in self.stored[0]), 1e-9)
        self.assertTrue(self.state.status.startswith("Pipe stroke · "))

    def test_a_change_of_clip_distance_during_the_stroke_does_not_stop_the_glue(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        with patch.dict(sys.modules, self.modules):
            self.controller.handle(self.context, self.event("LEFTMOUSE", "PRESS", pixels[0]), self.area, self.region)
            self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixels[10]), self.area, self.region)
            # The application moves the clip distances with the view's scale; pixels stay where they were.
            matrix: Any = self.camera.matrix.copy()
            matrix[2] *= 2.0
            self.view.perspective_matrix = matrix.tolist()
            pixel: Pixel
            for pixel in pixels[11:]:
                self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixel), self.area, self.region)
            trace: Any = self.controller._trace
            self.assertTrue(trace.steady)
            self.controller.handle(self.context, self.event("LEFTMOUSE", "RELEASE", pixels[-1]), self.area, self.region)
        self.place()
        self.assertGreater(self.stored[0][-1].position[2], 1.4)

    def test_the_flat_line_is_built_in_runs_and_only_its_end_again(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        self.context.area = self.area
        self.context.region = self.region
        run: int = self.glue_gun.RUN
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5), count=2 * run + 90)
        with patch.dict(sys.modules, self.modules):
            self.controller.handle(self.context, self.event("LEFTMOUSE", "PRESS", pixels[0]), self.area, self.region)
            pixel: Pixel
            for pixel in pixels[1 : 2 * run + 80]:
                self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixel), self.area, self.region)
            trace: Any = self.controller._trace
            self.controller._glue._draw()
            # Two finished runs and the growing end; neighbours share a point.
            self.assertEqual((len(trace.runs), trace.covered), (2, 2 * run + 80))
            self.assertEqual(self.batches.call_count, 3)
            sizes: list[int] = [len(call.args[2]["pos"]) for call in self.batches.call_args_list]
            # A disc of 16 sides on each point and a quad along each segment.
            self.assertEqual(sizes, [(run + 1) * 17 + run * 4] * 2 + [80 * 17 + 79 * 4])
            self.controller._glue._draw()
            self.assertEqual(self.batches.call_count, 3)
            # One more point builds only the end again.
            self.controller.handle(
                self.context, self.event("MOUSEMOVE", "NOTHING", pixels[2 * run + 80]), self.area, self.region
            )
            self.controller._glue._draw()
            self.assertEqual((len(trace.runs), self.batches.call_count), (2, 4))
            # A turned view shows the whole line elsewhere.
            self.view.perspective_matrix = Camera((0.5, -6.0, 5.0), (0.0, 0.0, 0.0)).matrix.tolist()
            self.controller._glue._draw()
            self.assertEqual((len(trace.runs), trace.covered, self.batches.call_count), (2, 2 * run + 81, 7))
            self.controller.handle(self.context, self.event("ESC", "PRESS", pixels[0]), self.area, self.region)

    def test_escape_drops_the_stroke_being_drawn_but_not_released_ones(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        self.draw(pixels)
        with patch.dict(sys.modules, self.modules):
            self.controller.handle(self.context, self.event("LEFTMOUSE", "PRESS", pixels[0]), self.area, self.region)
            self.controller.handle(self.context, self.event("MOUSEMOVE", "NOTHING", pixels[5]), self.area, self.region)
            self.assertTrue(self.controller.is_drawing)
            self.assertIs(self.controller._glue.live, self.controller._trace)
            self.assertTrue(
                self.controller.handle(self.context, self.event("ESC", "PRESS", pixels[5]), self.area, self.region)
            )
        self.assertFalse(self.controller.is_drawing)
        self.assertIsNone(self.controller._glue.live)
        self.assertEqual(self.state.status, "Stroke cancelled")
        self.place()
        self.assertEqual(len(self.stored), 1)

    def test_saving_or_finishing_places_released_strokes_at_once(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        pixels: list[Pixel] = drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5))
        action: str
        for action in ("flush", "finish"):
            self.stored.clear()
            self.draw(pixels)
            with (
                patch.dict(sys.modules, self.modules),
                patch.object(self.drawing, "stroke_object", self.created),
                patch.object(self.drawing, "write_mesh"),
                patch.object(self.drawing, "store_samples", side_effect=self.store),
            ):
                if action == "flush":
                    self.controller.flush()
                else:
                    self.controller.finish(self.context)
            self.assertFalse(self.controller._glue.waiting)
            self.assertEqual(len(self.stored), 1)
            self.assertGreater(self.stored[0][-1].position[2], 1.4)

    def test_a_stroke_whose_drawing_was_replaced_is_dropped(self) -> None:
        self.pipes.extend(
            (Pipe("Line", (-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)), Pipe("Post", (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)))
        )
        self.draw(drawn(self.camera, (-1.0, 0.0, 0.0), (1.0, 0.0, 1.5)))
        self.context.scene = SimpleNamespace(unit_settings=SimpleNamespace(scale_length=1.0), name="Another")
        self.place()
        self.created.assert_not_called()
        self.assertEqual(self.stored, [])

    def test_only_the_pipe_tool_with_the_method_on_and_no_axes_spokes_uses_the_glue_gun(self) -> None:
        self.assertTrue(self.glue_gun.wanted(self.state))
        self.state.axes_spokes = True
        self.assertFalse(self.glue_gun.wanted(self.state))
        self.state.axes_spokes = False
        self.state.tool = "paint"
        self.assertFalse(self.glue_gun.wanted(self.state))
        self.state.tool = "pipe"
        self.state.glue_gun = False
        self.assertFalse(self.glue_gun.wanted(self.state))
        # Hidden pipes, strokes still being drawn, and other kinds of object are nothing to glue to.
        hidden: Pipe = Pipe("Hidden", (0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        hidden.shown = False
        live: Pipe = Pipe("Live", (0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        live.properties["drawing_preview"] = True
        paint: Pipe = Pipe("Paint", (0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        paint.properties["drawing_kind"] = "paint"
        self.pipes.extend((hidden, live, paint))
        self.assertFalse(self.glue_gun.has_pipes(self.context))
        self.pipes.append(Pipe("Shown", (0.0, 0.0, 0.0), (1.0, 0.0, 0.0)))
        self.assertTrue(self.glue_gun.has_pipes(self.context))


if __name__ == "__main__":
    unittest.main()
