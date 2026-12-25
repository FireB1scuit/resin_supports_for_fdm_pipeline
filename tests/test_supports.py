"""Stage 3 tests — support geometry.

Point lists are constructed directly here rather than imported from stage 2, so
this file exercises stage 3 in isolation: that is also how the browser UI calls
it, with a hand-edited list.

The headline test is `test_self_printability_*`: every triangle of the generated
support geometry is walked and its overhang angle checked. If our own supports
would need supports, the generator is broken.

The scenes and helpers here are shared — `test_resin.py` and `test_pipeline.py`
both import from this module.
"""

from __future__ import annotations

import time

import numpy as np
import pytest
import shapely.geometry
import trimesh

from rsupport import mesh_io, presets
from rsupport.raycast import DownRay
from rsupport.supports import (
    build_supports,
    make_foot,
    make_strut,
    make_tip,
    overhang_angles,
)
from rsupport.types import SupportParams, SupportPoint

PARAMS = presets.from_nozzle(0.2)


# --------------------------------------------------------------------------- #
# test models — every one a single closed shell, because DownRay.inside is a
# parity test and two overlapping shells would confuse it
# --------------------------------------------------------------------------- #


def extruded(profile_xz, depth: float) -> trimesh.Trimesh:
    """Extrude a 2D profile (given in world XZ) along Y, centred on y=0."""
    poly = shapely.geometry.Polygon(profile_xz)
    assert poly.is_valid
    mesh = trimesh.creation.extrude_polygon(poly, depth)
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    mesh.apply_translation([0.0, depth * 0.5, 0.0])
    return mesh


def table(bar_z: float = 10.0, half_width: float = 8.0, depth: float = 6.0) -> trimesh.Trimesh:
    """A narrow stem carrying a wide flat bar: two big overhanging ledges with
    clear air all the way to the plate."""
    return extruded(
        [
            (-1.5, 0.0),
            (1.5, 0.0),
            (1.5, bar_z),
            (half_width, bar_z),
            (half_width, bar_z + 2.0),
            (-half_width, bar_z + 2.0),
            (-half_width, bar_z),
            (-1.5, bar_z),
        ],
        depth,
    )


def bracket(depth: float = 6.0) -> trimesh.Trimesh:
    """A C-shape: an arm at z=12 with a slab top at z=4 directly beneath it, so
    a support under the arm has to get past the slab or stand on it."""
    return extruded(
        [
            (0.0, 0.0),
            (12.0, 0.0),
            (12.0, 16.0),
            (0.0, 16.0),
            (0.0, 12.0),
            (8.0, 12.0),
            (8.0, 4.0),
            (0.0, 4.0),
        ],
        depth,
    )


def solid_box(size: float = 10.0) -> trimesh.Trimesh:
    box = trimesh.creation.box(extents=[size, size, size])
    return mesh_io.drop_to_bed(box)


def down_point(x, y, z, forced=False, source="overhang") -> SupportPoint:
    return SupportPoint(
        position=np.array([x, y, z], dtype=float),
        normal=np.array([0.0, 0.0, -1.0]),
        forced=forced,
        source=source,
    )


def ledge_grid(bar_z: float, step: float = 1.5) -> list[SupportPoint]:
    pts = []
    for x in np.arange(-7.5, 7.6, step):
        if abs(x) < 2.5:
            continue
        for y in np.arange(-2.5, 2.6, step):
            pts.append(down_point(float(x), float(y), bar_z))
    return pts


# --------------------------------------------------------------------------- #
# the invariant
# --------------------------------------------------------------------------- #


