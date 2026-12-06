"""Glue gun geometry, without Blender.

A stroke drawn across two pipes is laid on the plane through them. Here: which centre lines a drawn path
passes in the view, the plane through the first two places it passes, the path's points on that plane, and the
flat line shown until then. numpy and Python only.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Generator
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from ..core.state import Vec3

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")

# Pixels between the points a drawn path is checked at.
STEP: float = 3.0
# The most points a path is checked at; a longer path is checked more coarsely.
POINTS: int = 4096
# Path points, or strokes, handled in one slice of the search.
SLICE: int = 64
# Centre-line points compared with a slice at once, so a crowded drawing does not ask for one very large table.
BLOCK: int = 4096
# Pixels between the centre-line points compared with the path: samples that show closer together count as one.
FINE: float = 1.0
# Samples to either side of the nearest compared one among which the exact place is looked for.
WINDOW: int = 64
# The closest a path must pass a thin or distant centre line to count, in pixels.
REACH: float = 4.0
# Path steps a pass may skip before it counts as passing the stroke again.
SKIP: int = 2
# Pixels apart two places must be to span a plane.
APART: float = 6.0
# The steepest a plane may lie to a line of sight: the sine of the angle between them.
FACING: float = 0.15
# A stroke that runs along the line between the two places says nothing about the plane: sine of the angle.
ALONG: float = 0.05


@dataclass(frozen=True)
class View:
    """A viewport's projection: world to clip space, and the region's size in pixels."""

    # float64, 4 x 4
    matrix: Any
    width: float
    height: float

    def project(self, points: Any) -> tuple[Any, Any]:
        """Pixel positions of world points and each one's clip depth; behind the eye the depth is not positive."""
        clip: Any = points @ self.matrix[:, :3].T + self.matrix[:, 3]
        depth: Any = clip[:, 3]
        safe: Any = np.where(np.abs(depth) > 1e-12, depth, 1.0)
        pixels: Any = np.empty((len(points), 2), dtype=np.float64)
        pixels[:, 0] = (clip[:, 0] / safe + 1.0) * 0.5 * self.width
        pixels[:, 1] = (clip[:, 1] / safe + 1.0) * 0.5 * self.height
        return pixels, depth

    def scale(self, depth: Any) -> Any:
        """Pixels a world unit covers at a clip depth."""
        return float(np.linalg.norm(self.matrix[0, :3])) * self.width * 0.5 / np.maximum(depth, 1e-12)

    def same(self, other: View) -> bool:
        """Whether points show at the same pixels in both views; their clip distances may differ."""
        rows: list[int] = [0, 1, 3]
        return (
            self.width == other.width
            and self.height == other.height
            and bool(np.allclose(self.matrix[rows], other.matrix[rows], rtol=1e-5, atol=1e-6))
        )


@dataclass
class Curve:
    """A pipe's centre line in world space."""

    name: str
    # float64, three per sample
    points: Any
    # float64, the pipe's radius at each sample
    radii: Any


@dataclass(frozen=True)
class Contact:
    """A place where the drawn path passes a stroke in the view."""

    # The stroke's index among the curves searched.
    curve: int
    # How far along the path the place shows, in the path's checked points and the share between two.
    along: float
    # The stroke's sample nearest the path.
    index: int
    # The place on the centre line, and where it shows.
    point: Vec3
    pixel: tuple[float, float]
    # Pixels between the path and the centre line there.
    gap: float


@dataclass(frozen=True)
class Glue:
    """The two places a stroke is glued at, and the plane through them; the normal faces the viewer."""

    first: Contact
    second: Contact
    point: Vec3
    normal: Vec3


def dense(pixels: Any) -> Any:
    """The drawn path at even steps of a few pixels, so a fast movement skips no stroke."""
    path: Any = np.asarray(pixels, dtype=np.float64).reshape(-1, 2)
    if len(path) < 2:
        return path
    along: Any = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))))
    total: float = float(along[-1])
    count: int = min(POINTS, max(2, math.ceil(total / STEP) + 1))
    places: Any = np.linspace(0.0, total, count)
    return np.stack((np.interp(places, along, path[:, 0]), np.interp(places, along, path[:, 1])), axis=1)


