// The drawing the settings hang off: one small scaffold in side view, to scale,
// built from the dials as they stand right now.
//
// It is here because the dials were six fold-out lists of words — "join cone",
// "headroom", "parenting" — and every one of them names a place you can point
// at. So the picture is the menu: each part of it is a tab, the tabs run down
// the page in the order the parts do, and moving a dial moves the drawing.
//
// It is an illustration, not a preview. It is not the loaded model and nothing
// here reaches the generator; it only follows the same rules closely enough
// (arms at the strut lean, links at the link angle, the cone never wider than
// its disc) that a dial visibly does what its description says.

export const PARTS = ['contacts', 'tips', 'arms', 'links', 'shafts', 'cone', 'base', 'lift'];

/** The ones a style has. Nothing ties one tree to the next. */
export const partsFor = (style) => (style === 'tree' ? PARTS.filter((p) => p !== 'links') : PARTS);

const GROUND = 16;            // room under the plate, for the base's dimension
const TIP_LEN = 1.2;          // mm, matching tip_length on the fine presets
const rad = (deg) => deg * Math.PI / 180;

/** Everything that depends on the dials, in millimetres, plate at z = 0. */
function layout(v) {
  const under = v.lift + 9;                      // underside of the outstretched arm
  const armFrom = 5.4, armTo = 19;
  const foot = v.base > 0 ? v.baseh : 0;
  const coneW = v.base > 0 && v.baseh > 0 ? Math.min(v.cone, v.base) : v.cone;
  const top = foot + v.coneh;

  const spread = (from, to) => {
    const n = Math.max(1, Math.floor((to - from) / v.spacing) + 1);
    const start = (from + to) / 2 - (n - 1) * v.spacing / 2;
    return Array.from({ length: n }, (_, i) => start + i * v.spacing);
  };

  // Parenting decides how many contacts share a shaft: 0 is one each.
  const share = 1 + Math.round(v.parenting * 3);
  const build = (contacts, ceiling) => {
    const out = [];
    for (let i = 0; i < contacts.length; i += share) {
      const cs = contacts.slice(i, i + share);
      const x = cs.reduce((a, b) => a + b, 0) / cs.length;
      const joinAt = (c) => Math.max(ceiling - TIP_LEN - Math.abs(c - x) / Math.tan(rad(v.lean)), top);
      out.push({ x, ceiling, arms: cs.map((c) => ({ c, z: joinAt(c) })),
                 top: Math.max(...cs.map(joinAt)) });
    }
    return out;
  };

  /** The same contacts on trees: neighbours lean together, and what they make
   *  leans together with what the next pair made, for as long as there is height
   *  left to do it in. */
  const grow = (contacts, ceiling) => {
    const forks = [];
    const join = (cs) => {
      if (cs.length === 1) return [{ x: cs[0], z: ceiling - TIP_LEN, n: 1 }];
      const half = Math.ceil(cs.length / 2);
      const left = join(cs.slice(0, half)), right = join(cs.slice(half));
      const a = left.at(-1), b = right[0];
      const x = (a.x * a.n + b.x * b.n) / (a.n + b.n);
      const z = Math.min(a.z - Math.abs(a.x - x) / Math.tan(rad(v.lean)),
                         b.z - Math.abs(b.x - x) / Math.tan(rad(v.lean)));
      if (left.length > 1 || right.length > 1 || z < top + 1 || b.x - a.x > v.parenting * 5 * v.spacing + .01) {
        return [...left, ...right];
      }
      const node = { x, z, n: a.n + b.n };
      forks.push({ from: a, to: node }, { from: b, to: node });
      return [node];
    };
    return join(contacts).map((t) => ({
      x: t.x, top: t.z, n: t.n, ceiling, forks: forks.filter((f) => f.to.x === t.x || within(f, t, forks)),
      arms: [{ c: t.x, z: t.z }],
    }));
  };
  const within = (f, t, all) => all.some((g) => g.from === f.to && (g.to.x === t.x || within(g, t, all)));

  const tree = v.style === 'tree', stand = tree ? grow : build;
  const contacts = spread(armFrom + .9, armTo - .9);
  const shafts = stand(contacts, under);
  const lowest = spread(1, 4);
  const low = v.lift > top + TIP_LEN ? stand(lowest, v.lift) : [];
  const lowContacts = low.length ? lowest : [];

  const links = [];
  if (v.braces && !tree) {
    const all = [...low, ...shafts].sort((a, b) => a.x - b.x);
    for (let i = 1; i < all.length; i++) {
      const a = all[i - 1], b = all[i], d = b.x - a.x;
      if (d > v.bracespan || d < .1) continue;
      const rise = d * Math.tan(rad(v.braceangle));
      const ceiling = Math.min(a.top, b.top) - v.braceheadroom;
      for (let z = Math.max(v.bracestart, foot); z + rise <= ceiling + 1e-6; z += v.bracespacing) {
        links.push({ x1: a.x, z1: z, x2: b.x, z2: z + rise });
      }
    }
  }
  return { under, armFrom, armTo, foot, coneW, top, contacts, shafts, low, lowContacts, links, tree };
}

