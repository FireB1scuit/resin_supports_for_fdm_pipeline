"""Bend, twist and stretch a limb of a model that was never rigged.

A joint is a ring round a limb (:func:`rsupport.sections.limb_at`) and a band
either side of it. Everything past the band moves as one rigid piece, so a hand
and whatever it is holding keep their shape; everything before it stays put; and
the band between takes up the difference, a little more at each step along it.

That is all a *weight* is here: 0 where nothing moves, 1 where everything does.
Each vertex is turned by its weight's share of the angle, about one pivot. Sharing
out the *angle* rather than blending two finished positions is what stops a
twisted arm pinching to a point like a sweet wrapper.

What decides the weight is how far along the limb a vertex is, but only where it
belongs to this limb: a fist folded back level with the shoulder is past the
joint, not halfway through it. Connectivity settles that, the same way it does
for a cut (:func:`rsupport.cutting.split_limb`).

The viewer previews a drag by running :func:`deform`'s arithmetic itself, on the
weights it was sent. ``static/pose.js`` is that second copy, and
``tests/test_posing.py`` holds the two to the same numbers. Change both.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from . import meshops, sections
from .cutting import CutError, split_limb
from .raycast import DownRay

__all__ = ["PoseError", "Rig", "rig_limb", "deform", "carry_section"]


class PoseError(ValueError):
    """This limb cannot be posed, in words a person can act on."""


@dataclass
class Rig:
    """One joint, ready to move. The mesh in it is still in its old pose."""

    mesh: trimesh.Trimesh
    #: Per vertex, 0 (stays) to 1 (moves with the limb).
    weight: np.ndarray
    centre: np.ndarray
    #: Rows: the axis that raises, the axis that swings, and along the limb.
    axes: np.ndarray
    reach: float
    #: Length of the band the bend is spread over.
    soft: float
    #: Outline of the joint, for the viewer.
    loops: list[np.ndarray] = field(default_factory=list)
    #: True where the limb runs up and down, so "raise" means nothing and the
    #: first axis leans it forward instead.
    upright: bool = False

    @property
    def sharpest(self) -> float:
        """Degrees of bend before the inside of the joint folds over itself."""
        return math.degrees(self.soft / (1.5 * max(self.reach, 1e-9)))

    @property
    def shortest(self) -> float:
        """Most a limb can be shortened, as a negative stretch in mm."""
        return -0.6 * self.soft


# --------------------------------------------------------------------------- #
# building the rig
# --------------------------------------------------------------------------- #


def rig_limb(
    mesh: trimesh.Trimesh,
    section: sections.Section,
    soft: float | None = None,
    up=(0.0, 0.0, 1.0),
    front=(0.0, -1.0, 0.0),
    flip: bool = False,
) -> Rig:
    """Rig the limb that ``section`` goes round.

    The limb is the smaller side unless ``flip`` asks for the other. The mesh
    that comes back is the same shape with more triangles in the band, because a
    cylinder made of long thin ones has nowhere to bend.
    """
    reach = max(section.reach, 1e-6)
    soft = float(soft) if soft else reach * 2.0
    soft = min(max(soft, reach * 0.5), reach * 12.0)

    parted = []
    refused: CutError | None = None
    for sign in (1.0, -1.0):
        try:
            parted.append(_part(mesh, section.centre, section.normal * sign, reach, soft))
        except CutError as exc:
            refused = exc
    if not parted:
        raise PoseError(
            "that part is joined to the rest at both ends, so there is nothing to swing. "
            "Pick a spot nearer a free end, or cut it loose first"
        ) from refused
    parted.sort(key=lambda p: p["limb_area"])
    pick = parted[-1] if flip else parted[0]

    v, f, n = pick["v"], pick["f"], pick["normal"]
    up, front = np.asarray(up, dtype=np.float64), np.asarray(front, dtype=np.float64)
    upright = abs(float(n @ up)) > 0.8
    toward = front if upright else up
    raise_axis = np.cross(n, toward)
    raise_axis /= np.linalg.norm(raise_axis)
    axes = np.vstack([raise_axis, np.cross(n, raise_axis), n])

    weight = _weights(v, f, pick["is_limb"], pick["lip"], section.centre, n, reach, soft)
    return Rig(
        mesh=trimesh.Trimesh(v, f, process=False),
        weight=weight,
        centre=np.asarray(section.centre, dtype=np.float64),
        axes=axes,
        reach=reach,
        soft=soft,
        loops=section.loops,
        upright=upright,
    )


def _part(mesh, centre, normal, reach: float, soft: float) -> dict:
    """Refine the band, find the ring in it, and say which faces are past it."""
    axes = meshops.frame(normal)
    v = (np.asarray(mesh.vertices, dtype=np.float64) - centre) @ axes.T
    f = np.asarray(mesh.faces, dtype=np.int64)
    half = soft * 0.5

    def near(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        d = b[:, :2] - a[:, :2]
        t = np.clip(-(a[:, :2] * d).sum(1) / np.maximum((d * d).sum(1), 1e-18), 0, 1)
        close = np.linalg.norm(a[:, :2] + d * t[:, None], axis=1) < reach + half
        return close & (np.minimum(a[:, 2], b[:, 2]) < half) & (np.maximum(a[:, 2], b[:, 2]) > -half)

    v, f = meshops.refine(v, f, near, min(soft / 9.0, reach * 0.4))
    nudge = sections.off_vertices(v[:, 2], float(mesh.scale))
    v, f, above, on_cut = meshops.split_level_set(v, f, lambda p: p[:, 2] - nudge)

    loops, _ = meshops.trace_loops(f[above], on_cut)
    shell_of = np.zeros(len(v), dtype=np.int64)
    shell_of[f] = meshops.shells_of(f, len(v))[:, None]
    groups = sections.group_loops(loops, [int(shell_of[q[0]]) for q in loops], v[:, :2])
    if not groups:
        raise CutError("nothing to pose there")
    lip = np.unique(np.concatenate(sections.nearest_group(groups, v[:, :2]).rings))

    # Parted only to ask which side is which; the mesh handed back is whole.
    twin = np.arange(len(v))
    twin[lip] = len(v) + np.arange(len(lip))
    is_limb, _ = split_limb(np.vstack([v, v[lip]]), np.where(above[:, None], f, twin[f]), lip, twin[lip])
    tri = v[f[is_limb]]
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()
    return {
        "v": v @ axes + centre, "f": f, "normal": axes[2], "is_limb": is_limb,
        "lip": lip, "limb_area": float(area),
    }


def _weights(v, f, is_limb, lip, centre, n, reach: float, soft: float) -> np.ndarray:
    rel = v - centre
    s = rel @ n
    rho = np.linalg.norm(rel - s[:, None] * n, axis=1)
    half = soft * 0.5
    ramp = meshops.smoothstep(0.5 + s / soft)
    # The band dies away sideways too, on both sides. Across a shoulder it would
    # otherwise take in the whole flank of the torso one way, and the other way a
    # hand folded back level with the joint, and neither is what is being bent.
    fade = 1.0 - meshops.smoothstep((rho - reach * 1.05) / half)

    limb = np.zeros(len(v), dtype=bool)
    limb[f[is_limb]] = True
    body = np.zeros(len(v), dtype=bool)
    body[f[~is_limb]] = True

    out = np.where(limb, 1.0, 0.0)
    for side, in_band, value in (
        (limb, s < half, 1.0 - (1.0 - ramp) * fade),
        (body & ~limb, s > -half, ramp * fade),
    ):
        band = side & in_band
        band[lip] = True
        near = _reached_from(lip, band, f, len(v))
        # A separate shell has no edge to be reached by, so it goes by where it
        # is: a rivet on the band rides the band.
        loose = band & ~near & ~_same_shell(lip, f, len(v)) & (rho < reach * 1.5)
        loose &= (s >= 0) if side is limb else (s <= 0)
        use = near | loose
        out[use] = value[use]
    out[lip] = ramp[lip]
    return out


def _reached_from(seed: np.ndarray, allowed: np.ndarray, f: np.ndarray, n: int) -> np.ndarray:
    """Vertices joined to ``seed`` by edges that stay inside ``allowed``."""
    e = f[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    e = e[allowed[e].all(axis=1)]
    links = coo_matrix((np.ones(len(e), dtype=bool), (e[:, 0], e[:, 1])), shape=(n, n))
    _, label = connected_components(links, directed=False)
    return allowed & np.isin(label, np.unique(label[seed]))


def _same_shell(seed: np.ndarray, f: np.ndarray, n: int) -> np.ndarray:
    return _reached_from(seed, np.ones(n, dtype=bool), f, n)


# --------------------------------------------------------------------------- #
# moving it
# --------------------------------------------------------------------------- #


def _turn(p: np.ndarray, axis: np.ndarray, angle: np.ndarray) -> np.ndarray:
    """Rotate each row of ``p`` about ``axis`` by its own angle."""
    c, s = np.cos(angle)[:, None], np.sin(angle)[:, None]
    along = (p @ axis)[:, None] * axis
    return p * c + np.cross(axis, p) * s + along * (1.0 - c)


def deform(
    rig: Rig, lift: float = 0.0, swing: float = 0.0, twist: float = 0.0, stretch: float = 0.0
) -> tuple[trimesh.Trimesh, list[str]]:
    """The model with this joint moved. Degrees, and mm for ``stretch``.

    Always from the pose the rig was built in, so the four numbers are where the
    joint *is* and setting them back to zero undoes it.
    """
    warnings: list[str] = []
    if stretch < rig.shortest:
        stretch = rig.shortest
        warnings.append(f"the limb was shortened by {-stretch:.1f} mm; any more would fold the joint")

    w = rig.weight
    move = w > 0.0
    p = np.asarray(rig.mesh.vertices, dtype=np.float64).copy()
    q = p[move] - rig.centre
    w = w[move]
    n = rig.axes[2]
    q = q + n * (stretch * w)[:, None]
    if twist:
        q = _turn(q, n, math.radians(twist) * w)
    bend = math.hypot(lift, swing)
    if bend:
        axis = (rig.axes[0] * lift + rig.axes[1] * swing) / bend
        q = _turn(q, axis, math.radians(bend) * w)
    p[move] = q + rig.centre
    out = trimesh.Trimesh(p, rig.mesh.faces, process=False)

    if bend > rig.sharpest + 0.5:
        warnings.append(
            f"past about {rig.sharpest:.0f}° the inside of this joint folds over itself. "
            "Raise Softness to spread the bend"
        )
    if (bend or twist or stretch) and _runs_into_itself(rig, out):
        warnings.append("the limb now runs into the rest of the model")
    return out, warnings


def carry_section(
    rig: Rig, section: sections.Section, lift: float = 0.0, swing: float = 0.0,
    twist: float = 0.0, stretch: float = 0.0,
) -> sections.Section:
    """Where ``section`` is once the joint has been moved by :func:`deform`.

    The ring sits in the middle of the band, where everything is moved by half
    the joint's turn, so it comes out on the plane that halves the bend. That is
    the plane to hold the *other* side from: the joint is kept as it was posed,
    and what moves next is the part that stood still.
    """
    stretch = max(float(stretch), rig.shortest)
    n = rig.axes[2]
    bend = math.hypot(lift, swing)
    axis = (rig.axes[0] * lift + rig.axes[1] * swing) / bend if bend else None

    def move(p: np.ndarray) -> np.ndarray:
        q = np.atleast_2d(np.asarray(p, dtype=np.float64)) - rig.centre
        half = np.full(len(q), 0.5)
        q = q + n * (stretch * 0.5)
        if twist:
            q = _turn(q, n, math.radians(twist) * half)
        if axis is not None:
            q = _turn(q, axis, math.radians(bend) * half)
        return q + rig.centre

    normal = np.asarray(section.normal, dtype=np.float64)
    if axis is not None:
        normal = _turn(normal[None], axis, np.array([math.radians(bend) * 0.5]))[0]
    return dataclasses.replace(
        section,
        centre=move(section.centre)[0],
        normal=normal / np.linalg.norm(normal),
        loops=[move(loop) for loop in section.loops],
    )


def _runs_into_itself(rig: Rig, posed: trimesh.Trimesh) -> bool:
    """Has part of the limb gone inside what it did not use to be inside?"""
    moved = np.flatnonzero(rig.weight >= 1.0)
    if not len(moved):
        return False
    moved = moved[:: max(1, len(moved) // 1500)]
    still = (rig.weight[rig.mesh.faces] <= 0.0).all(axis=1)
    if not still.any():
        return False

    class _Rest:
        triangles = np.asarray(rig.mesh.vertices)[rig.mesh.faces[still]]

    ray = DownRay(_Rest)
    lo, hi = _Rest.triangles.reshape(-1, 3).min(0), _Rest.triangles.reshape(-1, 3).max(0)

    def count(v: np.ndarray) -> int:
        p = v[moved]
        p = p[((p > lo) & (p < hi)).all(axis=1)]
        if not len(p):
            return 0
        # The rest is open where the limb came off, and a column through the
        # opening counts one wall short. Asking twice, a little apart, only
        # believes what both agree on.
        shift = np.array([1.7e-2, 1.3e-2, 0.0]) * rig.reach
        return int((ray.inside(p) & ray.inside(p + shift)).sum())

    before, after = count(np.asarray(rig.mesh.vertices)), count(np.asarray(posed.vertices))
    return after - before > max(3, len(moved) * 0.01)