def _near(spots: Any, reach: Any, low: Any, high: Any) -> Any:
    """Which points lie within their reach of a box of pixels."""
    return (
        (spots[:, 0] >= low[0] - reach)
        & (spots[:, 0] <= high[0] + reach)
        & (spots[:, 1] >= low[1] - reach)
        & (spots[:, 1] <= high[1] + reach)
    )


def _closest(starts: Any, ends: Any, target: Any) -> tuple[Any, Any]:
    """For segments of pixels: the share of the way along each that is nearest a pixel, and the distance there."""
    span: Any = ends - starts
    size: Any = np.einsum("ij,ij->i", span, span)
    share: Any = np.clip(np.einsum("ij,ij->i", target - starts, span) / np.maximum(size, 1e-18), 0.0, 1.0)
    return share, np.linalg.norm(starts + span * share[:, None] - target, axis=1)


def _contact(number: int, curve: Curve, view: View, index: int, path: Any, step: int) -> Contact:
    """One pass, from the stroke's sample and the path's point that are nearest each other.

    The place is looked for on the segments around the sample, and where it shows on the path's two: strokes
    closer together than the path's points then keep the order they are passed in.
    """
    points: Any = curve.points
    place: Any = points[index]
    low: int = max(0, index - WINDOW)
    high: int = min(len(points), index + WINDOW + 1)
    share: Any
    distance: Any
    best: int
    if high - low >= 2:
        spots: Any
        depth: Any
        spots, depth = view.project(points[low:high])
        share, distance = _closest(spots[:-1], spots[1:], path[step])
        # A segment that reaches behind the eye shows nowhere.
        distance = np.where((depth[:-1] > 1e-9) & (depth[1:] > 1e-9), distance, math.inf)
        best = int(np.argmin(distance))
        if math.isfinite(float(distance[best])):
            first: int = low + best
            place = points[first] + (points[first + 1] - points[first]) * float(share[best])
            index = first + (1 if float(share[best]) > 0.5 else 0)
    shown: Any = view.project(place[None, :])[0][0]
    along: float = float(step)
    gap: float = float(np.linalg.norm(shown - path[step]))
    before: int = max(0, step - 1)
    after: int = min(len(path), step + 2)
    if after - before >= 2:
        share, distance = _closest(path[before : after - 1], path[before + 1 : after], shown)
        best = int(np.argmin(distance))
        if float(distance[best]) < gap:
            gap = float(distance[best])
            along = before + best + float(share[best])
    return Contact(
        number,
        along,
        index,
        (float(place[0]), float(place[1]), float(place[2])),
        (float(shown[0]), float(shown[1])),
        gap,
    )