const armTo = (g) => g.armTo - 2;

/** Redraw `svg` for the dial values `v`, with `part` picked out. */
export function drawAnatomy(svg, v, part) {
  // Drawn at the size it is shown, so the lettering never scales and the leader
  // always meets its tab, whatever height the panel has given the two of them.
  const W = svg.clientWidth || 214, H = svg.clientHeight || 232;
  const g = layout(v);
  const tall = v.lift + 14.2;
  const k = Math.min((H - GROUND - 6) / tall, (W - 34) / 20.4);
  const X = (x) => +(12 + x * k).toFixed(2);
  const Y = (z) => +(H - GROUND - z * k).toFixed(2);
  const px = (mm) => Math.max(mm * k, 1);

  const line = (x1, z1, x2, z2, w) =>
    `<line x1="${X(x1)}" y1="${Y(z1)}" x2="${X(x2)}" y2="${Y(z2)}" stroke-width="${px(w).toFixed(2)}"/>`;
  const poly = (pts) => `<polygon points="${pts.map(([x, z]) => `${X(x)},${Y(z)}`).join(' ')}"/>`;
  const slab = (x, z0, z1, w0, w1) =>
    poly([[x - w0 / 2, z0], [x + w0 / 2, z0], [x + w1 / 2, z1], [x - w1 / 2, z1]]);
  const group = (name, body) =>
    `<g data-part="${name}" class="${name === part ? 'on' : ''}">${body}</g>`;

  const all = [...g.low, ...g.shafts];
  const armW = g.tree ? 1 : v.shaft * .5, upper = v.shaft * .55;
  // What a branch is as thick as goes by how many tips it carries.
  const girth = (n) => Math.min(armW * n ** .4 * 1.25, v.trunk);
  const widthAt = (s, z) => v.shaft + (upper - v.shaft) * (z - g.top) / Math.max(s.top - g.top, .1);

  const base = v.base > 0 && v.baseh > 0 ? all.map((s) => slab(s.x, 0, v.baseh, v.base, v.base)).join('') : '';
  const cone = v.cone > 0 && v.coneh > 0 ? all.map((s) => slab(s.x, g.foot, g.top, g.coneW, g.tree ? girth(s.n) : v.shaft)).join('') : '';
  const shafts = all.map((s) => (g.tree ? slab(s.x, g.top, s.top, girth(s.n) * 1.1, girth(s.n))
    : slab(s.x, g.top, s.top, v.shaft, widthAt(s, s.top)))).join('');
  const links = g.links.map((l) => line(l.x1, l.z1, l.x2, l.z2, v.bracethick)).join('');
  const arms = g.tree ? all.flatMap((s) => s.forks.map((f) =>
    line(f.from.x, f.from.z, f.to.x, f.to.z, girth(f.from.n)))).join('') : all.flatMap((s) => s.arms.filter((a) => Math.abs(a.c - s.x) > .01)
    .map((a) => line(s.x, a.z, a.c, s.ceiling - TIP_LEN, armW))).join('');
  const touching = g.tree ? [[g.lowContacts, v.lift], [g.contacts, g.under]].map(([cs, ceiling]) =>
    ({ ceiling, arms: cs.map((c) => ({ c })) })) : all;
  const tips = touching.flatMap((s) => s.arms.map((a) => {
    const z0 = s.ceiling - TIP_LEN, z1 = s.ceiling + .1;
    return v.tipstyle === 'spherical'
      ? slab(a.c, z0, z1 - .3, armW, armW) +
        `<circle cx="${X(a.c)}" cy="${Y(s.ceiling - .25)}" r="${(px(Math.max(v.tip, armW * .8)) / 2 + .6).toFixed(2)}"/>`
      : slab(a.c, z0, z1, armW, v.tip);
  })).join('');

  // The model: a body on the left and an arm held out to the right. Grey, like
  // the real one, and deliberately no more specific than that.
  const L = v.lift, u = g.under, t = L + 13.6;
  const model = `<path class="model" d="M${X(0)} ${Y(L)} H${X(5)} V${Y(u - 1.2)} Q${X(5)} ${Y(u)} ${X(6)} ${Y(u)}
    H${X(18.4)} Q${X(19.6)} ${Y(u)} ${X(19.6)} ${Y(u + 1.3)} Q${X(19.6)} ${Y(u + 2.6)} ${X(18.4)} ${Y(u + 2.6)}
    H${X(6.4)} Q${X(5)} ${Y(u + 2.7)} ${X(5)} ${Y(t - .8)} Q${X(4.8)} ${Y(t)} ${X(4)} ${Y(t)}
    H${X(1)} Q${X(0)} ${Y(t)} ${X(0)} ${Y(t - 1)} Z"/>`;
  const dots = [...g.contacts.map((c) => [c, u]), ...g.lowContacts.map((c) => [c, L])]
    .map(([x, z]) => `<circle class="contact" cx="${X(x)}" cy="${Y(z)}" r="2.6"/>`).join('');
  const contacts = `<path class="under" d="M${X(6)} ${Y(u)} H${X(18.4)}"/>` +
    (g.low.length ? `<path class="under" d="M${X(.2)} ${Y(L)} H${X(4.8)}"/>` : '') + dots;

  // ---- the one dimension the picked part is about, and where its leader lands

  const last = g.shafts.at(-1), mid = g.shafts[Math.floor((g.shafts.length - 1) / 2)];
  const label = (x, y, s, anchor = 'middle') =>
    `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="${anchor}">${s}</text>`;
  const across = (x0, x1, y, s, ty = y - 4) =>
    `<path d="M${x0} ${y} H${x1} M${x0} ${y - 3} v6 M${x1} ${y - 3} v6"/>` + label((x0 + x1) / 2, ty, s);
  const mm = (n, d) => `${n.toFixed(d)} mm`;
  const spare = { c: g.contacts.at(-1) };

  const dims = {
    contacts: () => {
      const a = g.contacts[0], b = g.contacts[1] ?? a;
      return [across(X(a), X(b), Y(u) - 9, mm(v.spacing, 2), Y(u) - 14), [X(g.contacts.at(-1)), Y(u)]];
    },
    tips: () => [label(X(spare.c) - 6, Y(u) - 7, `ø ${v.tip.toFixed(2)}`, 'end'), [X(spare.c), Y(u - .5)]],
    arms: () => {
      if (g.tree) {
        const f = g.shafts.flatMap((s) => s.forks).findLast((q) => q.from.x > q.to.x);
        if (!f) return [label(X(armTo(g)), Y(u / 2), 'none'), [X(spare.c), Y(u - TIP_LEN)]];
        const x = (f.from.x + f.to.x) / 2, z = (f.from.z + f.to.z) / 2;
        return [label(X(x) + 8, Y(z) + 12, `${v.lean.toFixed(0)}°`, 'start'), [X(x), Y(z)]];
      }
      // The nearest shaft that has a leaning arm at all: a contact with a shaft
      // of its own goes straight up and has nothing to say about lean.
      const s = g.shafts.findLast((q) => q.arms.some((a) => a.c > q.x + .01));
      if (!s) return [label(X(armTo(g)), Y(u / 2), 'none'), [X(spare.c), Y(u - TIP_LEN)]];
      const a = s.arms.findLast((q) => q.c > s.x + .01);
      return [label(X((s.x + a.c) / 2) + 7, Y((a.z + u - TIP_LEN) / 2) + 14, `${v.lean.toFixed(0)}°`, 'start'),
              [X((s.x + a.c) / 2), Y((a.z + u - TIP_LEN) / 2)]];
    },
    links: () => {
      const l = g.links.at(-1);
      if (!l) return [label(X(12), Y(u / 2), v.braces ? 'none fit' : 'off'), [X(last.x), Y(u / 2)]];
      return [label(X((l.x1 + l.x2) / 2) - 4, Y((l.z1 + l.z2) / 2) - 8, `${v.braceangle.toFixed(0)}°`, 'end'),
              [X(l.x2) - 4, Y(l.z2) + 3]];
    },
    shafts: () => [label(X(mid.x) - px(g.tree ? girth(mid.n) : v.shaft) / 2 - 5, Y((g.top + mid.top) / 2),
                         g.tree ? `up to ø ${v.trunk.toFixed(1)}` : `ø ${v.shaft.toFixed(1)}`, 'end'),
                   [X(last.x), Y(g.top + (last.top - g.top) * .45)]],
    cone: () => [label(X(mid.x) - px(g.coneW) / 2 - 5, Y(g.top) - 1, `ø ${v.cone.toFixed(1)}`, 'end'),
                 [X(last.x) + px(g.coneW) / 4, Y((g.foot + g.top) / 2)]],
    base: () => [across(X(last.x - v.base / 2), X(last.x + v.base / 2), Y(0) + 9, '', 0) +
                 label(X(last.x - v.base / 2) - 5, Y(0) + 13, `ø ${v.base.toFixed(1)}`, 'end'),
                 [Math.min(X(last.x + v.base / 2), W - 16), Y(v.baseh / 2)]],
    lift: () => {
      const x = 5;
      return [`<path d="M${x} ${Y(0)} V${Y(L)} M${x - 3} ${Y(0)} h6 M${x - 3} ${Y(L)} h6"/>` +
              label(x + 5, Y(L) + 13 > Y(0) - 3 ? Y(L) - 5 : Y(L) + 13, mm(L, 1), 'start'),
              [X(19.6), Y(0) + 2]];
    },
  };
  const [dim, [ax, ay]] = dims[part]();
  const parts = partsFor(v.style);
  const ty = (parts.indexOf(part) + .5) * H / parts.length;

  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML =
    `<rect class="plate" x="0" y="${Y(0)}" width="${W - 10}" height="4" data-part="lift"/>` +
    group('base', base) + group('cone', cone) + group('links', links) + group('shafts', shafts) +
    group('arms', arms) + group('tips', tips) + group('contacts', model + contacts) +
    `<g class="dim">${dim}</g>` +
    `<path class="leader" d="M${ax} ${ay} L${W - 12} ${ty} H${W}"/><circle class="leader-end" cx="${ax}" cy="${ay}" r="2"/>`;
}
