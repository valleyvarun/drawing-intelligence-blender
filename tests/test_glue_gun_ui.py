"""Glue gun in the real window, drawn with the pointer.

The method is turned on in the Tool Box. A stroke drawn from a line on the ground to a post is a flat line over
the viewport until release, then a pipe on the plane through both. Undo and redo treat it as one step, a
stroke past one pipe lands on the ground, and with no other pipe the tool draws as 3D Pipe does.
Requires --enable-event-simulate.
"""

from __future__ import annotations

import json
import math
import traceback
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, TypeAlias

from drawing_app.core import controller
from drawing_app.core.blender import Vector, bpy, view3d_utils
from drawing_app.core.state import ROOT, Brush, get_state
from drawing_app.tools import drawing, pipe_edit
from drawing_app.tools.drawing import DrawingController
from drawing_app.tools.geometry import Sample, resample
from drawing_app.ui import layout, overlay

np: Any = import_module("numpy")

Point: TypeAlias = tuple[float, float, float]
CHECKS: Path = ROOT / ".checks"
REPORT: dict[str, object] = {}
STEPS: list[Callable[[], None]] = []
INDEX: int = 0
RADIUS: float = 0.02
# The stroke's ends: on the line, and part way up the post.
START: Point = (-1.0, 0.0, 0.0)
END: Point = (1.0, 0.0, 1.5)
# A stroke on the ground that passes the line and nothing else.
LOW_START: Point = (-1.5, -1.0, 0.0)
LOW_END: Point = (-0.5, -1.0, 0.0)
# Objects in the scene before a stroke, to tell which one it added.
BEFORE: set[str] = set()


def window() -> Any:
    return bpy.context.window_manager.windows[0]


def event(kind: str, value: str = "PRESS", x: int = 0, y: int = 0) -> None:
    window().event_simulate(type=kind, value=value, x=x, y=y)


def widgets() -> dict[str, tuple[Any, overlay.Widget]]:
    found: dict[str, tuple[Any, overlay.Widget]] = {}
    area: Any
    for area in window().screen.areas:
        widget: overlay.Widget
        for widget in overlay._WIDGETS.get(int(area.as_pointer()), []):
            found[widget.key] = (area, widget)
    return found


def click(key: str) -> None:
    area: Any
    widget: overlay.Widget
    area, widget = widgets()[key]
    region: Any = next(item for item in area.regions if item.type == "WINDOW")
    scale: float = max(1.0, float(bpy.context.preferences.system.ui_scale))
    x: int = round(region.x + (widget.bounds[0] + 8) * scale)
    y: int = round(region.y + (widget.bounds[1] + widget.bounds[3] / 2) * scale)
    event("MOUSEMOVE", "NOTHING", x, y)
    event("LEFTMOUSE", "PRESS", x, y)
    event("LEFTMOUSE", "RELEASE", x, y)


def viewport() -> tuple[Any, Any]:
    area: Any = layout.viewport_area(bpy.context)
    assert area is not None
    return area, next(item for item in area.regions if item.type == "WINDOW")


def position(world: Point) -> tuple[int, int]:
    area: Any
    region: Any
    area, region = viewport()
    point: Any = view3d_utils.location_3d_to_region_2d(region, area.spaces.active.region_3d, Vector(world))
    assert point is not None
    return round(point.x + region.x), round(point.y + region.y)


def press_and_drag(start: Point, end: Point, count: int = 24) -> None:
    """Press where one place shows and move straight across the view to where another shows; no release."""
    first: tuple[int, int] = position(start)
    last: tuple[int, int] = position(end)
    event("MOUSEMOVE", "NOTHING", *first)
    event("LEFTMOUSE", "PRESS", *first)
    index: int
    for index in range(1, count + 1):
        share: float = index / count
        event(
            "MOUSEMOVE",
            "NOTHING",
            round(first[0] + (last[0] - first[0]) * share),
            round(first[1] + (last[1] - first[1]) * share),
        )


def release(place: Point) -> None:
    event("LEFTMOUSE", "RELEASE", *position(place))


def pipe(start: Point, end: Point) -> Any:
    """A finished pipe from one place to another, made the way a drawn one is."""
    brush: Brush = Brush(radius=RADIUS)
    samples: list[Sample] = [Sample(start, RADIUS, 1.0, 1.0)]
    samples.extend(resample(samples[0], Sample(end, RADIUS, 1.0, 1.0)))
    obj: Any = drawing.stroke_object(bpy.context, "pipe", brush)
    drawing.write_mesh(obj, samples, brush, "pipe")
    drawing.store_samples(obj, samples)
    return obj


