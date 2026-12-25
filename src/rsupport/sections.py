"""Where a model is narrow: finding the limb under a click, and its cross-section.

Cutting an arm off and bending it both start with the same question. Somebody
points at a spot on a sculpt, and what they mean is not the spot, it is the whole
ring round the limb there: its middle, which way the limb runs, and how thick it
is. :func:`limb_at` answers it by trying planes through the spot and keeping the
one that goes round in the shortest closed loop, because the shortest way round
an arm is straight across it.

Everything is in the coordinates of the mesh it is given. The web app works in
the posed model's and converts; see :mod:`rsupport.web.core`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from . import meshops

__all__ = ["Section", "Group", "section_at", "limb_at", "group_loops"]


@dataclass
class Group:
    """One solid patch of a cross-section, as the shells that make it up.

    A sculpt is often several closed shells pushed into each other, so one arm
    can be two overlapping outlines. ``parts`` keeps them apart — each shell is
    capped on its own — while ``rings`` is all of them together.

    Each part is ``(shell, rings)``: an outline first, then the holes in it, as
    vertex indices.
    """

    parts: list[tuple[int, list[np.ndarray]]]
    centre: np.ndarray  # in the plane's own u, v
    area: float

    @property
    def rings(self) -> list[np.ndarray]:
        return [r for _, rings in self.parts for r in rings]


@dataclass
class Section:
    """A cut face, before anything has been cut."""

    centre: np.ndarray
    normal: np.ndarray
    loops: list[np.ndarray] = field(default_factory=list)  # (N, 3) outlines
    area: float = 0.0
    #: Radius of the largest circle that fits in it, which is what decides how
    #: fat a pin can be.
    room: float = 0.0
    #: Furthest the outline gets from the centre.
    reach: float = 0.0


# --------------------------------------------------------------------------- #
# loops into solid patches
# --------------------------------------------------------------------------- #


def group_loops(loops: list[np.ndarray], shell_of_loop: list[int], uv: np.ndarray) -> list[Group]:
    """Nest each shell's loops into outlines and holes, then join shells that overlap."""
    parts: list[tuple[int, list[np.ndarray]]] = []
    by_shell: dict[int, list[np.ndarray]] = {}
    for loop, shell in zip(loops, shell_of_loop):
        if abs(meshops.signed_area(uv[loop])) > 1e-9:
            by_shell.setdefault(shell, []).append(loop)

    for shell, rings in by_shell.items():
        # How many of its own shell's rings each one sits inside: even is an
        # outline, odd is a hole in the nearest outline round it.
        rings = sorted(rings, key=lambda r: -abs(meshops.signed_area(uv[r])))
        inside = np.zeros((len(rings), len(rings)), dtype=bool)
        for i, outer in enumerate(rings):
            for j in range(i + 1, len(rings)):
                inside[j, i] = bool(meshops.points_in_ring(uv[rings[j][:1]], uv[outer])[0])
        depth = inside.sum(axis=1)
        owner = {}
        for j, ring in enumerate(rings):
            if depth[j] % 2 == 0:
                owner[j] = len(parts)
                parts.append((shell, [ring]))
            else:
                outer = max((i for i in owner if inside[j, i]), key=lambda i: depth[i], default=None)
                if outer is not None:
                    parts[owner[outer]][1].append(ring)

    # Shells whose patches overlap are one lump of plastic.
    n = len(parts)
    leader = list(range(n))

    def find(i: int) -> int:
        while leader[i] != i:
            i = leader[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if parts[i][0] != parts[j][0] and _overlap(parts[i][1], parts[j][1], uv):
                leader[find(j)] = find(i)

    groups: dict[int, list] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(parts[i])
    out = []
    for members in groups.values():
        area, moment = 0.0, np.zeros(2)
        for _, rings in members:
            for k, r in enumerate(rings):
                a, c = _area_centroid(uv[r])
                sign = 1.0 if k == 0 else -1.0
                area += sign * a
                moment += sign * a * c
        out.append(Group(parts=members, centre=moment / max(area, 1e-12), area=area))
    return sorted(out, key=lambda g: -g.area)


def in_patch(points: np.ndarray, rings: list[np.ndarray], uv: np.ndarray) -> np.ndarray:
    """Inside the outline and not in one of its holes?"""
    out = meshops.points_in_ring(points, uv[rings[0]])
    for hole in rings[1:]:
        out &= ~meshops.points_in_ring(points, uv[hole])
    return out


def _overlap(a: list[np.ndarray], b: list[np.ndarray], uv: np.ndarray) -> bool:
    pa, pb = uv[a[0]], uv[b[0]]
    if (pa.max(0) < pb.min(0)).any() or (pb.max(0) < pa.min(0)).any():
        return False
    return bool(in_patch(pa, b, uv).any() or in_patch(pb, a, uv).any())


def _area_centroid(ring: np.ndarray) -> tuple[float, np.ndarray]:
    o = ring[0]
    p = ring - o
    q = np.roll(p, -1, axis=0)
    w = p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]
    total = float(w.sum())
    if abs(total) < 1e-12:
        return 0.0, ring.mean(axis=0)
    return abs(total) * 0.5, o + ((p + q) * w[:, None]).sum(axis=0) / (3.0 * total)


