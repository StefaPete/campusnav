// 3D view: which buildings stand between the viewer and the shown floors / route (js/occlude.js)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { boxHitsHull, buildingsIn, cameraOf, corridor, gridIn, hull, inView, labelSize, localFrame, occluders, prepareBuildings, toScreen } from '../js/occlude.js';

const O = [138.59, -34.92], loc = localFrame(O), KX = 111320 * Math.cos((O[1] * Math.PI) / 180);
const box = (id, x, y, w, d, h) => ({ properties: { occ_id: id, h }, geometry: { type: 'Polygon', coordinates: [
  [[x, y], [x + w, y], [x + w, y + d], [x, y + d], [x, y]].map(([e, n]) => [O[0] + e / KX, O[1] + n / 111320])] } });
// target 20 x 20 m at the origin; a tall block south, a low one south, blocks north, east, and one overlapping the target
const feats = [box(0, -10, -40, 20, 15, 30), box(1, -10, 25, 20, 15, 30), box(2, 40, -10, 15, 20, 30), box(3, -10, -22, 20, 6, 3), box(4, 6, 6, 10, 10, 12)];
const B = prepareBuildings(feats, (p) => p.h, loc);
const target = gridIn(box(9, -10, -10, 20, 20).geometry, loc).map(([x, y]) => [x, y, 6]);
const cam = (bearing, pitch) => cameraOf({ center: O, zoom: 18.5, pitch, bearing, fov: 36.87, width: 1200, height: 800 }, loc);
const ids = (bearing, pitch) => [...occluders(cam(bearing, pitch), target, B)].sort();

test('camera: straight above at pitch 0, behind the centre along the bearing when tilted', () => {
  const up = cam(0, 0).pos, n = cam(0, 50).pos, e = cam(90, 50).pos;
  assert.ok(Math.hypot(up[0], up[1]) < 1e-6 && up[2] > 50);
  assert.ok(n[1] < -50 && Math.abs(n[0]) < 1e-6 && n[2] > 0); // looking north: the camera stands in the south
  assert.ok(e[0] < -50 && Math.abs(e[1]) < 1e-6);
});
test('only the building on the viewer\'s side is in the way, and it changes with the bearing', () => {
  assert.deepEqual(ids(0, 60), [0, 4]); // looking north: the tall south block; the overlapping one always
  assert.deepEqual(ids(180, 60), [1, 4]);
  assert.deepEqual(ids(270, 60), [2, 4]); // looking west: the east block
});
test('a building lower than the floor, behind the target or seen from straight above is not in the way', () => {
  assert.ok(!ids(0, 60).includes(3) && !ids(0, 75).includes(3)); // 3 m high, floor at 6 m
  assert.ok(!ids(0, 60).includes(1));
  assert.deepEqual(ids(0, 0), [4]);
});
test('points off screen do not count', () => {
  const c = cam(0, 60);
  assert.ok(inView(c, [0, 0, 0]) && !inView(c, [0, -2000, 0]) && !inView(c, [3000, 0, 0]));
  assert.equal(occluders(c, [[3000, 0, 0]], B).size, 0);
});
test('screen: the centre projects to the middle, points north of it higher up; height moves a point up', () => {
  const c = cam(0, 50), v = { width: 1200, height: 800 };
  const m = toScreen(c, [0, 0, 0], v), n = toScreen(c, [0, 20, 0], v), h = toScreen(c, [0, 0, 10], v), e = toScreen(c, [20, 0, 0], v);
  assert.ok(Math.abs(m[0] - 600) < 0.01 && Math.abs(m[1] - 400) < 0.01);
  assert.ok(n[1] < 390 && h[1] < 390 && e[0] > 610);
});
test('labels: a box over, beside and just touching the hull of the floors; long names wrap', () => {
  const h = hull([[0, 0], [100, 0], [100, 50], [0, 50], [50, 25]]);
  assert.equal(h.length, 4);
  assert.ok(boxHitsHull([40, 20, 60, 30], h) && boxHitsHull([90, 40, 160, 80], h) && !boxHitsHull([110, 0, 160, 50], h));
  assert.ok(!boxHitsHull([80, 80, 100, 100], hull([[0, 0], [100, 0], [0, 100]]))); // inside the bbox, outside the hull
  const one = labelSize([['Kaurna', 1]], 14), two = labelSize([['Catherine Helen Spence', 1]], 14);
  assert.ok(two[1] > one[1] && two[0] <= 9 * 14 + 1);
});

// round 15: the corridor from the viewer over the target and on behind it, whatever the buildings' heights
test('corridor: in front (low ones and close to the viewer too), beside within the margin and behind; not far beside, not far behind', () => {
  const T = [[-10, -10], [10, -10], [10, 10], [-10, 10]], opt = { side: 30, behind: 180 };
  const f = [box(0, -5, -30, 10, 8, 3), box(1, 30, -90, 10, 10, 9), box(2, -5, 120, 10, 10, 9), box(3, 90, 0, 10, 10, 9), box(4, -5, 230, 10, 10, 30), box(5, 20, -120, 10, 10, 6)];
  const b = prepareBuildings(f, (p) => p.h, loc);
  const at = (bearing, pitch) => [...buildingsIn(corridor(cam(bearing, pitch), T, opt), b)].sort();
  assert.ok(cam(0, 60).pos[1] < -120);
  assert.deepEqual(at(0, 60), [0, 1, 2, 5]); // looking north
  assert.deepEqual(at(270, 60), [0, 3]); // looking west: 3 is in front, 0 within the margin; 1, 2 and 5 are beside
  assert.deepEqual(at(0, 0), [0]); // from straight above: only what is next to it
});
