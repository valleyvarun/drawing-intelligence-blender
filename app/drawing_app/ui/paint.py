"""Small GPU/BLF drawing helpers for the custom workspace controls."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any, TypeAlias

from ..core.blender import Matrix, batch_for_shader, blf, bpy, gpu
from ..core.theme import Chat, Color, Palette, colors, icon_colors
from .glyphs import GRID, Glyph
from .glyphs import glyph as glyph_shape
from .glyphs import loop as loop_shape
from .vector import Mark, part, rounded, sides
from .vector import circle as circle_outline

__all__: list[str] = ["Chat", "Color", "Palette", "Point", "colors"]

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")
Point: TypeAlias = tuple[float, float]
_SHADER: Any = None
_SMOOTH_SHADER: Any = None
_ICON_SHADER: Any = None
# Icon batches by icon name and look: the white look redraws icons in its own colours.
_ICON_BATCHES: dict[tuple[str, str], Any] = {}
_BLENDER_ICONS: dict[str, str] = {
    "move": "ops.transform.translate.dat",
    "rotate": "ops.transform.rotate.dat",
    "scale": "ops.transform.resize.dat",
    "grease": "ops.gpencil.draw.dat",
    "builtin_brush.Erase": "brush.gpencil_draw.erase.dat",
    "builtin_brush.Fill": "brush.gpencil_draw.fill.dat",
    "builtin.trim": "ops.gpencil.stroke_trim.dat",
    "builtin.line": "ops.gpencil.primitive_line.dat",
    "builtin.polyline": "ops.gpencil.primitive_polyline.dat",
    "builtin.arc": "ops.gpencil.primitive_arc.dat",
    "builtin.curve": "ops.gpencil.primitive_curve.dat",
    "builtin.box": "ops.gpencil.primitive_box.dat",
    "builtin.circle": "ops.gpencil.primitive_circle.dat",
    # Built by scripts/build_app_icons.py in the box icon's colour and line width.
    "shape": "app.shape.dat",
    "printer": "app.printer.dat",
    "extruder": "app.extruder.dat",
    "sketch": "app.sketch.dat",
    "builtin.eyedropper": "ops.paint.eyedropper_add.dat",
}
_IMAGES: dict[str, Any] = {}
# Recoloured copies of the picture icons, by file name and look.
_TINTED: dict[tuple[str, str], Any] = {}
_FONT: int = -1
_FONT_PATH: str = ""
# The fixed-width font, for code.
_MONO: int = -1
_MONO_PATH: str = ""
_TEXT_SCALE: float = 1.0
# Widths of text already measured, by text, size, and font.
_WIDTHS: dict[tuple[str, float, bool], float] = {}
# The fonts have one weight: heavier text is drawn twice, this many pixels apart. Italic text leans.
MEDIUM: float = 0.25
BOLD: float = 0.45
SLANT: float = 0.2
# Height of the font's capital letters as a share of its size: text is centred on them.
CAP_HEIGHT: float = 0.727
# Smooth-line shader, and the batches of the chat's line icons by name.
_POLYLINE: Any = None
_GLYPH_BATCHES: dict[str, tuple[list[Any], list[Any]]] = {}
# Small pictures by their Attachment.thumb text; None is one that cannot be shown.
_THUMBS: dict[str, Any] = {}
THUMB_LIMIT: int = 96
# A clipping rectangle in pixels: left, bottom, width, height.
Clip: TypeAlias = tuple[int, int, int, int]
# How many clipping rectangles are open, one inside the other.
_CLIPS: int = 0
# Leans text to the right about its baseline.
_LEAN: Any = Matrix(((1.0, SLANT, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0)))


def set_scale(scale: float) -> None:
    global _TEXT_SCALE
    if max(1.0, scale) != _TEXT_SCALE:
        _WIDTHS.clear()
    _TEXT_SCALE = max(1.0, scale)


def _load_font(name: str) -> tuple[int, str]:
    folder: str = f"{bpy.app.version[0]}.{bpy.app.version[1]}"
    path: Path = Path(bpy.app.binary_path).parent / folder / "datafiles/fonts" / name
    location: str = str(path) if path.is_file() else ""
    return (int(blf.load(location)) if location else 0), location


def _font(mono: bool = False) -> int:
    global _FONT, _FONT_PATH, _MONO, _MONO_PATH
    if mono:
        if _MONO < 0:
            _MONO, _MONO_PATH = _load_font("DejaVuSansMono.woff2")
        return _MONO
    if _FONT < 0:
        _FONT, _FONT_PATH = _load_font("Inter.woff2")
    return _FONT


def measure(label: str, size: float = 13.0, *, mono: bool = False) -> float:
    key: tuple[str, float, bool] = (label, size, mono)
    known: float | None = _WIDTHS.get(key)
    if known is not None:
        return known
    font: int = _font(mono)
    blf.size(font, size * _TEXT_SCALE)
    width: float = float(blf.dimensions(font, label)[0]) / _TEXT_SCALE
    if len(_WIDTHS) > 20000:
        _WIDTHS.clear()
    _WIDTHS[key] = width
    return width


def baseline(bottom: float, height: float, size: float) -> float:
    """Where text of `size` sits so that its capitals are centred in a row from `bottom` up `height`."""
    return bottom + (height - size * CAP_HEIGHT) / 2.0


def _fit(label: str, start: int, end: int, width: float, size: float, mono: bool = False) -> int:
    """End of the longest prefix of label[start:end] that fits `width` (at least one character)."""
    low: int = start + 1
    high: int = end
    while low < high:
        middle: int = (low + high + 1) // 2
        if measure(label[start:middle], size, mono=mono) <= width:
            low = middle
        else:
            high = middle - 1
    return low


def fit(label: str, width: float, size: float = 13.0, *, mono: bool = False) -> int:
    """How many characters of `label` fit `width` (at least one)."""
    return _fit(label, 0, len(label), width, size, mono) if label else 0


def wrap(label: str, width: float, size: float = 13.0, *, mono: bool = False) -> list[tuple[int, int]]:
    """Visual lines of `label` as (start, end) offsets: words wrap within `width`; newlines always break."""
    spans: list[tuple[int, int]] = []
    space: float = measure(" ", size, mono=mono)
    paragraph: int = 0
    while True:
        newline: int = label.find("\n", paragraph)
        end: int = len(label) if newline < 0 else newline
        start: int = paragraph
        used: float = 0.0
        cursor: int = paragraph
        while cursor < end:
            gap: int = label.find(" ", cursor, end)
            word_end: int = end if gap < 0 else gap
            word: float = measure(label[cursor:word_end], size, mono=mono) if word_end > cursor else 0.0
            if used > 0.0 and used + word > width:
                spans.append((start, cursor))
                start = cursor
                used = 0.0
            # A word wider than the line breaks between characters.
            while word > width and word_end - cursor > 1:
                cut: int = _fit(label, cursor, word_end, width, size, mono)
                spans.append((cursor, cut))
                cursor = start = cut
                word = measure(label[cursor:word_end], size, mono=mono)
            used += word + (space if gap >= 0 else 0.0)
            cursor = word_end + (1 if gap >= 0 else 0)
        spans.append((start, end))
        if newline < 0:
            return spans
        paragraph = newline + 1


def _shader() -> Any:
    global _SHADER
    if _SHADER is None:
        _SHADER = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _SHADER


def polygon(points: list[Point], color: Color) -> None:
    if len(points) < 3:
        return
    indices: list[tuple[int, int, int]] = []
    index: int
    for index in range(1, len(points) - 1):
        indices.append((0, index, index + 1))
    shader: Any = _shader()
    batch: Any = batch_for_shader(shader, "TRIS", {"pos": points}, indices=indices)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def gradient(points: list[Point], colors: list[Color]) -> None:
    """Convex polygon whose corner colours blend across it."""
    global _SMOOTH_SHADER
    if len(points) < 3 or len(colors) != len(points):
        return
    if _SMOOTH_SHADER is None:
        _SMOOTH_SHADER = gpu.shader.from_builtin("SMOOTH_COLOR")
    indices: list[tuple[int, int, int]] = []
    index: int
    for index in range(1, len(points) - 1):
        indices.append((0, index, index + 1))
    batch: Any = batch_for_shader(_SMOOTH_SHADER, "TRIS", {"pos": points, "color": colors}, indices=indices)
    _SMOOTH_SHADER.bind()
    batch.draw(_SMOOTH_SHADER)


def rect(x: float, y: float, w: float, h: float, color: Color, radius: float = 0.0) -> None:
    if radius <= 0.0:
        polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], color)
        return
    r: float = min(radius, w * 0.5, h * 0.5)
    points: list[Point] = []
    cx: float
    cy: float
    start: float
    for cx, cy, start in (
        (x + w - r, y + r, -90.0),
        (x + w - r, y + h - r, 0.0),
        (x + r, y + h - r, 90.0),
        (x + r, y + r, 180.0),
    ):
        index: int
        for index in range(6):
            angle: float = math.radians(start + index * 18.0)
            points.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    polygon(points, color)


def line(points: list[Point], color: Color | None = None, width: float = 1.3, closed: bool = False) -> None:
    """A line in the text colour unless given another."""
    if len(points) < 2:
        return
    if color is None:
        color = colors().text
    shader: Any = _shader()
    vertices: list[Point] = points + [points[0]] if closed else points
    batch: Any = batch_for_shader(shader, "LINE_STRIP", {"pos": vertices})
    gpu.state.line_width_set(width)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)
    gpu.state.line_width_set(1.0)


def stroke(points: Sequence[Point], color: Color, width: float = 1.3, closed: bool = False) -> None:
    """A smooth line through `points`, `width` UI units wide."""
    global _POLYLINE
    if len(points) < 2:
        return
    if _POLYLINE is None:
        _POLYLINE = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    pairs: list[Point] = []
    index: int
    for index in range(1, len(points)):
        pairs.append(points[index - 1])
        pairs.append(points[index])
    if closed:
        pairs.append(points[-1])
        pairs.append(points[0])
    batch: Any = batch_for_shader(_POLYLINE, "LINES", {"pos": pairs})
    _POLYLINE.bind()
    _POLYLINE.uniform_float("viewportSize", tuple(gpu.state.viewport_get())[2:])
    _POLYLINE.uniform_float("lineWidth", max(0.6, width * _TEXT_SCALE))
    _POLYLINE.uniform_float("color", color)
    batch.draw(_POLYLINE)


def band(points: Sequence[Point], color: Color, width: float) -> None:
    """A wide smooth line. stroke() draws each piece of a line on its own, which leaves a wide line ragged
    where it bends; this fills the line as one strip and draws only its two edges smooth.

    Thin or see-through lines are left to stroke(), where the gaps are too small to see.
    """
    if width * _TEXT_SCALE < 2.5 or color[3] < 0.999:
        stroke(points, color, width)
        return
    left: list[Point]
    right: list[Point]
    # The strip stops half a pixel short of the line's edge; a one-pixel smooth line along it makes up the rest.
    left, right = sides(points, width / 2.0 - 0.5 / _TEXT_SCALE)
    count: int = len(left)
    if count < 2:
        return
    indices: list[tuple[int, int, int]] = []
    index: int
    for index in range(count - 1):
        indices.append((index, index + 1, count + index))
        indices.append((index + 1, count + index + 1, count + index))
    shader: Any = _shader()
    batch: Any = batch_for_shader(shader, "TRIS", {"pos": left + right}, indices=indices)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)
    stroke(left, color, 1.0 / _TEXT_SCALE)
    stroke(right, color, 1.0 / _TEXT_SCALE)


def ring(x: float, y: float, w: float, h: float, color: Color, radius: float = 0.0, width: float = 1.0) -> None:
    """The outline of a rectangle with round corners, drawn just inside it."""
    inset: float = width / 2.0
    stroke(
        rounded(x + inset, y + inset, w - width, h - width, max(0.0, radius - inset)),
        color,
        width,
        closed=True,
    )


def disc(x: float, y: float, radius: float, color: Color) -> None:
    """A filled circle with a smooth edge."""
    outline: list[Point] = circle_outline(x, y, radius, 24)
    polygon(outline[:-1], color)
    stroke(outline, color, 1.0)


def arc(x: float, y: float, radius: float, start: float, sweep: float, color: Color, width: float = 1.6) -> None:
    """Part of a circle's outline, from `start` on through `sweep` (radians, counter-clockwise)."""
    steps: int = max(4, math.ceil(abs(sweep) * 6.0))
    points: list[Point] = []
    index: int
    for index in range(steps + 1):
        angle: float = start + sweep * index / steps
        points.append((x + radius * math.cos(angle), y + radius * math.sin(angle)))
    stroke(points, color, width)


