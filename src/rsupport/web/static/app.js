import * as THREE from 'three';
import { OrbitControls } from './OrbitControls.js';
import { STLLoader } from './STLLoader.js';
import { api, postJSON, download, isServerless, onProgress, warmUp } from './transport.js';
import { drawAnatomy, partsFor, PARTS } from './anatomy.js';
import { createShaping } from './shaping.js';

// ---------------------------------------------------------------- state
//
// A tab can hold more than one uploaded model now (see the `models` section
// below). Everything that used to be a single flat field on `state` — the
// points, the dial-fed settings, the stale flag, the lift, the meshes — is per
// model, so it lives on a `ModelEntry` instead: `state.models` holds one per
// upload, keyed by sid, and `state.activeSid` says which one the *selected*
// model is. `active()` is that lookup.
//
// "Selected" is narrower than it first was, and the line is worth being exact
// about, because three different things sit on either side of it:
//
//   - Selected means the sidebar, the gizmo, and the click gestures. Those
//     genuinely act on one model, because there is one set of dials and one
//     pointer.
//   - The view chips do not. Each is a statement about a layer across the whole
//     plate — see applyVisibility, which still tells the selected model apart,
//     but with material rather than visibility.
//   - Neither does the generate button. One press builds every loaded model,
//     each from its own `ModelEntry.settings` and to its own staleness — see
//     generate/runBatch. Every stage function therefore takes the model *and*
//     the settings to build it with, rather than reaching for `active()` and
//     the sliders.

const state = {
  workspaceId: null,   // groups every model this tab has uploaded — see core.Workspace
  models: new Map(),   // sid -> ModelEntry
  order: [],           // sids in upload order, for the model chips and the layout
  activeSid: null,      // which model every stage call currently targets
  presets: null,        // every preset the server knows, by name — shared across models
  //: The preset the dropdown is currently naming. Shared rather than
  //: per-model, the same way the printer a preset describes is shared across
  //: whatever parts get dropped into one tab: choosing "0.6mm nozzle" for one
  //: model is choosing it for the next upload too, not just for the model on
  //: screen when the dropdown was touched.
  presetName: null,
  busy: false,
  //: Models that were cut up, by sid: the model itself, put away whole, and the
  //: sids of the pieces standing in for it. This is what undoing a cut undoes.
  cuts: new Map(),
  //: A fixed spacing scheme, not a bin-packing one: each new model's group is
  //: shifted just far enough clear of the one before it. Good enough to keep
  //: several test models from overlapping in the viewport; it is a client-side
  //: display offset only and is never sent to the server, which still only
  //: ever sees each model in its own local frame (see switchModel/upload).
  layoutRight: 0,
};

const LAYOUT_GAP = 15; // mm between one model's footprint and the next

//: How many hand edits ctrl-Z can walk back, per model.
const UNDO_DEPTH = 32;

/** Everything the pipeline stages produce for one uploaded model, plus the
 *  three.js objects that show it. Kept alive for as long as the model is —
 *  switching the active model never disposes or re-fetches any of this, it
 *  only changes which entry the rest of the app reads and writes. That is
 *  what makes "click a model to make it active" cheap: the model you switch
 *  back to is still exactly as you left it. */
class ModelEntry {
  constructor(sid, name, summary) {
    this.sid = sid;
    this.name = name;
    this.summary = summary;
    //: Its own group so several models can share one scene without their
    //: geometry landing on top of each other — see layoutRight above. Every
    //: mesh this model owns is a child of this group and nothing else.
    this.group = new THREE.Group();
    world.add(this.group);
    this.modelMesh = null;
    this.supportMesh = null;
    this.overhangMesh = null;   // the checkered overlay — see loadOverhang/buildOverhangOverlay
    this.markers = [];   // one InstancedMesh per flavour; .userData.at maps back to points

    this.points = [];
    this.dropped = new Set();
    this.history = [];
    //: Joints posed on this model so far, each one press of undo.
    this.poses = 0;
    //: The model this one was cut out of, if it was.
    this.cutFrom = null;
    //: Stands in for modelMesh while a joint is being moved (shaping.js).
    this.posing = null;

    this.params = null;
    //: This model's own dial values, in the shape `overrides()` returns.
    //:
    //: The sidebar has one set of sliders and there are several models, so the
    //: panel can only ever be showing one of them — the active one. That makes
    //: the sidebar the live truth for the active model and a lie about every
    //: other, which matters the moment one press builds them all: without this
    //: field the whole plate would quietly be built out of whichever model
    //: happened to be selected. So the sidebar is copied in here whenever it
    //: changes or the active model is about to change (see captureSettings),
    //: and `settingsFor` hands each model its own values back.
    this.settings = null;
    this.preset = null;
    this.pendingPreset = null;
    this.size = null;
    this.overhangArea = null;
    this.volume = null;
    //: The full stage-3 response from the last successful build, kept so
    //: switching back onto this model can redraw its stats line without a
    //: fresh build, and so the plate's totals can include it while some other
    //: model is selected — see renderStats and switchModel.
    this.lastBuild = null;

    //: What this model's view no longer answers for, worst case, since its
    //: last build. Same meaning as the old single-model `state.stale`.
    this.stale = null;
    //: The lift baked into this model's mesh on screen — see refloat.
    this.lift = null;
    //: The absolute rotation last applied to this model, so switching back to
    //: it shows the pose it is actually sitting in rather than 0/0/0.
    this.rotation = { rx: 0, ry: 0, rz: 0 };
  }
}

/** The model every existing single-model function currently means by "the"
 *  model — null before anything has been uploaded. */
function active() {
  return state.activeSid ? state.models.get(state.activeSid) : null;
}

/** Every element this file reaches for is one the page is expected to have, so
 *  a miss is never a case to handle — it means the script and the markup are
 *  not the same generation. That happens for real: a browser holding a cached
 *  `app.js` against a freshly deployed `index.html` (or the reverse) runs code
 *  against a page it was never written for. Left alone it surfaces a few frames
 *  later as "Cannot read properties of null", naming neither the element nor
 *  the cause; the bundle stamps its asset URLs to stop the mismatch happening
 *  at all, and this says so plainly if one ever slips through. */
const $ = (id) => {
  const el = document.getElementById(id);
  if (!el) throw new Error(`no #${id} on the page — reload to pick up a matching app.js`);
  return el;
};
const loader = new STLLoader();

// ---------------------------------------------------------------- scene

const canvas = $('canvas');
// Transparent, so the stage light behind the canvas (--tb-stage in index.html)
// is the backdrop: the 3D view stands in the same room as every other tool.
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));

const scene = new THREE.Scene();

// Everything downstream is Z-up, because that is how print beds work. Telling
// three.js the same avoids transposing coordinates on every message.
const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 4000);
camera.up.set(0, 0, 1);
camera.position.set(70, -95, 65);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;

// Turned down from 1.5 + 1.9. The old pair drove the support orange to
// near-white on every face pointing at the key, which flattened a field of
// round shafts into one bright mass — the exact thing you are trying to read.
scene.add(new THREE.HemisphereLight(0xf4f7ff, 0x5f6f69, 1.5));
const key = new THREE.DirectionalLight(0xfff6ea, 1.75);
key.position.set(60, -80, 120);
scene.add(key, key.target);
const rim = new THREE.DirectionalLight(0xa8bcff, 0.45);
rim.position.set(-70, 60, 30);
scene.add(rim);

// The model casts a shadow on the mat, and only on the mat. It is not there for
// atmosphere: by default the model floats, and without something under it there
// is no telling a model hanging 5 mm up from a smaller one sitting further
// away. The shadow map is redrawn when the scene changes and never because the
// camera moved — on a dense sculpt it costs as much as a frame does.
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.shadowMap.autoUpdate = false;
key.castShadow = true;
key.shadow.mapSize.set(2048, 2048);
key.shadow.radius = 3;

/** Something that casts a shadow has moved, appeared or gone. */
function sceneChanged() {
  renderer.shadowMap.needsUpdate = true;
  wake();
}

// ---------------------------------------------------------------- the mat
//
// The plate is a cutting mat: ruled every 10 mm, heavier every 50, numbered
// along all four edges from the front left corner. Its figures are true, which
// is why it is rebuilt at a new size rather than scaled when a bigger model
// arrives — a scaled ruler is a ruler that lies.
//
// None of it writes depth. The sheet, the lines and the shadow all lie on the
// same plane and are simply painted in that order, so they cannot flicker
// against each other however far out the camera goes. And it is one-sided on
// purpose: from underneath it is not there, so you can still look up at the
// bases.
//
const MAT_STEP = 20;        // mm the mat grows by; twice the ruling, so 0 stays on a line
const MAT_MIN = 120;
const MAT_BORDER = 7;       // mm of margin round the ruling, where the figures go
let matSize = 0;
let matGroup = null;

function cssColor(name) {
  return new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim());
}

/** One quad per figure, all cut from a single strip of drawn numerals. */
function matNumerals(size, color) {
  const n = size / 10 + 1, half = size / 2;
  const cw = 96, ch = 48, cols = 10;
  const cv = document.createElement('canvas');
  cv.width = cw * cols; cv.height = ch * Math.ceil(n / cols);
  const c = cv.getContext('2d');
  c.fillStyle = '#fff'; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.font = `600 38px Barlow, "Segoe UI", sans-serif`;
  const pos = [], uv = [];
  const put = (i, x, y, turn) => {
    const h = 2.6, w = h * cw / ch, cos = Math.cos(turn), sin = Math.sin(turn);
    const u0 = (i % cols) / cols, v1 = 1 - Math.floor(i / cols) * ch / cv.height;
    const u1 = u0 + 1 / cols, v0 = v1 - ch / cv.height;
    const corner = (a, b) => pos.push(x + a * cos - b * sin, y + a * sin + b * cos, 0);
    corner(-w / 2, -h / 2); corner(w / 2, -h / 2); corner(w / 2, h / 2);
    corner(-w / 2, -h / 2); corner(w / 2, h / 2); corner(-w / 2, h / 2);
    uv.push(u0, v0, u1, v0, u1, v1, u0, v0, u1, v1, u0, v1);
  };
  const out = half + MAT_BORDER * .52;
  for (let i = 0; i < n; i++) {
    c.fillText(String(i * 10), cw * (i % cols + .5), ch * (Math.floor(i / cols) + .54));
    const at = i * 10 - half;
    put(i, at, -out, 0);
    put(i, at, out, 0);
    put(i, -out, at, Math.PI / 2);
    put(i, out, at, Math.PI / 2);
  }
  const tex = new THREE.CanvasTexture(cv);
  tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  return new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map: tex, color, transparent: true, depthWrite: false }));
}

function buildMat(size) {
  if (matGroup) {
    scene.remove(matGroup);
    matGroup.traverse((o) => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
  }
  matSize = size;
  matGroup = new THREE.Group();
  const half = size / 2, edge = half + MAT_BORDER, r = 5;

  const outline = new THREE.Shape();
  outline.moveTo(-edge + r, -edge).lineTo(edge - r, -edge).quadraticCurveTo(edge, -edge, edge, -edge + r)
    .lineTo(edge, edge - r).quadraticCurveTo(edge, edge, edge - r, edge)
    .lineTo(-edge + r, edge).quadraticCurveTo(-edge, edge, -edge, edge - r)
    .lineTo(-edge, -edge + r).quadraticCurveTo(-edge, -edge, -edge + r, -edge);
  const sheet = new THREE.Mesh(new THREE.ShapeGeometry(outline),
    new THREE.MeshBasicMaterial({ color: cssColor('--mat'), depthWrite: false }));

  const minor = [], major = [];
  for (let i = 0; i <= size; i += 5) {
    const at = i - half;
    // Half-centimetre ticks reach a little way in; whole ones run right across.
    if (i % 10) {
      const t = half - 1.6;
      minor.push(at, -half, 0, at, -t, 0, at, half, 0, at, t, 0, -half, at, 0, -t, at, 0, half, at, 0, t, at, 0);
    } else {
      // Heavy lines count out from the middle, so the cross a model is dropped
      // onto is always one of them whatever size the mat has grown to.
      const heavy = i === 0 || i === size || Math.round(at) % 50 === 0;
      (heavy ? major : minor).push(at, -half, 0, at, half, 0, -half, at, 0, half, at, 0);
    }
  }
  const ruling = (pts, name) => new THREE.LineSegments(
    new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(pts, 3)),
    new THREE.LineBasicMaterial({ color: cssColor(name), depthWrite: false }));

  const shadow = new THREE.Mesh(new THREE.PlaneGeometry(edge * 2, edge * 2),
    new THREE.ShadowMaterial({ opacity: .34, depthWrite: false }));
  shadow.receiveShadow = true;

  [sheet, ruling(minor, '--mat-line'), ruling(major, '--mat-line-2'),
   matNumerals(size, cssColor('--mat-ink')), shadow].forEach((o, i) => {
    o.renderOrder = i - 10;
    o.position.z = -0.02;
    matGroup.add(o);
  });
  scene.add(matGroup);

  const cam = key.shadow.camera;
  cam.left = cam.bottom = -edge * 1.15;
  cam.right = cam.top = edge * 1.15;
  cam.near = 1;
  cam.far = 160 + size * 3;
  key.position.set(.38, -.5, .78).multiplyScalar(80 + size);
  cam.updateProjectionMatrix();
  sceneChanged();
}

const world = new THREE.Group();
scene.add(world);

const MAT = {
  // Darker than it was (0x9aa3af): the model is the ground the scaffold stands
  // against, and at the old value it was the brightest thing on screen — it
  // competed with the panel text and left the supports nowhere to go.
  model: new THREE.MeshStandardMaterial({ color: 0x8b939c, roughness: 0.72, metalness: 0.04, flatShading: false }),
  // The other models sitting in the scene while one is active — dim and a
  // little translucent, so the eye settles on the active model and the
  // scaffold on it, and the rest read as "there, and clickable" rather than
  // competing for attention.
  modelInactive: new THREE.MeshStandardMaterial({
    color: 0x9aa3a5, roughness: 0.85, metalness: 0.0, transparent: true, opacity: 0.5,
  }),
  supports: new THREE.MeshStandardMaterial({ color: 0xee7623, roughness: 0.6, metalness: 0.05 }),
  // Every model's scaffold is on screen at once now (the view chips are global
  // — see applyVisibility), so the inactive ones get the same treatment their
  // models do. Orange is the loudest thing in the scene; three sculpts' worth
  // of it at full strength would bury the one being worked on, which is the
  // whole point of the active/inactive distinction.
  supportsInactive: new THREE.MeshStandardMaterial({
    color: 0xc98a5c, roughness: 0.7, metalness: 0.0, transparent: true, opacity: 0.5,
  }),
  // Contact points come in two flavours and the difference has to be readable
  // at a glance. Held ones are washed out on purpose — there are hundreds of
  // them and they are covering the model, so they have to stay out of the way
  // of the surface underneath. Unheld ones are solid and a touch bigger: those
  // are the ones worth looking at, and there are usually only a handful.
  // Cyan, not red. Red used to mean both "a normal contact you can click off"
  // and "nothing could reach this" — two meanings a shade apart, sitting on
  // orange supports, which is why the legend needed two lines to separate them.
  // Cyan is as far from both the grey model and the orange scaffold as this
  // scene gets, and it leaves red saying only one thing.
  point: new THREE.MeshBasicMaterial({
    color: 0x1fbfe8, transparent: true, opacity: 0.7, depthWrite: false,
  }),
  pointDropped: new THREE.MeshBasicMaterial({ color: 0xff3b30 }),
};

const show = { model: true, supports: true, points: false, wire: false, overhang: false };

/** Follow the canvas's CSS size. True when it actually moved.
 *
 *  Compared against what the renderer was last told, never against
 *  `canvas.width`: that one is in device pixels, so on any display scaled away
 *  from 100% the two never match and the whole drawing buffer gets thrown away
 *  and reallocated on every single frame. */
const drawn = new THREE.Vector2(-1, -1);
function resize() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (drawn.x === w && drawn.y === h) return false;
  drawn.set(w, h);
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  return true;
}

