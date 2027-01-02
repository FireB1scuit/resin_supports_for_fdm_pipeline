"""Cutting and posing over the wire, on both front ends.

One script is played to the served app and to the browser's router, and they have
to say the same things back. The page cannot tell which of them it is talking to,
so anything that differs is a bug only half the people who use this can see.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from rsupport.web import core
from rsupport.web.app import app
from rsupport.web.browser import Router
from test_cutting import SAMPLES

FIGURE = (SAMPLES / "figure.stl").read_bytes()


class Served:
    def __init__(self):
        self.client = TestClient(app)

    def __call__(self, method, path, body=None, data=None):
        kw = {"files": {"file": ("figure.stl", data)}} if data else {"json": body} if body is not None else {}
        r = self.client.request(method, path, **kw)
        kind = r.headers.get("content-type", "")
        return r.status_code, r.json() if "json" in kind else r.content


class InTab:
    """The router, given what the worker gives it: JSON text, not a dict."""

    def __init__(self):
        self.router = Router()

    def __call__(self, method, path, body=None, data=None):
        text = json.dumps(body) if body is not None else None
        r = self.router.route(method, path, body=text, data=data, filename="figure.stl")
        return r.status, r.data if r.body is None else bytes(r.body)


def start(ask):
    _, ws = ask("POST", "/api/workspace")
    status, got = ask("POST", f"/api/workspace/{ws['id']}/model", data=FIGURE)
    assert status == 200
    return ws["id"], got["active"]


@pytest.fixture(params=[Served, InTab], ids=["served", "in-tab"])
def ask(request):
    return request.param()


def vertices(ask, sid):
    status, raw = ask("GET", f"/api/mesh/{sid}/model")
    assert status == 200
    n = int(np.frombuffer(raw, "<u4", 1, 80)[0])
    tri = np.frombuffer(raw, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n, 84)
    return tri["v"].reshape(-1, 3)


#: On the skin of the figure's forearm, standing on the plate.
ARM = [26.0, 0.0, 46.0]


def forearm(ask, sid, lift=0.0):
    v = vertices(ask, sid)
    return v[np.linalg.norm(v - np.add(ARM, [0, 0, lift]), axis=1).argmin()].tolist()


def test_the_two_front_ends_give_the_same_answers():
    said = []
    for ask in (Served(), InTab()):
        wid, sid = start(ask)
        names = {wid: "W", sid: "S"}
        log = []

        def go(method, path, body=None):
            status, got = ask(method, path, body)
            if isinstance(got, dict):
                for piece in got.get("pieces", []):
                    names.setdefault(piece["id"], f"P{len(names)}")
                text = json.dumps(got)
                for real, name in names.items():
                    text = text.replace(real, name)
                got = json.loads(text)
                got.pop("elapsed", None)
            log.append((method, path.replace(wid, "W").replace(sid, "S"), status, got))
            return status, ask, got

        at = forearm(ask, sid)
        section = go("POST", f"/api/section/{sid}", {"point": at, "how": {"shape": "organic", "wave": None}})[2]
        go("POST", f"/api/rig/{sid}", {"point": at})
        go("GET", f"/api/rig/{sid}")
        go("POST", f"/api/pose/{sid}", {"lift": 25, "twist": 10})
        go("POST", f"/api/unpose/{sid}")
        cut = {"centre": section["centre"], "normal": section["normal"], "how": {"connector": "dowel", "diameter": None}}
        go("POST", f"/api/workspace/{wid}/cut/{sid}", cut)
        go("POST", f"/api/workspace/{wid}/uncut/{sid}")
        go("POST", f"/api/workspace/{wid}/fittest", {"sid": sid, "how": {"connector": "pin"}})
        # And every way of asking for something that cannot be done.
        go("POST", f"/api/unpose/{sid}")
        go("POST", f"/api/workspace/{wid}/uncut/{sid}")
        go("POST", f"/api/section/{sid}", {"centre": [900, 0, 0], "normal": [1, 0, 0]})
        go("POST", f"/api/section/{sid}", {"point": [1, 2]})
        go("POST", f"/api/workspace/{wid}/cut/{sid}", {**cut, "how": {"shape": "zigzag"}})
        go("POST", "/api/section/nobody", {"point": at})
        said.append(log)
    for served, in_tab in zip(*said):
        assert served[:3] == in_tab[:3]
        if served[2] == 200:
            assert served[3] == in_tab[3], served[1]
    statuses = [s[2] for s in said[0]]
    assert statuses[:8] == [200] * 8
    assert all(400 <= s < 500 for s in statuses[8:]), statuses


def test_a_posed_limb_goes_back_to_exactly_where_it_was(ask):
    _, sid = start(ask)
    before = vertices(ask, sid)
    assert ask("POST", f"/api/rig/{sid}", {"point": forearm(ask, sid)})[0] == 200
    assert ask("POST", f"/api/pose/{sid}", {"lift": 40})[0] == 200
    raised = vertices(ask, sid)
    assert raised[:, 0].max() < before[:, 0].max() - 0.5
    assert ask("POST", f"/api/pose/{sid}", {})[0] == 200
    lo, hi = vertices(ask, sid).min(axis=0), vertices(ask, sid).max(axis=0)
    assert np.allclose([lo, hi], [before.min(axis=0), before.max(axis=0)], atol=1e-4)
    ask("POST", f"/api/pose/{sid}", {"lift": 40})
    assert ask("POST", f"/api/unpose/{sid}")[0] == 200
    assert np.allclose(vertices(ask, sid), before, atol=1e-5)


def test_the_other_side_keeps_the_pose_it_was_given(ask):
    """Switching sides is not a reset. The bend stays as the model, one undo of
    its own, and the next move is of the part that stood still."""
    _, sid = start(ask)
    before = vertices(ask, sid)
    assert ask("POST", f"/api/rig/{sid}", {"point": forearm(ask, sid)})[0] == 200
    status, posed = ask("POST", f"/api/pose/{sid}", {"lift": 40})
    assert status == 200 and posed["undo"] == 1
    raised = vertices(ask, sid)

    status, info = ask("POST", f"/api/rig/{sid}", {"flip": True})
    assert status == 200
    assert np.allclose(vertices(ask, sid), raised, atol=1e-5)
    # The rig is of the model as posed, not as it was before.
    status, raw = ask("GET", f"/api/rig/{sid}")
    nv = int(np.frombuffer(raw, "<u4", 1, 0)[0])
    rig = np.frombuffer(raw, "<f4", nv * 3, 8).reshape(-1, 3)
    assert np.allclose(rig.min(axis=0), raised.min(axis=0), atol=1e-3)
    assert np.allclose(rig.max(axis=0), raised.max(axis=0), atol=1e-3)
    # ...and what moves now is the rest of the figure, with the forearm held.
    weight = np.frombuffer(raw, "<f4", nv, 8 + nv * 12)
    assert (weight == 1).sum() > 10 * (weight == 0).sum()

    # Zero on this side is the pose from the other one, not the file's.
    status, got = ask("POST", f"/api/pose/{sid}", {})
    assert status == 200 and got["undo"] == 1
    assert np.allclose(vertices(ask, sid), raised, atol=1e-5)

    status, got = ask("POST", f"/api/pose/{sid}", {"swing": 20})
    assert status == 200 and got["undo"] == 2
    assert ask("POST", f"/api/unpose/{sid}")[1]["undo"] == 1
    assert np.allclose(vertices(ask, sid), raised, atol=1e-5)
    assert ask("POST", f"/api/unpose/{sid}")[1]["undo"] == 0
    assert np.allclose(vertices(ask, sid), before, atol=1e-5)


def test_the_pieces_of_a_cut_stand_in_for_the_model_and_can_be_supported(ask):
    wid, sid = start(ask)
    s = ask("POST", f"/api/section/{sid}", {"point": forearm(ask, sid)})[1]
    status, got = ask("POST", f"/api/workspace/{wid}/cut/{sid}", {
        "centre": s["centre"], "normal": s["normal"], "how": {"connector": "magnet"}})
    assert status == 200 and got["connectors"] == 1
    ids = [p["id"] for p in got["pieces"]]
    assert [m["id"] for m in got["workspace"]["models"]] == ids
    for style, piece in zip(("resin", "tree"), ids):
        status, pts = ask("POST", f"/api/points/{piece}", {})
        assert status == 200 and pts["points"]
        status, built = ask("POST", f"/api/supports/{piece}", {"overrides": {"support_style": style}})
        assert status == 200 and built["style"] == style
        assert (built["trunks"] > 0) == (style == "tree")
        assert not built.get("unknown_overrides")
    back = ask("POST", f"/api/workspace/{wid}/uncut/{sid}")[1]
    assert [m["id"] for m in back["models"]] == [sid]
    assert ask("GET", f"/api/mesh/{ids[0]}/model")[0] == 404, "the pieces are gone"


def test_a_setting_left_out_is_not_a_bad_setting(ask):
    """A null is how the page says "work it out". In the hosted build it once
    arrived as Pyodide's own null, which is not None, and every cut was refused."""
    _, sid = start(ask)
    how = {"shape": "flat", "connector": "pin", "wave": None, "diameter": None, "depth": None, "clearance": None}
    status, got = ask("POST", f"/api/section/{sid}", {"point": forearm(ask, sid), "how": how})
    assert status == 200, got