def printability_report(
    mesh, params: SupportParams, model=None, ray=None, joints=None
) -> dict:
    """Walk every triangle and classify its overhang.

    Three exclusions, all physical rather than convenient:

    * faces lying flat on the build plate at z=0 — they are printed on glass;
    * faces in contact with the model — the tip's cap sunk into the surface and
      the bottom of a shaft that landed on the model. Material below a face
      means it is not an overhang at all;
    * faces inside a junction ball (``SupportBuild.joints``, as ``(x, y, z, r)``
      rows). The balls are inscribed in the pillars they sit on, so their
      undersides have shaft beneath them for the same reason — see
      :func:`rsupport.resin._joint_radius`, and
      ``test_resin.test_a_junction_ball_stays_inside_its_pillar``, which is
      what earns this exclusion the right to exist.

    Everything else must be within ``params.printable_overhang_deg``.
    """
    if mesh is None or len(getattr(mesh, "faces", ())) == 0:
        return {
            "worst": 0.0,
            "violations": 0,
            "violation_angles": np.zeros(0),
            "on_plate": 0,
            "on_model": 0,
            "buried": 0,
            "total": 0,
        }

    ang = overhang_angles(mesh)
    real = mesh.area_faces > 1e-12
    steep = real & (ang > params.printable_overhang_deg + 1e-6)

    tri = np.asarray(mesh.triangles)
    plate_tol = params.layer_height * 0.5
    on_plate = steep & (tri[:, :, 2].max(axis=1) <= plate_tol)

    on_model = np.zeros(len(ang), dtype=bool)
    idx = np.where(steep & ~on_plate)[0]
    if len(idx) and model is not None:
        ray = ray or DownRay(model)
        c = tri[idx].mean(axis=1)
        rest_tol = max(params.tip_penetration * 2.0, params.layer_height)
        inside = ray.inside(c)
        z_up, _, hit_up = ray.z_above(c)
        z_dn, _, hit_dn = ray.z_below(c)
        touching = (
            inside
            | (hit_up & ((z_up - c[:, 2]) <= rest_tol))
            | (hit_dn & ((c[:, 2] - z_dn) <= rest_tol))
        )
        on_model[idx[touching]] = True

    # A face is buried in a junction ball when all three of its corners are
    # inside it — which catches the ball's own underside and the sliver of
    # strut wall the ball swallowed, and nothing that merely passes nearby.
    buried = np.zeros(len(ang), dtype=bool)
    j = np.zeros((0, 4)) if joints is None else np.asarray(joints, float).reshape(-1, 4)
    idx = np.where(steep & ~on_plate & ~on_model)[0]
    if len(idx) and len(j):
        for cx, cy, cz, r in j:
            left = idx[~buried[idx]] if buried[idx].any() else idx
            if not len(left):
                break
            d = np.linalg.norm(tri[left] - np.array([cx, cy, cz]), axis=2)
            buried[left[(d <= r * (1.0 + 1e-6) + 1e-9).all(axis=1)]] = True

    violations = steep & ~on_plate & ~on_model & ~buried
    free = real & ~on_plate & ~on_model & ~buried
    return {
        "worst": float(ang[free].max()) if free.any() else 0.0,
        "violations": int(violations.sum()),
        "violation_angles": ang[violations],
        "on_plate": int(on_plate.sum()),
        "on_model": int(on_model.sum()),
        "buried": int(buried.sum()),
        "total": int(real.sum()),
    }


def assert_printable(mesh, params: SupportParams, model=None, ray=None, joints=None):
    rep = printability_report(mesh, params, model, ray, joints)
    assert rep["total"] > 0, "no geometry to check"
    assert rep["violations"] == 0, (
        f"{rep['violations']}/{rep['total']} support faces overhang more than "
        f"{params.printable_overhang_deg} deg (worst {rep['violation_angles'].max():.1f} deg)"
    )
    assert rep["worst"] <= params.printable_overhang_deg + 1e-6
    return rep


# --------------------------------------------------------------------------- #
# primitives
# --------------------------------------------------------------------------- #


def test_ring_mesh_normals_point_outward():
    strut = make_strut([0, 0, 0], [0, 0, 10], PARAMS)
    assert strut.is_watertight
    c = strut.triangles_center
    n = strut.face_normals
    side = np.abs(n[:, 2]) < 0.5
    radial = np.einsum("ij,ij->i", n[side, :2], c[side, :2])
    assert (radial > 0).all(), "strut side normals must face away from the axis"


