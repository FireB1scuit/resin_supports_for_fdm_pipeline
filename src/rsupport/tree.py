"""Stage 3, tree style: branches that join on the way down.

The other support structure (:mod:`rsupport.resin` is the default). The top is
the same: a resin tip on every contact, sized and aimed by the same code, so it
snaps off leaving the same dot. What differs is everything under it. Where the
scaffold keeps every shaft thin and ties them to each other, a tree brings its
branches together, and what stands on the plate is a few trunks instead of a
forest of pillars. Less to print and less to cut away, against a scaffold that
is stiffer and holds a flat underside more evenly::

    contact ── tip ── branch ──┐
    contact ── tip ── branch ──┴─ trunk ── base

How a branch gets down
----------------------
All of them descend together, a collision layer at a time, and each one looks
for the nearest branch worth joining and leans towards it. Where it may actually
step is read out of the same reachability sweep the scaffold's shafts use
(:mod:`rsupport.avoidance`), and only ever out of that, so the two guarantees
come with it: nothing enters the model, and nothing is left without a way to the
plate.

Three rules keep it printable, and they are structural rather than checked
afterwards:

* **A branch never leans further than the printable limit**, because a step is
  never longer than the sweep's own.
* **A branch never gets wider going up.** Lean and flare are spent from one
  budget (see :mod:`rsupport.supports`), and lean has all of it.
* **A joint is one loft carrying on and another ending inside it.** The fatter
  of the two is the trunk. The other stops on the trunk's axis, where the trunk
  is wide enough to swallow its end whole (:func:`_joined_radius`), so there is
  no flat underside showing and no open edge: the export is closed shells.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field as dc_field

import numpy as np
import trimesh

from .avoidance import AvoidanceField
from .raycast import DownRay
from .resin import (
    Shaft,
    _elbow,
    _foot_radius,
    _gather,
    _make_shaft,
    _rings_at_every_bend,
    _shaft_meshes,
    _strut_clear,
    dropped_warnings,
)
from .supports import LineXY, PathXY, foot_profile, make_joint, mesh_rings, rings_on_axis, tip_profile
from .types import SupportBuild, SupportParams, SupportPoint

__all__ = ["build_tree", "Branch"]

_EPS = 1e-9

#: Radius gained per mm of branch. A tall lone branch has nothing bracing it, so
#: it gets its stiffness from being thicker at the bottom.
_TAPER = 1.0 / 40.0

#: How branches add up. Two equal ones make a trunk 2^(1/this) times as wide.
#: 2 would keep the area, 3 is what blood vessels do. Between them the trunk is
#: just wide enough to swallow the end of an equal branch at the default lean.
_JOIN_POWER = 2.5

#: Layers of getting nowhere before a branch stops trying to reach another.
_PATIENCE = 6


@dataclass
class Branch:
    """One contact's way down, until it reaches the plate or ends in another."""

    point: SupportPoint
    elbow: np.ndarray
    lean_idx: int
    #: ``(x, y, z, radius)`` from the elbow down.
    rows: list[tuple[float, float, float, float]]
    #: Elbow height of every contact this one now carries.
    carries: list[float]
    #: What it ended in, or None for the plate.
    into: Branch | None = None
    joins: list[Branch] = dc_field(default_factory=list)
    #: Height of the last branch to join it.
    joined_at: float = math.inf
    tried: dict[int, list] = dc_field(default_factory=dict)

    @property
    def at(self) -> np.ndarray:
        return np.array(self.rows[-1][:2])

    @property
    def z(self) -> float:
        return self.rows[-1][2]

    @property
    def radius(self) -> float:
        return self.rows[-1][3]

    def path(self) -> np.ndarray:
        """The axis bottom to top, as ``(x, y, z, radius)`` rows."""
        return np.asarray(self.rows[::-1], dtype=np.float64)