//
// A frame is drawn when something could have changed, not sixty times a second
// regardless. A plate of dense sculpts is millions of triangles, and redrawing
// them all behind an unattended tab takes the machine away from the build that
// is running next to it.
//
// "Could have" is deliberately generous, because a missed redraw looks like a
// broken control and an unneeded one costs a frame. Any input anywhere on the
// page keeps it drawing for a moment, so nothing that happens *in response to*
// one needs to say so; the camera says for itself when it is still gliding; and
// what arrives later, off a request, calls `wake`. The slow heartbeat is behind
// all of that, so the worst a forgotten `wake` can do is show up late.
//
const AWAKE_MS = 400;
const HEARTBEAT_MS = 500;
let awakeUntil = 0;
let lastDraw = -Infinity;
let flight = null;       // a camera move in progress — see lookFrom
let glides = [];         // pieces of a cut on their way apart — see slideInto

function wake() { awakeUntil = performance.now() + AWAKE_MS; }

for (const ev of ['pointerdown', 'pointermove', 'pointerup', 'wheel', 'keydown', 'keyup',
                  'input', 'change', 'click', 'focus']) {
  addEventListener(ev, wake, { capture: true, passive: true });
}

function tick() {
  requestAnimationFrame(tick);
  const now = performance.now();
  const resized = resize();
  const flying = fly(now) | glide(now);
  const moved = controls.update() || flying;
  if (!resized && !moved && now > awakeUntil && now - lastDraw < HEARTBEAT_MS) return;
  lastDraw = now;
  renderer.render(scene, camera);
}
tick();

// ---------------------------------------------------------------- logging

function log(msg, cls = '') {
  const el = document.createElement('div');
  el.className = cls;
  el.textContent = msg;
  $('log').appendChild(el);
  $('log').scrollTop = 1e9;
  // The collapsed strip shows the newest line, so the panel can stay shut and
  // still be current. Expanded, the strip and the list say the same thing,
  // which is fine — it is one line of duplication for a section that is
  // usually closed.
  const tail = $('logtail');
  tail.textContent = msg;
  tail.className = cls;
  // While a run is going the generate button says which stage it is in rather
  // than a generic "working" — the stage names are already being written here,
  // and "placing support points" is a more useful thing to be told than that
  // the app is busy. Only a run: an upload or an export leaves the button
  // alone, because neither is something the button started.
  if (activeRun) setWorking(msg);
  $('busytext').textContent = msg.trim();
  // With nothing loaded the panel is not where anybody is looking, so a file
  // that would not open says so on the card that asked for it.
  if (!state.order.length) $('dropmsg').textContent = cls === 'e' ? msg : '';
}

/** The generate button's label while it is running. The trailing ellipsis the
 *  log uses to mean "in progress" is redundant next to a spinner. */
function setWorking(msg) {
  $('genlabel').textContent = (msg || 'working').replace(/\s*…\s*$/, '');
}

/** Two flavours of wait, because they interrupt differently.
 *
 *  `heavy` washes the canvas out, and is for the times there is nothing on it
 *  worth looking at: the first load, and the Pyodide warm-up. Everything else
 *  — a build, an export — is a wait during which watching the scaffold change
 *  is the entire point, so it gets a bar under the panel header, a spinner on
 *  the generate button, and leaves the viewport alone. Dimming the stage on
 *  every rebuild read as a flicker and hid the answer. */
function busy(on, heavy = false) {
  wake();
  state.busy = on;
  $('prog').classList.toggle('on', on);
  $('busy').classList.toggle('on', on && heavy);
  paintGenerate();
}

// ---------------------------------------------------------------- api

// `api`, `postJSON` and `download` come from transport.js, which is either
// fetch against the FastAPI app or postMessage to a Pyodide worker running the
// whole pipeline in this tab. Both answer the same routes, so nothing below
// this line knows or cares which is in use.

// ------------------------------------------------------------ geometry io

async function loadSTL(m, url, kind, signal) {
  const buf = await (await api(url, { signal })).arrayBuffer();
  const geom = loader.parse(buf);
  geom.computeVertexNormals();

  const mesh = new THREE.Mesh(geom, kind === 'model' ? MAT.model : MAT.supports);
  mesh.castShadow = true;
  if (kind === 'model') {
    if (m.modelMesh) { m.group.remove(m.modelMesh); m.modelMesh.geometry.dispose(); }
    m.modelMesh = mesh;
    // The overlay is built from this geometry's own vertex positions (see
    // buildOverhangOverlay), so a new model mesh strands the old one — face
    // indices from the previous pose mean nothing against this one.
    clearOverhangOverlay(m);
  } else {
    if (m.supportMesh) { m.group.remove(m.supportMesh); m.supportMesh.geometry.dispose(); }
    m.supportMesh = mesh;
  }
  m.group.add(mesh);
  applyVisibility();
  // The overlay is not a build stage and has no scope of its own — it just
  // has to survive the model mesh being replaced out from under it, so it is
  // refetched here rather than left stale until somebody happens to retoggle
  // it.
  // …and for whichever model this mesh belongs to, active or not: the chip is
  // global, so a model rebuilt in the middle of a batch owes a fresh overlay
  // exactly as the selected one does.
  if (kind === 'model' && show.overhang) await loadOverhang(m, signal);
  // Same reasoning as the overlay: the gizmo is built off this mesh's own
  // bounding box (see buildGizmo), so a replaced mesh strands it exactly the
  // way a replaced pose strands the overlay — refresh it here rather than
  // leaving it pointing at geometry that no longer exists. This is also what
  // picks the gizmo back up after a rotation commit's own reload.
  if (kind === 'model' && m.sid === state.activeSid) refreshGizmo();
  return mesh;
}

/** How big the mat has to be for what is standing on it. Separate from framing
 *  on purpose: a model twice the size of the mat has to make the mat bigger
 *  whether or not anybody wants the camera moved. */
function fitPlate(m) {
  if (!m?.modelMesh) return;
  // Everything on the plate, not just the model that arrived last: they share
  // it, and they are laid out side by side rather than on the middle.
  const all = plateBounds();
  const reach = Math.max(-all.min.x, all.max.x, -all.min.y, all.max.y);
  const size = Math.max(MAT_MIN, Math.ceil((reach * 2 + 24) / MAT_STEP) * MAT_STEP);
  // Only ever outward: a mat that shrank back when a model was moved inward
  // would make every other model look as if it had moved too.
  if (size > matSize) buildMat(size);
  // Same rule for the clip planes, and for the same reason: a big model added
  // to a scene framed on a small one would otherwise be clipped away, and
  // fixing that by reframing is precisely what this is here to avoid.
  const r = Math.max(all.getSize(new THREE.Vector3()).length(), 10);
  if (r * 40 > camera.far) { camera.far = r * 40; camera.updateProjectionMatrix(); }
}

/** The box round every loaded model, down to the plate they stand over. */
function plateBounds() {
  const box = new THREE.Box3();
  for (const m of state.models.values()) {
    if (!m.modelMesh) continue;
    // Asked straight after a model is moved, before a frame has been drawn.
    m.group.updateWorldMatrix(true, true);
    box.expandByObject(m.modelMesh);
  }
  if (!box.isEmpty()) box.min.z = Math.min(box.min.z, 0);
  return box;
}

/** Point the camera at this model.
 *
 *  Deliberately rare. The camera belongs to whoever is looking through it: a
 *  view is chosen by orbiting to it, and every automatic reframe throws that
 *  choice away — which is worst exactly where it used to happen most, on
 *  selecting another model and on committing a rotation, both of which are
 *  judged by eye against the view you just set up. So this is called on the
 *  first model of a session and nowhere else: there is nothing on screen then,
 *  and no view of it to lose. Moving it on request is what the camera buttons
 *  are for — see lookFrom. */
function frameModel(m) {
  if (!m?.modelMesh) return;
  fitPlate(m);
  lookFrom(new THREE.Vector3(.75, -.95, .6), true);
}

//
// The camera buttons. Automatic reframing is ruled out above, which left no way
// back at all from a view that had been orbited or zoomed into a corner; these
// are the way back, and they only ever move the camera because they were asked.
//
const VIEWS = {
  front: [0, -1, .12],
  side: [1, 0, .12],
  // Not quite straight down: with Z up, dead vertical is the pole, where which
  // way is up is anybody's guess.
  top: [0, -.001, 1],
};

/** Look at everything on the plate from `dir`, from as far away as it takes. */
function lookFrom(dir, atOnce = false) {
  const box = plateBounds();
  if (box.isEmpty()) return;
  // Room for the bases, which stand out past the model they are under.
  box.expandByVector(new THREE.Vector3(4, 4, 0));
  const center = box.getCenter(new THREE.Vector3());
  const r = Math.max(box.getSize(new THREE.Vector3()).length(), 10);
  // Back off until the furthest-out corner of the box is inside the frame. Per
  // corner rather than by a sphere round the lot: a row of models is long and
  // low, and a sphere round one of those is mostly air.
  const back = dir.clone().normalize();
  const right = new THREE.Vector3().crossVectors(camera.up, back).normalize();
  const up = new THREE.Vector3().crossVectors(back, right);
  const tanV = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)), tanH = tanV * camera.aspect;
  let far = 0;
  for (let i = 0; i < 8; i++) {
    const c = new THREE.Vector3(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y,
                                i & 4 ? box.max.z : box.min.z).sub(center);
    far = Math.max(far, c.dot(back) + Math.max(Math.abs(c.dot(right)) / tanH, Math.abs(c.dot(up)) / tanV));
  }
  // The strips along the top and bottom of the canvas are in front of it.
  const to = center.clone().add(back.multiplyScalar(far * 1.12));
  camera.near = r / 200;
  camera.far = Math.max(r * 40, matSize * 6);
  camera.updateProjectionMatrix();
  wake();
  if (atOnce || matchMedia('(prefers-reduced-motion: reduce)').matches) {
    flight = null;
    controls.target.copy(center);
    camera.position.copy(to);
    controls.update();
    return;
  }
  flight = { t0: performance.now(), from: camera.position.clone(), to,
             aim0: controls.target.clone(), aim: center };
}

/** Turn the camera's attention to `at`, a point in world space, keeping the
 *  distance and the angle it is looked at from. Only ever asked for by a
 *  button — see the pose points' Centre. */
function aimAt(at) {
  const to = camera.position.clone().add(at.clone().sub(controls.target));
  wake();
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    flight = null;
    controls.target.copy(at);
    camera.position.copy(to);
    controls.update();
    return;
  }
  flight = { t0: performance.now(), from: camera.position.clone(), to,
             aim0: controls.target.clone(), aim: at.clone() };
}

/** One step of a camera move. True while there is one. */
function fly(now) {
  if (!flight) return false;
  const t = Math.min((now - flight.t0) / 260, 1), e = 1 - (1 - t) ** 3;
  controls.target.lerpVectors(flight.aim0, flight.aim, e);
  // Round the target rather than straight at it, or going from one side to the
  // other would pass through the model.
  const a = flight.from.clone().sub(flight.aim0), b = flight.to.clone().sub(flight.aim);
  const len = THREE.MathUtils.lerp(a.length(), b.length(), e);
  camera.position.copy(a.lerp(b, e).setLength(len)).add(controls.target);
  if (t === 1) flight = null;
  return true;
}
//
// The other thing that moves by itself. A cut model comes apart on screen: each
// piece starts where it was in the whole and slides to its own place on the mat,
// which says what just happened better than the pieces turning up apart would.
//
const GLIDE_MS = 520;

function slideInto(m, from) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  glides.push({ m, from, to: m.group.position.clone(), t0: performance.now() });
  m.group.position.copy(from);
}

function glide(now) {
  if (!glides.length) return false;
  for (const g of glides) {
    const t = Math.min((now - g.t0) / GLIDE_MS, 1);
    g.m.group.position.lerpVectors(g.from, g.to, 1 - (1 - t) ** 3);
    g.done = t === 1;
  }
  glides = glides.filter((g) => !g.done);
  renderer.shadowMap.needsUpdate = true;
  return true;
}

/** Finish any slide at once, before something reads where a model stands. */
function landAll() {
  for (const g of glides) g.m.group.position.copy(g.to);
  glides = [];
}

// Taking hold of the view ends the move: it is the user's camera.
for (const ev of ['pointerdown', 'wheel']) canvas.addEventListener(ev, () => { flight = null; }, { passive: true });

document.querySelectorAll('[data-view]').forEach((b) => {
  b.onclick = () => lookFrom(b.dataset.view === 'fit'
    ? camera.position.clone().sub(controls.target)
    : new THREE.Vector3(...VIEWS[b.dataset.view]));
});

/** Where in the scene a freshly uploaded model's group should sit so it does
 *  not land on top of the ones already there. Purely a display offset — every
 *  point sent to the server is converted back into the model's own local
 *  frame first (see the shift-click handler below), so nothing about the
 *  pipeline ever sees it. The first model is left at its native position, so
 *  a single-model session looks exactly as it always did. */
function layoutNewModel(m) {
  landAll();
  const box = new THREE.Box3().setFromObject(m.modelMesh);
  if (state.order.length <= 1) {
    state.layoutRight = box.max.x;
    return;
  }
  const shift = (state.layoutRight + LAYOUT_GAP) - box.min.x;
  m.group.position.x = shift;
  state.layoutRight = box.max.x + shift;
}

function rebuildMarkers(m) {
  m.markers.forEach(mk => { m.group.remove(mk); mk.geometry.dispose(); });
  m.markers = [];
  if (!m.points.length) { applyVisibility(); return; }

  // Split by whether stage 3 managed to support the point. Two meshes rather
  // than one with per-instance colours: opacity is a property of the material,
  // and the two flavours differ in it — held contacts are washed out because
  // there are hundreds of them over the surface you are trying to see, unheld
  // ones are solid because there are usually a handful and they are the news.
  // Each mesh remembers which m.points index every instance came from, so
  // clicking one still deletes the right point.
  const held = [], unheld = [];
  m.points.forEach((_, i) => (m.dropped.has(i) ? unheld : held).push(i));

  const r = (m.params?.tip_diameter ?? 0.3) * 1.6;
  const mat4 = new THREE.Matrix4();
  for (const [idx, mat, scale] of [[held, MAT.point, 1], [unheld, MAT.pointDropped, 1.45]]) {
    if (!idx.length) continue;
    const mesh = new THREE.InstancedMesh(new THREE.SphereGeometry(r * scale, 8, 6), mat, idx.length);
    idx.forEach((pi, i) => {
      const p = m.points[pi].position;
      mat4.makeTranslation(p[0], p[1], p[2]);
      mesh.setMatrixAt(i, mat4);
    });
    mesh.instanceMatrix.needsUpdate = true;
    mesh.userData.at = idx;
    // Solid markers draw last, so a dropped point stays visible through the
    // cloud of translucent ones around it.
    mesh.renderOrder = mat === MAT.pointDropped ? 2 : 1;
    m.markers.push(mesh);
    m.group.add(mesh);
  }
  applyVisibility();
}

/** Every model's meshes are always in the scene — see ModelEntry — so this is
 *  the one place that decides what actually shows. Two separate decisions meet
 *  here and they are deliberately kept apart:
 *
 *  *Visibility* is global. A view chip is a statement about a layer — "show me
 *  the scaffolds", "show me the contact points" — not about one model, and a
 *  press has to answer it for the whole plate the way a slicer's view toggles
 *  do. This is what changed: supports, points and the overhang overlay used to
 *  be gated on `isActive && show.x`, so five of the six chips silently only
 *  ever described one model.
 *
 *  *Material* is not. The active model stays solid and full-strength while the
 *  rest go dim and translucent, which is how you can tell at a glance which
 *  one the sidebar dials, the gizmo and a click-to-delete are talking about.
 *  That distinction stays exactly as it was — it just now applies to a
 *  scaffold that is on screen rather than one that was hidden. */