def test_leaning_strut_keeps_its_caps_flat():
    """Sheared, not rotated: a rotated cap overhangs by ``90 - tilt``."""
    strut = make_strut([0, 0, 0], [4, 0, 6], PARAMS)
    n = strut.face_normals
    caps = np.abs(n[:, 2]) > 0.99
    assert caps.sum() > 0, "both ends should be capped by default"


def test_uncapped_strut_has_no_flat_underside():
    """Where a strut is buried in what it joins, the cap must be suppressed —
    a flat downward face is a 90 degree overhang however deeply it is buried."""
    strut = make_strut([0, 0, 0], [4, 0, 6], PARAMS, cap_bottom=False, cap_top=False)
    assert overhang_angles(strut).max() < 90.0 - 1e-6


@pytest.mark.parametrize("style", ["conical", "spherical"])
def test_tip_is_self_supporting(style):
    params = PARAMS.with_(tip_style=style)
    tip = make_tip([0, 0, 5], params)
    assert tip.is_watertight
    ang = overhang_angles(tip)
    # The only downward face is the bottom cap, where the arm continues.
    bottom = tip.triangles[:, :, 2].max(axis=1) <= 5 - params.tip_length + 1e-9
    assert ang[~bottom].max() <= params.printable_overhang_deg + 1e-6


def test_foot_flares_downward():
    foot = make_foot([0, 0, 0], PARAMS)
    ang = overhang_angles(foot)
    on_plate = foot.triangles[:, :, 2].max(axis=1) <= 1e-9
    assert on_plate.any(), "the foot must have a face on the plate"
    assert ang[~on_plate].max() <= PARAMS.printable_overhang_deg + 1e-6
    lo, hi = foot.bounds
    assert (hi[0] - lo[0]) == pytest.approx(PARAMS.foot_diameter, rel=1e-6)


def test_foot_is_wider_than_the_shaft_it_carries():
    foot = make_foot([0, 0, 0], PARAMS)
    assert np.ptp(foot.bounds[:, 0]) > PARAMS.shaft_lower_diameter


def test_the_base_holds_its_full_width_for_a_real_distance():
    """The disc is the part that sticks to the plate.

    A base that starts at full width and tapers away from its very first layer
    only ever puts a *ring* of extrusion on the glass. Holding the width for a
    real height gives a solid puck, and gives neighbouring bases something to
    overlap with.
    """
    foot = make_foot([0, 0, 0], PARAMS)
    v = foot.vertices
    at_full_width = np.linalg.norm(v[:, :2], axis=1) >= PARAMS.foot_diameter * 0.5 - 1e-6
    assert at_full_width.any()
    disc_top = float(v[at_full_width, 2].max())
    assert disc_top >= PARAMS.foot_height * 0.25, "the disc has no height; it is a cone"
    # The disc itself is a full-width straight wall for its whole height now —
    # the join cone (a separate slider) only starts narrowing above that.
    assert disc_top == pytest.approx(PARAMS.foot_height, abs=1e-6)


def test_base_size_is_exactly_what_was_asked_for():
    """Both dimensions are user-facing sliders, so neither may drift."""
    params = PARAMS.with_(foot_diameter=9.0, foot_height=3.0)
    foot = make_foot([0, 0, 0], params)
    assert np.ptp(foot.bounds[:, 0]) == pytest.approx(9.0, rel=1e-6)
    # The top of the whole assembly is the disc plus its (still default) join
    # cone — the two heights add, they do not share a budget.
    assert foot.bounds[1][2] == pytest.approx(params.base_height, abs=1e-6)
    assert foot.bounds[0][2] == pytest.approx(0.0, abs=1e-9)
    assert_printable(foot, params)


def test_a_base_narrower_than_its_shaft_degenerates_to_the_shaft():
    """The slider goes to zero, and zero has to mean something sane."""
    foot = make_foot([0, 0, 0], PARAMS.with_(foot_diameter=0.0))
    assert np.ptp(foot.bounds[:, 0]) == pytest.approx(PARAMS.shaft_lower_diameter, rel=1e-6)


