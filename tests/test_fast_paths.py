"""The fast paths give the answers the slow ones did.

Several hot loops were replaced with something that does far less work: the
slicer, the lattice sweep, the scanline fill, the winding repair, the
per-component sampler. None of them was meant to change a single support, so
each is held here against the plain version it replaced, exactly rather than
approximately. If one of these fails, the output has moved, whatever the other
tests say.
"""

from __future__ import annotations

import numpy as np
import pytest
import shapely
import trimesh
from scipy import ndimage
from trimesh.intersections import mesh_multiplane

from rsupport import avoidance_raster, mesh_io, overhang, presets, sampling
from rsupport.raycast import DownRay
from rsupport.web import core

from conftest import synthetic_mini

PARAMS = presets.from_nozzle(0.4)


def stacked_boxes() -> trimesh.Trimesh:
    """Coplanar faces everywhere: every joint is a whole plane of on-plane edges."""
    return trimesh.util.concatenate(
        [trimesh.creation.box((3, 4, 1)).apply_translation((0, 0, k)) for k in range(4)]
    )


# ------------------------------------------------------------------- slicing


@pytest.mark.parametrize(
    "mesh",
    [synthetic_mini(), stacked_boxes(), trimesh.creation.icosphere(2, 4.0)],
    ids=["mini", "stacked boxes", "sphere"],
)
def test_the_slicer_matches_trimesh_segment_for_segment(mesh):
    """Including planes laid exactly on vertices, on faces and past both ends —
    and out of order, since nothing says a caller has to sort them."""
    lo, hi = mesh.bounds[:, 2]
    rng = np.random.default_rng(0)
    on_vertices = rng.choice(mesh.vertices[:, 2], 25)
    heights = np.concatenate(
        [np.linspace(lo - 1, hi + 1, 40), on_vertices, on_vertices[:5] + 7e-9, [lo, hi]]
    )
    rng.shuffle(heights)

    want, _, _ = mesh_multiplane(mesh, np.zeros(3), np.array([0.0, 0.0, 1.0]), heights)
    spans = overhang._Spans(mesh)
    got = overhang._slice_segments(spans, heights)
    assert len(got) == len(want)
    for a, b in zip(got, want):
        np.testing.assert_array_equal(a, b)

    # One plane at a time takes a different shortlist, and must not differ.
    for z, b in zip(heights[:20], want):
        np.testing.assert_array_equal(overhang._slice_segments(spans, np.array([z]))[0], b)


# --------------------------------------------------------------- the lattice


def test_growing_a_mask_matches_the_distance_transform():
    rng = np.random.default_rng(1)
    for _ in range(120):
        mask = rng.random(tuple(rng.integers(1, 50, 2))) < rng.choice([0.005, 0.05, 0.5])
        mask.flat[rng.integers(mask.size)] = True
        # Whole numbers and exact diagonals sit right on the disc's edge.
        radius = float(rng.choice([1.0, 2**0.5, 3.0, 5.0, 13**0.5, 7.3]))
        want = ndimage.distance_transform_edt(~mask) <= radius
        np.testing.assert_array_equal(avoidance_raster._grow(mask, radius), want)


def test_the_nearest_cell_is_the_one_a_whole_grid_search_finds():
    """Ties included: which of two equally near cells a shaft steps to decides
    where it stands, so "just as near" is not good enough."""
    rng = np.random.default_rng(2)
    for density in (0.0002, 0.01, 0.3):
        mask = rng.random((170, 140)) < density
        mask[0, 0] = True
        lattice = avoidance_raster._Lattice((0.0, 0.0), (139.0, 169.0), 1.0)
        assert lattice.shape == mask.shape
        region = avoidance_raster.RasterRegion(mask, lattice)
        fy, fx = ndimage.distance_transform_edt(
            ~mask, return_distances=False, return_indices=True
        )
        for y, x in zip(rng.integers(0, 170, 150), rng.integers(0, 140, 150)):
            got = region.nearest((float(x), float(y)))
            assert (got[0], got[1]) == (fx[y, x], fy[y, x])


@pytest.mark.parametrize("nozzle", [0.2, 0.4])
def test_the_scanline_fill_matches_a_point_in_polygon_test(nozzle):
    """Every cell, on every layer. The two may only differ on cells an outline
    runs through, and the outline pass marks those whichever way they fell."""
    model = mesh_io.set_lift(mesh_io.drop_to_bed(synthetic_mini()), 3.0)
    field = avoidance_raster.RasterAvoidanceField(model, presets.from_nozzle(nozzle))
    lattice = field._lattice
    xs = lattice.origin[0] + np.arange(lattice.nx) * lattice.cell
    ys = lattice.origin[1] + np.arange(lattice.ny) * lattice.cell
    gx, gy = np.meshgrid(xs, ys)

    ring = shapely.Point(1.0, 1.0).buffer(5.0).difference(shapely.Point(1.5, 1.0).buffer(2.0))
    layers = [[ring]] + overhang.slice_polygons(model, field.heights[::6] + 0.01)
    assert sum(bool(layer) for layer in layers) > 3
    for polygons in layers:
        want = np.zeros(lattice.shape, dtype=bool)
        for poly in polygons:
            want |= shapely.contains_xy(poly, gx, gy)
            rings = [np.asarray(r.coords) for r in (poly.exterior, *poly.interiors)]
            field._mark_outline(rings, want)
        got = field._rasterise(polygons)
        np.testing.assert_array_equal(np.zeros_like(want) if got is None else got, want)


# ------------------------------------------------------------------- loading


