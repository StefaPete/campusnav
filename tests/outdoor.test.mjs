// Phase 2f: merged indoor + outdoor graph (Mawson Lakes), snapping, step-free, profile totals, fixtures.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { route } from '../js/router.js';
import { snap } from '../js/outdoor.js';
import { profileData } from '../js/profile.js';
import { mergedGraph, snapshot, FIXTURES, place } from './route_snapshot_outdoor.mjs';
import { snapshot as indoorSnapshot } from './route_snapshot.mjs';

const g = mergedGraph();
const json = (p) => JSON.parse(readFileSync(new URL(p, import.meta.url), 'utf8'));

test('every P entrance has a connector to the outdoor network', () => {
  assert.deepEqual(g.outdoor.missing, []);
  const conn = new Set();
  g.edges.forEach(([s, t, , , k]) => { if (k === 'entrance') { conn.add(s); conn.add(t); } });
  for (const e of g.entrances) assert.ok(conn.has(e), `entrance node ${e}`);
});

test('merged graph is connected (all indoor and outdoor nodes)', () => {
  const seen = new Uint8Array(g.n), q = [g.outdoor.node0];
  seen[q[0]] = 1;
  while (q.length) {
    const u = q.pop();
    for (let i = g.start[u]; i < g.start[u + 1]; i++) if (!seen[g.to[i]]) { seen[g.to[i]] = 1; q.push(g.to[i]); }
  }
  assert.equal(seen.reduce((a, b) => a + b, 0), g.n);
});

test('indoor fixture routes are unchanged in the merged graph', () => {
  assert.deepEqual(indoorSnapshot(g), json('./route_snapshot.json'));
});

test('outdoor fixture routes match tests/route_snapshot_outdoor.json', () => {
  assert.deepEqual(snapshot(g), json('./route_snapshot_outdoor.json'));
});

test('step-free routes never use steps or stairs', () => {
  for (const [from, to, stepFree] of FIXTURES.filter((f) => f[2])) {
    const r = route(g, place(g, from, true), place(g, to, true), { stepFree });
    if (r.found) assert.ok(r.pieces.every((p) => !g.isStair(p.kind)), JSON.stringify([from, to]));
  }
  const top = snap(g, 138.61408, -34.8045), foot = snap(g, 138.61403, -34.80466);
  assert.ok(route(g, top, foot).pieces.some((p) => p.kind === 'steps'), 'standard route uses the steps');
  assert.ok(!route(g, top, foot, { stepFree: true }).pieces.some((p) => p.kind === 'steps'));
});

test('snapping: nearest edge within 50 m, else null; step-free skips steps edges', () => {
  const e = g.outdoor.edge0 + 10, geo = g.geom[e], k = geo.length >> 1;
  const [x, y] = geo[k];
  const on = snap(g, x, y);
  assert.ok(on && on.dist < 0.01 && on.t >= 0 && on.t <= 1);
  const off = snap(g, x + 10 / g.kx, y); // 10 m east
  assert.ok(off && off.dist <= 10 + 1e-6);
  assert.equal(snap(g, x + 2000 / g.kx, y), null);
  const steps = g.edges.findIndex((ed) => ed[4] === 'steps');
  const [sx, sy] = g.geom[steps][0];
  assert.notEqual(g.edges[snap(g, sx, sy, { stepFree: true }).edge][4], 'steps');
});

test('profile totals equal the sums of the z deltas along the route', () => {
  for (const [from, to, stepFree] of FIXTURES) {
    const r = route(g, place(g, from, stepFree), place(g, to, stepFree), { stepFree });
    if (!r.found) continue;
    const p = profileData(g, r);
    let up = 0, down = 0;
    for (let i = 1; i < r.coords.length; i++) {
      const dz = r.coords[i][3] - r.coords[i - 1][3];
      if (dz > 0) up += dz; else down -= dz;
    }
    assert.ok(Math.abs(p.climb - up) < 1e-6 && Math.abs(p.descent - down) < 1e-6, JSON.stringify([from, to, p.climb, up]));
    assert.ok(p.pts.every((q) => Number.isFinite(q.z)));
  }
});

test('lift is a vertical step in the profile, stairs a ramp', () => {
  const r = route(g, place(g, [138.6205, -34.808], true), 'L2-P2-28', { stepFree: true });
  const p = profileData(g, r);
  const lift = p.pts.filter((q, i) => q.seg === 'lift' && i > 0);
  assert.ok(lift.length && lift.every((q) => q.d === p.pts[p.pts.indexOf(q) - 1].d));
  const s = route(g, place(g, [138.6205, -34.808], false), 'L2-P2-28');
  const ps = profileData(g, s);
  const st = ps.pts.filter((q) => q.seg === 'stairs');
  assert.ok(st.length && st.every((q) => q.d > ps.pts[ps.pts.indexOf(q) - 1].d));
});
