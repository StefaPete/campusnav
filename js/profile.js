// Phase 2f: elevation profile of a route (x: distance along it in m, y: elevation in m AHD) as own SVG.
// Outdoor z from the edge geometry, indoor z = ground_m + z_floor, stairs a ramp over the stair edge,
// lift a vertical step (no horizontal distance).
import { cutLine, edgeLine } from './router.js';

const piece = (g, p) => cutLine(g, edgeLine(g, p.edge), p.a, p.b);

const SEG_KIND = (g, kind, level) => (g.connectors[kind] === 'lift' ? 'lift'
  : g.isStair(kind) ? 'stairs' : kind === 'ramp' ? 'ramp' : level > 0 ? 'indoor' : 'outdoor');

// [{d, z, lon, lat, seg, level, edge}] along the route pieces (seg of the stretch ending at the point), climb / descent
// (sums of the positive / negative z deltas), length
export function profileData(g, r) {
  const pts = [];
  let d = 0;
  for (const p of r.pieces) {
    const coords = piece(g, p);
    const seg = SEG_KIND(g, p.kind, Math.max(coords[0][2], coords[coords.length - 1][2]));
    coords.forEach((c, k) => {
      const last = pts[pts.length - 1];
      if (last && k === 0 && last.lon === c[0] && last.lat === c[1] && last.z === c[3]) return;
      if (last) d += seg === 'lift' ? 0 : Math.hypot((c[0] - last.lon) * g.kx, (c[1] - last.lat) * g.ky);
      pts.push({ d, z: c[3], lon: c[0], lat: c[1], seg: last ? seg : 'start', level: c[2], edge: p.edge });
    });
  }
  let climb = 0, descent = 0;
  for (let k = 1; k < pts.length; k++) {
    const dz = pts[k].z - pts[k - 1].z;
    if (dz > 0) climb += dz; else descent -= dz;
  }
  return { pts, climb, descent, length: d };
}

const COLOURS = { outdoor: '#5a8f4e', indoor: '#c2185b', stairs: '#e08a00', lift: '#1a73e8', ramp: '#7b1fa2' };
export const PROFILE_KINDS = COLOURS;

// draw into an <svg> (viewBox width x height); onHover(point | null) on pointer move / leave; onPick(distance) on press and drag
// (Round 16: the camera window's position). Returns setAt(distance | null): the cursor stays there.
export function renderProfile(svg, prof, { width = 320, height = 120, onHover, onPick } = {}) {
  const pad = { l: 34, r: 8, t: 8, b: 20 };
  const zs = prof.pts.map((p) => p.z);
  let lo = Math.min(...zs), hi = Math.max(...zs);
  if (hi - lo < 5) { const m = (hi + lo) / 2; lo = m - 2.5; hi = m + 2.5; } // minimum y range 5 m
  const W = Math.max(1, prof.length);
  const X = (d) => pad.l + (d / W) * (width - pad.l - pad.r);
  const Y = (z) => pad.t + (1 - (z - lo) / (hi - lo)) * (height - pad.t - pad.b);
  const segs = [];
  for (let k = 1; k < prof.pts.length; k++) {
    const a = prof.pts[k - 1], b = prof.pts[k], s = b.seg;
    const last = segs[segs.length - 1];
    if (last && last.seg === s) last.pts.push(b); else segs.push({ seg: s, pts: [a, b] });
  }
  const area = `M${X(0)},${Y(lo)} ${prof.pts.map((p) => `L${X(p.d).toFixed(1)},${Y(p.z).toFixed(1)}`).join(' ')} L${X(W)},${Y(lo)} Z`;
  const ticks = [lo, (lo + hi) / 2, hi];
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.innerHTML = `<path d="${area}" fill="#eef1ec"/>
    ${segs.map((s) => `<polyline class="seg ${s.seg}" fill="none" stroke="${COLOURS[s.seg]}" stroke-width="${s.seg === 'outdoor' || s.seg === 'indoor' ? 2 : 3.5}"
      points="${s.pts.map((p) => `${X(p.d).toFixed(1)},${Y(p.z).toFixed(1)}`).join(' ')}"/>`).join('')}
    ${ticks.map((z) => `<text x="${pad.l - 4}" y="${Y(z) + 3}" text-anchor="end">${z.toFixed(z % 1 ? 1 : 0)}</text>`).join('')}
    <text x="${pad.l}" y="${height - 5}">0 m</text><text x="${width - pad.r}" y="${height - 5}" text-anchor="end">${Math.round(W)} m</text>
    <line class="cursor" x1="0" x2="0" y1="${pad.t}" y2="${height - pad.b}" stroke="#222" stroke-width="1" visibility="hidden"/>
    <rect class="hit" x="${pad.l}" y="0" width="${width - pad.l - pad.r}" height="${height}" fill="transparent"/>`;
  const cursor = svg.querySelector('.cursor');
  const at = (ev) => {
    const r = svg.getBoundingClientRect();
    const d = ((ev.clientX - r.left) / r.width * width - pad.l) / (width - pad.l - pad.r) * W;
    let best = prof.pts[0];
    for (const p of prof.pts) if (Math.abs(p.d - d) < Math.abs(best.d - d)) best = p;
    return best;
  };
  const line = (d) => { cursor.setAttribute('x1', X(d)); cursor.setAttribute('x2', X(d)); cursor.setAttribute('visibility', 'visible'); };
  let held = null; // set by setAt
  const move = (ev) => {
    if (onPick && ev.buttons) {
      const r = svg.getBoundingClientRect();
      onPick(Math.min(prof.length, Math.max(0, ((ev.clientX - r.left) / r.width * width - pad.l) / (width - pad.l - pad.r) * W)));
      return;
    }
    const p = at(ev);
    line(p.d);
    onHover?.(p);
  };
  const hit = svg.querySelector('.hit');
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { if (held === null) cursor.setAttribute('visibility', 'hidden'); else line(held); onHover?.(null); });
  const setAt = (d) => { held = d; if (d === null) cursor.setAttribute('visibility', 'hidden'); else line(d); };
  return { X, Y, lo, hi, setAt };
}