def test_the_disc_and_the_join_cone_switch_off_independently():
    """The two are independent sliders now: killing one must not kill the
    other, and only killing both leaves nothing at all."""
    both_off = PARAMS.with_(foot_height=0.0, join_cone_height=0.0)
    assert len(make_foot([0, 0, 0], both_off).faces) == 0

    disc_off = PARAMS.with_(foot_height=0.0)
    foot = make_foot([0, 0, 0], disc_off)
    assert len(foot.faces), "the join cone must still be built with the disc off"
    assert foot.bounds[1][2] == pytest.approx(disc_off.join_cone_height, abs=1e-6)
    assert np.ptp(foot.bounds[:, 0]) == pytest.approx(disc_off.join_cone_diameter, rel=1e-6)
    assert_printable(foot, disc_off)

    cone_off = PARAMS.with_(join_cone_height=0.0)
    foot = make_foot([0, 0, 0], cone_off)
    assert len(foot.faces), "the disc must still be built with the join cone off"
    assert foot.bounds[1][2] == pytest.approx(cone_off.foot_height, abs=1e-6)
    assert_printable(foot, cone_off)


def test_the_join_cone_does_not_scale_with_the_base():
    """The whole point of splitting them: widening or heightening the disc —
    as long as it stays at least as wide as the cone — must not change the
    cone sitting on top of it."""
    small = PARAMS.with_(foot_diameter=6.0, foot_height=1.0)
    big = PARAMS.with_(foot_diameter=12.0, foot_height=4.0)
    for params in (small, big):
        foot = make_foot([0, 0, 0], params)
        cone_bottom_z = params.foot_height
        near_cone_bottom = np.isclose(foot.vertices[:, 2], cone_bottom_z, atol=1e-4)
        cone_r = float(np.linalg.norm(foot.vertices[near_cone_bottom][:, :2], axis=1).min())
        assert cone_r == pytest.approx(params.join_cone_diameter * 0.5, rel=1e-6)
        assert foot.bounds[1][2] == pytest.approx(params.base_height, abs=1e-6)


# --------------------------------------------------------------------------- #
# where supports go
# --------------------------------------------------------------------------- #


def test_empty_point_list():
    build = build_supports(solid_box(), [], PARAMS)
    assert build.n_points == 0
    assert len(build.mesh.faces) == 0


def test_ledge_support_lands_on_the_plate():
    # The disc is pinned rather than taken from the preset because this scene
    # has a stem 3.5 mm away, and the shipped default is wider than the gap —
    # which trims it, tested on its own below. What is
    # being tested here is that a plate landing gets the full disc when there
    # is room for it, so the scene has to have room for it.
    params = PARAMS.with_(foot_diameter=5.0)
    model = table(bar_z=10.0)
    build = build_supports(model, [down_point(5.0, 0.0, 10.0)], params)

    assert build.n_points == 1
    assert not build.dropped
    lo, hi = build.mesh.bounds
    assert lo[2] == pytest.approx(0.0, abs=1e-9), "the shaft must reach the build plate"
    assert hi[2] == pytest.approx(10.0 + params.tip_penetration, abs=1e-9)

    # A plate landing gets the wide adhesion foot.
    near_plate = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9]
    width = 2 * np.linalg.norm(near_plate[:, :2] - np.array([5.0, 0.0]), axis=1).max()
    assert width == pytest.approx(params.foot_diameter, rel=1e-6)


def outline_at_plate(build, at) -> np.ndarray:
    """The corners of the base standing nearest ``at``, relative to it."""
    low = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9][:, :2] - np.asarray(at, dtype=float)
    return low[np.linalg.norm(low, axis=1) <= PARAMS.foot_diameter * 0.5 + 1e-6]


