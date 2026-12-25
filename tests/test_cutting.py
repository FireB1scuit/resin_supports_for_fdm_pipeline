"""Cutting a model into parts that fit back together.

What a person prints has to be a closed solid, and the two halves have to be the
model they came from: no sliver lost at the cut, no gap in it. Most of what is
checked here is therefore volume and watertightness, on shapes simple enough to
know the answer and on the jointed sample figure, which is not.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest
import trimesh

from rsupport import cutting, mesh_io, meshops, presets, sections
from rsupport.cutting import CutError, CutParams

PARAMS = presets.from_nozzle(0.2)
SRC = Path(cutting.__file__).parent
SAMPLES = SRC / "web" / "static" / "samples"

#: A point on the skin of each limb of the sample figure, and the way the limb runs.
LIMBS = {
    "neck": ((0, 0, 57.0), (0, 0, 1)),
    "upper arm": ((14.0, 0, 48.0), (1, 0, 0)),
    "forearm": ((26.0, 0, 48.0), (1, 0, 0)),
    "shin": ((6.5, 0, 12.0), (0, 0, 1)),
}


@pytest.fixture(scope="module")
def figure() -> trimesh.Trimesh:
    return mesh_io.load(SAMPLES / "figure.stl")


def on_skin(mesh, near):
    c = mesh.triangles_center
    return c[np.linalg.norm(c - np.asarray(near, dtype=float), axis=1).argmin()]


def post(radius=5.0, height=40.0) -> trimesh.Trimesh:
    return trimesh.creation.cylinder(radius=radius, height=height, sections=48)


def solid(*meshes):
    for m in meshes:
        assert m.is_watertight and m.is_winding_consistent
        assert m.volume > 0


# --------------------------------------------------------------------------- #
# finding the limb
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tilt", [0.0, 25.0, 70.0])
def test_a_click_on_a_post_finds_the_section_square_across_it(tilt):
    turn = trimesh.transformations.rotation_matrix(np.radians(tilt), [0.3, 1, 0])
    mesh = post()
    mesh.apply_transform(turn)
    s = sections.limb_at(mesh, on_skin(mesh, turn[:3, :3] @ [5, 0, 3]))
    assert abs(s.normal @ turn[:3, 2]) > 0.9995
    assert s.room == pytest.approx(5.0, rel=0.03)
    assert s.area == pytest.approx(np.pi * 25, rel=0.02)


@pytest.mark.parametrize("name", LIMBS)
def test_a_click_on_the_figure_finds_the_limb(figure, name):
    """Limbs taper and flow into the body, and the shortest outline round one
    leans well over because of it. That is what `_square_up` is for."""
    near, along = LIMBS[name]
    s = sections.limb_at(figure, on_skin(figure, near))
    assert abs(s.normal @ np.asarray(along, dtype=float)) > np.cos(np.radians(15))


# --------------------------------------------------------------------------- #
# the cut itself
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("shape", ["flat", "organic"])
def test_two_halves_make_the_whole(shape):
    mesh = post()
    done = cutting.cut(mesh, (0, 0, 4), (0, 0, 1), CutParams(shape=shape, connector="none"), PARAMS)
    assert len(done.pieces) == 2 and done.dowels is None and done.n_connectors == 0
    solid(*done.pieces)
    assert sum(p.volume for p in done.pieces) == pytest.approx(mesh.volume, rel=1e-6)
    assert done.pieces[0].volume > done.pieces[1].volume, "biggest first"


def test_an_organic_cut_is_not_flat():
    done = cutting.cut(post(), (0, 0, 0), (0, 0, 1), CutParams(shape="organic", connector="none"), PARAMS)
    a, b = done.pieces
    overlap = min(a.bounds[1][2], b.bounds[1][2]) - max(a.bounds[0][2], b.bounds[0][2])
    assert overlap > 0.5, "the halves should reach past each other"


def test_a_pin_and_its_hole():
    """The peg is the size asked for and the hole is that and the gap, all round."""
    how = CutParams(connector="pin", diameter=4.0, depth=5.0, clearance=0.15)
    mesh = post()
    done = cutting.cut(mesh, (0, 0, 0), (0, 0, 1), how, PARAMS)
    solid(*done.pieces)
    assert done.n_connectors == 1
    whole = [p.volume - mesh.volume / 2 for p in done.pieces]
    peg, hole = max(whole), -min(whole)
    assert 0.8 * np.pi * 4 * 5 < peg <= np.pi * 4 * 5 + 1e-6
    assert hole > peg

    def inner(piece):
        r = np.linalg.norm(piece.vertices[:, :2], axis=1)
        return r[(r > 0.1) & (r < 4.9)].max()

    with_peg = done.pieces[int(np.argmax(whole))]
    with_hole = done.pieces[int(np.argmin(whole))]
    assert inner(with_peg) == pytest.approx(2.0, abs=0.02)
    # Flat sides cut corners, so the hole is sized by its sides and not its
    # corners: the narrowest way across still has the gap.
    walls = with_hole.triangles_center[np.abs(with_hole.face_normals[:, 2]) < 0.1]
    r = np.linalg.norm(walls[:, :2], axis=1)
    assert r[r < 4.5].min() >= 2.0 + 0.15 - 0.01


def test_magnet_pockets_go_in_both_halves():
    mesh = post()
    done = cutting.cut(mesh, (0, 0, 0), (0, 0, 1),
                       CutParams(connector="magnet", diameter=5.0, depth=2.0), PARAMS)
    solid(*done.pieces)
    for piece in done.pieces:
        assert mesh.volume / 2 - piece.volume > np.pi * 2.5**2 * 2.0


def test_dowels_come_as_a_part_of_their_own():
    done = cutting.cut(post(8.0), (0, 0, 0), (0, 0, 1), CutParams(connector="dowel", count=2), PARAMS)
    solid(*done.pieces, done.dowels)
    assert done.n_connectors == 2
    assert done.dowels.body_count == 2


def test_a_joint_too_big_for_the_limb_is_made_smaller_and_says_so():
    done = cutting.cut(post(2.5), (0, 0, 0), (0, 0, 1), CutParams(diameter=12.0, depth=5.0), PARAMS)
    solid(*done.pieces)
    assert done.warnings


def test_a_hollow_limb_keeps_its_hole():
    tube = trimesh.creation.annulus(r_min=3.0, r_max=6.0, height=30.0)
    done = cutting.cut(tube, (0, 0, 0), (0, 0, 1), CutParams(connector="none"), PARAMS)
    solid(*done.pieces)
    assert sum(p.volume for p in done.pieces) == pytest.approx(tube.volume, rel=1e-6)


def test_a_cut_that_parts_nothing_is_refused_in_words():
    ring = trimesh.creation.torus(major_radius=12.0, minor_radius=3.0)
    with pytest.raises(CutError):
        cutting.cut(ring, (12, 0, 0), (0, 1, 0), CutParams(here=True), PARAMS)
    done = cutting.cut(ring, (12, 0, 0), (0, 1, 0), CutParams(here=False, connector="none"), PARAMS)
    solid(*done.pieces)
    with pytest.raises(CutError):
        cutting.cut(ring, (90, 0, 0), (1, 0, 0), CutParams(), PARAMS)


@pytest.mark.parametrize("name", LIMBS)
@pytest.mark.parametrize("how", [
    CutParams(connector="none"),
    CutParams(connector="pin", keyed=True),
    CutParams(shape="organic", connector="magnet"),
], ids=["plain", "keyed", "organic-magnet"])
def test_cutting_the_figure(figure, name, how):
    s = sections.limb_at(figure, on_skin(figure, LIMBS[name][0]))
    done = cutting.cut(figure, s.centre, s.normal, how, PARAMS)
    solid(*done.pieces)
    total = sum(p.volume for p in done.pieces)
    if how.connector == "none":
        assert total == pytest.approx(figure.volume, rel=1e-6)
    else:
        assert done.n_connectors == 1
        assert total < figure.volume


def test_only_the_limb_that_was_clicked_is_cut(figure):
    """A plane through one shin goes through the other as well."""
    s = sections.limb_at(figure, on_skin(figure, LIMBS["shin"][0]))
    one = cutting.cut(figure, s.centre, s.normal, CutParams(connector="none"), PARAMS)
    both = cutting.cut(figure, s.centre, s.normal, CutParams(connector="none", here=False), PARAMS)
    assert one.pieces[1].body_count == 1
    assert both.pieces[1].volume > 1.6 * one.pieces[1].volume


# --------------------------------------------------------------------------- #
# the fit test
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("connector", ["pin", "dowel", "magnet"])
def test_the_fit_test_steps_through_six_gaps(connector):
    block, gaps = cutting.fit_test(CutParams(connector=connector), PARAMS)
    solid(block)
    assert len(gaps) == 6 and gaps == sorted(set(gaps))
    assert block.bounds[0][2] == pytest.approx(0.0, abs=1e-6)
    # A peg to try in the holes, except for magnets: those are tried for real.
    assert block.body_count == (1 if connector == "magnet" else 2)


# --------------------------------------------------------------------------- #
# what it is built from
# --------------------------------------------------------------------------- #


def test_a_level_set_split_is_exact():
    ball = trimesh.creation.icosphere(subdivisions=3, radius=5.0)
    v, f, *_ = meshops.split_level_set(ball.vertices, ball.faces, lambda p: p[:, 2] - 1.234)
    again = trimesh.Trimesh(v, f, process=False)
    assert again.is_watertight
    assert again.volume == pytest.approx(ball.volume, rel=1e-9)
    side = np.sign(np.round(v[:, 2] - 1.234, 7))[f]
    assert not ((side.min(axis=1) < 0) & (side.max(axis=1) > 0)).any()


def test_a_face_with_a_hole_in_it_is_filled_and_the_hole_is_not():
    t = np.linspace(0, 2 * np.pi, 40, endpoint=False)
    ring = np.column_stack([np.cos(t), np.sin(t)])
    xy = np.vstack([ring * 5, ring[::-1] * 2 + (1, 0)])
    tris = meshops.triangulate([np.arange(40), np.arange(40, 80)], xy)
    a, b, c = (xy[tris[:, i]] for i in range(3))
    area = 0.5 * ((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0])
    assert (area > 0).all()
    want = sum(meshops.signed_area(xy[i]) for i in (np.arange(40), np.arange(40, 80)))
    assert area.sum() == pytest.approx(want, rel=1e-9)


@pytest.mark.parametrize("name", ["meshops.py", "sections.py", "cutting.py", "posing.py"])
def test_no_overlay_library_is_needed(name):
    """GEOS overlays can take the whole interpreter down in the browser build, and
    there is no earcut there. See the collision backends in CLAUDE.md."""
    source = (SRC / name).read_text(encoding="utf-8")
    code = [line.split("#")[0] for line in source.splitlines()]
    for module in ("shapely", "mapbox_earcut", "manifold3d"):
        assert not re.search(rf"^\s*(import|from) {module}", "\n".join(code), re.M), f"{name} uses {module}"
    for call in ("trimesh.creation.", "trimesh.boolean.", ".section(", ".slice_plane("):
        assert not any(call in line for line in code), f"{name} calls {call}"
