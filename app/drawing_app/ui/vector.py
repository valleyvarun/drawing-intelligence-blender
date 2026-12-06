"""Line drawings for the chat panel: SVG path data as polylines, parts of a stroke, easing, and the agent's mark.

Pure Python, without Blender. Points keep the path's own coordinates: a 24 by 24 grid with y down.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeAlias

Point: TypeAlias = tuple[float, float]
Polyline: TypeAlias = list[Point]

# A command letter, or a number as path data writes it ("-.8", "1.92", "3e-2").
_TOKEN: re.Pattern[str] = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])|([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
# Numbers each command takes.
_ARITY: dict[str, int] = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}
# Longest piece of a flattened curve, in grid units.
DETAIL: float = 0.45
# The agent's mark: one loop around a dot (Crayon's Agent tab).
LOOP: str = (
    "M5.4 14.4C4.1 10.3 7 6 11.5 5.2c4.6-.8 8.3 2 8.3 5.7 0 4.2-4.2 7.9-8.8 8.1-3.5.2-6-1.6-5.4-4.3.5-2.4 3.4-4.2 6.4-4.1"
)


def _cubic(start: Point, first: Point, second: Point, end: Point, detail: float) -> Polyline:
    """Points along a cubic curve after its start."""
    span: float = math.dist(start, first) + math.dist(first, second) + math.dist(second, end)
    steps: int = max(2, min(48, math.ceil(span / max(detail, 1e-3))))
    points: Polyline = []
    index: int
    for index in range(1, steps + 1):
        t: float = index / steps
        u: float = 1.0 - t
        a: float = u * u * u
        b: float = 3.0 * u * u * t
        c: float = 3.0 * u * t * t
        d: float = t * t * t
        points.append(
            (
                a * start[0] + b * first[0] + c * second[0] + d * end[0],
                a * start[1] + b * first[1] + c * second[1] + d * end[1],
            )
        )
    return points


def _arc(
    start: Point, rx: float, ry: float, turn: float, large: bool, sweep: bool, end: Point, detail: float
) -> Polyline:
    """Points along an elliptical arc after its start, from SVG's end-point form."""
    if start == end:
        return []
    rx = abs(rx)
    ry = abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        return [end]
    angle: float = math.radians(turn)
    cosine: float = math.cos(angle)
    sine: float = math.sin(angle)
    # The start, seen from the middle of the chord and along the ellipse's own axes.
    half_x: float = (start[0] - end[0]) / 2.0
    half_y: float = (start[1] - end[1]) / 2.0
    x1: float = cosine * half_x + sine * half_y
    y1: float = -sine * half_x + cosine * half_y
    # Radii too small to span the chord grow until they do.
    spread: float = (x1 * x1) / (rx * rx) + (y1 * y1) / (ry * ry)
    if spread > 1.0:
        rx *= math.sqrt(spread)
        ry *= math.sqrt(spread)
    above: float = rx * rx * ry * ry - rx * rx * y1 * y1 - ry * ry * x1 * x1
    below: float = rx * rx * y1 * y1 + ry * ry * x1 * x1
    factor: float = math.sqrt(max(0.0, above / below)) if below > 1e-12 else 0.0
    if large == sweep:
        factor = -factor
    cx1: float = factor * rx * y1 / ry
    cy1: float = -factor * ry * x1 / rx
    cx: float = cosine * cx1 - sine * cy1 + (start[0] + end[0]) / 2.0
    cy: float = sine * cx1 + cosine * cy1 + (start[1] + end[1]) / 2.0
    first: float = math.atan2((y1 - cy1) / ry, (x1 - cx1) / rx)
    last: float = math.atan2((-y1 - cy1) / ry, (-x1 - cx1) / rx)
    delta: float = last - first
    if sweep and delta < 0.0:
        delta += math.tau
    elif not sweep and delta > 0.0:
        delta -= math.tau
    steps: int = max(2, min(64, math.ceil(abs(delta) * max(rx, ry) / max(detail, 1e-3))))
    points: Polyline = []
    index: int
    for index in range(1, steps):
        theta: float = first + delta * index / steps
        x: float = rx * math.cos(theta)
        y: float = ry * math.sin(theta)
        points.append((cosine * x - sine * y + cx, sine * x + cosine * y + cy))
    points.append(end)
    return points