def test_a_base_beside_the_model_has_only_the_part_in_the_way_cut_out():
    """A base is several times fatter than its shaft, so one that comes down
    beside the model reaches back into it. What would touch is cut away, a set
    gap short of the model, and the rest keeps its full width.

    The stem's face is 3.5 mm from the landing here and the base wants 5 mm.
    """
    model = table(bar_z=10.0)
    build = build_supports(model, [down_point(5.0, 0.0, 10.0)], PARAMS)
    base = outline_at_plate(build, (5.0, 0.0))
    full = PARAMS.foot_diameter * 0.5
    assert full > 3.5 - PARAMS.xy_clearance, "scene must be the tight case"

    away = base[base[:, 0] > 0.5]
    assert np.linalg.norm(away, axis=1).max() == pytest.approx(full, rel=1e-6)
    assert np.ptp(base[:, 1]) > 1.9 * full, "still full width along the wall"

    # The gap is the clearance: never less, and no more than it has to be. The
    # raster field rounds toward refusing ground, hence the few hundredths.
    gap = 3.5 + base[np.abs(base[:, 1]) < 3.0][:, 0].min()
    assert PARAMS.xy_clearance - 1e-6 <= gap <= PARAMS.xy_clearance + 0.25
    assert_printable(build.mesh, PARAMS, model, joints=build.joints)


def test_a_support_right_against_the_model_still_gets_a_base():
    """The one that used to stand on its bare end: no room on one side took the
    width away on every side, from the support most in need of it."""
    model = table(bar_z=10.0)
    near = 1.5 + PARAMS.xy_clearance + PARAMS.shaft_lower_diameter * 0.5 + 0.15
    build = build_supports(model, [down_point(near, 0.0, 10.0)], PARAMS)
    assert not build.dropped
    low = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9][:, :2]
    assert low[:, 0].min() >= 1.5 + PARAMS.xy_clearance - 1e-6
    assert low[:, 0].max() > near + 0.45 * PARAMS.foot_diameter
    assert np.ptp(low[:, 1]) > 0.9 * PARAMS.foot_diameter
    assert_printable(build.mesh, PARAMS, model, joints=build.joints)


def test_a_base_goes_under_the_model_only_as_far_as_it_stays_clear_of_it():
    """A disc is lower than the cone on it, so it can slide in under an edge the
    cone has to stop for."""
    from rsupport.avoidance import AvoidanceField
    from rsupport.resin import mesh_standing
    from rsupport.supports import foot_profile, rings_on_axis

    gap = PARAMS.xy_clearance
    for under in (PARAMS.foot_height + 3.0 * gap, PARAMS.foot_height + 0.2 * gap):
        slab = trimesh.creation.box(extents=(20, 40, 6))
        slab.apply_translation([12.0, 0, 3.0 + under])  # from x = 2, `under` off the plate
        field = AvoidanceField(slab, PARAMS, top_z=8.0)
        profile = list(foot_profile(
            0.0, PARAMS.foot_height, PARAMS.foot_diameter * 0.5, PARAMS.shaft_lower_diameter * 0.5,
            PARAMS.join_cone_height, PARAMS.join_cone_diameter))
        foot_top = float(profile[-1][0])
        axis = lambda z: np.zeros(2)  # noqa: E731
        rings = rings_on_axis(axis, [*profile, (8.0, PARAMS.shaft_lower_diameter * 0.5)])
        mesh = mesh_standing(rings, axis, PARAMS.foot_height, foot_top, field, PARAMS)

        assert mesh.is_watertight and mesh.volume > 0
        v = mesh.vertices
        beside = v[v[:, 2] > under - gap + 1e-6]
        assert beside[:, 0].max() <= 2.0 - gap + 1e-6, "reaches the slab"
        disc = v[v[:, 2] <= PARAMS.foot_height + 1e-6][:, 0].max()
        if under > PARAMS.foot_height + gap:
            assert disc == pytest.approx(PARAMS.foot_diameter * 0.5, rel=0.01), "there was room underneath"
        else:
            assert disc <= 2.0 - gap + 1e-6
        assert_printable(mesh, PARAMS)


