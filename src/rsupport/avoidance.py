"""Which collision backend answers "where may a support stand".

There are two, and they compute the same thing from the same slices:

* :mod:`rsupport.avoidance_polygon` — shapely regions, the original. Exact,
  usually a little faster, and the one every desktop and container build uses.
* :mod:`rsupport.avoidance_raster` — boolean masks on a lattice. Quantised,
  so a shade more conservative, and the only one that runs in a browser.

Two exist because the polygon sweep **cannot run under Emscripten at all**. Its
per-layer chain of ``buffer`` → ``difference`` → ``intersection`` trips a GEOS
overlay bug on the sculpts we test, and the GEOS that Pyodide ships is 3.12
against the 3.13 a desktop shapely brings. That would merely be a crash, except
Emscripten turns the C++ ``TopologyException`` into an unwind that passes
straight through the interpreter: ``except BaseException`` does not catch it,
and the whole Python runtime dies with it. There is no degrading gracefully and
no retrying, so the browser needs a backend that never calls those operations.

Measured on the desktop, stage 3 alone, against the polygon sweep. The first four
rows are the synthetic mini set down on the plate; the last two are floated at
the default lift:

==============  ========================  ==========================
scene           drops (polygon → raster)  build (polygon → raster)
==============  ========================  ==========================
mini_0.2        2 → 3                     0.32s → 0.56s
mini_0.25       1 → 1                     0.29s → 0.40s
mini_0.4        0 → 0                     0.21s → 0.24s
mini_0.2_dense  9 → 6                     0.66s → 0.90s
lifted          0 → 0                     0.30s → 0.57s
templar         12 → 12                   0.53s → 0.49s
==============  ========================  ==========================

Violations are 0 under both: every difference lands on *dropped contacts*, the
safe side, because the lattice rounds toward refusing a position. Speed no longer
separates them by much. The polygon field stays the default because it is exact
rather than quantised, and still the quicker of the two on most scenes.

**A browser build therefore does not always place the same supports the desktop
does**, and on a dense preset the counts can differ either way. That is a real difference in output, not a rounding
detail, and it is the price of the thing running client-side at all.
"""

from __future__ import annotations

import os
import sys

from .avoidance_polygon import PolygonAvoidanceField, PolygonRegion
from .avoidance_raster import RasterAvoidanceField, RasterRegion
from .types import strut_lean

__all__ = [
    "AvoidanceField",
    "PolygonAvoidanceField",
    "PolygonRegion",
    "RasterAvoidanceField",
    "RasterRegion",
    "backend_name",
    "select_backend",
    "strut_lean",
]

#: Override the automatic choice — ``polygon`` or ``raster``. Set it to run the
#: suite against the backend this platform would not otherwise pick, which is
#: the only way the browser path gets tested on a desktop.
_ENV_VAR = "RSUPPORT_AVOIDANCE"

_BACKENDS = {
    "polygon": PolygonAvoidanceField,
    "raster": RasterAvoidanceField,
}


def select_backend(name: str | None = None) -> type:
    """The collision field class for `name`, or for this platform.

    Emscripten gets the raster field because the polygon one cannot survive
    there; everything else gets the polygon field because it is exact
    and usually a little faster.
    """
    if name is None:
        name = os.environ.get(_ENV_VAR) or (
            "raster" if sys.platform == "emscripten" else "polygon"
        )
    name = name.strip().lower()
    if name not in _BACKENDS:
        raise ValueError(
            f"unknown avoidance backend {name!r} — expected one of {sorted(_BACKENDS)}"
        )
    return _BACKENDS[name]


def backend_name(cls: type | None = None) -> str:
    cls = cls or AvoidanceField
    return "raster" if cls is RasterAvoidanceField else "polygon"


#: Bound to a class, not a factory, so annotations and ``isinstance`` still work
#: and every existing ``from .avoidance import AvoidanceField`` keeps its
#: meaning.
AvoidanceField = select_backend()
