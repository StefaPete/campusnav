// Round 16: camera window geometry (js/walk.js) and point tiles (js/cloud.js), no browser needed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';
import { cameraAt, floorEnd, nearestAlong, nextScanned, panosFor, pointAt, poseAt, sees, shownAt, stepAt, stepStarts, walkLine } from '../js/walk.js';
import { STRIDE, joinGround, unpackTile, wantedTiles } from '../js/cloud.js';

// 10 m east, 10 m north on L1, stairs (no distance), 10 m back south on L2
const P = (x, y, d, level, seg = 'indoor') => ({ x, y, lon: x, lat: y, d, level, seg });
const LINE = [P(0, 0, 0, 1, 'start'), P(10, 0, 10, 1), P(10, 10, 20, 1), P(10, 10, 20, 2, 'stairs'), P(10, 0, 30, 2)];
const open = Array(48).fill(300);
const pano = (f, x, y, s = open, h = undefined) => ({ f, x, y, z: 1.4, s, h });

test('walkLine: local metres around the anchor, a missing level is outdoors', () => {
  const [a] = walkLine({ pts: [{ d: 0, seg: 'start', lon: 138.001, lat: -34.999 }] }, { anchor: [138, -35], kx: 90000, ky: 111000 });
  assert.ok(Math.abs(a.x - 90) < 1e-6 && Math.abs(a.y - 111) < 1e-6);
  assert.equal(a.level, 0);
});
test('pointAt: place and floor along the route, ends clamped', () => {
  assert.deepEqual([pointAt(LINE, 5).x, pointAt(LINE, 15).y, pointAt(LINE, 25).level], [5, 5, 2]);
  assert.equal(pointAt(LINE, -3).x, 0);
  assert.equal(pointAt(LINE, 99).y, 0);
});
test('poseAt: looks along the way, turns shortly before a corner, back direction at the end', () => {
  assert.equal(Math.round(poseAt(LINE, 5).heading), 90);
  const h = poseAt(LINE, 9).heading;
  assert.ok(h < 89 && h > 20, `before the corner: ${h}`);
  assert.equal(Math.round(poseAt(LINE, 12).heading), 0);
  assert.equal(Math.round(poseAt(LINE, 24).heading), 180);
  assert.equal(Math.round(poseAt(LINE, 30).heading), 180);
  assert.equal(Math.round(poseAt(LINE, 19.9).heading), 0); // does not look into the next floor
});
test('floorEnd: the stairs and the destination, only when close', () => {
  assert.equal(floorEnd(LINE, 12), null);
  assert.deepEqual([floorEnd(LINE, 18.5).x, floorEnd(LINE, 18.5).y, floorEnd(LINE, 18.5).level], [10, 10, 1]);
  assert.equal(floorEnd(LINE, 29).y, 0);
  const stairs = [P(0, 0, 0, 1, 'start'), P(10, 0, 10, 1), P(14, 0, 14, 2, 'stairs'), P(30, 0, 30, 2)];
  assert.equal(floorEnd(stairs, 11).x, 10);
  assert.equal(floorEnd(stairs, 13), null); // nearly up: does not look back at their foot
});
test('a door to outside is no change of floor: the view turns towards it and looks through', () => {
  const door = [P(0, 0, 0, 0, 'start'), P(10, 0, 10, 0), P(10, 1, 11, 1), P(10, 10, 20, 1)]; // along the facade, then left through the door
  assert.ok(poseAt(door, 9).heading < 75, `${poseAt(door, 9).heading}`);
  assert.ok(poseAt(door, 9.8).heading < 25, `${poseAt(door, 9.8).heading}`);
  assert.equal(floorEnd(door, 9.5), null);
});
test('nearestAlong: the last known place decides between two floors at one spot', () => {
  assert.ok(Math.abs(nearestAlong(LINE, 4, 1).d - 4) < 1e-9);
  assert.ok(Math.abs(nearestAlong(LINE, 10.5, 4, 13).d - 14) < 1e-9);
  assert.ok(Math.abs(nearestAlong(LINE, 10.5, 4, 27).d - 26) < 1e-9);
  assert.equal(Math.round(nearestAlong(LINE, -30, 0).off), 30);
});
test('sees: a panorama does not serve places behind a wall or in unscanned rooms', () => {
  const s = [...open]; for (let i = 0; i < 12; i++) s[i] = 10; // north-east quarter: wall at 1 m
  assert.equal(sees(pano('a', 0, 0, s), { x: 1.5, y: 1.5 }), false);
  assert.equal(sees(pano('a', 0, 0, s), { x: -1.5, y: 1.5 }), true);
  assert.equal(sees(pano('a', 0, 0, Array(48).fill(0)), { x: 1, y: 0 }), false);
});
test('panosFor / cameraAt: nearest first, camera in the middle of the corridor and moving evenly', () => {
  const ps = [0, 2, 4, 6, 8, 10].map((x) => pano(`p${x}`, x, 0));
  assert.equal(panosFor(ps, { x: 4.2, y: 0.9, heading: 90 })[0].p.f, 'p4');
  const xs = [3, 3.5, 4, 4.5, 5, 5.5, 6].map((x) => cameraAt(ps, { x, y: 0.9, heading: 90 }));
  assert.ok(xs.every((c) => Math.abs(c.y) < 1e-9));
  for (let i = 1; i < xs.length; i++) { const v = xs[i].x - xs[i - 1].x; assert.ok(v > 0.3 && v < 0.7, `step ${v}`); }
});
test('panosFor: a photo looking the walker\'s way comes before a nearer one looking back; outdoors pictures reach farther', () => {
  const ps = [pano('back', 0.4, 0, open, 270), pano('ahead', -1, 0, open, 90)];
  assert.equal(panosFor(ps, { x: 0, y: 0, level: 1, heading: 90 })[0].p.f, 'ahead');
  assert.equal(panosFor(ps, { x: 0, y: 0, level: 1, heading: 270 })[0].p.f, 'back');
  assert.equal(panosFor([pano('a', 5, 0)], { x: 0, y: 0, level: 1, heading: 90 }).length, 0);
  assert.equal(panosFor([pano('a', 5, 0)], { x: 0, y: 0, level: 0, heading: 90 }).length, 1);
});
test('joinGround: the lowest floor and the surroundings share their pictures, upper floors do not', () => {
  const s = joinGround({ levels: { 0: { panos: ['out'] }, 1: { panos: ['in'] }, 2: { panos: ['up'] } } });
  assert.deepEqual([s.levels[0].panos, s.levels[1].panos, s.levels[2].panos], [['in', 'out'], ['in', 'out'], ['up']]);
});
test('shownAt: holds the door in an unscanned room, nothing far from the scan', () => {
  const levels = { 1: { panos: [pano('a', 8, 0), pano('b', 10, 2)] } };
  assert.equal(shownAt(LINE, levels, 9), 9);
  const s = shownAt(LINE, levels, 1);
  assert.ok(s > 4 && s < 5.6, `held at ${s}`);
  assert.equal(shownAt(LINE, levels, 26), null); // L2: no scan
  assert.equal(shownAt([P(0, 0, 0, 0), P(9, 0, 9, 0), P(9, 0, 9, 1), P(12, 0, 12, 1)], levels, 5), null);
  assert.ok(nextScanned(LINE, levels, 0) > 4);
  assert.equal(nextScanned(LINE, levels, 26), null);
});
test('stepStarts / stepAt: the step being walked and what is left of it', () => {
  const st = stepStarts([{ text: 'Start', metres: 0 }, { text: 'Walk', metres: 20 }, { text: 'Stairs', metres: 0 }, { text: 'Walk 2', metres: 10 }], 30);
  assert.equal(stepAt(st, 0).step.text, 'Walk');
  assert.equal(Math.round(stepAt(st, 5).left), 15);
  assert.equal(stepAt(st, 19.2).step.text, 'Stairs');
  assert.equal(stepAt(st, 22).step.text, 'Walk 2');
});
test('unpackTile: reads what the pipeline writes', () => {
  const f = JSON.parse(readFileSync(new URL('./fixtures/cloud_tile.json', import.meta.url)));
  const buf = unpackTile(new Uint8Array(gunzipSync(Buffer.from(f.gz, 'base64'))), f.n), q = new Uint16Array(buf), c = new Uint8Array(buf);
  assert.equal(buf.byteLength, f.n * STRIDE);
  f.points.forEach((p, i) => assert.deepEqual([...q.slice(i * 6, i * 6 + 3), ...c.slice(i * STRIDE + 8, i * STRIDE + 12)], p));
});
test('wantedTiles: coarse first, fine only when its points would show, the floor before the surroundings, within the point budget', () => {
  const tiles = [0, 1, 2].flatMap((lod) => [0, 16, 64].map((x) => ({ f: `${lod}_${x}`, lod, x, y: 0, n: 100 * 4 ** lod })));
  const floor = { level: 1, tiles, lod_m: [0.09, 0.045, 0.022], tile_m: 16 };
  const get = (ppm, budget) => wantedTiles([floor], { ppm, at: [8, 8], budget }).map((w) => w.t.f);
  assert.deepEqual(get(5, 1e9), ['0_0', '0_16', '0_64']);
  assert.deepEqual(get(12, 1e9), ['0_0', '0_16', '0_64', '1_0', '1_16', '1_64']);
  assert.ok(!get(30, 1e9).includes('2_64') && get(30, 1e9).includes('2_16')); // finest only near the view centre
  assert.deepEqual(get(30, 800), ['0_0', '0_16', '0_64', '1_0']);
  const out = { level: 0, lod_m: [0.24, 0.12, 0.06], tile_m: 32, tiles: [{ f: 'out0', lod: 0, x: 0, y: 0, n: 1 }, { f: 'out1', lod: 1, x: 0, y: 0, n: 1 }] };
  assert.deepEqual(wantedTiles([out, floor], { ppm: 12, at: [8, 8], budget: 1e9 }).map((w) => w.t.f), ['0_0', '0_16', '0_64', 'out0', '1_0', '1_16', '1_64', 'out1']);
});
