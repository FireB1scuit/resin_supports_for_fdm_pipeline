"""Where a support may stand: the lattice reachability sweep.

Every strut the generator places — a shaft dropping to the plate, an arm
reaching up to a contact, a cross-link tying two shafts together — has to
answer two questions, and they look like separate problems but are not:

1. **Does this pass through the model?**
2. **Can this reach the build plate, or must it rest on the model?**

Whether the plate is reachable is a question about the *whole column of layers
below* a position, so a local "is there something directly beneath me" test
cannot answer it. It is precomputed instead, bottom-up::

    solid[i]    = model cross-section over [z_i, z_i+1]
    free[r][i]  = everywhere a strut of radius r may stand on layer i
    reach[r][0] = free[r][0]
    reach[r][i] = free[r][i] ∩ dilate(reach[r][i-1], max_move)

``reach[r][i]`` is exactly the set of positions on layer ``i`` from which a
strut of radius ``r`` can still get to the plate without ever entering the
model, given that it may travel at most ``max_move`` sideways per layer. Both
guarantees then fall out of the descent for free:

* a position already inside ``reach`` on the layer below drops straight down;
* a position outside it moves to the nearest point of ``reach``, which is what
  makes a shaft step around an arm rather than stop at it;
* a shaft can only ever land on the model when ``reach`` is genuinely
  unreachable — not as a preference, but because there is nowhere else to go.

And since every position is always inside ``free`` for its own radius, no
support can intersect the model at all. Both guarantees are structural rather
than a check-and-reject after the fact.

The sweep is deliberately independent of what gets built on top of it. It knows
about radii and clearances, not about tips, arms or cross-links.

The approach is CuraEngine's tree-support avoidance (Ghostkeeper's original
CuraEngine PR #655, later rewritten around influence areas), itself descended
from Vanek et al., *Clever Support* (2014). Collision is sampled at a handful of
radii for the same reason Cura samples: rebuilding the field for every distinct
strut width would be ruinous, and a few buckets are visually indistinguishable.

Raster, not polygons
--------------------

The sets above are held as **boolean masks on a fixed XY lattice**, not as
shapely polygons. :mod:`rsupport.avoidance_polygon` does it the other way and is
still the default everywhere it can run — it is exact, so a shade less
conservative. This module exists for the one place it cannot run: a browser.

That backend's per-layer, per-radius chain of ``buffer`` → ``difference`` →
``intersection`` trips a GEOS overlay bug, ``TopologyException: depth
mismatch``, on the GEOS 3.12 that every Pyodide release ships — against the 3.13
a desktop shapely brings. Under Emscripten that C++ exception unwinds straight
past the interpreter: ``except BaseException`` does not catch it and the runtime
does not survive it, so there is no degrading gracefully and nothing to retry.
Neither dropping ``simplify`` nor ``shapely.set_precision`` avoids it; both were
tried. The browser needs a sweep that never calls those operations at all.

On a lattice the whole thing collapses into one Euclidean distance transform
per layer:

* ``dist[i]`` — millimetres from each cell to the nearest solid cell — is
  computed **once** and answers every radius at once, because ``free[r][i]`` is
  just ``dist[i] >= r + clearance``. The polygon backend pays for a separate
  buffer per radius per layer;
* the dilation in the sweep is another distance transform; and
* ``room`` — "how fat may a foot standing here be" — becomes a lookup into
  ``dist`` rather than an exact point-to-polygon distance query.

Slicing and polygonisation are untouched: :func:`rsupport.overhang.slice_polygons`
is proven and was never part of the fragile chain. Nothing in here calls GEOS
at all: the sections are filled onto the lattice by scanline (``_fill``).

**Every quantisation here rounds toward refusing a position, never toward
allowing one.** The solid is over-marked by a cell, distances are measured from
that over-marked set, thresholds carry a measured margin, and the dilation
radius is not rounded up. So the rasterised ``free`` is always a *subset* of the
true one: the field may be a shade pessimistic — a support declined where a hair
more room existed — but it can never route a strut into the model. That
asymmetry is why the self-printability invariant holds here too: measured across
every preset, violations are 0 under both backends, and the whole difference
between them lands on *dropped contacts* instead.
"""

from __future__ import annotations

