"""The sample models, through the whole pipeline in both styles.

A second set of real shapes beside the synthetic mini, and they earned their
place: a robot with its arms full found cross-links laid five degrees too steep
on shafts that lean, and a boat found a shaft half a degree over. Neither shows
on the mini or on any constructed scene.
"""

from __future__ import annotations

import numpy as np
import pytest
import shapely
from shapely.ops import unary_union

from rsupport import mesh_io, presets, sampling, supports
from rsupport.overhang import slice_polygons
from rsupport.raycast import DownRay
from test_cutting import SAMPLES
from test_supports import printability_report

NAMES = ["benchy.3mf", "robot.stl", "figure.stl"]


@pytest.fixture(scope="module")
def built():
    """``built(name, style, lift)``, each worked out once."""
    kept = {}

    def get(name, style, lift):
        if (name, lift) not in kept:
            params = presets.get(presets.DEFAULT_PRESET).with_(lift_height=lift)
            model = mesh_io.drop_to_bed(mesh_io.load(SAMPLES / name), lift=lift)
            ray = DownRay(model)
            kept[name, lift] = params, model, ray, sampling.place_points(model, params, ray=ray)
        params, model, ray, points = kept[name, lift]
        if (name, lift, style) not in kept:
            params = params.with_(support_style=style)
            kept[name, lift, style] = params, supports.build_supports(model, points, params, ray=ray)
        return model, ray, points, *kept[name, lift, style]

    return get


@pytest.mark.parametrize("name", NAMES)
def test_a_sample_is_a_solid_that_fits_on_a_small_printer(name):
    mesh = mesh_io.load(SAMPLES / name)
    # Closed, though not always what trimesh calls watertight: Benchy as published
    # has a handful of edges where two of its surfaces touch.
    e = np.sort(np.vstack([mesh.faces[:, [0, 1]], mesh.faces[:, [1, 2]], mesh.faces[:, [2, 0]]]), axis=1)
    _, shared = np.unique(e, axis=0, return_counts=True)
    assert (shared % 2 == 0).all()
    assert mesh.extents.max() < 100.0
    assert (SAMPLES / name).stat().st_size < 4_000_000, "it is a download for everybody who opens it"


@pytest.mark.parametrize("lift", [5.0, 0.0])
@pytest.mark.parametrize("style", ["resin", "tree"])
@pytest.mark.parametrize("name", NAMES)
def test_supports_for_a_sample_print_without_any(built, name, style, lift):
    model, ray, points, params, build = built(name, style, lift)
    # Lowest is the scaffold on Benchy sitting on the plate, 69%: the cabin roof
    # has the cabin under it, and nothing may stand on the model.
    assert build.n_points > 0.65 * len(points)
    rep = printability_report(build.mesh, params, model, ray, joints=build.joints)
    assert rep["violations"] == 0, f"worst {rep['violation_angles'].max():.1f} deg"


@pytest.mark.parametrize("style", ["resin", "tree"])
@pytest.mark.parametrize("name", NAMES)
def test_bases_keep_their_distance_from_a_model_on_the_plate(built, name, style):
    """Set down flat, the model stands among the bases, and every one of them that
    is near it has to have been trimmed round it."""
    model, _, _, params, build = built(name, style, 0.0)
    v, f = np.asarray(build.mesh.vertices), np.asarray(build.mesh.faces)
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e = e[(v[e][:, :, 2] < 1e-6).all(axis=1)]
    around = v[e].mean(axis=1)[:, :2]
    heights = np.linspace(0.01, max(params.foot_height, 0.02), 4)
    taken = unary_union([g for s in slice_polygons(model, heights) for g in s])
    gap = shapely.distance(taken, shapely.points(around)).min()
    assert gap >= params.xy_clearance * 0.95, f"{gap:.3f} mm"