function applyVisibility() {
  sceneChanged();
  for (const m of state.models.values()) {
    const isActive = m.sid === state.activeSid;
    if (m.modelMesh) {
      m.modelMesh.visible = show.model && !m.posing;
      m.modelMesh.material = isActive ? MAT.model : MAT.modelInactive;
    }
    if (m.supportMesh) {
      m.supportMesh.visible = show.supports;
      m.supportMesh.material = isActive ? MAT.supports : MAT.supportsInactive;
    }
    if (m.posing) m.posing.visible = show.model;
    if (m.overhangMesh) m.overhangMesh.visible = show.overhang && !m.posing;
    // Contact markers keep one material either way. They are already the most
    // washed-out thing on screen, and the red unheld ones are news whichever
    // model they are on — that is a fact about the build, not about which
    // model happens to be selected.
    m.markers.forEach(mk => { mk.visible = show.points; });
  }
  // Wireframe is a chip like the others, so it has to reach every model — and
  // that means both model materials, not just the active one's.
  MAT.model.wireframe = show.wire;
  MAT.modelInactive.wireframe = show.wire;
}

// ------------------------------------------------------------- overhang view
//
// A read-only viewer aid, not a build stage: `rsupport.web.core.overhang_faces`
// just answers "which faces of the pose on screen right now are overhang", and
// nothing here touches DIAL_SCOPE or markStale. It is recomputed when the
// toggle is switched on and whenever the model mesh it was drawn against is
// replaced (a rotation, a lift change, a fresh upload) — never on a dial
// change, which is what would wire it into the staleness machinery this is
// deliberately kept out of.

/** mm per checker cell. A fixed viewer constant, not a support dimension —
 *  CLAUDE.md's "derive every millimetre from nozzle_diameter" rule is about
 *  geometry the generator builds, and this overlay builds nothing. */
const OVERHANG_CHECK_MM = 0.25;
const OVERHANG_YELLOW = [0.95, 0.78, 0.05];
const OVERHANG_BLACK = [0.04, 0.04, 0.04];

function clearOverhangOverlay(m) {
  if (!m || !m.overhangMesh) return;
  m.group.remove(m.overhangMesh);
  m.overhangMesh.geometry.dispose();
  m.overhangMesh.material.dispose();
  m.overhangMesh = null;
}

/** A hazard checker in the model's own object space (so it moves with that
 *  model's group like modelMesh and supportMesh do): each triangle is
 *  coloured solid (all three of its own vertices, not shared with any
 *  neighbour) by the parity of its centroid's cell on a 3D grid. Summing all
 *  three axes rather than just XY keeps the pattern reading as a checker on a
 *  steep or vertical face too, not a set of stripes running the wrong way. */
function buildOverhangOverlay(m, faceIndices) {
  clearOverhangOverlay(m);
  if (!m || !m.modelMesh || !faceIndices || !faceIndices.length) { applyVisibility(); return; }

  const src = m.modelMesh.geometry.attributes.position;
  const positions = new Float32Array(faceIndices.length * 9);
  const colors = new Float32Array(faceIndices.length * 9);

  for (let i = 0; i < faceIndices.length; i++) {
    const f = faceIndices[i];
    let cx = 0, cy = 0, cz = 0;
    for (let v = 0; v < 3; v++) {
      const si = f * 3 + v, di = (i * 3 + v) * 3;
      const x = src.getX(si), y = src.getY(si), z = src.getZ(si);
      positions[di] = x; positions[di + 1] = y; positions[di + 2] = z;
      cx += x; cy += y; cz += z;
    }
    const cell = Math.floor(cx / 3 / OVERHANG_CHECK_MM)
               + Math.floor(cy / 3 / OVERHANG_CHECK_MM)
               + Math.floor(cz / 3 / OVERHANG_CHECK_MM);
    const c = (cell & 1) ? OVERHANG_YELLOW : OVERHANG_BLACK;
    for (let v = 0; v < 3; v++) {
      const di = (i * 3 + v) * 3;
      colors[di] = c[0]; colors[di + 1] = c[1]; colors[di + 2] = c[2];
    }
  }

  const geom = new THREE.BufferGeometry();
  geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geom.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  geom.computeVertexNormals();
  const mat = new THREE.MeshBasicMaterial({
    vertexColors: true, side: THREE.DoubleSide,
    // Coplanar with the model surface it is drawn over, so without this the
    // two fight for the same pixels and flicker between them.
    polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,
  });
  m.overhangMesh = new THREE.Mesh(geom, mat);
  m.overhangMesh.position.copy(m.modelMesh.position);
  m.group.add(m.overhangMesh);
  applyVisibility();
}

/** Fetch the overhang faces for one model's pose on screen and rebuild its
 *  overlay from them. Not part of any run: it is its own request, made only
 *  when the toggle asks for one, or when the mesh it was drawn against is
 *  replaced.
 *
 *  It takes the model rather than reaching for `active()` because the overlay
 *  is a view layer and the view chips are global — the overlay for a model
 *  nobody has selected is exactly as much on screen as the active one's, so it
 *  has to be buildable without making that model active first.
 *
 *  The angle comes off the sidebar, which shows the *active* model's dials, so
 *  a model with its own overhang angle is drawn against the angle currently on
 *  screen. That is the right answer for a viewer aid: the overlay answers "what
 *  is steeper than this", and "this" is the number you are looking at. It is
 *  redrawn from the same slider for every model on every toggle, so they can
 *  never disagree about which angle they are showing. */
async function loadOverhang(m, signal) {
  if (!m || !m.modelMesh) return;
  try {
    const angle = +$('overhang').value;
    const r = await (await api(`/api/overhang/${m.sid}?angle_deg=${angle}`, { signal })).json();
    buildOverhangOverlay(m, r.faces);
  } catch (err) {
    if (err.name === 'AbortError') throw err;
    log(`could not draw the overhang overlay: ${err.message}`, 'e');
    show.overhang = false;
    document.querySelector('[data-toggle="overhang"]')?.classList.remove('on');
    applyVisibility();
  }
}

/** Build the overlay for every loaded model that has not got one. The chip is
 *  a statement about the whole plate, so switching it on owes an overlay on
 *  each model, not just on whichever one happens to be selected. */
async function loadOverhangAll(signal) {
  for (const sid of state.order) {
    const m = state.models.get(sid);
    if (!m || !m.modelMesh || m.overhangMesh) continue;
    if (!show.overhang) return;   // a failed fetch turns the chip back off
    await loadOverhang(m, signal);
  }
}

/** The overhang chip's own click handler — everything else on `[data-toggle]`
 *  just flips a visibility flag, but this one has to fetch the first time it
 *  is switched on, now for every model rather than one. */
async function toggleOverhang(btn) {
  if (!state.order.length || state.busy) return;
  show.overhang = !show.overhang;
  btn.classList.toggle('on', show.overhang);
  if (show.overhang) await loadOverhangAll();
  applyVisibility();
}

// ---------------------------------------------------------------- params

/** 'resin' or 'tree', as the two buttons over the drawing have it. */
function supportStyle() { return $('style-tree').checked ? 'tree' : 'resin'; }

function overrides() {
  return {
    tip_diameter: +$('tip').value,
    support_style: supportStyle(),
    trunk_diameter: +$('trunk').value,
    shaft_lower_diameter: +$('shaft').value,
    support_spacing: +$('spacing').value,
    overhang_angle_deg: +$('overhang').value,
    tip_style: $('tipstyle').value,
    brace_enabled: $('braces').checked,
    brace_diameter: +$('bracethick').value,
    brace_max_span: +$('bracespan').value,
    brace_angle_deg: +$('braceangle').value,
    brace_headroom: +$('braceheadroom').value,
    brace_interval: +$('bracespacing').value,
    brace_start_height: +$('bracestart').value,
    plate_only: $('plateonly').checked,
    strut_lean_deg: +$('lean').value,
    parenting: +$('parenting').value,
    lift_height: +$('lift').value,
    foot_diameter: +$('base').value,
    foot_height: +$('baseh').value,
    join_cone_diameter: +$('cone').value,
    join_cone_height: +$('coneh').value,
  };
}

/** File the sidebar's current values on the active model. Called from the one
 *  delegated panel `change` listener, and before anything makes a different
 *  model active — those are the only two ways the panel and `state.activeSid`
 *  can come to disagree.
 *
 *  This builds nothing and starts no stage: it is bookkeeping, the same kind
 *  `markStale` does, and the generate button is still the only entry point
 *  into a run. */
function captureSettings() {
  const m = active();
  if (m) m.settings = overrides();
}

/** The dial values to build `m` with. The active model's live truth is the
 *  panel itself, since that is what the user is looking at and has possibly
 *  just moved; every other model answers with what was filed on it. The
 *  fallback to the panel is for a model that somehow never had settings
 *  captured — building it with the visible dials is wrong, but building it
 *  with nothing is worse. */
function settingsFor(m) {
  if (m.sid === state.activeSid) return overrides();
  return m.settings ?? overrides();
}

function syncSliders(p) {
  if (!p) return;
  if (p.support_style) $('style-' + p.support_style).checked = true;
  paintStyle();
  for (const [id, key] of [['tip', 'tip_diameter'], ['shaft', 'shaft_lower_diameter'],
                           ['trunk', 'trunk_diameter'],
                           ['spacing', 'support_spacing'], ['overhang', 'overhang_angle_deg'],
                           ['lift', 'lift_height'], ['base', 'foot_diameter'],
                           ['baseh', 'foot_height'], ['cone', 'join_cone_diameter'],
                           ['coneh', 'join_cone_height'], ['bracethick', 'brace_diameter'],
                           ['bracespan', 'brace_max_span'],
                           ['braceheadroom', 'brace_headroom'],
                           ['bracespacing', 'brace_interval'],
                           ['bracestart', 'brace_start_height']]) {
    if (p[key] != null) $(id).value = p[key];
  }
  // The link angle only exists inside the band that prints — 90 − limit up to
  // the limit itself — so the slider is given that range rather than a fixed
  // one, and the server reports the angle actually in force.
  if (p.printable_overhang_deg != null) {
    $('braceangle').min = Math.round(90 - p.printable_overhang_deg);
    $('braceangle').max = Math.round(p.printable_overhang_deg);
    mirrorRange('braceangle');
  }
  if (p.brace_angle_deg != null) $('braceangle').value = p.brace_angle_deg;
  $('tipstyle').value = p.tip_style;
  $('braces').checked = p.brace_enabled;
  if (p.plate_only != null) $('plateonly').checked = p.plate_only;
  if (p.strut_lean_deg != null) $('lean').value = p.strut_lean_deg;
  if (p.parenting != null) $('parenting').value = p.parenting;
  showSliderValues();
  markDrift();
  paintAnatomy();
}

/** Put the current model's last-applied rotation into the readout boxes —
 *  used on upload (0/0/0) and on switching the active model (whatever it was
 *  left turned to). The gizmo itself is refreshed separately (see
 *  refreshGizmo below) since it also depends on which model is active and
 *  whether rotation mode is even on. */
function syncRotation(m) {
  $('rotx').value = m.rotation.rx;
  $('roty').value = m.rotation.ry;
  $('rotz').value = m.rotation.rz;
  showRotationValues();
}

//
// Every slider has a number box beside it holding the same value, so a value
// can be typed as well as dragged. The slider stays the one thing the rest of
// the app reads; the box only ever writes into it.
//
const DECIMALS = {
  tip: 2, shaft: 1, trunk: 2, spacing: 2, overhang: 0, lean: 0, parenting: 2, lift: 1,
  base: 1, baseh: 1, cone: 1, coneh: 1,
  bracethick: 2, bracespan: 1, braceangle: 0, braceheadroom: 1,
  bracespacing: 1, bracestart: 1,
  rotx: 0, roty: 0, rotz: 0,
  cutslide: 1, cuttilt: 0, cutturn: 0, cutwave: 1, cutdia: 1, cutdepth: 1, cutcount: 0, cutgap: 2,
  poseraise: 0, poseswing: 0, posetwist: 0, posestretch: 1, posesoft: 1,
};
const VALUE_IDS = ['tip', 'shaft', 'trunk', 'spacing', 'overhang', 'lean', 'parenting', 'lift',
                   'base', 'baseh', 'cone', 'coneh', 'bracethick', 'bracespan',
                   'braceangle', 'braceheadroom', 'bracespacing', 'bracestart'];
const ROTATION_IDS = ['rotx', 'roty', 'rotz'];
// The cut and pose dials. They belong to a tool, not to the supports, so they
// are in no preset, mark nothing out of date and are read by shaping.js alone.
const SHAPING_IDS = ['cutslide', 'cuttilt', 'cutturn', 'cutwave', 'cutdia', 'cutdepth', 'cutcount',
                     'cutgap', 'poseraise', 'poseswing', 'posetwist', 'posestretch', 'posesoft'];

/** Where along its track a slider has `v`, 0 to 1. */
function fraction(s, v) {
  return Math.min(Math.max((v - s.min) / (s.max - s.min), 0), 1).toFixed(4);
}

/** Put the slider's value in its box — unless the box is the thing being typed
 *  in, in which case leave what is half-typed alone. `was` rides along as the
 *  last value the app actually acted on, which is what a typed value has to
 *  differ from to be worth re-running. */
function showValue(id) {
  const s = $(id), box = $(id + '_v');
  s.style.setProperty('--p', fraction(s, +s.value));
  if (box === document.activeElement) return;
  box.value = (+$(id).value).toFixed(DECIMALS[id]);
  box.dataset.was = $(id).value;
}

function showSliderValues() { VALUE_IDS.forEach(showValue); }
function showRotationValues() { ROTATION_IDS.forEach(showValue); }

/** The box borrows the slider's range so typing past either end is pulled back
 *  in, and so the arrow keys step by the same amount the slider does. */
function mirrorRange(id) {
  const s = $(id), box = $(id + '_v');
  box.min = s.min;
  box.max = s.max;
  box.step = s.dataset.step;
}

/** Take what was typed: clamp it into range, round it to the digits the box
 *  shows, hand it to the slider, and re-run whatever a dragged slider re-runs.
 *  A typed value is honoured exactly even between the slider's notches — the
 *  notches come back the moment the slider itself is touched again. */
function commitTyped(id) {
  const s = $(id), box = $(id + '_v');
  // The slider has been following along keystroke by keystroke, so it is no
  // use as a before-and-after — compare against the last value the app ran on.
  const before = box.dataset.was != null ? +box.dataset.was : +s.value;
  const typed = parseFloat(box.value);
  if (Number.isFinite(typed)) {
    s.step = 'any';
    s.value = +Math.min(Math.max(typed, +s.min), +s.max).toFixed(DECIMALS[id]);
  }
  box.value = (+s.value).toFixed(DECIMALS[id]);  // gibberish just reverts
  box.dataset.was = s.value;
  // `bubbles: true` is load-bearing and was missing. A synthetic Event does not
  // bubble unless it is told to, and everything a dial change costs — the drift
  // dots, filing the value on the model, and above all marking the view stale
  // through DIAL_SCOPE — hangs off one delegated listener on #panel. Without it
  // a *dragged* slider marked the view out of date and a *typed* value silently
  // did not: the number went in, the panel showed it, the generate button stayed
  // looking current, and the next press rebuilt geometry only — so a typed
  // spacing or lift was quietly ignored until some other dial was dragged. Same
  // failure the DIAL_SCOPE table was introduced to end, arriving by a different
  // road. (The rotation boxes are outside #panel and have their own direct
  // listener, so this changes nothing for them.)
  if (+s.value !== before) s.dispatchEvent(new Event('change', { bubbles: true }));
}