def _glyph_batches(name: str) -> tuple[list[Any], list[Any]]:
    """A line icon's strokes and filled shapes as batches on its 24-unit grid, y up."""
    global _POLYLINE
    if _POLYLINE is None:
        _POLYLINE = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    found: tuple[list[Any], list[Any]] | None = _GLYPH_BATCHES.get(name)
    if found is None:
        shape: Glyph = glyph_shape(name)
        strokes: list[Any] = []
        outline: tuple[Point, ...]
        for outline in shape.strokes:
            pairs: list[Point] = []
            index: int
            for index in range(1, len(outline)):
                pairs.append((outline[index - 1][0], GRID - outline[index - 1][1]))
                pairs.append((outline[index][0], GRID - outline[index][1]))
            if pairs:
                strokes.append(batch_for_shader(_POLYLINE, "LINES", {"pos": pairs}))
        fills: list[Any] = []
        for outline in shape.fills:
            corners: list[Point] = []
            corner: Point
            for corner in outline:
                corners.append((corner[0], GRID - corner[1]))
            triangles: list[tuple[int, int, int]] = []
            for index in range(1, len(corners) - 1):
                triangles.append((0, index, index + 1))
            if triangles:
                fills.append(batch_for_shader(_shader(), "TRIS", {"pos": corners}, indices=triangles))
        found = (strokes, fills)
        _GLYPH_BATCHES[name] = found
    return found