def test_text_that_is_not_json_is_a_status_and_not_a_crash():
    router = Router()
    assert router.route("POST", "/api/section/x", body="{oops").status == 400


def test_the_cut_settings_a_page_can_send_are_held_in_range():
    how = core.cut_params({"count": 400, "diameter": 0.0001, "wave": 1e9}, core.presets.get())
    assert how.count == 6 and how.diameter == 0.5 and how.wave == 20.0
    with pytest.raises(core.StageError):
        core.cut_params({"depth": "deep"}, core.presets.get())
    with pytest.raises(core.StageError):
        core.cut_params({"depth": float("nan")}, core.presets.get())


def _rigid_from_one_triangle(before: np.ndarray, after: np.ndarray, face: int) -> np.ndarray:
    """What `static/posepoints.js` does: read the move off one triangle."""

    def basis(v):
        o, a, b = v[face * 3 : face * 3 + 3]
        x = (a - o) / np.linalg.norm(a - o)
        z = np.cross(x, b - o)
        z /= np.linalg.norm(z)
        m = np.eye(4)
        m[:3, :3] = np.column_stack([x, np.cross(z, x), z])
        m[:3, 3] = o
        return m

    move = basis(after.astype(np.float64)) @ np.linalg.inv(basis(before.astype(np.float64)))
    return before @ move[:3, :3].T + move[:3, 3]