def build_tree(
    mesh,
    points,
    params: SupportParams | None = None,
    ray: DownRay | None = None,
    field: AvoidanceField | None = None,
) -> SupportBuild:
    """Build tree supports under `points`."""
    params = params or SupportParams()
    points = list(points)
    if not points:
        return SupportBuild(mesh=trimesh.Trimesh(), n_points=0)
    # The field samples radii up to `max_strut_diameter` and judges anything
    # fatter as if it were that, so a trunk may not outgrow it.
    if params.trunk_diameter > params.max_strut_diameter:
        params = params.with_(max_strut_diameter=params.trunk_diameter)

    ray = ray or DownRay(mesh)
    top_z = max(float(p.position[2]) for p in points)
    field = field or AvoidanceField(mesh, params, top_z=top_z)

    branches, props, dropped, n_unreachable = _start(field, ray, points, params)
    lost = _descend(field, branches, params)
    if lost:
        gone = {id(b) for b in lost}
        dropped += [b.point for b in lost]
        branches = [b for b in branches if id(b) not in gone]

    joints: list[tuple[float, float, float, float]] = []
    parts = [_branch_mesh(b, field, params, joints) for b in branches]
    for shaft in props:
        parts.extend(_shaft_meshes(shaft, field, params, joints))
    parts.extend(make_joint((x, y, z), r) for x, y, z, r in joints)

    warnings = dropped_warnings(n_unreachable, len(dropped) - n_unreachable, params)
    if props:
        warnings.append(
            f"{len(props)} support(s) stand on the model; the plate was not reachable from there. "
            "They end in a tip, so they still snap off"
        )
    return SupportBuild(
        mesh=_gather([m for m in parts if m is not None and len(m.faces)]),
        n_points=len(branches) + len(props),
        n_trunks=sum(1 for b in branches if b.into is None),
        dropped=dropped,
        warnings=warnings,
        joints=np.asarray(joints, dtype=np.float64).reshape(-1, 4),
    )


# --------------------------------------------------------------------------- #
# getting off the model
# --------------------------------------------------------------------------- #


def _start(field: AvoidanceField, ray: DownRay, points, params: SupportParams):
    """A branch for every contact that can have one, as far as open air."""
    branches: list[Branch] = []
    props: list[Shaft] = []
    unreachable: list[SupportPoint] = []
    stranded: list[SupportPoint] = []
    for pt in points:
        elbow = _elbow(pt, params, ray)
        if elbow is None:
            unreachable.append(pt)
            continue
        found = _way_out(field, ray, elbow, params)
        if found is not None:
            lean_idx, at = found
            r = params.arm_diameter * 0.5
            branches.append(
                Branch(
                    point=pt,
                    elbow=elbow,
                    lean_idx=lean_idx,
                    rows=[(*elbow, r), (*at, r)],
                    carries=[float(elbow[2])],
                )
            )
            continue
        # The same last resort the scaffold has, and only when it is asked for.
        prop = None if params.plate_only else _make_shaft(field, ray, [pt], elbow[None], params)
        if prop is None:
            stranded.append(pt)
        else:
            props.append(prop)
    return branches, props, unreachable + stranded, len(unreachable)


def _way_out(field: AvoidanceField, ray: DownRay, elbow: np.ndarray, params: SupportParams):
    """First place below `elbow` that has a route to the plate: ``(lean_idx, xyz)``.

    A tip ends close to the surface it came off, which is often nearer than the
    clearance a strut has to keep, so the first stretch is placed by geometry and
    asked about, exactly as one of the scaffold's arms is.
    """
    r = params.arm_diameter * 0.5
    bucket = field.bucket(r)
    top = field.layer_of(elbow[2])
    while top >= 0 and field.heights[top] > elbow[2] - _EPS:
        top -= 1
    furthest = int(math.ceil((params.tip_length + 2.0 * params.support_spacing) / field.pitch))
    # Places to try, nearest first, as shares of how far it could lean by there.
    turn = np.linspace(0.0, 2.0 * math.pi, 16, endpoint=False)
    around = np.column_stack([np.cos(turn), np.sin(turn)])
    tries = np.vstack([[[0.0, 0.0]]] + [around * share for share in (0.2, 0.4, 0.6, 0.8, 1.0)])
    for lean_idx, lean in enumerate(field.leans):
        slope = math.tan(math.radians(float(lean)))
        for layer in range(top, max(top - furthest, -1), -1):
            region = field.reach(bucket, layer, lean_idx)
            if region is None or region.is_empty:
                continue
            z = float(field.heights[layer])
            spots = elbow[:2] + tries * ((elbow[2] - z) * slope)
            open_air = np.flatnonzero(region.contains_xy(spots[:, 0], spots[:, 1]))
            if not len(open_air):
                continue
            spot = np.array([*spots[open_air[0]], z])
            if _strut_clear(field, ray, spot, elbow, r, params):
                return lean_idx, spot
    return None


