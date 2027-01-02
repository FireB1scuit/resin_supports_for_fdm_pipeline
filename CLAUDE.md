# resin_supports_for_fdm_pipeline

Drop in any STL → it gets auto-oriented for printing and fitted with **resin-style
supports dimensioned for FDM** (thin shafts, tiny snap-off contact tips, diagonal
cross-links), then exported ready to slice. Runs two ways off one codebase: as a local
web app (FastAPI + a three.js viewer) and as a **serverless static site** where the whole
pipeline runs in the tab under Pyodide — see the two-front-ends rule below.

Full design: [docs/PLAN.md](docs/PLAN.md).

---

## Git rules — READ THIS BEFORE ANY GIT COMMAND

Remote: <https://github.com/FireB1scuit/resin_supports_for_fdm_pipeline>

1. **NEVER push to `main`.** Not `git push origin main`, not a force push, not a
   fast-forward, not "just this once". There is no situation in this project where
   pushing to `main` is correct.
2. **`main` only ever changes by merge.** Work lands on `main` through a pull request
   that gets merged. Nothing else touches it.
3. **All work happens on a branch.** Branch off `main`, name it
   `feat/…`, `fix/…`, `docs/…`, or `chore/…`.
4. **Push regularly.** Commit and push the working branch often — at minimum at the end
   of any response that changed code. No need to ask for confirmation to commit or push
   a *working branch*. Small, frequent commits over one big one.
5. Never use `--no-verify`, and never bypass signing.

Normal loop:

```bash
git checkout -b feat/my-thing && git add -A && git commit -m "..." && git push -u origin feat/my-thing
```

If a push to `main` is ever attempted, stop and open a PR instead.

---

## Project rules

- **Python 3.14**, on Windows. `numpy`, `scipy`, `trimesh`, `shapely`, `fastapi`,
  `uvicorn`. Do **not** add `embreex` or `manifold3d` — 3.14 wheels are unreliable and
  neither is needed (see PLAN.md: rays are all straight down; supports are concatenated,
  not boolean-unioned).
- **No Node.js.** The frontend is plain ES modules with a vendored `three.module.js`.
  Never introduce a build step, a bundler, or a `package.json`.
- **All support dimensions derive from `nozzle_diameter`** in `presets.py`. Never hardcode
  a millimetre value in geometry code. The one deliberate exception is the **base**
  (`foot_diameter`, `foot_height`): it answers to the build plate, not to the nozzle, and a
  plate needs the same square millimetres of contact whatever is extruding onto it. It is
  left at its default in `from_nozzle` on purpose — do not "fix" that by deriving it.
- **The self-printability invariant**: generated support geometry must not contain an
  overhang steeper than the printable limit. If our supports would need supports, the
  generator is broken. `tests/test_supports.py` enforces it exactly on constructed
  scenes.
  On a real sculpt there used to be a **measured residual**, guarded by
  `VIOLATION_BUDGET` in `tests/test_pipeline.py`: a few flat undersides where a support
  landed on a feature narrower than itself. Restricting supports to the plate took it
  from 0.2% to 0.023%, and moving the sample's head off the body axis took the rest, so
  the budget is now **zero** — measured over ~247k support faces on the polygon backend
  and ~240k on the raster one, every preset, flat and lifted. The budget is a
  measurement, not a target — if it rises something regressed, and if it falls, tighten
  it. Do not raise it to make a test pass.
- **Models arrive pre-posed.** The input STL is assumed to already be rotated the way it
  should print; the pipeline only sets it down on the bed. Auto-orientation exists in
  `orient.py` and is reachable from the CLI (`--auto-orient`) and from `POST /api/orient`,
  but is **opt-in** and must never be on the default path. The UI has no button for it —
  only the rotation rings and their degree boxes (`POST /api/rotate`) and the "file's pose"
  reset.
- **The plate is z=0, and by default the model is not on it.** `lift_height` (default
  5 mm, slider 0-20) floats the whole model and the scaffold carries it, exactly as a
  resin print does. Consequences, all of them load-bearing:
  - Anything asking "where is the floor" means **z=0**, never `mesh.bounds[0][2]`. That is
    `sampling.PLATE_Z`. Reading the floor off the mesh is what makes a lifted model's
    underside look supported when it is hanging in mid-air.
  - A lifted model's flat bottom is a 90 degree overhang like any other and gets contact
    points across its whole footprint. On a grounded model it is printed against glass and
    gets none. Both behaviours are pinned in `tests/test_sampling.py`.
  - The lift is a property of the *model*, not of the supports, so stage 1 applies it
    (`mesh_io.drop_to_bed(..., lift=)` / `mesh_io.set_lift`). The web session keeps the
    posed mesh at z=0 as `Session.grounded` and floats a copy, so moving the slider is a
    translation rather than another orientation search — but it does move every contact
    point, so stage 2 has to re-run with it.
