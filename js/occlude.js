// 3D view (2026-12-22): which buildings stand between the viewer and what is shown indoors (entered buildings' floors, the
// route). A building is in the way when the line of sight from the camera to a sample point of the target passes through it below
// its roof. Pure functions in local metres (x east, y north, z up) around an origin; no MapLibre in here.
const R = 111320, rad = (d) => (d * Math.PI) / 180, WORLD = 40075016.686;

export function localFrame([lon0, lat0]) {
  const kx = R * Math.cos(rad(lat0));
  return ([lon, lat]) => [(lon - lon0) * kx, (lat - lat0) * R];
}

// camera from the public map state: the centre lies on the view axis, `dist` in front of the camera
export function cameraOf({ center, zoom, pitch, bearing, fov, width, height }, toLocal) {
  const pxPerM = (512 * 2 ** zoom) / (WORLD * Math.cos(rad(center[1])));
  const tan = Math.tan(rad(fov) / 2), dist = height / 2 / tan / pxPerM;
  const p = rad(pitch), b = rad(bearing), [x, y] = toLocal(center);
  const fwd = [Math.sin(p) * Math.sin(b), Math.sin(p) * Math.cos(b), -Math.cos(p)];
  return { pos: [x - dist * fwd[0], y - dist * fwd[1], -dist * fwd[2]], fwd,
    right: [Math.cos(b), -Math.sin(b), 0], up: [Math.cos(p) * Math.sin(b), Math.cos(p) * Math.cos(b), Math.sin(p)],
    tanX: (tan * width) / height, tanY: tan };
}

// on screen, with a margin (panels and padding shift the view a little)
export function inView(cam, p, margin = 1.3) {
  const v = [p[0] - cam.pos[0], p[1] - cam.pos[1], p[2] - cam.pos[2]], dot = (a) => a[0] * v[0] + a[1] * v[1] + a[2] * v[2];
  const d = dot(cam.fwd);
  return d > 0 && Math.abs(dot(cam.right)) < d * cam.tanX * margin && Math.abs(dot(cam.up)) < d * cam.tanY * margin;
}

const polysOf = (g) => (g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : []);
function boundsOf(rings) {
  let b = [Infinity, Infinity, -Infinity, -Infinity];
  for (const r of rings) for (const [x, y] of r) b = [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)];
  return b;
}

// [{id, h, parts: [{rings, box}]}] of the building features
export function prepareBuildings(features, heightOf, toLocal) {
  return features.map((f) => ({ id: f.properties.occ_id, h: heightOf(f.properties),
    parts: polysOf(f.geometry).map((p) => { const rings = p.map((r) => r.map(toLocal)); return { rings, box: boundsOf(rings.slice(0, 1)) }; }) }));
}

function inside(rings, x, y) {
  let c = false;
  for (const r of rings) for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    if ((r[i][1] > y) !== (r[j][1] > y) && x < ((r[j][0] - r[i][0]) * (y - r[i][1])) / (r[j][1] - r[i][1]) + r[i][0]) c = !c;
  }
  return c;
}
function crosses(rings, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay;
  for (const r of rings) for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const ex = r[i][0] - r[j][0], ey = r[i][1] - r[j][1], d = dx * ey - dy * ex;
    if (d === 0) continue;
    const qx = r[j][0] - ax, qy = r[j][1] - ay, t = (qx * ey - qy * ex) / d, u = (qx * dy - qy * dx) / d;
    if (t >= 0 && t <= 1 && u >= 0 && u <= 1) return true;
  }
  return false;
}

// points inside a polygon geometry on a grid (at most about `max`), as [x, y]
export function gridIn(geometry, toLocal, max = 80, step = 4) {
  const out = [];
  for (const p of polysOf(geometry)) {
    const rings = p.map((r) => r.map(toLocal)), [x0, y0, x1, y1] = boundsOf(rings.slice(0, 1));
    const s = Math.max(step, Math.sqrt(((x1 - x0) * (y1 - y0)) / max));
    for (let x = x0 + s / 2; x < x1; x += s) for (let y = y0 + s / 2; y < y1; y += s) if (inside(rings, x, y)) out.push([x, y]);
  }
  return out;
}

// ids of the buildings hiding at least one of the points [x, y, z] that are in view
export function occluders(cam, points, buildings) {
  const hit = new Set(), [cx, cy, cz] = cam.pos;
  for (const p of points) {
    if (!inView(cam, p)) continue;
    const [px, py, pz] = p;
    for (const b of buildings) {
      if (hit.has(b.id) || pz >= b.h) continue;
      // the stretch of the line of sight below the roof: from t0 to the point
      const t0 = cz > b.h ? (cz - b.h) / (cz - pz) : 0, ax = cx + (px - cx) * t0, ay = cy + (py - cy) * t0;
      const x0 = Math.min(ax, px), x1 = Math.max(ax, px), y0 = Math.min(ay, py), y1 = Math.max(ay, py);
      for (const { rings, box } of b.parts) {
        if (box[0] > x1 || box[2] < x0 || box[1] > y1 || box[3] < y0) continue;
        if (inside(rings, px, py) || crosses(rings, ax, ay, px, py) || inside(rings, ax, ay)) { hit.add(b.id); break; }
      }
    }
  }
  return hit;
}

