// Validity check of the web data in data/ (run after scripts/build_data.py).
//   node tests/data_check.mjs        exit code 0 = valid, 1 = a check failed
import { readFileSync, statSync } from 'node:fs';

const file = (name) => new URL(`../data/${name}`, import.meta.url);
const results = [];
const check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });
const load = (name) => {
  try { return JSON.parse(readFileSync(file(name), 'utf8')); } catch (e) { check(`${name} parses`, false, e.message); return null; }
};

const names = ['levels.json', 'search.json', 'graph.json', 'rooms.geojson', 'walls.geojson', 'doors.geojson'];
const [levels, search, graph, rooms, walls, doors] = names.map(load);
const big = names.filter((n) => statSync(file(n)).size > 5 * 1024 * 1024);
check('all six files parse, each < 5 MB', results.length === 0 && big.length === 0, big.join(', '));

if (levels && search && graph && rooms && walls && doors) {
  const [w, s, e, n] = levels.bounds;
  const pad = 0.0005; // ~50 m
  const inBounds = ([x, y]) => x >= w - pad && x <= e + pad && y >= s - pad && y <= n + pad;
  const coords = (g) => (g.type === 'Point' ? [g.coordinates] : g.coordinates.flat(g.type === 'MultiPolygon' ? 2 : g.type === 'Polygon' ? 1 : 0));
  const LEVELS = new Set([1, 2, 3]);

  check('bounds are WGS84 near Mawson Lakes', w > 138.5 && e < 138.7 && s > -34.9 && n < -34.7, levels.bounds.join(', '));
  check('levels L1-L3 at 0/4/8 m, z_raw_offset 18 (raw 18/22/26 m)', levels.levels.map((l) => `${l.level}:${l.z_floor}`).join() === '1:0,2:4,3:8'
    && levels.z_raw_offset === 18);
  const a = levels.anchor ?? {};
  check('P re-anchor recorded and applied (gis/p_anchor.json)', a.applied === true && a.crs === 'EPSG:7854'
    && [a.rotation_deg, a.dx, a.dy].every(Number.isFinite) && a.origin?.length === 2 && Math.hypot(a.dx, a.dy) < 5,
    a.applied ? `rotation ${a.rotation_deg} deg, dx ${a.dx} dy ${a.dy} m` : a.note);
  check('rooms z_floor in 0/4/8 m', rooms.features.every((f) => [0, 4, 8].includes(f.properties.z_floor)));

  const nNodes = graph.nodes.length;
  const validNode = (i) => Number.isInteger(i) && i >= 0 && i < nNodes;
  check('graph nodes in bounds with level 1-3', graph.nodes.every(([x, y, l]) => inBounds([x, y]) && LEVELS.has(l)), `${nNodes} nodes`);
  check('graph edges: valid nodes, finite cost >= seconds >= 0, known kind', graph.edges.every(([a, b, c, sec, k]) =>
    validNode(a) && validNode(b) && Number.isFinite(c) && Number.isFinite(sec) && c >= sec && sec >= 0
    && (k === 'walk' || k in graph.connectors)), `${graph.edges.length} edges`);
  check('graph connectors: lift + three stairs', Object.entries(graph.connectors).sort().join(';')
    === 'lift,lift;stair_central,stair;stair_east,stair;stair_west,stair');
  check('graph entrances are L1 nodes', graph.entrances.length > 0 && graph.entrances.every((i) => validNode(i) && graph.nodes[i][2] === 1),
    `${graph.entrances.length} entrances`);
  check('graph rooms map 185 room ids to valid nodes', Object.keys(graph.rooms).length === 185 && Object.values(graph.rooms).every(validNode));

  const ids = new Set(search.map((r) => r.id));
  check('search.json: 183 unique rooms, all routable, in bounds', search.length === 183 && ids.size === 183
    && search.every((r) => r.id in graph.rooms && inBounds([r.lon, r.lat]) && r.number && LEVELS.has(r.level)));

  const roomIds = new Set(rooms.features.map((f) => f.properties.room_id));
  check('rooms.geojson: 185 polygons, unique ids, in bounds', rooms.features.length === 185 && roomIds.size === 185
    && rooms.features.every((f) => f.geometry.type === 'Polygon' && coords(f.geometry).every(inBounds)));
  check('walls.geojson: polygons on levels 1-3, in bounds', walls.features.length > 0 && walls.features.every((f) =>
    ['Polygon', 'MultiPolygon'].includes(f.geometry.type) && LEVELS.has(f.properties.level) && coords(f.geometry).every(inBounds)),
  `${walls.features.length} features`);
  check('doors.geojson: points, known kinds, rooms exist', doors.features.length > 0 && doors.features.every((f) =>
    f.geometry.type === 'Point' && inBounds(f.geometry.coordinates) && ['door', 'opening', 'entrance'].includes(f.properties.kind)
    && roomIds.has(f.properties.room_a) && (f.properties.kind === 'entrance' || roomIds.has(f.properties.room_b))),
  `${doors.features.length} features`);
}

