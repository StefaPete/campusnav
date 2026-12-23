// Fixture routes over the built data/graph.json (run scripts/build_data.py first).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadGraph, route, NO_STEP_FREE_L3, PASS_ROOM_S } from '../js/router.js';

const graph = loadGraph(JSON.parse(readFileSync(new URL('../data/graph.json', import.meta.url), 'utf8')));

function timed(from, to, opts) {
  const t0 = performance.now();
  const r = route(graph, from, to, opts);
  const ms = performance.now() - t0;
  assert.ok(ms < 50, `${from} -> ${to} took ${ms.toFixed(1)} ms`);
  return r;
}
const vias = (r) => r.vertical.map((v) => v.via);

test('P1-10 -> P2-28 (standard) goes from L1 to L2', () => {
  const r = timed('L1-P1-10', 'L2-P2-28');
  assert.ok(r.found);
  assert.deepEqual(r.levels, [1, 2]);
  assert.ok(r.seconds > 0);
});

test('P1-52 -> P3-03 (standard) uses the central stair', () => {
  const r = timed('L1-P1-52', 'L3-P3-03');
  assert.ok(r.found);
  assert.deepEqual(r.levels, [1, 2, 3]);
  assert.ok(vias(r).includes('stair_central'), vias(r).join(', '));
});

test('P1-14 -> P2-41 (step_free) uses the lift', () => {
  const r = timed('L1-P1-14', 'L2-P2-41', { stepFree: true });
  assert.ok(r.found);
  assert.deepEqual(vias(r), ['lift']);
});

test('P1-10 -> P3-03 (step_free) reports no step-free route', () => {
  const r = timed('L1-P1-10', 'L3-P3-03', { stepFree: true });
  assert.equal(r.found, false);
  assert.equal(r.message, NO_STEP_FREE_L3);
  assert.match(r.message, /no step-free route/i);
});

test('unknown room id is reported, not thrown', () => {
  const r = route(graph, 'L1-P1-10', 'L9-NOPE');
  assert.equal(r.found, false);
  assert.match(r.message, /Unknown room: L9-NOPE/);
});

// Phase 2c: fixture routes must match the snapshot taken before the P re-anchor
// (tests/route_snapshot.json, written by tests/route_snapshot.mjs) within 0.01 s.
test('fixture routes match tests/route_snapshot.json (seconds within 0.01 s)', async () => {
  const { snapshot } = await import('./route_snapshot.mjs');
  const want = JSON.parse(readFileSync(new URL('./route_snapshot.json', import.meta.url), 'utf8'));
  const got = snapshot(graph);
  assert.equal(got.length, want.length);
  got.forEach((g, i) => {
    const w = want[i];
    if (w.found) assert.ok(Math.abs(g.seconds - w.seconds) <= 0.01, `${w.from} -> ${w.to}: ${g.seconds} vs ${w.seconds} s`);
    assert.deepEqual({ ...g, seconds: undefined }, { ...w, seconds: undefined });
  });
});

// Through-room rule (scripts/app/config.yaml routing): edges inside a room cost seconds x its factor; the start and
// end rooms cost their seconds; passing through costs PASS_ROOM_S once (js/router.js). Synthetic graph, all nodes at one point (heuristic 0).
function synth(edges, rooms) {
  const n = 1 + Math.max(...edges.flatMap(([s, t]) => [s, t]));
  return loadGraph({
    nodes: Array.from({ length: n }, () => [138.6, -34.8, 1]), heuristic_speed: 1.2,
    edges: edges.map(([s, t, c, sec]) => [s, t, c, sec, 'walk']), edge_rooms: edges.map((e) => e[4] ?? null),
    connectors: {}, rooms, entrances: [],
  });
}
// RA (node 0) -> door 2 -> {small office OFF via node 4 (5 m, factor 5) | corridor via node 5 (detour m)} -> door 3 -> RB (node 1)
const officeOrCorridor = (detour) => synth([
  [0, 2, 5, 1, 'RA'], [2, 4, 12.5, 2.5, 'OFF'], [4, 3, 12.5, 2.5, 'OFF'],
  [2, 5, detour / 2, detour / 2, 'C'], [5, 3, detour / 2, detour / 2, 'C'], [3, 1, 5, 1, 'RB'],
], { RA: 0, RB: 1, OFF: 4 });
const via = (r, node) => r.path.includes(node);

test('a 5 m shortcut through a small office (x5) loses to a 15 m corridor detour', () => {
  const r = route(officeOrCorridor(15), 'RA', 'RB');
  assert.ok(r.found && via(r, 5) && !via(r, 4));
  assert.equal(r.seconds, 17); // seconds stay walking time: 1 + 15 + 1
});

test('routes stay in corridors: the shortcut also loses to a detour of 60 s, and wins only when the way round is much longer', () => {
  const r = route(officeOrCorridor(60), 'RA', 'RB');
  assert.ok(r.found && via(r, 5) && !via(r, 4));
  const far = route(officeOrCorridor(PASS_ROOM_S + 40), 'RA', 'RB');
  assert.ok(far.found && via(far, 4) && !via(far, 5));
  assert.equal(far.seconds, 7); // 1 + 5 + 1: reported seconds are walking time, without the penalty
});

test('a room that must be crossed costs its penalty once: the walk through it stays the short one', () => {
  // RA -> room X (large, factor 2) with two far doors: near door 4 (2 s) then 50 s corridor, far door 5 (12 s) then 5 s corridor
  const g = synth([[0, 2, 1, 1, 'RA'], [2, 3, 0, 0, 'X'], [3, 4, 4, 2, 'X'], [3, 5, 24, 12, 'X'], [4, 1, 50, 50, 'C'], [5, 1, 5, 5, 'C']], { RA: 0, RB: 1 });
  const r = route(g, 'RA', 'RB');
  assert.ok(r.found && via(r, 5) && !via(r, 4), r.path.join(' '));
  assert.equal(r.seconds, 18);
});

test('a start point inside a room is not penalised for leaving it', () => {
  const g = synth([[0, 2, 20, 10, 'S'], [0, 3, 2, 1, 'S'], [2, 1, 1, 1, 'C'], [3, 1, 15, 15, 'C']], { T: 1 });
  const r = route(g, { edge: 0, t: 0, lon: 138.6, lat: -34.8 }, 'T');
  assert.ok(r.found);
  assert.equal(r.seconds, 11); // the far door and 1 s, not the near door and 15 s
});

test('start / end rooms are not penalised (their edges cost seconds)', () => {
  // inside start room S: to door 2 (10 s, x5) then 1 s to T, or to door 3 (1 s, x5) then 30 s to T
  const g = synth([[0, 2, 50, 10, 'S'], [2, 1, 1, 1, 'C'], [0, 3, 5, 1, 'S'], [3, 1, 30, 30, 'C']], { S: 0, T: 1 });
  const r = route(g, 'S', 'T');
  assert.ok(r.found && via(r, 2), r.path.join(' '));
  assert.equal(r.seconds, 11);
});

test('graph.json: cost >= seconds on every edge (A* heuristic in seconds stays admissible)', () => {
  const json = JSON.parse(readFileSync(new URL('../data/graph.json', import.meta.url), 'utf8'));
  assert.equal(json.edge_rooms.length, json.edges.length);
  assert.deepEqual(json.edges.filter(([, , c, sec]) => c < sec), []);
});