function bindValueBox(id) {
  const s = $(id), box = $(id + '_v');
  s.dataset.step = s.step;
  mirrorRange(id);
  // Touching the slider itself puts it back on its own increments.
  ['pointerdown', 'keydown'].forEach(ev => s.addEventListener(ev, () => { s.step = s.dataset.step; }));
  s.addEventListener('input', () => showValue(id));
  s.addEventListener('change', () => { box.dataset.was = s.value; });
  // While typing, the slider follows along — but nothing re-runs until commit.
  box.addEventListener('input', () => {
    const v = parseFloat(box.value);
    if (Number.isFinite(v) && v >= +s.min && v <= +s.max) {
      s.step = 'any';
      s.value = v;
      s.style.setProperty('--p', fraction(s, v));
      paintAnatomy();
    }
  });
  box.addEventListener('change', () => commitTyped(id));
  box.addEventListener('blur', () => commitTyped(id));
  box.addEventListener('keydown', (e) => { if (e.key === 'Enter') box.blur(); });
  box.addEventListener('focus', () => box.select());
  showValue(id);
}

VALUE_IDS.concat(ROTATION_IDS, SHAPING_IDS).forEach(bindValueBox);

// -------------------------------------------------------------- gizmo mode
//
// Bambu-Studio-style: rotation and movement are viewport gizmos, not sidebar
// dials. `rotx`/`roty`/`rotz` are still exactly the three absolute-angle
// values every rotation function already read and wrote (`bindValueBox`
// above wires their number boxes up); dragging a ring just moves the same
// values a dragged wheel used to, and still applies on release through the
// same `rerotate`, still bound to the range's `change` event below. Movement
// has no value store at all — it is a pure client-side rearrangement of
// `ModelEntry.group.position.x/y`, the same field `layoutNewModel` already
// uses to keep freshly uploaded models apart (see its own comment for why
// that is never sent to the server). The pointer handling for both lives
// down in the interaction section, alongside the raycaster it shares with
// click-to-select; this section only builds/tears down the gizmo mesh and
// keeps it in step with which model is active.
//
// Colours: the standard X=red / Y=green / Z=blue axis convention, which is a
// deliberate, requested exemption from this app's one-hue-one-meaning rule (red
// otherwise says "nothing could support this"). It is affordable because the
// gizmo is a transient modal overlay — it only exists while rotation mode is
// on, and nobody reads a support-colour decision while turning the model. The
// full reasoning, and the exact hex, live with the mirrored --c-gizmo-* vars in
// index.html; that is where the exemption is recorded. Do not revert it.
const GIZMO_COLOR = { x: 0xff0000, y: 0x00d43f, z: 0x3b7bff };

let gizmoMode = null;      // null | 'rotate' | 'move' | 'cut' | 'pose'
let gizmoGroup = null;     // THREE.Group of the three rings, child of the active model's group
let gizmoRings = null;     // { x, y, z } visible ring meshes, keyed as ringDrag.axis is
let gizmoPicks = null;     // { x, y, z } invisible fat proxies — what the pointer actually hits
let gizmoHover = null;     // which ring the pointer is over right now, or null

function disposeGizmo() {
  if (!gizmoGroup) return;
  gizmoGroup.parent?.remove(gizmoGroup);
  gizmoGroup.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
  gizmoGroup = null;
  gizmoRings = null;
  gizmoPicks = null;
  gizmoHover = null;
}

/** Build the three rings on `m`, sized off its own bounding box so the gizmo
 *  is usable whether the model is 8mm or 300mm — and centred on that box, not
 *  on the group origin, since a tall model's natural handle is at its own
 *  middle. Added as a child of `m.group` so it inherits the same layout/move
 *  offset the model mesh does, and moves with a manual drag for free. */
function buildGizmo(m) {
  disposeGizmo();
  if (!m || !m.modelMesh) return;

  const geom = m.modelMesh.geometry;
  geom.computeBoundingBox();
  const box = geom.boundingBox;
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());

  const radius = Math.max(Math.max(size.x, size.y, size.z) * 0.65, 5);
  // What the ring *looks* like and what the pointer can *hit* are deliberately
  // two different thicknesses. A fine ring reads as a precision control and
  // leaves the model visible through the gizmo, but a fine ring is also a
  // 3-pixel target, and a rotation handle you have to aim at is worse than an
  // ugly one. So the visible torus is thin and an invisible fat torus sits on
  // the same circle as the raycast target — the same trick three.js's own
  // TransformControls uses. Thinning the look therefore costs nothing in feel.
  const tube = Math.max(radius * 0.012, 0.07);
  const pickTube = Math.max(radius * 0.055, 0.45);

  gizmoGroup = new THREE.Group();
  gizmoGroup.position.copy(center);
  gizmoGroup.renderOrder = 999;
  m.group.add(gizmoGroup);

  gizmoRings = {};
  gizmoPicks = {};
  // Each ring's hole axis is the axis it turns the model about. A torus is
  // built with its hole along Z, so X and Y need a quarter turn to stand it
  // up in the other two planes; Z is already right.
  const defs = [
    ['x', GIZMO_COLOR.x, (o) => { o.rotation.y = Math.PI / 2; }],
    ['y', GIZMO_COLOR.y, (o) => { o.rotation.x = -Math.PI / 2; }],
    ['z', GIZMO_COLOR.z, () => {}],
  ];
  for (const [axis, color, orient] of defs) {
    const mesh = new THREE.Mesh(
      // More radial segments than before: at this tube radius the ring is thin
      // enough that a coarse polygon shows as a visible facet rather than a
      // circle.
      new THREE.TorusGeometry(radius, tube, 10, 96),
      // depthTest off (and a high renderOrder) so the ring stays grabbable
      // and visible even where it passes through the model, the same reason
      // Bambu's own gizmo draws in front of the object it is turning.
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity: .85, depthTest: false, depthWrite: false }),
    );
    orient(mesh);
    mesh.renderOrder = 999;
    mesh.userData.axis = axis;
    gizmoGroup.add(mesh);
    gizmoRings[axis] = mesh;

    // The hit target. Drawn rather than hidden with `.visible = false` — the
    // raycaster happens not to consult `visible`, but leaning on that would
    // make the gizmo silently un-grabbable if it ever did. `colorWrite: false`
    // with zero opacity puts nothing on screen either way.
    const pick = new THREE.Mesh(
      new THREE.TorusGeometry(radius, pickTube, 6, 48),
      new THREE.MeshBasicMaterial({
        colorWrite: false, transparent: true, opacity: 0,
        depthTest: false, depthWrite: false,
      }),
    );
    orient(pick);
    pick.renderOrder = 999;
    pick.userData.axis = axis;
    gizmoGroup.add(pick);
    gizmoPicks[axis] = pick;
  }
}

/** Show or hide the little hover highlight on a ring — the only feedback
 *  besides the cursor that a drag is about to grab this particular axis. */
function setGizmoHover(axis) {
  if (axis === gizmoHover) return;
  if (gizmoHover && gizmoRings?.[gizmoHover]) gizmoRings[gizmoHover].material.opacity = .85;
  gizmoHover = axis;
  if (gizmoHover && gizmoRings?.[gizmoHover]) gizmoRings[gizmoHover].material.opacity = 1;
}

/** Keep the gizmo (and its readout panel) matching whichever model is active
 *  and whether rotation mode is even on. Called after every model-mesh
 *  reload (upload, a rotation commit, a refloat — see loadSTL) and every
 *  time the active model or the mode itself changes, since none of those
 *  reliably fire the other two. */
function refreshGizmo() {
  wake();
  const m = active();
  if (gizmoMode === 'rotate' && m?.modelMesh) buildGizmo(m); else disposeGizmo();
  $('gizmoPanel').hidden = !(gizmoMode === 'rotate' && m);
  // The pose points are the selected model's, and only there while posing.
  shaping.paintPoints();
  paintHint();
}

/** The tool buttons along the top — mutually exclusive, Bambu-style: turning
 *  one on turns the others off. Neither is a `show[]` visibility flag like the
 *  other viewport chips (see the generic `[data-toggle]` handler below) since
 *  each has real setup/teardown to do, the same reason `overhang` keeps its
 *  own handler instead of using that generic one. */
function setGizmoMode(next) {
  if (ringDrag) { controls.enabled = true; ringDrag = null; }
  if (moveDrag) { controls.enabled = true; moveDrag = null; }
  gizmoMode = gizmoMode === next ? null : next;
  for (const k of ['rotate', 'move', 'cut', 'pose']) {
    const b = document.querySelector(`[data-toggle="${k}mode"]`);
    b.classList.toggle('on', gizmoMode === k);
    b.setAttribute('aria-pressed', String(gizmoMode === k));
  }
  shaping.use(gizmoMode === 'cut' || gizmoMode === 'pose' ? gizmoMode : null);
  refreshGizmo();
}

// ---------------------------------------------------------------- pipeline
//
// Nothing here starts on its own. A dial only records that what is on screen no
// longer answers to it — see markStale — and the generate button is the one
// thing that runs a stage. Dragging six sliders used to cost six rebuilds, five
// of which nobody wanted to see, and the sixth arrived only after the other
// five had been waited out.

/** How far back a build has to start. Ordered cheapest first: markStale keeps
 *  the worst of what has piled up since the last one, so a spacing change on
 *  top of a hand-deleted point still re-places the points. */
const SCOPES = ['geometry', 'points'];

/** Put `m` out of date by at least `scope`, keeping the worst of what has piled
 *  up. Staleness is per model — the dials only ever move for the selected one,
 *  and a press builds each model to whatever it is individually owed. */
function markStaleOn(m, scope) {
  if (!m) return;
  if (m.stale === null || SCOPES.indexOf(scope) > SCOPES.indexOf(m.stale)) {
    m.stale = scope;
  }
  paintGenerate();
}

function markStale(scope) { markStaleOn(active(), scope); }

/** The list of what is on the mat, top left. There from the first model on, one
 *  row each, because it is also where a model's own facts are written and where
 *  the next one is added from. */
function renderModelChips() {
  document.body.classList.toggle('empty', !state.order.length);
  const box = $('modelChips');
  box.innerHTML = '';
  for (const sid of state.order) {
    const m = state.models.get(sid);
    if (!m) continue;
    const row = document.createElement('div');
    row.className = 'mrow' + (sid === state.activeSid ? ' on' : '');

    const pick = document.createElement('button');
    pick.type = 'button';
    pick.className = 'pick';
    pick.title = filenameText(m);
    if (sid === state.activeSid) pick.setAttribute('aria-current', 'true');
    const name = document.createElement('b');
    name.textContent = m.name || 'model';
    const facts = document.createElement('small');
    facts.dataset.sid = sid;
    pick.append(name, facts);
    pick.addEventListener('click', () => switchModel(sid));

    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'plain rm';
    rm.title = 'Take this model off the mat';
    rm.setAttribute('aria-label', `Remove ${m.name || 'model'}`);
    rm.innerHTML = '<svg viewBox="0 0 16 16"><path d="m4 4 8 8M12 4l-8 8"/></svg>';
    rm.addEventListener('click', () => removeModel(sid));

    row.append(pick, rm);
    box.appendChild(row);
  }
  paintModelFacts();
}

/** The second line of each row: what the model is, or that its supports no
 *  longer answer to its dials. Separate from the rows themselves so that a dial
 *  moving does not rebuild a button somebody has focus on. */
function paintModelFacts() {
  for (const el of document.querySelectorAll('#modelChips small')) {
    const m = state.models.get(el.dataset.sid);
    if (!m) continue;
    const size = m.summary.size.map((v) => v.toFixed(1)).join(' × ') + ' mm';
    el.textContent = !m.lastBuild ? 'no supports yet' : m.stale !== null ? 'supports out of date' : size;
  }
}

/** Lift a model off the mat without throwing it away. Says where in the list it
 *  was. */
function takeOff(m) {
  landAll();
  if (m.sid === state.activeSid) disposeGizmo();
  world.remove(m.group);
  state.models.delete(m.sid);
  const at = state.order.indexOf(m.sid);
  state.order.splice(at, 1);
  return at;
}

/** Free what the graphics card is holding for a model that is not coming back. */
function dispose(m) {
  clearOverhangOverlay(m);
  for (const mesh of [m.modelMesh, m.supportMesh, ...m.markers]) mesh?.geometry.dispose();
}

/** Put a model the server made out of another one on the mat. It starts on the
 *  other one's dials: it is the same print on the same printer. */
async function adopt(piece, like) {
  const m = new ModelEntry(piece.id, piece.name, piece.summary);
  m.preset = like.preset;
  m.params = like.params;
  m.settings = { ...settingsFor(like), lift_height: piece.lift };
  m.lift = piece.lift;
  await loadSTL(m, `/api/mesh/${m.sid}/model`, 'model');
  return m;
}

/** Stand a model clear of everything else, at the right-hand end. */
async function setBeside(piece, like) {
  const m = await adopt(piece, like);
  state.layoutRight = Math.max(state.layoutRight, plateBounds().max.x);
  state.models.set(m.sid, m);
  state.order.push(m.sid);
  layoutNewModel(m);
  fitPlate(m);
  applyVisibility();
  renderModelChips();
  paintGenerate();
  return m;
}

/** Swap a model for the pieces it was cut into. The first stays where it was
 *  and the rest are set down beside it. The model itself is put away whole, so
 *  undoing the cut is putting it back. */
async function breakUp(m, r) {
  captureSettings();
  const pieces = [];
  for (const p of r.pieces) pieces.push(await adopt(p, m));
  state.layoutRight = Math.max(state.layoutRight, plateBounds().max.x);
  const at = takeOff(m), home = m.group.position;
  state.cuts.set(m.sid, { model: m, pieces: pieces.map((p) => p.sid) });
  pieces.forEach((p, i) => {
    p.cutFrom = m.sid;
    state.models.set(p.sid, p);
    state.order.splice(at + i, 0, p.sid);
    const inPlace = new THREE.Vector3(...r.pieces[i].offset).add(home);
    if (i === 0) p.group.position.set(inPlace.x, inPlace.y, 0);
    else {
      const box = p.modelMesh.geometry.boundingBox ?? (p.modelMesh.geometry.computeBoundingBox(), p.modelMesh.geometry.boundingBox);
      p.group.position.set(state.layoutRight + LAYOUT_GAP - box.min.x, home.y, 0);
      state.layoutRight = p.group.position.x + box.max.x;
    }
    fitPlate(p);
    slideInto(p, inPlace);
  });
  state.activeSid = null;
  await selectModel(pieces[0].sid);
}

/** Undo a cut: the model goes back where its pieces are. */
async function rejoin(sid) {
  const { model, pieces } = state.cuts.get(sid);
  // A piece that was itself cut up has to be whole again first.
  const later = pieces.find((p) => state.cuts.has(p));
  if (later) return rejoin(later);
  const here = pieces.map((p) => state.models.get(p)).filter(Boolean);
  if (here.some((p) => p.history.length || p.poses)
      && !confirm(`Put ${model.name} back together? What you changed on its pieces since goes with them.`)) return;
  busy(true);
  try {
    await postJSON(`/api/workspace/${state.workspaceId}/uncut/${sid}`);
    state.cuts.delete(sid);
    const at = Math.min(...here.map(takeOff));
    here.forEach(dispose);
    world.add(model.group);
    state.models.set(sid, model);
    state.order.splice(at, 0, sid);
    state.layoutRight = plateBounds().max.x;
    state.activeSid = null;
    await selectModel(sid);
    log(`put ${model.name} back together`);
  } catch (err) {
    log(`error: ${err.message}`, 'e');
  } finally {
    busy(false);
  }
}

/** Take a model off the plate.
 *
 *  Only this tab's copy goes. The server keeps a bounded number of sessions and
 *  drops the oldest itself, so there is nothing there to clean up, and no stage
 *  ever looks at a model that is not in `state.order`. */
async function removeModel(sid) {
  const m = state.models.get(sid);
  if (!m || state.busy) return;
  // The file is still on disk; hand-placed contacts are the only thing here
  // that cannot be had back by dropping it again.
  if (m.history.length && !confirm(`Remove ${m.name}? The contact points you edited by hand go with it.`)) return;

  await shaping.settle();
  const at = takeOff(m);
  dispose(m);
  // Room freed at the right-hand end is room for the next one.
  state.layoutRight = state.order.length ? plateBounds().max.x : 0;
  sceneChanged();

  if (sid === state.activeSid) {
    // Nothing is active for a moment, so switchModel does not file this
    // model's dials on the one it is about to select.
    state.activeSid = null;
    const next = state.order[Math.min(at, state.order.length - 1)];
    if (next) await switchModel(next);
    else {
      if (gizmoMode) setGizmoMode(gizmoMode);
      $('download').disabled = $('asloaded').disabled = true;
      paintUndo();
      $('drop').classList.remove('hide');
    }
  }
  log(`removed ${m.name}`);
  renderModelChips();
  renderStats();
  paintGenerate();
}

