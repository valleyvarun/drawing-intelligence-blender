"""White mode in the real window, chosen from the viewport's menu.

Every panel, the viewport, the tool icons, and Blender's own interface colours change to white, light grey,
violet, and black. Dark and light put Blender's colours back and look as they did before.
Requires --enable-event-simulate.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, TypeAlias, cast

from drawing_app.core import blender_theme, controller
from drawing_app.core.blender import bpy
from drawing_app.core.state import ROOT, Brush, get_state
from drawing_app.core.theme import DARK, LIGHT, WHITE, Color
from drawing_app.tools import drawing
from drawing_app.tools.geometry import Sample, resample
from drawing_app.ui import layout, overlay

np: Any = import_module("numpy")

Point: TypeAlias = tuple[float, float, float]
Value: TypeAlias = tuple[float, ...]
# A screen rectangle in window pixels: left, bottom, right, top.
Box: TypeAlias = tuple[int, int, int, int]
CHECKS: Path = ROOT / ".checks"
REPORT: dict[str, object] = {}
STEPS: list[Callable[[], None]] = []
INDEX: int = 0
# Blender's theme colours and the light look's panel pixels, before white mode.
FACTORY: dict[str, Value] = {}
BEFORE: dict[str, Color] = {}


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


def region_of(area: Any) -> Any:
    return next(item for item in area.regions if item.type == "WINDOW")


def click(key: str) -> None:
    area: Any
    widget: overlay.Widget
    area, widget = widgets()[key]
    region: Any = region_of(area)
    scale: float = max(1.0, float(bpy.context.preferences.system.ui_scale))
    x: int = round(region.x + (widget.bounds[0] + 8) * scale)
    y: int = round(region.y + (widget.bounds[1] + widget.bounds[3] / 2) * scale)
    event("MOUSEMOVE", "NOTHING", x, y)
    event("LEFTMOUSE", "PRESS", x, y)
    event("LEFTMOUSE", "RELEASE", x, y)


def area_named(role: str) -> Any:
    area: Any
    for area in window().screen.areas:
        if layout.role(area) == role:
            return area
    raise AssertionError(f"No {role} area")


def box(role: str, inset: int = 3) -> Box:
    """A panel's drawn region in window pixels, a little inside its edges."""
    region: Any = region_of(area_named(role))
    return (region.x + inset, region.y + inset, region.x + region.width - inset, region.y + region.height - inset)


def shot(name: str) -> Any:
    """A screenshot of the whole window as rows of RGBA from the bottom up."""
    path: Path = CHECKS / name
    bpy.ops.screen.screenshot(filepath=str(path))
    picture: Any = bpy.data.images.load(str(path), check_existing=False)
    try:
        width: int = int(picture.size[0])
        height: int = int(picture.size[1])
        pixels: Any = np.empty(width * height * 4, dtype=np.float32)
        picture.pixels.foreach_get(pixels)
    finally:
        bpy.data.images.remove(picture)
    return pixels.reshape(height, width, 4)


def pixel(pixels: Any, x: int, y: int) -> Color:
    """The usual colour of the 9 by 9 pixels from (x, y), so a grid line through them does not count."""
    block: Any = np.median(pixels[y : y + 9, x : x + 9].reshape(-1, 4), axis=0)
    return (float(block[0]), float(block[1]), float(block[2]), float(block[3]))


def close(first: Color | Value, second: Color | Value, tolerance: float = 0.012) -> bool:
    return all(abs(first[index] - second[index]) <= tolerance for index in range(3))


def strangers(pixels: Any, bounds: Box) -> float:
    """Share of a rectangle's pixels that are neither a grey nor a violet."""
    part: Any = pixels[bounds[1] : bounds[3], bounds[0] : bounds[2], :3].reshape(-1, 3)
    red: Any = part[:, 0]
    green: Any = part[:, 1]
    blue: Any = part[:, 2]
    # Greys may be a little cool, like the look's own.
    grey: Any = part.max(axis=1) - part.min(axis=1) < 0.09
    # Violet and its blends with white, grey and black: green is the weakest channel and blue at least red.
    violet: Any = (green <= np.minimum(red, blue) + 0.012) & (blue >= red - 0.04)
    return float(1.0 - np.mean(grey | violet))


def theme_value(path: str) -> Value:
    owner: Any = bpy.context.preferences.themes[0]
    name: str
    for name in path.split("."):
        owner = getattr(owner, name)
    return tuple(float(channel) for channel in owner)


