// Moving a joint, the same way the server does.
//
// Posing is judged by eye, so the limb has to follow the hand. The server rigs
// the joint once and sends the mesh with a weight on every vertex; from there on
// this file moves it, and only where the joint ends up goes back. The sums are
// `rsupport.posing.deform`'s, step for step, and tests/test_posing.py holds the
// two to the same answer: change one and the model jumps on release.
//
// Nothing here knows about three.js or the page.

const RAD = Math.PI / 180;

/** Unpack `GET /api/rig`: two counts, then vertices, weights and faces. */
export function readRig(buffer) {
  const [nv, nf] = new Uint32Array(buffer, 0, 2);
  return {
    rest: new Float32Array(buffer, 8, nv * 3),
    weight: new Float32Array(buffer, 8 + nv * 12, nv),
    faces: new Uint32Array(buffer, 8 + nv * 16, nf * 3),
  };
}

/** Turn (x, y, z) about the unit vector `k` by `angle`, into `out`. */
function turn(out, x, y, z, k, angle) {
  const c = Math.cos(angle), s = Math.sin(angle);
  const along = (x * k[0] + y * k[1] + z * k[2]) * (1 - c);
  out[0] = x * c + (k[1] * z - k[2] * y) * s + k[0] * along;
  out[1] = y * c + (k[2] * x - k[0] * z) * s + k[1] * along;
  out[2] = z * c + (k[0] * y - k[1] * x) * s + k[2] * along;
}

/** Where a joint's vertices go in `pose`, as a function of one vertex.
 *
 *  `joint` is what `POST /api/rig` answered: `centre`, `axes` (raise, swing,
 *  along) and `shortest`. `pose` is degrees, and millimetres of stretch. */
export function mover(joint, pose) {
  const { centre: o, axes: [a, b, n] } = joint;
  const stretch = Math.max(pose.stretch, joint.shortest);
  const twist = pose.twist * RAD;
  const bend = Math.hypot(pose.lift, pose.swing);
  const axis = bend ? [0, 1, 2].map((i) => (a[i] * pose.lift + b[i] * pose.swing) / bend) : a;
  const q = [0, 0, 0];
  return (x, y, z, w) => {
    const d = stretch * w;
    q[0] = x - o[0] + n[0] * d;
    q[1] = y - o[1] + n[1] * d;
    q[2] = z - o[2] + n[2] * d;
    if (twist) turn(q, q[0], q[1], q[2], n, twist * w);
    if (bend) turn(q, q[0], q[1], q[2], axis, bend * RAD * w);
    q[0] += o[0]; q[1] += o[1]; q[2] += o[2];
    return q;
  };
}

/** Every vertex of `rig` in `pose`, into `out`. */
export function poseInto(out, rig, joint, pose) {
  const { rest, weight } = rig, move = mover(joint, pose);
  for (let i = 0, j = 0; i < weight.length; i++, j += 3) {
    if (weight[i] === 0) continue;
    const p = move(rest[j], rest[j + 1], rest[j + 2], weight[i]);
    out[j] = p[0]; out[j + 1] = p[1]; out[j + 2] = p[2];
  }
  return out;
}