def pipes() -> list[Any]:
    found: list[Any] = []
    obj: Any
    for obj in bpy.context.scene.objects:
        if obj.get("drawing_kind") == "pipe" and not obj.get("drawing_preview"):
            found.append(obj)
    return found


def added() -> list[Any]:
    return [obj for obj in pipes() if obj.name not in BEFORE]


def remember() -> None:
    BEFORE.clear()
    BEFORE.update(obj.name for obj in bpy.context.scene.objects)


def session() -> DrawingController:
    assert controller._ACTIVE is not None
    return controller._ACTIVE.drawing


def off_plane(obj: Any, point: Point, normal: Any) -> float:
    """The farthest any of a stroke's samples lies from a plane."""
    worst: float = 0.0
    sample: Sample
    for sample in pipe_edit.samples(obj):
        worst = max(worst, abs(float((np.array(sample.position) - np.array(point)) @ normal)))
    return worst


def tilted() -> Any:
    """The plane through both ends of the stroke and along the line on the ground: its normal."""
    normal: Any = np.cross((0.0, 1.0, 0.0), np.array(END) - np.array(START))
    return normal / np.linalg.norm(normal)


def setup() -> None:
    assert controller._ACTIVE is not None
    controller.dispatch("tool", "select")
    state: Any = get_state()
    state.cursor_active = state.cursor_placed = state.cursor_placing = False
    state.on_object = state.drawing_plane = state.axes_spokes = state.glue_gun = False
    state.brushes["pipe"].radius = RADIUS
    state.brushes["pipe"].shape = "circle"
    state.brushes["pipe"].pressure_size = False
    pipe((-1.0, -2.0, 0.0), (-1.0, 2.0, 0.0)).name = "Ground Line"
    pipe((1.0, 0.0, 0.0), (1.0, 0.0, 2.0)).name = "Post"
    controller.record_undo("Two pipes")
    area: Any
    _region: Any
    area, _region = viewport()
    view: Any = area.spaces.active.region_3d
    view.view_perspective = "PERSP"
    view.view_location = (0.0, 0.0, 0.6)
    view.view_distance = 9.0
    view.view_rotation = Vector((0.0, -6.0, 4.0)).to_track_quat("Z", "Y")
    view.update()
    controller.dispatch("tool", "pipe")


def scroll() -> None:
    # In the test window the Method rows are below the Tool Box's lower edge.
    assert "axes_spokes" in widgets() and "glue_gun" in widgets()
    overlay._SCROLL["toolbox"] = overlay._LIMITS["toolbox"]
    layout.redraw()


def turn_on() -> None:
    assert not get_state().glue_gun
    click("glue_gun")


def hover() -> None:
    state: Any = get_state()
    assert state.glue_gun and not state.axes_spokes and "Glue gun" in state.status, state.status
    assert widgets()["glue_gun"][1].payload == ("glue_gun", False)
    event("MOUSEMOVE", "NOTHING", *position((-1.0, 0.6, 0.0)))
    REPORT["tool_box_turns_the_method_on"] = True


def draw() -> None:
    # The pipe under the pointer is recognized, as with Axes spokes.
    assert session()._preview._entered == "Ground Line", session()._preview._entered
    REPORT["pipes_under_the_pointer_are_recognized"] = True
    remember()
    press_and_drag(START, END)


def verify_flat() -> None:
    # Button still held: the stroke is a flat line over the viewport and nothing was added to the scene.
    current: DrawingController = session()
    trace: Any = current._trace
    assert current.is_drawing and trace is not None and current._object is None
    assert current._glue.live is trace and trace.steady and len(trace.pixels) > 10, len(trace.pixels)
    assert trace.batch is not None, "the flat line was not drawn"
    assert not added()
    bpy.ops.screen.screenshot(filepath=str(CHECKS / "glue-gun-flat.png"))
    REPORT["flat_points"] = len(trace.pixels)
    REPORT["the_stroke_is_a_flat_line_while_drawn"] = True
    release(END)