def pipe(start: Point, end: Point) -> Any:
    """A finished pipe in the Tool Box colour, made the way a drawn one is."""
    brush: Brush = Brush(radius=0.03, color=get_state().color)
    samples: list[Sample] = [Sample(start, 0.03, 1.0, 1.0)]
    samples.extend(resample(samples[0], Sample(end, 0.03, 1.0, 1.0)))
    obj: Any = drawing.stroke_object(bpy.context, "pipe", brush)
    drawing.write_mesh(obj, samples, brush, "pipe")
    drawing.store_samples(obj, samples)
    return obj


# Theme colours watched through the test: a menu's background, the gaps between panels, a button's
# face, the viewport's grid, the file browser's background and chosen row, and the text editor's text.
WATCHED: tuple[str, ...] = (
    "user_interface.wcol_menu_back.inner",
    "user_interface.wcol_menu_item.text",
    "user_interface.wcol_regular.inner",
    "user_interface.editor_border",
    "view_3d.grid",
    "view_3d.object_active",
    "topbar.space.back",
    "file_browser.space.back",
    "file_browser.selected_file",
    "text_editor.space.text",
    "text_editor.syntax_string",
)


def setup() -> None:
    controller.dispatch("theme", "light")
    controller.dispatch("ruler", True)
    pipe((-1.0, -0.5, 0.0), (1.0, -0.5, 0.0))
    pipe((0.0, 0.5, 0.0), (0.0, 0.5, 1.5))
    path: str
    for path in WATCHED:
        FACTORY[path] = theme_value(path)
    layout.redraw()


def light_before() -> None:
    pixels: Any = shot("white-mode-light-before.png")
    role: str
    for role in ("toolbox", "layers", "viewport"):
        bounds: Box = box(role)
        # Low in the Tool Box and Clayers there is only panel; low in the viewport only background.
        BEFORE[role] = pixel(pixels, bounds[0] + 4, bounds[1] + (4 if role != "viewport" else 140))
    assert close(BEFORE["toolbox"], LIGHT.panel), BEFORE
    area: Any
    widget: overlay.Widget
    area, widget = widgets()["theme"]
    scale: float = max(1.0, float(bpy.context.preferences.system.ui_scale))
    if (widget.bounds[0] + 8) * scale < region_of(area).width:
        click("theme")
        REPORT["menu_opened_by"] = "pointer"
    else:
        # At a large interface scale the button is past the viewport's right edge, where no pointer
        # reaches it; its own menu is opened in its place and the choice below is still a click.
        overlay._open_popup(int(area.as_pointer()), widget.bounds, cast("list[object]", widget.payload), widget.key)
        layout.redraw()
        REPORT["menu_opened_by"] = "call"


def choose_white() -> None:
    labels: list[str] = [entry[0] for entry in overlay._POPUP.items] if overlay._POPUP is not None else []
    assert labels == ["Light mode", "Dark mode", "White mode"], labels
    click("popup_2")