- Geometry stages stay separate: `points` → `geometry` (with `orient` optional in front).
  The UI edits the point list between stages, so stage 3 must be cheap to re-run alone.
- **There are two support structures, and the resin scaffold is the default**
  (`resin.py`). It is an SLA support system — contact tip, angled arm, thin vertical
  shaft, base, cross-links — with FDM dimensions. **Trees** (`tree.py`) were added beside
  it in December 2026 because the owner asked for them; this rule used to say there was
  one structure and no selector. `SupportParams.support_style` picks, and
  `supports.build_supports` is the only place that reads it. Do not add a third.
  Keep the two apart: the scaffold is deliberately **not** an organic tree and nothing in
  it fuses into a thickening trunk. If a change makes its shafts merge and grow, it belongs
  in `tree.py`. `tests/test_resin.py::test_a_shaft_never_thickens_into_a_trunk` is the
  guard.
- **A tree keeps both of the scaffold's promises by the same means.** Its branches only
  ever step where the reachability sweep says (so nothing enters the model and nothing is
  stranded), and never further than `resin.furthest_step` (so nothing out-leans what
  prints). Two branches meet by the thinner one *ending on the trunk's axis*, where the
  trunk is wide enough to hide its end; that is what makes a tree closed shells with no
  underside showing. A trunk's width is capped by `trunk_diameter`, which also raises
  `max_strut_diameter`, since the field judges anything fatter as if it were that wide.
  Do not claim trees save plastic: measured on the samples they come to between the same
  and about a quarter more. What they do is reach more contacts from fewer feet.
  `resin.py` lofts its geometry from the ring/profile primitives in `supports.py`, so
  `supports.build_supports` imports `resin` *inside the function* — a top-level import
  would be circular.
- Resin cross-links are horizontal; ours cannot be, because no FDM printer bridges a
  horizontal strut hanging in air. `resin.link_angle` lays them at the shallowest angle
  inside the printable band. Adapting resin conventions to what a nozzle can do is the
  point of the project, so make the adaptation and say why — do not copy the resin value
  and hope.
- **Which shaft braces which is a decision about the whole field, not about one shaft.**
  A scaffold that holds the model up can still be miserable to look at and worse to cut
  away, so the arrangement is an output in its own right. Neighbours come from a Delaunay
  triangulation thinned by the Gabriel condition (`resin._neighbour_candidates`), so the
  graph is planar and nothing reaches over a shaft standing in between; the
  neighbour cap is spent globally, shortest link first (`resin._choose_links`), so
  bracing is even instead of going to whoever the loop reached first; and rung heights
  are a set of storeys shared by the whole field (`resin._link_storeys`): the minimal
  cover of every pair's window, so nothing has to fall off the grid to get braced, plus
  a ladder at `brace_interval`, **anchored at the bottom of the structure**, so a tall
  pair is tied all the way up instead of twice near the plate. Both halves are field-wide grids — that is what keeps the
  links lined up, and why stacking rungs does not undo the arrangement.
  `tests/test_resin.py` pins each of those. Do not put back a
  per-shaft "nearest few neighbours" loop, and do not lay the storeys on a fixed grid —
  the windows are narrow and a grid walks past most of them, which is the whole reason
  the heights are derived from the pairs.
  Tidiness yields to structure and only in that order: a shaft left with nothing may
  take a runner-up, and then reach past its own neighbours entirely
  (`resin._reach_further`), because a tall shaft in a thicket of stubs is exactly the
  one that needs a brace. Only a shaft with *nothing* gets either.
  **Having links is not the same as being held.** A link finishes at the height of the
  shorter shaft it ties, so a tall shaft among stubs is braced at its feet and free up
  top — the half that flexes. `resin._reach_higher` is the final pass and asks the only
  question that matters of every shaft: is anything holding the part that needs holding?
  It measures against the shaft's *topmost existing rung*, not against whether it has
  any, which is why the earlier passes cannot replace it. Judge changes here on the
  worst bare top run over the shafts taller than 10 mm — 10.9 mm on the Templar before
  this pass existed, 3.7 mm after, against a floor of `headroom + rise/2`.
  `_rung_heights` may also put one rung off the grid at each end of a pair's window,
  where the storey it can reach is a full rung short of its own floor or ceiling. Those
  two are the only off-grid rungs; do not add more.
- **Anchor the storey ladder at the bottom, never at the cover.** The cover is a
  stabbing of the windows, so when every shaft is much of a height — which is what a
  large `lift_height` gives you, all of them running plate to underside — it collapses
  to one storey in the *middle*, and a ladder counted from there leaves the lower half
  of every pillar bare. At a 20 mm lift on the Templar the lowest link sat 14.8 mm off
  the plate with the windows open from 1.5. Judge changes here on the lowest rung at a
  high lift, not just at the default 5 mm, where the bug barely shows.
