"""Surgery on a triangle mesh: refine it, split it along a surface, close the wound.

:mod:`rsupport.cutting` and :mod:`rsupport.posing` both work on the model rather
than under it, and this is what they share. Three things here, and each exists
because the obvious library call is not available where this has to run:

* **Refinement that keeps a mesh closed.** ``trimesh.remesh.subdivide_to_size``
  splits faces one at a time and leaves a T-junction wherever a split face meets
  one that was not, so a watertight model goes in and an open one comes out.
  :func:`split_edges` splits *edges*, and every face touching a split edge
  agrees about it.
* **A split along any surface, not just a plane.** :func:`split_level_set` cuts
  where a function of position crosses zero, which is a plane for one function
  and a wavy sheet for another. There is no boolean library in this project (see
  CLAUDE.md: no ``manifold3d``) and none is needed for this.
* **Triangulation of the cut face.** ``mapbox-earcut`` does not exist for
  Pyodide, and shapely's overlay operations take the browser's interpreter down
  with them (see :mod:`rsupport.avoidance_raster`), so the caps are clipped by
  hand in :func:`triangulate`. It never adds a point to a boundary, which is
  what lets a cap be welded to the mesh it closes.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

__all__ = [
    "unique_edges",
    "split_edges",
    "refine",
    "split_level_set",
    "trace_loops",
    "triangulate",
    "refine_cap",
    "shells_of",
    "frame",
    "signed_area",
    "points_in_ring",
    "smoothstep",
]

_EPS = 1e-12


def smoothstep(t) -> np.ndarray:
    """0 below 0, 1 above 1, and no corner at either end."""
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def frame(normal) -> np.ndarray:
    """Rows ``u, v, n`` of a right-handed frame standing on ``normal``."""
    n = np.asarray(normal, dtype=np.float64)
    length = float(np.linalg.norm(n))
    if length < 1e-12:
        raise ValueError("a cut needs a direction")
    n = n / length
    # Whichever world axis lies flattest against the plane, so the frame does
    # not spin as the normal passes close to one of them.
    helper = np.eye(3)[int(np.argmin(np.abs(n)))]
    u = np.cross(helper, n)
    u /= np.linalg.norm(u)
    return np.vstack([u, np.cross(n, u), n])


# --------------------------------------------------------------------------- #
# edges
# --------------------------------------------------------------------------- #


def unique_edges(faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(edges, face_edge)``: every edge once, and which three each face has.

    ``face_edge[f, k]`` is the edge from corner ``k`` to corner ``k + 1``.
    """
    faces = np.asarray(faces, dtype=np.int64)
    if not len(faces):
        return np.zeros((0, 2), dtype=np.int64), np.zeros((0, 3), dtype=np.int64)
    ends = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    lo, hi = ends.min(axis=1), ends.max(axis=1)
    n = int(faces.max()) + 1
    key, inverse = np.unique(lo * n + hi, return_inverse=True)
    return np.column_stack([key // n, key % n]), inverse.reshape(-1, 3)


def split_edges(
    faces: np.ndarray, face_edge: np.ndarray, new_vertex: np.ndarray, vertices: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Re-triangulate every face that has a point put on one of its edges.

    Args:
        new_vertex: per edge, the index of the vertex now sitting on it, or -1.
        vertices: positions, new ones included. Only used to pick the shorter
            diagonal of the quad a twice-split face leaves.

    Returns ``(faces, parent)`` where ``parent`` names the face each came from.
    """
    mids = new_vertex[face_edge]
    marked = mids >= 0
    count = marked.sum(axis=1)

    keep = np.flatnonzero(count == 0)
    out, parent = [faces[keep]], [keep]

    def rolled(sel: np.ndarray, first: np.ndarray):
        """Corners and midpoints of ``sel``, turned so edge ``first`` leads."""
        turn = (first[:, None] + np.arange(3)) % 3
        return np.take_along_axis(faces[sel], turn, 1), np.take_along_axis(mids[sel], turn, 1)

    one = np.flatnonzero(count == 1)
    if len(one):
        c, m = rolled(one, np.argmax(marked[one], axis=1))
        out += [np.column_stack([c[:, 0], m[:, 0], c[:, 2]]),
                np.column_stack([m[:, 0], c[:, 1], c[:, 2]])]
        parent += [one, one]

    two = np.flatnonzero(count == 2)
    if len(two):
        # Lead with the edge after the untouched one, so the corner between the
        # two split edges is corner 1 and the untouched edge runs 2 -> 0.
        c, m = rolled(two, (np.argmin(marked[two], axis=1) + 1) % 3)
        out.append(np.column_stack([m[:, 0], c[:, 1], m[:, 1]]))
        parent.append(two)
        across = np.linalg.norm(vertices[c[:, 0]] - vertices[m[:, 1]], axis=1)
        other = np.linalg.norm(vertices[m[:, 0]] - vertices[c[:, 2]], axis=1)
        a = across <= other
        first = np.where(a[:, None], np.column_stack([c[:, 0], m[:, 0], m[:, 1]]),
                         np.column_stack([c[:, 0], m[:, 0], c[:, 2]]))
        second = np.where(a[:, None], np.column_stack([c[:, 0], m[:, 1], c[:, 2]]),
                          np.column_stack([m[:, 0], m[:, 1], c[:, 2]]))
        out += [first, second]
        parent += [two, two]

    three = np.flatnonzero(count == 3)
    if len(three):
        c, m = faces[three], mids[three]
        out += [np.column_stack([c[:, 0], m[:, 0], m[:, 2]]),
                np.column_stack([m[:, 0], c[:, 1], m[:, 1]]),
                np.column_stack([m[:, 2], m[:, 1], c[:, 2]]),
                m]
        parent += [three] * 4

    return np.vstack(out).astype(np.int64), np.concatenate(parent)


def refine(vertices, faces, near, max_edge: float, rounds: int = 9, max_faces: int = 1_500_000):
    """Halve edges longer than ``max_edge`` wherever ``near`` says it matters.

    ``near(a, b)`` takes the two ends of each edge and answers, per edge,
    whether the surface there is about to be bent or cut. The shape does not
    change: every new vertex is on an edge that was already there.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    for _ in range(rounds):
        edges, face_edge = unique_edges(faces)
        a, b = vertices[edges[:, 0]], vertices[edges[:, 1]]
        long = np.linalg.norm(b - a, axis=1) > max_edge
        if long.any():
            long[long] = near(a[long], b[long])
        n = int(long.sum())
        if not n or len(faces) + 2 * n > max_faces:
            break
        new = np.full(len(edges), -1, dtype=np.int64)
        new[long] = len(vertices) + np.arange(n)
        vertices = np.vstack([vertices, (a[long] + b[long]) * 0.5])
        faces, _ = split_edges(faces, face_edge, new, vertices)
    return vertices, faces


# --------------------------------------------------------------------------- #
# splitting along a surface
# --------------------------------------------------------------------------- #


def _roots(value, a: np.ndarray, b: np.ndarray, rounds: int = 44) -> np.ndarray:
    """Where ``value`` crosses zero between ``a`` (below) and ``b`` (above)."""
    lo = np.zeros(len(a))
    hi = np.ones(len(a))
    span = b - a
    for _ in range(rounds):
        mid = (lo + hi) * 0.5
        above = value(a + span * mid[:, None]) >= 0.0
        hi = np.where(above, mid, hi)
        lo = np.where(above, lo, mid)
    return a + span * ((lo + hi) * 0.5)[:, None]


def split_level_set(vertices, faces, value):
    """Cut every face that straddles ``value(points) == 0``.

    The mesh stays in one piece; it just gains edges along the cut.

    Returns ``(vertices, faces, above, on_cut)``: which side each face is on, and
    which vertices lie on the cut. A vertex already within rounding of the
    surface would leave slivers no slicer enjoys, so ``value`` should be nudged
    off the mesh's own vertices first — see :func:`rsupport.sections.off_vertices`.
    """
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    side = value(vertices) >= 0.0

    edges, face_edge = unique_edges(faces)
    crossing = side[edges[:, 0]] != side[edges[:, 1]]
    n = int(crossing.sum())
    n_old = len(vertices)
    if n:
        cut = edges[crossing]
        flip = side[cut[:, 0]]
        below = np.where(flip, cut[:, 1], cut[:, 0])
        above_v = np.where(flip, cut[:, 0], cut[:, 1])
        points = _roots(value, vertices[below], vertices[above_v])
        new = np.full(len(edges), -1, dtype=np.int64)
        new[crossing] = n_old + np.arange(n)
        vertices = np.vstack([vertices, points])
        faces, _ = split_edges(faces, face_edge, new, vertices)

    # Every face now keeps to one side, so any corner that is not on the cut
    # speaks for the whole of it.
    on_cut = np.zeros(len(vertices), dtype=bool)
    on_cut[n_old:] = True
    votes = np.where(on_cut, 0, np.where(np.append(side, np.zeros(n, dtype=bool)), 1, -1))
    return vertices, faces, votes[faces].sum(axis=1) > 0, on_cut


def trace_loops(faces: np.ndarray, on_cut: np.ndarray) -> tuple[list[np.ndarray], int]:
    """The closed boundary runs of ``faces`` along the cut.

    Pass the faces from one side only. Each loop runs the way those faces run
    it. Returns ``(loops, n_open)``; a run that does not close is a hole the
    model already had, and is closed across the gap so there is still a face to
    put on it.
    """
    ends = faces[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    ends = ends[on_cut[ends].all(axis=1)]
    follow: dict[int, list[int]] = {}
    indegree: dict[int, int] = {}
    for a, b in ends.tolist():
        follow.setdefault(a, []).append(b)
        indegree[b] = indegree.get(b, 0) + 1

    loops, n_open = [], 0
    # Loose ends first, so an open run is walked from where it starts.
    starts = [a for a in follow if indegree.get(a, 0) < len(follow[a])] + list(follow)
    for start in starts:
        while follow.get(start):
            run, at = [start], follow[start].pop()
            while at != start:
                run.append(at)
                ahead = follow.get(at)
                if not ahead:
                    n_open += 1
                    break
                at = ahead.pop()
            if len(run) >= 3:
                loops.append(np.asarray(run, dtype=np.int64))
    return loops, n_open


def shells_of(faces: np.ndarray, n_vertices: int) -> np.ndarray:
    """Which connected body each face belongs to, numbered from 0."""
    faces = np.asarray(faces, dtype=np.int64)
    if not len(faces):
        return np.zeros(0, dtype=np.int64)
    a = np.concatenate([faces[:, 0], faces[:, 1]])
    b = np.concatenate([faces[:, 1], faces[:, 2]])
    links = coo_matrix((np.ones(len(a), dtype=bool), (a, b)), shape=(n_vertices, n_vertices))
    _, label = connected_components(links, directed=False)
    _, body = np.unique(label[faces[:, 0]], return_inverse=True)
    return body.reshape(-1)


# --------------------------------------------------------------------------- #
# polygons
# --------------------------------------------------------------------------- #


def signed_area(ring: np.ndarray) -> float:
    x, y = ring[:, 0], ring[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def points_in_ring(points: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """Even-odd test of each point against one closed ring."""
    points = np.atleast_2d(np.asarray(points, dtype=np.float64))
    a, b = ring, np.roll(ring, -1, axis=0)
    out = np.zeros(len(points), dtype=bool)
    # In slices: a few thousand points against a few thousand edges is a matrix.
    for at in range(0, len(points), 512):
        p = points[at:at + 512]
        spans = (a[None, :, 1] > p[:, None, 1]) != (b[None, :, 1] > p[:, None, 1])
        dy = b[:, 1] - a[:, 1]
        dy = np.where(np.abs(dy) < _EPS, _EPS, dy)
        x = a[:, 0] + (p[:, None, 1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / dy
        out[at:at + 512] = ((spans & (p[:, None, 0] < x)).sum(axis=1) % 2) == 1
    return out


def _bridge(outer: list[int], hole: list[int], xy: np.ndarray) -> list[int]:
    """Join a hole to the ring round it with a slit, making one ring of the two."""
    # The hole's rightmost point can always see the outer ring to its right.
    k = max(range(len(hole)), key=lambda i: (xy[hole[i], 0], xy[hole[i], 1]))
    hx, hy = xy[hole[k]]
    ring = xy[outer]
    a, b = ring, np.roll(ring, -1, axis=0)
    dy = b[:, 1] - a[:, 1]
    # Looking right from inside, the wall ahead always runs upward. Asking for
    # that is what tells the near lip of an earlier slit from its far one, which
    # lie on top of each other and are otherwise the same edge.
    spans = (a[:, 1] <= hy) & (b[:, 1] >= hy) & (dy > 0)
    x = np.where(spans, a[:, 0] + (hy - a[:, 1]) * (b[:, 0] - a[:, 0]) / np.where(dy == 0, 1, dy), np.inf)
    x = np.where(x >= hx - 1e-12, x, np.inf)
    if np.isfinite(x).any():
        e = int(np.argmin(x))
        px = x[e]
        i = e if a[e, 0] > b[e, 0] else (e + 1) % len(outer)
        # Anything reflex inside the triangle (hole point, crossing, i) would
        # block the slit; the one at the flattest angle is then what sees it.
        tri = np.array([[hx, hy], [px, hy], ring[i]])
        if signed_area(tri) < 0:
            tri = tri[::-1]
        inside = _in_triangle(ring, tri)
        inside[i] = False
        # A slit's two ends are two entries at one place; either will do.
        inside &= np.linalg.norm(ring - ring[i], axis=1) > 1e-12
        idx = np.flatnonzero(inside)
        if len(idx):
            d = ring[idx] - (hx, hy)
            angle = np.abs(np.arctan2(d[:, 1], d[:, 0]))
            i = int(idx[np.lexsort((np.linalg.norm(d, axis=1), angle))[0]])
    else:
        i = int(np.argmin(np.linalg.norm(ring - (hx, hy), axis=1)))

    # Where slits already meet, one position has several entries. Take the one
    # whose corner actually opens toward the hole.
    twins = np.flatnonzero(np.linalg.norm(ring - ring[i], axis=1) < 1e-12)
    if len(twins) > 1:
        i = int(next((t for t in twins if _opens_toward(ring, int(t), (hx, hy))), i))
    return outer[: i + 1] + hole[k:] + hole[: k + 1] + outer[i:]


def _opens_toward(ring: np.ndarray, i: int, target) -> bool:
    """Is ``target`` within the interior corner at ``ring[i]``?"""
    p, a, b = ring[i], ring[i - 1], ring[(i + 1) % len(ring)]
    t = np.asarray(target) - p
    e0, e1 = p - a, b - p
    left0 = e0[0] * t[1] - e0[1] * t[0] > 0
    left1 = e1[0] * t[1] - e1[1] * t[0] > 0
    convex = e0[0] * e1[1] - e0[1] * e1[0] >= 0
    return (left0 and left1) if convex else (left0 or left1)


def _in_triangle(p: np.ndarray, tri: np.ndarray, eps: float = 0.0) -> np.ndarray:
    a, b, c = tri
    def left(o, q):
        return (q[0] - o[0]) * (p[:, 1] - o[1]) - (q[1] - o[1]) * (p[:, 0] - o[0])
    return (left(a, b) >= -eps) & (left(b, c) >= -eps) & (left(c, a) >= -eps)


def triangulate(rings: list[np.ndarray], xy: np.ndarray) -> np.ndarray:
    """Fill one outer ring, less its holes, with triangles wound anticlockwise.

    Args:
        rings: vertex indices into ``xy``; the first is the outline, the rest
            are holes in it. Which way round they run does not matter.

    Every edge of every ring comes back as an edge of exactly one triangle, and
    no vertex is added. That is the property the caps are built on: a cap that
    split a boundary edge would no longer meet the mesh it closes.
    """
    # Turned off the grid. Rows of holes line up exactly, and a slit run between
    # two of them would then pass through the corners of the ones in between.
    c, t = math.cos(0.3711), math.sin(0.3711)
    xy = np.asarray(xy, dtype=np.float64) @ np.array([[c, t], [-t, c]])
    outer = np.asarray(rings[0])
    if signed_area(xy[outer]) < 0:
        outer = outer[::-1]
    ring = outer.tolist()
    holes = []
    for h in rings[1:]:
        h = np.asarray(h)
        holes.append((h if signed_area(xy[h]) < 0 else h[::-1]).tolist())
    # Rightmost hole first, so each slit runs through ground no later one needs.
    for h in sorted(holes, key=lambda r: -xy[r, 0].max()):
        ring = _bridge(ring, h, xy)
    return _clip_ears(np.asarray(ring, dtype=np.int64), xy)


def _clip_ears(ring: np.ndarray, xy: np.ndarray) -> np.ndarray:
    n = len(ring)
    if n < 3:
        return np.zeros((0, 3), dtype=np.int64)
    pts = xy[ring]
    prev = np.roll(np.arange(n), 1)
    nxt = np.roll(np.arange(n), -1)
    alive = np.ones(n, dtype=bool)

    def turn(i: int) -> float:
        a, b, c = pts[prev[i]], pts[i], pts[nxt[i]]
        return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])

    turns = np.array([turn(i) for i in range(n)])
    tris = []
    left = n
    at, since = 0, 0
    while left > 3:
        i = at
        ok = turns[i] > 0.0
        if ok:
            a, c = prev[i], nxt[i]
            # Only a reflex corner can poke into an ear.
            rivals = np.flatnonzero(alive & (turns <= 0.0))
            rivals = rivals[(rivals != a) & (rivals != c) & (rivals != i)]
            if len(rivals):
                p = pts[rivals]
                tri = np.array([pts[a], pts[i], pts[c]])
                hit = _in_triangle(p, tri)
                if hit.any():
                    # The far end of a slit sits exactly on a corner and is no
                    # obstacle to it.
                    q = p[hit]
                    gap = np.min(np.linalg.norm(q[:, None] - tri[None], axis=2), axis=1)
                    ok = not (gap > 1e-12).any()
        if not ok and since <= left:
            at, since = int(nxt[i]), since + 1
            continue
        if not ok:
            # Every corner has been refused, which takes a ring that touches
            # itself. Clip the least wrong one and carry on: a sliver folded
            # over inside a cap prints; a hole in it does not.
            live = np.flatnonzero(alive)
            i = int(live[np.argmin(np.abs(turns[live]))])
        a, c = int(prev[i]), int(nxt[i])
        tris.append((ring[a], ring[i], ring[c]))
        alive[i] = False
        nxt[a], prev[c] = c, a
        turns[a], turns[c] = turn(a), turn(c)
        left -= 1
        # Skip one on: clipping round the ring instead of eating into one spot
        # is what keeps the triangles from all fanning out of a single corner.
        at, since = int(nxt[c]) if left > 4 else c, 0
    i = int(np.flatnonzero(alive)[0])
    tris.append((ring[prev[i]], ring[i], ring[nxt[i]]))
    return np.asarray(tris, dtype=np.int64)


def _flip_to_delaunay(xy: np.ndarray, tris: np.ndarray, limit: int = 8) -> np.ndarray:
    """Swap diagonals until no interior edge has a better one across it.

    Boundary edges have one triangle and are left alone, which is the point.
    Works a whole batch of independent swaps at a time.
    """
    tris = np.array(tris, dtype=np.int64)
    for _ in range(limit * 8):
        edges, face_edge = unique_edges(tris)
        flat = face_edge.reshape(-1)
        order = np.argsort(flat, kind="stable")
        count = np.bincount(flat, minlength=len(edges))
        start = np.cumsum(count) - count
        inner = np.flatnonzero(count == 2)
        if not len(inner):
            break
        s0, s1 = order[start[inner]], order[start[inner] + 1]
        f0, k0, f1, k1 = s0 // 3, s0 % 3, s1 // 3, s1 % 3
        a, b = tris[f0, k0], tris[f0, (k0 + 1) % 3]
        c, d = tris[f0, (k0 + 2) % 3], tris[f1, (k1 + 2) % 3]
        pa, pb, pc, pd = xy[a], xy[b], xy[c], xy[d]

        def cross(o, p, q):
            return (p[:, 0] - o[:, 0]) * (q[:, 1] - o[:, 1]) - (p[:, 1] - o[:, 1]) * (q[:, 0] - o[:, 0])

        # Only a convex quad has a second diagonal.
        convex = (cross(pc, pd, pb) > 1e-14) & (cross(pd, pc, pa) > 1e-14) & (tris[f1, k1] == b)
        u, v = pa - pc, pb - pc
        s, t = pb - pd, pa - pd
        cos1 = (u * v).sum(1) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), _EPS)
        cos2 = (s * t).sum(1) / np.maximum(np.linalg.norm(s, axis=1) * np.linalg.norm(t, axis=1), _EPS)
        worse = np.arccos(np.clip(cos1, -1, 1)) + np.arccos(np.clip(cos2, -1, 1)) > math.pi + 1e-7
        want = np.flatnonzero(convex & worse)
        if not len(want):
            break
        # One swap per triangle per round: keep a pair only if it is the first
        # to ask for both of its faces.
        claim = np.full(len(tris), len(want), dtype=np.int64)
        np.minimum.at(claim, f0[want], np.arange(len(want)))
        np.minimum.at(claim, f1[want], np.arange(len(want)))
        mine = np.arange(len(want))
        go = want[(claim[f0[want]] == mine) & (claim[f1[want]] == mine)]
        tris[f0[go]] = np.column_stack([a[go], d[go], c[go]])
        tris[f1[go]] = np.column_stack([d[go], b[go], c[go]])
    return tris


def refine_cap(
    xy: np.ndarray, tris: np.ndarray, max_edge: float, rounds: int = 10
) -> tuple[np.ndarray, np.ndarray]:
    """Add points inside a triangulated face until no interior edge is long.

    A cap on a wavy cut has to follow the wave, and the triangles that come out
    of :func:`triangulate` reach clean across it. Boundary edges are never
    split. Returns ``(xy, tris)`` with the new points on the end.
    """
    tris = _flip_to_delaunay(xy, tris)
    for _ in range(rounds):
        edges, face_edge = unique_edges(tris)
        inner = np.bincount(face_edge.reshape(-1), minlength=len(edges)) == 2
        length = np.linalg.norm(xy[edges[:, 0]] - xy[edges[:, 1]], axis=1)
        long = inner & (length > max_edge)
        if not long.any():
            break
        new = np.full(len(edges), -1, dtype=np.int64)
        new[long] = len(xy) + np.arange(int(long.sum()))
        xy = np.vstack([xy, xy[edges[long]].mean(axis=1)])
        tris, _ = split_edges(tris, face_edge, new, xy)
        tris = _flip_to_delaunay(xy, tris)
    return xy, tris