// ---------- the view corridor of an entered building ----------
// Convex ground area to keep free of tall buildings: from the viewer (as wide as the target there, so that buildings close to the
// viewpoint count) over the target with at least `side` m on both sides to `behind` m past it, widening with the perspective.
export function corridor(cam, target, { side, behind }) {
  const [cx, cy] = cam.pos, n = target.length;
  const mx = target.reduce((s, p) => s + p[0], 0) / n - cx, my = target.reduce((s, p) => s + p[1], 0) / n - cy, d = Math.hypot(mx, my);
  if (d < 1) return hull(target.flatMap(([x, y]) => [[x - side, y - side], [x + side, y - side], [x + side, y + side], [x - side, y + side]])); // from above
  const ux = mx / d, uy = my / d, across = ([x, y]) => (x - cx) * -uy + (y - cy) * ux;
  const lo = Math.min(...target.map(across)) - side, hi = Math.max(...target.map(across)) + side, out = [];
  for (const w of [lo, hi]) out.push([cx - uy * w, cy + ux * w]);
  for (const [x, y] of target) for (const s of [-side, side]) {
    const px = x - uy * s, py = y + ux * s, l = Math.hypot(px - cx, py - cy) || 1, k = 1 + behind / l;
    out.push([px, py], [cx + (px - cx) * k, cy + (py - cy) * k]);
  }
  return hull(out);
}
// ids of the buildings whose footprint touches the convex area
export function buildingsIn(area, buildings) {
  const hit = new Set(), ring = [...area, area[0]], box = boundsOf([area]);
  for (const b of buildings) for (const { rings, box: q } of b.parts) {
    if (q[0] > box[2] || q[2] < box[0] || q[1] > box[3] || q[3] < box[1]) continue;
    if (rings[0].some(([x, y]) => inside([ring], x, y)) || area.some(([x, y]) => inside(rings, x, y))
      || area.some((p, i) => crosses(rings, ...p, ...area[(i + 1) % area.length]))) { hit.add(b.id); break; }
  }
  return hit;
}

// ---------- building labels over the shown floors ----------
// screen position [px, py] of a point, null behind the camera; shift: how far the view centre is from the container's middle
export function toScreen(cam, [x, y, z], { width, height, shift = [0, 0] }) {
  const v = [x - cam.pos[0], y - cam.pos[1], z - cam.pos[2]], dot = (a) => a[0] * v[0] + a[1] * v[1] + a[2] * v[2];
  const d = dot(cam.fwd);
  return d <= 0 ? null : [(width / 2) * (1 + dot(cam.right) / d / cam.tanX) + shift[0], (height / 2) * (1 - dot(cam.up) / d / cam.tanY) + shift[1]];
}
export function hull(points) {
  const p = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (p.length < 3) return p;
  const half = (q) => { const h = []; for (const c of q) {
    while (h.length > 1 && (h.at(-1)[0] - h.at(-2)[0]) * (c[1] - h.at(-2)[1]) <= (h.at(-1)[1] - h.at(-2)[1]) * (c[0] - h.at(-2)[0])) h.pop();
    h.push(c); } h.pop(); return h; };
  return [...half(p), ...half(p.reverse())];
}
// axis-parallel box [x0, y0, x1, y1] against a convex polygon (separating axes)
export function boxHitsHull([x0, y0, x1, y1], h) {
  if (h.length < 3) return false;
  const box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
  const axes = [[1, 0], [0, 1], ...h.map((p, i) => { const q = h[(i + 1) % h.length]; return [q[1] - p[1], p[0] - q[0]]; })];
  return axes.every(([a, b]) => {
    const f = (ps) => { const v = ps.map(([x, y]) => a * x + b * y); return [Math.min(...v), Math.max(...v)]; };
    const [l0, l1] = f(box), [m0, m1] = f(h);
    return l1 >= m0 && m1 >= l0;
  });
}
// size [w, h] in px of a label, a little generous: lines [text, scale] wrapped at maxEm like MapLibre's text-max-width
export function labelSize(lines, size, maxEm = 9) {
  let w = 0, h = 0;
  for (const [text, scale] of lines) {
    let row = 0, rows = 1;
    for (const word of String(text).split(' ')) {
      const l = word.length * 0.6 * scale;
      if (row && row + 0.3 + l > maxEm) { rows += 1; row = l; } else row += (row ? 0.3 : 0) + l;
      w = Math.max(w, row);
    }
    h += rows * 1.2 * scale;
  }
  return [w * size, h * size];
}
// the point deepest inside a polygon geometry (its largest part) on a grid: one stable label anchor per building
export function anchorIn(geometry) {
  const area = (r) => Math.abs(r.reduce((s, p, i) => { const q = r[(i + 1) % r.length]; return s + p[0] * q[1] - q[0] * p[1]; }, 0));
  const rings = polysOf(geometry).reduce((a, b) => (area(a[0]) >= area(b[0]) ? a : b));
  const [x0, y0, x1, y1] = boundsOf(rings.slice(0, 1)), k = Math.cos(rad(y0)), N = 14;
  let best = [(x0 + x1) / 2, (y0 + y1) / 2], bd = -1;
  for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) {
    const x = x0 + ((i + 0.5) * (x1 - x0)) / N, y = y0 + ((j + 0.5) * (y1 - y0)) / N;
    if (!inside(rings, x, y)) continue;
    let d = Infinity;
    for (const r of rings) for (let m = 0; m < r.length - 1; m++) {
      const ax = (r[m][0] - x) * k, ay = r[m][1] - y, ex = (r[m + 1][0] - r[m][0]) * k, ey = r[m + 1][1] - r[m][1];
      const t = Math.max(0, Math.min(1, -(ax * ex + ay * ey) / (ex * ex + ey * ey || 1)));
      d = Math.min(d, Math.hypot(ax + t * ex, ay + t * ey));
    }
    if (d > bd) { bd = d; best = [x, y]; }
  }
  return best;
}