def ring_distance(points: np.ndarray, rings: list[np.ndarray]) -> np.ndarray:
    """Distance from each point to the nearest edge of any ring."""
    points = np.atleast_2d(points)
    best = np.full(len(points), np.inf)
    for ring in rings:
        a = ring
        d = np.roll(ring, -1, axis=0) - a
        dd = np.maximum((d * d).sum(axis=1), 1e-18)
        for at in range(0, len(points), 512):
            p = points[at:at + 512, None, :] - a[None]
            t = np.clip((p * d).sum(axis=2) / dd, 0.0, 1.0)
            gap = np.linalg.norm(p - t[..., None] * d, axis=2).min(axis=1)
            best[at:at + 512] = np.minimum(best[at:at + 512], gap)
    return best


def roomiest(group: Group, uv: np.ndarray, steps: int = 28) -> tuple[np.ndarray, float]:
    """Middle and radius of about the largest circle the patch holds."""
    ring = np.vstack([uv[r] for r in group.rings])
    lo, hi = ring.min(axis=0), ring.max(axis=0)
    best, room = group.centre, 0.0
    rings = [uv[r] for r in group.rings]
    for _ in range(3):
        gx, gy = np.meshgrid(np.linspace(lo[0], hi[0], steps), np.linspace(lo[1], hi[1], steps))
        pts = np.vstack([np.column_stack([gx.ravel(), gy.ravel()]), [group.centre]])
        solid = np.zeros(len(pts), dtype=bool)
        for _, part in group.parts:
            solid |= in_patch(pts, part, uv)
        if not solid.any():
            break
        pts = pts[solid]
        d = ring_distance(pts, rings)
        k = int(np.argmax(d))
        if d[k] > room:
            best, room = pts[k], float(d[k])
        half = (hi - lo) / steps * 2.0
        lo, hi = best - half, best + half
    return best, room


# --------------------------------------------------------------------------- #
# slicing one plane
# --------------------------------------------------------------------------- #


