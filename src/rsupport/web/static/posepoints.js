// Pose points: the joints somebody has picked, kept so they can be gone back to.
//
// A pose point is only a place on the model, the one a click in Pose sends to
// `POST /api/rig`. Before this, that place was forgotten the moment another
// joint was picked, so coming back to a shoulder meant finding the same spot on
// it again by eye. Now every joint picked is kept, per model, in the list down
// the left while Pose is on, drawn as a dot on the model, and the selected one
// carries three arrows that slide it along X, Y and Z.
//
// The hard part is that the model does not stay still under its points. Three
// things move it, and each is followed differently:
//   - a pose bends part of it, so a point goes where the limb under it went —
//     the same sums as the preview (`mover`), weighted like the nearest vertex
//     of the rig — and then with the whole model, which the server stands back
//     on the plate;
//   - turning it, or floating it at another height, moves the same triangles
//     rigidly, so one triangle before and after says where everything went;
//   - undoing a pose puts back a mesh this file has already seen, so the points
//     kept from then are put back too, by the same one-triangle trick.
// None of this goes to the server: a point only matters when it is rigged.
//
// Drawn in the page's ink, like the rest of the Cut and Pose previews: every hue
// on this canvas already means something, and none of them means this.

import * as THREE from 'three';
import { mover } from './pose.js';

const $ = (id) => document.getElementById(id);
const AXES = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)];

/** A triangle of a non-indexed geometry, picked so it is not a sliver, and
 *  what that triangle says about where the mesh is. */
export function frameOf(geometry) {
  const a = geometry?.attributes.position?.array;
  if (!a || a.length < 9) return null;
  const count = a.length / 9;
  let best = -1, most = 0;
  const p = new THREE.Vector3(), q = new THREE.Vector3(), r = new THREE.Vector3();
  for (let i = 0; i < Math.min(count, 256); i++) {
    p.fromArray(a, i * 9); q.fromArray(a, i * 9 + 3).sub(p); r.fromArray(a, i * 9 + 6).sub(p);
    const area = q.cross(r).lengthSq();
    if (area > most) { most = area; best = i; }
  }
  if (best < 0) return null;
  return { count, face: best, basis: basisOf(a, best) };
}

function basisOf(a, face) {
  const o = new THREE.Vector3().fromArray(a, face * 9);
  const x = new THREE.Vector3().fromArray(a, face * 9 + 3).sub(o).normalize();
  const z = new THREE.Vector3().fromArray(a, face * 9 + 6).sub(o).cross(x).normalize();
  const y = new THREE.Vector3().crossVectors(z, x);
  return new THREE.Matrix4().makeBasis(x, y, z).setPosition(o);
}

/** The rigid move that takes the mesh `was` described to `geometry`, or null if
 *  it is not the same mesh any more. */
function rigidBetween(was, geometry) {
  const a = geometry?.attributes.position?.array;
  if (!was || !a || a.length / 9 !== was.count) return null;
  return basisOf(a, was.face).multiply(was.basis.clone().invert());
}

/** `app`: what app.js lends. `tool`: the Pose tool's own state, from shaping.js —
 *  `held()` is the joint in hand or null, `pose()` where it is, `moved()`
 *  whether it has left rest, `go(m, id)` rigs a kept point, `on()` whether Pose
 *  is the tool. */
