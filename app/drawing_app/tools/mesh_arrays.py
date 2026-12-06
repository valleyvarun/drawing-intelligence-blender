"""Stroke meshes as flat arrays, which Blender copies without a Python step per vertex.

numpy and Python, without Blender. tools/geometry.py stays free of numpy: the Fill worker loads it on every start.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from itertools import chain
from typing import Any

from ..core.state import Vec3
from .geometry import Face, PipeCache, Sample, pipe_caps, profile

# numpy ships with Blender's Python; editors without that interpreter see it as a dynamic module.
np: Any = import_module("numpy")


@dataclass
class MeshArrays:
    """One mesh: Blender takes whole arrays only when their element types are exactly its own."""

    # float32, three per vertex
    positions: Any
    # C int, the vertices of each face in turn
    corners: Any
    # C int, each face's first corner
    starts: Any
    # float64, one opacity per vertex
    alphas: Any


def mesh_arrays(points: list[Vec3], faces: list[Face], alphas: list[float]) -> MeshArrays:
    sizes: Any = np.fromiter(map(len, faces), dtype=np.intc, count=len(faces))
    starts: Any = np.zeros(len(faces), dtype=np.intc)
    starts[1:] = np.cumsum(sizes[:-1])
    return MeshArrays(
        np.fromiter(chain.from_iterable(points), dtype=np.float32, count=len(points) * 3),
        np.fromiter(chain.from_iterable(faces), dtype=np.intc, count=int(sizes.sum())),
        starts,
        np.fromiter(alphas, dtype=np.float64, count=len(alphas)),
    )


def pipe_arrays(samples: list[Sample], shape: str, body: PipeCache, first: int, last: int) -> MeshArrays:
    """The pipe from sample `first` to `last`, as pipe_mesh builds it but without a list entry per face.

    The cache must already hold the samples (extend_pipe). The stroke's own ends are capped; a section that
    starts or stops partway along is left open there.
    """
    rings: int = last - first + 1
    if rings <= 0:
        return mesh_arrays([], [], [])
    count: int = len(profile(shape))
    vertices: int = rings * count
    cap_points: list[Vec3]
    cap_faces: list[Face]
    cap_opacity: list[float]
    cap_points, cap_faces, cap_opacity = pipe_caps(samples, shape, body.frames, first, last, vertices)
    # Ring k joins ring k + 1 with one quad per side, in the order extend_pipe lists them.
    side: Any = np.arange(count, dtype=np.intc)
    near: Any = (np.arange(rings - 1, dtype=np.intc) * count)[:, None]
    a: Any = near + side
    b: Any = near + (side + 1) % count
    quads: Any = np.stack((a, b, b + count, a + count), axis=-1).reshape(-1)
    cap_sizes: Any = np.fromiter(map(len, cap_faces), dtype=np.intc, count=len(cap_faces))
    sizes: Any = np.concatenate((np.full((rings - 1) * count, 4, dtype=np.intc), cap_sizes))
    starts: Any = np.zeros(len(sizes), dtype=np.intc)
    starts[1:] = np.cumsum(sizes[:-1])
    return MeshArrays(
        np.fromiter(
            chain.from_iterable(chain(body.points[first * count : (last + 1) * count], cap_points)),
            dtype=np.float32,
            count=(vertices + len(cap_points)) * 3,
        ),
        np.concatenate((quads, np.fromiter(chain.from_iterable(cap_faces), dtype=np.intc, count=int(cap_sizes.sum())))),
        starts,
        np.fromiter(
            chain(body.opacity[first * count : (last + 1) * count], cap_opacity),
            dtype=np.float64,
            count=vertices + len(cap_opacity),
        ),
    )