def _plane_loops(vertices, faces, s: np.ndarray):
    """Outlines where ``s`` changes sign, as points on the mesh's edges.

    Returns ``(points, loops, face_of_loop)`` and changes nothing: this is the
    preview, and is run dozens of times over while looking for a limb.
    """
    side = s >= 0.0
    count = side[faces].sum(axis=1)
    hit = np.flatnonzero((count > 0) & (count < 3))
    if not len(hit):
        return np.zeros((0, 3)), [], []
    f = faces[hit]
    ss = side[f]
    # The corner on its own, and the two edges leaving it.
    lone = np.where(count[hit] == 1, np.argmax(ss, axis=1), np.argmin(ss, axis=1))
    row = np.arange(len(f))
    p, q, r = f[row, lone], f[row, (lone + 1) % 3], f[row, (lone + 2) % 3]
    ends = np.vstack([np.column_stack([p, q]), np.column_stack([p, r])])
    lo, hi = ends.min(axis=1), ends.max(axis=1)
    n = len(vertices)
    key, inv = np.unique(lo * n + hi, return_inverse=True)
    a, b = key // n, key % n
    t = s[a] / (s[a] - s[b])
    points = vertices[a] + (vertices[b] - vertices[a]) * t[:, None]
    inv = inv.reshape(-1)
    e0, e1 = inv[: len(f)], inv[len(f):]

    # Walk edge to edge through the faces between them.
    touch: dict[int, list[int]] = {}
    for i, (x, y) in enumerate(zip(e0.tolist(), e1.tolist())):
        touch.setdefault(x, []).append(i)
        touch.setdefault(y, []).append(i)
    pair = np.column_stack([e0, e1]).tolist()
    used = [False] * len(pair)
    loops, owner = [], []
    for start in range(len(pair)):
        if used[start]:
            continue
        used[start] = True
        first, at = pair[start]
        run = [first, at]
        while at != first:
            nxt = next((i for i in touch[at] if not used[i]), None)
            if nxt is None:
                break
            used[nxt] = True
            x, y = pair[nxt]
            at = y if x == at else x
            run.append(at)
        if run[0] == run[-1]:
            run.pop()
        if len(run) >= 3:
            loops.append(np.asarray(run, dtype=np.int64))
            owner.append(int(hit[start]))
    return points, loops, owner


def off_vertices(s: np.ndarray, scale: float) -> float:
    """A tiny shift that keeps a cut from passing exactly through a vertex.

    A plane at z=0 through a model drawn on a grid meets thousands of vertices
    dead on, and every one of them would leave a sliver. Moving the plane by
    less than a layer could ever show moves it off all of them.
    """
    reach = max(scale * 1e-4, 1e-4)
    near = np.sort(s[np.abs(s) < reach * 1.5])
    if not len(near):
        return 0.0
    tries = np.linspace(-reach, reach, 65)
    at = np.clip(np.searchsorted(near, tries), 1, max(len(near) - 1, 1))
    gap = np.abs(tries - near[np.clip(at - 1, 0, len(near) - 1)])
    gap = np.minimum(gap, np.abs(tries - near[np.clip(at, 0, len(near) - 1)]))
    # Furthest from any vertex, and among equals the smallest move.
    return float(tries[np.lexsort((np.abs(tries), -np.round(gap / reach, 3)))[0]])


def section_at(
    mesh: trimesh.Trimesh, centre, normal, here: bool = True, shells: np.ndarray | None = None
) -> Section | None:
    """The cross-section through ``centre``, or None where the plane meets nothing.

    ``here`` keeps only the patch nearest ``centre`` — the arm that was clicked,
    and not the leg the same plane happens to pass through.
    """
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64)
    axes = meshops.frame(normal)
    centre = np.asarray(centre, dtype=np.float64)
    s = (v - centre) @ axes[2]
    s = s - off_vertices(s, float(mesh.scale))
    points, loops, owner = _plane_loops(v, f, s)
    if not loops:
        return None
    if shells is None:
        shells = meshops.shells_of(f, len(v))
    uv = (points - centre) @ axes[:2].T
    groups = group_loops(loops, [int(shells[o]) for o in owner], uv)
    if not groups:
        return None
    if here:
        groups = [nearest_group(groups, uv)]
    area = sum(g.area for g in groups)
    middle = sum(g.centre * g.area for g in groups) / max(area, 1e-12)
    rings = [r for g in groups for r in g.rings]
    return Section(
        centre=centre + middle @ axes[:2],
        normal=axes[2],
        loops=[points[r] for r in rings],
        area=float(area),
        room=max(roomiest(g, uv)[1] for g in groups),
        reach=float(max(np.linalg.norm(uv[r] - middle, axis=1).max() for r in rings)),
    )


