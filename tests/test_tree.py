"""Tree supports, the other style.

They share the scaffold's two promises, and are held to them the same way:
nothing built may enter the model, and nothing built may need supports of its
own. What is theirs alone is that branches join, and that what comes out is
closed solids.
"""

from __future__ import annotations

import numpy as np
import pytest

from rsupport import meshops, presets
from rsupport.raycast import DownRay
from rsupport.resin import build_resin
from rsupport.supports import build_supports
from rsupport.types import SupportParams
from test_supports import assert_printable, bracket, down_point, ledge_grid, solid_box, table

PARAMS = presets.from_nozzle(0.2).with_(support_style="tree")


def test_the_scaffold_is_what_you_get_unless_you_ask():
    assert SupportParams().support_style == "resin"
    assert all(p.support_style == "resin" for p in presets.PRESETS.values())
    model, pts = table(bar_z=10.0), ledge_grid(10.0)
    plain = build_supports(model, pts, presets.from_nozzle(0.2))
    assert plain.n_trunks == 0
    assert len(plain.mesh.faces) == len(build_resin(model, pts, presets.from_nozzle(0.2)).mesh.faces)


def test_branches_come_together():
    pts = ledge_grid(25.0)
    build = build_supports(table(bar_z=25.0), pts, PARAMS)
    assert build.n_points == len(pts) and not build.dropped
    assert 0 < build.n_trunks <= len(pts) / 3
    assert build.n_braces == 0, "trunks stand on their own"


@pytest.mark.parametrize("nozzle", [0.2, 0.4])
@pytest.mark.parametrize("scene", ["table", "bracket", "box"])
def test_a_tree_needs_no_supports_of_its_own(scene, nozzle):
    params = presets.from_nozzle(nozzle).with_(support_style="tree")
    model, z = {"table": (table(bar_z=18.0), 18.0), "bracket": (bracket(), None), "box": (None, 5.0)}[scene]
    if scene == "box":
        model = solid_box()
        model.apply_translation([0, 0, 5.0 - model.bounds[0][2]])
        lo, hi = model.bounds
        pts = [down_point(x, y, 5.0) for x in np.linspace(lo[0] + 1, hi[0] - 1, 5)
               for y in np.linspace(lo[1] + 1, hi[1] - 1, 5)]
    elif scene == "bracket":
        from rsupport import sampling
        pts = sampling.place_points(model, params)
    else:
        pts = ledge_grid(z)
    build = build_supports(model, pts, params)
    assert build.n_points
    assert_printable(build.mesh, params, model, joints=build.joints)


def test_a_tree_is_closed_solids_and_stands_on_the_plate():
    build = build_supports(table(bar_z=25.0), ledge_grid(25.0), PARAMS)
    assert build.mesh.is_watertight and build.mesh.is_winding_consistent
    assert build.mesh.bounds[0][2] == pytest.approx(0.0, abs=1e-9)
    # One shell per branch and per joint ball, and a trunk for every one on the plate.
    v, f = np.asarray(build.mesh.vertices), np.asarray(build.mesh.faces)
    shell = meshops.shells_of(f, len(v))
    foot = [v[np.unique(f[shell == k])][:, 2].min() < 1e-9 for k in np.unique(shell)]
    assert sum(foot) >= build.n_trunks


def test_a_tree_stays_out_of_the_model():
    model = table(bar_z=25.0)
    pts = ledge_grid(25.0)
    build = build_supports(model, pts, PARAMS)
    c = build.mesh.triangles_center
    below = c[c[:, 2] < 25.0 - PARAMS.tip_length]
    assert not DownRay(model).inside(below).any()
    # The stem is a plain box here, so the gap can be read straight off it.
    gap = np.maximum(np.abs(below[:, 0]) - 1.5, np.abs(below[:, 1]) - 3.0)
    assert gap.min() >= PARAMS.xy_clearance - 0.02


@pytest.mark.parametrize("widest", [1.5, 3.0, 5.0])
def test_a_trunk_is_never_wider_than_the_dial_says(widest):
    params = PARAMS.with_(trunk_diameter=widest)
    build = build_supports(table(bar_z=30.0), ledge_grid(30.0, step=1.5), params)
    v, f = np.asarray(build.mesh.vertices), np.asarray(build.mesh.faces)
    for k in np.unique(shell := meshops.shells_of(f, len(v))):
        branch = v[np.unique(f[shell == k])]
        high = branch[branch[:, 2] > params.base_height + 0.01]
        for z in np.unique(high[:, 2].round(4)):
            ring = high[np.abs(high[:, 2] - z) < 1e-4]
            assert np.ptp(ring[:, 0]) <= widest * 1.001


def test_the_same_points_grow_the_same_tree():
    model, pts = table(bar_z=20.0), ledge_grid(20.0)
    a, b = (build_supports(model, pts, PARAMS) for _ in range(2))
    assert np.array_equal(a.mesh.vertices, b.mesh.vertices)
