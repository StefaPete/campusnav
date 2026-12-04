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
