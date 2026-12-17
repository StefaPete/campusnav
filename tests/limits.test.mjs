// Phase 2d map limits (js/limits.js): clamp, min zoom per campus / viewport, relaxed fly, start campus.
// node --test tests/limits.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { bboxCentre, clampView, createLimits, fitZoomFor, merc, minZoomFor, RELAXED_MIN_ZOOM, startCampus, START_MARGIN, visibleArea } from '../js/limits.js';

const campuses = JSON.parse(readFileSync(new URL('../data/campuses.json', import.meta.url), 'utf8')).campuses;
const C = Object.fromEntries(campuses.map((c) => [c.id, c]));
const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) <= eps, `${a} != ${b}`);

// ---------- clamp ----------
test('clamp: inside unchanged; each edge and each corner clamped onto the box', () => {
  const b = C.WAITE.bbox, [w, s, e, n] = b, [cx, cy] = bboxCentre(b), d = 0.05;
  assert.deepEqual(clampView(b, [cx, cy], 16, 15).center, [cx, cy]);
  const cases = {
    west: [[w - d, cy], [w, cy]], east: [[e + d, cy], [e, cy]], south: [[cx, s - d], [cx, s]], north: [[cx, n + d], [cx, n]],
    'south-west': [[w - d, s - d], [w, s]], 'south-east': [[e + d, s - d], [e, s]],
    'north-west': [[w - d, n + d], [w, n]], 'north-east': [[e + d, n + d], [e, n]],
  };
  for (const [name, [from, to]] of Object.entries(cases)) assert.deepEqual(clampView(b, from, 16, 15).center, to, name);
  assert.equal(clampView(b, [cx, cy], 12, 15).zoom, 15, 'below min zoom');
  assert.equal(clampView(b, [cx, cy], 25, 15, 22).zoom, 22, 'above max zoom');
});

// ---------- min zoom ----------
test('fit zoom from the visible map area (without side panel / bottom sheet), PLAN Phase 2g table', () => {
  assert.deepEqual(visibleArea(1920, 1080), [1548, 1080], 'desktop: minus the 372 px side panel');
  assert.deepEqual(visibleArea(390, 844).map(Math.round), [390, 563], 'mobile: minus the sheet (1/3, 2026-12-17)');
  assert.deepEqual(visibleArea(667, 375).map(Math.round), [447, 375], 'landscape phone: minus the side panel (33 %)');
  const table = { CITY_EAST: [17.15, 16.73, 16.30, 15.23], CITY_WEST: [17.34, 16.93, 16.50, 15.28],
    MAWSON_LAKES: [16.82, 16.40, 15.97, 15.46], MAGILL: [17.39, 16.97, 16.54, 15.99], // 390 x 844: sheet 1/3 (2026-12-17)
    WAITE: [16.94, 16.52, 16.09, 14.98], ROSEWORTHY: [16.31, 15.89, 15.12, 13.90] };
  for (const [id, zs] of Object.entries(table)) {
    [[2560, 1440], [1920, 1080], [1280, 800], [390, 844]].forEach(([w, h], i) => {
      near(fitZoomFor(C[id].aoi_bbox, w, h), zs[i], 0.01);
      near(minZoomFor(C[id].aoi_bbox, w, h), zs[i] - 2, 0.01);
    });
  }
});

test('min zoom = fit zoom - extra levels: at the fit zoom the outline just fits the visible area, at the min zoom it spans a quarter of it', () => {
  for (const c of campuses) {
    for (const [w, h] of [[2560, 1440], [1920, 1080], [390, 844], [844, 390], [1280, 800]]) {
      const [vw, vh] = visibleArea(w, h);
      const size = (z) => { const sc = 512 * 2 ** z, [x0, y0] = merc(c.aoi_bbox[0], c.aoi_bbox[3]), [x1, y1] = merc(c.aoi_bbox[2], c.aoi_bbox[1]);
        return [(x1 - x0) * sc, (y1 - y0) * sc]; };
      const [fw, fh] = size(fitZoomFor(c.aoi_bbox, w, h));
      assert.ok(fw <= vw + 1e-6 && fh <= vh + 1e-6 && (Math.abs(fw - vw) < 1e-6 || Math.abs(fh - vh) < 1e-6), `${c.id} ${w}x${h} fits`);
      const [mw, mh] = size(minZoomFor(c.aoi_bbox, w, h));
      assert.ok(Math.abs(mw - fw / 4) < 1e-6 && Math.abs(mh - fh / 4) < 1e-6, `${c.id} ${w}x${h} quarter`);
      near(minZoomFor(c.aoi_bbox, w, h, 1.5), fitZoomFor(c.aoi_bbox, w, h) - 1.5, 1e-9);
    }
  }
  assert.equal(minZoomFor(C.WAITE.aoi_bbox, 0, 0), 0, 'no viewport');
});