def test_any_bite_out_of_a_base_leaves_a_closed_printable_solid():
    from rsupport.supports import foot_corners, mesh_trimmed

    n = PARAMS.ring_sections
    rings = np.array([
        [0, 0, 0.0, 5.0], [0, 0, 0.6, 5.0], [0, 0, 0.6001, 2.0], [0, 0, 1.8, 0.8], [0.3, 0, 6.0, 0.8], [0.3, 0, 8.0, 0.5],
    ])
    rng = np.random.default_rng(7)
    for _ in range(40):
        room = np.repeat(rng.uniform(0.0, 6.0, n), len(foot_corners(n)[1]) // n)
        mesh = mesh_trimmed(rings, n, 1.8, np.tile(room, (4, 1)))
        assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
        assert_printable(mesh, PARAMS)


def test_the_base_can_be_turned_off_entirely():
    model = table(bar_z=10.0)
    params = PARAMS.with_(foot_height=0.0, join_cone_height=0.0)
    build = build_supports(model, [down_point(5.0, 0.0, 10.0)], params)

    near_plate = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9]
    width = 2 * np.linalg.norm(near_plate[:, :2] - np.array([5.0, 0.0]), axis=1).max()
    assert width == pytest.approx(params.shaft_lower_diameter, rel=1e-6)
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_the_join_cone_survives_the_disc_being_turned_off():
    """The disc and the join cone are independent controls — turning the
    disc off must not take the cone down with it."""
    model = table(bar_z=10.0)
    params = PARAMS.with_(foot_height=0.0)
    build = build_supports(model, [down_point(5.0, 0.0, 10.0)], params)

    near_plate = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9]
    width = 2 * np.linalg.norm(near_plate[:, :2] - np.array([5.0, 0.0]), axis=1).max()
    assert width == pytest.approx(params.join_cone_diameter, rel=1e-6)
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_a_support_shorter_than_its_own_base_still_gets_one():
    """The base may not grow out of the top of the shaft it sits under, but a
    stub of a support is the one that most needs holding onto the plate."""
    # foot_diameter pinned for the same reason as above: this scene's stem is
    # closer than the shipped disc is wide, and the shrink is tested on its own.
    params = PARAMS.with_(foot_height=6.0, foot_diameter=5.0)
    model = table(bar_z=3.0)
    build = build_supports(model, [down_point(5.0, 0.0, 3.0)], params)

    assert build.mesh.bounds[1][2] <= 3.0 + params.tip_penetration + 1e-6
    near_plate = build.mesh.vertices[build.mesh.vertices[:, 2] < 1e-9]
    width = 2 * np.linalg.norm(near_plate[:, :2] - np.array([5.0, 0.0]), axis=1).max()
    assert width == pytest.approx(params.foot_diameter, rel=1e-6)
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_point_over_solid_geometry_never_pierces_the_model():
    """A point sitting on top of a solid block cannot be reached from below.

    The only acceptable outcomes are a support that stops at the surface or no
    support at all — never a shaft driven up through the block.
    """
    model = solid_box(10.0)
    build = build_supports(model, [down_point(0.0, 0.0, 10.0)], PARAMS)

    assert build.dropped, "unreachable point must be reported, not silently lost"
    assert build.warnings
    if len(build.mesh.faces):
        inside = DownRay(model).inside(build.mesh.vertices)
        assert not inside.any(), "support geometry passed through the model"


def test_support_above_a_block_stops_at_the_block():
    """Dead centre over a 10 mm block with only 3 mm of air above it: there is
    nowhere near enough height to lean out past 5 mm of block, so the block's
    own top is the only landing there is. Needs `plate_only` off; the default
    refuses the contact instead — see below."""
    model = solid_box(10.0)
    params = PARAMS.with_(plate_only=False)
    build = build_supports(model, [down_point(0.0, 0.0, 13.0)], params)

    assert build.n_points == 1
    # Nothing may be buried more than the deliberate penetration.
    assert build.mesh.bounds[0][2] > 10.0 - 2 * params.tip_penetration


def test_plate_only_refuses_a_contact_it_cannot_route_to_the_plate():
    """The same scene under the shipped default: rather than stand on the block,
    the contact is left unheld and reported."""
    model = solid_box(10.0)
    build = build_supports(model, [down_point(0.0, 0.0, 13.0)], PARAMS)

    assert build.n_points == 0
    assert len(build.dropped) == 1
    assert any("unsupported" in w for w in build.warnings)