- **Compare rung spacings with a tolerance.** Storeys an exact `brace_interval` apart
  come out a few ulp short of it tens of millimetres up, and a bare `>=` then drops
  rungs from the middle and top of a ladder. It looks exactly like a deliberate cut-off
  and cost a real debugging session. `tests/test_resin.py::test_a_ladder_does_not_lose_a_rung_to_a_rounding_tie`
  pins it; generate grids as `datum + k * interval` rather than by accumulation.
  A link's top end answers to the **shorter** of the two shafts it ties, never to the
  one it is climbing — otherwise a link from a stub to a tower carries on up the tower
  past the stub's own arms with nothing under it. Every constructed test scene has
  shafts of much the same height, where the two are the same number, so this is pinned
  on the sculpt in `tests/test_pipeline.py`.
  `brace_headroom` is the one support dimension deliberately **not** derived from the
  nozzle and deliberately 0 by default. It is spent out of a pair's window of linkable
  height, and that window is set by shaft *height* — a property of the model. A coarser
  nozzle makes shafts fatter, not taller, so nozzle-scaling it takes the same
  millimetres out of a shorter window: measured, one link diameter of headroom costs
  nothing at a 0.2 nozzle and a third of the lattice at 0.4. Do not "fix" that by
  deriving it in `from_nozzle`.
- **Nothing the generator builds may enter the model. This is a guarantee, not a
  preference**, and it covers every strut, not just the shafts:
  - A **shaft** is routed, not dropped. `resin._route_to_plate` walks the reachability
    maps in `avoidance.AvoidanceField` down a layer at a time, sliding sideways to the
    nearest still-reachable position wherever the column below is blocked. Because
    `reach[i] = free[i] ∩ reach[i-1].buffer(max_move)`, a position inside `reach` always
    has a successor within one layer's travel — so the descent needs no search, no
    backtracking, and cannot dead-end. Something directly below a contact is a reason to
    lean, never a reason to stop. Do not replace the sweep with a local "is there
    something below me" test, which cannot answer the question at all.
  - An **arm, tip or cross-link** is placed by geometry rather than routed, so it is
    asked: `resin._strut_clear` parity-tests it against the model and holds it
    `xy_clearance` clear. This is not optional decoration. The generator once let
    `_absorb_neighbours` hand a stubby shaft the arms of a contact 25 mm above it, and
    what got built was a 26 mm near-vertical spear through the middle of the sculpt —
    invisible to every shaft-only check in the suite.
  - A **base** is several times fatter than its shaft, and a routed shaft comes down hard
    against the clearance boundary of whatever it stepped around. `resin.mesh_standing`
    cuts away the part of it that would touch, `xy_clearance` short of the model, and
    leaves the rest at full width. It used to shrink the disc all the way round, which left
    the shafts closest to the model standing on their bare ends with no base at all; do not
    go back to that. The limit is worked out per corner and never grows with height, so
    the wall of the bite is upright and the foot stays printable; the cone is never let out
    past the disc under it, which would leave a lip hanging. Both styles use it. Overlap
    between feet at z=0 is still fine and deliberate — that is the raft.
  `tests/test_avoidance.py` pins the sweep; `tests/test_resin.py` pins the guarantees it
  buys, and samples shafts along `xy_at` rather than assuming one XY.
- **There are two collision backends and the polygon one is the default.** `avoidance.py`
  is only a selector; the sweep itself lives in `avoidance_polygon.py` (shapely) and
  `avoidance_raster.py` (boolean masks on a lattice). Both answer the same five questions
  through the same `Region` API, which is why `resin.py` never asks which it is holding.
  - The raster one exists for **one reason**: the polygon sweep cannot run under
    Emscripten. Its per-layer `buffer` → `difference` → `intersection` chain trips a GEOS
    overlay bug (`TopologyException: depth mismatch`) on the GEOS 3.12 that every Pyodide
    release ships, against the 3.13 a desktop shapely brings — and Emscripten turns that
    C++ exception into an unwind that `except BaseException` does not catch and the
    interpreter does not survive. Removing `simplify` does not help; nor does
    `shapely.set_precision`. Both were tried.
  - The raster field is **quantised** (and still a little slower on most scenes; the
    measured table is in `avoidance.py`), and the lattice rounds toward *refusing* a position
    rather than allowing one, which is what keeps the self-printability invariant intact
    (violations are 0 under both). It is not reliably the one that drops more, though:
    on the current sample neither drops anything on `mini_0.2`, and on `mini_0.2_dense`
    the raster one drops 6 against 9 — because refusing one route sends a shaft down
    another, and quantisation is not the only thing deciding whether that one lands.
    Hence two drop budgets in `tests/test_pipeline.py`; they are two measurements of two
    implementations, not a relaxation of one. Do not merge them.
  - `_SLACK_RATIO` in `avoidance_raster.py` is a **measured** bound (0.516 cells worst
    case, checked against exact `shapely.distance`), not the loose half-diagonal one. At
    the loose value the field refused supports the polygon sweep placed. Re-measure
    before touching it.
  - Run the suite both ways before pushing anything that touches either:
    `RSUPPORT_AVOIDANCE=raster pytest` forces the browser path on a desktop, which is
    otherwise only ever exercised where a failure is hardest to see.