export function createPosePoints(app, tool) {
  const { state, active, cssColor, wake } = app;
  let serial = 0;

  // ---------------------------------------------------------- bookkeeping

  const listOf = (m) => (m.posePoints ??= []);
  const find = (m, id) => listOf(m).find((p) => p.id === id) ?? null;
  const sizeOf = (m) => Math.max(...(m.summary?.size ?? [10, 10, 10]), 1);

  /** A kept point close enough to `at` to be the same joint picked again. */
  function near(m, at) {
    const reach = sizeOf(m) * 0.035;
    let best = null, d = reach * reach;
    for (const p of listOf(m)) {
      const dd = (p.at[0] - at[0]) ** 2 + (p.at[1] - at[1]) ** 2 + (p.at[2] - at[2]) ** 2;
      if (dd <= d) { d = dd; best = p; }
    }
    return best;
  }

  /** Keep `at` — as `id` if that is a kept point, else as a new one — and
   *  select it. */
  function keep(m, at, id) {
    let p = id != null ? find(m, id) : null;
    if (!p) {
      m.poseCount = (m.poseCount ?? 0) + 1;
      p = { id: ++serial, name: `Joint ${m.poseCount}`, at: [...at] };
      listOf(m).push(p);
    } else p.at = [...at];
    m.poseSel = p.id;
    paint();
    return p;
  }

  function forget(m, id) {
    const list = listOf(m), i = list.findIndex((p) => p.id === id);
    if (i < 0) return;
    list.splice(i, 1);
    if (m.poseSel === id) m.poseSel = list[Math.min(i, list.length - 1)]?.id ?? null;
    paint();
  }

  // ------------------------------------------------ following the model

  const weights = new WeakMap();   // rig -> Map(point id -> weight)

  /** How much the joint in hand moves `p`: the weight of the rig's vertex
   *  nearest to it. Worked out once per point per rig. */
  function weightOf(j, p) {
    let seen = weights.get(j.rig);
    if (!seen) weights.set(j.rig, seen = new Map());
    if (seen.has(p.id)) return seen.get(p.id);
    const { rest, weight } = j.rig, [x, y, z] = p.at;
    let best = 0, d = Infinity;
    for (let i = 0, k = 0; i < weight.length; i++, k += 3) {
      const dd = (rest[k] - x) ** 2 + (rest[k + 1] - y) ** 2 + (rest[k + 2] - z) ** 2;
      if (dd < d) { d = dd; best = i; }
    }
    seen.set(p.id, weight[best]);
    return weight[best];
  }

  const still = (q) => !q || (!q.lift && !q.swing && !q.twist && !q.stretch);

  /** Where `p` is in the joint's preview while the joint is at `pose`. */
  function bent(j, pose, p) {
    if (still(pose)) return p.at;
    const w = weightOf(j, p);
    return w ? [...mover(j.info, pose)(p.at[0], p.at[1], p.at[2], w)] : p.at;
  }

  /** The joint `j` has been let go of at `pose` and the server has the model
   *  as it now stands, `j.shift` from where the rig had it. Call before the new
   *  mesh replaces the old one: the old one is what an undo will put back. */
  function posed(m, j, pose) {
    const list = listOf(m);
    if (!still(pose) && m.modelMesh) {
      (m.poseSnaps ??= []).push({
        depth: m.poses, frame: frameOf(m.modelMesh.geometry),
        at: new Map(list.map((p) => [p.id, [...p.at]])),
      });
    }
    for (const p of list) {
      const at = bent(j, pose, p);
      p.at = [at[0] + j.shift[0], at[1] + j.shift[1], at[2] + j.shift[2]];
    }
  }

  /** A pose was taken back; `r` is `POST /api/unpose`'s answer and the model
   *  mesh is already the one it put back. */
  function undone(m, r) {
    const snaps = m.poseSnaps ?? [];
    let snap = null;
    while (snaps.length && snaps.at(-1).depth > r.undo) snap = snaps.pop();
    const move = snap && rigidBetween(snap.frame, m.modelMesh?.geometry);
    const v = new THREE.Vector3();
    for (const p of listOf(m)) {
      const was = move && snap.at.get(p.id);
      p.at = was ? v.fromArray(was).applyMatrix4(move).toArray()
        : [p.at[0] + r.shift[0], p.at[1] + r.shift[1], p.at[2] + r.shift[2]];
    }
    paint();
  }

  /** The model mesh was replaced by the same mesh somewhere else: turned, or
   *  floated at another height. `was` is `frameOf` the old one. */
  function reframe(m, was) {
    const move = rigidBetween(was, m.modelMesh?.geometry);
    if (move) {
      const v = new THREE.Vector3();
      for (const p of listOf(m)) p.at = v.fromArray(p.at).applyMatrix4(move).toArray();
    }
    paint();
  }

  // ------------------------------------------------------------ drawing

  const marks = new THREE.Group();
  marks.renderOrder = 997;
  let dots = [];          // one mesh per kept point, .userData.id
  let handles = null;     // { group, picks: [mesh x3], shown: [mesh x3] }
  let drag = null;        // an arrow being pulled
  let hover = null;

  const inkMat = (opacity) => new THREE.MeshBasicMaterial({
    color: cssColor('--ink'), transparent: true, opacity, depthTest: false, depthWrite: false,
  });

  function clear() {
    marks.traverse((o) => { if (o !== marks) { o.geometry?.dispose(); o.material?.dispose(); } });
    marks.clear();
    dots = [];
    handles = null;
    hover = null;
  }

  /** The dots and the arrows, for the selected model, while Pose is the tool. */
  function build(m) {
    clear();
    marks.parent?.remove(marks);
    if (!tool.on() || !m?.modelMesh) return;
    m.group.add(marks);
    const size = sizeOf(m);
    const r = THREE.MathUtils.clamp(size * 0.012, 0.35, 3);
    for (const p of listOf(m)) {
      const on = p.id === m.poseSel;
      const dot = new THREE.Mesh(new THREE.SphereGeometry(on ? r * 1.35 : r, 16, 12), inkMat(on ? 0.95 : 0.55));
      dot.renderOrder = 997;
      dot.userData.id = p.id;
      marks.add(dot);
      dots.push(dot);
    }
    if (find(m, m.poseSel)) {
      const len = THREE.MathUtils.clamp(size * 0.14, 4, 40);
      const group = new THREE.Group(), picks = [], shown = [];
      AXES.forEach((axis, i) => {
        const arrow = new THREE.Group();
        const shaft = new THREE.Mesh(new THREE.CylinderGeometry(len * 0.018, len * 0.018, len * 0.78, 8), inkMat(0.75));
        shaft.position.y = len * 0.39 + r;
        const head = new THREE.Mesh(new THREE.ConeGeometry(len * 0.07, len * 0.22, 14), inkMat(0.75));
        head.position.y = len * 0.89 + r;
        // What the pointer hits is fatter than what is drawn, as with the rings.
        const pick = new THREE.Mesh(new THREE.CylinderGeometry(len * 0.09, len * 0.09, len, 6),
          new THREE.MeshBasicMaterial({ colorWrite: false, transparent: true, opacity: 0, depthTest: false, depthWrite: false }));
        pick.position.y = len * 0.5 + r;
        pick.userData.axis = i;
        for (const o of [shaft, head, pick]) { o.renderOrder = 998; arrow.add(o); }
        // A cylinder stands along Y; turn it onto its axis.
        arrow.quaternion.setFromUnitVectors(AXES[1], axis);
        group.add(arrow);
        picks.push(pick);
        shown.push([shaft, head]);
      });
      marks.add(group);
      handles = { group, picks, shown };
    }
    place();
  }

  /** Put the dots where their points are now: on the preview while a joint is
   *  in hand, bent with it, else on the model. Cheap, so it runs on every bend. */
  function place() {
    const m = active();
    if (!marks.parent || !m || marks.parent !== m.group) return;
    const j = tool.held(), inHand = j && j.m === m;
    marks.position.copy((inHand ? j.mesh : m.modelMesh)?.position ?? new THREE.Vector3());
    const pose = inHand ? tool.pose() : null;
    for (const dot of dots) {
      const p = find(m, dot.userData.id);
      if (p) dot.position.fromArray(inHand ? bent(j, pose, p) : p.at);
    }
    const sel = find(m, m.poseSel);
    if (handles) {
      // A point is slid before its joint is bent, not after: the arrows would
      // be moving a spot on a limb the server has not been told is there.
      handles.group.visible = !!sel && !(inHand && tool.moved());
      if (sel) handles.group.position.fromArray(drag ? drag.now : sel.at);
    }
    app.sceneChanged();
  }

  // ------------------------------------------------------------ the list

  function row(m, p) {
    const el = document.createElement('div');
    el.className = `mrow${p.id === m.poseSel ? ' on' : ''}`;
    el.setAttribute('role', 'option');
    el.setAttribute('aria-selected', String(p.id === m.poseSel));
    const pick = document.createElement('button');
    pick.type = 'button';
    pick.className = 'pick';
    pick.title = 'Go to this joint. Double-click to rename it';
    const name = document.createElement('b');
    name.textContent = p.name;
    const where = document.createElement('small');
    where.textContent = p.at.map((v) => v.toFixed(1)).join(', ');
    pick.append(name, where);
    pick.addEventListener('click', () => select(p.id));
    pick.addEventListener('dblclick', () => rename(m, p, name));
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'plain rm';
    rm.title = 'Forget this point';
    rm.setAttribute('aria-label', `Forget ${p.name}`);
    rm.innerHTML = '<svg viewBox="0 0 16 16"><path d="m4 4 8 8M12 4l-8 8"/></svg>';
    rm.addEventListener('click', () => forget(m, p.id));
    el.append(pick, rm);
    return el;
  }

  function rename(m, p, label) {
    const box = document.createElement('input');
    box.type = 'text';
    box.value = p.name;
    box.className = 'ppname';
    box.setAttribute('aria-label', 'Name of this point');
    label.replaceWith(box);
    box.focus();
    box.select();
    let done = false;
    const finish = (keepIt) => {
      if (done) return;
      done = true;
      if (keepIt && box.value.trim()) p.name = box.value.trim();
      paint();
    };
    box.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') finish(true);
      if (e.key === 'Escape') finish(false);
    });
    box.addEventListener('blur', () => finish(true));
    box.addEventListener('click', (e) => e.stopPropagation());
  }

  /** The list and the marks, for whichever model is selected now. */
  function paint() {
    const m = active(), on = tool.on() && !!m;
    $('posePoints').hidden = !on;
    if (on) {
      const list = listOf(m), box = $('pplist');
      box.replaceChildren(...list.map((p) => row(m, p)));
      $('ppempty').hidden = list.length > 0;
      $('ppprev').disabled = $('ppnext').disabled = list.length < 2 || state.busy;
      $('ppaim').disabled = !find(m, m.poseSel);
      box.querySelector('.mrow.on')?.scrollIntoView({ block: 'nearest' });
    }
    build(on ? m : null);
    wake();
  }

  async function select(id) {
    const m = active();
    if (!m || state.busy || !find(m, id)) return;
    m.poseSel = id;
    paint();
    await tool.go(m, id);
  }

  function step(by) {
    const m = active(), list = m ? listOf(m) : [];
    if (!list.length) return;
    const i = list.findIndex((p) => p.id === m.poseSel);
    select(list[((i < 0 ? (by > 0 ? -1 : 0) : i) + by + list.length) % list.length].id);
  }

  function aim() {
    const m = active(), p = m && find(m, m.poseSel);
    if (!p) return;
    const j = tool.held(), inHand = j && j.m === m;
    const at = new THREE.Vector3().fromArray(inHand ? bent(j, tool.pose(), p) : p.at);
    marks.parent ? at.add(marks.position).applyMatrix4(m.group.matrixWorld) : at.add(m.group.position);
    app.aimAt(at);
  }

  $('ppprev').onclick = () => step(-1);
  $('ppnext').onclick = () => step(1);
  $('ppaim').onclick = aim;

  // ---------------------------------------------------------- the arrows

  /** How far along `axis` through `origin` the pointer's ray passes closest. */
  function along(ray, origin, axis) {
    const w = origin.clone().sub(ray.origin);
    const b = axis.dot(ray.direction), d = axis.dot(w), e = ray.direction.dot(w);
    const den = 1 - b * b;
    return den < 1e-4 ? null : (b * e - d) / den;
  }

  function worldOf(at) {
    return new THREE.Vector3().fromArray(at).add(marks.position).applyMatrix4(marks.parent.matrixWorld);
  }

  function grab(raycaster) {
    const m = active();
    if (!handles?.group.visible || !m) return false;
    const hit = raycaster.intersectObjects(handles.picks, false)[0];
    if (!hit) return false;
    const p = find(m, m.poseSel), axis = AXES[hit.object.userData.axis];
    const t0 = along(raycaster.ray, worldOf(p.at), axis);
    if (t0 === null) return false;
    drag = { m, p, axis, t0, from: [...p.at], now: [...p.at], moved: false };
    return true;
  }

  function pull(raycaster) {
    if (!drag) return false;
    const t = along(raycaster.ray, worldOf(drag.from), drag.axis);
    if (t === null) return true;
    const by = t - drag.t0;
    drag.now = drag.from.map((v, i) => v + drag.axis.getComponent(i) * by);
    drag.moved = true;
    handles.group.position.fromArray(drag.now);
    const dot = dots.find((d) => d.userData.id === drag.p.id);
    if (dot) dot.position.fromArray(drag.now);
    app.sceneChanged();
    return true;
  }

  /** True when the press was on an arrow, so it is not a click on the model. */
  function release() {
    if (!drag) return false;
    const { m, p, now, moved } = drag;
    drag = null;
    if (moved) {
      p.at = now;
      paint();
      // The joint is rigged again round where the point now is.
      tool.go(m, p.id);
    }
    return true;
  }

  /** What the pointer is over: an arrow, a dot, or nothing. */
  function point(raycaster) {
    if (!tool.on()) return null;
    if (handles?.group.visible) {
      const hit = raycaster.intersectObjects(handles.picks, false)[0];
      setHover(hit ? hit.object.userData.axis : null);
      if (hit) return 'grab';
    } else setHover(null);
    return raycaster.intersectObjects(dots, false).length ? 'pointer' : null;
  }

  function setHover(axis) {
    if (axis === hover || !handles) return;
    if (hover !== null) handles.shown[hover].forEach((o) => { o.material.opacity = 0.75; });
    hover = axis;
    if (hover !== null) handles.shown[hover].forEach((o) => { o.material.opacity = 1; });
    wake();
  }

  /** A click on a dot picks that point. True if there was one. */
  function click(raycaster) {
    if (!tool.on() || !dots.length) return false;
    const hit = raycaster.intersectObjects(dots, false)[0];
    if (!hit) return false;
    select(hit.object.userData.id);
    return true;
  }

  return {
    near, keep, find, posed, undone, reframe, paint, place, step, grab, pull, release, point, click,
    forgetSelected() { const m = active(); if (m?.poseSel != null) forget(m, m.poseSel); },
    get dragging() { return !!drag; },
  };
}