def test_a_contact_high_enough_above_a_block_routes_past_it_to_the_plate():
    """Give the same block enough headroom and the shaft leans out from over the
    middle of it, clears the edge, and carries on to the plate. This is what
    `plate_only` is betting on."""
    model = solid_box(10.0)
    build = build_supports(model, [down_point(0.0, 0.0, 30.0)], PARAMS)

    assert build.n_points == 1
    assert not build.dropped
    assert build.mesh.bounds[0][2] == pytest.approx(0.0, abs=1e-6), "it reached the plate"
    inside = DownRay(model).inside(build.mesh.vertices)
    assert not inside.any(), "and it did not go through the block to get there"


def test_dropped_points_are_reported_not_lost():
    model = solid_box(10.0)
    pts = [down_point(0.0, 0.0, 10.0), down_point(0.0, 0.0, 13.0)]
    build = build_supports(model, pts, PARAMS)
    assert build.n_points + len(build.dropped) == len(pts)


# --------------------------------------------------------------------------- #
# tips
# --------------------------------------------------------------------------- #


def test_tip_contact_diameter_matches_the_parameter():
    model = table(bar_z=10.0)
    contact = np.array([5.0, 0.0, 10.0])
    build = build_supports(model, [down_point(*contact)], PARAMS)
    v = build.mesh.vertices

    ring = v[np.abs(v[:, 2] - contact[2]) < 1e-9]
    assert len(ring) == PARAMS.ring_sections
    width = 2 * np.linalg.norm(ring[:, :2] - contact[:2], axis=1).max()
    assert width == pytest.approx(PARAMS.tip_diameter, rel=1e-6)

    # And it is genuinely thin approaching the contact, not thin at one ring.
    band = v[v[:, 2] > contact[2] - PARAMS.tip_length * 0.05]
    near = 2 * np.linalg.norm(band[:, :2] - contact[:2], axis=1).max()
    assert near <= PARAMS.tip_diameter * 1.2


def test_tip_diameter_follows_the_preset():
    fat = PARAMS.with_(tip_diameter=0.5)
    model = table(bar_z=10.0)
    contact = np.array([5.0, 0.0, 10.0])
    build = build_supports(model, [down_point(*contact)], fat)
    v = build.mesh.vertices
    ring = v[np.abs(v[:, 2] - contact[2]) < 1e-9]
    width = 2 * np.linalg.norm(ring[:, :2] - contact[:2], axis=1).max()
    assert width == pytest.approx(0.5, rel=1e-6)


def test_spherical_tip_is_a_ball_of_the_right_width():
    params = PARAMS.with_(tip_style="spherical")
    model = table(bar_z=10.0)
    contact = np.array([5.0, 0.0, 10.0])
    build = build_supports(model, [down_point(*contact)], params)
    v = build.mesh.vertices
    top = v[v[:, 2] > contact[2] - params.tip_diameter]
    width = 2 * np.linalg.norm(top[:, :2] - contact[:2], axis=1).max()
    assert width == pytest.approx(params.tip_diameter, rel=1e-3)
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_tip_penetrates_the_model():
    model = table(bar_z=10.0)
    build = build_supports(model, [down_point(5.0, 0.0, 10.0)], PARAMS)
    assert build.mesh.bounds[1][2] == pytest.approx(10.0 + PARAMS.tip_penetration, abs=1e-9)


# --------------------------------------------------------------------------- #
# the invariant, on realistic scenes
# --------------------------------------------------------------------------- #


def test_self_printability_on_a_plate_landing_scene():
    model = table(bar_z=10.0)
    pts = ledge_grid(10.0)
    assert len(pts) >= 20
    build = build_supports(model, pts, PARAMS)
    assert build.n_points >= len(pts) - 2
    rep = assert_printable(build.mesh, PARAMS, model, joints=build.joints)
    assert rep["total"] > 1000


def test_self_printability_on_a_crowded_scene():
    model = bracket()
    pts = [
        down_point(float(x), float(y), 12.0)
        for x in np.arange(1.0, 7.1, 1.5)
        for y in np.arange(-2.0, 2.1, 2.0)
    ]
    build = build_supports(model, pts, PARAMS)
    assert build.n_points >= len(pts) - 2
    assert_printable(build.mesh, PARAMS, model, joints=build.joints)


