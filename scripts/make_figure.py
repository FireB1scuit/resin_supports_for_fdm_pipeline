"""Generate the bundled artist's figure: something to try Cut and Pose on.

    python scripts/make_figure.py src/rsupport/web/static/samples/figure.stl

A plain jointed dummy with its arms held out. Every limb is clear of every other
one, so any joint can be picked, and the outstretched arms are what supports are
for. It is one smooth closed surface: a distance field of capsules melted into
each other, meshed here because nothing installed can do it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import trimesh

#: ``(from, to, radius at from, radius at to)``, in millimetres. The right half
#: is mirrored. Nothing is thinner than 3.6 mm.
MIDDLE = [
    ((0, 0, 33), (0, 0, 40), 5.4, 5.0),     # hips to waist
    ((0, 0, 41), (0, 0, 50), 5.0, 6.6),     # ribs
    ((0, 0, 52), (0, 0, 57), 2.5, 2.3),     # neck
    ((0, 0.4, 62), (0, 0.2, 64.5), 4.4, 4.9),  # head
]
RIGHT = [
    ((4.5, 0, 51), (8.5, 0, 51.5), 3.8, 3.0),        # shoulder
    ((8.5, 0, 51.5), (17.5, 0, 50.5), 2.8, 2.2),     # upper arm
    ((17.5, 0, 50.5), (18.2, 0, 50.5), 2.6, 2.6),    # elbow
    ((18.2, 0, 50.5), (27, -1.5, 50.5), 2.3, 1.8),   # forearm
    ((28.5, -1.8, 50.5), (31.5, -2.4, 50.5), 2.4, 2.0),  # hand
    ((3.6, 0, 32), (6.0, 0, 19.5), 4.2, 2.9),        # thigh
    ((6.0, 0, 19), (6.0, 0, 18.4), 3.3, 3.3),        # knee
    ((6.0, 0, 18), (7.2, 0.6, 5), 3.0, 2.3),         # shin
    ((7.2, 1.0, 2.6), (8.4, -5.0, 2.2), 2.8, 2.3),   # foot
]


def capsule(p: np.ndarray, a, b, ra: float, rb: float) -> np.ndarray:
    """Distance from each of `p` to a rod that tapers from `ra` to `rb`."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    t = np.clip(((p - a) @ (b - a)) / ((b - a) @ (b - a)), 0.0, 1.0)
    return np.linalg.norm(p - a - t[:, None] * (b - a), axis=1) - (ra + (rb - ra) * t)


def field(p: np.ndarray, melt: float = 0.8) -> np.ndarray:
    """The figure as one distance field, its parts melted together by `melt` mm."""
    mirrored = [((-a[0], *a[1:]), (-b[0], *b[1:]), ra, rb) for a, b, ra, rb in RIGHT]
    total = np.zeros(len(p))
    for part in (*MIDDLE, *RIGHT, *mirrored):
        total += np.exp(np.clip(-capsule(p, *part) / melt, -60, 60))
    figure = -melt * np.log(total)
    # Flat soles, so it stands up by itself.
    return np.maximum(figure, 0.6 - p[:, 2])


def surface(lo, hi, step: float) -> trimesh.Trimesh:
    """The zero surface of `field`, one vertex to each cell it passes through."""
    axes = [np.arange(a, b + step, step) for a, b in zip(lo, hi)]
    grid = np.stack(np.meshgrid(*axes, indexing="ij"), -1)
    shape = grid.shape[:3]
    value = field(grid.reshape(-1, 3)).reshape(shape)
    inside = value < 0

    # Where the surface crosses each cell's edges; the cell's vertex is the mean.
    total = np.zeros((*(n - 1 for n in shape), 3))
    count = np.zeros(total.shape[:3])
    crossings = []
    for axis in range(3):
        cut = [slice(None)] * 3
        cut[axis] = slice(None, -1)
        nxt = [slice(None)] * 3
        nxt[axis] = slice(1, None)
        a, b = value[tuple(cut)], value[tuple(nxt)]
        at = np.argwhere(inside[tuple(cut)] != inside[tuple(nxt)])
        i = tuple(at.T)
        point = grid[tuple(cut)][i].copy()
        point[:, axis] += step * a[i] / (a[i] - b[i])
        u, w = (axis + 1) % 3, (axis + 2) % 3
        corners = []
        for du, dw in ((0, 0), (-1, 0), (-1, -1), (0, -1)):
            cell = at.copy()
            cell[:, u] += du
            cell[:, w] += dw
            np.add.at(total, tuple(cell.T), point)
            np.add.at(count, tuple(cell.T), 1)
            corners.append(np.ravel_multi_index(cell.T, count.shape))
        crossings.append((np.column_stack(corners), inside[tuple(cut)][i]))

    used = np.flatnonzero(count.ravel())
    number = np.full(count.size, -1)
    number[used] = np.arange(len(used))
    vertices = total.reshape(-1, 3)[used] / count.ravel()[used][:, None]
    quads = np.vstack([np.where(out[:, None], q, q[:, ::-1]) for q, out in crossings])
    q = number[quads]
    faces = np.vstack([q[:, [0, 1, 2]], q[:, [0, 2, 3]]])
    return trimesh.Trimesh(vertices, faces, process=False)


def build(step: float = 0.55) -> trimesh.Trimesh:
    return surface((-36, -10, -1), (36, 8, 72), step)


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "figure.stl")
    mesh = build()
    if not (mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0):
        raise SystemExit("the figure did not come out closed")
    mesh.export(out)
    print(f"wrote {out}: {len(mesh.faces):,} faces, {mesh.extents.round(1).tolist()} mm")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
