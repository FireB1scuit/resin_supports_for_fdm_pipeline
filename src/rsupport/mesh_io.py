"""Loading, saving and normalising meshes.

Real-world STLs arrive in every state imaginable: scenes with a dozen parts,
inverted normals, duplicate vertices, positioned a metre off the origin. Stage 1
assumes none of that, so everything gets normalised on the way in.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

__all__ = ["load", "save", "concat", "drop_to_bed", "set_lift", "mesh_from_bytes", "summary"]

SUPPORTED_SUFFIXES = {".stl", ".obj", ".ply", ".3mf", ".off", ".glb", ".gltf"}


def load(path: str | Path, repair: bool = True) -> trimesh.Trimesh:
    """Load a mesh file and return a single normalised Trimesh."""
    path = Path(path)
    obj = trimesh.load(path, force="mesh", process=True)
    return _normalise(obj, repair=repair)


def mesh_from_bytes(data: bytes, suffix: str, repair: bool = True) -> trimesh.Trimesh:
    """Load a mesh from an in-memory upload."""
    import io

    suffix = suffix if suffix.startswith(".") else f".{suffix}"
    if suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported file type {suffix!r}")
    obj = trimesh.load(io.BytesIO(data), file_type=suffix.lstrip("."), force="mesh", process=True)
    return _normalise(obj, repair=repair)


def _normalise(obj, repair: bool = True) -> trimesh.Trimesh:
    if isinstance(obj, trimesh.Scene):
        obj = obj.to_geometry() if hasattr(obj, "to_geometry") else obj.dump(concatenate=True)
    if not isinstance(obj, trimesh.Trimesh):
        raise ValueError(f"could not read a triangle mesh (got {type(obj).__name__})")
    if obj.is_empty or len(obj.faces) == 0:
        raise ValueError("mesh has no faces")

    mesh = obj.copy()
    if repair:
        mesh.remove_unreferenced_vertices()
        if _has_duplicate_vertices(mesh):
            mesh.merge_vertices()
        # Normals pointing inward would invert every overhang test downstream.
        # The two halves of `mesh.fix_normals()`, with the first one ours.
        multibody = mesh.body_count > 1
        _fix_winding(mesh)
        trimesh.repair.fix_inversion(mesh, multibody=multibody)
    return mesh


def _has_duplicate_vertices(mesh: trimesh.Trimesh) -> bool:
    """Would merging change anything? False only when it certainly would not.

    Most files arrive here already merged by the loader, and merging them again
    sorts every vertex as an opaque blob of bytes to find that out. Sorting one
    integer per vertex answers the same question in a fraction of the time: rows
    that differ can collide on it, which costs a needless merge, but rows that
    match cannot fail to.
    """
    digits = trimesh.util.decimal_to_digits(trimesh.constants.tol.merge)
    rows = (np.asarray(mesh.vertices) * 10**digits).round().astype(np.int64).astype(np.uint64)
    # Three large odd constants; the wrap-around is the point.
    mix = np.array(
        [0x9E3779B97F4A7C15, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9], dtype=np.uint64
    )
    key = rows * mix
    key = np.sort((key[:, 0] ^ (key[:, 0] >> np.uint64(29))) + key[:, 1] + key[:, 2])
    return bool((key[1:] == key[:-1]).any())


def _fix_winding(mesh: trimesh.Trimesh) -> None:
    """Make neighbouring faces agree on which way round they go.

    ``trimesh.repair.fix_winding``, with the same result face for face, and
    without what it costs. That function walks the model a pair of faces at a
    time and works out from scratch, at each, whether the two disagree — so a
    single backwards triangle in an otherwise perfect sculpt turned a load of a
    tenth of a second into one of several, and into minutes for a dense model in
    a browser. Whether a pair disagrees is a fact about the file, so it is
    settled here for every pair at once and the walk only has to carry it along.
    A body with no disagreement in it is not walked at all.

    The walk still visits in the order trimesh's does. Which face it starts from
    decides which of the two ways round a body ends up, so starting elsewhere
    could turn an open shell inside out relative to what it has always done.
    """
    if mesh.is_winding_consistent:
        return

    # Each adjacent pair once, in order of first appearance.
    pairs = np.asarray(mesh.face_adjacency, dtype=np.int64)
    n_faces = len(mesh.faces)
    _, first = np.unique(pairs[:, 0] * n_faces + pairs[:, 1], return_index=True)
    pairs = pairs[np.sort(first)]

    faces = np.array(mesh.faces, dtype=np.int64)
    disagree = _wound_against(faces, pairs)
    if not disagree.any():
        return

    # Neighbours of each face, in the order the pairs name them.
    ends = pairs.reshape(-1)
    order = np.argsort(ends, kind="stable")
    neighbour = pairs[:, ::-1].reshape(-1)[order].tolist()
    against = np.repeat(disagree, 2)[order].tolist()
    start = np.searchsorted(ends[order], np.arange(n_faces + 1)).tolist()

    def walk(seed: int, turned: dict[int, bool], reached: set[int]) -> None:
        """Breadth first from ``seed``, noting which faces have to turn over."""
        turned[seed] = False
        reached.add(seed)
        queue = [seed]
        for face in queue:
            flip = turned[face]
            for k in range(start[face], start[face + 1]):
                other = neighbour[k]
                if other not in turned:
                    turned[other] = flip ^ against[k]
                    reached.add(other)
                    queue.append(other)

    links = coo_matrix(
        (np.ones(len(pairs), dtype=bool), (pairs[:, 0], pairs[:, 1])), shape=(n_faces, n_faces)
    )
    _, body = connected_components(links, directed=False)
    nodes, appears = np.unique(ends, return_index=True)
    size = np.bincount(body[nodes])
    seeds = nodes[np.argsort(appears)]
    _, at = np.unique(body[seeds], return_index=True)
    seed_of = dict(zip(body[seeds[at]].tolist(), seeds[at].tolist()))

    turn: list[int] = []
    for b in np.unique(body[pairs[disagree, 0]]).tolist():
        turned: dict[int, bool] = {}
        reached: set[int] = set()
        walk(seed_of[b], turned, reached)
        if 2 * size[b] < len(nodes):
            # networkx begins a small body at whatever its own set of the
            # faces yields first, so ask an identically built one.
            seed = next(iter(set(iter(reached))))
            if seed != seed_of[b]:
                turned = {}
                walk(seed, turned, set())
        turn.extend(face for face, flip in turned.items() if flip)

    if turn:
        faces[turn] = faces[turn][:, ::-1]
        mesh.faces = faces


def _wound_against(faces: np.ndarray, pairs: np.ndarray) -> np.ndarray:
    """(P,) bool: do these two faces run along their shared edge the same way?

    Neighbours on a well-made surface run along it in opposite directions. Where
    a pair shares more than one edge, the lowest-numbered one speaks for it.
    """
    edges = faces[pairs][:, :, [0, 1, 1, 2, 2, 0]].reshape(-1, 6, 2)
    low, high = edges.min(axis=2), edges.max(axis=2)
    key = high * (int(faces.max()) + 1) + low
    order = np.argsort(key, axis=1, kind="stable")
    key = np.take_along_axis(key, order, axis=1)

    # The first run of exactly two equal keys among the pair's six edges.
    same = np.zeros((len(pairs), 7), dtype=bool)
    same[:, 1:6] = key[:, 1:] == key[:, :-1]
    twice = same[:, 1:6] & ~same[:, :5] & ~same[:, 2:]
    at = np.argmax(twice, axis=1)
    row = np.arange(len(pairs))
    one = edges[row, order[row, at], 0]
    two = edges[row, order[row, at + 1], 0]
    return twice.any(axis=1) & (one == two)


def save(mesh: trimesh.Trimesh, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh.export(path)
    return path


def concat(*meshes: trimesh.Trimesh) -> trimesh.Trimesh:
    """Join meshes without a boolean union.

    Slicers handle overlapping shells fine, and a real union on a mesh with a
    few hundred support pillars is slow and fragile. See CLAUDE.md.
    """
    parts = [m for m in meshes if m is not None and len(m.faces) > 0]
    if not parts:
        return trimesh.Trimesh()
    if len(parts) == 1:
        return parts[0].copy()
    return trimesh.util.concatenate(parts)


def drop_to_bed(
    mesh: trimesh.Trimesh, center_xy: bool = True, lift: float = 0.0
) -> trimesh.Trimesh:
    """Translate so the lowest point sits at ``lift``, optionally centred in XY.

    The build plate is always z=0 everywhere downstream, so a non-zero `lift`
    leaves the model floating with clear air underneath and the scaffold spans
    the gap. See ``SupportParams.lift_height``.
    """
    mesh = mesh.copy()
    lo, hi = mesh.bounds
    shift = np.array([0.0, 0.0, -lo[2] + max(0.0, float(lift))])
    if center_xy:
        shift[0] = -(lo[0] + hi[0]) * 0.5
        shift[1] = -(lo[1] + hi[1]) * 0.5
    mesh.apply_translation(shift)
    return mesh


def set_lift(mesh: trimesh.Trimesh, lift: float) -> trimesh.Trimesh:
    """Move an already-posed mesh so its lowest point sits at ``lift``.

    Only the Z shift, so a model that has been oriented and centred keeps both.
    Cheap enough to re-run every time the lift slider moves, which is the point:
    changing the lift must not re-run the orientation search.
    """
    mesh = mesh.copy()
    mesh.apply_translation([0.0, 0.0, max(0.0, float(lift)) - float(mesh.bounds[0][2])])
    return mesh


def summary(mesh: trimesh.Trimesh) -> dict:
    """Cheap facts about a mesh, for logging and the UI."""
    lo, hi = mesh.bounds
    return {
        "faces": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "size": [float(v) for v in (hi - lo)],
        "watertight": bool(mesh.is_watertight),
        "volume": float(mesh.volume) if mesh.is_watertight else None,
    }