def scan(pixels: Any, curves: list[Curve], view: View, radius: float) -> Generator[None, None, list[Contact]]:
    """Where a drawn path passes centre lines in the view, in the order it passes them.

    The path passes a stroke where the brush's footprint, of world `radius`, overlaps the pipe; each pass is one
    contact, at the place the path comes closest to the centre line. A generator: it yields between slices of
    the search, so a caller can spread it over several frames, and returns the contacts.
    """
    path: Any = dense(pixels)
    if len(path) == 0:
        return []
    low: Any = path.min(axis=0)
    high: Any = path.max(axis=0)
    shown: list[Any] = []
    reaches: list[Any] = []
    owners: list[Any] = []
    samples: list[Any] = []
    number: int
    curve: Curve
    for number, curve in enumerate(curves):
        if number and number % SLICE == 0:
            yield
        if len(curve.points) == 0:
            continue
        spots: Any
        depth: Any
        spots, depth = view.project(curve.points)
        reach: Any = np.maximum(REACH, view.scale(depth) * (curve.radii + radius))
        kept: Any = np.flatnonzero((depth > 1e-9) & _near(spots, reach, low, high))
        if len(kept) > 2:
            # A pipe keeps many samples to a pixel when it shows small: one in each pixel of its length is compared.
            strides: Any = np.linalg.norm(np.diff(spots[kept], axis=0), axis=1)
            cell: Any = np.floor(np.concatenate(([0.0], np.cumsum(strides))) / FINE)
            thin: Any = kept[np.concatenate(([True], cell[1:] != cell[:-1]))]
            if len(thin) < len(kept):
                # A sample left out shows within that distance of one that is compared.
                reach = reach + FINE
                kept = thin
        if len(kept):
            shown.append(spots[kept])
            reaches.append(reach[kept])
            owners.append(np.full(len(kept), number, dtype=np.intp))
            samples.append(kept)
    if not shown:
        return []
    spots = np.concatenate(shown)
    reach = np.concatenate(reaches)
    owner: Any = np.concatenate(owners)
    sample: Any = np.concatenate(samples)
    # Every path step within reach of a centre-line point: the step, the point, and the pixels between them.
    steps: list[Any] = []
    places: list[Any] = []
    gaps: list[Any] = []
    start: int
    for start in range(0, len(path), SLICE):
        yield
        part: Any = path[start : start + SLICE]
        near: Any = np.flatnonzero(_near(spots, reach, part.min(axis=0), part.max(axis=0)))
        first: int
        for first in range(0, len(near), BLOCK):
            if first:
                yield
            block: Any = near[first : first + BLOCK]
            distance: Any = np.hypot(part[:, None, 0] - spots[block, 0], part[:, None, 1] - spots[block, 1])
            rows: Any
            columns: Any
            rows, columns = np.nonzero(distance <= reach[block])
            if len(rows):
                steps.append(start + rows)
                places.append(block[columns])
                gaps.append(distance[rows, columns])
    if not steps:
        return []
    yield
    step: Any = np.concatenate(steps)
    place: Any = np.concatenate(places)
    gap: Any = np.concatenate(gaps)
    who: Any = owner[place]
    # Stroke by stroke, each step of the path in turn, the nearest centre-line point first.
    order: Any = np.lexsort((gap, step, who))
    stroke: Any = who[order]
    at: Any = step[order]
    nearest: Any = order[np.concatenate(([True], (stroke[1:] != stroke[:-1]) | (at[1:] != at[:-1])))]
    # A run of steps is one pass; the path may leave the stroke and pass it again.
    ends: Any = np.flatnonzero((np.diff(who[nearest]) != 0) | (np.diff(step[nearest]) > SKIP + 1)) + 1
    contacts: list[Contact] = []
    count: int
    run: Any
    for count, run in enumerate(np.split(nearest, ends)):
        if count and count % SLICE == 0:
            yield
        best: int = int(run[int(np.argmin(gap[run]))])
        number = int(who[best])
        contacts.append(_contact(number, curves[number], view, int(sample[place[best]]), path, int(step[best])))
    contacts.sort(key=_order)
    return contacts


def _order(contact: Contact) -> tuple[float, float]:
    return contact.along, contact.gap


def find(pixels: Any, curves: list[Curve], view: View, radius: float) -> list[Contact]:
    """`scan`, all at once."""
    search: Generator[None, None, list[Contact]] = scan(pixels, curves, view, radius)
    done: StopIteration
    while True:
        try:
            next(search)
        except StopIteration as done:
            return done.value


def direction(curve: Curve, index: int, reach: float) -> Any | None:
    """Which way a centre line runs at a sample: the line that best fits it within `reach` to either side."""
    points: Any = curve.points
    if len(points) < 2:
        return None
    along: Any = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
    first: int = int(np.searchsorted(along, along[index] - reach, side="left"))
    last: int = int(np.searchsorted(along, along[index] + reach, side="right"))
    first = max(0, min(first, index - 1))
    last = min(len(points), max(last, index + 2))
    window: Any = points[first:last]
    sizes: Any
    axes: Any
    _turn: Any
    _turn, sizes, axes = np.linalg.svd(window - window.mean(axis=0), full_matrices=False)
    return axes[0] if float(sizes[0]) > 1e-12 else None


