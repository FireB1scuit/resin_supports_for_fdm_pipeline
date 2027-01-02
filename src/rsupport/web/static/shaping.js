// The two tools that change the model itself: Cut and Pose.
//
// Both start the same way. Somebody clicks a limb, the server says what it is a
// limb of, and from then on everything on screen is a preview drawn here: the
// cut as a sheet through the model, the joint as a mesh that bends in the hand.
// What goes back is only the answer, which is where to cut, or where the joint
// ended up.
//
// Neither is a build, so neither waits for the generate button, and for the same
// reason turning the model does not: both are done by eye. Both throw the
// supports away, because those were for a shape the model no longer has.
//
// Previews are drawn in the page's ink. A hue already means something on this
// canvas and neither of these is one of those things.

import * as THREE from 'three';
import { readRig, mover, poseInto } from './pose.js';
import { createPosePoints, frameOf } from './posepoints.js';

const $ = (id) => document.getElementById(id);
const REST = { lift: 0, swing: 0, twist: 0, stretch: 0 };
//: Which slider is which number of the pose.
const POSE_DIALS = { poseraise: 'lift', poseswing: 'swing', posetwist: 'twist', posestretch: 'stretch' };

/** Run `job` now, or once more after the one in flight: never two at a time,
 *  and never one for a position the slider has already left. */
function latest(job) {
  let running = null, again = false;
  return () => {
    again = true;
    running ??= (async () => {
      try { while (again) { again = false; await job(); } } finally { running = null; }
    })();
    return running;
  };
}

/** `app` is what app.js lends: its state, its requests, and the few things that
 *  change what is on the mat. See the call in app.js. */