- **`plate_only` is on by default: the build plate is the only landing.** A contact with
  no collision-free route down is left unheld and reported in `SupportBuild.warnings`,
  rather than propped off the sculpt. That trade is deliberate and measured in
  `tests/test_pipeline.py` as `PLATE_ONLY_DROP_BUDGET` (~2.9% worst preset on the sample
  mini, and nothing at all in the default floated pose). What is left unheld is the flat
  underside of the base disc, in the ring where the body capsule hangs below it and
  blocks the way down. It used to be dimples on the upper surface of the head, back when
  the sample stacked the head on the body axis; the head now stands off to the side in
  free air and is reached from below like anything else.
  Turning it off enables only the crude last-resort landing in `resin._drop_shaft`.
  Supports that *start* on the model — a shaft rooted on the sculpt and branching from
  there — are **not implemented**; the UI checkbox says so. Do not quietly implement them
  behind the flag.
- The base is a **disc, then a join cone**, not a plain cone. A cone is at its full width
  for exactly one layer, so what grips the glass is a ring of extrusion; the straight-walled
  disc is the part that sticks, and with a lifted model the discs of neighbouring supports
  overlap into what amounts to a raft. `supports.foot_profile` owns this and
  `tests/test_resin.py::test_the_bases_of_a_lifted_model_overlap_into_a_raft` pins it.
  The disc (`foot_diameter`/`foot_height`) and the join cone
  (`join_cone_diameter`/`join_cone_height`, `SupportParams.base_height` is their sum) are
  independent sliders, not one shape derived from the other — widening the disc for more
  bed adhesion must not puff the cone out with it, and the cone still appears at its own
  size when the disc is turned off (`foot_height=0`). The cone is clamped no wider than
  whatever it is standing on, since anything wider would flare outward going up.
- A flat downward face is a 90° overhang wherever it is, including buried inside another
  support. That is why arm joins and tip undersides are built with `cap_bottom=False`
  rather than stacking capped primitives.
- **Every junction gets a ball** (`supports.make_joint`, sized by `resin._joint_radius`).
  Supports are concatenated, not boolean-unioned, so the export is a soup of shells that
  merely *overlap* where an arm or a cross-link meets a pillar — and a thin tube crossing
  a pillar at a shallow angle overlaps it in a wedge of slivers, which slicers read as a
  hole in the corner. A closed ball on the junction point gives them solid to make the
  corner out of. It is an icosphere, not a ring loft: the rest of `supports.py` lofts
  horizontal cross-sections because their *profile* has to be controlled, and a sphere
  has no profile to argue about — what matters here is that no triangle is a sliver,
  which is exactly what a ring stack fails at as it closes on a pole.
  This is the **one exemption** from the rule above, and it is earned rather than
  assumed: the ball is sized to the pillar and centred on its axis, so there is shaft
  under every face of it. It may go as wide as the strut it is sealing — a cross-link is
  fatter than the top of a pillar and a ball that does not reach the strut's own surface
  seals nothing — but no wider than `Rp / cos(printable_overhang_deg)`, which is what
  keeps the lens standing proud of the shaft inside the overhang budget.
  `SupportBuild.joints` reports them as `(x, y, z, r)` rows; `printability_report`
  excuses faces buried in one, and
  `tests/test_resin.py::test_a_junction_ball_stays_inside_its_pillar` is what pays for
  that exclusion. Do not widen a ball past that cap, and do not excuse a buried face
  anywhere else.
  The struts themselves are still left **open** at their buried ends, so the export is
  not watertight (60 naked edges on the `table` scene). Capping them is now safe — a cap
  sits inside its ball — but it is a deliberate open question, not an oversight.