// Phase 2c: public building data (committable, ODbL): per campus, OSM / MS geometry and allowed fields only;
// the campus with the pilot has exactly one has_indoor P, the others none; Phase 2d: no overlapping footprints.
const PUBLIC_FIELDS = new Set(['src_id', 'geom_src', 'osm_name', 'floors', 'floors_src', 'height_m', 'height_src', 'ground_m',
  'ground_src', 'has_indoor', 'extrude_m', 'extrude_src', 'roof_ahd', 'ground_ctr_m']); // Phase 2e: DEM-derived
const campusesJson = load('campuses.json');

// overlap area of two footprints by point sampling (0.25 m grid, local metres): pairs with intersecting bboxes only
const OVERLAP_M2 = 0.5, STEP = 0.25;
function rings(g) { return g.type === 'Polygon' ? [g.coordinates] : g.coordinates; }
function inside(polys, x, y) {
  let hit = false;
  for (const poly of polys) {
    let inPoly = false;
    for (const ring of poly) {
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const [xi, yi] = ring[i], [xj, yj] = ring[j];
        if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inPoly = !inPoly;
      }
    }
    hit ||= inPoly;
  }
  return hit;
}
function overlaps(fs) {
  const lat0 = fs[0]?.geometry && rings(fs[0].geometry)[0][0][0][1];
  const kx = 111320 * Math.cos((lat0 * Math.PI) / 180), ky = 110574;
  const items = fs.map((f) => {
    const polys = rings(f.geometry).map((poly) => poly.map((ring) => ring.map(([x, y]) => [x * kx, y * ky])));
    const pts = polys.flat(2);
    return { id: f.properties.src_id, polys, b: [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])),
      Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))] };
  });
  const out = [];
  for (let i = 0; i < items.length; i++) {
    for (let j = i + 1; j < items.length; j++) {
      const A = items[i], B = items[j];
      const x0 = Math.max(A.b[0], B.b[0]), y0 = Math.max(A.b[1], B.b[1]), x1 = Math.min(A.b[2], B.b[2]), y1 = Math.min(A.b[3], B.b[3]);
      if (x0 >= x1 || y0 >= y1) continue;
      let n = 0;
      for (let x = x0 + STEP / 2; x < x1; x += STEP) for (let y = y0 + STEP / 2; y < y1; y += STEP) n += inside(A.polys, x, y) && inside(B.polys, x, y);
      if (n * STEP * STEP > OVERLAP_M2) out.push([A.id, B.id, n * STEP * STEP]);
    }
  }
  return out;
}
for (const c of campusesJson?.campuses ?? []) {
  const name = c.buildings_public;
  let pub = null, size = 0;
  try { size = statSync(file(name)).size; pub = JSON.parse(readFileSync(file(name), 'utf8')); } catch { /* reported below */ }
  if (!pub) { check(`${name}: present and parses`, false); continue; }
  const [w, s, e, n] = c.bbox, pad = 0.01; // ~1 km: footprints may reach past the campus bbox (100 m buffer)
  const fs = pub.features;
  const fields = new Set(fs.flatMap((f) => Object.keys(f.properties)));
  const extra = [...fields].filter((k) => !PUBLIC_FIELDS.has(k));
  const indoor = fs.filter((f) => f.properties.has_indoor);
  check(`${name}: allowed fields only, OSM / MS geometry, in the campus bbox, < 5 MB`, fs.length > 0 && !extra.length
    && fs.every((f) => ['OSM', 'MS'].includes(f.properties.geom_src) && ['Polygon', 'MultiPolygon'].includes(f.geometry.type)
      && f.geometry.coordinates.flat(f.geometry.type === 'Polygon' ? 1 : 2).every(([x, y]) => x > w - pad && x < e + pad && y > s - pad && y < n + pad))
    && size < 5 * 1024 * 1024,
  `${fs.length} footprints, ${(size / 1024).toFixed(0)} kB${extra.length ? `; extra fields: ${extra.join(', ')}` : ''}`);
  if (c.pilot) {
    check(`${name}: exactly one has_indoor P`, indoor.length === 1 && indoor[0].properties.has_indoor === 'P'
      && indoor[0].properties.src_id === 'OSM:way/80334987', indoor.map((f) => f.properties.src_id).join());
  } else {
    check(`${name}: no has_indoor (P only)`, indoor.length === 0, indoor.map((f) => f.properties.src_id).join());
  }
  // Phase 2e: roof_ahd / ground_ctr_m only where 3D terrain uses them (CITY_EAST); roof above the centroid ground
  const roofs = fs.filter((f) => f.properties.roof_ahd != null);
  if (c.id === 'CITY_EAST') {
    const bad = roofs.filter((f) => typeof f.properties.ground_ctr_m !== 'number'
      || f.properties.roof_ahd - f.properties.ground_ctr_m < Math.max(3, f.properties.extrude_m) - 0.01);
    check(`${name}: roof_ahd + ground_ctr_m on > 95 % of footprints, roof >= centroid ground + displayed height`,
      roofs.length > 0.95 * fs.length && !bad.length, `${roofs.length} of ${fs.length}; bad: ${bad.slice(0, 3).map((f) => f.properties.src_id).join()}`);
  } else {
    check(`${name}: no roof_ahd (Phase 2e: CITY_EAST only)`, !roofs.length && !fields.has('ground_ctr_m'), `${roofs.length}`);
  }
  const ov = overlaps(fs);
  check(`${name}: no overlapping footprints (> ${OVERLAP_M2} m2, Phase 2d overlap rule)`, ov.length === 0,
    ov.slice(0, 3).map(([a, b, m2]) => `${a} / ${b} ${m2.toFixed(1)} m2`).join('; '));
}

