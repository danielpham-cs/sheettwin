// Helpers and small drawings shared by how-it-works.html, agent-loop.html and intel-arc.html, on top of lib.js.
// The robot, the twin sheets, the magnifier, the person and the chip are the ones of agent-environment.html,
// so the agent looks the same in every figure.
const AMBER = '#b35f00';
const EDGE = { mint: '#12b886', sky: '#4dabf7', peach: '#ff922b', lilac: '#9775fa', lemon: '#f59f00', leaf: GREEN };

// text that reports when it is wider than the room it has
function fit(x, y, s, o = {}) {
  const el = text(x, y, s, o);
  if (o.max) {
    const w = el.getComputedTextLength();
    if (w > o.max) console.error(`text too wide (${Math.round(w)} > ${Math.round(o.max)}): ${typeof s === 'string' ? s : s.map((p) => p[0]).join('')}`);
  }
  return el;
}

// lines of text, each checked against `max`
function para(x, y, arr, o = {}) {
  const lh = o.lh ?? 26;
  arr.forEach((s, i) => fit(x, y + i * lh, s, { size: 20, ...o }));
}

function width(s, o = {}) {
  const el = text(0, -200, s, o);
  const w = el.getComputedTextLength();
  el.remove();
  return w;
}

// everything `fn` draws goes into one <g transform>: a scaled or turned drawing
function grouped(transform, fn) {
  const start = svg.childNodes.length;
  fn();
  const g = document.createElementNS(NS, 'g');
  g.setAttribute('transform', transform);
  Array.from(svg.childNodes).slice(start).forEach((n) => g.appendChild(n));
  svg.appendChild(g);
  return g;
}

function num(cx, cy, label, color = PURPLE, r = 17) {     // a numbered circle
  oval(cx, cy, r * 2, r * 2, { stroke: color, fill: '#ffffff', sw: 1.9, rough: 0.6 });
  text(cx, cy + 7, String(label), { size: 20, weight: 700, fill: color, anchor: 'middle' });
}

// arrow with a head at both ends
function arrow2(pts, o = {}) {
  arrow(pts, o);
  const [x2, y2] = pts[0], [x1, y1] = pts[1];
  const a = Math.atan2(y2 - y1, x2 - x1), n = o.head ?? 11, w = 0.45;
  for (const s of [-1, 1]) {
    svg.appendChild(rc.line(x2, y2, x2 - n * Math.cos(a + s * w), y2 - n * Math.sin(a + s * w), opts({ ...o, fill: undefined, rough: 0.5 })));
  }
}

// a sticker: a pastel label, slightly turned
function sticker(cx, cy, label, o = {}) {
  const size = o.size ?? 22, w = width(label, { size, weight: 700 }) + 44, h = size + 30;
  grouped(`rotate(${o.rot ?? 0} ${cx} ${cy})`, () => {
    box(cx - w / 2, cy - h / 2, w, h, { fill: o.fill ?? LEMON, stroke: o.stroke ?? EDGE.lemon, sw: 1.8, r: 10 });
    text(cx, cy + size * 0.36, label, { size, weight: 700, fill: o.color ?? INK, anchor: 'middle' });
  });
  return w;
}

// ---- small drawings ---------------------------------------------------------------------------------------------

function sheetIcon(x, y, s, front = MINT, back = LEAF) {   // two sheets, one over the other: the twin
  box(x + s * 0.28, y, s * 0.72, s * 0.72, { fill: back, stroke: GREEN, sw: 1.8, r: 5, rough: 0.6 });
  box(x, y + s * 0.28, s * 0.72, s * 0.72, { fill: front, stroke: TEAL, sw: 2, r: 5, rough: 0.6 });
  line(x + 4, y + s * 0.52, x + s * 0.72 - 4, y + s * 0.52, { stroke: TEAL, sw: 1.2, rough: 0.5 });
  line(x + 4, y + s * 0.76, x + s * 0.72 - 4, y + s * 0.76, { stroke: TEAL, sw: 1.2, rough: 0.5 });
  line(x + s * 0.30, y + s * 0.28 + 3, x + s * 0.30, y + s - 3, { stroke: TEAL, sw: 1.2, rough: 0.5 });
}