- **Nothing in the panel builds anything. The generate button is the only entry
  point into a stage.** It sits in the panel's pinned foot beside the result and the
  download, because those three are what the panel is for and none of them may be at the
  bottom of a scroll. A dial's `change` handler records how far back the next
  build has to start (`markStale`, scopes `geometry` < `points`) and stops there;
  `generate` in `app.js` is the one place `runPoints`/`runSupports` are called
  from. Do not add a listener that re-runs a stage — the six-sliders-six-rebuilds
  behaviour is what this replaced. Which dial costs what lives in the `DIAL_SCOPE`
  table, deliberately a table rather than a listener per dial: the per-dial version
  had quietly lost the `plate_only` checkbox, which had no listener at all and so
  changed nothing until some other dial was touched.
  Three things are exempt and each earns it. **Cut and Pose** change the *model*, not the
  supports, and are judged by eye; a cut leaves its pieces waiting for Generate and a pose
  drops the scaffold, exactly as a rotation does. **Rotation** applies at once, because a
  pose is chosen by eye and a slider that moves nothing until a second control is
  pressed cannot be used; it drops the scaffold as it goes, since that one was
  built for the old pose. **The lift** moves the model mesh locally in Z, which is
  exactly what the lift is, so the slider is not inert while it waits.
  A **preset** cannot be carried by the dials alone — the nozzle, the clearances
  and the printable limit have no slider — so the name rides on
  `state.pendingPreset` until the next stage-2 call spends it. Dropping that is
  how a preset silently only half-applies.
- **The settings are a drawing, and the drawing is the menu.** `static/anatomy.js` draws one
  small support to scale from the dials as they stand; its eight parts are the tabs, in the
  order the parts run from contact to plate. `PART_KEYS` in `app.js` says which dials belong
  to which part and what the server calls them; a new dial goes there, in `DIAL_SCOPE` and in
  its part's section of `index.html`. The drawing is an illustration: it may follow a dial
  while it is still moving, and it must never call a stage.
- **A hue means one thing, on the canvas and in the panel.** Grey model, orange support, cyan
  contact, red failure, green plate (and the generate button). The layer buttons carry those
  colours, so they are the legend; there is no separate one to cover the model with. The
  rotation rings' red/green/blue is the one exemption, recorded at the top of `index.html`.