def flatten(data: str, detail: float = DETAIL) -> list[Polyline]:
    """The polylines of SVG path data; a closed sub-path ends where it began."""
    lines: list[Polyline] = []
    current: Polyline = []
    position: Point = (0.0, 0.0)
    opened: Point = (0.0, 0.0)
    # The second control point of the last curve, mirrored by a smooth curve that follows.
    control: Point | None = None
    command: str = ""
    numbers: list[float] = []
    match: re.Match[str]
    tokens: list[tuple[str, float]] = []
    for match in _TOKEN.finditer(data):
        tokens.append((match.group(1) or "", float(match.group(2)) if match.group(2) else 0.0))
    # A sentinel command flushes the numbers of the last one.
    tokens.append(("M", 0.0))
    letter: str
    value: float
    for letter, value in tokens:
        if not letter:
            numbers.append(value)
        if command and (letter or len(numbers) == _ARITY[command.upper()]):
            kind: str = command.upper()
            relative: bool = command.islower()
            base: Point = position if relative else (0.0, 0.0)
            if kind == "Z":
                if current:
                    current.append(opened)
                    lines.append(current)
                    current = []
                position = opened
                control = None
            elif len(numbers) == _ARITY[kind]:
                if kind == "M":
                    if len(current) > 1:
                        lines.append(current)
                    position = (base[0] + numbers[0], base[1] + numbers[1])
                    opened = position
                    current = [position]
                    control = None
                    # Further pairs after a move are lines.
                    command = "l" if relative else "L"
                elif kind in ("L", "H", "V"):
                    if kind == "L":
                        position = (base[0] + numbers[0], base[1] + numbers[1])
                    elif kind == "H":
                        position = (base[0] + numbers[0], position[1])
                    else:
                        position = (position[0], base[1] + numbers[0])
                    current.append(position)
                    control = None
                elif kind in ("C", "S"):
                    first: Point
                    offset: int = 0
                    if kind == "C":
                        first = (base[0] + numbers[0], base[1] + numbers[1])
                        offset = 2
                    else:
                        first = (
                            (2.0 * position[0] - control[0], 2.0 * position[1] - control[1])
                            if control is not None
                            else position
                        )
                    second: Point = (base[0] + numbers[offset], base[1] + numbers[offset + 1])
                    target: Point = (base[0] + numbers[offset + 2], base[1] + numbers[offset + 3])
                    current.extend(_cubic(position, first, second, target, detail))
                    position = target
                    control = second
                elif kind in ("Q", "T"):
                    middle: Point
                    place: int = 0
                    if kind == "Q":
                        middle = (base[0] + numbers[0], base[1] + numbers[1])
                        place = 2
                    else:
                        middle = position
                    goal: Point = (base[0] + numbers[place], base[1] + numbers[place + 1])
                    # The same curve as a cubic.
                    current.extend(
                        _cubic(
                            position,
                            (
                                position[0] + (middle[0] - position[0]) * 2.0 / 3.0,
                                position[1] + (middle[1] - position[1]) * 2.0 / 3.0,
                            ),
                            (goal[0] + (middle[0] - goal[0]) * 2.0 / 3.0, goal[1] + (middle[1] - goal[1]) * 2.0 / 3.0),
                            goal,
                            detail,
                        )
                    )
                    position = goal
                    control = None
                elif kind == "A":
                    finish: Point = (base[0] + numbers[5], base[1] + numbers[6])
                    current.extend(
                        _arc(
                            position,
                            numbers[0],
                            numbers[1],
                            numbers[2],
                            numbers[3] != 0.0,
                            numbers[4] != 0.0,
                            finish,
                            detail,
                        )
                    )
                    position = finish
                    control = None
            numbers = []
        if letter:
            command = letter
            numbers = []
    if len(current) > 1:
        lines.append(current)
    return lines


def circle(cx: float, cy: float, radius: float, steps: int = 32) -> Polyline:
    """A closed circle."""
    points: Polyline = []
    index: int
    for index in range(steps + 1):
        angle: float = index * math.tau / steps
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def rounded(x: float, y: float, w: float, h: float, radius: float, steps: int = 6) -> Polyline:
    """The outline of a rectangle with round corners, open: the caller closes it."""
    r: float = max(0.0, min(radius, w * 0.5, h * 0.5))
    if r <= 0.0:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    points: Polyline = []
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
        for index in range(steps + 1):
            angle: float = math.radians(start + index * 90.0 / steps)
            points.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    return points


def part(points: Sequence[Point], start: float, end: float) -> Polyline:
    """The piece of a polyline between two shares (0 to 1) of its length."""
    if len(points) < 2 or end <= start:
        return []
    marks: list[float] = [0.0]
    index: int
    for index in range(1, len(points)):
        marks.append(marks[-1] + math.dist(points[index - 1], points[index]))
    total: float = marks[-1]
    if total <= 0.0:
        return []
    low: float = max(0.0, start) * total
    high: float = min(1.0, end) * total
    piece: Polyline = []
    for index in range(1, len(points)):
        before: float = marks[index - 1]
        after: float = marks[index]
        if after < low or before > high or after <= before:
            continue
        a: Point = points[index - 1]
        b: Point = points[index]
        if not piece:
            share: float = max(0.0, (low - before) / (after - before))
            piece.append((a[0] + (b[0] - a[0]) * share, a[1] + (b[1] - a[1]) * share))
        if after <= high:
            piece.append(b)
        else:
            share = (high - before) / (after - before)
            piece.append((a[0] + (b[0] - a[0]) * share, a[1] + (b[1] - a[1]) * share))
            break
    return piece if len(piece) > 1 else []