def verify_white() -> None:
    assert get_state().theme == "white"
    # Blender's own interface: white menus with black text, light gaps, soft buttons, violet for colour.
    assert close(theme_value("user_interface.wcol_menu_back.inner"), (1.0, 1.0, 1.0))
    assert close(theme_value("user_interface.wcol_menu_item.text"), WHITE.text)
    assert close(theme_value("topbar.space.back"), (1.0, 1.0, 1.0), 0.02)
    assert close(theme_value("file_browser.space.back"), (1.0, 1.0, 1.0), 0.03)
    assert close(theme_value("text_editor.space.text"), WHITE.text)
    assert close(theme_value("text_editor.syntax_string"), WHITE.focus)
    assert close(theme_value("view_3d.wire"), WHITE.view_wire)
    assert close(theme_value("user_interface.axis_x"), WHITE.axes[0])
    path: str
    for path in WATCHED:
        assert theme_value(path) == blender_theme.recolored(path, FACTORY[path]) or close(
            theme_value(path), blender_theme.recolored(path, FACTORY[path]), 0.002
        ), path
    pixels: Any = shot("white-mode.png")
    found: dict[str, Color] = {}
    role: str
    for role in ("toolbox", "layers", "viewport"):
        bounds: Box = box(role)
        found[role] = pixel(pixels, bounds[0] + 4, bounds[1] + (4 if role != "viewport" else 140))
    REPORT["white_pixels"] = {key: [round(channel, 3) for channel in value] for key, value in found.items()}
    assert close(found["toolbox"], WHITE.panel), found
    assert close(found["viewport"], (1.0, 1.0, 1.0)), found
    # Clayers ends in the chat, which is white paper on the panel.
    assert close(found["layers"], WHITE.panel) or close(found["layers"], WHITE.chat.page), found
    # Only greys and violets: the whole right panel, the whole viewport, and the Tool Box's tool buttons.
    scale: float = max(1.0, float(bpy.context.preferences.system.ui_scale))
    tools: list[tuple[Any, overlay.Widget]] = [
        entry for key, entry in widgets().items() if key.startswith(("tool_", "pencil_tool_"))
    ]
    assert len(tools) >= 10, len(tools)
    region: Any = region_of(tools[0][0])
    buttons: Box = (
        round(region.x + min(entry[1].bounds[0] for entry in tools) * scale),
        round(region.y + min(entry[1].bounds[1] for entry in tools) * scale),
        round(region.x + max(entry[1].bounds[0] + entry[1].bounds[2] for entry in tools) * scale),
        round(region.y + max(entry[1].bounds[1] + entry[1].bounds[3] for entry in tools) * scale),
    )
    other: dict[str, float] = {
        "layers": strangers(pixels, box("layers")),
        "viewport": strangers(pixels, box("viewport")),
        "tool_buttons": strangers(pixels, buttons),
    }
    REPORT["other_colours"] = {key: round(value, 5) for key, value in other.items()}
    assert all(value < 0.002 for value in other.values()), other
    REPORT["white_mode_from_the_menu"] = True
    controller.dispatch("tool", "pipe")


def pipe_settings() -> None:
    assert get_state().tool == "pipe"
    shot("white-mode-pipe.png")
    click("navigation")


def popup_open() -> None:
    assert overlay._POPUP is not None
    pixels: Any = shot("white-mode-popup.png")
    REPORT["popup_other_colours"] = round(strangers(pixels, box("viewport")), 5)
    event("ESC")


def go_dark() -> None:
    controller.dispatch("tool", "select")
    controller.dispatch("theme", "dark")


def verify_dark() -> None:
    assert get_state().theme == "dark"
    # Blender's factory colours are back, exactly.
    path: str
    for path in WATCHED:
        assert close(theme_value(path), FACTORY[path], 1e-6), (path, theme_value(path), FACTORY[path])
    assert close(theme_value("view_3d.wire"), DARK.view_wire)
    assert close(theme_value("user_interface.axis_x"), LIGHT.axes[0])
    pixels: Any = shot("white-mode-dark-after.png")
    bounds: Box = box("toolbox")
    assert close(pixel(pixels, bounds[0] + 4, bounds[1] + 4), DARK.panel)
    REPORT["dark_restores_blender_colours"] = True
    controller.dispatch("theme", "light")


def verify_light() -> None:
    pixels: Any = shot("white-mode-light-after.png")
    role: str
    for role in ("toolbox", "layers", "viewport"):
        bounds: Box = box(role)
        after: Color = pixel(pixels, bounds[0] + 4, bounds[1] + (4 if role != "viewport" else 140))
        assert close(after, BEFORE[role], 0.004), (role, after, BEFORE[role])
    REPORT["light_looks_as_before"] = True
    controller.dispatch("theme", "white")


def white_again() -> None:
    # A second change to white starts again from the factory colours, not from white's own.
    path: str
    for path in WATCHED:
        assert close(theme_value(path), blender_theme.recolored(path, FACTORY[path]), 0.002), path
    REPORT["white_twice"] = True
    controller.dispatch("theme", "light")
    REPORT["passed"] = True


def advance() -> float | None:
    global INDEX
    try:
        if INDEX < len(STEPS):
            STEPS[INDEX]()
            INDEX += 1
            return 0.6
    except Exception:
        REPORT["failed_step"] = STEPS[INDEX].__name__
        REPORT["error"] = traceback.format_exc()
        bpy.ops.screen.screenshot(filepath=str(CHECKS / "white-mode-failure.png"))
    (CHECKS / "white-mode-ui-report.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")
    bpy.ops.wm.quit_blender()
    return None


STEPS.extend(
    (
        setup,
        light_before,
        choose_white,
        verify_white,
        pipe_settings,
        popup_open,
        go_dark,
        verify_dark,
        verify_light,
        white_again,
    )
)
bpy.app.timers.register(advance, first_interval=4.0)