def nearest_group(groups: list[Group], uv: np.ndarray, at=(0.0, 0.0)) -> Group:
    """The patch the point is in, or failing that the one it is closest to."""
    at = np.asarray([at], dtype=np.float64)

    def gap(g: Group) -> float:
        d = float(ring_distance(at, [uv[r] for r in g.rings])[0])
        return -d if any(in_patch(at, part, uv)[0] for _, part in g.parts) else d

    return min(groups, key=gap)


# --------------------------------------------------------------------------- #
# finding the limb
# --------------------------------------------------------------------------- #


def _directions(n: int) -> np.ndarray:
    """``n`` directions spread evenly over half a sphere."""
    k = np.arange(n) + 0.5
    z = k / n
    a = math.pi * (1.0 + math.sqrt(5.0)) * k
    r = np.sqrt(1.0 - z * z)
    return np.column_stack([r * np.cos(a), r * np.sin(a), z])


def _face_pairs(faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Faces that share an edge, two at a time, and the edge they share."""
    edges, face_edge = meshops.unique_edges(faces)
    order = np.argsort(face_edge.ravel(), kind="stable")
    edge, face = face_edge.ravel()[order], order // 3
    same = edge[1:] == edge[:-1]
    return np.column_stack([face[:-1][same], face[1:][same]]), edges[edge[:-1][same]]


def limb_at(mesh: trimesh.Trimesh, point, tries: int = 48) -> Section | None:
    """The cross-section straight across whatever limb ``point`` is on.

    Every plane through the point cuts some outline round it. The shortest one
    that closes is the one square to the limb, so that is the search: a spread
    of directions first, then a tightening look round the best of them.
    """
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64)
    point = np.asarray(point, dtype=np.float64)

    # A hair inside the surface, or a plane along it slides off without cutting.
    near = np.argsort(np.linalg.norm(mesh.triangles_center - point, axis=1))[:12]
    inward = -np.asarray(mesh.face_normals)[near].mean(axis=0)
    norm = float(np.linalg.norm(inward))
    probe = point + (inward / norm if norm > 1e-9 else 0.0) * float(mesh.scale) * 1e-3

    # Only what is near can be part of the ring, and most of a sculpt is not.
    far = np.linalg.norm(v[f] - point, axis=2).min(axis=1)
    best: tuple[float, np.ndarray] | None = None
    for share in (0.18, 0.4, 2.0):
        local = f[far < float(mesh.scale) * share]
        if not len(local):
            continue
        used, local = np.unique(local, return_inverse=True)
        lv, local = v[used], local.reshape(-1, 3)

        pairs, shared = _face_pairs(local)
        size = 0.5 * np.linalg.norm(
            np.cross(lv[local[:, 1]] - lv[local[:, 0]], lv[local[:, 2]] - lv[local[:, 0]]), axis=1
        )

        def ring_round(direction: np.ndarray):
            """Shortest closed outline enclosing the point: its length, and what it is of."""
            axes = meshops.frame(direction)
            s = (lv - probe) @ axes[2]
            s = np.where(np.abs(s) < 1e-9, 1e-9, s)
            pts, loops, owner = _plane_loops(lv, local, s)
            uv = (pts - probe) @ axes[:2].T
            shortest, kept = math.inf, None
            for loop, face in zip(loops, owner):
                ring = uv[loop]
                closed = np.linalg.norm(ring[0] - ring[-1])
                around = np.linalg.norm(np.diff(ring, axis=0), axis=1)
                # An outline that left the neighbourhood was not a ring at all.
                if closed > max(around.max() * 4.0, 1e-6) or not meshops.points_in_ring(
                    np.zeros((1, 2)), ring
                )[0]:
                    continue
                total = float(around.sum() + closed)
                if total < shortest:
                    shortest, kept = total, (s, ring, face)
            return shortest, kept

        def carries_on(ring) -> bool:
            """Is there a limb on both sides of this ring, and not just a bump on one?

            The shortest way round a rivet is round the rivet, and the shortest
            way through an elbow shaves the point off it. Both are shorter than
            the way round the arm. What gives them away is how little there is
            on one side: a half ball has twice the surface of the circle it
            stands on, and a limb only as long as it is thick has more than
            three times.
            """
            s, outline, face = ring
            flat = _area_centroid(outline)[0]
            for side in (s >= 0.0, s < 0.0):
                # Joined on this side, which takes an edge that reaches into it.
                p = pairs[side[shared].any(axis=1)]
                links = coo_matrix(
                    (np.ones(len(p), dtype=bool), (p[:, 0], p[:, 1])),
                    shape=(len(local), len(local)),
                )
                _, label = connected_components(links, directed=False)
                if size[label == label[face]].sum() < 3.2 * flat:
                    return False
            return True

        scored = sorted(((*ring_round(d), d) for d in _directions(tries)), key=lambda x: x[0])
        scored = [x for x in scored if math.isfinite(x[0])]
        if not scored:
            continue
        # The end of a limb has nothing beyond it either, so where no ring
        # passes, the shortest one stands.
        limb = next(((c, d) for c, ring, d in scored if carries_on(ring)), None)
        if limb is None and share < 1.0:
            continue
        best = limb or (scored[0][0], scored[0][2])
        step = math.radians(14.0)
        while step > math.radians(0.8):
            axes = meshops.frame(best[1])
            around = [
                axes[2] * math.cos(step)
                + (axes[0] * math.cos(a) + axes[1] * math.sin(a)) * math.sin(step)
                for a in np.linspace(0, 2 * math.pi, 6, endpoint=False)
            ]
            tried = sorted(((*ring_round(d), d) for d in around), key=lambda x: x[0])
            better = next(
                ((c, d) for c, ring, d in tried
                 if c < best[0] - 1e-9 and (limb is None or carries_on(ring))),
                None,
            )
            if better:
                best = better
            else:
                step *= 0.5
        break
    if best is None:
        return None
    found = section_at(mesh, probe, best[1], here=True)
    return None if found is None else _square_up(mesh, found)


def _square_up(mesh: trimesh.Trimesh, section: Section, passes: int = 8) -> Section:
    """Turn a section to face along its limb.

    The shortest ring through a point leans wherever the limb swells there: at
    a shoulder it cheats towards the thinner arm. The centres of the slices
    either side do not. They run down the middle of the limb however the slices
    are tilted, so the line through them is the way it goes.
    """
    best = section
    for _ in range(passes):
        ahead: list[np.ndarray] = []
        for share in (0.6, 0.25):
            for way in (1.0, -1.0):
                step = best.normal * (way * best.reach * share)
                beyond = section_at(mesh, best.centre + step, best.normal, here=True)
                # A slice much bigger than this one is not the limb but what it
                # grows out of, and its middle says nothing about the limb.
                if beyond is not None and 0.4 < beyond.area / section.area < 1.8:
                    ahead.append(way * (beyond.centre - best.centre))
            if ahead:
                break
        if not ahead:
            break
        along = np.sum(ahead, axis=0)
        if np.linalg.norm(along) < 1e-9:
            break
        # Half way there each time. Where a limb flares, tilted slices are off
        # to one side of it, and going all the way swings past and back.
        along = along / np.linalg.norm(along) + best.normal
        along /= np.linalg.norm(along)
        turned = section_at(mesh, best.centre, along, here=True)
        if turned is None or turned.area > section.area * 1.3:
            break
        settled = float(along @ best.normal) > math.cos(math.radians(1.0))
        best = turned
        if settled:
            break
    return best
