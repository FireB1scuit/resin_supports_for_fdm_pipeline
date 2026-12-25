"""The command line, end to end on the sample figure."""

from __future__ import annotations

import pytest

from rsupport import mesh_io
from rsupport.cli import main
from test_cutting import SAMPLES

FIGURE = str(SAMPLES / "figure.stl")
FOREARM = ["--at", "26", "0", "48"]


def test_cut_writes_a_file_for_each_part(tmp_path, capsys):
    out = tmp_path / "arm.stl"
    assert main(["cut", FIGURE, *FOREARM, "-o", str(out), "--join", "dowel", "--organic"]) == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["arm dowels.stl", "arm part A.stl", "arm part B.stl"]
    for p in tmp_path.iterdir():
        assert mesh_io.load(p).is_watertight, p.name


def test_pose_moves_the_limb(tmp_path):
    out = tmp_path / "wave.stl"
    assert main(["pose", FIGURE, *FOREARM, "--raise", "60", "-o", str(out)]) == 0
    before, after = mesh_io.load(FIGURE), mesh_io.load(out)
    assert after.is_watertight
    assert after.bounds[1][0] < before.bounds[1][0] - 1.0


def test_fit_test_and_a_cut_that_misses(tmp_path, capsys):
    assert main(["fit-test", "-o", str(tmp_path / "fit.stl"), "--join", "magnet"]) == 0
    assert mesh_io.load(tmp_path / "fit.stl").is_watertight
    assert main(["cut", FIGURE, "--at", "900", "0", "0", "--normal", "1", "0", "0",
                 "-o", str(tmp_path / "no.stl")]) == 2
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize("style", ["resin", "tree"])
def test_supports_in_either_style(tmp_path, style, capsys):
    out = tmp_path / f"{style}.stl"
    assert main(["supports", FIGURE, "-o", str(out), "--style", style, "--mode", "combined"]) == 0
    assert any(tmp_path.iterdir())