def test_self_printability_with_tall_cross_linked_shafts():
    model = table(bar_z=28.0)
    build = build_supports(model, ledge_grid(28.0, step=3.0), PARAMS)
    assert build.n_braces > 0
    assert_printable(build.mesh, PARAMS, model, joints=build.joints)


@pytest.mark.parametrize("nozzle", [0.2, 0.25, 0.4])
def test_self_printability_across_presets(nozzle):
    params = presets.from_nozzle(nozzle)
    model = table(bar_z=14.0)
    build = build_supports(model, ledge_grid(14.0, step=3.0), params)
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_self_printability_at_the_lean_limit():
    """Leaning eats overhang budget directly, so check the limit case."""
    params = PARAMS.with_(strut_lean_deg=PARAMS.printable_overhang_deg - 1.0)
    model = table(bar_z=10.0)
    build = build_supports(model, ledge_grid(10.0, step=3.0), params)
    assert_printable(build.mesh, params, model, joints=build.joints)


# --------------------------------------------------------------------------- #
# stage-3 contract: cheap, stateless, re-runnable on an edited list
# --------------------------------------------------------------------------- #


def test_rerunning_on_an_edited_list_is_independent():
    model = table(bar_z=10.0)
    pts = ledge_grid(10.0)
    ray = DownRay(model)

    full = build_supports(model, pts, PARAMS, ray=ray)
    again = build_supports(model, pts, PARAMS, ray=ray)
    assert len(full.mesh.faces) == len(again.mesh.faces)

    trimmed = build_supports(model, pts[:-3], PARAMS, ray=ray)
    assert trimmed.n_points < full.n_points
    assert len(trimmed.mesh.faces) < len(full.mesh.faces)


def test_supports_mesh_excludes_the_model():
    model = table(bar_z=10.0)
    build = build_supports(model, ledge_grid(10.0), PARAMS)
    # Nothing of the bar itself leaked into the supports mesh.
    ours = {tuple(v) for v in np.round(build.mesh.vertices, 6)}
    assert not ours & {tuple(v) for v in np.round(model.vertices, 6)}
    assert build.mesh.bounds[1][2] <= 10.0 + PARAMS.tip_penetration + 1e-9


def test_smoke_a_few_hundred_points():
    model = table(bar_z=25.0, half_width=20.0, depth=15.0)
    pts = [
        down_point(float(x), float(y), 25.0)
        for x in np.arange(-19.0, 19.1, 1.25)
        for y in np.arange(-7.0, 7.1, 1.25)
        if abs(x) >= 2.5
    ]
    assert len(pts) >= 250

    t0 = time.perf_counter()
    build = build_supports(model, pts, PARAMS)
    elapsed = time.perf_counter() - t0

    assert build.n_points >= len(pts) - 5
    assert elapsed < 60.0
    assert_printable(build.mesh, PARAMS, model, joints=build.joints)


def test_the_default_shaft_is_thick_enough_over_its_whole_height():
    """The published guidance is about the *average* diameter of a finished
    column, and ours taper, so the diameter at the foot is not the number to
    hold against it. 1.2 mm at the foot looked like it was in range and
    averaged 0.93."""
    p = presets.get()
    assert 1.0 <= (p.shaft_lower_diameter + p.shaft_upper_diameter) / 2 <= 1.4
    # Thick shafts, thin tips: it is the tip that leaves a scar.
    assert p.tip_diameter == pytest.approx(0.3)


def test_a_chosen_shaft_takes_everything_sized_off_it_along():
    thin, thick = presets.from_nozzle(0.2), presets.from_nozzle(0.2, shaft_diameter=1.5)
    for name in ("shaft_lower_diameter", "shaft_upper_diameter", "arm_diameter", "tip_length"):
        assert getattr(thick, name) > getattr(thin, name), name
    # ...but not what belongs to the nozzle.
    for name in ("tip_diameter", "max_unsupported_span", "xy_clearance", "layer_height"):
        assert getattr(thick, name) == getattr(thin, name), name