// ---------- controller with a fake map ----------
class LngLat { constructor(lng, lat) { this.lng = lng; this.lat = lat; } }
function fakeMap(w, h) {
  const handlers = { resize: [], moveend: [] };
  const m = {
    w, h, minZoom: 0, constrainFn: null, moving: false, flights: [], jumps: [],
    getContainer: () => ({ clientWidth: m.w, clientHeight: m.h }),
    setMinZoom(z) { m.minZoom = z; },
    setTransformConstrain(f) { m.constrainFn = f; },
    on(ev, f) { handlers[ev].push(f); },
    once(ev, f) { const g = (...a) => { handlers[ev] = handlers[ev].filter((x) => x !== g); f(...a); }; handlers[ev].push(g); },
    fire(ev) { for (const f of [...handlers[ev]]) f(); },
    isMoving: () => m.moving,
    // MapLibre: a new flight stops the running one first (moveend), then starts; reduced motion jumps instead
    flyTo(o) { if (m.moving) m.stop(); m.flights.push(o); m.moving = !m.reducedMotion; if (m.reducedMotion) m.fire('moveend'); },
    stop() { if (m.moving) { m.moving = false; m.fire('moveend'); } },
    arrive() { m.moving = false; m.fire('moveend'); },
    resize(w2, h2) { m.w = w2; m.h = h2; m.fire('resize'); },
    view(lng, lat, zoom) { const r = m.constrainFn(new LngLat(lng, lat), zoom); return [r.center.lng, r.center.lat, r.zoom]; },
  };
  return m;
}

test('min zoom recomputed on resize and orientation change (390 x 844 <-> 844 x 390)', () => {
  const map = fakeMap(390, 844);
  const L = createLimits(map, { LngLat });
  L.set(C.ROSEWORTHY);
  const portrait = minZoomFor(C.ROSEWORTHY.aoi_bbox, 390, 844), landscape = minZoomFor(C.ROSEWORTHY.aoi_bbox, 844, 390);
  near(map.minZoom, portrait);
  map.resize(844, 390);
  near(map.minZoom, landscape);
  assert.notEqual(portrait.toFixed(3), landscape.toFixed(3));
  const [, , z] = map.view(...bboxCentre(C.ROSEWORTHY.bbox), 5);
  near(z, landscape, 1e-9);
  map.resize(390, 844);
  near(map.minZoom, portrait);
});

function flyAway(map, L) {
  L.set(C.ROSEWORTHY);
  L.flyTo(C.WAITE);
  assert.equal(L.relaxed, true);
  assert.equal(map.minZoom, RELAXED_MIN_ZOOM, 'relaxed min zoom while flying');
  const [lng, lat, z] = map.view(138.66, -34.75, 10.5); // mid-way between the two campuses, zoomed out
  assert.deepEqual([lng, lat, z], [138.66, -34.75, 10.5], 'no clamp while flying');
  const f = map.flights.at(-1);
  assert.deepEqual(f.center, bboxCentre(C.WAITE.aoi_bbox));
  near(f.zoom, fitZoomFor(C.WAITE.aoi_bbox, map.w, map.h) - START_MARGIN); // arrives with the whole campus in view
}
function assertWaiteLimits(map, L) {
  assert.equal(L.relaxed, false);
  near(map.minZoom, minZoomFor(C.WAITE.aoi_bbox, map.w, map.h));
  const [w, s, e, n] = C.WAITE.bbox;
  const [lng, lat, z] = map.view(138.66, -34.75, 10.5); // north-east of Waite: clamped onto its box corner
  assert.deepEqual([lng, lat], [e, n]);
  near(z, map.minZoom);
  void w; void s;
}

test('fly Roseworthy -> Waite (farthest pair): relaxed during the flight, Waite limits on arrival', () => {
  const map = fakeMap(1920, 1080);
  const L = createLimits(map, { LngLat });
  flyAway(map, L);
  map.resize(390, 844); // resize mid-flight: stays relaxed
  assert.equal(map.minZoom, RELAXED_MIN_ZOOM);
  map.arrive();
  assertWaiteLimits(map, L);
});

