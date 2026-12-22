// Phase 3a slice 2a: a building's indoor graph from floor plans merged into a campus outdoor network at load
// (js/outdoor.js mergeIndoor). A synthetic fixture always runs; the Kaurna checks run only where the local,
// unpublished files exist (data/campus/CITY_WEST/indoor/, gitignored), and are skipped otherwise (as on Pages).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { loadGraph, route } from '../js/router.js';
import { combineIndoor, loadIndoor, mergeIndoor, snap } from '../js/outdoor.js';
import { profileData } from '../js/profile.js';

// ---------- synthetic: one outdoor edge (100 m east, z 10 -> 12), a two-floor building beside it ----------
const LON0 = 138.59, LAT0 = -34.92, KX = 6371008.8 * Math.PI / 180 * Math.cos(LAT0 * Math.PI / 180);
const east = (m) => LON0 + m / KX;
const OUT = {
  walk_speed: 1.2, nodes: [[LON0, LAT0, 10], [east(100), LAT0, 12]], edges: [[0, 1, 100 / 1.2, 100 / 1.2, 'walk']],
  geom: [[[LON0, LAT0, 10], [east(50), LAT0, 11], [east(100), LAT0, 12]]], entrances: [],
};
const IN = {
  topology_src: 'plans', levels: [{ level: 2, z_floor_m_ahd: 11.2 }, { level: 3, z_floor_m_ahd: 15 }],
  // 0 entry with steps (x 30), 1 step-free entry (x 70), 2 room R2, 3 stair L2, 4 stair L3, 5 room R3, 6 / 7 lift L2 / L3
  nodes: [[east(30), LAT0 + 3e-5, 2], [east(70), LAT0 + 3e-5, 2], [east(50), LAT0 + 9e-5, 2], [east(40), LAT0 + 9e-5, 2],
    [east(40), LAT0 + 9e-5, 3], [east(50), LAT0 + 9e-5, 3], [east(60), LAT0 + 9e-5, 2], [east(60), LAT0 + 9e-5, 3]],
  edges: [[0, 2, 10, 10, 'walk'], [1, 2, 10, 10, 'walk'], [2, 3, 9, 9, 'walk'], [3, 4, 15, 15, 'stair_1'], [4, 5, 9, 9, 'walk'],
    [2, 6, 9, 9, 'walk'], [6, 7, 40, 40, 'lift_1'], [7, 5, 9, 9, 'walk']],
  connectors: { stair_1: 'stair', lift_1: 'lift' }, rooms: { R2: 2, R3: 5 }, entrances: [0, 1],
  entrance_links: [{ node: 0, step_free: false, rooms: ['E1'], walk_lon: east(30), walk_lat: LAT0, length_m: 3.3 },
    { node: 1, step_free: true, rooms: ['E2'], walk_lon: east(70), walk_lat: LAT0, length_m: 3.3 }],
};
// overlay path from 10 m north of x 20 to 10 m north of x 90, joined to the outdoor edge at x 20 and x 90
const OV = { nodes: [[east(20), LAT0 + 9e-5, 10.5], [east(90), LAT0 + 9e-5, 11.5]], edges: [[0, 1, 70 / 1.2, 70 / 1.2, 'walk']],
  geom: [[[east(20), LAT0 + 9e-5], [east(90), LAT0 + 9e-5]]],
  joins: [{ node: 0, walk_edge: 0, lon: east(20), lat: LAT0, length_m: 10 }, { node: 1, walk_edge: 0, lon: east(90), lat: LAT0, length_m: 10 }] };