def verify_placed() -> None:
    current: DrawingController = session()
    assert not current.is_drawing and not current._glue.waiting
    strokes: list[Any] = added()
    assert len(strokes) == 1, [obj.name for obj in strokes]
    stroke: Any = strokes[0]
    samples: list[Sample] = pipe_edit.samples(stroke)
    # Pointer positions are whole pixels, so the stroke passes the centre lines within a pixel or two.
    assert off_plane(stroke, START, tilted()) < 0.03, off_plane(stroke, START, tilted())
    assert math.dist(samples[0].position, START) < 0.05, samples[0].position
    assert math.dist(samples[-1].position, END) < 0.05, samples[-1].position
    assert samples[0].radius == RADIUS and len(stroke.data.polygons) > 100
    status: str = get_state().status
    assert status.startswith("Pipe stroke glued to Ground Line and Post"), status
    assert current._preview._recognized == ("Ground Line", "Post"), current._preview._recognized
    bpy.ops.screen.screenshot(filepath=str(CHECKS / "glue-gun-placed.png"))
    REPORT["placed_samples"] = len(samples)
    REPORT["placed_off_plane"] = round(off_plane(stroke, START, tilted()), 5)
    REPORT["a_stroke_between_two_pipes_lands_on_their_plane"] = True
    controller.dispatch("edit", "undo")


def verify_undo() -> None:
    assert not added(), [obj.name for obj in added()]
    assert {obj.name for obj in pipes()} == {"Ground Line", "Post"}
    controller.dispatch("edit", "redo")


def verify_redo() -> None:
    strokes: list[Any] = added()
    assert len(strokes) == 1 and off_plane(strokes[0], START, tilted()) < 0.03
    REPORT["the_placed_stroke_is_one_undo_step"] = True
    remember()
    # Past the line only, nearer the viewer than the glued stroke shows: no second pipe to glue to.
    press_and_drag(LOW_START, LOW_END)
    release(LOW_END)


def verify_ground() -> None:
    strokes: list[Any] = added()
    assert len(strokes) == 1, [obj.name for obj in strokes]
    samples: list[Sample] = pipe_edit.samples(strokes[0])
    assert max(abs(sample.position[2]) for sample in samples) < 1e-6
    assert math.dist(samples[0].position, LOW_START) < 0.05 and math.dist(samples[-1].position, LOW_END) < 0.05
    assert get_state().status.startswith("Pipe stroke · "), get_state().status
    REPORT["a_stroke_past_one_pipe_lands_on_the_ground"] = True
    # With no other pipe in the scene the glue gun draws as 3D Pipe does.
    obj: Any
    for obj in pipes():
        bpy.data.objects.remove(obj, do_unlink=True)
    controller.record_undo("No pipes")
    remember()
    press_and_drag((-1.0, 0.5, 0.0), (1.0, 0.5, 0.0))


def verify_live() -> None:
    current: DrawingController = session()
    assert current.is_drawing and current._trace is None and current._object is not None
    assert current._object.get("drawing_preview") and len(current._object.data.polygons) > 100
    release((1.0, 0.5, 0.0))


def verify_plain() -> None:
    strokes: list[Any] = added()
    assert len(strokes) == 1 and not session().is_drawing
    samples: list[Sample] = pipe_edit.samples(strokes[0])
    assert max(abs(sample.position[2]) for sample in samples) < 1e-6
    assert math.dist(samples[-1].position, (1.0, 0.5, 0.0)) < 0.05
    REPORT["without_other_pipes_it_draws_as_3d_pipe"] = True
    click("axes_spokes")


def verify_one_method() -> None:
    state: Any = get_state()
    assert state.axes_spokes and not state.glue_gun
    click("glue_gun")


def verify_back() -> None:
    state: Any = get_state()
    assert state.glue_gun and not state.axes_spokes
    REPORT["one_method_at_a_time"] = True
    REPORT["passed"] = True


def advance() -> float | None:
    global INDEX
    try:
        if INDEX < len(STEPS):
            STEPS[INDEX]()
            INDEX += 1
            return 0.5
    except Exception:
        REPORT["failed_step"] = STEPS[INDEX].__name__
        REPORT["error"] = traceback.format_exc()
        bpy.ops.screen.screenshot(filepath=str(CHECKS / "glue-gun-failure.png"))
    (CHECKS / "glue-gun-ui-report.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")
    bpy.ops.wm.quit_blender()
    return None


STEPS.extend(
    (
        setup,
        scroll,
        turn_on,
        hover,
        draw,
        verify_flat,
        verify_placed,
        verify_undo,
        verify_redo,
        verify_ground,
        verify_live,
        verify_plain,
        verify_one_method,
        verify_back,
    )
)
bpy.app.timers.register(advance, first_interval=4.0)