- **Everything else wears Fire's Toolbox, and only its dark version.** The neutrals in
  `index.html`'s `:root` point at the kit's `--tb-*` variables (`static/toolbox/theme.css`,
  a copy of the hub's kit) and never repeat its hex values; buttons are the kit's keys; the
  3D view is a transparent canvas over `--tb-stage`. There is no light theme and no toggle —
  the hub's THEME.md drops a tool's light theme on joining, and having one is what made this
  page stop matching its neighbours. `tests/test_theme.py` pins it.
- **The mat's figures are true millimetres.** It is rebuilt at a new size (`buildMat`), never
  scaled, and only ever grows. It writes no depth and is one-sided, so nothing on it can
  flicker and the bases can still be seen from underneath. Its shadow is redrawn only when
  something in the scene moves: call `sceneChanged()`, not just `wake()`.
- **The camera moves only when asked.** Framing happens on the first model of a session and
  from the view buttons (`lookFrom`), never on selecting, rotating or adding.
- **The fast paths are exact, and that is the condition they exist on.** The slicer
  (`overhang._slice_segments`), the lattice dilation, nearest-cell search and scanline
  fill (`avoidance_raster._grow`, `RasterRegion.nearest`, `_fill`), the winding repair
  (`mesh_io._fix_winding`) and the per-component sampler each replaced a simple library
  call that was too slow. `tests/test_fast_paths.py` holds each one to the call it
  replaced, exactly. If one fails, fix the fast path; never loosen the comparison.
  Judge speed in the browser build, not on the desktop: a per-item Python loop costs
  several times more under Pyodide, and that is where people wait.
- **The viewer draws when something changes, not sixty times a second.** `wake()` in
  `app.js` keeps it drawing for a moment; any input event calls it, and so do the
  functions that change the scene. A heartbeat catches whatever forgets, so a missing
  `wake()` shows up as a half-second lag rather than a frozen picture: add the call,
  do not go back to a free-running loop.
- **A run can be stopped, and the button that starts it is the button that stops
  it.** The token in `app.js` (`active.stop` + an `AbortController`) is checked
  between stages *and* aborts the request in flight, and both halves are needed:
  the abort is what makes stopping immediate over HTTP, and the between-stages
  check is all there is under Pyodide, where a request is a synchronous call into
  a single-threaded interpreter and cannot be interrupted. So the serverless build
  waits out the stage it is in and says `stopping` while it does. Do not "fix"
  that by resolving early — the worker is busy either way, and letting a second
  run queue behind the first is worse than the wait.
- **The UI is served `Cache-Control: no-cache`** (`web.app._RevalidatingStatic`), and
  `/api/supports` reports override keys it does not recognise. Both exist for the same
  failure: `index.html` and `app.js` are separate files and this is a tool people leave
  open across restarts, so a browser is free to pair a new sidebar with a cached script
  — controls on screen with no listeners on them, which move, show their value, and do
  nothing. It is indistinguishable from a broken generator and cost a round of
  debugging the wrong layer. Do not "optimise" the header away.
  **A static host answers to nobody, so the bundle carries its own version of this
  guard**: `build_web.py` stamps every URL one bundled file uses to reach another with
  a hash of the bundle, so a deploy is a new set of URLs and a page can only load the
  scripts it shipped with. The same pairing on Pages showed up as a sample that would
  not load — a cached `app.js` toggling a class on `#work` after the markup dropped the
  element, dying in `busy()` before `upload()`'s own try block, so what reached the log
  was `could not load the sample: Cannot read properties of null (reading 'classList')`
  and nothing about caching. `$()` in `app.js` now throws by name for the same reason:
  a missing element is never a case to handle here, it is the two files being different
  generations, and the error should say so.
- **Cut and pose hand on an ordinary closed mesh** (`sections.py` finds the limb,
  `cutting.py` and `posing.py` do the work on top of `meshops.py`). Things to keep:
  - **No shapely overlays, no earcut, no boolean library** in those four files. The browser
    build has none that can be trusted; see the two collision backends above.
    `tests/test_cutting.py` checks the imports.
  - Both sides of a cut are closed with the *same* cap, so the halves fit and their volumes
    add up to the original's exactly. A connector that does not fit is made smaller or left
    out **and reported**, never forced.
  - A click finds the shortest outline round the limb, which on a tapering limb leans up to
    40 degrees; `sections._square_up` corrects it. Judge changes there on the sample
    figure and robot, not on cylinders, where the bug does not show.
  - A pose is absolute: the four numbers are where the joint *is*, always applied to the
    mesh it was picked in, and all zeros is exactly where it started.
  - A pose is the model the moment a dial lets go; Done only puts the tool down.
    **Other side never resets a moved joint**: the bend is kept as its own undo step
    and the other side is rigged on the posed model, round the ring carried to the
    plane that halves the bend (`posing.carry_section`). Ctrl+Z is how a pose is
    taken back, not switching sides.
  - `static/pose.js` moves the limb while it is dragged and `posing.deform` moves it for
    real. They are the same sums twice and `tests/test_posing.py` runs both through node
    where there is one. Change one and the model jumps when it is let go of.
  - **Pose points are the page's, not the server's.** Every joint picked is kept per
    model in `static/posepoints.js` and follows the model by itself: through a pose with
    the same `mover` sums as the preview, and through a turn, a new lift or an undone pose
    by reading where one triangle went. That last trick needs the served mesh to keep its
    triangles in order, which `tests/test_shaping.py` pins. If that test fails, the points
    land in the wrong place after a rotation — fix the order, do not drop the test.
- **A request reaches Python as JSON text in both front ends.** The worker used to convert it
  with `pyodide.toPy`, and Pyodide turns a `null` inside an object into its own `jsnull`,
  which is not None, so every setting the page left out was refused as a bad value. It
  failed in the hosted build only. `browser.Router.route` parses the text itself.
- **There are two front ends and the logic belongs to neither.** `web/core.py` holds every
  stage as a plain function over a `Session` and imports no fastapi. `web/app.py` is HTTP
  translation only; `web/browser.py` is the same routes dispatched in-process for the
  Pyodide worker. **Put behaviour in `core.py`** — a change made in one front end and not
  the other is a bug that only shows up on one of the two ways people run this.
  - `browser.py` answers *the same paths* as `app.py` on purpose, so `app.js` keeps every
    call site and only `static/transport.js` differs. Do not invent a second payload shape
    for the browser; two front ends that agree on paths are much harder to drift apart.
  - `tests/test_browser.py` asserts they agree (identical presets, identical summaries),
    not merely that each works. It also pins the error paths, because a browser build has
    no fastapi to turn a `raise` into a response — an uncaught exception kills the worker,
    so `Router.route` must return a status for every expected failure.
  - The hosted build runs the **raster** collision backend, so it can place a few more or fewer
    supports on a dense preset than the desktop does. That is a real difference in output;
    see the avoidance rule above.
- **`scripts/build_web.py` is not a frontend build step.** No bundler, no transpiler, no
  Node, no package.json — the CLAUDE.md rule above still holds and this respects it. It
  copies `static/`, rewrites the one line in `config.js` that selects the transport,
  zips the package so the worker can unpack it into a virtual filesystem the browser has
  no site-packages for, and stamps the cross-file URLs with a bundle hash (see the
  caching rule above). `tests/test_build_web.py` pins all four, because every way it can
  go wrong is silent — a bundle that still says `'http'` looks fine until it fetches an
  API that is not there, and one un-stamped URL looks fine until somebody's browser
  pairs it with the wrong deploy. `ASSET_LINKS` is a hand-kept list of what loads what,
  so a rename that leaves it behind fails the build rather than shipping a stale link.
- Run `pytest` before pushing.

## Layout

```
src/rsupport/
  types.py     shared dataclasses (SupportParams, SupportPoint, Orientation)
  presets.py   nozzle-derived parameter presets
  mesh_io.py   load / save STL, OBJ, 3MF
  raycast.py   grid-bucketed straight-down raycaster
  detail.py    per-face detail-density metric
  orient.py    candidate orientations + scoring
  overhang.py  overhang faces + per-layer island detection
  sampling.py  support point placement
  avoidance.py picks the collision backend; re-exports AvoidanceField/strut_lean
  avoidance_polygon.py  shapely reachability sweep — the default, and exact
  avoidance_raster.py   lattice reachability sweep — browser-only, see below
  supports.py  ring/profile primitives + build_supports, the stage-3 entry point
  resin.py     the scaffold itself — shafts, arms, tips, cross-links, trimmed bases
  tree.py      the other style: branches that join into trunks on the way down
  meshops.py   splitting, refining and capping triangle meshes with no boolean library
  sections.py  the cross-section of whatever limb was clicked
  cutting.py   parting a model there, with pins, dowels or magnet pockets; the fit test
  posing.py    bending, twisting and stretching a limb
  export.py    combined STL, separate STLs, two-object 3MF
  cli.py       headless CLI
  web/core.py     every stage, with no transport attached
  web/app.py      FastAPI in front of core — the served build
  web/browser.py  the same routes in-process — the hosted, serverless build
  web/static/     three.js viewer; transport.js picks which front end it talks to;
                  anatomy.js draws the support the settings hang off;
                  shaping.js is the Cut and Pose tools, pose.js the sums under Pose
                  posepoints.js keeps the joints picked in Pose, to go back to
  web/static/samples/   the models the page offers. The bundle carries them, so keep
                  each under 4 MB. 3DBenchy is CC0; the others were made here
scripts/build_web.py   assembles the static bundle
scripts/make_figure.py builds the jointed sample figure
```

## Commands

```bash
python -m pytest
RSUPPORT_AVOIDANCE=raster python -m pytest   # the browser's collision backend
python -m rsupport.cli supports samples/mini.stl -o out.stl
python -m rsupport.cli supports samples/mini.stl -o out.stl --lift 0   # set it down instead
python -m rsupport.cli supports samples/mini.stl -o out.stl --style tree
python -m rsupport.cli cut samples/mini.stl --at X Y Z -o part.stl     # also: pose, fit-test
python -m rsupport.web
docker compose up -d   # same app, containerised, on :8000
python scripts/build_web.py dist/          # the static, serverless bundle
python -m http.server -d dist 8000         # ...served like any other files
```

Merging to the **default branch** publishes the bundle to GitHub Pages via
`.github/workflows/pages.yml` — <https://fireb1scuit.github.io/resin_supports_for_fdm_pipeline/>.

**The default branch is `Master`, not `main`.** There is no `main` branch on the remote
and never has been; the git rules at the top of this file name one that does not exist.
Read every "`main`" in them as "the default branch". This matters beyond pedantry: a
workflow keyed to a branch name that is not the actual default never fires on a normal
merge, which is exactly how the first Pages deploy silently did nothing — and it
happened *again* as issue #28, months later, when the default branch was renamed from
the `feat/pipeline-foundation` this note used to name here to `Master` and nobody
updated `pages.yml`'s `on: push: branches:` list to match. Every PR after the rename
merged cleanly, the workflow simply never ran, and GitHub's own branch-source Jekyll
build had the site to itself for weeks with nothing here to say so. If the default
branch is ever renamed again, grep the repo for its old name — `pages.yml` is not the
only place that can quietly go stale this way.
The workflow gates on `tests/test_build_web.py` and `tests/test_browser.py` before
deploying, because a mis-built bundle loads fine and then fails every request. It is
a third *consumer* of `scripts/build_web.py`, never a second copy of what it does —
if the bundle needs to change, change the script.

**A branch is never published — test it on localhost.** Pages only ever builds the
default branch, and that is deliberate: nothing on a `feat/…` branch reaches the site, so
there is no branch preview to open. Do **not** add branches to the `on: push` list in
`pages.yml` to "see it live" — there is one site and every deploy overwrites it, so a
branch build quietly replaces the published app with unmerged work. Reproduce it locally
instead, and reproduce the *right one*: there are two front ends and they take two loops.

- **The served app** — `web/app.py`, http transport, polygon avoidance:

  ```bash
  python -m rsupport.web          # http://127.0.0.1:8000, add --port to run two
  ```

  Checking the branch out is the whole setup; the package is installed `-e`, and
  `_RevalidatingStatic` sends `no-cache`, so a JS edit needs only a refresh. This path
  never touches Pyodide, `browser.py` or the raster backend, so it working says nothing
  about whether the site will.

- **What Pages will actually serve** — `browser.py`, worker transport, raster avoidance:

  ```bash
  python scripts/build_web.py dist
  python -m http.server -d dist 8000
  ```

  `build_web.py` rewrites `config.js` to `'worker'`, so this is the real serverless build.
  Two things bite here. It is a copy, not a watcher: every edit to `static/` or to the
  package needs a rebuild before the tab can show it, and `dist/` is gitignored so a stale
  bundle from another branch sits there looking current. And `http.server` sends no cache
  headers, which used to bring back exactly the failure `_RevalidatingStatic` exists to
  prevent; the stamped URLs now cover it, since a rebuild changes them and the browser has
  nothing cached under the new names. `index.html` itself is still fetched by a fixed URL,
  so a hard-reload is still the reliable way to be sure you are looking at the rebuild.
  Pyodide itself comes from the CDN, so the first load needs network.

Before opening the PR, run what the workflow gates on — `python -m pytest
tests/test_build_web.py tests/test_browser.py` — and the whole suite the browser's way
(`RSUPPORT_AVOIDANCE=raster python -m pytest`; on PowerShell
`$env:RSUPPORT_AVOIDANCE='raster'; python -m pytest`), because the deployed bundle runs
the raster backend and nothing else exercises it. To hold a branch next to what is live,
`git worktree add ../rsfp-default Master` and build that into its own directory on
another port instead of stashing back and forth.

**What Pages serves is the app, not the docs — check it, don't assume it.** This is the
one failure here that a green workflow actively hides, and it has already happened once:
every `pages` run succeeded for weeks while the URL served a Jekyll rendering of
`README.md`.

The mechanism, because the obvious fixes are the ones that failed. Pages has a *source*:
"GitHub Actions" or "Deploy from a branch". On a branch source GitHub generates its own
**`pages build and deployment`** run on every push, builds `README.md` with Jekyll and
deploys it — so two pipelines publish to one site on every push and the later one wins,
which was Jekyll by a second or two. Setting the source to "GitHub Actions" is therefore
the whole fix: GitHub then stops generating that run and the race is gone rather than won.

**CI cannot set it.** `GITHUB_TOKEN`'s `pages: write` covers *deployments* only; the Pages
settings endpoints answer it `403 Resource not accessible by integration`, and
`actions/configure-pages` with `enablement: true` hits the same wall — and even with a
token would only *create* a missing site, never move an existing one off a branch. So the
source is a **one-time human setting**: Settings → Pages → Build and deployment → Source:
GitHub Actions. `pages.yml` still asks for it on every run (a PAT in the optional
`PAGES_SOURCE_TOKEN` secret makes the ask succeed), but only *warns* when refused: failing
there would stop the very deploy that fixes the site. `.nojekyll` in the bundle is a
different guard, for a different Jekyll — the one that would eat `_`-prefixed files inside
our own bundle.

Until that setting is changed, the deploy job **waits out GitHub's Jekyll run on the same
commit before deploying**, so ours is the deployment that lands last and the site is right
whichever way the setting is pointing. It is a workaround, not the fix — it costs a minute
per deploy and it only wins a race that should not be run — but it holds without anyone's
hand on Settings. Once the source is "GitHub Actions" there is no such run to wait for and
the step returns immediately.

**Never take a green deploy as evidence the site is right.** The deploy job's last step
fetches the published URL and fails unless it is our bundle — the root must not carry
Jekyll's `generator` tag, and `/config.js` must be there with `RSUPPORT_TRANSPORT` in it.
That check is the guard that actually holds; `tests/test_build_web.py` pins both it and
the source-setting step, so deleting either fails the run that would have deployed. When
touching `pages.yml`, Pages settings, or anything about publishing:

1. keep those two steps, and
2. open <https://fireb1scuit.github.io/resin_supports_for_fdm_pipeline/> after the run and
   confirm it is the app. `curl -s <url> | grep -c Jekyll` answers it in one line — any hit
   means the README is live again and the source has reverted. "Site not found" means Pages
   is off, or the source was just switched and no workflow deploy has landed yet.

One version pin worth knowing before bumping the Pages actions: **`upload-pages-artifact`
v4+ drops dotfiles**, which would silently take `.nojekyll` out of the bundle. v5 restores
them behind `include-hidden-files: true`. v3 is pinned here deliberately.

`Dockerfile` pins **3.12**, not 3.14, for the same wheel reason as above — every
dependency has a cp312 manylinux wheel, so the image needs no compiler. The
container runs `python -m rsupport.web` as its only process, so keep that
entrypoint working; `compose.yaml`'s `restart: unless-stopped` is what makes the
app come back with Docker.