function magnifier(cx, cy, r, color = INK) {
  oval(cx, cy, r * 2, r * 2, { stroke: color, sw: 2.6, fill: '#e7f5ff', rough: 0.6 });
  line(cx + r * 0.72, cy + r * 0.72, cx + r * 1.75, cy + r * 1.75, { stroke: color, sw: 4.5, rough: 0.6 });
}

function warning(x, y, s, color = ORANGE) {                // a warning sign
  poly([[x + s / 2, y], [x + s, y + s * 0.9], [x, y + s * 0.9]], { stroke: color, fill: '#ffffff', sw: 2.2, rough: 0.7 });
  line(x + s / 2, y + s * 0.34, x + s / 2, y + s * 0.62, { stroke: color, sw: 3, rough: 0.4 });
  oval(x + s / 2, y + s * 0.76, 4, 4, { stroke: color, fill: color, sw: 1.5, rough: 0.3 });
}

function robot(cx, top) {   // the agent: a small robot with a magnifying glass (about 190 wide, 240 tall)
  line(cx, top + 4, cx, top + 26, { sw: 2.2, rough: 0.5 });
  oval(cx, top, 15, 15, { fill: '#ffd8a8', stroke: ORANGE, sw: 1.8, rough: 0.6 });
  box(cx - 60, top + 50, 12, 30, { fill: '#c5f6fa', stroke: TEAL, sw: 1.6, r: 4, rough: 0.5 });      // ears
  box(cx + 48, top + 50, 12, 30, { fill: '#c5f6fa', stroke: TEAL, sw: 1.6, r: 4, rough: 0.5 });
  box(cx - 50, top + 26, 100, 78, { fill: '#ffffff', stroke: INK, sw: 2.2, r: 20, rough: 0.7 });       // head
  oval(cx - 20, top + 58, 13, 16, { fill: INK, stroke: INK, sw: 1, rough: 0.4 });                      // eyes
  oval(cx + 20, top + 58, 13, 16, { fill: INK, stroke: INK, sw: 1, rough: 0.4 });
  svg.appendChild(rc.curve([[cx - 15, top + 80], [cx, top + 88], [cx + 15, top + 80]], opts({ sw: 2.2, rough: 0.5 })));
  line(cx - 8, top + 104, cx - 8, top + 114, { sw: 2, rough: 0.4 });                                   // neck
  line(cx + 8, top + 104, cx + 8, top + 114, { sw: 2, rough: 0.4 });
  box(cx - 42, top + 114, 84, 88, { fill: MINT, stroke: TEAL, sw: 2.2, r: 14, rough: 0.7 });           // body
  box(cx - 22, top + 132, 44, 34, { fill: '#ffffff', stroke: TEAL, sw: 1.4, r: 4, rough: 0.5 });       // a sheet on its chest
  line(cx - 22, top + 144, cx + 22, top + 144, { stroke: TEAL, sw: 1.1, rough: 0.4 });
  line(cx - 22, top + 155, cx + 22, top + 155, { stroke: TEAL, sw: 1.1, rough: 0.4 });
  line(cx - 6, top + 132, cx - 6, top + 166, { stroke: TEAL, sw: 1.1, rough: 0.4 });
  svg.appendChild(rc.curve([[cx - 42, top + 132], [cx - 64, top + 156], [cx - 58, top + 186]], opts({ sw: 2.4, rough: 0.6 })));  // left arm
  oval(cx - 58, top + 190, 13, 13, { fill: '#ffffff', stroke: INK, sw: 1.8, rough: 0.5 });
  svg.appendChild(rc.curve([[cx + 42, top + 134], [cx + 62, top + 126], [cx + 74, top + 104]], opts({ sw: 2.4, rough: 0.6 })));  // right arm, raised
  line(cx - 18, top + 202, cx - 18, top + 228, { sw: 2.4, rough: 0.5 });                               // legs
  line(cx + 18, top + 202, cx + 18, top + 228, { sw: 2.4, rough: 0.5 });
  box(cx - 34, top + 226, 28, 12, { fill: '#c5f6fa', stroke: TEAL, sw: 1.6, r: 5, rough: 0.5 });
  box(cx + 6, top + 226, 28, 12, { fill: '#c5f6fa', stroke: TEAL, sw: 1.6, r: 5, rough: 0.5 });
  line(cx + 76, top + 102, cx + 88, top + 84, { sw: 4.5, rough: 0.5 });                                // the glass
  oval(cx + 100, top + 64, 46, 46, { stroke: INK, sw: 2.8, fill: '#e7f5ff', rough: 0.6 });
}