# --------------------------------------------------------------------------- #
# the descent
# --------------------------------------------------------------------------- #


def _descend(field: AvoidanceField, branches: list[Branch], params: SupportParams) -> list[Branch]:
    """Take every branch down to the plate, joining them on the way.

    Returns the ones that could not get there. The sweep makes that impossible
    but for the rounding in its own outlines, so it is a handful in a blue moon.
    """
    waiting: dict[int, list[Branch]] = {}
    for b in branches:
        waiting.setdefault(field.layer_of(b.z), []).append(b)
    if not waiting:
        return []
    # Below this a joint would be inside the base, where the discs have already
    # done the joining.
    floor = int(math.ceil(params.base_height / field.pitch))

    active: list[Branch] = []
    lost: list[Branch] = []
    for layer in range(max(waiting), 0, -1):
        active += waiting.get(layer, [])
        z = float(field.heights[layer - 1])
        partner = _pair_up(field, active, layer, floor, params)

        done: set[int] = set()
        for i, j in partner.items():
            if partner.get(j) != i or i > j or layer - 1 < floor:
                continue
            if _join(field, active[i], active[j], layer - 1, z, params):
                done.update((i, j))

        for i, b in enumerate(active):
            if i in done:
                continue
            j = partner.get(i)
            if not _step(field, b, None if j is None else active[j], layer - 1, z, params):
                lost.append(b)
        gone = {id(b) for b in lost}
        active = [b for b in active if b.into is None and id(b) not in gone]

    # A trunk that failed takes what it was carrying with it.
    out, stack = [], lost
    while stack:
        b = stack.pop()
        out.append(b)
        stack.extend(b.joins)
    return out


def _spread(params: SupportParams) -> float:
    """How far apart two branches may be and still make for each other.

    The same dial that decides how far a scaffold's arms reach to share a shaft:
    0 gives every contact a trunk of its own.
    """
    strength = float(np.clip(params.parenting, 0.0, 1.0))
    if strength <= 0.0:
        return 0.0
    return params.tip_length + strength * 5.0 * params.support_spacing


def _pair_up(field, active: list[Branch], layer: int, floor: int, params) -> dict[int, int]:
    """Which branch each one should head for, if any.

    The nearest that it could actually meet before the base. The lighter of the
    two does most of the travelling, so a trunk carrying a dozen stays nearly
    upright while a twig comes over to it.
    """
    spread = _spread(params)
    n = len(active)
    if n < 2 or spread <= 0.0 or layer <= floor:
        return {}
    at = np.array([b.rows[-1][:2] for b in active])
    r = np.array([b.radius for b in active])
    weight = np.array([len(b.carries) for b in active], dtype=np.float64)
    step = np.array([field.max_move_at(b.lean_idx) for b in active])
    cos = np.cos(np.radians([float(field.leans[b.lean_idx]) for b in active]))

    gap = np.linalg.norm(at[:, None] - at[None], axis=2)
    total = weight[:, None] + weight[None]
    closing = (
        step[:, None] * np.minimum(1.0, 2.0 * weight[None] / total)
        + step[None] * np.minimum(1.0, 2.0 * weight[:, None] / total)
    )
    ok = (gap <= spread) & (gap <= closing * 0.9 * (layer - floor))
    # Two that are both near full size cannot swallow each other.
    thin = np.minimum(r[:, None], r[None])
    ok &= thin / np.minimum(cos[:, None], cos[None]) <= params.trunk_diameter * 0.5
    np.fill_diagonal(ok, False)
    for i, b in enumerate(active):
        for j in range(n):
            if ok[i, j] and b.tried.get(id(active[j]), (0, 0))[0] >= _PATIENCE:
                ok[i, j] = ok[j, i] = False

    gap = np.where(ok, gap, np.inf)
    nearest = gap.argmin(axis=1)
    return {i: int(j) for i, j in enumerate(nearest) if np.isfinite(gap[i, j])}