// Phase 2d: all six app campuses enabled; aoi_bbox (min zoom) inside bbox (centre limit); 3D terrain WAITE only
const cs = campusesJson?.campuses ?? [];
check('campuses.json: six campuses, all enabled, default MAWSON_LAKES', cs.length === 6 && cs.every((c) => c.enabled === true)
  && campusesJson.default === 'MAWSON_LAKES', cs.map((c) => `${c.id}:${c.enabled}`).join(' '));
check('campuses.json: aoi_bbox inside bbox for every campus', cs.every((c) => Array.isArray(c.aoi_bbox) && c.aoi_bbox.length === 4
  && c.aoi_bbox[0] >= c.bbox[0] && c.aoi_bbox[1] >= c.bbox[1] && c.aoi_bbox[2] <= c.bbox[2] && c.aoi_bbox[3] <= c.bbox[3]
  && c.aoi_bbox[0] < c.aoi_bbox[2] && c.aoi_bbox[1] < c.aoi_bbox[3]));
check('campuses.json: terrain_3d only for CITY_EAST and WAITE (Phase 2e)',
  cs.filter((c) => c.terrain_3d === true).map((c) => c.id).sort().join() === 'CITY_EAST,WAITE');

// Phase 2g: contours only at WAITE (no contours.geojson for the other campuses); min zoom = fit zoom - 2.0
const hasFile = (p) => { try { return statSync(file(p)).isFile(); } catch { return false; } };
check('contours only at WAITE: campuses.json entry and data/campus/WAITE/contours.geojson; none for the other campuses',
  cs.filter((c) => c.contours).map((c) => c.id).join() === 'WAITE' && hasFile('campus/WAITE/contours.geojson')
  && cs.filter((c) => c.id !== 'WAITE').every((c) => !hasFile(`campus/${c.id}/contours.geojson`) && c.contour_interval_m === undefined),
  cs.filter((c) => c.contours || hasFile(`campus/${c.id}/contours.geojson`)).map((c) => c.id).join());