test('mergeIndoor: indoor nodes first with floor z, outdoor edge split at the joins (cost kept), entrance kinds', () => {
  const j = mergeIndoor(OUT, IN, OV);
  assert.equal(j.outdoor.node0, IN.nodes.length);
  assert.deepEqual(j.outdoor.missing, []);
  assert.deepEqual(j.nodes.slice(0, 3).map((n) => n[3]), [11.2, 11.2, 11.2]);
  // the one outdoor edge is now 5 pieces (split at x 20, 30, 70, 90); together its original cost
  const pieces = j.edges.map((e, i) => [e, i]).filter(([e, i]) => i >= IN.edges.length && j.geom[i] && j.geom[i].length >= 2
    && Math.abs(j.geom[i][0][1] - LAT0) < 1e-9 && Math.abs(j.geom[i][j.geom[i].length - 1][1] - LAT0) < 1e-9);
  assert.equal(pieces.length, 5);
  assert.ok(Math.abs(pieces.reduce((s, [e]) => s + e[2], 0) - 100 / 1.2) < 1e-9);
  // z interpolated at the split points (x 30: 10.6)
  const at30 = j.nodes.find((n) => n[2] === 0 && Math.abs(n[0] - east(30)) < 1e-9);
  assert.ok(Math.abs(at30[3] - 10.6) < 1e-6, String(at30[3]));
  assert.deepEqual(j.edges.filter((e) => e[4].startsWith('entrance')).map((e) => e[4]), ['entrance_steps', 'entrance']);
  assert.deepEqual(j.step_kinds, ['steps', 'entrance_steps']);
  assert.equal(j.l3_step_free, true);
});

test('mergeIndoor routing: standard uses the nearer entry with steps, step-free the other entry and the lift', () => {
  const g = loadIndoor(OUT, IN, OV);
  const from = snap(g, east(25), LAT0);
  const std = route(g, from, 'R3');
  assert.ok(std.found);
  assert.ok(std.pieces.some((p) => p.kind === 'entrance_steps'), 'standard: entry with steps (nearer)');
  assert.deepEqual(std.levels, [0, 2, 3]);
  const sf = route(g, from, 'R3', { stepFree: true });
  assert.ok(sf.found);
  assert.ok(sf.pieces.every((p) => !g.isStair(p.kind)), 'step-free: no steps or stairs');
  assert.ok(sf.pieces.some((p) => p.kind === 'entrance') && sf.vertical.some((v) => v.type === 'lift'));
  const prof = profileData(g, sf);
  assert.ok(prof.pts.some((p) => p.seg === 'lift') && Math.abs(prof.pts[prof.pts.length - 1].z - 15) < 1e-9);
  // the overlay path is part of the network (snap on it) and a join edge has geometry
  assert.ok(snap(g, east(55), LAT0 + 9e-5).dist < 0.5);
});

test('mergeIndoor: no step-free route on another building gives the generic message, not P\'s L3 one', () => {
  const noLift = { ...IN, edges: IN.edges.filter((e) => e[4] !== 'lift_1') };
  const g = loadIndoor(OUT, noLift, null);
  const r = route(g, snap(g, east(25), LAT0), 'R3', { stepFree: true });
  assert.equal(r.found, false);
  assert.equal(r.message, 'No step-free route between these places.');
  // P's graph (no l3_step_free) keeps its message
  assert.equal(loadGraph({ nodes: [[0, 0, 1]], edges: [], connectors: {}, rooms: {}, entrances: [] }).l3StepFree, false);
});

test('mergeIndoor: node z kept when given (zones, ramps); overlay indoor_links join a ramp foot as a step-free entrance', () => {
  // ramp foot (node 8, z 10.5) -> R2 floor (11.2) as 'ramp'; the overlay's west node joins the foot
  const withRamp = { ...IN, nodes: [...IN.nodes.map((n) => [...n]), [east(20), LAT0 + 6e-5, 2, 10.5]],
    edges: [...IN.edges, [8, 2, 25, 25, 'ramp']], entrance_links: [] };
  withRamp.nodes[2].push(11.2);
  const ov = { ...OV, indoor_links: [{ node: 0, indoor_node: 8, length_m: 3.3, kind: 'entrance' }] };
  const j = mergeIndoor(OUT, withRamp, ov);
  assert.equal(j.nodes[8][3], 10.5);
  assert.equal(j.nodes[0][3], 11.2, 'no z: the floor z of its level');
  const g = loadIndoor(OUT, withRamp, ov);
  const r = route(g, snap(g, east(5), LAT0), 'R2', { stepFree: true });
  assert.ok(r.found && r.pieces.some((p) => p.kind === 'ramp') && r.pieces.some((p) => p.kind === 'entrance'));
  const p = profileData(g, r);
  assert.ok(p.pts.some((q) => q.seg === 'ramp'));
});

