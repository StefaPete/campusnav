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
  g.edges.forEach(([s, t, , , k]) => { if (k.startsWith('entrance')) { conn.add(s); conn.add(t); } });
  for (const e of g.entrances) assert.ok(conn.has(e), `entrance node ${e}`);
});

test('an entrance with a step (P north-east) is used, but never step-free', () => {
  const door = g.edges.findIndex((e) => e[4] === 'entrance_steps'), from = snap(g, 138.6190213, -34.80846);
  assert.ok(route(g, from, 'L1-P1-33').pieces.some((p) => p.edge === door));
  const sf = route(g, from, 'L1-P1-33', { stepFree: true });
  assert.ok(sf.found && !sf.pieces.some((p) => p.edge === door));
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

// ---------- Phase 2h: outdoor-only campuses (City East until its floor plans arrive) ----------
// synthetic network: a square A-B-C-D with steps on D-A, an OSM entrance edge at C
const SYN = {
  walk_speed: 1.2,
  nodes: [[138.6, -34.92, 30], [138.601, -34.92, 31], [138.601, -34.919, 33], [138.6, -34.919, 34], [138.6012, -34.919, 33]],
  edges: [[0, 1, 76, 76, 'walk'], [1, 2, 93, 93, 'walk'], [2, 3, 76, 76, 'walk'], [3, 0, 93, 93, 'steps'], [2, 4, 15, 15, 'entrance']],
  entrances: [{ osm_id: 1, node: 4, length_m: 18, lon: 138.6012, lat: -34.919 }],
};
SYN.geom = SYN.edges.map(([a, b]) => [SYN.nodes[a], SYN.nodes[b]]);

test('outdoor-only graph: level 0 with z, no rooms or connectors, entrances kept', async () => {
  const { outdoorGraph } = await import('../js/outdoor.js');
  const h = outdoorGraph(SYN);
  assert.equal(h.n, 5);
  assert.ok([...h.level].every((l) => l === 0) && [...h.z].every(Number.isFinite));
  assert.deepEqual([h.rooms, h.connectors, h.outdoor.node0, h.outdoor.entrances.length], [{}, {}, 0, 1]);
  assert.equal(route(h, 'L1-P1-10', 0).found, false, 'room ids are unknown');
});

test('outdoor-only graph: point to point, step-free avoids steps, profile is all outdoor', async () => {
  const { outdoorGraph } = await import('../js/outdoor.js');
  const h = outdoorGraph(SYN);
  const a = snap(h, 138.6, -34.9195), b = snap(h, 138.6005, -34.9190); // on the steps D-A, on C-D
  assert.ok(a && b);
  const r = route(h, a, b);
  assert.ok(r.found && r.levels.join() === '0' && r.pieces.some((p) => p.kind === 'steps'));
  const af = snap(h, 138.6, -34.9195, { stepFree: true, maxM: 100 });
  assert.notEqual(h.edges[af.edge][4], 'steps');
  const sf = route(h, af, b, { stepFree: true });
  assert.ok(sf.found && sf.pieces.every((p) => !h.isStair(p.kind)));
  const p = profileData(h, sf);
  assert.ok(p.pts.slice(1).every((q) => q.seg === 'outdoor'), p.pts.map((q) => q.seg).join());
  const toEnt = route(h, a, h.outdoor.entrances[0].node);
  assert.ok(toEnt.found && toEnt.pieces.at(-1).kind === 'entrance' && toEnt.levels.join() === '0',
    'an OSM building entrance stays outdoors (level 0 at both ends), not a P door');
});

test('outdoor-only campuses in campuses.json: one component, routes across the campus, step-free never uses steps', async () => {
  const { outdoorGraph } = await import('../js/outdoor.js');
  const cs = json('../data/campuses.json').campuses.filter((c) => c.outdoor_routing && c.outdoor_graph && !c.pilot);
  for (const c of cs) {
    const h = outdoorGraph(json(`../data/${c.outdoor_graph}`));
    const seen = new Uint8Array(h.n), q = [0];
    seen[0] = 1;
    while (q.length) {
      const u = q.pop();
      for (let i = h.start[u]; i < h.start[u + 1]; i++) if (!seen[h.to[i]]) { seen[h.to[i]] = 1; q.push(h.to[i]); }
    }
    assert.equal(seen.reduce((x, y) => x + y, 0), h.n, `${c.id}: one component`);
    const [w, s, e, n] = c.aoi_bbox;
    const sw = snap(h, w, s, { maxM: 1e5 }), ne = snap(h, e, n, { maxM: 1e5 });
    for (const stepFree of [false, true]) {
      const r = route(h, snap(h, sw.lon, sw.lat, { stepFree }), snap(h, ne.lon, ne.lat, { stepFree }), { stepFree });
      assert.ok(r.found, `${c.id} across the campus, stepFree ${stepFree}`);
      if (stepFree) assert.ok(r.pieces.every((p) => !h.isStair(p.kind)));
      const p = profileData(h, r);
      assert.ok(p.pts.every((x) => Number.isFinite(x.z)) && p.length > 0);
    }
  }
});