function person(x, y, color = INK, s = 1) {   // head and shoulders
  oval(x + 12 * s, y + 7 * s, 13 * s, 13 * s, { stroke: color, sw: 2, fill: '#ffffff', rough: 0.5 });
  svg.appendChild(rc.curve([[x, y + 30 * s], [x + 3 * s, y + 18 * s], [x + 12 * s, y + 15 * s], [x + 21 * s, y + 18 * s], [x + 24 * s, y + 30 * s]],
    opts({ stroke: color, sw: 2, rough: 0.5 })));
}

function chip(x, y, color = INK) {     // a chip: the local machine
  box(x + 4, y + 4, 22, 22, { stroke: color, sw: 2, fill: '#ffffff', r: 3, rough: 0.5 });
  for (const d of [9, 15, 21]) {
    line(x + d, y, x + d, y + 4, { stroke: color, sw: 1.6, rough: 0.3 });
    line(x + d, y + 26, x + d, y + 30, { stroke: color, sw: 1.6, rough: 0.3 });
    line(x, y + d, x + 4, y + d, { stroke: color, sw: 1.6, rough: 0.3 });
    line(x + 26, y + d, x + 30, y + d, { stroke: color, sw: 1.6, rough: 0.3 });
  }
}

// a workbook: sheets behind one another, a green band on top and a grid
function workbook(x, y, w, h, o = {}) {
  const rows = o.rows ?? 4, head = h / (rows + 1);
  if (o.stack !== false) {
    box(x + 14, y - 12, w, h, { fill: '#ffffff', stroke: GREY, sw: 1.3, r: 6 });
    box(x + 7, y - 6, w, h, { fill: '#ffffff', stroke: GREY, sw: 1.3, r: 6 });
  }
  box(x, y, w, h, { fill: '#ffffff', stroke: INK, sw: 1.7, r: 6 });
  rect(x + 2, y + 2, w - 4, head - 2, { fill: '#d3f9d8', stroke: 'none', rough: 0.4 });
  for (let i = 1; i <= rows; i++) line(x, y + i * head, x + w, y + i * head, { stroke: '#adb5bd', sw: 1.1, rough: 0.5 });
  for (const f of o.cols ?? [0.36, 0.68]) line(x + w * f, y, x + w * f, y + h, { stroke: '#adb5bd', sw: 1.1, rough: 0.5 });
}

// a small table: a header band and a grid
function tableIcon(x, y, w, h, color = EDGE.lemon, band = '#ffec99') {
  box(x, y, w, h, { fill: '#ffffff', stroke: color, sw: 1.8, r: 5, rough: 0.6 });
  rect(x + 2, y + 2, w - 4, h / 4 - 1, { fill: band, stroke: 'none', rough: 0.4 });
  for (let i = 1; i <= 3; i++) line(x, y + i * h / 4, x + w, y + i * h / 4, { stroke: color, sw: 1.1, rough: 0.4 });
  for (const f of [0.34, 0.67]) line(x + w * f, y, x + w * f, y + h, { stroke: color, sw: 1.1, rough: 0.4 });
}

