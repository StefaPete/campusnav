// Round 10 (2026-12-22): GK, H, HC, HH, N and CC built from their plan sheets. Every searchable room has a standard route from
// Kaurna's street, the plans stay the right way round, and step-free reaches every floor of the two buildings with lifts.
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
const at = (id) => rooms(id.match(/^[A-Z]+/)[0]).find((r) => r.id === id);

for (const [c, n] of [['GK', 75], ['H', 130], ['HC', 50], ['HH', 30], ['N', 15], ['CC', 35]]) {
  test(`${c}: at least ${n} searchable rooms, each with a route from the street`, () => {
    assert.ok(rooms(c).length >= n, String(rooms(c).length));
    assert.deepEqual(rooms(c).filter((r) => !route(g, from, r.id).found).map((r) => r.id), []);
  });
}
test('GK and H: step-free by lift to every floor', () => {
  for (const id of ['GK3-19', 'GK4-30', 'GK5-19', 'H3-01', 'H4-02', 'H5-02', 'H6-10']) assert.ok(route(g, from, id, { stepFree: true }).found, id);
});
test('right way round: GK lift north of its tutorial rooms, HC gym south of the clinic, HH foyer west, H tutorial H6-10 north', () => {
  assert.ok(at('GK2-02').lat > at('GK2-15').lat);
  assert.ok(at('HC1-70').lat < at('HC1-16').lat);
  assert.ok(at('HH5-01').lon < at('HH5-08').lon);
  assert.ok(at('H6-10').lat > at('H6-03').lat);
});