def glyph(name: str, x: float, y: float, size: float, color: Color, weight: float = 0.0) -> None:
    """One of the chat's line icons in a square of `size` whose lower left corner is (x, y).

    `weight` is the line's width on the icon's 24-unit grid; 0 uses the icon's own.
    """
    strokes: list[Any]
    fills: list[Any]
    strokes, fills = _glyph_batches(name)
    scale: float = size / GRID
    gpu.matrix.push()
    try:
        gpu.matrix.translate((x, y, 0.0))
        gpu.matrix.scale((scale, scale, 1.0))
        batch: Any
        if fills:
            shader: Any = _shader()
            shader.bind()
            shader.uniform_float("color", color)
            for batch in fills:
                batch.draw(shader)
        if strokes:
            _POLYLINE.bind()
            _POLYLINE.uniform_float("viewportSize", tuple(gpu.state.viewport_get())[2:])
            _POLYLINE.uniform_float("lineWidth", max(0.6, (weight or glyph_shape(name).width) * scale * _TEXT_SCALE))
            _POLYLINE.uniform_float("color", color)
            for batch in strokes:
                batch.draw(_POLYLINE)
    finally:
        gpu.matrix.pop()


def mark(state: Mark, x: float, y: float, size: float, color: Color) -> None:
    """The agent's mark (a loop around a dot) in a square of `size` whose lower left corner is (x, y)."""
    scale: float = size / GRID
    loop: tuple[Point, ...] = loop_shape()
    span: tuple[float, float]
    point: Point
    if state.echo > 0.0:
        # A faint second line beside the loop.
        echo: list[Point] = []
        for point in loop:
            echo.append((x + (point[0] + 0.45) * scale, y + (GRID - point[1] - 0.4) * scale))
        stroke(echo, (color[0], color[1], color[2], color[3] * state.echo), 1.0 * scale)
    for span in state.arcs:
        piece: list[Point] = []
        for point in part(loop, span[0], span[1]):
            piece.append((x + point[0] * scale, y + (GRID - point[1]) * scale))
        if len(piece) > 1:
            band(piece, color, 2.1 * scale)
            # Round ends, as the loop is drawn with a round pen.
            if size >= 30.0:
                disc(piece[0][0], piece[0][1], 1.05 * scale - 0.5, color)
                disc(piece[-1][0], piece[-1][1], 1.05 * scale - 0.5, color)
    if state.dot > 0.0:
        disc(x + 12.0 * scale, y + 12.0 * scale, 2.1 * scale * state.dot, color)