const wc = load('campus/WAITE/contours.geojson');
check('WAITE contours: lines with ele / index, every 5 m', wc?.features?.length > 0 && wc.features.every((f) =>
  /LineString$/.test(f.geometry.type) && Number.isFinite(f.properties.ele) && typeof f.properties.index === 'boolean'
  && Math.abs(f.properties.ele / 5 - Math.round(f.properties.ele / 5)) < 1e-6), `${wc?.features?.length} lines`);
check('campuses.json: min_zoom_extra_levels 2.0 (Phase 2g)', campusesJson?.min_zoom_extra_levels === 2);

// Phase 2f: outdoor walking network (ODbL) only where outdoor_routing (2f MAWSON_LAKES, 2h + CITY_EAST, CITY_WEST); fields, size,
// z, connectors (P entrances on the pilot campus only), path coverage of the campus buildings
check('campuses.json: outdoor_routing for CITY_EAST, CITY_WEST and MAWSON_LAKES only (Phase 2f / 2h)',
  cs.filter((c) => c.outdoor_routing === true).map((c) => c.id).sort().join() === 'CITY_EAST,CITY_WEST,MAWSON_LAKES'
  && cs.every((c) => !!c.outdoor_graph === (c.outdoor_routing === true)));
for (const c of cs.filter((x) => x.outdoor_routing)) {
  let og = null, size = 0;
  try { size = statSync(file(c.outdoor_graph)).size; og = JSON.parse(readFileSync(file(c.outdoor_graph), 'utf8')); } catch { /* below */ }
  if (!og) { check(`${c.outdoor_graph}: present and parses`, false); continue; }
  const n = og.nodes.length, [w, s, e, nn] = c.bbox, pad = 0.004;
  const kinds = new Set(og.edges.map((x) => x[4]));
  const okEdges = og.edges.every(([a, b, cost, sec, k], i) => a >= 0 && a < n && b >= 0 && b < n && cost > 0 && sec >= 0
    && og.geom[i]?.length >= 2 && ['walk', 'steps', 'entrance'].includes(k));
  const vs = og.geom.flat();
  const okGeom = vs.every(([x, y, z]) => x > w - pad && x < e + pad && y > s - pad && y < nn + pad && Number.isFinite(z) && z > -20 && z < 200);
  check(`${c.outdoor_graph}: fields, edges (walk / steps / entrance) with geometry, z (m AHD) per vertex, in the bbox, < 2 MB`,
    og.node_fields.join() === 'lon,lat,z' && og.edge_fields.join() === 'source,target,cost,seconds,kind'
    && og.geom.length === og.edges.length && okEdges && okGeom && /ODbL/.test(og.source) && size < 2 * 1024 * 1024,
    `${n} nodes, ${og.edges.length} edges, ${vs.length} vertices, kinds ${[...kinds].join('/')}, ${(size / 1024).toFixed(0)} kB`);
  const lens = og.connectors.map((x) => x.length_m);
  if (c.pilot) {
    check(`${c.outdoor_graph}: ${lens.length} P entrance connectors, each <= 30 m`, lens.length === graph.entrances.length && lens.every((l) => l <= 30),
      lens.join(', ') + ' m');
  } else check(`${c.outdoor_graph}: no indoor data, no entrance connectors (Phase 2h)`, lens.length === 0, `${lens.length}`);
  // Phase 2h: buildings with their centre in the campus aoi_bbox within 50 m (the snap limit) of a path
  // (Mawson Lakes 2026-12-08: 55 / 58, S2 and V 51 - 80 m from the mapped paths)
  const pub = (() => { try { return JSON.parse(readFileSync(file(c.buildings_public), 'utf8')); } catch { return null; } })();
  if (pub) {
    const [aw, as, ae, an] = c.aoi_bbox, kx = 111195 * Math.cos(as * Math.PI / 180), ky = 111195;
    const segs = og.geom.flatMap((g, i) => (og.edges[i][4] === 'entrance' ? [] : g.slice(1).map((p, k) => [g[k], p])));
    const near = (x, y) => segs.some(([[x0, y0], [x1, y1]]) => {
      const ax = (x0 - x) * kx, ay = (y0 - y) * ky, dx = (x1 - x0) * kx, dy = (y1 - y0) * ky, l2 = dx * dx + dy * dy;
      const u = l2 > 0 ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / l2)) : 0;
      return Math.hypot(ax + u * dx, ay + u * dy) <= 50;
    });
    const bl = pub.features.map((f) => {
      const pts = (f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates).flatMap((q) => q[0]);
      return { pts, name: f.properties.osm_name || f.properties.src_id, cx: pts.reduce((a, q) => a + q[0], 0) / pts.length, cy: pts.reduce((a, q) => a + q[1], 0) / pts.length };
    }).filter((b) => b.cx >= aw && b.cx <= ae && b.cy >= as && b.cy <= an);
    const far = bl.filter((b) => !b.pts.some(([x, y]) => near(x, y))).map((b) => b.name);
    check(`${c.outdoor_graph}: >= 90 % of the campus buildings within 50 m of a path`, bl.length && 1 - far.length / bl.length >= 0.9,
      `${bl.length - far.length} / ${bl.length}${far.length ? `; farther: ${far.slice(0, 10).join(', ')}${far.length > 10 ? ` + ${far.length - 10} more` : ''}` : ''}`);
  }
}