import math

import numpy as np
from scipy import ndimage
from shapely.geometry import box

from .overhang import slice_polygons
from .types import SupportParams, strut_lean, strut_lean_range

__all__ = ["RasterAvoidanceField", "RasterRegion"]

#: How many radii the collision field is sampled at.
_RADIUS_BUCKETS = 6

#: Lattice pitch as a fraction of the nozzle. Everything the field has to
#: resolve — the clearance, a strut radius, one layer's sideways travel — is a
#: multiple of the nozzle, so the cell that resolves them is too. At the default
#: 0.4 mm nozzle this is a 0.15 mm cell, which puts ~7 cells across the 1 mm
#: blade in ``tests/test_pipeline.py``.
_CELL_RATIO = 0.375

#: Ceiling on lattice cells per layer. A tall model with a wide footprint could
#: otherwise ask for a grid big enough to matter in a browser tab; past this the
#: cell is coarsened instead, which costs room and never safety.
_MAX_CELLS = 1_200_000

#: How far the lattice may overstate the gap to the model, as a fraction of a
#: cell. Every ``free`` threshold carries it, so the rasterised set stays a
#: subset of the true one.
#:
#: The worst case a *bound* can give is half a cell diagonal (0.707), reached
#: only if the surface hides exactly between four samples. The real figure is
#: smaller, because ``_rasterise`` marks the outline as well as the interior and
#: those cells straddle the surface rather than sitting off it. Measured against
#: exact ``shapely.distance`` over the sample mini — every layer, tens of
#: thousands of cells in the band that matters — the largest overstatement was
#: **0.516 cells**. This is that measurement plus a margin, not the loose bound:
#: at 0.707 the field was pessimistic enough to refuse supports the polygon
#: sweep placed. Re-measure before changing it; do not raise it to buy room.
_SLACK_RATIO = 0.55


class _Lattice:
    """The fixed XY grid every layer's mask is sampled on."""

    __slots__ = ("cell", "origin", "nx", "ny", "_x0", "_y0")

    def __init__(self, lo_xy, hi_xy, cell: float):
        self.cell = float(cell)
        self.origin = np.asarray(lo_xy, dtype=np.float64)
        span = np.maximum(np.asarray(hi_xy, dtype=np.float64) - self.origin, self.cell)
        self.nx = int(math.ceil(span[0] / self.cell)) + 1
        self.ny = int(math.ceil(span[1] / self.cell)) + 1
        self._x0, self._y0 = float(self.origin[0]), float(self.origin[1])

    @property
    def shape(self) -> tuple[int, int]:
        return (self.ny, self.nx)

    def index(self, x, y):
        """Nearest cell index for each coordinate, plus an in-bounds mask."""
        x = np.atleast_1d(np.asarray(x, dtype=np.float64))
        y = np.atleast_1d(np.asarray(y, dtype=np.float64))
        ix = np.rint((x - self.origin[0]) / self.cell).astype(np.intp)
        iy = np.rint((y - self.origin[1]) / self.cell).astype(np.intp)
        inside = (ix >= 0) & (ix < self.nx) & (iy >= 0) & (iy < self.ny)
        return np.clip(ix, 0, self.nx - 1), np.clip(iy, 0, self.ny - 1), inside

    def at(self, x: float, y: float) -> tuple[int, int] | None:
        """:meth:`index` for one position, or None if it is off the lattice.

        A descent asks this once per layer per shaft, and building arrays to
        ask about a single point costs many times what the answer does.
        """
        # Python's `round` breaks ties to even, exactly as `np.rint` does.
        ix = round((x - self._x0) / self.cell)
        iy = round((y - self._y0) / self.cell)
        if 0 <= ix < self.nx and 0 <= iy < self.ny:
            return ix, iy
        return None

    def window(self, bounds):
        """Index slices covering a (minx, miny, maxx, maxy) box, clipped.

        Padded by a cell on each side so a polygon edge landing between centres
        still has its neighbours tested.
        """
        minx, miny, maxx, maxy = bounds
        x0 = max(int(math.floor((minx - self.origin[0]) / self.cell)) - 1, 0)
        y0 = max(int(math.floor((miny - self.origin[1]) / self.cell)) - 1, 0)
        x1 = min(int(math.ceil((maxx - self.origin[0]) / self.cell)) + 2, self.nx)
        y1 = min(int(math.ceil((maxy - self.origin[1]) / self.cell)) + 2, self.ny)
        if x1 <= x0 or y1 <= y0:
            return None
        return slice(y0, y1), slice(x0, x1)

    def position(self, ix: int, iy: int) -> np.ndarray:
        return np.array(
            [self.origin[0] + ix * self.cell, self.origin[1] + iy * self.cell],
            dtype=np.float64,
        )