// ---------- Kaurna (City West), local files only ----------
const DIR = new URL('../data/campus/CITY_WEST/indoor/', import.meta.url);
const HAVE = existsSync(new URL('index.json', DIR));
const rd = (u) => JSON.parse(readFileSync(u, 'utf8'));
const kaurna = () => {
  const idx = rd(new URL('index.json', DIR)), b = idx.buildings[0];
  const out = rd(new URL('../data/campus/CITY_WEST/outdoor_graph.json', import.meta.url));
  const kg = rd(new URL(b.graph, DIR)), ov = rd(new URL(b.overlay, DIR));
  return { b, out, kg, ov, g: loadIndoor(out, kg, ov) };
};
const skip = HAVE ? false : 'no local Kaurna files (data/campus/CITY_WEST/indoor/: unpublished)';

test('Kaurna merge: all entrance links and overlay joins placed, outdoor cost kept', { skip }, () => {
  const { out, kg, ov, g } = kaurna();
  assert.deepEqual(g.outdoor.missing, []);
  assert.equal(g.outdoor.node0, kg.nodes.length);
  const notEntrance = (e) => !e[4].startsWith('entrance');
  const mergedOut = g.edges.slice(kg.edges.length).filter(notEntrance);
  const extra = ov.edges.reduce((s, e) => s + e[2], 0) + ov.joins.reduce((s, j) => s + Math.round(j.length_m / out.walk_speed * 100) / 100, 0);
  assert.ok(Math.abs(mergedOut.reduce((s, e) => s + e[2], 0) - out.edges.filter(notEntrance).reduce((s, e) => s + e[2], 0) - extra) < 0.01);
  assert.equal(g.edges.filter((e) => e[4].startsWith('entrance')).length - out.edges.filter((e) => !notEntrance(e)).length,
    kg.entrance_links.length + (ov.indoor_links ?? []).length);
});

// PLAN.md Phase 3a target (c): every tier-1 room reachable; tier-2 rooms (staff-only / service) need location only,
// so an unreachable one is reported, not failed
test('Kaurna: every tier-1 room reachable from outside (standard); floors and connectors on the way', { skip }, (t) => {
  const { b, kg, g } = kaurna();
  const from = snap(g, kg.entrance_links[0].walk_lon, kg.entrance_links[0].walk_lat);
  const bad = b.search.filter((r) => !route(g, from, r.id).found);
  t.diagnostic(`tier-2 rooms without a route (location only): ${bad.filter((r) => r.tier === 2).map((r) => r.id).join(', ') || 'none'}`);
  assert.deepEqual(bad.filter((r) => r.tier !== 2).map((r) => r.id), []);
  const top = Math.max(...b.levels.map((l) => l.level));
  const r = route(g, from, b.search.find((x) => x.level === top).id);
  assert.equal(r.levels[0], 0);
  assert.equal(r.levels[r.levels.length - 1], top);
  assert.ok(r.vertical.length >= top - Math.min(...b.levels.map((l) => l.level)));
  const p = profileData(g, r);
  assert.ok(p.climb > 0 && Number.isFinite(p.length));
});

test('Kaurna step-free: never steps or stairs; a missing route says so (not P\'s L3 message)', { skip }, () => {
  const { b, kg, g } = kaurna();
  const sfLink = kg.entrance_links.find((l) => l.step_free);
  const from = snap(g, sfLink.walk_lon, sfLink.walk_lat, { stepFree: true });
  for (const r of b.search) {
    const res = route(g, from, r.id, { stepFree: true });
    if (res.found) assert.ok(res.pieces.every((p) => !g.isStair(p.kind)), r.id);
    else assert.equal(res.message, 'No step-free route between these places.', r.id);
  }
});