def _grown(b_carries: list[float], z: float, params: SupportParams) -> float:
    """How wide a branch carrying these contacts wants to be at height `z`."""
    r = params.arm_diameter * 0.5 + _TAPER * np.maximum(0.0, np.asarray(b_carries) - z)
    return min(float((r**_JOIN_POWER).sum() ** (1.0 / _JOIN_POWER)), params.trunk_diameter * 0.5)


def _joined_radius(main: Branch, side: Branch, z: float, lean: float, params) -> tuple[float, float]:
    """``(least, wanted)`` radius of a trunk where `side` ends inside it.

    The end of `side` is a flat disc, and the ball over it has to hold the disc
    and still be inside a trunk that may be leaning, so the trunk is wider than
    the branch by the cosine of the lean. That is the least it can be.
    """
    least = max(main.radius, side.radius / math.cos(math.radians(lean)) + _EPS)
    return least, max(least, _grown(main.carries + side.carries, z, params))


def _join(field, a: Branch, b: Branch, layer: int, z: float, params: SupportParams) -> bool:
    """End one branch in the other on this layer, if both can get to one place."""
    main, side = (a, b) if (a.radius, len(a.carries)) >= (b.radius, len(b.carries)) else (b, a)
    # A joint's ball reaches a radius down its trunk, so the trunk has to go on
    # at least that far before it ends in anything itself.
    if side.joined_at - z < side.radius:
        return False
    gap = side.at - main.at
    d = float(np.linalg.norm(gap))
    s_main, s_side = field.max_move_at(main.lean_idx), field.max_move_at(side.lean_idx)
    if d > s_main + s_side:
        return False

    lean_idx = max(main.lean_idx, side.lean_idx)
    steepest = math.degrees(math.atan(_furthest(field, lean_idx, params) / field.pitch))
    least, wanted = _joined_radius(main, side, z, steepest, params)
    # Nor is there room for the ball that close to the plate.
    if least > params.trunk_diameter * 0.5 or least > z:
        return False
    go = float(np.clip(d * len(side.carries) / (len(main.carries) + len(side.carries)), d - s_side, s_main))
    want = main.at + (gap * (go / d) if d > _EPS else 0.0)
    for radius in (wanted, least):
        region = field.reach(field.bucket(radius), layer, lean_idx)
        if region is None or region.is_empty:
            continue
        at = field.nearest(region, want)
        if (
            np.linalg.norm(at - main.at) <= s_main + _EPS
            and np.linalg.norm(at - side.at) <= s_side + _EPS
        ):
            break
    else:
        return False

    side.rows.append((float(at[0]), float(at[1]), z, side.radius))
    side.into = main
    main.rows.append((float(at[0]), float(at[1]), z, radius))
    main.joins.append(side)
    main.carries += side.carries
    main.joined_at = z
    main.lean_idx = lean_idx
    return True


def _furthest(field, lean_idx: int, params: SupportParams) -> float:
    """Most a branch may travel sideways in one layer.

    The sweep's own outlines are simplified, so its promise of a next step holds
    to within that tolerance. Allow for it, but never past what prints.
    """
    step = field.max_move_at(lean_idx)
    hard = field.pitch * math.tan(math.radians(params.printable_overhang_deg - 0.5))
    return min(step + max(params.nozzle_diameter * 0.25, 1e-3), max(hard, step))


def _step(field, b: Branch, towards: Branch | None, layer: int, z: float, params) -> bool:
    """Move one branch down one layer. False when it has nowhere to go."""
    region = field.reach(field.bucket(b.radius), layer, b.lean_idx)
    if region is None or region.is_empty:
        return False
    here = b.at
    step = field.max_move_at(b.lean_idx)

    at = None
    if towards is not None:
        gap = towards.at - here
        d = float(np.linalg.norm(gap))
        share = min(1.0, 2.0 * len(towards.carries) / (len(b.carries) + len(towards.carries)))
        want = here + gap * min(1.0, step * share / max(d, _EPS))
        near = field.nearest(region, want)
        if float(np.linalg.norm(near - here)) <= step + _EPS:
            at = near
        # Leaning on a wall between the two of them gets nowhere, and a branch
        # that keeps at it hugs the model all the way down.
        seen, best = b.tried.get(id(towards), (0, math.inf))
        b.tried[id(towards)] = (0, d) if d < best - step * share * 0.25 else (seen + 1, best)
    if at is None:
        at = field.nearest(region, here)
        if float(np.linalg.norm(at - here)) > _furthest(field, b.lean_idx, params):
            return False

    r = max(b.radius, _grown(b.carries, z, params))
    if r > field.radii[field.bucket(b.radius)]:
        wider = field.reach(field.bucket(r), layer, b.lean_idx)
        if not field.contains(wider, at):
            # No room to thicken here. As wide as the space it is already in.
            r = max(b.radius, float(field.radii[field.bucket(b.radius)]))
    b.rows.append((float(at[0]), float(at[1]), z, r))
    return True