// City West indoor: entrance links per building (regression guard for the entrance rules); JS1-90 (Hindley St)
// is an entrance but not step-free (street DEM 1.08 m off its floor, no ramp / steps drawn); RR 2 since round 13 (built from
// its sheets: the colonnade's openings north and west)
const ENTRANCES_CW = { K: 2, DP: 6, L: 2, LB: 7, JS: 6, DB: 2, Y: 4, S: 3, EH: 2, AU: 1, HB: 1, LS: 1, PH: 3, BH: 6, BE: 1, CS: 2, RR: 2, WL: 2, ER: 5, EM: 1 };
const cwIndex = (() => { try { return JSON.parse(readFileSync(file('campus/CITY_WEST/indoor/index.json'), 'utf8')); } catch { return null; } })();
if (cwIndex) {
  const got = {};
  let js90 = null;
  for (const b of cwIndex.buildings) {
    const g = load(`campus/CITY_WEST/indoor/${b.code}_graph.json`);
    got[b.code] = g?.entrance_links?.length ?? -1;
    if (b.code === 'JS') js90 = g?.entrance_links?.find((l) => l.rooms.includes('JS1-90')) ?? null;
  }
  check('CITY_WEST indoor: entrance links per building (K 2, DP 6, L 2, LB 7, JS 6, DB 2)',
    Object.entries(ENTRANCES_CW).every(([c, n]) => got[c] === n), JSON.stringify(got));
  check('CITY_WEST indoor: JS1-90 Hindley St entrance present, standard only (not step-free)', js90 && js90.step_free === false,
    js90 ? `step_free ${js90.step_free}` : 'missing');
}

for (const r of results) console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.detail ? `  [${r.detail}]` : ''}`);
const failed = results.filter((r) => !r.ok).length;
console.log(`data_check: ${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