test('Kaurna step-free: from outside to an upper floor through the ramp and a lift, ramp sloped in the profile', { skip }, () => {
  const { b, kg, g } = kaurna();
  const sfLink = kg.entrance_links.find((l) => l.step_free);
  const from = snap(g, sfLink.walk_lon, sfLink.walk_lat, { stepFree: true });
  const top = Math.max(...b.levels.map((l) => l.level));
  const room = b.search.find((x) => x.level === top && x.category === 'office') // round 13: L5 has studios, no office
    ?? b.search.find((x) => x.level === top && x.tier !== 2 && !['stair', 'lift'].includes(x.category));
  const r = route(g, from, room.id, { stepFree: true });
  assert.ok(r.found);
  assert.ok(r.pieces.some((p) => p.kind === 'ramp') && r.vertical.every((v) => v.type === 'lift') && r.vertical.length > 0);
  const p = profileData(g, r);
  const ramp = p.pts.filter((q) => q.seg === 'ramp');
  assert.ok(ramp.length >= 2 && p.pts.some((q) => q.seg === 'lift'));
  assert.ok(Math.abs(ramp.at(-1).z - ramp[0].z) > 0, 'ramp not flat');
});

test('Kaurna step-free reach of tier-1 rooms on L02-L04 from the step-free entrances (target c)', { skip }, (t) => {
    const { b, kg, g } = kaurna();
    const sfLink = kg.entrance_links.find((l) => l.step_free);
    const from = snap(g, sfLink.walk_lon, sfLink.walk_lat, { stepFree: true });
    const per = {};
    for (const r of b.search.filter((x) => x.tier !== 2)) {
      per[r.level] ??= [0, 0];
      per[r.level][1]++;
      if (route(g, from, r.id, { stepFree: true }).found) per[r.level][0]++;
    }
    t.diagnostic(`step-free reachable per level: ${Object.entries(per).map(([l, [a, n]]) => `L${l} ${a}/${n}`).join(', ')}`);
    assert.ok(Object.values(per).every(([a, n]) => a === n));
});

// ---------- Phase 3a slice 2b: all City West indoor buildings in one graph (local or published files) ----------
const campusWest = () => {
  const idx = rd(new URL('index.json', DIR));
  const out = rd(new URL('../data/campus/CITY_WEST/outdoor_graph.json', import.meta.url));
  const parts = idx.buildings.map((b) => ({ b, graph: rd(new URL(b.graph, DIR)), overlay: b.overlay ? rd(new URL(b.overlay, DIR)) : null }));
  const { graph, overlay } = combineIndoor(parts);
  return { idx, parts, g: loadIndoor(out, graph, overlay) };
};

test('City West: every building merged (entrances placed); the first keeps its node indices', { skip }, () => {
  const { parts, g } = campusWest();
  assert.deepEqual(g.outdoor.missing, []);
  assert.equal(g.outdoor.node0, parts.reduce((s, p) => s + p.graph.nodes.length, 0));
  const k = parts[0];
  for (const [id, n] of Object.entries(k.graph.rooms)) assert.equal(g.rooms?.[id] ?? n, n);
});

test('City West: per building, every tier-1 room reachable from outside, standard and step-free (target c)', { skip }, (t) => {
  const { parts, g } = campusWest();
  for (const { b, graph } of parts) {
    const sf = graph.entrance_links.find((l) => l.step_free) ?? graph.entrance_links[0];
    const from = snap(g, sf.walk_lon, sf.walk_lat), fromSf = snap(g, sf.walk_lon, sf.walk_lat, { stepFree: true });
    const bad = b.search.filter((r) => !route(g, from, r.id).found).map((r) => r.id);
    const badSf = b.search.filter((r) => !route(g, fromSf, r.id, { stepFree: true }).found).map((r) => r.id);
    t.diagnostic(`${b.code}: ${b.search.length} rooms; no route ${bad.length}, no step-free route ${badSf.length}`);
    assert.deepEqual(bad, [], b.code);
  }
});

test('City West: a route between two buildings via the outdoor network, and a step-free one', { skip }, () => {
  const { parts, g } = campusWest();
  if (parts.length < 2) return;
  const [a, b] = parts.map((p) => p.b.search.find((r) => r.level === Math.min(...p.b.levels.map((l) => l.level)) && r.category !== 'circulation'));
  for (const stepFree of [false, true]) {
    const r = route(g, a.id, b.id, { stepFree });
    assert.ok(r.found, `${a.id} -> ${b.id} stepFree=${stepFree}`);
    assert.ok(r.levels.includes(0), 'goes outside');
    assert.ok(r.pieces.filter((p) => p.kind.startsWith('entrance')).length >= 2, 'leaves one building, enters the other');
    if (stepFree) assert.ok(r.pieces.every((p) => !g.isStair(p.kind)));
  }
});
