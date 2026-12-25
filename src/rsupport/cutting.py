"""Cut a model in two and give the halves a way to find each other again.

Resin sculpts come in parts because parts print better: an arm on its own can be
laid at its own angle, painted flat, and needs a fraction of the supports. This
cuts a one-piece model the same way.

**The cut** is where a function of position crosses zero. Flat is a plane.
Organic is the same plane with a gentle swell to it, so the seam reads as sculpt
rather than as a saw line, and the two faces only seat one way round.

**The joint** is one of four things: nothing, pins (a peg on one half and a hole
in the other), dowels (a hole in each, and loose pegs to print) or magnet pockets.

There is no boolean library in this project and this does not need one. A socket
opens onto the cut face, and the cut face is ours: it is triangulated with the
socket's mouth already left out of it, and the wall and floor are hung from that
ring (:func:`_grow_feature`). The result is exact, welded, and as watertight as
the model that came in. What that asks in return is that a socket stays inside
solid plastic for its whole depth, so :func:`_place` checks before it picks a
spot, and says so when there is not one.

Sizes come from the nozzle through :func:`joint_defaults`, for the reason
everything else does: a clearance is a statement about how accurately a printer
puts a wall down. Magnets are the exception. They are bought, and come in the
sizes they come in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Literal

import numpy as np
import trimesh

from . import meshops, sections
from .raycast import DownRay
from .types import SupportParams

__all__ = [
    "CutError",
    "CutParams",
    "CutResult",
    "cut",
    "fit_test",
    "joint_defaults",
    "split_limb",
    "MAGNETS",
    "preview",
]

Shape = Literal["flat", "organic"]
Connector = Literal["none", "pin", "dowel", "magnet"]

#: Disc magnets sold for miniatures, as (diameter, thickness) in mm.
MAGNETS = ((2.0, 1.0), (3.0, 1.0), (4.0, 2.0), (5.0, 2.0), (6.0, 2.0), (8.0, 3.0), (10.0, 3.0))

#: Sockets on a fit-test block, loosest last.
FIT_STEPS = 6


class CutError(ValueError):
    """The cut that was asked for cannot be made, in words a person can act on."""


@dataclass(frozen=True)
class CutParams:
    """What sort of cut, and what goes in it. Millimetres throughout.

    ``diameter``, ``depth`` and ``wave`` may be None, which takes what
    :func:`joint_defaults` makes of the section being cut.
    """

    shape: Shape = "flat"
    #: How far an organic cut swells either side of flat.
    wave: float | None = None
    connector: Connector = "pin"
    count: int = 1
    diameter: float | None = None
    #: How far one connector goes into one half.
    depth: float | None = None
    #: Gap all round between a peg, or a magnet, and its hole.
    clearance: float = 0.1
    #: Six-sided pegs, which cannot turn. Round ones can, when there is only one.
    keyed: bool = False
    #: Cut only the patch under the point, not everything the plane passes.
    here: bool = True

    def with_(self, **kwargs) -> CutParams:
        return replace(self, **{k: v for k, v in kwargs.items() if k in self.__dataclass_fields__})


@dataclass
class CutResult:
    #: The two halves, biggest first.
    pieces: list[trimesh.Trimesh]
    #: Loose dowels to print, or None.
    dowels: trimesh.Trimesh | None = None
    n_connectors: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Feature:
    """A peg standing on a cut face or a socket sunk into it."""

    at: tuple[float, float]
    radius: float
    length: float
    peg: bool
    sides: int
    #: Taken off the leading edge of a peg, or the mouth of a socket.
    chamfer: float = 0.0


# --------------------------------------------------------------------------- #
# sizes
# --------------------------------------------------------------------------- #


def joint_defaults(params: SupportParams, room: float, connector: str = "pin") -> dict:
    """Sizes that suit a section whose largest inscribed circle has radius ``room``."""
    n = params.nozzle_diameter
    clearance = round(max(0.05, n * 0.5), 2)
    wall = _wall(params)
    if connector == "magnet":
        # Well inside the edge rather than just inside it: a disc that fills the
        # joint leaves a rim nobody can glue and no room for a second one.
        fits = [m for m in MAGNETS if (m[0] * 0.5 + clearance + wall) * 1.35 <= room]
        d, t = fits[-1] if fits else MAGNETS[0]
        return {"diameter": d, "depth": t, "clearance": clearance}
    # Just under half the width leaves as much wall as there is pin.
    d = min(max(room * 0.9, n * 8.0), n * 30.0)
    return {
        "diameter": round(d, 1),
        "depth": round(min(max(d * 1.4, n * 10.0), n * 40.0), 1),
        "clearance": clearance,
    }


def _wall(params: SupportParams) -> float:
    """Least plastic to leave beside a socket: three lines of it."""
    return params.nozzle_diameter * 3.0


def _hole_radius(c: CutParams, d: float) -> float:
    # Across the flats is what grips, and a hexagon's corners are further out.
    gap = c.clearance / math.cos(math.pi / 6) if c.keyed and c.connector != "magnet" else c.clearance
    return d * 0.5 + gap


# --------------------------------------------------------------------------- #
# the surface of the cut
# --------------------------------------------------------------------------- #


def _swell(amplitude: float, length: float):
    """Height of an organic cut above its plane, as a function of (u, v).

    Two waves crossing at different pitches, so no two places along the seam
    match and the halves cannot be seated wrongly. Fixed rather than random: the
    same cut twice is the same cut.
    """
    k = 2.0 * math.pi / length

    def height(uv: np.ndarray) -> np.ndarray:
        u, v = uv[:, 0] * k, uv[:, 1] * k
        return amplitude * (
            0.7 * np.sin(u + 0.7) * np.cos(0.9 * v - 0.4) + 0.3 * np.sin(1.7 * v + 0.6 * np.sin(u) + 1.1)
        )

    return height


def _surface(plain: sections.Section, how: CutParams, params: SupportParams):
    """``(height function, wave, length)`` of the cut that `how` asks for."""
    if how.shape != "organic":
        return (lambda uv: np.zeros(len(uv))), 0.0, 0.0
    length = max(plain.reach * 1.6, params.nozzle_diameter * 20.0)
    wanted = plain.reach * 0.14 if how.wave is None else float(how.wave)
    # Steeper than this and the swell is a cliff, which neither prints cleanly
    # nor slides together.
    wave = min(max(wanted, 0.0), length / 8.0)
    return _swell(wave, length), wave, length


def preview(
    section: sections.Section, how: CutParams, params: SupportParams, steps: int = 25
) -> np.ndarray:
    """The cut's surface as a ``(steps, steps, 3)`` grid of points, to draw."""
    height, _, _ = _surface(section, how, params)
    axes = meshops.frame(section.normal)
    t = np.linspace(-1.0, 1.0, steps) * section.reach * 1.3
    u, v = np.meshgrid(t, t)
    uv = np.column_stack([u.ravel(), v.ravel()])
    return (np.column_stack([uv, height(uv)]) @ axes + section.centre).reshape(steps, steps, 3)


