"""Bending, twisting and stretching a limb.

A posed model is still going to be printed, so it has to stay one closed solid;
and the number on a slider says where the joint *is*, so zero has to be exactly
where it started.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import trimesh

from rsupport import mesh_io, posing, sections
from test_cutting import LIMBS, SAMPLES, on_skin

STATIC = SAMPLES.parent


@pytest.fixture(scope="module")
def figure() -> trimesh.Trimesh:
    return mesh_io.load(SAMPLES / "figure.stl")


@pytest.fixture(scope="module")
def rigs(figure):
    made = {}
    for name, (near, _) in LIMBS.items():
        made[name] = posing.rig_limb(figure, sections.limb_at(figure, on_skin(figure, near)))
    return made


@pytest.mark.parametrize("name", LIMBS)
def test_a_rig_is_the_same_solid(figure, rigs, name):
    rig = rigs[name]
    assert rig.mesh.is_watertight
    assert rig.mesh.volume == pytest.approx(figure.volume, rel=1e-6)
    assert rig.weight.min() == 0.0 and rig.weight.max() == 1.0
    assert (rig.weight > 0).mean() < 0.6, "the limb is the smaller side"


@pytest.mark.parametrize("name", LIMBS)
def test_zero_is_exactly_where_it_started(rigs, name):
    posed, warnings = posing.deform(rigs[name])
    assert np.array_equal(posed.vertices, rigs[name].mesh.vertices)
    assert not warnings


@pytest.mark.parametrize("pose", [
    dict(lift=30), dict(swing=-25), dict(twist=60), dict(stretch=3), dict(lift=20, swing=15, twist=-30, stretch=2),
], ids=lambda p: "+".join(p))
@pytest.mark.parametrize("name", LIMBS)
def test_a_posed_model_is_still_one_solid(rigs, name, pose):
    rig = rigs[name]
    posed, _ = posing.deform(rig, **pose)
    assert posed.is_watertight and posed.volume > 0
    still, limb = rig.weight == 0, rig.weight == 1
    before, after = np.asarray(rig.mesh.vertices), np.asarray(posed.vertices)
    assert np.array_equal(before[still], after[still]), "the body stays where it is"
    # The limb past the joint keeps its shape: it is moved, not squashed.
    a, b = before[limb], after[limb]
    pick = np.linspace(0, len(a) - 1, 60).astype(int)
    gap = lambda p: np.linalg.norm(p[pick][:, None] - p[pick][None], axis=2)  # noqa: E731
    assert np.allclose(gap(a), gap(b), atol=1e-9)


def test_raising_an_arm_raises_it(rigs):
    for name in ("upper arm", "forearm"):
        rig = rigs[name]
        posed, _ = posing.deform(rig, lift=40)
        limb = rig.weight == 1
        assert posed.vertices[limb][:, 2].mean() > rig.mesh.vertices[limb][:, 2].mean() + 1.0


def test_shortening_stops_before_the_joint_folds(rigs):
    rig = rigs["forearm"]
    posed, warnings = posing.deform(rig, stretch=-100.0)
    assert warnings and posed.is_watertight
    assert np.array_equal(posed.vertices, posing.deform(rig, stretch=rig.shortest)[0].vertices)


def test_a_bend_too_sharp_for_the_joint_says_so(rigs):
    rig = rigs["forearm"]
    assert not posing.deform(rig, lift=rig.sharpest * 0.5)[1]
    assert posing.deform(rig, lift=rig.sharpest + 30)[1]


def test_a_limb_joined_at_both_ends_is_refused_in_words():
    ring = trimesh.creation.torus(major_radius=12.0, minor_radius=3.0)
    with pytest.raises(posing.PoseError):
        posing.rig_limb(ring, sections.section_at(ring, (12, 0, 0), (0, 1, 0)))


def test_the_other_side_moves_the_rest_instead(figure):
    s = sections.limb_at(figure, on_skin(figure, LIMBS["neck"][0]))
    head = posing.rig_limb(figure, s)
    body = posing.rig_limb(figure, s, flip=True)
    assert head.mesh.vertices[head.weight == 1][:, 2].min() > body.mesh.vertices[body.weight == 1][:, 2].max()


@pytest.mark.skipif(shutil.which("node") is None, reason="no node here to run the page's own code")
def test_the_page_moves_a_joint_exactly_as_the_server_does(rigs, tmp_path):
    """`pose.js` moves the limb while it is dragged and `deform` moves it for real.
    Any difference is a model that jumps when it is let go of."""
    rig = rigs["upper arm"]
    poses = [
        dict(lift=0, swing=0, twist=0, stretch=0), dict(lift=35, swing=-20, twist=0, stretch=0),
        dict(lift=0, swing=0, twist=75, stretch=4), dict(lift=-50, swing=10, twist=-30, stretch=-99),
    ]
    pick = np.linspace(0, len(rig.weight) - 1, 400).astype(int)
    verts = np.asarray(rig.mesh.vertices)[pick]
    # Copied, because node only takes a .js file for a module beside a package.json.
    (tmp_path / "pose.mjs").write_text((STATIC / "pose.js").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "in.json").write_text(json.dumps({
        "joint": {"centre": rig.centre.tolist(), "axes": rig.axes.tolist(), "shortest": rig.shortest},
        "poses": poses, "rest": verts.ravel().tolist(), "weight": rig.weight[pick].tolist(),
    }))
    (tmp_path / "run.mjs").write_text(
        "import { readFileSync } from 'node:fs';\n"
        "import { poseInto } from './pose.mjs';\n"
        "const { joint, poses, rest, weight } = JSON.parse(readFileSync(new URL('./in.json', import.meta.url)));\n"
        "console.log(JSON.stringify(poses.map((p) => poseInto([...rest], { rest, weight }, joint, p))));\n"
    )
    ran = subprocess.run(
        ["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=60, check=True)
    for pose, got in zip(poses, json.loads(ran.stdout)):
        want = np.asarray(posing.deform(rig, **pose)[0].vertices)[pick]
        assert np.allclose(np.reshape(got, (-1, 3)), want, atol=1e-9), pose