def _grow(mask: np.ndarray, radius: float) -> np.ndarray:
    """Every cell within ``radius`` cells of a set one, Euclidean and exact.

    The same set as ``distance_transform_edt(~mask) <= radius`` — the squared
    offsets are integers, so there is no rounding for the two to disagree over —
    without measuring a distance for every cell of the grid to learn it. The
    disc is a stack of rows, each a horizontal smear of the mask, and the rows
    only widen towards the middle, so one smear is widened as it goes and OR'd
    in at each height.
    """
    out = np.zeros_like(mask)
    smear = mask.copy()
    width = 0
    for dy in range(int(radius), -1, -1):
        while math.sqrt((width + 1) ** 2 + dy * dy) <= radius:
            width += 1
            smear[:, width:] |= mask[:, :-width]
            smear[:, :-width] |= mask[:, width:]
        if dy:
            out[dy:] |= smear[:-dy]
            out[:-dy] |= smear[dy:]
        else:
            out |= smear
    return out


class RasterRegion:
    """A standable set on one layer: a boolean mask plus the lattice under it.

    Everywhere off the lattice is standable. The grid is padded past the model
    by more than any strut's radius plus its clearance, so a cell out there is
    beyond anything the model could block — which also means the border ring is
    always set, and a nearest-point query therefore always has an answer.
    """

    __slots__ = ("mask", "lattice")

    def __init__(self, mask: np.ndarray, lattice: _Lattice):
        self.mask = mask
        self.lattice = lattice

    @property
    def is_empty(self) -> bool:
        """Never true — everywhere off the lattice is standable, so there is
        always somewhere. Kept because callers guard on it."""
        return False

    @property
    def area(self) -> float:
        """Square millimetres inside the lattice. Off-lattice ground is
        unbounded and deliberately not counted: this exists to compare two
        regions on the same lattice, not to measure the world."""
        return float(self.mask.sum()) * self.lattice.cell**2

    def without(self, other: "RasterRegion") -> "RasterRegion":
        """This region minus `other` — the raster's set difference."""
        return RasterRegion(self.mask & ~other.mask, self.lattice)

    def contains_xy(self, x, y) -> np.ndarray:
        ix, iy, inside = self.lattice.index(x, y)
        return np.where(inside, self.mask[iy, ix], True)

    def contains(self, xy) -> bool:
        at = self.lattice.at(float(xy[0]), float(xy[1]))
        return True if at is None else bool(self.mask[at[1], at[0]])

    def nearest(self, xy) -> np.ndarray:
        """Closest standable position to `xy`, or `xy` itself if already so."""
        xy = np.asarray(xy, dtype=np.float64)
        at = self.lattice.at(float(xy[0]), float(xy[1]))
        if at is None or self.mask[at[1], at[0]]:
            return xy
        # Look close by first and widen only if that comes up empty. A strut
        # dodges by a fraction of a millimetre, so the answer is nearly always
        # a few cells away, and a feature transform of the whole grid to find
        # it was most of what routing cost.
        cx, cy = at
        ny, nx = self.mask.shape
        half = 16
        while True:
            y0, x0 = max(cy - half, 0), max(cx - half, 0)
            near = self.mask[y0 : cy + half + 1, x0 : cx + half + 1]
            whole = near.shape == (ny, nx)
            if whole or near.any():
                fy, fx = ndimage.distance_transform_edt(
                    ~near, return_distances=False, return_indices=True
                )[:, cy - y0, cx - x0]
                fy, fx = int(fy) + y0, int(fx) + x0
                # Anything the window left out is further than `half` away, so
                # a hit inside that is the nearest there is; one out in the
                # window's corners might not be.
                if whole or (fy - cy) ** 2 + (fx - cx) ** 2 <= half * half:
                    return self.lattice.position(fx, fy)
            half *= 4