def clip(x: float, y: float, w: float, h: float) -> Clip:
    """Draw only inside a rectangle (UI units) until unclip() is given what this returns.

    Clips nest: one made inside another keeps to both.
    """
    global _CLIPS
    view: Clip = tuple(gpu.state.viewport_get())
    previous: Clip = tuple(gpu.state.scissor_get())
    # A region drawn in part keeps to that part; anything else is the whole region.
    base: Clip = previous if previous[2] > 0 and previous[3] > 0 else (0, 0, view[2], view[3])
    left: int = max(base[0], math.floor(x * _TEXT_SCALE))
    bottom: int = max(base[1], math.floor(y * _TEXT_SCALE))
    right: int = min(base[0] + base[2], math.ceil((x + w) * _TEXT_SCALE))
    top: int = min(base[1] + base[3], math.ceil((y + h) * _TEXT_SCALE))
    gpu.state.scissor_set(left, bottom, max(0, right - left), max(0, top - bottom))
    gpu.state.scissor_test_set(True)
    _CLIPS += 1
    return base


def unclip(previous: Clip) -> None:
    global _CLIPS
    _CLIPS = max(0, _CLIPS - 1)
    gpu.state.scissor_set(previous[0], previous[1], previous[2], previous[3])
    gpu.state.scissor_test_set(_CLIPS > 0)


