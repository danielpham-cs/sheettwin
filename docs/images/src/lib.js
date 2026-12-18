// Hand-drawn figure helpers on top of rough.js. A page defines <svg id="fig" width height>, loads rough.js and this
// file, draws, and sets window.__done = true.
const NS = 'http://www.w3.org/2000/svg';
const INK = '#1e1e1e', GREY = '#868e96', DIM = '#495057', TEAL = '#0b7285', GREEN = '#2b8a3e', RED = '#e03131',
  ORANGE = '#e8590c', PURPLE = '#6741d9', BLUE = '#1971c2';
const PAPER = '#fffdf2', MINT = '#e6fcf5', PEACH = '#fff4e6', SKY = '#e7f5ff', LILAC = '#f3f0ff', ROSE = '#fff5f5',
  LEMON = '#fff9db', CLOUD = '#f1f3f5', LEAF = '#ebfbee';
const svg = document.getElementById('fig');
const rc = rough.svg(svg);
let seed = 7;

function mk(tag, attrs = {}, parent = svg) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) e.setAttribute(k, v);
  parent.appendChild(e);
  return e;
}

function rr(x, y, w, h, r) {
  return `M${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h - r} Q${x + w},${y + h} ${x + w - r},${y + h}`
    + ` H${x + r} Q${x},${y + h} ${x},${y + h - r} V${y + r} Q${x},${y} ${x + r},${y} Z`;
}

function opts(o = {}) {
  return {
    seed: seed++, roughness: o.rough ?? 0.8, bowing: o.bow ?? 0.5, stroke: o.stroke ?? INK, strokeWidth: o.sw ?? 1.5,
    fill: o.fill, fillStyle: o.fillStyle ?? 'solid', hachureGap: o.gap ?? 5, hachureAngle: o.angle ?? -45,
    fillWeight: o.fw ?? 1.4, strokeLineDash: o.dash, disableMultiStroke: o.single ?? false,
  };
}

function box(x, y, w, h, o = {}) { return svg.appendChild(rc.path(rr(x, y, w, h, o.r ?? 10), opts(o))); }
function rect(x, y, w, h, o = {}) { return svg.appendChild(rc.rectangle(x, y, w, h, opts(o))); }
function line(x1, y1, x2, y2, o = {}) { return svg.appendChild(rc.line(x1, y1, x2, y2, opts(o))); }
function oval(cx, cy, w, h, o = {}) { return svg.appendChild(rc.ellipse(cx, cy, w, h, opts(o))); }
function path(d, o = {}) { return svg.appendChild(rc.path(d, opts(o))); }
function poly(points, o = {}) { return svg.appendChild(rc.polygon(points, opts(o))); }

// text(x, y, 'plain') or text(x, y, [['part', {fill, weight}], ...])
function text(x, y, s, o = {}) {
  const t = mk('text', {
    x, y, 'font-size': o.size ?? 20, 'font-weight': o.weight ?? 400, fill: o.fill ?? INK,
    'text-anchor': o.anchor ?? 'start', 'font-style': o.italic ? 'italic' : undefined,
    'letter-spacing': o.spacing, transform: o.rotate ? `rotate(${o.rotate} ${x} ${y})` : undefined,
  });
  if (typeof s === 'string') t.textContent = s;
  else for (const [part, po = {}] of s) {
    const ts = mk('tspan', { fill: po.fill, 'font-weight': po.weight, 'font-size': po.size, dx: po.dx }, t);
    ts.textContent = part;
  }
  return t;
}

function lines(x, y, arr, o = {}) {
  const lh = o.lh ?? Math.round((o.size ?? 20) * 1.28);
  arr.forEach((s, i) => text(x, y + i * lh, s, o));
}

// arrow through points [[x,y],...]; a curve when more than two
function arrow(pts, o = {}) {
  const oo = { ...o, fill: undefined };
  if (pts.length === 2) svg.appendChild(rc.line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], opts(oo)));
  else svg.appendChild(rc.curve(pts, opts(oo)));
  const [x2, y2] = pts[pts.length - 1];
  const [x1, y1] = pts[pts.length - 2];
  const a = Math.atan2(y2 - y1, x2 - x1), n = o.head ?? 11, w = 0.45;
  for (const s of [-1, 1]) {
    svg.appendChild(rc.line(x2, y2, x2 - n * Math.cos(a + s * w), y2 - n * Math.sin(a + s * w), opts({ ...oo, rough: 0.5 })));
  }
}

function check(x, y, s = 22, color = GREEN, sw = 3.2) {
  svg.appendChild(rc.linearPath([[x, y + s * 0.55], [x + s * 0.36, y + s * 0.92], [x + s, y + s * 0.08]],
    opts({ stroke: color, sw, rough: 0.7 })));
}

function cross(x, y, s = 22, color = RED, sw = 3.2) {
  line(x, y, x + s, y + s, { stroke: color, sw, rough: 0.9 });
  line(x + s, y, x, y + s, { stroke: color, sw, rough: 0.9 });
}

function badge(cx, cy, label, color = PURPLE, r = 15) {
  oval(cx, cy, r * 2, r * 2, { stroke: color, fill: '#ffffff', sw: 1.8, rough: 0.6 });
  text(cx, cy + 6.5, String(label), { size: 18, weight: 700, fill: color, anchor: 'middle' });
}

// a pastel tag with text, like a sticker
function tag(x, y, label, o = {}) {
  const size = o.size ?? 16, w = o.w ?? (label.length * size * 0.56 + 18), h = o.h ?? size + 12;
  box(x, y, w, h, { fill: o.bg ?? ROSE, stroke: o.color ?? RED, sw: 1.3, r: 6, rough: 0.6 });
  text(x + w / 2, y + h - 8.5, label, { size, weight: 600, fill: o.color ?? RED, anchor: 'middle' });
  return w;
}

// horizontal hachured bar, value printed after it
function bar(x, y, len, h, color, value, o = {}) {
  svg.appendChild(rc.rectangle(x, y, Math.max(len, 2), h, opts({
    stroke: color, fill: color, fillStyle: 'hachure', gap: o.gap ?? 5.5, fw: o.fw ?? 1.7, sw: 1.8, rough: 0.9, angle: o.angle ?? -45,
  })));
  text(x + len + 12, y + h - 6, value, { size: o.size ?? 23, weight: o.weight ?? 600, fill: o.valueFill ?? INK });
}