# --------------------------------------------------------------------------- #
# finding a spot for a connector
# --------------------------------------------------------------------------- #


def _place(
    group: sections.Group,
    uv: np.ndarray,
    height,
    solid: list[tuple[DownRay, np.ndarray, np.ndarray]],
    c: CutParams,
    d: float,
    depth: float,
    wall: float,
) -> tuple[list[tuple[float, float]], bool]:
    """Spots in this patch where a connector fits, and which half gets the hole.

    ``solid`` is one raycaster per shell, with its bounds, in the cut's frame.
    """
    r = _hole_radius(c, d) + wall
    rings = [uv[q] for q in group.rings]
    pts = np.vstack(rings)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    n = 30
    gx, gy = np.meshgrid(np.linspace(lo[0], hi[0], n), np.linspace(lo[1], hi[1], n))
    middle, _ = sections.roomiest(group, uv)
    spots = np.vstack([[middle], np.column_stack([gx.ravel(), gy.ravel()])])
    inside = np.zeros(len(spots), dtype=bool)
    for _, part in group.parts:
        inside |= sections.in_patch(spots, part, uv)
    spots = spots[inside]
    if not len(spots):
        return [], True
    margin = sections.ring_distance(spots, rings)
    keep = margin >= r - 1e-9
    spots, margin = spots[keep], margin[keep]
    if not len(spots):
        return [], True
    order = np.argsort(-margin, kind="stable")
    if len(order) > 240:
        order = np.concatenate([order[:40], order[40:: max(1, (len(order) - 40) // 200)]])
    spots, margin = spots[order], margin[order]

    # A ring of probes at several depths, on each side, for each spot.
    a = np.linspace(0, 2 * math.pi, 10, endpoint=False)
    disc = np.vstack([[0.0, 0.0], np.column_stack([np.cos(a), np.sin(a)]) * r])
    probe_xy = (spots[:, None, :] + disc[None]).reshape(-1, 2)
    base = np.repeat(height(spots), len(disc))
    reach = depth + max(c.clearance, wall)

    def clear(sign: float) -> np.ndarray:
        """Is this spot in solid plastic all the way down, and nothing else's?"""
        good = np.ones(len(spots), dtype=bool)
        for t in (0.12, 0.4, 0.7, 1.0):
            p = np.column_stack([probe_xy, base + sign * reach * t])
            owners = np.zeros(len(spots), dtype=np.int64)
            for ray, s_lo, s_hi in solid:
                if (p.max(axis=0) < s_lo).any() or (p.min(axis=0) > s_hi).any():
                    continue
                hit = ray.inside(p).reshape(len(spots), -1)
                # Half in a shell is a socket with a hole in its side, or one
                # with somebody else's elbow in it.
                good &= hit.all(axis=1) | ~hit.any(axis=1)
                owners += hit.all(axis=1)
            good &= owners > 0
        return good

    up, down = clear(+1.0), clear(-1.0)
    if c.connector == "pin":
        # The hole goes wherever there is room for it; the upper half by choice.
        into_upper = bool(up.sum() >= down.sum())
        ok = up if into_upper else down
    else:
        into_upper, ok = True, up & down
    spots, margin = spots[ok], margin[ok]
    if not len(spots):
        return [], into_upper

    if c.count <= 1:
        return [tuple(spots[int(np.argmax(margin))])], into_upper
    # Several: as far apart as they go, because that is what stops a joint
    # turning. Never closer than leaves a wall between two of them.
    first = int(np.argmax(np.linalg.norm(spots - group.centre, axis=1)))
    chosen = [first]
    while len(chosen) < c.count:
        gap = np.min(
            np.linalg.norm(spots[:, None] - spots[chosen][None], axis=2), axis=1
        )
        k = int(np.argmax(gap))
        if gap[k] < 2.0 * r - wall:
            break
        chosen.append(k)
    return [tuple(spots[k]) for k in chosen], into_upper


# --------------------------------------------------------------------------- #
# building the cut face
# --------------------------------------------------------------------------- #


def _circle(f: _Feature, radius: float) -> np.ndarray:
    a = np.linspace(0.0, 2.0 * math.pi, f.sides, endpoint=False) + math.pi / f.sides
    return np.asarray(f.at) + np.column_stack([np.cos(a), np.sin(a)]) * radius


def _mouth(f: _Feature) -> float:
    return f.radius if f.peg else f.radius + f.chamfer


class _Builder:
    """Collects vertices and faces for one half, in the cut's own frame."""

    def __init__(self, vertices: np.ndarray, faces: np.ndarray):
        self.vertices = [vertices]
        self.n = len(vertices)
        self.faces = [faces]

    def add(self, points: np.ndarray) -> np.ndarray:
        idx = self.n + np.arange(len(points))
        self.vertices.append(points)
        self.n += len(points)
        return idx

    def mesh(self) -> tuple[np.ndarray, np.ndarray]:
        return np.vstack(self.vertices), np.vstack(self.faces)


def _cap(
    out: _Builder,
    rings: list[np.ndarray],
    uv: np.ndarray,
    features: list[_Feature],
    height,
    upper: bool,
    max_edge: float | None,
) -> None:
    """Close one patch, with its pegs and sockets already part of it.

    ``rings`` are vertex indices already in ``out``. The upper half's solid is
    above the cut and its face looks down, so everything is built looking up,
    for the lower half, and turned over when it is the other one.
    """
    local = [uv[r] for r in rings]
    ids = [r for r in rings]
    mouths = []
    for f in features:
        xy = _circle(f, _mouth(f))
        idx = out.add(np.column_stack([xy, height(xy)]))
        mouths.append(idx)
        local.append(xy)
        ids.append(idx)

    xy = np.vstack(local)
    at = np.cumsum([0] + [len(p) for p in local])
    tris = meshops.triangulate([np.arange(a, b) for a, b in zip(at[:-1], at[1:])], xy)
    index = np.concatenate(ids)
    if max_edge is not None:
        fine, tris = meshops.refine_cap(xy, tris, max_edge)
        extra = fine[len(xy):]
        if len(extra):
            index = np.concatenate([index, out.add(np.column_stack([extra, height(extra)]))])
    faces = [index[tris]]
    for f, mouth in zip(features, mouths):
        faces += _grow_feature(out, f, mouth, height, upper)
    faces = np.vstack(faces)
    out.faces.append(faces[:, ::-1] if upper else faces)


def _grow_feature(out: _Builder, f: _Feature, mouth: np.ndarray, height, upper: bool) -> list:
    """The wall and the end of a peg or a socket, hung from its mouth.

    Built for a face that looks up: a peg climbs from it and a socket drops. On
    the upper half, which looks down, both go the other way and the caller turns
    the faces over with everything else.
    """
    z0 = float(height(np.asarray([f.at]))[0])
    away = (1.0 if f.peg else -1.0) * (-1.0 if upper else 1.0)
    if f.peg:
        rings = [(f.radius, f.length - f.chamfer), (f.radius - f.chamfer, f.length)]
    else:
        rings = [(f.radius, f.chamfer), (f.radius, f.length)]
    if f.chamfer <= 0.0:
        rings = [(f.radius, f.length)]

    k = np.arange(f.sides)
    k1 = (k + 1) % f.sides
    faces, last = [], mouth
    for radius, along in rings:
        xy = _circle(f, radius)
        ring = out.add(np.column_stack([xy, np.full(f.sides, z0 + away * along)]))
        faces += [np.column_stack([last[k], last[k1], ring[k1]]),
                  np.column_stack([last[k], ring[k1], ring[k]])]
        last = ring
    tip = out.add(np.array([[f.at[0], f.at[1], z0 + away * f.length]]))
    faces.append(np.column_stack([np.full(f.sides, tip[0]), last[k], last[k1]]))
    return faces


# --------------------------------------------------------------------------- #
# which half does everything else belong to
# --------------------------------------------------------------------------- #


def _surface_points(tri: np.ndarray, n: int = 500) -> np.ndarray:
    """Vertices of ``tri``, and an even scatter over any faces big enough to need it."""
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    rng = np.random.default_rng(0)
    pick = rng.choice(len(tri), size=n, p=area / area.sum()) if area.sum() > 0 else np.zeros(0, int)
    u = rng.random((len(pick), 2))
    u = np.where(u.sum(axis=1, keepdims=True) > 1.0, 1.0 - u, u)
    t = tri[pick]
    scatter = t[:, 0] + (t[:, 1] - t[:, 0]) * u[:, :1] + (t[:, 2] - t[:, 0]) * u[:, 1:]
    corners = tri.reshape(-1, 3)
    if len(corners) > n:
        corners = corners[:: len(corners) // n]
    return np.vstack([corners, scatter])


class _Triangles:
    def __init__(self, tri: np.ndarray):
        self.triangles = tri


def split_limb(
    vertices: np.ndarray, faces: np.ndarray, limb_seed: np.ndarray, body_seed: np.ndarray
) -> tuple[np.ndarray, bool]:
    """``(is_limb, shared)`` per face, once the two sides have been parted.

    ``limb_seed`` and ``body_seed`` are vertices on either lip of the cut. Whatever
    is still connected to the limb's lip is limb. Separate shells go with what
    they are touching: a blade pushed into a fist has no edge in common with it,
    and has to follow the hand all the same.

    Raises :class:`CutError` when the two sides are still one piece.
    """
    body = meshops.shells_of(faces, len(vertices))
    shell_of = np.full(len(vertices), -1, dtype=np.int64)
    shell_of[faces] = body[:, None]
    limb = {int(x) for x in np.unique(shell_of[limb_seed])} - {-1}
    rest = {int(x) for x in np.unique(shell_of[body_seed])} - {-1}
    if limb & rest:
        raise CutError(
            "that cut does not free the part: it is still joined to the rest somewhere "
            "else. Move the cut, or cut right through"
        )

    n = int(body.max()) + 1
    loose = [k for k in range(n) if k not in limb and k not in rest]
    shared = False
    if loose:
        tri = [vertices[faces[body == k]] for k in range(n)]
        bounds = [(t.reshape(-1, 3).min(axis=0), t.reshape(-1, 3).max(axis=0)) for t in tri]
        rays: dict[int, DownRay] = {}
        cloud: dict[int, np.ndarray] = {}

        def holds(a: int, b: int) -> bool:
            """Is any of ``a``'s surface inside ``b``?"""
            if b not in rays:
                rays[b] = DownRay(_Triangles(tri[b]))
            if a not in cloud:
                cloud[a] = _surface_points(tri[a])
            return bool(rays[b].inside(cloud[a]).any())

        def touching(a: int, b: int) -> bool:
            if (bounds[a][1] < bounds[b][0]).any() or (bounds[b][1] < bounds[a][0]).any():
                return False
            return holds(a, b) or holds(b, a)

        # Outward from both sides a step at a time, so a shell goes with
        # whichever it is nearer to being part of. A tie stays with the body.
        ahead = {"limb": set(limb), "rest": set(rest)}
        while loose and (ahead["limb"] or ahead["rest"]):
            by_limb = {k for k in loose if any(touching(k, j) for j in ahead["limb"])}
            by_rest = {k for k in loose if any(touching(k, j) for j in ahead["rest"])}
            shared = shared or bool(by_limb & by_rest)
            by_limb -= by_rest
            limb |= by_limb
            rest |= by_rest
            ahead = {"limb": by_limb, "rest": by_rest}
            loose = [k for k in loose if k not in by_limb and k not in by_rest]
        # Touching neither: it was never held on by anything, so by nearness.
        for k in loose:
            mid = (bounds[k][0] + bounds[k][1]) * 0.5
            a = np.linalg.norm(vertices[limb_seed] - mid, axis=1).min()
            b = np.linalg.norm(vertices[body_seed] - mid, axis=1).min()
            if a < b and all((mid >= bounds[j][0]).all() and (mid <= bounds[j][1]).all() for j in limb):
                limb.add(k)
    return np.isin(body, sorted(limb)), shared


# --------------------------------------------------------------------------- #
# the cut itself
# --------------------------------------------------------------------------- #


def cut(
    mesh: trimesh.Trimesh,
    centre,
    normal,
    how: CutParams | None = None,
    params: SupportParams | None = None,
) -> CutResult:
    """Cut ``mesh`` through ``centre`` across ``normal``.

    Raises :class:`CutError` where there is nothing to cut or the cut does not
    part anything. Connectors that do not fit are left out and reported.
    """
    how = how or CutParams()
    params = params or SupportParams()
    axes = meshops.frame(normal)
    centre = np.asarray(centre, dtype=np.float64)
    v = (np.asarray(mesh.vertices, dtype=np.float64) - centre) @ axes.T
    f = np.asarray(mesh.faces, dtype=np.int64)
    warnings: list[str] = []

    plain = sections.section_at(mesh, centre, normal, here=how.here)
    if plain is None:
        raise CutError("the cut does not pass through the model")

    scale = float(mesh.scale)
    swell, wave, length = _surface(plain, how, params)
    step = None
    if how.shape == "organic":
        if how.wave is not None and wave < float(how.wave) - 1e-6:
            warnings.append(f"the wave was held to {wave:.1f} mm; any more would be too steep to fit together")
        step = length / 14.0

        def near(a: np.ndarray, b: np.ndarray) -> np.ndarray:
            pad = wave + step
            hit = (np.minimum(a[:, 2], b[:, 2]) < pad) & (np.maximum(a[:, 2], b[:, 2]) > -pad)
            if how.here:
                d = b[:, :2] - a[:, :2]
                t = np.clip(-(a[:, :2] * d).sum(1) / np.maximum((d * d).sum(1), 1e-18), 0, 1)
                hit &= np.linalg.norm(a[:, :2] + d * t[:, None], axis=1) < plain.reach * 1.7
            return hit

        v, f = meshops.refine(v, f, near, step)

    nudge = sections.off_vertices(v[:, 2] - swell(v[:, :2]), scale)

    def height(uv: np.ndarray) -> np.ndarray:
        return swell(uv) + nudge

    v, f, above, on_cut = meshops.split_level_set(v, f, lambda p: p[:, 2] - height(p[:, :2]))
    if above.all() or not above.any():
        raise CutError("the cut does not pass through the model")
    shell = meshops.shells_of(f, len(v))
    shell_of_vertex = np.zeros(len(v), dtype=np.int64)
    shell_of_vertex[f] = shell[:, None]

    loops, n_open = meshops.trace_loops(f[above], on_cut)
    uv = v[:, :2]
    groups = sections.group_loops(loops, [int(shell_of_vertex[q[0]]) for q in loops], uv)
    if not groups:
        raise CutError("the cut only grazes the model")
    if how.here:
        groups = [sections.nearest_group(groups, uv)]
    if n_open:
        warnings.append("the model has a hole where it was cut; the new face was closed across it")

    # --- connectors
    placed: list[tuple[sections.Group, list, bool, float, float]] = []
    total = 0
    plain_joints = 0
    thing = how.connector
    if how.connector != "none":
        solid = []
        for k in range(int(shell.max()) + 1):
            tri = v[f[shell == k]]
            flat = tri.reshape(-1, 3)
            solid.append((DownRay(_Triangles(tri)), flat.min(axis=0), flat.max(axis=0)))
        for g in groups:
            at, into_upper, d, depth, shrunk = _fit_connectors(g, uv, height, solid, how, params)
            placed.append((g, at, into_upper, d, depth))
            total += len(at)
            if not at:
                plain_joints += 1
            elif len(at) < how.count:
                warnings.append(f"only {len(at)} of {how.count} {thing}s fit in the joint")
            if at and shrunk:
                warnings.append(f"the {thing}s were made smaller to fit: ø {d:.1f} mm, {depth:.1f} mm deep")
        if plain_joints:
            warnings.append(
                f"no room for a {thing} in that joint, so the faces are plain. Try a smaller one"
                if len(groups) == 1
                else f"{plain_joints} of the {len(groups)} joints had no room for a {thing}, so they are plain"
            )
    else:
        placed = [(g, [], True, 0.0, 0.0) for g in groups]

    # --- part the two sides along the chosen loops only
    lip = np.unique(np.concatenate([r for g in groups for r in g.rings]))
    twin = np.arange(len(v))
    twin[lip] = len(v) + np.arange(len(lip))
    v2 = np.vstack([v, v[lip]])
    f2 = np.where(above[:, None], f, twin[f])

    if how.here:
        is_upper, shared = split_limb(v2, f2, lip, twin[lip])
        if shared:
            warnings.append("a separate piece touches both halves; it was left with the bigger one")
    else:
        is_upper = above

    halves = []
    for upper in (True, False):
        out = _Builder(v2, f2[is_upper == upper])
        uv2 = v2[:, :2]
        for g, at, into_upper, d, depth in placed:
            for _, rings in g.parts:
                ids = [r if upper else twin[r] for r in rings]
                spots = [p for p in at if sections.in_patch(np.asarray([p]), rings, uv)[0]]
                feats = [_feature(how, p, d, depth, socket=(how.connector != "pin" or upper == into_upper),
                                  params=params) for p in spots]
                _cap(out, ids, uv2, feats, height, upper, step)
        pv, pf = out.mesh()
        piece = trimesh.Trimesh(pv @ axes + centre, pf, process=False)
        piece.remove_unreferenced_vertices()
        halves.append(piece)

    halves.sort(key=lambda m: -abs(float(m.volume)))
    dowels = None
    if how.connector == "dowel" and total:
        d, depth = next((d, t) for _, at, _, d, t in placed if at)
        dowels = _dowels(total, d, depth, params)
    return CutResult(
        pieces=halves, dowels=dowels, n_connectors=total, warnings=list(dict.fromkeys(warnings))
    )


def _feature(
    c: CutParams, at, d: float, depth: float, socket: bool, params: SupportParams
) -> _Feature:
    sides = 6 if c.keyed and c.connector != "magnet" else 32
    bevel = params.nozzle_diameter
    if not socket:
        return _Feature(at, d * 0.5, depth, True, sides, min(bevel * 1.5, d * 0.15))
    # A little extra depth, so it is the faces that meet and not the peg's end.
    spare = params.layer_height * 1.5 if c.connector == "magnet" else c.clearance + params.layer_height * 2
    return _Feature(at, _hole_radius(c, d), depth + spare, False, sides, min(bevel, d * 0.1))


def _fit_connectors(group, uv, height, solid, how: CutParams, params: SupportParams):
    """Place connectors in a patch, giving up size before giving up on them."""
    _, room = sections.roomiest(group, uv)
    auto = joint_defaults(params, room, how.connector)
    d0 = float(how.diameter or auto["diameter"])
    t0 = float(how.depth or auto["depth"])
    wall = _wall(params)
    # Magnets are bought: one that does not fit does not fit.
    sizes = [(1.0, 1.0)] if how.connector == "magnet" else [
        (1.0, 1.0), (1.0, 0.7), (0.8, 0.8), (0.8, 0.55), (0.65, 0.6), (0.5, 0.5)
    ]
    best = ([], True, d0, t0, False)
    for ds, ts in sizes:
        d, t = d0 * ds, t0 * ts
        if d < params.nozzle_diameter * 6.0 and ds < 1.0:
            break
        at, into_upper = _place(group, uv, height, solid, how, d, t, wall)
        if len(at) > len(best[0]):
            best = (at, into_upper, d, t, (ds, ts) != (1.0, 1.0))
        if len(at) >= how.count:
            break
    return best


# --------------------------------------------------------------------------- #
# loose parts
# --------------------------------------------------------------------------- #


def _dowels(n: int, d: float, depth: float, params: SupportParams) -> trimesh.Trimesh:
    """``n`` pegs lying on their sides, a flat down.

    Lying, because a peg printed standing up is a stack of discs and snaps
    between any two of them. Eight-sided, so it has something to lie on and
    nothing on it leans past 45 degrees.
    """
    length = depth * 2.0
    r = d * 0.5
    bevel = min(params.nozzle_diameter * 1.5, d * 0.15)
    a = np.linspace(0, 2 * math.pi, 8, endpoint=False) + math.pi / 8
    ring = np.column_stack([np.cos(a), np.sin(a)])
    flat = r * math.cos(math.pi / 8)
    parts = []
    for i in range(n):
        rows = [(-length / 2, r - bevel), (-length / 2 + bevel, r), (length / 2 - bevel, r), (length / 2, r - bevel)]
        v = np.vstack([np.column_stack([np.full(8, x), ring * q]) for x, q in rows]
                      + [[[-length / 2, 0, 0], [length / 2, 0, 0]]])
        k, k1 = np.arange(8), (np.arange(8) + 1) % 8
        f = []
        for j in range(3):
            lo, hi = j * 8, (j + 1) * 8
            f += [np.column_stack([lo + k, lo + k1, hi + k1]), np.column_stack([lo + k, hi + k1, hi + k])]
        f += [np.column_stack([np.full(8, 32), k1, k]), np.column_stack([np.full(8, 33), 24 + k, 24 + k1])]
        v = v + [0.0, i * (d + params.nozzle_diameter * 10.0), flat]
        parts.append(trimesh.Trimesh(v, np.vstack(f)[:, ::-1], process=False))
    out = parts[0] if n == 1 else trimesh.util.concatenate(parts)
    if out.volume < 0:
        out.invert()
    return out


def _block(width: float, depth: float, tall: float, features: list[_Feature]) -> trimesh.Trimesh:
    """A flat-topped slab with pegs and sockets in its top, resting on z=0."""
    x, y = width / 2.0, depth / 2.0
    corner = np.array([[-x, -y], [x, -y], [x, y], [-x, y]])
    v = np.vstack([np.column_stack([corner, np.zeros(4)]), np.column_stack([corner, np.full(4, tall)])])
    sides = [[0, 2, 1], [0, 3, 2]]
    for i in range(4):
        j = (i + 1) % 4
        sides += [[i, j, 4 + j], [i, 4 + j, 4 + i]]
    out = _Builder(v, np.asarray(sides, dtype=np.int64))
    _cap(out, [np.arange(4, 8)], v[:, :2], features, lambda uv: np.full(len(uv), tall), False, None)
    return trimesh.Trimesh(*out.mesh(), process=False)


def fit_test(
    how: CutParams | None = None, params: SupportParams | None = None
) -> tuple[trimesh.Trimesh, list[float]]:
    """A small block that finds the clearance *this* printer needs.

    Six sockets, each a little looser than the last, and a peg to try in them.
    For magnets there is no peg: try the real thing. One to six dots beside each
    socket say which it is. Returns the mesh and the clearance of each socket.
    """
    how = how or CutParams()
    params = params or SupportParams()
    auto = joint_defaults(params, params.nozzle_diameter * 20.0, how.connector)
    d = float(how.diameter or auto["diameter"])
    depth = float(how.depth or auto["depth"])
    n = params.nozzle_diameter
    step = round(max(0.05, n * 0.25), 3)
    gaps = [round(step * (i + 1), 3) for i in range(FIT_STEPS)]
    wall = max(_wall(params) * 2.0, n * 8.0)
    pip = n * 2.0
    loosest = _hole_radius(how.with_(clearance=gaps[-1]), d) + n
    pitch = max(2.0 * loosest + wall, FIT_STEPS / 2 * pip * 3.0 + wall)
    strip = pip * 9.0  # where the dots go
    width = pitch * FIT_STEPS + wall
    deep = 2.0 * loosest + 2.0 * wall + strip

    feats = []
    for i, gap in enumerate(gaps):
        x = -width / 2 + wall / 2 + pitch * (i + 0.5)
        socket = _feature(how.with_(clearance=gap), (x, strip / 2.0), d, depth, True, params)
        feats.append(socket)
        # Two rows of three, like dice.
        for k in range(i + 1):
            row, col = divmod(k, 3)
            in_row = min(3, i + 1 - row * 3)
            px = x + (col - (in_row - 1) / 2.0) * pip * 3.0
            py = -deep / 2.0 + wall * 0.5 + pip * (5.0 - row * 3.0)
            feats.append(_Feature((px, py), pip, params.layer_height * 4, False, 12))
    tall = depth + how.clearance + params.layer_height * 12.0
    block = _block(width, deep, tall, feats)
    if how.connector == "magnet":
        return block, gaps

    # A plate wide enough to pinch, with the peg standing on it.
    grip = max(d * 2.2, n * 40.0)
    peg = _block(grip, grip, max(n * 10.0, params.layer_height * 15),
                 [_feature(how.with_(connector="pin"), (0.0, 0.0), d, depth, False, params)])
    peg.apply_translation([0.0, -(deep + grip) / 2.0 - n * 20.0, 0.0])
    return trimesh.util.concatenate([block, peg]), gaps