def end_clips() -> None:
    """Stop clipping, whatever was left open: called when a region's drawing ends."""
    global _CLIPS
    if _CLIPS:
        _CLIPS = 0
        gpu.state.scissor_test_set(False)


def circle(x: float, y: float, radius: float, color: Color | None = None, fill: bool = False) -> None:
    if color is None:
        color = colors().text
    points: list[Point] = []
    index: int
    for index in range(33):
        angle: float = index * math.tau / 32
        points.append((x + radius * math.cos(angle), y + radius * math.sin(angle)))
    if fill:
        polygon(points, color)
    else:
        line(points, color)


def text(
    label: str,
    x: float,
    y: float,
    size: float = 13.0,
    color: Color | None = None,
    max_width: float = 0.0,
    *,
    weight: float = 0.0,
    mono: bool = False,
    slant: bool = False,
) -> None:
    """Text with its baseline at `y`; `weight` is MEDIUM or BOLD for heavier text, and `slant` leans it."""
    if color is None:
        color = colors().text
    font: int = _font(mono)
    blf.size(font, size * _TEXT_SCALE)
    blf.disable(font, blf.SHADOW)
    blf.disable(font, blf.ROTATION)
    blf.disable(font, blf.CLIPPING)
    value: str = label
    if max_width > 0.0 and blf.dimensions(font, value)[0] / _TEXT_SCALE > max_width:
        while value and blf.dimensions(font, value + "...")[0] / _TEXT_SCALE > max_width:
            value = value[:-1]
        value += "..."
    blf.color(font, *color)
    blend: str = gpu.state.blend_get()
    gpu.matrix.push()
    try:
        gpu.matrix.scale((1.0 / _TEXT_SCALE, 1.0 / _TEXT_SCALE, 1.0))
        if slant:
            # Lean about the baseline.
            gpu.matrix.translate((0.0, y * _TEXT_SCALE, 0.0))
            gpu.matrix.multiply_matrix(_LEAN)
            gpu.matrix.translate((0.0, -y * _TEXT_SCALE, 0.0))
        blf.position(font, x * _TEXT_SCALE, y * _TEXT_SCALE, 0)
        blf.draw(font, value)
        if weight > 0.0:
            # BLF places text on whole pixels; the second layer is moved by the matrix instead.
            gpu.matrix.translate((weight * _TEXT_SCALE, 0.0, 0.0))
            blf.draw(font, value)
    finally:
        gpu.matrix.pop()
        # BLF disables blending when it finishes drawing text.
        gpu.state.blend_set(blend)


