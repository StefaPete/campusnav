// Round 16: the camera window's geometry, without DOM or WebGL (tests/walk.test.mjs): where the walker is on the route and which way
// they look (poseAt), the route place nearest to a GPS fix (nearestAlong), the panorama to show (panoFor), the step being walked (stepAt).

// profile points (js/profile.js) as local metres of a scan's frame, with the floor (level 0: outdoors)
export function walkLine(prof, frame) {
  return prof.pts.map((p) => ({ d: p.d, level: p.level ?? 0, seg: p.seg, lon: p.lon, lat: p.lat,
    x: (p.lon - frame.anchor[0]) * frame.kx, y: (p.lat - frame.anchor[1]) * frame.ky }));
}

// index of the line's stretch (k-1 -> k) that holds distance d
function stretch(line, d) {
  let lo = 1, hi = line.length - 1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (line[m].d < d) lo = m + 1; else hi = m; }
  return lo;
}
export function pointAt(line, d) {
  const k = stretch(line, Math.min(Math.max(d, 0), line[line.length - 1].d)), a = line[k - 1], b = line[k];
  const u = b.d > a.d ? Math.min(1, Math.max(0, (d - a.d) / (b.d - a.d))) : 1;
  return { x: a.x + u * (b.x - a.x), y: a.y + u * (b.y - a.y), lon: a.lon + u * (b.lon - a.lon), lat: a.lat + u * (b.lat - a.lat),
    level: u < 0.5 ? a.level : b.level, seg: b.seg };
}

// stairs or a lift between two places of the route; a door to outside (level 0) is no change of floor: one walks and looks straight through
export const apart = (a, b) => a.level !== b.level && a.level > 0 && b.level > 0;

// where the walk on this floor ends (stairs, lift, destination), if at most maxM ahead of distance d, else null
export function floorEnd(line, d, maxM = 2.5) {
  for (let k = 1; k < line.length; k++) {
    const change = apart(line[k - 1], line[k]) && d - line[k - 1].d <= line[k].d - d; // on the second half of the stairs: already up
    if (line[k].d < d - 1e-6 || (!change && k < line.length - 1)) continue;
    const end = change ? line[k - 1] : line[k];
    return end.d - d <= maxM ? end : null;
  }
  return null;
}

// place and view direction (degrees clockwise from north) at distance d: the way ahead, near parts count more, so the view
// starts to turn shortly before a corner; only as far as the same floor goes. At the end: the way walked last.
const AHEAD = [0.8, 1.6, 2.4, 3.2];
export function poseAt(line, d) {
  const p = pointAt(line, d), len = line[line.length - 1].d;
  let vx = 0, vy = 0;
  const add = (q, w) => { const x = q.x - p.x, y = q.y - p.y, h = Math.hypot(x, y); if (h > 0.05) { vx += (w * x) / h; vy += (w * y) / h; } };
  for (const [i, a] of AHEAD.entries()) {
    if (d + a > len) break;
    const q = pointAt(line, d + a);
    if (apart(p, q)) break;
    add(q, 1 / (i + 1));
  }
  if (Math.hypot(vx, vy) < 0.05) for (const b of [0.6, 1.5, 3]) {
    if (d < b) break;
    const q = pointAt(line, d - b);
    if (apart(p, q)) break;
    add({ x: 2 * p.x - q.x, y: 2 * p.y - q.y }, 1);
  }
  return { ...p, d, heading: vx || vy ? (Math.atan2(vx, vy) * 180 / Math.PI + 360) % 360 : null };
}

// route place nearest to (x, y): {d, off}. Where the route passes twice (two floors, there and back) the place closest to the
// last known distance wins among those almost as near.
export function nearestAlong(line, x, y, last = null) {
  const all = [];
  for (let k = 1; k < line.length; k++) {
    const a = line[k - 1], b = line[k], dx = b.x - a.x, dy = b.y - a.y, L = dx * dx + dy * dy;
    const u = L ? Math.min(1, Math.max(0, ((x - a.x) * dx + (y - a.y) * dy) / L)) : 0;
    all.push({ d: a.d + u * (b.d - a.d), off: Math.hypot(a.x + u * dx - x, a.y + u * dy - y) });
  }
  const min = Math.min(...all.map((c) => c.off));
  const near = all.filter((c) => c.off <= min + (last === null ? 0 : 4));
  return near.reduce((m, c) => (last === null ? c.off < m.off : Math.abs(c.d - last) < Math.abs(m.d - last)) ? c : m);
}