function filenameText(m) {
  return `${m.name} — ${m.summary.faces.toLocaleString()} faces, ` +
    m.summary.size.map(v => v.toFixed(1)).join(' × ') + ' mm';
}

/** Make a different already-uploaded model the active one.
 *
 *  Every pipeline function still only ever knows about "the" active model —
 *  this is the one place that changes which model that is. Nothing about the
 *  model being switched to or away from is rebuilt or re-fetched: each one's
 *  meshes, points and dials have been sitting untouched in its own ModelEntry
 *  since the last time it was active, so switching back to it shows exactly
 *  what was left there. */
async function switchModel(sid) {
  if (sid === state.activeSid || state.busy || !state.models.has(sid)) return;
  await stopRun();
  await shaping.settle();
  await selectModel(sid);
}

async function selectModel(sid) {
  const m = state.models.get(sid);

  // The sidebar is the outgoing model's live settings and is about to start
  // describing a different model, so file it first or every dial moved since
  // that model's last build is lost — and worse, silently applied to this one
  // the next time the plate is built.
  captureSettings();

  state.activeSid = sid;
  $('asloaded').disabled = false;
  syncRotation(m);
  // Its own dials. `settings` wins where the two disagree — it is where a dial
  // moved since the last build lives — but it is laid over `params` rather than
  // used alone, because half of what syncSliders needs (the printable limit
  // that sets the link-angle slider's range) has no dial and so is only ever in
  // params.
  const view = m.params ? { ...m.params, ...(m.settings || {}) } : m.settings;
  if (view) syncSliders(view);
  captureSettings();
  markDrift();
  // No reframe. Selecting a model says which one the dials talk to; it does not
  // say anything about where you were looking from, and moving the camera on a
  // selection takes away a view somebody had orbited to on purpose. Both models
  // are on screen at once anyway — the selected one is the solid one.
  applyVisibility();
  // Belt and braces. Switching the active model no longer owes anybody an
  // overlay — the chip builds one on every model when it goes on, and loadSTL
  // rebuilds one whenever a mesh is replaced — but a model whose fetch failed
  // once would otherwise stay blank forever with the chip still lit.
  if (show.overhang) await loadOverhangAll();
  // The gizmo, if rotation mode is on, is a child of whichever model's group
  // it was last built for — switching the active model has to move it (or
  // hide it, if the new active model has no mesh yet).
  refreshGizmo();
  rebuildMarkers(m);
  paintUndo();
  renderStats();
  $('download').disabled = !m.supportMesh;
  paintGenerate();
  renderModelChips();

  // Bookkeeping only: every other route already names its model explicitly
  // by sid, so this changes nothing about the pipeline — it just keeps the
  // server's own idea of "active" (used only for a future workspace view)
  // in step with the one the UI is now acting on.
  if (state.workspaceId) {
    postJSON(`/api/workspace/${state.workspaceId}/active`, { sid }).catch(() => { /* cosmetic */ });
  }
}

async function upload(file) {
  await stopRun();
  await shaping.settle();
  // Same reason as switchModel: the model on the sliders is about to stop being
  // the model the sliders describe.
  captureSettings();
  busy(true, true);
  let m;
  try {
    $('log').innerHTML = '';
    log(`reading ${file.name} …`);

    if (!state.workspaceId) {
      state.workspaceId = (await (await api('/api/workspace', { method: 'POST' })).json()).id;
    }

    const fd = new FormData();
    fd.append('file', file);
    const ws = await (await api(`/api/workspace/${state.workspaceId}/model`, {
      method: 'POST', body: fd,
    })).json();

    const sid = ws.active;
    const info = ws.models.find((x) => x.id === sid);
    m = new ModelEntry(sid, info.name, info.summary);
    // Every fresh session starts on the server's own default preset (see
    // core.load_model), so a model's baseline has to be told the same name
    // the panel is currently showing — otherwise its own first build would
    // quietly pick up the server's default nozzle and clearances instead of
    // whatever preset this tab has actually settled on.
    m.preset = state.presets?.[state.presetName] ?? null;
    m.pendingPreset = state.presetName;
    // A new model starts on whatever the panel is currently showing — the same
    // values its very first build is about to be sent — so it has its own copy
    // from the moment it exists rather than borrowing the sidebar until the
    // first time somebody switches away from it.
    m.settings = overrides();
    state.models.set(sid, m);
    state.order.push(sid);
    state.activeSid = sid;

    if (!m.summary.watertight) log('mesh is not watertight; results may be rough', 'w');
    $('drop').classList.add('hide');
    $('asloaded').disabled = false;
    syncRotation(m);

    // The file is taken as posed. It arrives already dropped onto the bed, so
    // there is nothing to decide.
    await loadSTL(m, `/api/mesh/${sid}/model`, 'model');
    layoutNewModel(m);
    // The first model of a session gets the camera pointed at it: there is
    // nothing on screen before it, so there is no view to take away, and
    // opening on an empty stage with the model somewhere off it would be worse.
    // A second or third model does not — by then somebody has a view they chose
    // and a bed they can see the new model land on, and yanking the camera onto
    // each upload is the same jump that selecting a model no longer causes.
    if (state.order.length === 1) frameModel(m);
    else fitPlate(m);
    applyVisibility();
    renderModelChips();
    log('using the pose from the file', 'g');
  } catch (err) {
    log(`error: ${err.message}`, 'e');
    // A file dragged in over loaded models put the card up; one that would not
    // open has to take it down again.
    if (state.order.length) $('drop').classList.add('hide');
    busy(false);
    return;
  }
  busy(false);

  // The one build nobody has to ask for. There is nothing shown for this
  // model yet, so there is nothing for a press to be a decision about — and
  // a tool whose whole output is visual should not open on an empty stage.
  // Every change after this one waits for the button.
  markStale('points');
  await generate();
}

/** Drop this model's scaffold and contact points, and everything else that
 *  was only true because of them. They belong to a pose that no longer
 *  exists, so leaving them up while the next build is asked for would be
 *  showing the answer to a question nobody is still asking.
 *
 *  The download buttons go with them, and that is not tidiness: re-posing the
 *  model clears the session's supports server-side, so an export taken in this
 *  window is a model and an empty scaffold, written out without complaint. */
function clearBuild(m) {
  if (m.supportMesh) {
    m.group.remove(m.supportMesh);
    m.supportMesh.geometry.dispose();
    m.supportMesh = null;
  }
  m.points = [];
  m.dropped = new Set();
  m.history = [];
  m.volume = null;
  // Otherwise switching onto this model before it is rebuilt would redraw the
  // stats line from a build that belongs to the pose just left behind — see
  // switchModel, which falls back to this whenever there is nothing fresher.
  m.lastBuild = null;
  if (m.sid === state.activeSid) $('download').disabled = true;
  paintUndo();
  // Not just this model's line: the plate's totals no longer include it either.
  renderStats();
  rebuildMarkers(m);
}

/** Rotation is absolute, always applied from the file's own pose — so
 *  re-running with all three at 0 is exactly the file's pose. */
async function runRotate(m) {
  const rx = +$('rotx').value, ry = +$('roty').value, rz = +$('rotz').value;
  log('rotating the model …');
  const r = await postJSON(`/api/rotate/${m.sid}`, { rx, ry, rz, overrides: overrides() });
  m.rotation = { rx, ry, rz };
  const was = shaping.frameOf(m);
  await loadSTL(m, `/api/mesh/${m.sid}/model`, 'model');
  shaping.reframe(m, was);
  m.lift = +$('lift').value;
  // Deliberately no reframe. A pose is judged by eye against the view you set
  // up to judge it from, and the gesture that sets it is now a drag on a gizmo
  // ring in that same viewport — so a camera that lurches on release undoes the
  // very look the drag was for. The bed is still allowed to grow: a model turned
  // on its side can need more of it than it did standing up.
  fitPlate(m);
  log(`rotated (${r.elapsed.toFixed(2)}s)`, 'g');
}

/** Turning the model is not a build, and it does not wait for the button.
 *
 *  Posing is done by eye — turn it, look, turn it back — and a rotation
 *  control that moves nothing until a second control is pressed cannot be
 *  used that way at all. So the pose is applied at once (the wheel commits on
 *  release, same as the slider it replaced committed on drag-end) and only
 *  the scaffold is left out of date. What was already built came off the old
 *  pose and would now be standing through the model rather than under it, so
 *  it goes rather than hanging about looking like a result. */
async function rerotate() {
  const m = active();
  if (!m || state.busy) return;
  await shaping.settle();
  busy(true);
  try {
    clearBuild(m);
    await runRotate(m);
    markStale('points');
  } catch (err) {
    log(`error: ${err.message}`, 'e');
  } finally {
    busy(false);
  }
}

ROTATION_IDS.forEach(id => $(id).addEventListener('change', rerotate));

$('asloaded').onclick = () => {
  $('rotx').value = 0; $('roty').value = 0; $('rotz').value = 0;
  showRotationValues();
  rerotate();
};

/** Take a stage-2 result, whoever asked for it. */
function absorbPoints(m, r) {
  m.points = r.points;
  m.dropped = new Set();
  // A fresh placement is not something ctrl-Z can walk back into: the edits in
  // the stack belong to a point list that no longer exists.
  m.history = [];
  m.size = r.size || null;
  m.overhangArea = r.overhang_area ?? null;
  paintUndo();
  rebuildMarkers(m);
  const forced = m.points.filter(p => p.forced).length;
  log(stage(`${m.points.length} points (${forced} mandatory) in ${r.elapsed.toFixed(2)}s`), 'g');
}

async function runPoints(m, ov, run) {
  log(stage('placing support points …'));
  const body = { overrides: ov };
  // A preset is a base the dials sit on top of, not a set of dial values: the
  // nozzle, the clearances and the printable limit come with it and have no
  // slider anywhere in the panel. Sending the name is the only way stage 2
  // hears about those. It is per-model — each entry owes whatever preset was
  // chosen while it was the selected one — so a batch spends each model's own.
  if (m.pendingPreset) body.preset = m.pendingPreset;
  const r = await postJSON(`/api/points/${m.sid}`, body, run?.ac.signal);
  halt(run);
  // Only now is the preset spent. A stopped run has not applied it, so it has
  // to still be owed to the next one.
  m.pendingPreset = null;
  absorbPoints(m, r);
}

/** Stage 2 is what floats the model, so a lift that has moved leaves the mesh
 *  on screen at the old height — either at the wrong Z outright, or carrying
 *  the local offset previewLift put on it. It is the largest thing on the wire,
 *  so it is fetched again only when one of those is actually true.
 *
 *  The lift compared against is this model's own, out of `ov` — not the slider.
 *  In a batch the slider is showing the active model's lift while some other
 *  model is being rebuilt, and reading it here would either skip a fetch the
 *  model needed or take one it did not. */
async function refloat(m, ov, run) {
  if (m.lift === ov.lift_height && m.modelMesh && m.modelMesh.position.z === 0) return;
  const was = shaping.frameOf(m);
  await loadSTL(m, `/api/mesh/${m.sid}/model`, 'model', run?.ac.signal);
  shaping.reframe(m, was);
  m.lift = ov.lift_height;
}

/** Take what the server made of the values we sent it. It normalises some of
 *  them — the link angle is clamped into the printable band, for one — so the
 *  result is the model's settings, not the request. For the active model that
 *  goes back onto the sliders; for any other it goes quietly into its own
 *  store, because writing it onto the panel would show one model's dials while
 *  naming another. */
function absorbParams(m, params, ov) {
  m.params = params;
  if (m.sid === state.activeSid) {
    syncSliders(params);
    m.settings = overrides();
    return;
  }
  const next = { ...ov };
  for (const k of Object.keys(next)) if (params[k] !== undefined) next[k] = params[k];
  m.settings = next;
}

async function runSupports(m, ov, run) {
  log(stage('building support geometry …'));
  const r = await postJSON(`/api/supports/${m.sid}`, {
    overrides: ov,
    points: m.points,
  }, run?.ac.signal);
  halt(run);
  m.dropped = new Set(r.dropped_points || []);
  absorbParams(m, r.params, ov);
  await loadSTL(m, `/api/mesh/${m.sid}/supports`, 'supports', run?.ac.signal).catch((err) => {
    // A model needing no supports at all answers 404 here, which is not news.
    // A stopped run answers with an abort, which is — it must not be swallowed
    // into "no supports needed", or stopping would look like an empty result.
    if (err.name === 'AbortError') throw err;
    log(stage('no supports needed'), 'g');
  });
  rebuildMarkers(m);

  m.volume = r.volume ?? null;
  m.lastBuild = r;
  renderStats();
  (r.warnings || []).slice(0, 5).forEach(w => log(w, 'w'));
  log(stage(`built in ${r.elapsed.toFixed(2)}s`), 'g');

  if (m.sid === state.activeSid) {
    $('download').disabled = false;
  }
}

//: g/cm^3. PLA, because that is what an FDM scaffold gets printed in more often
//: than not, and a number an order of magnitude out is worse than no number.
const DENSITY = 1.24;

/** What the run cost, in the terms somebody deciding whether to re-pose the
 *  model actually thinks in.
 *
 *  Overhang area is the one that earns its place: it is the area the scaffold
 *  has to reach, it is unaffected by any dial in the panel, and turning the
 *  model is the only thing that meaningfully shrinks it. The mass is deliberately
 *  hedged — the scaffold is exported as overlapping closed shells, so its signed
 *  volume counts every junction twice and the true figure is somewhat under.
 *
 *  Which model's numbers? The active one's, still — every other line in the
 *  panel describes the selected model and a stats block that quietly averaged
 *  the plate would be the odd one out. But a press now builds everything, so
 *  the plate gets a totals line underneath whenever there is more than one
 *  model: what came out of the press as a whole, which is the number somebody
 *  about to spend filament on it actually wants. Per-model detail stays where
 *  it can be attributed; the total stays where it cannot mislead. */
function statBlock(m, r) {
  const cells = [`<b>${r.points}</b> supports`,
    r.style === 'tree' ? `<b>${r.trunks}</b> trunk${r.trunks === 1 ? '' : 's'}` : `<b>${r.braces}</b> cross-links`];
  if (m.size) cells.push(`<b>${m.size.map(v => v.toFixed(1)).join(' × ')}</b> mm`);
  if (m.overhangArea != null) cells.push(`<b>${(m.overhangArea / 100).toFixed(1)}</b> cm&sup2; overhang`);
  if (m.volume) {
    const grams = (m.volume / 1000) * DENSITY;
    cells.push(`under <b>${grams.toFixed(1)}</b> g of support`);
  }
  cells.push(`<b>${r.faces.toLocaleString()}</b> triangles`);
  let html = `<div class="grid">${cells.map((c) => `<span>${c}</span>`).join('')}</div>`;
  if (r.dropped) {
    // The red markers are a layer that is off by default, so naming them is not
    // enough: this used to say "shown in solid red" with nothing red on screen.
    html += `<div class="bad"><i class="sw dot" style="--c:var(--c-dropped)"></i>` +
            `<span><b>${r.dropped}</b> contacts nothing could reach</span>` +
            (show.points ? '' : '<button type="button" id="showdropped">Show them</button>') + '</div>';
  }
  return html;
}

/** Everything the stats block says: the active model's own figures, plus the
 *  plate's totals once there is more than one model to total. Called after
 *  every build and on every model switch, so it never has to be kept in step
 *  with anything by hand. */
