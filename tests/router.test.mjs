// Fixture routes over the built data/graph.json (run scripts/build_data.py first).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { loadGraph, route, NO_STEP_FREE_L3 } from '../js/router.js';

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
