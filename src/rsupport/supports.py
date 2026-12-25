"""Stage 3 — turn support points into printable support geometry.

This module owns two things: the shell primitives every part of a support is
lofted from, and :func:`build_supports`, the stage-3 entry point the CLI, the
web app and the tests all call. What gets built is planned and assembled in
:mod:`rsupport.resin`, the scaffold, or in :mod:`rsupport.tree` when
``params.support_style`` asks for trees.

The one rule everything here bends to
-------------------------------------
**Generated support geometry may never contain an overhang steeper than
``params.printable_overhang_deg``.** If our supports need supports, the
generator is broken. That single constraint decides most of the design below,
so it is worth spelling out the maths.

Take a surface of revolution whose horizontal cross-sections are circles of
radius ``r(z)`` whose centres drift sideways at rate ``m`` (mm of horizontal
travel per mm of height — a leaning strut). Its outward normal at azimuth ``u``
has a vertical component proportional to ``-(m·u + r'(z))``, so the steepest
overhang anywhere on that surface is::

    angle_below_horizontal = atan(|m| + max(r', 0))

which gives three design rules used throughout:

* A profile that **narrows going up** (``r' <= 0``) is always self-supporting.
  Hence the tip cone is wide at the bottom and thin at the top, the base is a
  disc that only ever narrows on its way up, and the "spherical" tip is a dome
  rather than a ball (a free-floating sphere's underside is a 90 degree
  overhang).
* Leaning a strut by ``t`` costs exactly ``t`` degrees of overhang budget, so
  every lean is clamped by :func:`rsupport.avoidance.strut_lean`.
* A **flat downward face is a 90 degree overhang**, always. So a shaft is built
  as one continuous stack of rings — base, join cone, shaft, all in a single
  shell — rather than as separate capped primitives stacked on top of each
  other. Where two parts genuinely do meet, the buried cap is suppressed with
  ``cap_bottom=False`` rather than left face to face with its neighbour.

The one thing that is exempt from all of it is :func:`make_joint`, the ball
dropped on a junction to give the slicer something solid to make the corner out
of. Its underside *is* a 90 degree overhang and it does not matter, because the
ball is inscribed in the pillar: there is shaft under every one of those faces,
so nothing is being asked to print in mid-air. That is the one place in this
module where "buried" is a real defence, and it holds only because the ball is
sized and centred so that it can never poke out. Everywhere else, buried
downward faces are still suppressed — a strut's end cap is buried in the same
sense and is still removed, because a strut is not guaranteed to be inside
anything.

Cross-links are the exception that proves the rule: a plain strut at angle ``a``
above horizontal has side walls overhanging by ``90 - a`` and end caps
overhanging by ``a``. Both are printable only in the band
``[90 - printable, printable]`` — with the defaults, roughly 40 to 50 degrees.
That is why links are placed at a *chosen* angle by picking the two attachment
heights, instead of just connecting two convenient points. See
``resin.link_angle``.

Nothing here casts a general ray: ``rsupport.raycast.DownRay`` only does
straight down, which is all this stage needs. A leaning strut's axis is still a
straight segment; a shaft that has had to route around the model is a polyline,
which :class:`PathXY` lofts along the same way — the maths above is unchanged,
because ``m`` is bounded per segment exactly as it is for a straight lean.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
import trimesh

from .raycast import DownRay
from .types import SupportBuild, SupportParams

__all__ = [
    "build_supports",
    "make_tip",
    "make_foot",
    "make_strut",
    "make_joint",
    "mesh_rings",
    "rings_on_axis",
    "foot_profile",
    "tip_profile",
    "LineXY",
    "PathXY",
    "overhang_angles",
]

_EPS = 1e-9
#: How far apart in z two rings that are meant to be a flat, (near-)instant
#: step must be nudged, so :func:`_dedupe_rings` treats them as two rings
#: rather than collapsing them into the wider one. Comfortably above its
#: dedupe threshold and comfortably below any dimension a slider can express.
_SHELF_STEP = 1e-7


# --------------------------------------------------------------------------- #
# primitive construction — rings in, mesh out
# --------------------------------------------------------------------------- #


def mesh_rings(
    rings: np.ndarray,
    sections: int,
    cap_bottom: bool = True,
    cap_top: bool = True,
) -> trimesh.Trimesh:
    """Loft a stack of horizontal circles into a closed shell.

    Args:
        rings: (M, 4) array of ``(x, y, z, radius)``, ordered bottom to top.
            The centres may drift in XY — that is how a leaning strut is built.
        sections: polygon sides per ring.
        cap_bottom / cap_top: close the ends with a triangle fan.
    """
    rings = np.asarray(rings, dtype=np.float64).reshape(-1, 4)
    rings = _dedupe_rings(rings)
    m = len(rings)
    if m < 2:
        return trimesh.Trimesh()

    circle = _circle(sections)
    n_v = m * sections
    verts = np.empty((n_v + int(cap_bottom) + int(cap_top), 3), dtype=np.float64)
    shell = verts[:n_v].reshape(m, sections, 3)
    shell[:, :, :2] = rings[:, None, :2] + rings[:, None, 3:] * circle
    shell[:, :, 2] = rings[:, None, 2]
    # The fans' centres, bottom first.
    if cap_bottom:
        verts[n_v] = rings[0, :3]
    if cap_top:
        verts[-1] = rings[-1, :3]

    faces = _loft_faces(m, sections, bool(cap_bottom), bool(cap_top))
    return trimesh.Trimesh(vertices=verts, faces=faces.copy(), process=False)


#: Corners a trimmed foot has for each one its shaft has. The bite the model
#: takes out of a disc is a curve, and twelve sides cannot follow one.
_FOOT_SPLIT = 4


def foot_corners(sections: int) -> tuple[np.ndarray, np.ndarray]:
    """``(points, angles)`` of a unit shaft polygon with extra corners along its sides.

    The points lie on the shaft's own flat sides, so a foot whose top ring is
    made of them meets the shaft exactly.
    """
    a = _circle(sections)
    t = np.arange(_FOOT_SPLIT)[None, :, None] / _FOOT_SPLIT
    pts = (a[:, None] * (1.0 - t) + np.roll(a, -1, axis=0)[:, None] * t).reshape(-1, 2)
    return pts, np.arctan2(pts[:, 1], pts[:, 0])


def mesh_trimmed(
    rings: np.ndarray, sections: int, foot_top: float, limits: np.ndarray
) -> trimesh.Trimesh:
    """:func:`mesh_rings`, for a shaft whose foot has had a piece cut out of it.

    Every ring up to ``foot_top`` is as wide as it asks to be or as wide as
    ``limits`` lets it be, whichever is less, corner by corner. ``limits`` is
    ``(rings in the foot, corners)``: how far out each corner may go.

    Still self-supporting. A foot only narrows on the way up, and it goes on
    doing so along every corner whatever its limit; the wall of the cut is as
    upright as the shaft is.
    """
    rings = _dedupe_rings(np.asarray(rings, dtype=np.float64).reshape(-1, 4))
    n_foot = int((rings[:, 2] <= foot_top + 1e-9).sum())
    if n_foot < 2 or n_foot == len(rings):
        raise ValueError("a trimmed foot needs a shaft standing on it")
    foot, shaft = rings[:n_foot], rings[n_foot:]
    unit, angles = foot_corners(sections)
    out = np.column_stack([np.cos(angles), np.sin(angles)])
    fine = len(unit)
    r_top = foot[-1, 3]

    verts = []
    for i, (x, y, z, r) in enumerate(foot):
        if i == n_foot - 1:
            ring = unit * r_top
        else:
            ring = out * np.maximum(np.minimum(r, limits[i]), r_top)[:, None]
        verts.append(np.column_stack([ring + (x, y), np.full(fine, z)]))
    for x, y, z, r in shaft:
        verts.append(np.column_stack([_circle(sections) * r + (x, y), np.full(sections, z)]))
    verts.append(foot[:1, :3])
    verts.append(shaft[-1:, :3])
    n_shaft = n_foot * fine
    bottom = n_shaft + len(shaft) * sections

    faces = [_loft_faces(n_foot, fine, False, False)]
    # From the foot's many corners to the shaft's few, on one flat side at a time.
    k = np.arange(fine)
    side, along = np.divmod(k, _FOOT_SPLIT)
    lo = n_shaft - fine
    ends = np.where(along < _FOOT_SPLIT // 2, side, (side + 1) % sections)
    faces.append(np.column_stack([lo + k, lo + (k + 1) % fine, n_shaft + ends]))
    s = np.arange(sections)
    faces.append(np.column_stack(
        [lo + s * _FOOT_SPLIT + _FOOT_SPLIT // 2, n_shaft + (s + 1) % sections, n_shaft + s]
    ))
    if len(shaft) > 1:
        faces.append(_loft_faces(len(shaft), sections, False, False) + n_shaft)
    faces.append(np.column_stack([np.full(fine, bottom), (k + 1) % fine, k]))
    last = bottom - sections
    faces.append(np.column_stack([np.full(sections, bottom + 1), last + s, last + (s + 1) % sections]))
    return trimesh.Trimesh(np.vstack(verts), np.vstack(faces), process=False)


# A scaffold is thousands of these lofts in a handful of shapes — every arm and
# every link is two rings of the same polygon — so the parts that depend only on
# the shape are worked out once. Both come back shared: copy before handing one
# to anything that might write to it.


@lru_cache(maxsize=16)
def _circle(sections: int) -> np.ndarray:
    ang = np.linspace(0.0, 2.0 * np.pi, sections, endpoint=False)
    return np.column_stack([np.cos(ang), np.sin(ang)])


@lru_cache(maxsize=256)
def _loft_faces(m: int, sections: int, cap_bottom: bool, cap_top: bool) -> np.ndarray:
    """The triangles of an ``m``-ring loft. See :func:`mesh_rings`."""
    k = np.arange(sections, dtype=np.intp)
    k1 = (k + 1) % sections

    faces = []
    for i in range(m - 1):
        lo = i * sections
        up = (i + 1) * sections
        faces.append(np.column_stack([lo + k, lo + k1, up + k1]))
        faces.append(np.column_stack([lo + k, up + k1, up + k]))

    centre = m * sections
    if cap_bottom:
        # Reversed winding so the fan's normal points down.
        faces.append(np.column_stack([np.full(sections, centre), k1, k]))
        centre += 1
    if cap_top:
        base = (m - 1) * sections
        faces.append(np.column_stack([np.full(sections, centre), base + k, base + k1]))
    return np.vstack(faces)


def _dedupe_rings(rings: np.ndarray) -> np.ndarray:
    """Drop rings that repeat the previous height, and force monotone z."""
    if len(rings) == 0:
        return rings
    keep = [rings[0]]
    for r in rings[1:]:
        if r[2] - keep[-1][2] <= 1e-9:
            # Same height: keep the wider one so nothing pinches shut.
            if r[3] > keep[-1][3]:
                keep[-1] = r
            continue
        keep.append(r)
    return np.asarray(keep, dtype=np.float64)


def rings_on_axis(axis_xy, profile) -> np.ndarray:
    """Attach ``(z, radius)`` pairs to an axis, giving ``(x, y, z, r)`` rings."""
    out = np.empty((len(profile), 4), dtype=np.float64)
    for i, (z, r) in enumerate(profile):
        xy = axis_xy(z)
        out[i] = (xy[0], xy[1], z, r)
    return out


class LineXY:
    """Callable ``z -> (x, y)`` along the straight line p0 -> p1."""

    __slots__ = ("p0", "p1")

    def __init__(self, p0, p1):
        self.p0 = np.asarray(p0, dtype=np.float64)
        self.p1 = np.asarray(p1, dtype=np.float64)

    def __call__(self, z: float) -> np.ndarray:
        dz = self.p1[2] - self.p0[2]
        t = 0.0 if abs(dz) <= _EPS else (z - self.p0[2]) / dz
        return self.p0[:2] + (self.p1[:2] - self.p0[:2]) * t


class PathXY:
    """Callable ``z -> (x, y)`` along a polyline that only ever rises.

    A shaft routed around the model is no longer a straight line: it steps
    sideways as it descends, so its axis is a chain of segments rather than one.
    Lofting still works the same way — :func:`rings_on_axis` only ever asks an
    axis where it is at a given height — provided the loft is given a ring at
    every vertex. Sample between two vertices and the shell cuts the corner,
    which on a path that exists precisely to dodge the model means cutting
    through it. :meth:`heights` is what the caller merges into its profile.
    """

    __slots__ = ("pts",)

    def __init__(self, pts):
        pts = np.atleast_2d(np.asarray(pts, dtype=np.float64))
        if pts.shape[1] != 3:
            raise ValueError(f"expected (N,3) path points, got {pts.shape}")
        order = np.argsort(pts[:, 2], kind="stable")
        self.pts = pts[order]

    def heights(self) -> np.ndarray:
        return self.pts[:, 2]

    def __call__(self, z: float) -> np.ndarray:
        zs = self.pts[:, 2]
        z = float(z)
        if len(zs) == 1 or z <= zs[0]:
            return self.pts[0, :2]
        if z >= zs[-1]:
            return self.pts[-1, :2]
        i = int(np.searchsorted(zs, z, side="right")) - 1
        i = min(max(i, 0), len(zs) - 2)
        dz = zs[i + 1] - zs[i]
        t = 0.0 if dz <= _EPS else (z - zs[i]) / dz
        return self.pts[i, :2] + (self.pts[i + 1, :2] - self.pts[i, :2]) * t


# --------------------------------------------------------------------------- #
# profiles
# --------------------------------------------------------------------------- #


def foot_profile(
    z0: float,
    disc_height: float,
    r_bottom: float,
    r_top: float,
    cone_height: float = 0.0,
    cone_diameter: float = 0.0,
):
    """The base: a straight-walled disc on the plate, then the join cone up to
    the shaft. Two independent parts, not one shape derived from the other.

    The disc is the part that does the sticking. A base that starts at
    ``r_bottom`` and immediately tapers away has its full width for one layer
    only, so what actually grips the glass is a ring of extrusion; holding the
    width for a real distance gives a solid puck instead. It also makes the
    footprints of neighbouring supports *overlap* — with a lifted model there is
    a shaft roughly every ``support_spacing``, and their bases merge into a
    continuous raft that is far harder to knock off the plate than any number of
    separate feet.

    The join cone above it narrows going up, so like every profile here it is
    self-supporting (``r' <= 0`` — see the module docstring). It is sized by
    ``cone_height``/``cone_diameter`` on their own terms, not as a fraction of
    the disc: widening the disc for more bed adhesion must not puff the cone
    out with it, and the cone still has to appear even where the disc has been
    turned off entirely (``disc_height=0``). It is clamped no wider than
    whatever it sits on, though — any wider and it would flare outward on its
    way up, which is an overhang.

    Degenerate cases collapse gracefully: a base no wider than the shaft is a
    stub of shaft, a zero-height disc is nothing at all, and a zero-size cone
    just leaves the disc to jump straight to the shaft's own width.
    """
    r_top = float(r_top)
    r_bottom = max(float(r_bottom), r_top)
    disc_height = max(0.0, float(disc_height))
    cone_height = max(0.0, float(cone_height))
    have_disc = disc_height > _EPS

    cone_r = max(float(cone_diameter) * 0.5, r_top)
    if have_disc:
        # Only constrained by what it is actually standing on. Without a disc
        # the cone answers to nobody but its own slider — r_bottom is the disc's target width,
        # not a ceiling on a part that is not there.
        cone_r = min(cone_r, r_bottom)
    have_cone = cone_height > _EPS and cone_r > r_top + _EPS

    if not have_disc and not have_cone:
        return [(z0, r_top)]

    profile: list[tuple[float, float]] = []
    z = float(z0)
    if have_disc:
        profile.append((z, r_bottom))
        z += disc_height
        profile.append((z, r_bottom))
        if have_cone and cone_r < r_bottom - _EPS:
            # The cone starts narrower than the disc it stands on: a flat
            # shoulder, nudged apart in z so it survives as a real step rather
            # than the two rings landing on top of each other.
            z += _SHELF_STEP
            profile.append((z, cone_r))
    else:
        profile.append((z, cone_r if have_cone else r_top))

    if have_cone:
        z += cone_height
        profile.append((z, r_top))
    elif have_disc and r_bottom > r_top + _EPS:
        # No cone at all: still have to reach the shaft's own width somehow,
        # so the disc's top steps straight down to it.
        z += _SHELF_STEP
        profile.append((z, r_top))
    return profile


def tip_profile(contact_z: float, tip_len: float, params: SupportParams, base_r: float):
    """The contact taper, narrowing as it rises, sunk into the model at the top."""
    tip_r = params.tip_diameter * 0.5
    pen = params.tip_penetration
    z0 = contact_z - tip_len
    profile = [(z0, base_r)]

    if params.tip_style == "spherical":
        # A ball tip, but only its upper half is emitted as geometry: the lower
        # hemisphere of a real sphere overhangs at 90 degrees, so it is replaced
        # by the taper that runs up to the ball's equator. What prints is a
        # ball-nose of diameter tip_diameter that touches at a point.
        r = tip_r
        z_eq = contact_z + pen - r
        if z_eq <= z0 + tip_len * 0.25:
            z_eq = z0 + tip_len * 0.5
        profile.append((z_eq, r))
        for deg in (30.0, 55.0, 75.0, 85.0):
            phi = math.radians(deg)
            profile.append((z_eq + r * math.sin(phi), r * math.cos(phi)))
    else:
        profile.append((contact_z, tip_r))
        profile.append((contact_z + pen, tip_r))
    return profile


# --------------------------------------------------------------------------- #
# public builders
# --------------------------------------------------------------------------- #


def make_tip(
    contact,
    params: SupportParams,
    base=None,
    base_diameter: float | None = None,
    sections: int | None = None,
) -> trimesh.Trimesh:
    """The bit that touches the model: a taper from the arm it grows out of up
    to ``params.tip_diameter``, sunk ``params.tip_penetration`` into the surface.

    Args:
        contact: (3,) point on the model surface.
        base: (3,) bottom of the taper. Defaults to ``params.tip_length``
            straight below the contact. A different XY makes the tip lean.
        base_diameter: width where the taper starts. Defaults to the shaft.
    """
    contact = np.asarray(contact, dtype=np.float64)
    sections = sections or params.ring_sections
    if base is None:
        base = contact - np.array([0.0, 0.0, params.tip_length])
    base = np.asarray(base, dtype=np.float64)

    tip_len = float(contact[2] - base[2])
    if tip_len <= _EPS:
        return trimesh.Trimesh()
    if base_diameter is None:
        base_diameter = params.shaft_lower_diameter
    axis = LineXY(base, contact + np.array([0.0, 0.0, params.tip_penetration]))
    profile = tip_profile(float(contact[2]), tip_len, params, float(base_diameter) * 0.5)
    return mesh_rings(rings_on_axis(axis, profile), sections)


def make_foot(
    base,
    params: SupportParams,
    top=None,
    sections: int | None = None,
) -> trimesh.Trimesh:
    """Bed adhesion. A bare shaft will not stay stuck to the plate, so a plate
    landing gets a ``params.foot_diameter`` disc, ``params.foot_height`` tall,
    then the join cone — ``params.join_cone_diameter``/``params.join_cone_height``
    — up to the shaft. See :func:`foot_profile`.
    """
    base = np.asarray(base, dtype=np.float64)
    sections = sections or params.ring_sections
    r_bottom = params.foot_diameter * 0.5
    r_top = params.shaft_lower_diameter * 0.5
    if top is None:
        top = base + np.array([0.0, 0.0, params.base_height])
    top = np.asarray(top, dtype=np.float64)
    height = float(top[2] - base[2])
    if height <= _EPS:
        return trimesh.Trimesh()
    # The disc has first claim on whatever height is available, same as it
    # always has; the cone gets what is left.
    disc_height = min(params.foot_height, height)
    cone_height = min(params.join_cone_height, max(0.0, height - disc_height))
    axis = LineXY(base, top)
    profile = foot_profile(
        float(base[2]), disc_height, r_bottom, r_top, cone_height, params.join_cone_diameter
    )
    return mesh_rings(rings_on_axis(axis, profile), sections)


def make_strut(
    a,
    b,
    params: SupportParams,
    radius: float | None = None,
    cap_bottom: bool = True,
    cap_top: bool = True,
    sections: int | None = None,
) -> trimesh.Trimesh:
    """A straight strut with horizontal cross-sections — arm, shaft or link.

    Sheared rather than rotated, so the end caps stay flat and horizontal. A
    rotated cap would be an overhang of ``90 - tilt``. Suppress a cap where the
    strut is buried in what it joins, rather than leaving two caps face to face:
    a flat downward face is a 90 degree overhang however deeply it is buried.
    """
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    lo, hi = (a, b) if a[2] <= b[2] else (b, a)
    if hi[2] - lo[2] <= _EPS:
        return trimesh.Trimesh()
    r = params.arm_diameter * 0.5 if radius is None else float(radius)
    axis = LineXY(lo, hi)
    profile = [(float(lo[2]), r), (float(hi[2]), r)]
    return mesh_rings(
        rings_on_axis(axis, profile), sections or params.ring_sections, cap_bottom, cap_top
    )


def make_joint(
    centre,
    radius: float,
    subdivisions: int = 1,
) -> trimesh.Trimesh:
    """A ball buried at a junction, so the corner there is a solid, not a seam.

    Struts are lofted with their buried ends left open (``cap_bottom=False``),
    which is right for the printed result — a flat downward face is a 90 degree
    overhang however deeply it is buried — but it means the exported STL is a
    soup of shells that only *overlap* where an arm or a cross-link meets a
    pillar. Slicers have to reconcile that themselves, and where two tubes cross
    at a shallow angle the intersection is a wedge of near-degenerate slivers.
    That is what shows up downstream as holes at the joints. Dropping a closed
    ball on the junction point gives the corner unambiguous solid to be made of.

    The ball is sized to the **pillar** and centred on its axis, so it is
    inscribed in the shaft rather than bulging out of it: it adds no silhouette
    the shaft did not already have, and it cannot introduce an overhang, because
    everything below its equator has pillar underneath it. See
    :func:`rsupport.resin._joint_radius`.

    An icosphere rather than a stack of rings — the rest of this module lofts
    horizontal cross-sections because their *profile* has to be controlled, and
    a sphere has no profile to argue about. What matters here is that every
    triangle is well shaped, which is exactly what a ring stack fails at as it
    closes on a pole.
    """
    radius = float(radius)
    if radius <= _EPS:
        return trimesh.Trimesh()
    vertices, faces = _icosphere(subdivisions)
    return trimesh.Trimesh(
        vertices=vertices * radius + np.asarray(centre, dtype=np.float64),
        faces=faces.copy(),
        process=False,
    )


@lru_cache(maxsize=8)
def _icosphere(subdivisions: int) -> tuple[np.ndarray, np.ndarray]:
    """The unit ball every joint is a scaled copy of.

    There is one at each end of every link and at the foot of every arm, and
    subdividing an icosahedron afresh for each was the largest single cost of
    lofting a scaffold.
    """
    ball = trimesh.creation.icosphere(subdivisions=subdivisions, radius=1.0)
    return np.array(ball.vertices), np.array(ball.faces)


# --------------------------------------------------------------------------- #
# stage-3 entry point
# --------------------------------------------------------------------------- #


def build_supports(
    mesh,
    points,
    params: SupportParams | None = None,
    ray: DownRay | None = None,
) -> SupportBuild:
    """Turn a list of SupportPoint into printable support geometry.

    Returns SupportBuild (see types.py) with the supports-only mesh — the model
    is never touched, so the caller can export the two separately or concatenate
    them. Nothing about the input point list is cached, which is the point: the
    browser UI deletes and adds points and re-runs only this stage.

    Args:
        mesh: the oriented model, already sitting on z=0.
        points: list[SupportPoint] from stage 2, or an edited version of it.
        params: SupportParams; defaults to the built-in set.
        ray: a DownRay already built over ``mesh``. Pass it in when re-running
            this stage repeatedly — building the grid is the expensive part.
    """
    params = params or SupportParams()
    points = list(points)
    if not points:
        return SupportBuild(mesh=trimesh.Trimesh(), n_points=0)

    if ray is None:
        ray = DownRay(mesh)

    # Imported here rather than at module scope: resin.py lofts its geometry
    # from the primitives above, so a top-level import would be circular.
    if params.support_style == "tree":
        from .tree import build_tree

        return build_tree(mesh, points, params, ray=ray)

    from .resin import build_resin

    return build_resin(mesh, points, params, ray=ray)


# --------------------------------------------------------------------------- #
# invariant helper — shared by the tests and the CLI
# --------------------------------------------------------------------------- #


def overhang_angles(mesh) -> np.ndarray:
    """Per-face angle below horizontal, in degrees.

    0 for a vertical wall, 90 for a flat downward face, negative for anything
    facing upward. This is the quantity ``printable_overhang_deg`` caps.
    """
    if mesh is None or len(getattr(mesh, "faces", ())) == 0:
        return np.zeros(0)
    nz = np.clip(np.asarray(mesh.face_normals)[:, 2], -1.0, 1.0)
    return np.degrees(np.arcsin(-nz))