function renderStats() {
  const m = active();
  let html = m?.lastBuild ? statBlock(m, m.lastBuild) : '';

  const built = state.order.map(sid => state.models.get(sid)).filter(x => x?.lastBuild);
  if (state.order.length > 1 && built.length) {
    const sum = (f) => built.reduce((t, x) => t + (f(x) || 0), 0);
    const grams = (sum(x => x.volume) / 1000) * DENSITY;
    const dropped = sum(x => x.lastBuild.dropped);
    let line = `<span class="all">Whole mat, ${built.length} of ${state.order.length} models built: ` +
      `<b>${sum(x => x.lastBuild.points)}</b> supports, ` +
      `<b>${sum(x => x.lastBuild.faces).toLocaleString()}</b> triangles`;
    if (grams > 0) line += `, under <b>${grams.toFixed(1)}</b> g`;
    if (dropped) line += `, <b>${dropped}</b> unsupported`;
    html += line + '</span>';
  }
  $('stats').innerHTML = html || (state.order.length
    ? 'No supports yet for this model.' : 'Load a model to see what its supports come to.');
}

/** The lift is a translation in Z and nothing else, so the mesh on screen can
 *  follow the slider without asking anybody — otherwise dragging it would do
 *  nothing visible at all until the button was pressed, which reads as broken.
 *  The scaffold deliberately stays put: it no longer reaches the model, which
 *  is exactly what out of date looks like. The next build fetches the properly
 *  floated mesh back and the offset goes with it — see refloat. */
function previewLift() {
  const m = active();
  if (m?.modelMesh && m.lift !== null) {
    m.modelMesh.position.z = +$('lift').value - m.lift;
    // The overlay is drawn in the model's own object space and has no lift
    // logic of its own — it just has to ride along, or it visibly separates
    // from the surface it is supposed to be painted on.
    if (m.overhangMesh) m.overhangMesh.position.z = m.modelMesh.position.z;
    shaping.placePoints();
    sceneChanged();
  }
}

// ---------------------------------------------------------------- runs
//
// One build at a time, started and stopped by the same button.
//
// A run is a token rather than a flag, so the press that stops it and the code
// that notices are not the same piece of state: `stop` is set by the second
// press, `ac` aborts whatever request is in flight, and `halt` is where the run
// actually ends. Both halves are load-bearing. The abort is what makes stopping
// immediate on the served build; the checks are all there is under Pyodide,
// where a request is a synchronous call into a single-threaded interpreter and
// cannot be interrupted at all.
//
// Which is why `halt` sits after every result as well as before every stage. A
// stop pressed during the *last* stage has no next stage to be refused, so
// without the check after the request the run would finish and show its answer
// as though nothing had been pressed. A stopped run applies nothing: what was
// on screen stays there, and the button goes back to saying it is out of date.
//
// So stopping the serverless build waits out the stage already running, and the
// button says `stopping` until it does. That is honest, and no slower than
// pretending otherwise would be: the worker is busy either way, and freeing the
// button early would only let a second run queue up behind the first.

class Stopped extends Error {}

let activeRun = null; // the run in flight, or null
let running = null;   // its promise, for anyone who has to wait for it to let go

//: Which model of how many a batch is on, as a prefix for every stage message
//: it logs — "model 2 of 3: placing support points …". Empty for a single
//: model, so a one-model session reads exactly as it always did. Without it a
//: three-model press logs the same three lines three times and the button says
//: nothing about progress, which is indistinguishable from a hang.
let batchLabel = '';

/** Tag a stage message with which model of the batch it belongs to. */
function stage(msg) { return batchLabel ? `${batchLabel}: ${msg}` : msg; }

function halt(run) { if (run?.stop) throw new Stopped(); }

/** How far back *this* model's next build has to start, or null if it is
 *  already current. A model that has never been built is never current, however
 *  clean its stale flag looks: there is nothing on screen for it yet. */
function pendingScope(m) {
  // Asked first: a dial that only costs the geometry can be moved on a model
  // that has no contact points yet, and it still needs them placed.
  if (!m.lastBuild) return 'points';
  return m.stale;
}

/** The button. A press builds; a press while it is building stops the build.
 *
 *  A press builds *every* model on the plate, not the selected one: several
 *  models is one print, and a per-model generate button would mean pressing it
 *  once per model and remembering which ones you had done. Each model is built
 *  from its own settings and to its own staleness, so this is a batch of
 *  individual builds rather than one build of everything — see runBatch. */
function generate() {
  if (activeRun) return stopRun();
  if (!state.order.length || state.busy) return Promise.resolve();
  // A joint still in hand is a model the server has not been told about.
  if (shaping.open) return shaping.settle().then(generate);

  //: The batch, decided once, up front. Deciding it here rather than as it goes
  //: is what makes "model 2 of 3" a true statement, and it means a dial moved
  //: while the batch runs marks its model stale for the *next* press instead of
  //: silently joining this one.
  const models = state.order.map(sid => state.models.get(sid)).filter(Boolean);
  let jobs = models.map(m => ({ m, scope: pendingScope(m) })).filter(j => j.scope);
  // A press with nothing out of date rebuilds the scaffolds anyway. It is a
  // second or two, it is what was asked for, and a button that ignores a press
  // is indistinguishable from a broken one. That applies to the whole plate now:
  // pressing it means "build what is here", and building only some of it would
  // be a quieter version of the same confusion.
  if (!jobs.length) jobs = models.map(m => ({ m, scope: 'geometry' }));

  activeRun = { stop: false, ac: new AbortController() };
  running = runBatch(jobs, activeRun);
  return running;
}

/** One model, from `scope` forward. Its stale flag is cleared at the top rather
 *  than at the bottom on purpose: a dial moved while this model is building has
 *  to survive into the next press, and clearing on success would eat it. */
async function runOne(m, scope, run) {
  m.stale = null;
  //: Read once, at the top of this model's turn, rather than per stage: stage 2
  //: and stage 3 must be told the same numbers, and for the active model the
  //: source is a live sidebar somebody could be dragging.
  const ov = settingsFor(m);
  if (m.sid === state.activeSid) m.settings = ov;
  if (scope !== 'geometry') {
    await runPoints(m, ov, run);
    halt(run);
    await refloat(m, ov, run);
    halt(run);
  }
  await runSupports(m, ov, run);
}

/** Work through the batch a model at a time.
 *
 *  Sequential, not parallel: both front ends are one pipeline behind one
 *  session store, and the serverless one is a single-threaded interpreter in a
 *  worker — firing three builds at once would queue them anyway, with no way to
 *  say which one the button is waiting on.
 *
 *  What a stopped batch leaves behind is the part worth being precise about.
 *  Models already finished keep their fresh scaffold and are current; the model
 *  that was interrupted and every model the batch never reached are put back to
 *  the scope they were owed, so the button lights up stale and the next press
 *  picks them up exactly where this one left off. Nothing is half-applied: a
 *  stage that did not return applies nothing, same as it always did. */
async function runBatch(jobs, run) {
  busy(true);
  setWorking('working');
  const many = jobs.length > 1;
  let at = 0;
  try {
    for (; at < jobs.length; at++) {
      halt(run);
      const { m, scope } = jobs[at];
      batchLabel = many ? `model ${at + 1} of ${jobs.length}` : '';
      // Which file, once, at the top of its turn — the per-stage lines below
      // carry only the counter, which is what fits on the button.
      if (many) log(`${batchLabel}: ${m.name}`);
      await runOne(m, scope, run);
    }
  } catch (err) {
    // Whatever did not finish leaves that model's view where it already was:
    // out of date, and now saying so again. So does everything after it — the
    // press that was going to build them never got there.
    for (let i = at; i < jobs.length; i++) markStaleOn(jobs[i].m, jobs[i].scope);
    if (err instanceof Stopped || err.name === 'AbortError') {
      log(many ? `stopped — ${at} of ${jobs.length} models built` : 'stopped', 'w');
    } else {
      log(`error: ${err.message}`, 'e');
    }
  } finally {
    batchLabel = '';
    activeRun = null;
    running = null;
    busy(false);
  }
}

/** Ask the run in flight to stop, and hand back something to wait on. It is not
 *  over when this returns — see the note above — so the button goes on saying
 *  what it is doing until it is. */
function stopRun() {
  if (!activeRun) return Promise.resolve();
  if (!activeRun.stop) {
    activeRun.stop = true;
    activeRun.ac.abort();
    log('stopping …', 'w');
    setWorking('stopping');
    paintGenerate();
  }
  return running ?? Promise.resolve();
}

const TIP_STALE = 'Something changed since these supports were built. Builds every model on the mat (G)';
const TIP_IDLE = 'The supports match the settings. Press to build every model again (G)';
const TIP_RUNNING = 'Press again to stop';
const TIP_STOPPING = 'Stopping. The step already running has to finish first';

/** Everything the button says about itself, in one place: whether it can be
 *  pressed, whether the view a press would replace is out of date, and which of
 *  the two things a press would do. */
function paintGenerate() {
  const b = $('generate');
  // Any model, not the selected one: a press builds the plate, so the button is
  // out of date the moment *anything* on it is. A model whose dials were moved
  // and which was then switched away from would otherwise leave the button
  // looking current while a press would visibly rebuild it.
  const anyStale = [...state.models.values()].some(m => pendingScope(m) !== null);
  b.disabled = !state.order.length || (state.busy && !activeRun) || !!activeRun?.stop;
  b.classList.toggle('running', !!activeRun);
  b.classList.toggle('stale', !activeRun && anyStale);
  if (!activeRun) $('genlabel').textContent = 'Generate supports';
  $('gentip').textContent = activeRun ? (activeRun.stop ? TIP_STOPPING : TIP_RUNNING)
    : !state.order.length ? 'Load a model first' : anyStale ? TIP_STALE : TIP_IDLE;
  paintModelFacts();
}

$('generate').addEventListener('click', generate);

// ------------------------------------------------------------------ panel

//
// The settings are a drawing of a support, and its parts are the tabs. Which
// part was last open is remembered — the panel you left is the panel you come
// back to. See anatomy.js for the drawing itself.
//
const PART_KEY = 'rsupport.part';
let part = 'contacts';
let partPeek = null;    // the tab under the pointer, picked out while it is there

/** Trees have no shafts to tie together, and a shaft has no trunk. The page
 *  shows the parts and the names that go with the style in force. */
function paintStyle() {
  document.body.dataset.style = supportStyle();
  if (!partsFor(supportStyle()).includes(part)) selectPart('shafts');
}

function paintAnatomy() {
  const v = { style: supportStyle() };
  for (const id of VALUE_IDS) v[id] = +$(id).value;
  v.braces = $('braces').checked;
  v.tipstyle = $('tipstyle').value;
  drawAnatomy($('drawing'), v, partPeek ?? part);
}

function selectPart(next, focus = false) {
  if (!partsFor(supportStyle()).includes(next)) next = 'contacts';
  part = next;
  partPeek = null;
  for (const p of PARTS) {
    const tab = $('tab-' + p), on = p === part;
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
    $('part-' + p).hidden = !on;
    if (on && focus) tab.focus();
  }
  hideHelp();
  paintAnatomy();
  try { localStorage.setItem(PART_KEY, part); } catch { /* private mode */ }
}

for (const p of PARTS) {
  const tab = $('tab-' + p);
  tab.addEventListener('click', () => selectPart(p));
  tab.addEventListener('pointerenter', () => { partPeek = p; paintAnatomy(); });
}
$('parts').addEventListener('pointerleave', () => { partPeek = null; paintAnatomy(); });
$('parts').addEventListener('keydown', (e) => {
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key], parts = partsFor(supportStyle());
  const at = e.key === 'Home' ? 0 : e.key === 'End' ? parts.length - 1
    : step ? (parts.indexOf(part) + step + parts.length) % parts.length : null;
  if (at === null) return;
  e.preventDefault();
  selectPart(parts[at], true);
});
new ResizeObserver(paintAnatomy).observe($('drawing'));

/** A tool's panel ends above the strip along the bottom, whatever the window. */
function fitPanels() {
  const floor = $('botbar').getBoundingClientRect().top || $('stage').getBoundingClientRect().bottom;
  for (const id of ['cutPanel', 'posePanel']) {
    const panel = $(id);
    if (panel.hidden) continue;
    // Docked along the bottom on a phone, where the stylesheet sizes it.
    if (getComputedStyle(panel).position === 'absolute') { panel.style.maxHeight = ''; continue; }
    panel.style.maxHeight = `${Math.max(floor - panel.getBoundingClientRect().top - 8, 150)}px`;
  }
}
const panelRoom = new ResizeObserver(fitPanels);
for (const id of ['stage', 'topbar', 'botbar', 'modelsSection', 'cutPanel', 'posePanel']) panelRoom.observe($(id));
$('drawing').addEventListener('click', (e) => {
  const hit = e.target.closest('[data-part]');
  if (hit) selectPart(hit.dataset.part);
});

//
// Each dial explains itself on hover. The bubble is placed out over the canvas,
// clear of the panel, because the description is no use if it covers the thing
// being described — you have to see what you are dragging while you read what
// it does. Only when there is no canvas to the left (the stacked layout) does
// it go above or below the row instead, still never on top of it.
//
const help = document.createElement('div');
help.id = 'help';
document.body.appendChild(help);

let helpRow = null;

function hideHelp() {
  if (!helpRow) return;
  helpRow = null;
  help.classList.remove('on');
}

function showHelp(row) {
  if (row === helpRow) return;
  helpRow = row;
  help.innerHTML = row.dataset.help;

  const GAP = 10;
  const r = row.getBoundingClientRect();
  const panel = $('panel').getBoundingClientRect();

  // Measure where it will not be clipped, then place it.
  help.className = 'on';
  help.style.left = '0px';
  help.style.top = '0px';
  const w = help.offsetWidth, h = help.offsetHeight;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));

  if (panel.left >= w + GAP * 2) {
    const top = clamp(r.top + r.height / 2 - h / 2, GAP, innerHeight - h - GAP);
    help.classList.add('at-left');
    help.style.left = `${panel.left - w - GAP}px`;
    help.style.top = `${top}px`;
    help.style.setProperty('--point', `${clamp(r.top + r.height / 2 - top, 10, h - 10)}px`);
  } else {
    const above = r.top - h - GAP >= GAP;
    const left = clamp(r.left, GAP, innerWidth - w - GAP);
    help.classList.add(above ? 'at-top' : 'at-bottom');
    help.style.left = `${left}px`;
    help.style.top = `${above ? r.top - h - GAP : r.bottom + GAP}px`;
    help.style.setProperty('--point', `${clamp(r.left + 26 - left, 12, w - 12)}px`);
  }
}

const panelEl = $('panel');
panelEl.addEventListener('pointerover', (e) => {
  // The name of the dial explains it, not the whole row: a bubble that comes up
  // over the model every time a slider is reached for is in the way.
  const row = e.target.closest('.row[data-help] > label')?.parentNode;
  if (row) showHelp(row); else hideHelp();
});
panelEl.addEventListener('pointerleave', hideHelp);
// Tabbing through the panel is the same journey without a mouse.
panelEl.addEventListener('focusin', (e) => {
  const row = e.target.closest('.row[data-help]');
  if (row && e.target.matches(':focus-visible')) showHelp(row);
});
panelEl.addEventListener('focusout', (e) => {
  if (!e.relatedTarget || !e.relatedTarget.closest('.row[data-help]')) hideHelp();
});
// A bubble pinned to a row that has since scrolled away is pointing at nothing.
$('scroll').addEventListener('scroll', hideHelp);
addEventListener('resize', hideHelp);

// -------------------------------------------------------------- cut and pose

const shaping = createShaping({
  state, active, api, postJSON, log, busy, wake, sceneChanged, cssColor, settingsFor,
  loadSTL, clearBuild, markStale, applyVisibility, renderModelChips, paintUndo,
  mirrorRange, showValue, breakUp, setBeside, aimAt,
});

// ------------------------------------------------------------- interaction