# --------------------------------------------------------------------------- #
# lofting
# --------------------------------------------------------------------------- #


def _simplify(rows: np.ndarray) -> np.ndarray:
    """Drop rows a straight line between their neighbours already gives."""
    keep = [0]
    for i in range(1, len(rows) - 1):
        a, b, c = rows[keep[-1]], rows[i], rows[i + 1]
        t = (b[2] - a[2]) / max(c[2] - a[2], _EPS)
        if np.abs(a + (c - a) * t - b)[[0, 1, 3]].max() > 1e-6:
            keep.append(i)
    keep.append(len(rows) - 1)
    return rows[keep]


def _branch_mesh(b: Branch, field, params: SupportParams, joints: list) -> trimesh.Trimesh:
    """One closed shell, from where the branch ends up to its contact."""
    rows = b.path()
    top = rows[-1]
    if b.into is None:
        # Squashed into whatever height there is, as under a scaffold's shaft.
        budget = max(0.0, float(top[2]) - params.layer_height)
        foot_h = min(params.foot_height, budget)
        cone_h = min(params.join_cone_height, max(0.0, budget - foot_h))
        total = foot_h + cone_h
        shaft = Shaft(path=rows[:, :3], on_model=False)
        r = float(np.interp(total, rows[:, 2], rows[:, 3]))
        # Standing as proud of the trunk as it does of a shaft.
        cone = r + max(0.0, params.join_cone_diameter - params.shaft_lower_diameter) * 0.5
        disc = max(r, _foot_radius(shaft, total, field, params, max(cone, params.foot_diameter * 0.5)))
        cone = max(r, _foot_radius(shaft, total, field, params, cone))
        profile = list(foot_profile(0.0, foot_h, disc, r, cone_h, cone * 2.0))
        end = profile[-1][0]
        profile += [(float(z), float(q)) for z, q in rows[:, 2:4] if z > end + _EPS]
        # A cone stops where the trunk is still thickening towards it.
        profile = [(z, max(q, r)) if z <= end else (z, min(q, r)) for z, q in profile]
    else:
        profile = [(float(z), float(q)) for z, q in _simplify(rows)[:, 2:4]]
        joints.append((float(rows[0, 0]), float(rows[0, 1]), float(rows[0, 2]), _ball(b)))

    axis = PathXY(rows[:, :3])
    rings = [rings_on_axis(axis, _rings_at_every_bend(profile, axis) if b.into is None else profile)]

    contact = np.asarray(b.point.position, dtype=np.float64)
    tip_len = float(contact[2] - b.elbow[2])
    line = LineXY(b.elbow, contact + np.array([0.0, 0.0, params.tip_penetration]))
    tip = tip_profile(float(contact[2]), tip_len, params, params.arm_diameter * 0.5)
    rings.append(rings_on_axis(line, tip)[1:])
    return mesh_rings(np.vstack(rings), params.ring_sections)


def _ball(side: Branch) -> float:
    """Widest ball at the end of `side` that its trunk still covers."""
    trunk = side.into.path()
    x, y, z, r = side.rows[-1]
    below = trunk[(trunk[:, 2] <= z + _EPS) & (trunk[:, 2] >= z - r - (trunk[1, 2] - trunk[0, 2]))]
    if len(below) < 2:
        slope = 0.0
    else:
        d = np.diff(below, axis=0)
        slope = float((np.linalg.norm(d[:, :2], axis=1) / np.maximum(d[:, 2], _EPS)).max())
    wide = float(below[-1, 3]) if len(below) else r
    return wide * math.cos(math.atan(slope))