def tint_pixels(pixels: Any, ink: Color, accent: Color) -> Any:
    """A picture's pixels (rows of RGBA, 0-1) in two colours: greys run from ink to white, colours are the accent.

    Each pixel keeps its lightness and its alpha, so shading and soft edges stay.
    """
    source: Any = np.asarray(pixels, dtype=np.float32).reshape(-1, 4)
    rgb: Any = source[:, :3]
    light: Any = (rgb @ np.array((0.299, 0.587, 0.114), dtype=np.float32))[:, None]
    spread: Any = (rgb.max(axis=1) - rgb.min(axis=1))[:, None]
    dark: Any = np.array(ink[:3], dtype=np.float32)
    hue: Any = np.array(accent[:3], dtype=np.float32)
    grey: Any = dark + (1.0 - dark) * light
    # The accent at its own lightness, darker toward ink and lighter toward white around it.
    level: float = float(hue @ np.array((0.299, 0.587, 0.114), dtype=np.float32))
    below: Any = dark + (hue - dark) * np.clip(light / max(level, 1e-6), 0.0, 1.0)
    above: Any = hue + (1.0 - hue) * np.clip((light - level) / max(1.0 - level, 1e-6), 0.0, 1.0)
    coloured: Any = np.where(light < level, below, above)
    # Pixels between grey and colour blend, so edges inside the picture stay smooth.
    share: Any = np.clip((spread - 0.08) / 0.22, 0.0, 1.0)
    result: Any = np.empty_like(source)
    result[:, :3] = grey + (coloured - grey) * share
    result[:, 3] = source[:, 3]
    return result


def _tinted(name: str, picture: Any, look: Palette) -> Any:
    """Texture of a picture icon in the look's two colours, built once per look."""
    key: tuple[str, str] = (name, look.name)
    if key not in _TINTED:
        width: int = int(picture.size[0])
        height: int = int(picture.size[1])
        pixels: Any = np.empty(width * height * 4, dtype=np.float32)
        picture.pixels.foreach_get(pixels)
        tinted: Any = tint_pixels(pixels, look.text, look.focus)
        # Drawn with premultiplied alpha, so see-through edges do not darken.
        tinted[:, :3] *= tinted[:, 3:4]
        buffer: Any = gpu.types.Buffer("FLOAT", width * height * 4, tinted.reshape(-1))
        _TINTED[key] = gpu.types.GPUTexture((width, height), format="RGBA8", data=buffer)
    return _TINTED[key]


def image(name: str, x: float, y: float, size: float) -> bool:
    path: Path = Path(__file__).resolve().parents[1] / "assets" / name
    if not path.is_file():
        return False
    cached: Any = _IMAGES.get(name)
    if cached is not None:
        try:
            if bpy.data.images.get(cached.name) != cached:
                _IMAGES.pop(name, None)
        except ReferenceError:
            _IMAGES.pop(name, None)
    if name not in _IMAGES:
        _IMAGES[name] = bpy.data.images.load(str(path), check_existing=True)
    look: Palette = colors()
    texture: Any = _tinted(name, _IMAGES[name], look) if look.recolor else gpu.texture.from_image(_IMAGES[name])
    shader: Any = gpu.shader.from_builtin("IMAGE")
    batch: Any = batch_for_shader(
        shader,
        "TRI_FAN",
        {
            "pos": [(x, y), (x + size, y), (x + size, y + size), (x, y + size)],
            "texCoord": [(0, 0), (1, 0), (1, 1), (0, 1)],
        },
    )
    shader.bind()
    shader.uniform_sampler("image", texture)
    blend: str = gpu.state.blend_get()
    gpu.state.blend_set("ALPHA_PREMULT" if look.recolor or _IMAGES[name].alpha_mode == "PREMUL" else "ALPHA")
    try:
        batch.draw(shader)
    finally:
        gpu.state.blend_set(blend)
    return True


# Reads a small picture's text: its width, its height, and its RGBA bytes from the bottom row up.
ThumbReader: TypeAlias = Callable[[str], "tuple[int, int, bytes] | None"]