def sides(points: Sequence[Point], distance: float) -> tuple[Polyline, Polyline]:
    """The two edges of a line `distance` to either side of it: its left edge, then its right.

    Each edge has a point for each point of the line, mitred where the line bends. Points that repeat the one
    before them are left out; a line with fewer than two points left has no edges.
    """
    line: Polyline = []
    point: Point
    for point in points:
        if not line or math.dist(line[-1], point) > 1e-9:
            line.append(point)
    left: Polyline = []
    right: Polyline = []
    if len(line) < 2:
        return left, right
    normals: list[Point] = []
    index: int
    for index in range(1, len(line)):
        length: float = math.dist(line[index - 1], line[index])
        normals.append(
            (-(line[index][1] - line[index - 1][1]) / length, (line[index][0] - line[index - 1][0]) / length)
        )
    for index, point in enumerate(line):
        before: Point = normals[max(0, index - 1)]
        after: Point = normals[min(len(normals) - 1, index)]
        across: float = before[0] + after[0]
        up: float = before[1] + after[1]
        size: float = math.hypot(across, up)
        if size < 1e-9:
            # The line turns straight back: its edge stays square to the way it came.
            across, up, size = before[0], before[1], 1.0
        across /= size
        up /= size
        # A mitre reaches further out the sharper the bend; past three widths it is cut short.
        reach: float = distance / max(1.0 / 3.0, across * before[0] + up * before[1])
        left.append((point[0] + across * reach, point[1] + up * reach))
        right.append((point[0] - across * reach, point[1] - up * reach))
    return left, right


def ease(x1: float, y1: float, x2: float, y2: float, progress: float) -> float:
    """A CSS cubic-bezier timing curve at `progress` (0 to 1)."""
    if progress <= 0.0:
        return 0.0
    if progress >= 1.0:
        return 1.0
    low: float = 0.0
    high: float = 1.0
    middle: float = progress
    _step: int
    for _step in range(24):
        middle = (low + high) / 2.0
        u: float = 1.0 - middle
        x: float = 3.0 * u * u * middle * x1 + 3.0 * u * middle * middle * x2 + middle * middle * middle
        if x < progress:
            low = middle
        else:
            high = middle
    u = 1.0 - middle
    return 3.0 * u * u * middle * y1 + 3.0 * u * middle * middle * y2 + middle * middle * middle


def spring(progress: float) -> float:
    """Crayon's "spring" curve: quick, then settling."""
    return ease(0.3, 0.0, 0.2, 1.0, progress)


@dataclass(frozen=True)
class Mark:
    """The agent's mark at one moment: how large its dot is, which parts of its loop show, and its echo."""

    dot: float
    arcs: tuple[tuple[float, float], ...]
    echo: float


# The mark at rest: the whole loop, with a faint second line beside it.
ECHO: float = 0.3
STILL: Mark = Mark(1.0, ((0.0, 1.0),), ECHO)
# One turn of the working loop, and how long the mark takes to draw itself.
TURN: float = 1.4
SETTLE: float = 0.8


def working(seconds: float) -> Mark:
    """The mark while the agent works: a stroke that runs round the loop, growing and shrinking; the dot breathes."""
    progress: float = (seconds % TURN) / TURN
    length: float
    start: float
    scale: float
    if progress < 0.5:
        share: float = ease(0.45, 0.0, 0.35, 1.0, progress / 0.5)
        length = 0.04 + 0.58 * share
        start = 0.25 * share
        scale = 1.0 - 0.32 * ease(0.42, 0.0, 0.58, 1.0, progress / 0.5)
    else:
        share = ease(0.45, 0.0, 0.35, 1.0, (progress - 0.5) / 0.5)
        length = 0.62 - 0.58 * share
        start = 0.25 + 0.75 * share
        scale = 0.68 + 0.32 * ease(0.42, 0.0, 0.58, 1.0, (progress - 0.5) / 0.5)
    end: float = start + length
    if end <= 1.0:
        return Mark(scale, ((start, end),), 0.0)
    # The stroke runs off the end of the loop and comes back in at its start.
    return Mark(scale, ((start, 1.0), (0.0, end - 1.0)), 0.0)


def settling(seconds: float) -> Mark:
    """The mark drawing itself once, `seconds` after it appeared or the agent stopped."""
    if seconds >= SETTLE:
        return STILL
    if seconds < 0.0:
        return Mark(0.0, (), 0.0)
    dot: float = spring(seconds / 0.3)
    drawn: float = spring((seconds - 0.06) / 0.5)
    echo: float = ECHO * ease(0.0, 0.0, 0.58, 1.0, (seconds - 0.3) / 0.5)
    return Mark(dot, ((0.0, drawn),) if drawn > 0.0 else (), echo)