//
// Deleting a contact is one click and adding one is shift-click, so a misplaced
// click used to cost a support with no way back short of nudging spacing to
// force a whole fresh placement. Every hand edit now files the list it started
// from, and ctrl-Z walks back through them.
//
// A plain click that lands on a model other than the active one does neither
// of those — it switches which model is active, the viewport equivalent of
// the model chips in the panel. Shift-click and marker deletion still only
// ever act on the active model's own mesh and markers.
//
function pushHistory(m) {
  m.history.push(m.points.slice());
  if (m.history.length > UNDO_DEPTH) m.history.shift();
  paintUndo();
}

/** What undo would take back on the selected model, latest first: posing it
 *  clears its contacts, so hand edits still there came after, and a piece did
 *  not exist to be edited until its model was cut. */
function lastChange() {
  const m = active();
  if (!m) return null;
  if (m.history.length) return 'the last contact point you added or deleted';
  if (m.poses || shaping.moved) return 'the last joint you posed';
  if (state.cuts.has(m.cutFrom)) return 'the cut';
  return null;
}

function paintUndo() {
  const what = lastChange();
  $('undo').disabled = !what;
  $('undo').title = what ? `Undo ${what} (Ctrl+Z)` : 'Nothing to undo';
  $('resetpoints').disabled = !active()?.history.length;
}

/** Put the selected model back the way it was before its last joint moved. */
async function unpose(m) {
  await shaping.settle();
  busy(true);
  try {
    const r = await postJSON(`/api/unpose/${m.sid}`);
    clearBuild(m);
    m.poses = r.undo;
    m.summary = r.summary;
    await loadSTL(m, `/api/mesh/${m.sid}/model`, 'model');
    m.group.position.x -= r.shift[0];
    m.group.position.y -= r.shift[1];
    shaping.undone(m, r);
    markStale('points');
    renderModelChips();
    log('undone — the joint is back where it was');
  } catch (err) {
    log(`error: ${err.message}`, 'e');
  } finally {
    paintUndo();
    busy(false);
  }
}

function undo() {
  const m = active();
  if (!m || state.busy) return;
  if (!m.history.length) {
    if (shaping.moved) shaping.straighten();
    else if (m.poses) unpose(m);
    else if (state.cuts.has(m.cutFrom)) shaping.settle().then(() => rejoin(m.cutFrom));
    return;
  }
  m.points = m.history.pop();
  m.dropped = new Set();
  paintUndo();
  rebuildMarkers(m);
  log(`undone — ${m.points.length} points`);
  markStale('geometry');
}

addEventListener('keydown', (e) => {
  // Not while a number box has the caret: there ctrl-Z is the browser's, and
  // undoing a keystroke is what the user means.
  if (document.activeElement?.tagName === 'INPUT'
      && document.activeElement.type === 'number') return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
    e.preventDefault();
    undo();
  }
});
$('undo').onclick = undo;

const raycaster = new THREE.Raycaster();
const ndc = new THREE.Vector2();
let downAt = null;

function setNdcFromEvent(e) {
  const rect = renderer.domElement.getBoundingClientRect();
  ndc.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
  ndc.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
}

// -------------------------------------------------------- gizmo dragging
//
// Both gizmo drags take over the gesture from OrbitControls: `controls`
// checks `enabled` at the top of its own pointermove handler (see
// OrbitControls.js), so switching it off here — even though OrbitControls'
// own pointerdown listener, registered first, already ran by the time this
// one does — still stops it before the camera actually moves on the very
// next move event. Both drags end the same way a dragged wheel ended: the
// range's `change` event still applies the rotation exactly once, on
// release, through `rerotate` below — nothing about that commit path
// changed, only what moves the value.

let ringDrag = null; // { axis, plane, pivot, u, v, startValue, prevAngle, accumDeg }
let moveDrag = null; // { m, plane, start: Vector3, startX, startY }

function axisVector(axis) {
  return axis === 'x' ? new THREE.Vector3(1, 0, 0)
       : axis === 'y' ? new THREE.Vector3(0, 1, 0)
       :                 new THREE.Vector3(0, 0, 1);
}

/** Two vectors spanning the plane perpendicular to `axis` — an arbitrary but
 *  fixed frame for measuring an angle in that plane. Only the *change* in
 *  that angle over a drag is ever used, so which direction reads as zero
 *  never matters. */
function planeBasis(axis) {
  const arbitrary = Math.abs(axis.y) < 0.99 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0);
  const u = new THREE.Vector3().crossVectors(arbitrary, axis).normalize();
  const v = new THREE.Vector3().crossVectors(axis, u).normalize();
  return [u, v];
}

function angleInPlane(point, pivot, u, v) {
  const rel = point.clone().sub(pivot);
  return THREE.MathUtils.radToDeg(Math.atan2(rel.dot(v), rel.dot(u)));
}

/** `a - b`, wrapped into (-180, 180] — so a drag that sweeps past ±180° reads
 *  as a small step in the right direction instead of a 360° jump. */
function shortestDelta(a, b) {
  return (((a - b + 180) % 360) + 360) % 360 - 180;
}

/** Rotate `m`'s mesh by `deg` about `axis`, pivoting on `pivot` (in the
 *  model's own group-local space — the gizmo's own centre, see buildGizmo)
 *  rather than the mesh's local origin, which is the plate, not the model's
 *  middle. This is a preview only: the mesh this is applied to is discarded
 *  and replaced wholesale the moment the commit's fresh geometry arrives (see
 *  loadSTL), so there is nothing to reset it back out of afterwards. */
function previewRotation(m, axis, pivot, deg) {
  const q = new THREE.Quaternion().setFromAxisAngle(axis, THREE.MathUtils.degToRad(deg));
  const rotatedPivot = pivot.clone().applyQuaternion(q);
  m.modelMesh.position.copy(pivot).sub(rotatedPivot);
  m.modelMesh.quaternion.copy(q);
  sceneChanged();
  if (m.overhangMesh) {
    m.overhangMesh.position.copy(m.modelMesh.position);
    m.overhangMesh.quaternion.copy(q);
  }
}

function startRingDrag(mesh, e) {
  const m = active();
  if (!m || !gizmoGroup) return;
  const axisName = mesh.userData.axis;
  const axis = axisVector(axisName);
  const pivot = gizmoGroup.getWorldPosition(new THREE.Vector3());
  const [u, v] = planeBasis(axis);
  const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(axis, pivot);
  const hitPoint = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(plane, hitPoint)) return;
  const startAngle = angleInPlane(hitPoint, pivot, u, v);
  ringDrag = {
    axis: axisName, plane, pivot, u, v,
    startValue: +$('rot' + axisName).value,
    prevAngle: startAngle,
    accumDeg: 0,
    m, localPivot: gizmoGroup.position.clone(),
  };
  controls.enabled = false;
  try { renderer.domElement.setPointerCapture(e.pointerId); } catch { /* already gone */ }
}

function updateRingDrag(e) {
  setNdcFromEvent(e);
  raycaster.setFromCamera(ndc, camera);
  const hitPoint = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(ringDrag.plane, hitPoint)) return;
  const angle = angleInPlane(hitPoint, ringDrag.pivot, ringDrag.u, ringDrag.v);
  ringDrag.accumDeg += shortestDelta(angle, ringDrag.prevAngle);
  ringDrag.prevAngle = angle;
  // Whole degrees, same as the old wheel's own Math.round — the box shows no
  // decimals (see DECIMALS.rotx) and the range's own step is 1. Rounding here
  // rather than leaving it to `endRingDrag`'s step reset matters: a browser
  // re-clamps a range's *current* value to its step the moment `.step`
  // changes, so a small, still-fractional drag would otherwise silently snap
  // to 0 on release instead of committing the whole-degree turn it was.
  const value = Math.max(-180, Math.min(180, Math.round(ringDrag.startValue + ringDrag.accumDeg)));
  const s = $('rot' + ringDrag.axis);
  s.step = 'any';
  s.value = value;
  s.dispatchEvent(new Event('input')); // keeps the readout box in step, same as the old wheel
  previewRotation(ringDrag.m, axisVector(ringDrag.axis), ringDrag.localPivot, value - ringDrag.startValue);
}

function endRingDrag() {
  const s = $('rot' + ringDrag.axis);
  s.step = s.dataset.step;
  controls.enabled = true;
  ringDrag = null;
  // Applies on release, same as letting go of the old wheel — rotation is
  // one of the two dials that acts at once rather than waiting for the
  // generate button (see the note above `rerotate`).
  s.dispatchEvent(new Event('change'));
}

/** Movement mode has no gizmo mesh at all — dragging the model's own surface
 *  is the whole control, the same direct-body drag Bambu Studio itself
 *  supports. The drag plane is simply world Z=0: only the XY component of
 *  where it crosses that plane is ever read, so which Z it sits at makes no
 *  difference to the result. */
function startMoveDrag(m, e) {
  const plane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
  const start = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(plane, start)) return;
  moveDrag = { m, plane, start, startX: m.group.position.x, startY: m.group.position.y };
  controls.enabled = false;
  try { renderer.domElement.setPointerCapture(e.pointerId); } catch { /* already gone */ }
}

function updateMoveDrag(e) {
  setNdcFromEvent(e);
  raycaster.setFromCamera(ndc, camera);
  const point = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(moveDrag.plane, point)) return;
  // Overrides layoutNewModel's automatic spacing outright, same as it says
  // it would — there is nothing to reconcile, the group position is just
  // whichever of the two touched it last.
  moveDrag.m.group.position.x = moveDrag.startX + (point.x - moveDrag.start.x);
  moveDrag.m.group.position.y = moveDrag.startY + (point.y - moveDrag.start.y);
  sceneChanged();
  // Z is never touched — lift_height on the panel is the only thing that
  // governs it, per CLAUDE.md.
}

function endMoveDrag() {
  controls.enabled = true;
  fitPlate(moveDrag.m);
  moveDrag = null;
}

renderer.domElement.addEventListener('pointerdown', (e) => {
  downAt = { x: e.clientX, y: e.clientY };
  if (state.busy) return;
  const m = active();
  if (!m) return;
  setNdcFromEvent(e);
  raycaster.setFromCamera(ndc, camera);

  if (gizmoMode === 'rotate' && gizmoPicks) {
    const hit = raycaster.intersectObjects(Object.values(gizmoPicks), false)[0];
    if (hit) { startRingDrag(hit.object, e); e.preventDefault(); return; }
  }
  if (gizmoMode === 'move' && m.modelMesh) {
    const hit = raycaster.intersectObject(m.modelMesh, false)[0];
    if (hit) { startMoveDrag(m, e); e.preventDefault(); return; }
  }
  if (shaping.down(raycaster)) {
    controls.enabled = false;
    try { renderer.domElement.setPointerCapture(e.pointerId); } catch { /* already gone */ }
    e.preventDefault();
  }
});

renderer.domElement.addEventListener('pointermove', (e) => {
  if (ringDrag) { updateRingDrag(e); return; }
  if (moveDrag) { updateMoveDrag(e); return; }
  if (e.buttons && downAt && Math.hypot(e.clientX - downAt.x, e.clientY - downAt.y) > 4) {
    setNdcFromEvent(e);
    raycaster.setFromCamera(ndc, camera);
    if (shaping.drag(raycaster, camera)) return;
  }
  // Idle hover: which ring, if any, would a click grab right now — the only
  // feedback besides the cursor that a ring is about to be draggable.
  if (gizmoMode === 'rotate' && gizmoPicks) {
    setNdcFromEvent(e);
    raycaster.setFromCamera(ndc, camera);
    const hit = raycaster.intersectObjects(Object.values(gizmoPicks), false)[0];
    setGizmoHover(hit ? hit.object.userData.axis : null);
    canvas.style.cursor = hit ? 'grab' : '';
    return;
  }
  // Same courtesy for a contact: it is a small target, and a click on one takes
  // it away. Only while they are showing, and never mid-orbit.
  const m = active();
  if (gizmoMode === 'pose' && !e.buttons) {
    setNdcFromEvent(e);
    raycaster.setFromCamera(ndc, camera);
    canvas.style.cursor = shaping.hover(raycaster) ?? 'crosshair';
    return;
  }
  if (show.points && m?.markers.length && !e.buttons && !gizmoMode) {
    setNdcFromEvent(e);
    raycaster.setFromCamera(ndc, camera);
    canvas.style.cursor = raycaster.intersectObjects(m.markers, false).length ? 'pointer' : '';
  } else canvas.style.cursor = { move: 'move', cut: 'crosshair', pose: 'crosshair' }[gizmoMode] ?? '';
});

renderer.domElement.addEventListener('pointerup', (e) => {
  if (ringDrag) { endRingDrag(); downAt = null; return; }
  if (moveDrag) { endMoveDrag(); downAt = null; return; }
  if (shaping.up()) { controls.enabled = true; downAt = null; return; }
  controls.enabled = true;
  // Ignore the pointerup that ends an orbit drag.
  if (!downAt || Math.hypot(e.clientX - downAt.x, e.clientY - downAt.y) > 4) return;
  if (state.busy) return;
  const m = active();
  if (!m) return;

  setNdcFromEvent(e);
  raycaster.setFromCamera(ndc, camera);

  if (gizmoMode === 'pose' && shaping.pickPoint(raycaster)) { paintHint(); return; }
  if (gizmoMode === 'cut' || gizmoMode === 'pose') {
    // What is on screen, which while a joint is in hand is its preview.
    const seen = [...state.models.values()].map((x) => x.posing ?? x.modelMesh).filter(Boolean);
    const hit = raycaster.intersectObjects(seen, false)[0];
    const owner = hit && [...state.models.values()].find((x) => (x.posing ?? x.modelMesh) === hit.object);
    if (!owner) return;
    const local = hit.object.worldToLocal(hit.point.clone());
    switchModel(owner.sid).then(() => shaping.pick(owner, local)).then(paintHint);
    return;
  }

  if (e.shiftKey) {
    if (!m.modelMesh) return;
    const hit = raycaster.intersectObject(m.modelMesh, false)[0];
    if (!hit) return;
    const n = hit.face.normal.clone().transformDirection(m.modelMesh.matrixWorld);
    // The group carries a purely visual layout offset (see layoutNewModel) —
    // the point sent to the server has to be back in the model's own local
    // frame, the one it thinks z=0 and the plate mean.
    const local = hit.point.clone().sub(m.group.position);
    pushHistory(m);
    m.points.push({
      position: local.toArray(),
      normal: n.toArray(),
      forced: true,          // a hand-placed support is never thinned away
      source: 'manual',
    });
    log('added a support');
    m.dropped = new Set();
    rebuildMarkers(m);
    markStale('geometry');
    return;
  }

  if (m.markers.length && show.points) {
    const hit = raycaster.intersectObjects(m.markers, false)[0];
    if (hit && hit.instanceId != null) {
      // Instances are grouped by flavour, so the instance index is not the
      // point index — the mesh carries the mapping back.
      pushHistory(m);
      m.points.splice(hit.object.userData.at[hit.instanceId], 1);
      log('deleted a support');
      m.dropped = new Set();
      rebuildMarkers(m);
      markStale('geometry');
      return;
    }
  }

  // Nothing above matched: a plain click on some model's surface. If it is a
  // model other than the active one, that click is the whole gesture — click
  // a model to make it active, same as clicking its chip in the panel.
  const meshes = [...state.models.values()].map((x) => x.modelMesh).filter(Boolean);
  if (!meshes.length) return;
  const hit = raycaster.intersectObjects(meshes, false)[0];
  if (!hit) return;
  const owner = [...state.models.values()].find((x) => x.modelMesh === hit.object);
  if (owner && owner.sid !== state.activeSid) switchModel(owner.sid);
});

// A cancelled gesture (an interrupted browser/OS drag) skips pointerup
// entirely — this drops the drag without committing it, same treatment
// pointercancel already got on the old wheel.
renderer.domElement.addEventListener('pointercancel', () => {
  if (ringDrag) { controls.enabled = true; $('rot' + ringDrag.axis).step = $('rot' + ringDrag.axis).dataset.step; ringDrag = null; }
  if (moveDrag) { controls.enabled = true; moveDrag = null; }
  shaping.up();
  controls.enabled = true;
  downAt = null;
});

