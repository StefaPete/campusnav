// Round 13 (2026-12-22): RR built from its sheets (L2-L5), Kaurna L5, Hawke's floors as BH's, and the links EM-RR L3-L5,
// RR-GK L4-L5, Hawke-BH L5 (level) and the ramps RR-Hawke and Hawke-Kaurna L5 (scripts/plans/bridges.py).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { combineIndoor, loadIndoor, snap } from '../js/outdoor.js';
import { route } from '../js/router.js';

const D = new URL('../data/campus/CITY_WEST/', import.meta.url);
const J = (f) => JSON.parse(readFileSync(new URL(f, D)));
const ix = J('indoor/index.json').buildings;
const { graph, overlay } = combineIndoor(ix.map((b) => ({ code: b.code, bridges: b.bridges, graph: J(`indoor/${b.graph}`), overlay: b.overlay ? J(`indoor/${b.overlay}`) : null })));
const g = loadIndoor(J('outdoor_graph.json'), graph, overlay);
const from = snap(g, 138.5911, -34.9239);
const rooms = (c) => ix.find((b) => b.code === c).search;
const kinds = (r) => new Set(r.pieces.map((p) => p.kind));

test('RR: levels 2-5, at least 30 searchable rooms, each with a route from the street', () => {
  assert.deepEqual(ix.find((b) => b.code === 'RR').levels.map((l) => l.level), [2, 3, 4, 5]);
  assert.ok(rooms('RR').length >= 30, String(rooms('RR').length));
  assert.deepEqual(rooms('RR').filter((r) => !route(g, from, r.id).found).map((r) => r.id), []);
});

test('Kaurna L5: searchable rooms with routes, step-free by lift', () => {
  const l5 = rooms('K').filter((r) => r.level === 5);
  assert.ok(l5.length >= 20, String(l5.length));
  assert.deepEqual(l5.filter((r) => !route(g, from, r.id).found).map((r) => r.id), []);
  assert.ok(route(g, from, 'K5-15', { stepFree: true }).found);
});

test('RR has no lift: its upper floors step-free over the EM bridges', () => {
  for (const id of ['RR3-13', 'RR4-11', 'RR5-09']) {
    const r = route(g, from, id, { stepFree: true });
    assert.ok(r.found && kinds(r).has('bridge'), id);
  }
});

test('EM-RR on L3 and L4 and RR-GK on L4 and L5 are crossed by bridge', () => {
  for (const [a, b] of [['EM3-29', 'RR3-13'], ['EM4-29', 'RR4-11'], ['RR4-16', 'GK4-30'], ['RR5-09', 'GK5-24']]) {
    const r = route(g, a, b);
    assert.ok(r.found && kinds(r).has('bridge'), `${a} - ${b}`);
  }
});

test('Hawke L5: level bridge to BH, ramps to RR and Kaurna, all step-free', () => {
  const bh = route(g, 'H5-02', 'BH5-15', { stepFree: true });
  assert.ok(bh.found && kinds(bh).has('bridge') && !kinds(bh).has('ramp'));
  for (const [a, b] of [['RR5-09', 'H5-10'], ['H5-10', 'K5-15']]) {
    const r = route(g, a, b, { stepFree: true });
    assert.ok(r.found && kinds(r).has('ramp'), `${a} - ${b}`);
  }
});