// a database: a cylinder
function cylinder(cx, y, w, h, o = {}) {
  const ry = o.ry ?? 9, x1 = cx - w / 2, x2 = cx + w / 2;
  path(`M${x1},${y + ry} V${y + h - ry} A${w / 2},${ry} 0 0 0 ${x2},${y + h - ry} V${y + ry}`,
    { fill: o.fill ?? MINT, stroke: o.stroke ?? TEAL, sw: 1.9, rough: 0.6 });
  oval(cx, y + ry, w, ry * 2, { fill: o.top ?? '#ffffff', stroke: o.stroke ?? TEAL, sw: 1.9, rough: 0.5 });
  svg.appendChild(rc.arc(cx, y + ry + (h - 2 * ry) * 0.42, w, ry * 2, 0, Math.PI, false, opts({ stroke: o.stroke ?? TEAL, sw: 1.2, rough: 0.5 })));
}

// a speech bubble, its tail at the bottom left (or right)
function bubble(x, y, w, h, o = {}) {
  const r = o.r ?? 14, t = o.tail ?? 26, right = o.right;
  const d = right
    ? `M${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h - r} Q${x + w},${y + h} ${x + w - r},${y + h}`
      + ` H${x + w - t} L${x + w - t + 8},${y + h + 18} L${x + w - t - 20},${y + h} H${x + r} Q${x},${y + h} ${x},${y + h - r} V${y + r} Q${x},${y} ${x + r},${y} Z`
    : `M${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h - r} Q${x + w},${y + h} ${x + w - r},${y + h}`
      + ` H${x + t + 20} L${x + t - 8},${y + h + 18} L${x + t},${y + h} H${x + r} Q${x},${y + h} ${x},${y + h - r} V${y + r} Q${x},${y} ${x + r},${y} Z`;
  path(d, { fill: o.fill ?? '#ffffff', stroke: o.stroke ?? INK, sw: o.sw ?? 1.7, rough: 0.7 });
}

// a screen on a stand
function screen(x, y, w, h, o = {}) {
  box(x, y, w, h, { fill: o.fill ?? '#ffffff', stroke: o.stroke ?? INK, sw: 2.2, r: 10, rough: 0.7 });
  line(x + w / 2 - 8, y + h, x + w / 2 - 12, y + h + 16, { sw: 2, rough: 0.5 });
  line(x + w / 2 + 8, y + h, x + w / 2 + 12, y + h + 16, { sw: 2, rough: 0.5 });
  line(x + w / 2 - 34, y + h + 17, x + w / 2 + 34, y + h + 17, { sw: 2.6, rough: 0.5 });
}

// a cloud
function cloud(cx, cy, s, o = {}) {
  const p = (dx, dy) => `${cx + dx * s},${cy + dy * s}`;
  path(`M${p(-0.55, 0.32)} C${p(-0.92, 0.32)} ${p(-0.9, -0.16)} ${p(-0.52, -0.14)} C${p(-0.5, -0.58)} ${p(0.06, -0.62)} ${p(0.16, -0.26)}`
    + ` C${p(0.34, -0.5)} ${p(0.78, -0.36)} ${p(0.62, -0.04)} C${p(0.94, -0.04)} ${p(0.94, 0.32)} ${p(0.6, 0.32)} Z`,
  { fill: o.fill ?? CLOUD, stroke: o.stroke ?? GREY, sw: o.sw ?? 2, rough: 0.8 });
}