def _thumb_texture(data: str, read: ThumbReader) -> Any:
    """Texture of a small picture, built once; None when its text cannot be read."""
    if data not in _THUMBS:
        if len(_THUMBS) >= THUMB_LIMIT:
            _THUMBS.clear()
        texture: Any = None
        decoded: tuple[int, int, bytes] | None = read(data)
        if decoded is not None:
            width: int = decoded[0]
            height: int = decoded[1]
            pixels: Any = np.frombuffer(decoded[2], dtype=np.uint8).astype(np.float32) / 255.0
            buffer: Any = gpu.types.Buffer("FLOAT", width * height * 4, pixels)
            texture = gpu.types.GPUTexture((width, height), format="RGBA8", data=buffer)
        _THUMBS[data] = texture
    return _THUMBS[data]


def thumb(data: str, read: ThumbReader, x: float, y: float, size: float, radius: float = 0.0) -> bool:
    """A small picture (Attachment.thumb) filling a square with round corners; False when it cannot be shown."""
    texture: Any = _thumb_texture(data, read)
    if texture is None:
        return False
    width: float = float(texture.width)
    height: float = float(texture.height)
    # The picture covers the square: its longer side is cut off evenly at both ends.
    across: float = min(1.0, height / width) if width > 0.0 else 1.0
    up: float = min(1.0, width / height) if height > 0.0 else 1.0
    corners: list[Point] = rounded(x, y, size, size, radius)
    places: list[Point] = []
    corner: Point
    for corner in corners:
        places.append((0.5 + ((corner[0] - x) / size - 0.5) * across, 0.5 + ((corner[1] - y) / size - 0.5) * up))
    shader: Any = gpu.shader.from_builtin("IMAGE")
    batch: Any = batch_for_shader(shader, "TRI_FAN", {"pos": corners, "texCoord": places})
    shader.bind()
    shader.uniform_sampler("image", texture)
    batch.draw(shader)
    return True


def load_icon_geometry(path: Path) -> tuple[list[Point], list[Color]]:
    """Read Blender's VCO triangle format, preserving its coordinates and vertex colors."""
    data: bytes = path.read_bytes()
    if len(data) <= 8 or data[:4] != b"VCO\x00" or (len(data) - 8) % 18:
        raise ValueError(f"Invalid Blender toolbar icon: {path.name}")
    count: int = (len(data) - 8) // 6
    color_start: int = 8 + count * 2
    vertices: list[Point] = []
    colors: list[Color] = []
    index: int
    for index in range(count):
        position: int = 8 + index * 2
        color: int = color_start + index * 4
        vertices.append((float(data[position]), float(data[position + 1])))
        colors.append((data[color] / 255.0, data[color + 1] / 255.0, data[color + 2] / 255.0, data[color + 3] / 255.0))
    return vertices, colors


def _blender_icon(name: str, x: float, y: float, size: float) -> None:
    global _ICON_SHADER
    if _ICON_SHADER is None:
        _ICON_SHADER = gpu.shader.from_builtin("SMOOTH_COLOR")
    look: Palette = colors()
    key: tuple[str, str] = (name, look.name if look.recolor else "")
    if key not in _ICON_BATCHES:
        path: Path = Path(__file__).resolve().parents[1] / "assets/blender" / _BLENDER_ICONS[name]
        vertices: list[Point]
        shades: list[Color]
        vertices, shades = load_icon_geometry(path)
        if look.recolor:
            shades = icon_colors(shades, look.text, look.focus)
        _ICON_BATCHES[key] = batch_for_shader(_ICON_SHADER, "TRIS", {"pos": vertices, "color": shades})
    gpu.matrix.push()
    try:
        gpu.matrix.translate((x, y, 0.0))
        # Blender rasterizes these byte coordinates on a 256-unit canvas.
        gpu.matrix.scale((size / 256.0, size / 256.0, 1.0))
        _ICON_SHADER.bind()
        _ICON_BATCHES[key].draw(_ICON_SHADER)
    finally:
        gpu.matrix.pop()