def _messy_meshes():
    rng = np.random.default_rng(3)
    ball = trimesh.creation.icosphere(2)
    yield ball
    yield trimesh.Trimesh(ball.vertices, ball.faces[rng.random(len(ball.faces)) > 0.25], process=False)
    yield trimesh.util.concatenate(
        [trimesh.creation.icosphere(i % 3).apply_translation((3 * i, 0, 0)) for i in range(6)]
    )
    # Edges shared by three faces, repeated faces, no consistent answer at all.
    for _ in range(12):
        faces = rng.integers(0, 25, (70, 3))
        a, b, c = faces.T
        faces = faces[(a != b) & (b != c) & (a != c)]
        yield trimesh.Trimesh(rng.normal(size=(25, 3)), faces, process=False)


def test_winding_repair_matches_trimesh_face_for_face():
    rng = np.random.default_rng(4)
    repaired = 0
    for mesh in _messy_meshes():
        for share in (0.02, 0.5, 0.95):
            faces = np.array(mesh.faces)[rng.permutation(len(mesh.faces))]
            backwards = rng.random(len(faces)) < share
            faces[backwards] = faces[backwards][:, ::-1]
            want = trimesh.Trimesh(mesh.vertices, faces, process=False)
            got = want.copy()
            trimesh.repair.fix_winding(want)
            mesh_io._fix_winding(got)
            np.testing.assert_array_equal(got.faces, want.faces)
            repaired += not np.array_equal(want.faces, faces)
    assert repaired > 20


def test_a_backwards_triangle_does_not_send_loading_through_the_slow_repair(monkeypatch):
    """One of them used to cost a walk over the whole model in Python, which on
    a dense sculpt in a browser was minutes."""
    mesh = synthetic_mini()
    faces = np.array(mesh.faces)
    faces[7] = faces[7][::-1]
    data = trimesh.Trimesh(mesh.vertices, faces, process=False).export(file_type="stl")

    def never(*_):
        raise AssertionError("loading fell back to trimesh's per-face winding repair")

    monkeypatch.setattr(trimesh.repair, "fix_winding", never)
    loaded = mesh_io.mesh_from_bytes(data, ".stl")
    assert loaded.is_winding_consistent
    assert len(loaded.faces) == len(faces)


def test_duplicate_vertices_are_noticed_and_only_then_merged():
    mesh = trimesh.creation.icosphere(2)
    assert not mesh_io._has_duplicate_vertices(mesh)
    # An STL's own layout: three private corners per face.
    loose = trimesh.Trimesh(
        mesh.triangles.reshape(-1, 3), np.arange(len(mesh.faces) * 3).reshape(-1, 3), process=False
    )
    assert mesh_io._has_duplicate_vertices(loose)
    # Within the merge tolerance counts as the same place.
    near = mesh.copy()
    near.vertices = np.vstack([mesh.vertices, mesh.vertices[:1] + 1e-11])
    assert mesh_io._has_duplicate_vertices(near)


# ------------------------------------------------------------------ sampling


def test_a_small_component_is_sampled_exactly_as_trimesh_would():
    """Same seeds, same draws, same points — just not by way of every other
    face on the model."""
    mesh = trimesh.util.concatenate(
        [trimesh.creation.box((40, 40, 1))]
        + [trimesh.creation.box((0.4, 0.5, 1)).apply_translation((30 + i, 0, 0)) for i in range(5)]
    )
    mask = overhang.overhang_mask(mesh, 45.0)
    areas = np.asarray(mesh.area_faces)
    total = float(areas[mask].sum())
    points, faces = sampling._guarantee_component_coverage(mesh, mask, areas, 600, total, 3)
    per = sampling.GUARANTEE_MIN_SAMPLES
    assert len(points) == 5 * per

    adjacency = mesh.face_adjacency
    groups = trimesh.graph.connected_components(
        adjacency[mask[adjacency].all(axis=1)], nodes=np.nonzero(mask)[0], min_len=1
    )
    k = 0
    for gi, group in enumerate(groups):
        if 600 * areas[group].sum() / total >= per:
            continue
        weight = np.zeros(len(mesh.faces))
        weight[group] = areas[group]
        want, want_faces = trimesh.sample.sample_surface(
            mesh, per, face_weight=weight, seed=(3 * 2_654_435_761 + gi + 1) & 0x7FFFFFFF
        )
        np.testing.assert_array_equal(points[k : k + per], want)
        np.testing.assert_array_equal(faces[k : k + per], want_faces)
        k += per


# ------------------------------------------------------------------- reuse


def test_the_ray_grid_resolution_changes_nothing_but_speed():
    mesh = synthetic_mini()
    rng = np.random.default_rng(5)
    lo, hi = mesh.bounds
    pts = rng.uniform(lo - 1, hi + 1, (400, 3))
    coarse, fine = DownRay(mesh, target_cells=64), DownRay(mesh, target_cells=200_000)
    np.testing.assert_array_equal(coarse.inside(pts), fine.inside(pts))
    for a, b in zip(coarse.z_below(pts), fine.z_below(pts)):
        np.testing.assert_array_equal(a, b)


def test_the_ray_grid_is_kept_between_stages_and_dropped_when_the_model_moves():
    """Reusing it is the point; reusing it over a pose it was not built on would
    aim every support at where the model used to be."""
    session = core.load_model(synthetic_mini().export(file_type="stl"), "mini.stl")
    points = core.run_points(session)["points"]
    ray = core.ray_for(session)
    core.run_supports(session, points=points, overrides={"foot_diameter": 7.0})
    assert core.ray_for(session) is ray

    core.run_points(session, overrides={"lift_height": 9.0})
    lifted = core.ray_for(session)
    assert lifted is not ray
    assert lifted.bounds[0][2] == pytest.approx(9.0)

    core.run_rotate(session, rx=90.0)
    np.testing.assert_allclose(core.ray_for(session).bounds, session.oriented.bounds)
    assert core.ray_for(session) is not lifted
