"""The chat panel's line icons, as outlines on a 24 by 24 grid with y down.

They follow the Crayon plug-in's Agent tab: thin lines with round ends, drawn in whatever colour the panel
gives them. Pure Python, without Blender; ui/paint.py draws them.
"""

from __future__ import annotations

from dataclasses import dataclass

from .vector import LOOP, Point, Polyline, circle, flatten, rounded

GRID: float = 24.0
# Line widths on the grid: the usual icon, and the slightly heavier small ones.
FINE: float = 1.6
FIRM: float = 1.8


@dataclass(frozen=True)
class Glyph:
    """An icon: lines to draw, shapes to fill, and the lines' width on the grid."""

    strokes: tuple[tuple[Point, ...], ...]
    fills: tuple[tuple[Point, ...], ...] = ()
    width: float = FINE


@dataclass(frozen=True)
class _Spec:
    """How an icon is written: path data, circles (cx, cy, r), boxes (x, y, w, h, r), and what is filled."""

    paths: tuple[str, ...] = ()
    circles: tuple[tuple[float, float, float], ...] = ()
    boxes: tuple[tuple[float, float, float, float, float], ...] = ()
    filled: tuple[tuple[float, float, float, float, float], ...] = ()
    width: float = FINE


_SPECS: dict[str, _Spec] = {
    "clip": _Spec(
        (
            "m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57"
            "a2 2 0 0 1-2.83-2.83l8.49-8.48",
        )
    ),
    "chevron_down": _Spec(("m6 9 6 6 6-6",)),
    "chevron_up": _Spec(("m6 15 6-6 6 6",)),
    "chevron_right": _Spec(("m9 6 6 6-6 6",)),
    # The send arrow.
    "up": _Spec(("m5 12 7-7 7 7", "M12 19V5")),
    "stop": _Spec(filled=((4.0, 4.0, 16.0, 16.0, 3.5),)),
    "copy": _Spec(("M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1",), boxes=((9.0, 9.0, 13.0, 13.0, 2.0),)),
    "thumb_up": _Spec(
        (
            "M7 10v12",
            "M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76"
            "a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z",
        )
    ),
    "thumb_down": _Spec(
        (
            "M17 14V2",
            "M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76"
            "a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z",
        )
    ),
    "check": _Spec(("M20 6 9 17l-5-5",)),
    "x": _Spec(("M7 7l10 10M17 7L7 17",), width=FIRM),
    "camera": _Spec(
        (
            "M4.6 7.8h2.6l1.6-2.3h6.4l1.6 2.3h2.6a1.6 1.6 0 0 1 1.6 1.6v8.1a1.6 1.6 0 0 1-1.6 1.6H4.6"
            "A1.6 1.6 0 0 1 3 17.5V9.4a1.6 1.6 0 0 1 1.6-1.6z",
        ),
        circles=((12.0, 13.3, 3.3),),
        width=FIRM,
    ),
    "person": _Spec(("M4.8 20c.9-3.6 3.7-5.4 7.2-5.4s6.3 1.8 7.2 5.4",), circles=((12.0, 8.5, 3.6),)),
    "folder": _Spec(("M3.5 7.5a2 2 0 0 1 2-2h4l2 2.3h7a2 2 0 0 1 2 2v7.7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z",)),
    # A prompt: the assistants are command-line programs.
    "terminal": _Spec(("M5 7l5 5-5 5M12.5 18H19",)),
    "history": _Spec(("M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8", "M3 3v5h5", "M12 7v5l4 2")),
    "new_chat": _Spec(
        (
            "M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7",
            "M18.4 2.6a1 1 0 0 1 3 3l-9 9a2 2 0 0 1-.85.5l-2.87.84a.5.5 0 0 1-.62-.62l.84-2.87a2 2 0 0 1 .5-.85z",
        )
    ),
    # This app's own: the web, the selected objects, and the whole drawing.
    "globe": _Spec(("M3 12h18", "M12 3c3.4 2.6 3.4 15.4 0 18c-3.4-2.6-3.4-15.4 0-18"), circles=((12.0, 12.0, 9.0),)),
    "pointer": _Spec(("M5.5 4.5l4.9 14 2.3-5.9 5.9-2.3z",)),
    "layers": _Spec(("M12 4 3.5 8.5 12 13l8.5-4.5z", "M3.5 12.5 12 17l8.5-4.5", "M3.5 16.5 12 21l8.5-4.5")),
}
_GLYPHS: dict[str, Glyph] = {}
_LOOP: tuple[Point, ...] = ()


def names() -> tuple[str, ...]:
    return tuple(_SPECS)


def glyph(name: str) -> Glyph:
    """An icon by name, flattened once; an unknown name is an empty icon."""
    found: Glyph | None = _GLYPHS.get(name)
    if found is None:
        spec: _Spec = _SPECS.get(name, _Spec())
        strokes: list[tuple[Point, ...]] = []
        data: str
        line: Polyline
        for data in spec.paths:
            for line in flatten(data):
                strokes.append(tuple(line))
        cx: float
        cy: float
        radius: float
        for cx, cy, radius in spec.circles:
            strokes.append(tuple(circle(cx, cy, radius)))
        x: float
        y: float
        w: float
        h: float
        for x, y, w, h, radius in spec.boxes:
            outline: Polyline = rounded(x, y, w, h, radius)
            strokes.append(tuple(outline + [outline[0]]))
        fills: list[tuple[Point, ...]] = []
        for x, y, w, h, radius in spec.filled:
            fills.append(tuple(rounded(x, y, w, h, radius)))
        found = Glyph(tuple(strokes), tuple(fills), spec.width)
        _GLYPHS[name] = found
    return found


def loop() -> tuple[Point, ...]:
    """The loop of the agent's mark, as one line."""
    global _LOOP
    if not _LOOP:
        _LOOP = tuple(flatten(LOOP, 0.25)[0])
    return _LOOP