def icon(name: str, x: float, y: float, size: float, color: Color | None = None) -> None:
    look: Palette = colors()
    if color is None:
        color = look.text
    cx: float = x + size * 0.5
    cy: float = y + size * 0.5
    r: float = size * 0.30
    if name in ("paint", "pipe", "plane") and image(
        {"paint": "brush_oval.png", "pipe": "brush_sphere.png", "plane": "drawing_plane.png"}[name], x, y, size
    ):
        return
    if name in _BLENDER_ICONS:
        _blender_icon(name, x, y, size)
    elif name in ("cursor", "cursor_active"):
        circle(cx, cy, r * 0.75, color)
        line([(cx - r * 1.3, cy), (cx + r * 1.3, cy)], look.cross_a)
        line([(cx, cy - r * 1.3), (cx, cy + r * 1.3)], look.cross_b)
        circle(cx, cy, 2, color, True)
    elif name in ("eye", "visible"):
        line(
            [
                (cx - r, cy),
                (cx - r * 0.5, cy + r * 0.55),
                (cx + r * 0.5, cy + r * 0.55),
                (cx + r, cy),
                (cx + r * 0.5, cy - r * 0.55),
                (cx - r * 0.5, cy - r * 0.55),
            ],
            color,
            closed=True,
        )
        circle(cx, cy, r * 0.4, color)
    elif name in ("lock", "locked"):
        rect(cx - r * 0.65, cy - r * 0.7, r * 1.3, r, color, 1)
        line(
            [
                (cx - r * 0.5, cy + r * 0.2),
                (cx - r * 0.5, cy + r * 0.8),
                (cx + r * 0.5, cy + r * 0.8),
                (cx + r * 0.5, cy + r * 0.2),
            ],
            color,
        )
    elif name == "active":
        line([(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)], color, closed=True)
        rect(cx - r * 0.45, cy - r * 0.45, r * 0.9, r * 0.9, color)
    elif name == "ruler":
        line([(cx - r, cy - r * 0.6), (cx + r, cy + r * 0.6)], color, 3)
        line([(cx - r * 0.5, cy), (cx - r * 0.3, cy - r * 0.35)], color)
        line([(cx, cy + r * 0.3), (cx + r * 0.2, cy - r * 0.05)], color)
    elif name == "check":
        # A tick: confirm.
        line([(cx - r, cy), (cx - r * 0.3, cy - r * 0.75), (cx + r, cy + r * 0.75)], look.confirm, 2.5)
    elif name == "cancel":
        # A cross: cancel.
        line([(cx - r * 0.8, cy - r * 0.8), (cx + r * 0.8, cy + r * 0.8)], look.cancel, 2.5)
        line([(cx - r * 0.8, cy + r * 0.8), (cx + r * 0.8, cy - r * 0.8)], look.cancel, 2.5)
    elif name == "on_object":
        polygon(
            [
                (cx - r, cy - r * 0.5),
                (cx, cy - r),
                (cx + r, cy - r * 0.5),
                (cx + r, cy + r * 0.6),
                (cx, cy + r),
                (cx - r, cy + r * 0.6),
            ],
            look.object_fill,
        )
        line([(cx - r, cy + r * 0.5), (cx, cy), (cx + r, cy + r * 0.5)], color)
        line([(cx, cy), (cx, cy - r)], color)
    else:
        text(
            {"group": "+", "ungroup": "-", "pressure": "P", "add": "+"}.get(name, name[:1].upper()),
            x + size * 0.25,
            y + size * 0.25,
            size * 0.48,
            color,
        )


def invalidate_images() -> None:
    _IMAGES.clear()
    _TINTED.clear()


def release() -> None:
    global _SHADER, _SMOOTH_SHADER, _ICON_SHADER, _POLYLINE, _FONT, _FONT_PATH, _MONO, _MONO_PATH, _CLIPS
    _SHADER = None
    _SMOOTH_SHADER = None
    _ICON_SHADER = None
    _POLYLINE = None
    _ICON_BATCHES.clear()
    _GLYPH_BATCHES.clear()
    _IMAGES.clear()
    _TINTED.clear()
    _THUMBS.clear()
    _WIDTHS.clear()
    _CLIPS = 0
    if _FONT_PATH:
        blf.unload(_FONT_PATH)
    if _MONO_PATH:
        blf.unload(_MONO_PATH)
    _FONT = -1
    _FONT_PATH = ""
    _MONO = -1
    _MONO_PATH = ""