def plane(
    first: Contact, second: Contact, curves: list[Curve], origins: Any, directions: Any
) -> tuple[Any, Any] | None:
    """The plane a glued stroke lies on: a point of it and its normal, which faces the viewer.

    Three points span it: the place on the first stroke, the place on the second, and the first stroke a little
    way on. Where the first stroke runs toward the second, or that plane is seen too nearly edge on to draw on,
    the second stroke's direction is used instead, and failing that the plane through both places that faces
    the view most. None when no plane through the two places can be drawn on from here.
    """
    start: Any = np.array(first.point, dtype=np.float64)
    chord: Any = np.array(second.point, dtype=np.float64) - start
    span: float = float(np.linalg.norm(chord))
    if span < 1e-12:
        return None
    chord = chord / span
    sight: Any = directions.mean(axis=0)
    sight = sight / max(1e-12, float(np.linalg.norm(sight)))
    choices: list[Any] = []
    contact: Contact
    for contact in (first, second):
        curve: Curve = curves[contact.curve]
        way: Any | None = direction(curve, contact.index, max(2.0 * float(curve.radii[contact.index]), 0.05 * span))
        if way is not None:
            choices.append(np.cross(way, chord))
    choices.append(sight - chord * float(sight @ chord))
    normal: Any
    for normal in choices:
        size: float = float(np.linalg.norm(normal))
        if size < ALONG:
            continue
        normal = normal / size
        facing: Any = directions @ normal
        if float(facing.mean()) > 0.0:
            normal, facing = -normal, -facing
        if float(facing.max()) > -FACING:
            continue
        # Every line of sight must meet the plane in front of the eye.
        if float((((start - origins) @ normal) / facing).min()) <= 0.0:
            continue
        return start, normal
    return None


def glue(
    contacts: list[Contact],
    curves: list[Curve],
    origins: Any,
    directions: Any,
    visible: Callable[[Contact], bool],
) -> Glue | None:
    """The first two different strokes the path passes where they can be seen, and the plane through them."""
    first: Contact | None = None
    contact: Contact
    for contact in contacts:
        if first is None:
            if visible(contact):
                first = contact
            continue
        if contact.curve == first.curve:
            continue
        if math.hypot(contact.pixel[0] - first.pixel[0], contact.pixel[1] - first.pixel[1]) < APART:
            continue
        if not visible(contact):
            continue
        found: tuple[Any, Any] | None = plane(first, contact, curves, origins, directions)
        if found is not None:
            point: Any = found[0]
            normal: Any = found[1]
            return Glue(
                first,
                contact,
                (float(point[0]), float(point[1]), float(point[2])),
                (float(normal[0]), float(normal[1]), float(normal[2])),
            )
    return None


def lay(origins: Any, directions: Any, point: Any, normal: Any) -> Any:
    """Where each line of sight meets the plane."""
    distance: Any = ((point - origins) @ normal) / (directions @ normal)
    return origins + directions * distance[:, None]


def ribbon(pixels: Any, halves: Any, sides: int = 16) -> tuple[Any, Any]:
    """A flat line of changing width as triangles: a disc on each point and a quad along each segment.

    `halves` is half the width at each point. Returns float32 x, y pairs and int32 triangle corners.
    """
    points: Any = np.asarray(pixels, dtype=np.float64).reshape(-1, 2)
    widths: Any = np.asarray(halves, dtype=np.float64).reshape(-1)
    count: int = len(points)
    if count == 0:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 3), dtype=np.int32)
    angles: Any = np.arange(sides, dtype=np.float64) * (math.tau / sides)
    ring: Any = np.stack((np.cos(angles), np.sin(angles)), axis=1)
    rims: Any = (points[:, None, :] + ring[None, :, :] * widths[:, None, None]).reshape(-1, 2)
    centre: Any = np.repeat(np.arange(count, dtype=np.int32), sides)
    side: Any = np.tile(np.arange(sides, dtype=np.int32), count)
    discs: Any = np.stack((centre, count + centre * sides + side, count + centre * sides + (side + 1) % sides), axis=1)
    if count == 1:
        return np.concatenate((points, rims)).astype(np.float32), discs
    along: Any = points[1:] - points[:-1]
    size: Any = np.linalg.norm(along, axis=1)
    across: Any = np.stack((-along[:, 1], along[:, 0]), axis=1) / np.maximum(size, 1e-12)[:, None]
    left: Any = across * widths[:-1, None]
    right: Any = across * widths[1:, None]
    quads: Any = np.stack((points[:-1] + left, points[:-1] - left, points[1:] - right, points[1:] + right), axis=1)
    base: Any = (count + count * sides + np.arange(count - 1, dtype=np.int32) * 4)[:, None]
    faces: Any = np.concatenate(
        (base + np.array([0, 1, 2], dtype=np.int32), base + np.array([0, 2, 3], dtype=np.int32))
    )
    return (
        np.concatenate((points, rims, quads.reshape(-1, 2))).astype(np.float32),
        np.concatenate((discs, faces)).astype(np.int32),
    )