// a padlock, closed
function padlock(cx, cy, s, o = {}) {
  path(`M${cx - s * 0.28},${cy} V${cy - s * 0.26} A${s * 0.28},${s * 0.28} 0 0 1 ${cx + s * 0.28},${cy - s * 0.26} V${cy}`,
    { stroke: o.stroke ?? INK, sw: 3, rough: 0.5 });
  box(cx - s * 0.46, cy, s * 0.92, s * 0.72, { fill: o.fill ?? '#ffec99', stroke: o.stroke ?? INK, sw: 2, r: 6, rough: 0.6 });
  oval(cx, cy + s * 0.3, s * 0.16, s * 0.16, { fill: INK, stroke: INK, sw: 1, rough: 0.3 });
  line(cx, cy + s * 0.34, cx, cy + s * 0.5, { sw: 2.4, rough: 0.3 });
}

// a graphics card with a fan and its name
function gpu(x, y, w, h, l1, l2, l3) {
  box(x - 12, y - 8, 12, h + 16, { fill: CLOUD, stroke: DIM, sw: 1.6, r: 3, rough: 0.5 });           // bracket
  box(x + 36, y + h - 2, w * 0.46, 11, { fill: '#ffec99', stroke: EDGE.lemon, sw: 1.4, r: 2, rough: 0.4 });   // connector
  box(x, y, w, h, { fill: SKY, stroke: BLUE, sw: 2.1, r: 12, rough: 0.7 });
  const fx = x + h * 0.5, fy = y + h * 0.5, fr = h * 0.34;
  oval(fx, fy, fr * 2, fr * 2, { fill: '#ffffff', stroke: BLUE, sw: 1.9, rough: 0.6 });
  for (let k = 0; k < 6; k++) {
    const a = k * Math.PI / 3 + 0.3;
    svg.appendChild(rc.curve([[fx + 5 * Math.cos(a), fy + 5 * Math.sin(a)], [fx + fr * 0.55 * Math.cos(a + 0.45), fy + fr * 0.55 * Math.sin(a + 0.45)],
      [fx + fr * 0.86 * Math.cos(a + 0.2), fy + fr * 0.86 * Math.sin(a + 0.2)]], opts({ stroke: BLUE, sw: 1.5, rough: 0.4 })));
  }
  oval(fx, fy, 9, 9, { fill: BLUE, stroke: BLUE, sw: 1, rough: 0.3 });
  const tx = x + h * 0.84 + 10, room = w - h * 0.84 - 20;
  fit(tx, y + h * 0.36, l1, { size: 21, weight: 700, fill: BLUE, max: room });
  fit(tx, y + h * 0.36 + 26, l2, { size: 21, weight: 700, fill: BLUE, max: room });
  if (l3) fit(tx, y + h * 0.36 + 52, l3, { size: 20, fill: INK, max: room });
}

// a ring arrow: "again"
function again(cx, cy, r, color = PURPLE) {
  svg.appendChild(rc.arc(cx, cy, r * 2, r * 2, -Math.PI * 0.35, Math.PI * 1.25, false, opts({ stroke: color, sw: 2.2, rough: 0.5 })));
  const a = -Math.PI * 0.35, x = cx + r * Math.cos(a), y = cy + r * Math.sin(a);
  line(x, y, x - 10, y - 1, { stroke: color, sw: 2.2, rough: 0.4 });
  line(x, y, x + 2, y + 10, { stroke: color, sw: 2.2, rough: 0.4 });
}

// load the lettering, draw, and tell the render script the page has finished; without the font nothing is drawn
async function ready(draw) {
  let font = true;
  try {
    await Promise.all([document.fonts.load('400 20px Hand'), document.fonts.load('700 20px Hand')]);
    await document.fonts.ready;
    font = document.fonts.check('20px Hand');
  } catch (e) {
    font = false;
  }
  if (!font) {
    console.error('the font is missing: save Shantell Sans as fonts/ShantellSans.ttf next to this page (see README.md)');
  } else {
    try {
      draw();
    } catch (e) {
      console.error(String((e && e.stack) || e));
    }
  }
  window.__done = true;
}