class RasterAvoidanceField:
    """Per-layer, per-radius maps of where a support may stand.

    Built once per model and reused across every strut, which is what keeps the
    whole thing affordable — the expensive part is slicing, and
    :func:`rsupport.overhang.slice_polygons` batches every height into a single
    pass.
    """

    def __init__(self, mesh, params: SupportParams, top_z: float | None = None):
        self.params = params
        self.pitch = max(float(params.collision_pitch), 1e-3)
        # The routing search tries a short list of lean angles, shallowest
        # first (see `types.strut_lean_range`). `max_move` stays the shallow
        # one for backward compatibility, and everything that has to be
        # conservative for *every* angle the search may try — the cell size,
        # the lattice margin — is sized off the whole list instead.
        self.leans = strut_lean_range(params)
        self.max_moves = self.pitch * np.tan(np.radians(self.leans))
        self.max_move = float(self.max_moves[0])

        lo, hi = mesh.bounds
        ceiling = float(hi[2] if top_z is None else max(top_z, lo[2] + self.pitch))
        self.n_layers = max(2, int(math.ceil(ceiling / self.pitch)) + 2)
        self.heights = np.arange(self.n_layers, dtype=np.float64) * self.pitch

        self.radii = self._radius_buckets()

        # The lattice only has to cover the model plus everything a strut could
        # be pushed out to. Past that ring nothing is ever blocked, so the old
        # lean-sized bed — tens of millimetres of empty margin in every
        # direction — would be rasterising air.
        #
        # The first term is what "off the lattice is always standable" costs:
        # the fattest bucket plus its clearance, which is the furthest the model
        # can reach out and block anything. The second is slack for a
        # nearest-point query landing near the edge, sized off the steepest
        # lean the search may reach for rather than just the default — the
        # search can ask for a bigger per-layer move than `max_move` alone
        # would suggest. Padding beyond that is quadratic in wasted cells.
        margin = (float(self.radii[-1]) + params.xy_clearance) + 2.0 * float(self.max_moves[-1])
        self._margin = margin
        self.bed = box(lo[0] - margin, lo[1] - margin, hi[0] + margin, hi[1] + margin)

        cell = self._cell_size(margin, lo, hi)
        self._lattice = _Lattice(
            (lo[0] - margin, lo[1] - margin), (hi[0] + margin, hi[1] + margin), cell
        )

        self._slack = self._lattice.cell * _SLACK_RATIO

        # How far out a distance is still worth measuring. Two callers set it:
        # `free`, which never asks past the fattest bucket plus its clearance,
        # and `room`, which sizes a base disc and so asks out to the widest foot
        # plus its own. Beyond this everything reads as unobstructed, which is
        # what it is.
        self._band = max(
            float(self.radii[-1]) + params.xy_clearance,
            params.foot_diameter * 0.5 + params.xy_clearance,
        ) + self._slack

        self._reach_cache: dict[tuple[int, int], np.ndarray] = {}
        # One region per (radius, layer) asked about. Every strut in the
        # scaffold is tested against the same two or three radii, so the same
        # layers come up over and over.
        self._free_cache: dict[tuple[int, int], RasterRegion] = {}
        self._build(mesh)

    def max_move_at(self, lean_idx: int) -> float:
        """How far a strut may travel sideways per layer at this lean bucket."""
        return float(self.max_moves[min(max(int(lean_idx), 0), len(self.max_moves) - 1)])

    # -- construction ------------------------------------------------------ #

    def _radius_buckets(self) -> np.ndarray:
        p = self.params
        lo = p.tip_diameter * 0.5
        hi = max(p.max_strut_diameter * 0.5, lo * 1.5)
        return np.geomspace(lo, hi, _RADIUS_BUCKETS)

    def _cell_size(self, margin: float, lo, hi) -> float:
        cell = max(self.params.nozzle_diameter * _CELL_RATIO, 1e-3)
        # The sweep dilates by one layer's travel, so the cell has to divide it
        # a few times over or rounding that radius down would stall the sweep.
        cell = min(cell, self.max_move / 3.0)

        span_x = float(hi[0] - lo[0]) + 2.0 * margin
        span_y = float(hi[1] - lo[1]) + 2.0 * margin
        n = (span_x / cell + 1.0) * (span_y / cell + 1.0)
        if n > _MAX_CELLS:
            cell *= math.sqrt(n / _MAX_CELLS)
        return cell

    def _build(self, mesh) -> None:
        lat = self._lattice
        # Slice just above each layer boundary: a slice exactly at z=0 catches
        # the model's base plane edge-on and comes back degenerate.
        sample = np.clip(self.heights + self.pitch * 0.02, 1e-4, None)
        sections = slice_polygons(mesh, sample)

        # Millimetres from every cell to the nearest solid cell, per layer. One
        # transform answers every radius bucket, which is the whole reason this
        # is cheaper than the polygon sweep it replaced.
        #
        # Only measured within a band around the cross-section. Past `_band` no
        # caller can tell a real distance from an infinite one — it is wider
        # than the fattest strut's reach and wider than a foot plus its
        # clearance — and on the upper layers of a sculpt, where the section is
        # a fraction of the footprint, that turns most of the transform into a
        # fill.
        self._dist = np.empty((self.n_layers, lat.ny, lat.nx), dtype=np.float32)
        pad = int(math.ceil(self._band / lat.cell)) + 2
        for i in range(self.n_layers):
            here = sections[i] if i < len(sections) else []
            above = sections[i + 1] if i + 1 < len(sections) else []
            merged = [g for g in (*here, *above) if g is not None and not g.is_empty]
            solid = self._rasterise(merged)
            self._dist[i] = np.float32(np.inf)
            if solid is None:
                continue
            rows = np.flatnonzero(solid.any(axis=1))
            cols = np.flatnonzero(solid.any(axis=0))
            y0 = max(int(rows[0]) - pad, 0)
            y1 = min(int(rows[-1]) + pad + 1, lat.ny)
            x0 = max(int(cols[0]) - pad, 0)
            x1 = min(int(cols[-1]) + pad + 1, lat.nx)
            # The window holds every solid cell, so distances measured inside it
            # are the same ones a whole-grid transform would give.
            self._dist[i, y0:y1, x0:x1] = ndimage.distance_transform_edt(
                ~solid[y0:y1, x0:x1], sampling=lat.cell
            ).astype(np.float32)

    def _rasterise(self, polygons) -> np.ndarray | None:
        """Mark every cell the cross-section touches.

        Two passes, because neither alone is safe. Testing cell *centres* fills
        the interior but loses any feature thinner than a cell — and losing
        solid is the one error that matters, since it would hand a strut a route
        straight through a blade. Walking the *outline* catches those: however
        thin a feature is, its boundary still crosses cells, so every sliver
        gets marked whatever its width.

        Dilating the centre hits instead would also catch them, but at the price
        of a full cell of phantom clearance everywhere — which the boundary pass
        does not cost, since a boundary cell straddles the real surface anyway
        and sits inside the half-cell margin ``_slack`` already carries.

        Returns None when the layer is empty, which lets the caller skip the
        transform rather than measure distances to nothing.
        """
        lat = self._lattice
        solid = np.zeros(lat.shape, dtype=bool)
        hit_any = False
        for poly in polygons:
            win = lat.window(poly.bounds)
            if win is None:
                continue
            rings = [
                np.asarray(r.coords, dtype=np.float64) for r in (poly.exterior, *poly.interiors)
            ]
            hit_any |= self._fill(rings, solid, win)
            hit_any |= self._mark_outline(rings, solid)
        return solid if hit_any else None

    def _fill(self, rings: list[np.ndarray], solid: np.ndarray, window) -> bool:
        """Mark every cell whose centre is inside, by scanline parity.

        Going along a row of the lattice, each edge crossed flips inside to
        outside; so drop a flip in the first cell past each crossing and run a
        parity along the row. Holes need nothing special — their edges flip it
        back. This replaces a point-in-polygon query per cell, which was half
        of what the field cost in a browser.

        Which side of the line a centre lying *exactly on* an edge falls does
        not matter: :meth:`_mark_outline` marks that cell either way.
        """
        lat = self._lattice
        sy, sx = window
        height, width = sy.stop - sy.start, sx.stop - sx.start

        a = np.concatenate([ring[:-1] for ring in rings])
        b = np.concatenate([ring[1:] for ring in rings])
        # The last row at or below each end. An edge crosses the rows after its
        # lower end up to its upper one, and because that is settled per
        # *vertex*, two edges meeting at one can never both claim a row there
        # or both miss it, however the arithmetic rounds.
        row_a = np.floor((a[:, 1] - lat._y0) / lat.cell).astype(np.intp)
        row_b = np.floor((b[:, 1] - lat._y0) / lat.cell).astype(np.intp)
        low = np.minimum(row_a, row_b)
        counts = np.abs(row_b - row_a)
        total = int(counts.sum())
        if total == 0:
            return False

        edge = np.repeat(np.arange(len(a), dtype=np.intp), counts)
        step = np.arange(total, dtype=np.intp) - np.repeat(np.cumsum(counts) - counts, counts)
        row = low[edge] + 1 + step
        t = (lat._y0 + row * lat.cell - a[edge, 1]) / (b[edge, 1] - a[edge, 1])
        x = a[edge, 0] + t * (b[edge, 0] - a[edge, 0])
        col = np.floor((x - lat._x0) / lat.cell).astype(np.intp) + 1

        row -= sy.start
        keep = (row >= 0) & (row < height)
        # One spare column takes the flips that land past the window's end.
        col = np.clip(col[keep] - sx.start, 0, width)
        flips = np.bincount(row[keep] * (width + 1) + col, minlength=height * (width + 1))
        inside = np.bitwise_xor.accumulate(
            (flips & 1).astype(bool).reshape(height, width + 1), axis=1
        )[:, :width]
        solid[window] |= inside
        return bool(inside.any())

    def _mark_outline(self, rings: list[np.ndarray], solid: np.ndarray) -> bool:
        """Stamp every cell a polygon's rings pass through.

        The rings are walked at half-cell steps, which is fine enough that
        consecutive samples cannot skip a cell.
        """
        lat = self._lattice
        marked = False
        for xy in rings:
            if len(xy) < 2:
                continue
            seg = xy[1:] - xy[:-1]
            steps = np.maximum(
                np.ceil(np.hypot(seg[:, 0], seg[:, 1]) / (lat.cell * 0.5)), 1.0
            ).astype(np.intp)

            # One densified point per step, without a Python loop over segments.
            total = int(steps.sum())
            which = np.repeat(np.arange(len(steps), dtype=np.intp), steps)
            offset = np.repeat(np.cumsum(steps) - steps, steps)
            t = (np.arange(total, dtype=np.float64) - offset) / np.repeat(steps, steps)
            pts = xy[:-1][which] + seg[which] * t[:, None]

            ix, iy, inside = lat.index(pts[:, 0], pts[:, 1])
            if inside.any():
                solid[iy[inside], ix[inside]] = True
                marked = True
        return marked

    def _free_stack(self, bucket: int) -> np.ndarray:
        return self._dist >= self._need(bucket)

    def _need(self, bucket: int) -> float:
        return float(self.radii[bucket]) + self.params.xy_clearance + self._slack

    def _reach_stack(self, bucket: int, lean_idx: int = 0) -> np.ndarray:
        """The reachability sweep for one radius and lean, computed on first use.

        Most builds only ever ask about a couple of radii — a tip and a shaft —
        and only ever escalate past the shallow default lean for the rare
        contact the default cannot route, so sweeping every combination up
        front would be paying for most of them twice over: once in time, once
        in the memory to hold them.
        """
        key = (int(lean_idx), int(bucket))
        cached = self._reach_cache.get(key)
        if cached is not None:
            return cached

        free = self._free_stack(bucket)
        # The transform measures exact Euclidean distance in cells, so this is
        # one layer's travel converted to the same units — neither rounded up
        # (which would claim more lean than a strut has) nor padded down.
        span_cells = self.max_move_at(lean_idx) / self._lattice.cell

        pad = int(span_cells)

        # Starts as `free`, and each layer loses whatever the one below cannot
        # hand up. Ground that was reachable a layer down stays reachable, so
        # the only cells in question are the ones that were not — the shadow
        # of whatever the model has going on below — and on most layers that
        # is a small patch or nothing at all.
        reach = free
        for i in range(1, self.n_layers):
            prev = reach[i - 1]
            doubtful = reach[i] & ~prev
            rows = np.flatnonzero(doubtful.any(axis=1))
            if not len(rows):
                continue
            cols = np.flatnonzero(doubtful.any(axis=0))
            y0, x0 = max(int(rows[0]) - pad, 0), max(int(cols[0]) - pad, 0)
            window = np.s_[y0 : int(rows[-1]) + pad + 1, x0 : int(cols[-1]) + pad + 1]
            # Padded by the reach of the disc, so every cell that could vouch
            # for a doubtful one is in the window with it.
            grown = _grow(prev[window], span_cells)
            reach[i][window] &= grown | ~doubtful[window]

        self._reach_cache[key] = reach
        return reach

    # -- lookup ------------------------------------------------------------ #

    def bucket(self, radius: float) -> int:
        """Index of the first sampled radius at least as fat as `radius`.

        Rounding up rather than to nearest: a strut judged against a radius
        smaller than its own could be routed into the model.
        """
        idx = int(np.searchsorted(self.radii, float(radius), side="left"))
        return min(idx, len(self.radii) - 1)

    def layer_of(self, z: float) -> int:
        return self._layer(round(float(z) / self.pitch))

    def _layer(self, layer: int) -> int:
        """Clamp to the layers there are. Plain ints: `np.clip` on a scalar
        costs more than everything else a lookup does."""
        return min(max(int(layer), 0), self.n_layers - 1)

    def free(self, bucket: int, layer: int) -> RasterRegion:
        key = (int(bucket), self._layer(layer))
        region = self._free_cache.get(key)
        if region is None:
            region = RasterRegion(self._dist[key[1]] >= self._need(bucket), self._lattice)
            self._free_cache[key] = region
        return region

    def reach(self, bucket: int, layer: int, lean_idx: int = 0) -> RasterRegion:
        layer = self._layer(layer)
        return RasterRegion(self._reach_stack(bucket, lean_idx)[layer], self._lattice)

    def standable(
        self, bucket: int, layer: int, to_plate: bool, lean_idx: int = 0
    ) -> RasterRegion:
        return self.reach(bucket, layer, lean_idx) if to_plate else self.free(bucket, layer)

    def room(self, xy, layer: int) -> float:
        """Fattest radius anything standing at `xy` on this layer could have.

        The bucketed ``free`` maps answer the question the other way round —
        given a radius, where may it stand — which is the right shape for
        routing a strut of known width. A base disc is the opposite case: it is
        placed wherever the shaft came down, and the question is how much of it
        fits. Buckets are far too coarse to answer that (they stop at
        ``max_strut_diameter``, and a foot is several times fatter), so this
        reads the distance to the model off the layer's transform and takes the
        clearance off it.
        """
        at = self._lattice.at(float(xy[0]), float(xy[1]))
        if at is None:
            return float("inf")
        gap = float(self._dist[self._layer(layer), at[1], at[0]])
        if not math.isfinite(gap):
            return float("inf")
        return max(0.0, gap - self.params.xy_clearance - self._slack)

    def room_at(self, xy: np.ndarray, layer: int) -> np.ndarray:
        """:meth:`room` for many positions on one layer, as ``(N, 2)``.

        Never more than is certain: a cell beyond `_band` only says that nothing
        is nearer than that, and one off the lattice that nothing is nearer than
        its margin. Somebody stepping outward has to be able to trust the step.
        """
        ix, iy, inside = self._lattice.index(xy[:, 0], xy[:, 1])
        gap = np.full(len(xy), min(self._band, self._margin), dtype=np.float64)
        gap[inside] = np.minimum(self._dist[self._layer(layer), iy[inside], ix[inside]], self._band)
        return np.maximum(0.0, gap - self.params.xy_clearance - self._slack)

    def contains(self, region: RasterRegion | None, xy) -> bool:
        if region is None or region.is_empty:
            return False
        return region.contains(xy)

    def nearest(self, region: RasterRegion, xy) -> np.ndarray:
        """Closest position in `region` to `xy`; `xy` itself if already inside."""
        return region.nearest(xy)