// is a place at eye height in front of the surfaces around a panorama? (p.s: free distance in dm per direction)
export function sees(p, at) {
  const dx = at.x - p.x, dy = at.y - p.y, r = Math.hypot(dx, dy), n = p.s?.length;
  return !n || r < 0.3 || p.s[Math.floor(((Math.atan2(dx, dy) / (2 * Math.PI) + 1) % 1) * n) % n] / 10 > r - 0.1;
}

// how far from the route a picture may stand: outdoors everything is farther away, so more
const reach = (pose) => (pose.level === 0 ? 6 : 3.5);
// the panoramas to draw at a pose, best first: near, in view of it, rather behind than ahead (walking forward towards the picture's
// surfaces looks right; from ahead, what is in between is missing), and taken looking the same way (p.h: behind the photographer the
// scanner itself hid the view, that part comes from other photos)
export function panosFor(panos, pose, { maxM = reach(pose), most = 3 } = {}) {
  const h = ((pose.heading ?? 0) * Math.PI) / 180, fx = Math.sin(h), fy = Math.cos(h);
  return panos.map((p) => {
    const dx = p.x - pose.x, dy = p.y - pose.y, r = Math.hypot(dx, dy);
    const back = p.h === undefined ? 0 : (1 - Math.cos((p.h * Math.PI) / 180 - h)) / 2;
    return { p, r, cost: r + Math.max(0, dx * fx + dy * fy) * 0.35 + back * 1.8 };
  }).filter((c) => c.r <= maxM).sort((a, b) => a.cost - b.cost).filter((c) => sees(c.p, pose)).slice(0, most);
}

// where the camera stands: the walker's place drawn to the line of panoramas, i.e. to the middle of the corridor (routes hug walls and
// doors); a weighted mean of the panoramas in view, so it moves evenly with the walker
export function cameraAt(panos, pose) {
  let x = 0, y = 0, z = 0, w = 0;
  const soft = pose.level === 0 ? 2.2 : 1.25;
  for (const { p, r } of panosFor(panos, pose, { maxM: reach(pose) + 0.5, most: 8 })) { const k = Math.exp(-((r / soft) ** 2)); x += k * p.x; y += k * p.y; z += k * p.z; w += k; }
  return w ? { ...pose, x: x / w, y: y / w, z: z / w } : pose;
}

// next distance from d on (dir 1) or back (dir -1), at most maxM away, with a panorama to show, or null
export function nextScanned(line, levels, d, dir = 1, maxM = Infinity) {
  const len = line[line.length - 1].d;
  for (let q = d; q >= 0 && q <= len && Math.abs(q - d) <= maxM; q += dir * 0.5) {
    const p = pointAt(line, q);
    if (panosFor(levels[p.level]?.panos ?? [], { ...p, heading: 0 }, { most: 1 }).length) return q;
  }
  return null;
}

// the place whose picture stands for distance d: itself, or in a room without scan (start, destination, a shortcut) the nearest
// scanned place on the route within HOLD_M (the door), or null
export const HOLD_M = 7;
export function shownAt(line, levels, d) {
  if (nextScanned(line, levels, d, 1, 0) !== null) return d;
  if (pointAt(line, d).level === 0) return null; // outdoors
  const a = nextScanned(line, levels, d, 1, HOLD_M), b = nextScanned(line, levels, d, -1, HOLD_M);
  return a === null ? b : b === null || a - d < d - b ? a : b;
}

// route steps with the distance at which each begins, and the one being walked at d with the metres left in it
export function stepStarts(steps, length) {
  const sum = steps.reduce((s, x) => s + (x.metres || 0), 0) || 1;
  let at = 0;
  return steps.map((s) => { const start = at * length / sum; at += s.metres || 0; return { ...s, start, end: at * length / sum }; });
}
export function stepAt(starts, d, level) {
  let i = 0;
  starts.forEach((s, k) => { if (s.metres > 0 && s.start <= d + 0.3) i = k; });
  const next = starts[i + 1];
  if (next && !next.metres && starts[i].end - d < 1.5) i += 1; // lift, stairs, arrival: shown when reached
  return { index: i, step: starts[i], left: Math.max(0, starts[i].end - d), level };
}