function setLayer(k, on) {
  show[k] = on;
  const btn = document.querySelector(`[data-toggle="${k}"]`);
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-pressed', String(on));
  applyVisibility();
  if (k === 'points') { renderStats(); paintHint(); }
}

// The stats block is rewritten on every build, so its button is listened for
// from outside it.
$('stats').addEventListener('click', (e) => { if (e.target.id === 'showdropped') setLayer('points', true); });

/** One line saying what the pointer does right now, instead of a standing list
 *  of everything it could ever do. The full list is behind Help. */
function paintHint() {
  $('hinttext').textContent = gizmoMode === 'rotate' ? 'Drag a ring to turn the selected model, or type the degrees above'
    : shaping.hint() ? shaping.hint()
    : gizmoMode === 'move' ? 'Drag the selected model across the mat. Its height is the Lift setting'
    : show.points ? 'Click a contact point to delete it. Shift-click the model to add one'
    : 'Shift-click the model to add a support' + (state.order.length > 1 ? '. Click another model to select it' : '');
}

document.querySelectorAll('[data-toggle]').forEach(btn => {
  const k = btn.dataset.toggle;
  // Every other chip is a bare visibility flag; this one has to fetch data
  // the first time it is switched on, so it keeps its own handler above.
  if (k === 'overhang') { btn.onclick = () => toggleOverhang(btn); return; }
  // The two gizmo modes are mutually exclusive and have real scene setup and
  // teardown to do — see setGizmoMode above — so, same as overhang, they
  // keep their own handler instead of the bare show[] flip below.
  if (k === 'rotatemode') { btn.onclick = () => setGizmoMode('rotate'); return; }
  if (k === 'movemode') { btn.onclick = () => setGizmoMode('move'); return; }
  if (k === 'cutmode') { btn.onclick = () => setGizmoMode('cut'); return; }
  if (k === 'posemode') { btn.onclick = () => setGizmoMode('pose'); return; }
  btn.onclick = () => setLayer(k, !show[k]);
});

//
// What each dial costs the next build. Placement is the expensive stage and
// almost nothing needs it: only the two dials that decide where a contact goes,
// and the lift, which moves every contact by moving the model under them.
//
// This is a table read by one delegated listener rather than a listener per
// dial. Twenty-odd `addEventListener` lines had already lost one — the
// plate-only checkbox had none at all, so ticking it changed nothing until some
// other dial was touched — and a table cannot go quiet like that: a dial
// missing from it is a dial that visibly never marks the view out of date.
//
const DIAL_SCOPE = {};
for (const id of ['spacing', 'overhang', 'lift']) DIAL_SCOPE[id] = 'points';
for (const id of ['style-resin', 'style-tree', 'trunk', 'tip', 'shaft', 'tipstyle', 'plateonly', 'lean', 'parenting',
                  'braces', 'bracethick', 'bracespan', 'braceangle',
                  'braceheadroom', 'bracespacing', 'bracestart',
                  'base', 'baseh', 'cone', 'coneh']) DIAL_SCOPE[id] = 'geometry';
//
// Which dials belong to which part of the drawing, and what the server calls
// each, so a part can say that its own contents have wandered from the preset. The mapping is here rather than in the markup
// because the override names are here too — one list to keep in step, not two.
//
const PART_KEYS = {
  contacts: { spacing: 'support_spacing', overhang: 'overhang_angle_deg' },
  tips:     { tip: 'tip_diameter', tipstyle: 'tip_style' },
  arms:     { parenting: 'parenting', lean: 'strut_lean_deg' },
  links:    { braces: 'brace_enabled', bracethick: 'brace_diameter', bracespan: 'brace_max_span',
              braceangle: 'brace_angle_deg', bracespacing: 'brace_interval',
              bracestart: 'brace_start_height', braceheadroom: 'brace_headroom' },
  shafts:   { shaft: 'shaft_lower_diameter', trunk: 'trunk_diameter', plateonly: 'plate_only' },
  cone:     { cone: 'join_cone_diameter', coneh: 'join_cone_height' },
  base:     { base: 'foot_diameter', baseh: 'foot_height' },
  lift:     { lift: 'lift_height' },
};

// Every dial gets its own way back, beside it, there only while it is off the
// preset. Reverting everything to undo one dial costs the other nineteen.
for (const [id, k] of Object.values(PART_KEYS).flatMap(Object.entries)) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'plain undo1';
  b.title = 'Back to the preset';
  b.setAttribute('aria-label', `Put ${$(id).labels[0]?.textContent ?? id} back to the preset`);
  b.innerHTML = '<svg viewBox="0 0 16 16"><path d="M3.2 6.4A5.2 5.2 0 1 1 3 9.4M3 2.8v3.6h3.6"/></svg>';
  b.addEventListener('click', () => {
    const el = $(id), was = baseline()?.[k];
    if (was === undefined) return;
    if (el.type === 'checkbox') el.checked = was;
    else { if (el.type === 'range') el.step = 'any'; el.value = was; }
    if (VALUE_IDS.includes(id)) showValue(id);
    // The same event a hand on the dial sends, so this costs what moving it
    // costs: it marks the view out of date and builds nothing.
    el.dispatchEvent(new Event('change', { bubbles: true }));
  });
  $(id).closest('.row').appendChild(b);
}

/** The values the preset select is naming, for the selected model or, before
 *  there is one, for the panel. */
function baseline() { return active()?.preset ?? state.presets?.[state.presetName]; }

/** Has this dial been moved off the preset? Slider values are floats that have
 *  been through JSON and a toFixed, so an exact test would report drift that
 *  is not there. */
function differs(a, b) {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) > 1e-6;
  return a !== b;
}

/** Put a dot on every part that no longer matches the preset the select is
 *  still naming, and offer the way back. Without this the panel simply lies
 *  after the first nudge: it goes on saying "ender3" whatever you do to it. */
function markDrift() {
  const was = baseline();
  if (!was) return;
  const now = overrides();
  let any = was.support_style !== undefined && now.support_style !== was.support_style;
  for (const [name, dials] of Object.entries(PART_KEYS)) {
    let off = false;
    for (const [id, k] of Object.entries(dials)) {
      const moved = was[k] !== undefined && differs(now[k], was[k]);
      off = off || moved;
      const el = $(id);
      el.closest('.row').classList.toggle('off', moved);
      if (el.type === 'range' && was[k] !== undefined) el.style.setProperty('--d', fraction(el, was[k]));
    }
    any = any || off;
    const dot = $('tab-' + name).querySelector('.drift');
    dot.classList.toggle('on', off);
    dot.title = off ? 'Changed from the preset' : '';
  }
  $('revert').disabled = !any;
}

/** Adopt a preset wholesale: every dial it names, and the name itself.
 *
 *  Both halves matter. The dials matter because stage 3 is told the panel's own
 *  values, so leaving the sliders where they were meant a new preset placed its
 *  points and then had its geometry built out of the old preset's numbers. The
 *  name matters because half of a preset — the nozzle, the clearances, the
 *  printable limit — reaches no slider at all, and only stage 2 being told the
 *  name picks that half up. It rides on m.pendingPreset until it does. */
function applyPreset(name) {
  state.presetName = name;
  const m = active();
  const p = state.presets?.[name];
  if (p) {
    if (m) m.preset = p;
    syncSliders(p);
  }
  if (m) {
    m.pendingPreset = name;
    // syncSliders moves the dials in code, which fires no `change` event, so
    // the panel listener that normally files them never runs.
    captureSettings();
    markDrift();
    markStale('points');
  }
}

$('preset').addEventListener('change', () => applyPreset($('preset').value));
$('revert').onclick = () => applyPreset($('preset').value);

// Anything moved anywhere in the panel can put a section out of step with the
// preset and put the view out of step with the panel, so both checks ride on
// the panel rather than on twenty-odd controls. The number boxes write through
// their slider, so a typed value arrives here as a change on the slider's id,
// which is what DIAL_SCOPE is keyed by.
$('panel').addEventListener('change', (e) => {
  // The dials belong to the selected model, so a move is filed on it here and
  // nowhere else. Still not a listener that runs a stage — it copies a value
  // and stops, exactly as markStale does.
  paintStyle();
  captureSettings();
  markDrift();
  paintAnatomy();
  if (e.target.id === 'lift') previewLift();
  const scope = DIAL_SCOPE[e.target.id];
  if (scope) markStale(scope);
});
// The drawing follows a dial while it is still moving. That is the drawing and
// nothing else: what is on the canvas waits for the button, as ever.
$('panel').addEventListener('input', (e) => { if (e.target.id in DIAL_SCOPE) paintAnatomy(); });

// Not a dial: an instruction, and one whose whole point is to throw the hand
// edits away. Marking the view out of date and waiting would leave the edits on
// screen with nothing saying they had been discarded, so this one runs.
$('resetpoints').onclick = () => {
  markStale('points');
  generate();
};

/** Say on the button what is about to land in the downloads folder. */
function paintDownload() {
  const kind = $('fmt3mf').checked ? '3MF' : 'STL';
  $('dllabel').textContent = $('dlsep').checked ? `Download 2 ${kind}s` : `Download ${kind}`;
}
for (const id of ['fmt3mf', 'dlsep']) $(id).addEventListener('change', paintDownload);
paintDownload();
// A menu that stays open over the panel after you have finished with it.
for (const id of ['dlmore', 'samples']) {
  addEventListener('pointerdown', (e) => { if (!e.target.closest('#' + id)) $(id).open = false; });
}

$('download').onclick = async () => {
  const m = active();
  if (!m) return;
  await shaping.settle();
  const fmt = $('fmt3mf').checked ? '3mf' : 'stl';
  const separate = $('dlsep').checked;
  // Serverless there is nothing to navigate to: the file is assembled in the
  // tab and handed over as a blob. `download` hides which of the two it is.
  try {
    busy(true);
    if (separate) {
      // Two plain files, not a zip — a browser can balk at saving two files
      // from one click at once, so the model download always finishes before
      // the supports one starts.
      await download(`/api/export/${m.sid}?fmt=${fmt}&separate=true&part=model`);
      try {
        await download(`/api/export/${m.sid}?fmt=${fmt}&separate=true&part=supports`);
      } catch (err) { log(`no supports to export yet: ${err.message}`, 'w'); }
    } else {
      await download(`/api/export/${m.sid}?fmt=${fmt}&separate=false`);
    }
  } catch (err) { log(`export failed: ${err.message}`, 'e'); }
  finally { busy(false); }
};

// ---------------------------------------------------------------- dropping

const drop = $('drop');
for (const ev of ['dragenter', 'dragover']) {
  document.addEventListener(ev, (e) => {
    e.preventDefault();
    drop.classList.remove('hide');
    drop.classList.add('over');
    $('droptitle').textContent = state.order.length ? 'Drop to add it to the mat' : 'Drop a model on the mat';
  });
}
document.addEventListener('dragleave', (e) => {
  if (e.relatedTarget) return;
  drop.classList.remove('over');
  if (state.activeSid) drop.classList.add('hide');
});
document.addEventListener('drop', (e) => {
  e.preventDefault();
  drop.classList.remove('over');
  const files = [...(e.dataTransfer?.files ?? [])];
  if (files.length) uploadAll(files); else if (state.activeSid) drop.classList.add('hide');
});

/** One after another, each built before the next arrives: both front ends are
 *  one pipeline behind one store, and the first model of several is worth
 *  looking at while the rest are still on their way. */
async function uploadAll(files) {
  for (const f of files) await upload(f);
}

function pickFiles() {
  const input = document.createElement('input');
  input.type = 'file';
  input.multiple = true;
  input.accept = '.stl,.obj,.ply,.3mf,.off';
  input.onchange = () => { if (input.files.length) uploadAll([...input.files]); };
  input.click();
}
// The whole canvas is the target while it is empty. "Choose a file" is inside
// it and has no handler of its own: the click carries on up to this one.
drop.addEventListener('click', pickFiles);
$('addmodel').onclick = pickFiles;

// A first visit has nothing on the canvas and no way to get anything there
// without going and finding an STL, which is a poor advertisement for a tool
// whose whole output is visual. The samples ship with the page — they are static
// assets, so they work the same served from Python or from a bundle on Pages.
// Every button that names one loads it, on the drop card and in the list alike.
async function loadSample(name) {
  if (state.busy) return;
  try {
    const res = await fetch(new URL(`./samples/${name}`, import.meta.url));
    if (!res.ok) throw new Error(`${res.status}`);
    await upload(new File([await res.blob()], name));
  } catch (err) {
    log(`could not load the sample: ${err.message}`, 'e');
  }
}
document.querySelectorAll('[data-sample]').forEach((b) => b.addEventListener('click', (e) => {
  e.stopPropagation();          // not also the picker behind it
  $('samples').open = false;
  loadSample(b.dataset.sample);
}));

// ---------------------------------------------------------------- the page

//
// There is one theme, Fire's Toolbox's dark one, so the mat is built once here
// and again only when it grows or its typeface lands.
//
buildMat(matSize || MAT_MIN);
// The figures on the mat are drawn, not set, so they have to wait for the
// typeface; until it lands they are in whatever the system has.
document.fonts.load('600 38px Barlow').then(() => buildMat(matSize)).catch(() => { /* fallback is fine */ });

$('helpbtn').onclick = () => $('helpbox').showModal();
$('helpbox').addEventListener('click', (e) => { if (e.target === $('helpbox')) $('helpbox').close(); });

//
// One key for each thing done over and over. Bare letters, so they have to stay
// out of the way of anything that takes typing — and of the select, which uses
// letters to jump about its own list.
//
const KEYS = {
  g: () => { if (!$('generate').disabled) generate(); },
  r: () => setGizmoMode('rotate'),
  m: () => setGizmoMode('move'),
  c: () => setGizmoMode('cut'),
  p: () => setGizmoMode('pose'),
  // Pose points: step through them, or forget the selected one.
  '[': () => shaping.stepPoint(-1),
  ']': () => shaping.stepPoint(1),
  delete: () => shaping.forgetPoint(),
  f: () => document.querySelector('[data-view="fit"]').click(),
  '?': () => $('helpbox').showModal(),
  escape: () => { if (gizmoMode) setGizmoMode(gizmoMode); },
};
addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || $('helpbox').open) return;
  if (e.target.closest?.('select, input[type=number], input[type=text]')) return;
  const k = e.key.toLowerCase();
  if (!Object.hasOwn(KEYS, k) || (k !== '?' && !state.order.length)) return;
  e.preventDefault();
  KEYS[k]();
});

let savedPart = null;
try { savedPart = localStorage.getItem(PART_KEY); } catch { /* private mode */ }
selectPart(savedPart ?? 'contacts');
renderStats();
paintGenerate();
paintHint();

// ---------------------------------------------------------------- startup

(async function init() {
  try {
    if (isServerless) {
      // Nothing is reachable until the runtime is up, and that is a few
      // seconds of downloading on a cold cache. Say what it is doing rather
      // than showing an inert page: the first impression of the hosted build
      // is this wait, and an unexplained one reads as broken.
      busy(true, true);
      log('starting the pipeline in your browser — nothing is uploaded anywhere', 'w');
      const stop = onProgress(({ phase, detail }) => {
        if (phase === 'fatal') log(`could not start: ${detail}`, 'e');
        else log(`  ${phase}${detail ? ': ' + detail : ''} …`);
      });
      await warmUp();
      stop();
      log('Ready');
      busy(false);
    }

    const { presets, default: def } = await (await api('/api/presets')).json();
    const sel = $('preset');
    for (const name of Object.keys(presets)) {
      const o = document.createElement('option');
      o.value = o.textContent = name;
      sel.appendChild(o);
    }
    sel.value = def;
    state.presets = presets;
    state.presetName = def;
    // Sliders reflect the chosen preset even before a model exists, so the
    // very first upload's stage-2 call sends sensible overrides rather than
    // whatever the bare HTML attributes happened to default to.
    syncSliders(presets[def]);
    markDrift();
  } catch (err) {
    busy(false);
    log(isServerless
      ? `could not start the pipeline: ${err.message}`
      : `could not reach the server: ${err.message}`, 'e');
  }
})();