def test_a_turned_or_floated_model_keeps_its_triangles_in_order(ask):
    """The pose points on the page follow the model through a turn, a new lift
    and an undone pose by reading where one triangle went. That only holds if
    the mesh served afterwards lists the same triangles in the same order."""
    _, sid = start(ask)
    before = vertices(ask, sid)
    assert ask("POST", f"/api/rig/{sid}", {"point": forearm(ask, sid)})[0] == 200
    assert ask("POST", f"/api/pose/{sid}", {"lift": 30})[0] == 200
    posed = vertices(ask, sid)

    assert ask("POST", f"/api/rotate/{sid}", {"rx": 20, "ry": 0, "rz": 35})[0] == 200
    turned = vertices(ask, sid)
    assert len(turned) == len(posed)
    assert np.allclose(_rigid_from_one_triangle(posed, turned, 7), turned, atol=1e-3)

    assert ask("POST", f"/api/points/{sid}", {"overrides": {"lift_height": 12}})[0] == 200
    floated = vertices(ask, sid)
    assert np.allclose(_rigid_from_one_triangle(turned, floated, 7), floated, atol=1e-3)

    # Undoing the pose puts back the mesh from before it, turned and floated.
    assert ask("POST", f"/api/unpose/{sid}")[0] == 200
    back = vertices(ask, sid)
    assert len(back) == len(before) != len(floated)
    assert np.allclose(_rigid_from_one_triangle(before, back, 7), back, atol=1e-3)