test('fly interrupted by a drag (map.stop -> moveend): Waite limits restored at once', () => {
  const map = fakeMap(1920, 1080);
  const L = createLimits(map, { LngLat });
  flyAway(map, L);
  map.stop(); // user drags: MapLibre stops the flight and fires moveend
  assertWaiteLimits(map, L);
});

test('fly Waite -> Roseworthy, then a second switch mid-flight: the first flight moveend is stale', () => {
  const map = fakeMap(1920, 1080);
  const L = createLimits(map, { LngLat });
  L.set(C.WAITE);
  L.flyTo(C.ROSEWORTHY);
  L.flyTo(C.MAGILL); // stops the first flight (its moveend) and starts the second: must stay relaxed
  assert.equal(L.relaxed, true);
  assert.equal(map.minZoom, RELAXED_MIN_ZOOM);
  map.arrive();
  assert.equal(L.relaxed, false);
  assert.equal(L.campus.id, 'MAGILL');
  near(map.minZoom, minZoomFor(C.MAGILL.aoi_bbox, 1920, 1080));
});

test('reduced motion: flyTo jumps (moveend at once) and the limits apply immediately', () => {
  const map = fakeMap(390, 844);
  map.reducedMotion = true;
  const L = createLimits(map, { LngLat });
  L.set(C.WAITE);
  L.flyTo(C.ROSEWORTHY);
  assert.equal(L.relaxed, false);
  near(map.minZoom, minZoomFor(C.ROSEWORTHY.aoi_bbox, 390, 844));
});

// ---------- start campus ----------
test('start campus: room link > coordinate link with ?campus= > ?campus= > remembered > default; unknown IDs skipped', () => {
  const ids = campuses.map((c) => c.id);
  const s = (q, stored) => startCampus({ params: new URLSearchParams(q), stored, ids, pilot: 'MAWSON_LAKES', fallback: 'MAWSON_LAKES' });
  assert.equal(s('', null), 'MAWSON_LAKES');
  assert.equal(s('', 'WAITE'), 'WAITE', 'remembered');
  assert.equal(s('?campus=roseworthy', 'WAITE'), 'ROSEWORTHY', 'deep link overrides remembered');
  // Phase 2h: coordinate links keep ?campus=; room links (and coordinates without ?campus=) open the pilot campus
  assert.equal(s('?campus=CITY_EAST&from=-34.9209,138.6043&to=-34.9187,138.6058', 'WAITE'), 'CITY_EAST', 'coordinate link + campus');
  assert.equal(s('?campus=CITY_EAST&from=P1-10', null), 'MAWSON_LAKES', 'room link wins over ?campus=');
  assert.equal(s('?campus=CITY_EAST&from=-34.9209,138.6043&to=P1-10', null), 'MAWSON_LAKES', 'mixed link: the room decides');
  assert.equal(s('?from=-34.808,138.6205&to=P2-28', 'WAITE'), 'MAWSON_LAKES', 'Phase 2f coordinate link without ?campus=');
  assert.equal(s('?campus=NOWHERE', 'WAITE'), 'WAITE', 'unknown deep link skipped');
  assert.equal(s('', 'GONE'), 'MAWSON_LAKES', 'unknown remembered skipped');
  assert.equal(s('?from=P1-10&to=P2-28', 'WAITE'), 'MAWSON_LAKES', 'room link forces Mawson Lakes');
  assert.equal(s('?campus=WAITE&to=P2-28', 'MAGILL'), 'MAWSON_LAKES', 'room link beats ?campus=');
  // Phase 3a slice 2a: a room that is not a P room keeps ?campus= (Kaurna at City West); P rooms still open the pilot
  const k = (q) => startCampus({ params: new URLSearchParams(q), stored: null, ids, pilot: 'MAWSON_LAKES', fallback: 'MAWSON_LAKES',
    isPilotRoom: (v) => /^P\d/i.test(v) });
  assert.equal(k('?campus=CITY_WEST&from=K2-52&to=K4-19'), 'CITY_WEST', 'Kaurna room link + campus');
  assert.equal(k('?campus=CITY_WEST&from=-34.9238,138.5924&to=K3-01'), 'CITY_WEST', 'coordinate + Kaurna room');
  assert.equal(k('?campus=CITY_WEST&from=P1-10'), 'MAWSON_LAKES', 'P room link still opens Mawson Lakes');
  assert.equal(k('?from=K2-52'), 'MAWSON_LAKES', 'no ?campus=: pilot campus');
});
