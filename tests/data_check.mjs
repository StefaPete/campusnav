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
// the enabled campus with the pilot has exactly one has_indoor P.
const PUBLIC_FIELDS = new Set(['src_id', 'geom_src', 'osm_name', 'floors', 'floors_src', 'height_m', 'height_src', 'ground_m',
  'ground_src', 'has_indoor', 'extrude_m', 'extrude_src']);
const campusesJson = load('campuses.json');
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
  }
}

for (const r of results) console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.detail ? `  [${r.detail}]` : ''}`);
const failed = results.filter((r) => !r.ok).length;
console.log(`data_check: ${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