export function createShaping(app) {
  const { state, postJSON, log, wake } = app;
  let mode = null;

  const say = (id, text, cls = '') => { $(id).textContent = text; $(id).className = `say ${cls}`; };
  const owed = (m) => {
    const body = { overrides: app.settingsFor(m) };
    if (m.pendingPreset) body.preset = m.pendingPreset;
    return body;
  };
  const setDial = (id, value, lo, hi) => {
    const s = $(id);
    s.step = 'any';
    if (lo !== undefined) { s.min = lo; s.max = hi; app.mirrorRange(id); }
    s.value = value;
    app.showValue(id);
  };
  const ink = () => app.cssColor('--ink');

  // ------------------------------------------------------------------- cut

  let cut = null;       // where the cut is: { m, group, u, v, base, normal, seen }
  const touched = new Set();   // cut dials somebody has set; the rest are worked out

  function how() {
    const asked = (id) => (touched.has(id) ? +$(id).value : null);
    return {
      shape: $('cutorganic').checked ? 'organic' : 'flat',
      wave: asked('cutwave'),
      connector: $('cutjoint').value,
      diameter: asked('cutdia'),
      depth: asked('cutdepth'),
      count: +$('cutcount').value,
      clearance: asked('cutgap'),
      keyed: $('cutkeyed').checked,
      here: $('cuthere').checked,
    };
  }

  /** Where the sliders have the cut, starting from where it was picked. */
  function cutAt() {
    const normal = cut.normal.clone()
      .applyAxisAngle(cut.u, THREE.MathUtils.degToRad(+$('cuttilt').value))
      .applyAxisAngle(cut.v, THREE.MathUtils.degToRad(+$('cutturn').value));
    return { centre: cut.base.clone().addScaledVector(cut.normal, +$('cutslide').value), normal };
  }

  function dropCut() {
    if (!cut) return;
    cut.group.parent?.remove(cut.group);
    cut.group.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
    cut = null;
    wake();
  }

  /** Draw what the server found: the sheet the cut follows and the outline it
   *  leaves. Both are where it was asked about; `follow` slides them on from
   *  there while the next answer is on its way. */
  function drawCut(r) {
    for (const o of [...cut.group.children]) { cut.group.remove(o); o.geometry.dispose(); o.material.dispose(); }
    const n = Math.round(Math.sqrt(r.sheet.length / 3)), index = [];
    for (let i = 0; i < n - 1; i++) {
      for (let j = 0; j < n - 1; j++) {
        const a = i * n + j;
        index.push(a, a + 1, a + n, a + 1, a + n + 1, a + n);
      }
    }
    const sheet = new THREE.BufferGeometry();
    sheet.setAttribute('position', new THREE.Float32BufferAttribute(r.sheet, 3));
    sheet.setIndex(index);
    cut.group.add(new THREE.Mesh(sheet, new THREE.MeshBasicMaterial({
      color: ink(), transparent: true, opacity: .22, side: THREE.DoubleSide, depthWrite: false,
    })));
    for (const flat of r.loops) {
      const pts = [];
      for (let i = 0; i < flat.length; i += 3) pts.push(new THREE.Vector3(flat[i], flat[i + 1], flat[i + 2]));
      if (pts.length < 3) continue;
      const line = new THREE.CatmullRomCurve3(pts, true, 'catmullrom', 0);
      const steps = Math.min(Math.max(pts.length, 24), 160);
      const ring = new THREE.Mesh(new THREE.TubeGeometry(line, steps, Math.max(r.reach * .022, .06), 6, true),
        new THREE.MeshBasicMaterial({ color: ink(), depthTest: false, transparent: true, opacity: .9 }));
      ring.renderOrder = 998;
      cut.group.add(ring);
    }
    cut.group.children.forEach((o) => { o.matrixAutoUpdate = false; });
    follow();
  }

  function follow() {
    if (!cut?.seen) return;
    const to = cutAt();
    const q = new THREE.Quaternion().setFromUnitVectors(cut.seen.normal, to.normal);
    const back = cut.seen.centre.clone().applyQuaternion(q);
    const matrix = new THREE.Matrix4().makeRotationFromQuaternion(q).setPosition(to.centre.sub(back));
    cut.group.children.forEach((o) => { o.matrix.copy(matrix); o.matrixWorldNeedsUpdate = true; });
    wake();
  }

  /** Fill in every dial nobody has touched with what the server would use. */
  function suggest(r) {
    const size = r.sizes[$('cutjoint').value === 'magnet' ? 'magnet' : 'pin'];
    if (!touched.has('cutwave')) setDial('cutwave', r.wave);
    if (!touched.has('cutdia')) setDial('cutdia', size.diameter);
    if (!touched.has('cutdepth')) setDial('cutdepth', size.depth);
    if (!touched.has('cutgap')) setDial('cutgap', size.clearance);
  }

  const lookAgain = latest(async () => {
    if (!cut) return;
    const at = cutAt(), asked = cut;
    try {
      const r = await postJSON(`/api/section/${cut.m.sid}`,
        { ...owed(cut.m), centre: at.centre.toArray(), normal: at.normal.toArray(), how: how() });
      if (cut !== asked) return;
      cut.seen = at;
      drawCut(r);
      suggest(r);
      sayCut();
    } catch (err) {
      if (cut !== asked) return;
      say('cutsay', err.message, 'w');
      $('cutgo').disabled = true;
    }
  });

  function sayCut() {
    say('cutsay', cut ? 'Slide or tilt the cut, then cut. Click the model to start somewhere else.'
      : 'Click the limb to cut. The cut starts square across it.');
    $('cutwhere').hidden = !cut;
    $('cutsizes').hidden = !cut || $('cutjoint').value === 'none';
    $('cutwaverow').hidden = !cut || !$('cutorganic').checked;
    $('cutgo').disabled = !cut;
    $('cutfit').disabled = $('cutjoint').value === 'none';
  }

  async function pickCut(m, point) {
    app.busy(true);
    try {
      const r = await postJSON(`/api/section/${m.sid}`, { ...owed(m), point, how: how() });
      dropCut();
      const normal = new THREE.Vector3(...r.normal);
      const up = Math.abs(normal.z) > .9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 0, 1);
      const u = new THREE.Vector3().crossVectors(up, normal).normalize();
      cut = {
        m, group: new THREE.Group(), normal, u, v: new THREE.Vector3().crossVectors(normal, u),
        base: new THREE.Vector3(...r.centre),
      };
      cut.group.position.copy(m.modelMesh.position);
      m.group.add(cut.group);
      const travel = Math.max(r.reach * 3, 5);
      setDial('cutslide', 0, -travel.toFixed(1), travel.toFixed(1));
      setDial('cuttilt', 0);
      setDial('cutturn', 0);
      $('cutwave').max = Math.max(r.reach * .4, 1).toFixed(1);
      app.mirrorRange('cutwave');
      cut.seen = cutAt();
      drawCut(r);
      suggest(r);
      sayCut();
    } catch (err) {
      say('cutsay', err.message, 'w');
    } finally {
      app.busy(false);
    }
  }

  async function doCut() {
    if (!cut || state.busy) return;
    const { m } = cut, at = cutAt();
    app.busy(true);
    try {
      log('cutting …');
      const r = await postJSON(`/api/workspace/${state.workspaceId}/cut/${m.sid}`,
        { ...owed(m), centre: at.centre.toArray(), normal: at.normal.toArray(), how: how() });
      dropCut();
      await app.breakUp(m, r);
      r.warnings.forEach((w) => log(w, 'w'));
      log(`cut into ${r.pieces.length === 2 ? 'two parts' : 'two parts and a dowel plate'} (${r.elapsed.toFixed(2)}s)`, 'g');
      sayCut();
      if (r.warnings.length) say('cutsay', r.warnings[0], 'w');
    } catch (err) {
      log(`error: ${err.message}`, 'e');
      say('cutsay', err.message, 'w');
    } finally {
      app.busy(false);
    }
  }

  async function addFitTest() {
    const m = app.active();
    if (!m || state.busy) return;
    app.busy(true);
    try {
      log('making a fit test …');
      const r = await postJSON(`/api/workspace/${state.workspaceId}/fittest`,
        { ...owed(m), sid: m.sid, how: how() });
      await app.setBeside(r.pieces[0], m);
      const text = `Print the test, then try ${$('cutjoint').value === 'magnet' ? 'your magnet' : 'the pin'} in each hole. `
        + `One dot to six are gaps of ${r.gaps.map((g) => g.toFixed(2)).join(', ')} mm. Set Gap to the one that fits.`;
      say('cutsay', text);
      log(text, 'g');
    } catch (err) {
      log(`error: ${err.message}`, 'e');
    } finally {
      app.busy(false);
    }
  }

  for (const id of ['cutslide', 'cuttilt', 'cutturn']) $(id).addEventListener('input', () => { follow(); lookAgain(); });
  for (const id of ['cutwave', 'cutdia', 'cutdepth', 'cutgap']) {
    $(id).addEventListener('input', () => touched.add(id));
    $(id).addEventListener('change', () => { touched.add(id); if (id === 'cutwave') lookAgain(); });
  }
  for (const id of ['cutflat', 'cutorganic', 'cuthere', 'cutjoint']) {
    $(id).addEventListener('change', () => {
      // A magnet is not the size a pin would be, so those two are open again.
      if (id === 'cutjoint') { touched.delete('cutdia'); touched.delete('cutdepth'); }
      sayCut();
      lookAgain();
    });
  }
  $('cutgo').onclick = doCut;
  $('cutfit').onclick = addFitTest;

  // ------------------------------------------------------------------ pose

  let joint = null;    // the joint in hand: { m, rig, info, mesh, shift, sent, soft, flip }
  let grab = null;     // a limb being dragged
  const pose = { ...REST };
  const still = (p) => !p.lift && !p.swing && !p.twist && !p.stretch;

  function showPose() {
    for (const [id, k] of Object.entries(POSE_DIALS)) setDial(id, pose[k]);
  }

  function sayPose(text, cls) {
    say('posesay', text ?? (joint ? 'Drag the light part, or use the sliders. Slide the point with its arrows, or pick another joint here or in the list.'
      : 'Click a joint: a neck, a shoulder, a knee. Every joint picked is kept in the list on the left.'), cls);
    $('posebody').hidden = !joint;
  }

  /** Put the preview where `pose` says. */
  function bend() {
    if (!joint) return;
    if (!still(pose) && !joint.cleared) {
      // The supports were for the old pose, and go the moment it is left.
      joint.cleared = true;
      app.clearBuild(joint.m);
      app.markStale('points');
    }
    const at = joint.mesh.geometry.attributes.position;
    poseInto(at.array, joint.rig, joint.info, pose);
    at.needsUpdate = true;
    points.place();
  }

  /** Tell the server where the joint is. Quiet: nothing waits on it until
   *  somebody lets go of the joint altogether, which is `settle`. */
  const send = latest(async () => {
    const j = joint;
    if (!j) return;
    j.last = { ...pose };
    const r = await postJSON(`/api/pose/${j.m.sid}`, pose);
    j.sent = true;
    j.shift = r.shift;
    j.m.poses = r.undo;
    j.m.summary = r.summary;
    // It is stood back on the plate, so a lowered arm can lift the rest of it.
    j.mesh.position.set(0, 0, r.shift[2]);
    if (joint === j) sayPose(r.warnings[0], r.warnings.length ? 'w' : '');
    app.paintUndo();
    points.place();
  });
  function commit() {
    joint.saving = send().catch((err) => { log(`error: ${err.message}`, 'e'); sayPose(err.message, 'w'); });
  }

  function showJoint(m, info, rig) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(rig.rest.slice(), 3));
    geometry.setIndex(new THREE.BufferAttribute(rig.faces, 1));
    // The part that will move is lighter, so which side is which is something
    // you see before you move it.
    const from = app.cssColor('--c-model'), to = new THREE.Color(0xffffff), c = new THREE.Color();
    const colors = new Float32Array(rig.rest.length);
    rig.weight.forEach((w, i) => c.copy(from).lerp(to, w * .8).toArray(colors, i * 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
      vertexColors: true, flatShading: true, roughness: .72, metalness: .04,
    }));
    mesh.castShadow = true;
    mesh.frustumCulled = false;    // its bounds are the pose it started in
    mesh.position.copy(m.modelMesh.position);
    m.group.add(mesh);
    m.posing = mesh;
    app.applyVisibility();
    return mesh;
  }

  function dropJoint() {
    if (!joint) return;
    joint.m.group.remove(joint.mesh);
    joint.mesh.geometry.dispose();
    joint.mesh.material.dispose();
    joint.m.posing = null;
    joint = grab = null;
    app.applyVisibility();
    points.paint();
  }

  /** Fetch a rig and take hold of it, for a new joint or the same one again. */
  async function rigUp(m, ask, mark = joint?.mark) {
    const info = await postJSON(`/api/rig/${m.sid}`, { ...owed(m), ...ask });
    const rig = readRig(await (await app.api(`/api/rig/${m.sid}`)).arrayBuffer());
    const was = joint;
    dropJoint();
    joint = {
      m, info, rig, mesh: showJoint(m, info, rig), flip: !!ask.flip,
      shift: was?.shift ?? [0, 0, 0], sent: was?.sent ?? false, cleared: was?.cleared ?? false,
      last: was?.last, saving: null, lift: app.settingsFor(m).lift_height, mark,
    };
    if (was?.sent) joint.mesh.position.set(0, 0, joint.shift[2]);
    const names = info.upright ? ['Forward', 'Sideways'] : ['Raise', 'Swing'];
    $('poseraise').labels[0].textContent = names[0];
    $('poseswing').labels[0].textContent = names[1];
    setDial('posestretch', pose.stretch, info.shortest.toFixed(1), (info.reach * 5).toFixed(1));
    setDial('posesoft', info.soft, (info.reach * .6).toFixed(1), (info.reach * 6).toFixed(1));
    showPose();
    sayPose();
    points.paint();
    bend();
  }

  /** Rig the joint at `point`, a click on the model, or at the kept point `id`.
   *  A click close to a kept point is that point picked again. */
  async function pickJoint(m, point, id = null) {
    const was = joint;
    await settle();
    if (id != null) {
      // Kept points have been carried along by `settle`, whatever it did.
      const kept = points.find(m, id);
      if (!kept) return;
      point = kept.at;
    } else {
      // It was clicked on the preview, and the model has been stood back on the
      // plate since.
      if (was?.sent && was.m === m) point = point.map((x, i) => x + was.shift[i]);
      const kept = points.near(m, point);
      if (kept) ({ id, at: point } = kept);
    }
    app.busy(true);
    try {
      Object.assign(pose, REST);
      await rigUp(m, { point }, null);
      joint.mark = points.keep(m, point, id).id;
      points.paint();
    } catch (err) {
      sayPose(err.message, 'w');
    } finally {
      app.busy(false);
    }
  }

  /** The same joint, bent over a longer or shorter stretch, or its other side. */
  async function rigAgain(ask) {
    if (!joint || state.busy) return;
    app.busy(true);
    try {
      await joint.saving;
      if (ask.flip !== joint.flip && !still(pose)) {
        // The other side of a joint that has moved: the bend stays, as the
        // model, one undo of its own. What moves next is what stood still, from
        // where it now is, so the dials start again at zero.
        const { m, mark } = joint;
        await settle();
        Object.assign(pose, REST);
        await rigUp(m, ask, mark);
        return;
      }
      await rigUp(joint.m, ask);
      if (!still(pose)) await send();
    } catch (err) {
      sayPose(err.message, 'w');
    } finally {
      app.busy(false);
    }
  }

  /** Let go of the joint: make sure the server has it, and swap the preview for
   *  the model it came back as. Anything that needs the real model calls this
   *  first. */
  async function settle() {
    dropCut();
    if (!joint) { if (mode) paint(); return; }
    const held = !state.busy;
    if (held) app.busy(true);
    try {
      const j = joint, m = j.m;
      await j.saving;
      // Let go of in the middle of a drag. A joint that was only looked at has
      // nothing to say, and saying it would cost the model its supports.
      if (Object.keys(pose).some((k) => pose[k] !== (j.last ?? REST)[k])) await send();
      if (j.sent) {
        // The kept points go where the model went, before the mesh they were
        // on is swapped for the new one.
        points.posed(m, j, j.last ?? REST);
        await app.loadSTL(m, `/api/mesh/${m.sid}/model`, 'model');
        m.lift = j.lift;
        // It was centred on the plate again, which is the server's business
        // and not something to see: the feet stay where they were.
        m.group.position.x -= j.shift[0];
        m.group.position.y -= j.shift[1];
      }
    } catch (err) {
      log(`error: ${err.message}`, 'e');
    } finally {
      dropJoint();
      if (held) app.busy(false);
      paint();
      app.renderModelChips();
    }
  }

  for (const [id, k] of Object.entries(POSE_DIALS)) {
    $(id).addEventListener('input', () => { pose[k] = +$(id).value; bend(); });
    $(id).addEventListener('change', () => { pose[k] = +$(id).value; bend(); commit(); });
  }
  $('posesoft').addEventListener('change', () => { if (joint) rigAgain({ soft: +$('posesoft').value, flip: joint.flip }); });
  $('poseflip').onclick = () => { if (joint) rigAgain({ flip: !joint.flip }); };
  $('posereset').onclick = straighten;
  $('posedone').onclick = () => settle();

  function straighten() {
    if (!joint) return;
    Object.assign(pose, REST);
    showPose();
    bend();
    commit();
  }

  // --- dragging the limb itself

  const RIG = new THREE.Vector3(), HIT = new THREE.Vector3(), LOOK = new THREE.Vector3();
  const PLANE = new THREE.Plane();

  function startGrab(raycaster) {
    const hit = raycaster.intersectObject(joint.mesh, false)[0];
    if (!hit) return false;
    const { rest, weight } = joint.rig;
    const near = [hit.face.a, hit.face.b, hit.face.c]
      .reduce((a, b) => (weight[a] >= weight[b] ? a : b));
    if (weight[near] < .3) return false;
    grab = { at: [rest[near * 3], rest[near * 3 + 1], rest[near * 3 + 2]], w: weight[near], moved: false,
             lift: pose.lift, swing: pose.swing };
    return true;
  }

  /** Swing the limb until the spot that was grabbed is under the pointer. The
   *  spot is pushed towards it across the screen a few times over, each push
   *  read as a turn about the joint. */
  function dragTo(raycaster, camera) {
    const { centre, axes, reach } = joint.info, base = joint.mesh.getWorldPosition(new THREE.Vector3());
    camera.getWorldDirection(LOOK);
    for (let i = 0; i < 4; i++) {
      const p = mover(joint.info, { ...pose, lift: grab.lift, swing: grab.swing })(...grab.at, grab.w);
      RIG.set(p[0], p[1], p[2]);
      PLANE.setFromNormalAndCoplanarPoint(LOOK, HIT.copy(RIG).add(base));
      if (!raycaster.ray.intersectPlane(PLANE, HIT)) return;
      const push = HIT.sub(base).sub(RIG);
      const arm = RIG.sub(new THREE.Vector3(...centre));
      const by = arm.clone().cross(push).divideScalar(Math.max(arm.lengthSq(), reach * reach) * grab.w);
      const turned = (k) => THREE.MathUtils.radToDeg(by.x * axes[k][0] + by.y * axes[k][1] + by.z * axes[k][2]);
      grab.lift += turned(0);
      grab.swing += turned(1);
      const most = Math.hypot(grab.lift, grab.swing) / +$('poseraise').max;
      if (most > 1) { grab.lift /= most; grab.swing /= most; }
    }
    pose.lift = Math.round(grab.lift);
    pose.swing = Math.round(grab.swing);
    showPose();
    bend();
  }

  // ----------------------------------------------------------------- both

  function paint() {
    $('cutPanel').hidden = mode !== 'cut';
    $('posePanel').hidden = mode !== 'pose';
    if (mode === 'cut') sayCut();
    if (mode === 'pose') sayPose();
    points.paint();
  }

  // ------------------------------------------------------------ pose points

  const points = createPosePoints(app, {
    on: () => mode === 'pose',
    held: () => joint,
    pose: () => pose,
    moved: () => !!joint && !still(pose),
    go: (m, id) => pickJoint(m, null, id),
  });

  return {
    /** Take up a tool, or put both away with null. */
    use(next) {
      if (next === mode) return;
      settle();
      mode = next;
      paint();
    },
    settle,
    /** Is there something on screen the server has not been told, or a preview
     *  standing in for the model? */
    get open() { return !!(joint || cut); },
    get moved() { return !!joint && !still(pose); },
    straighten,

    /** A press on the canvas. True when it has hold of a limb, or of one of
     *  the arrows on a pose point. */
    down(raycaster) {
      if (mode !== 'pose') return false;
      return points.grab(raycaster) || (!!joint && startGrab(raycaster));
    },
    drag(raycaster, camera) {
      if (points.pull(raycaster)) return true;
      if (!grab) return false;
      grab.moved = true;
      dragTo(raycaster, camera);
      return true;
    },
    /** The press is over. True when it was a drag, so it is not also a click. */
    up() {
      if (points.release()) return true;
      const moved = grab?.moved;
      grab = null;
      if (moved) commit();
      return !!moved;
    },

    /** A click on a pose point's dot picks that point. True if it was one. */
    pickPoint: (raycaster) => points.click(raycaster),
    /** The cursor for what the pointer is over, or null. */
    hover: (raycaster) => points.point(raycaster),
    /** The pose points follow the selected model and the tool. */
    paintPoints: () => points.paint(),
    placePoints: () => points.place(),
    stepPoint: (by) => { if (mode === 'pose' && !state.busy) points.step(by); },
    forgetPoint: () => { if (mode === 'pose') points.forgetSelected(); },
    /** Call with `frameOf` the old mesh after it is replaced by itself moved. */
    frameOf: (m) => frameOf(m.modelMesh?.geometry),
    reframe: (m, was) => points.reframe(m, was),
    undone: (m, r) => points.undone(m, r),

    /** A click on `m`, at a spot in its own coordinates. */
    pick(m, point) {
      if (mode === 'cut') return pickCut(m, point.toArray());
      if (mode === 'pose') return pickJoint(m, point.toArray());
    },
    hint: () => (mode === 'cut' ? (cut ? 'Drag to look round the cut' : 'Click the limb to cut')
      : mode === 'pose' ? (joint ? 'Drag the light part to move it, or an arrow to slide the point' : 'Click a joint to pose it') : null),
  };
}
