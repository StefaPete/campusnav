// P Building navigator: map, floors, search, room card, route panel, location; campus switcher,
// basemap, hillshade, contours and 3D terrain (Phase 2b); campus buildings as extrusions with code
// labels and the indoor-available marker; campus view (zoom < 17.5) and building view (>= 17.5: indoor
// layers and floor selector, other buildings faded), building popups, Enter building, building search; building data
// full (local) -> public (OSM / MS, published) -> none (Phase 2c). All app campuses with a selector, per-campus
// map limits (js/limits.js), search and routing within the selected campus only (Phase 2d). Point-to-point
// routing over P + the outdoor network with an elevation profile at the outdoor_routing campus (Phase 2f);
// over the outdoor network alone at the other outdoor_routing campuses, one graph per campus (Phase 2h: City East).
// Phase 3a slice 2a: a campus's indoor building from local plan files (data/campus/<ID>/indoor/, optional, never
// published: City West Kaurna) merged into its outdoor network at load, with its rooms, floors and search.
import * as maplibregl from '../vendor/maplibre-gl/maplibre-gl.mjs';
import { basemapStyle, contourLayers, HILLSHADE_EXAGGERATION } from './basemap.js';
import { bboxCentre, createLimits, startCampus } from './limits.js';
import { cutLine, edgeLine, loadGraph, route } from './router.js';
import { combineIndoor, loadIndoor, loadMerged, outdoorGraph, snap, snapFootprint } from './outdoor.js';
import { anchorIn, boxHitsHull, buildingsIn, cameraOf, corridor, gridIn, hull, labelSize, localFrame, occluders, prepareBuildings, toScreen } from './occlude.js';
import { PROFILE_KINDS, profileData, renderProfile } from './profile.js';
import { loadScan, photoLayer } from './cloud.js';
import { floorEnd, nearestAlong, nextScanned, pointAt, poseAt, shownAt, stepAt, stepStarts, walkLine } from './walk.js';
import { createWalkView } from './walkview.js';
import { search, findRoom } from './search.js';

const ROUTE = '#d4007a';
export const APP_VERSION = '2026-12-14'; // shown in feedback reports
const FEEDBACK_ENDPOINT = 'https://campusnav-feedback.speters-tum.workers.dev/feedback'; // Worker (StefaPete/campusnav-feedback/worker)
const TURNSTILE_JS = 'https://challenges.cloudflare.com/turnstile/v0/api.js';
// local runs never use the real widget (its hostnames: stefapete.github.io only): Cloudflare's public always-pass test sitekey
// (pair it with the test secret 1x0000000000000000000000000000000AA in a local Worker's .dev.vars)
const TURNSTILE_TEST_SITEKEY = '1x00000000000000000000AA';
const LOCAL_HOST = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
const CATEGORY_COLOURS = {
  office: '#a9c8ec', teaching: '#f6c86b', lab: '#cdb8ea', meeting: '#a9d9a0',
  circulation: '#e4e4e2', toilet: '#86d0c9', stair: '#e98b8b', lift: '#e98b8b',
  services: '#e9dfc8', storage: '#e9dfc8', amenity: '#f3dcc8', other: '#efece6',
  external: '#e3ead9', unnamed: '#efece6', unassigned: '#f1e3e3', // unassigned: an inferred <id>_(n) room (regularise v2)
};
const ROOM_COLOUR = ['match', ['get', 'category'], ...Object.entries(CATEGORY_COLOURS).flat(), '#efece6'];
const LEGEND = [['Office', 'office'], ['Teaching', 'teaching'], ['Lab', 'lab'], ['Meeting', 'meeting'],
  ['Circulation', 'circulation'], ['Toilet', 'toilet'], ['Stair / lift', 'stair'],
  ['Services / storage', 'services'], ['Amenity', 'amenity'], ['Other', 'other'], ['Unassigned (inferred)', 'unassigned']];
const CONNECTOR_NAMES = { lift: 'lift', stair_west: 'west stairs', stair_east: 'east stairs', stair_central: 'central stairs' };
const MAX_ACCURACY_M = 50;    // poorer GPS fixes are not used as a start
const MAX_DISTANCE_M = 2000;  // further away than this: not "near P Building"
const LABEL_MIN_ZOOM = 18.6;
// 3D on: every floor of the indoor buildings stacked (campuses.json floor_gap_m apart): slab + low walls per floor, the selected
// floor in full colours, the others as faint grey walls only (no room fill)
const SLAB_M = 0.3, STACK_WALL_M = 1.2, DEFAULT_FLOOR_GAP_M = 6;
const OTHER_FLOOR = { colour: '#aeb3ba', opacity: 0.22 }; // other floors in 3D: grey walls only (no room fill), faint (0.12 + 0.1, 2026-12-14)
const INDOOR_SWITCH_ZOOM = 17.5; // below: P as a footprint extrusion with its marker; from here: indoor layers
const STOREY_M = 3.8, DEFAULT_FLOORS = 2; // extrusion fallback for files without extrude_m
const MIN_EXTRUDE_M = 3;      // display only: no building drawn lower than this (data unchanged)
const BLDG_HEIGHT = ['max', MIN_EXTRUDE_M, ['coalesce', ['get', 'extrude_m'], ['get', 'height_m'],
  ['*', ['coalesce', ['get', 'floors'], DEFAULT_FLOORS], STOREY_M]]];
// with 3D terrain (Phase 2e): absolute roof level roof_ahd minus the DEM at MapLibre's centroid (ground_ctr_m)
const BLDG_HEIGHT_TERRAIN = ['case', ['all', ['==', ['typeof', ['get', 'roof_ahd']], 'number'],
  ['==', ['typeof', ['get', 'ground_ctr_m']], 'number']],
['max', MIN_EXTRUDE_M, ['-', ['get', 'roof_ahd'], ['get', 'ground_ctr_m']]], BLDG_HEIGHT];
// building labels: full name from the name zoom (per campus, City West densest), the code below it; sizes 14 px at z18 ->
// 11 px at the name zoom, code 11 -> 9 px down to the campus view
const LABEL_NAME_ZOOM_DEFAULT = 16.5, LABEL_NAME_ZOOM = { CITY_WEST: 17.2 };
function labelLayout(nz, modelled) {
  const code = modelled ? ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ['get', 'has_indoor']]
    : ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ''];
  const name = modelled ? ['coalesce', ['get', 'indoor_name'], ['get', 'bldg_name'], ['get', 'osm_name'], ['get', 'has_indoor']]
    : ['coalesce', ['get', 'bldg_name'], ['get', 'osm_name'], ['get', 'bldg_no'], ''];
  const full = modelled ? ['format', name, { 'font-scale': 1.1 }, '\n', {}, ['concat', 'indoor map', ['case', ['has', 'indoor_range'], ['concat', ' · ', ['get', 'indoor_range']], '']],
    { 'font-scale': 0.8 }] : name;
  return { 'text-field': ['step', ['zoom'], code, nz, full],
    'text-size': ['interpolate', ['linear'], ['zoom'], 15, 9, nz - 0.01, 11, nz, 11, Math.max(18, nz + 0.5), 14],
    'text-allow-overlap': false, 'text-padding': 2, 'text-max-width': 9,
    'symbol-sort-key': modelled ? 0 : ['case', ['to-boolean', ['get', 'bldg_no']], 1, 2] };
}
const PLAIN_LABELS = ['all', ['!', ['to-boolean', ['get', 'has_indoor']]],
  ['!=', ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ['get', 'bldg_name'], ''], '']]; // non-modelled buildings with a name or code
const BUILDING_ZOOM = 18.6;   // Enter building / building search: P fitted, at most this zoom
const NAME_SOURCES = { lookup: 'campus map', osm: 'OpenStreetMap' };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const dataUrl = (p) => new URL(`data/${p}`, location.href).href;

const [graphJson, rooms, levelsJson] = await Promise.all(
  ['graph.json', 'search.json', 'levels.json'].map((p) => fetch(dataUrl(p)).then((r) => r.json())));
// optional files: null if missing (campus building files are not published yet)
const optionalJson = (p) => fetch(dataUrl(p)).then((r) => (r.ok ? r.json() : null)).catch(() => null);
const campusesJson = await optionalJson('campuses.json');
// only enabled campuses are offered (Phase 2d: all six app campuses); the pilot campus has the indoor data (P)
const CAMPUSES = new Map((campusesJson?.campuses ?? []).filter((c) => c.enabled !== false).map((c) => [c.id, c]));
const PILOT = [...CAMPUSES.values()].find((c) => c.pilot)?.id ?? null;
const TILT_PITCH = 50; // the 3D toggle tilts to this (Phase 2d)
const MAX_PITCH_3D = 75; // 3D: the user may drag up to this; 2D: no tilt at all (maxPitch 0)
// Phase 2f: the pilot campus with outdoor_routing (Mawson Lakes, with P) routes over graph.json + its outdoor network
const OUTDOOR = [...CAMPUSES.values()].find((c) => c.outdoor_routing && c.outdoor_graph && c.pilot) ?? null;
const pilotNet = OUTDOOR ? await optionalJson(OUTDOOR.outdoor_graph) : null;
const PILOT_ROUTING = { json: pilotNet, graph: pilotNet
  ? loadMerged(graphJson, pilotNet, { groundM: OUTDOOR.pilot.ground_m, levels: levelsJson.levels })
  : loadGraph(graphJson) };
// Phase 2h: routing per campus (no navigation between campuses). Other outdoor_routing campuses load their network
// when selected (outdoor only until their floor plans arrive); campuses without one keep the pilot graph, no points.
const routingCache = new Map();
function routingFor(c) {
  if (!c || c.pilot || !c.outdoor_routing || !c.outdoor_graph) return Promise.resolve({ json: c?.pilot ? pilotNet : null, graph: PILOT_ROUTING.graph });
  if (!routingCache.has(c.id)) {
    const dir = `campus/${c.id}/indoor/`;
    routingCache.set(c.id, Promise.all([optionalJson(c.outdoor_graph), optionalJson(`${dir}index.json`)]).then(async ([json, idx]) => {
      if (!json) return { json: null, graph: PILOT_ROUTING.graph };
      // slice 2b: every indoor building of the campus, merged through its entrances (the first keeps its indices)
      const bs = idx?.buildings ?? [];
      const parts = await Promise.all(bs.map(async (b) => ({ b, graph: await optionalJson(dir + b.graph),
        overlay: b.overlay ? await optionalJson(dir + b.overlay) : null })));
      const ok = parts.filter((x) => x.graph);
      if (!ok.length) return { json, graph: outdoorGraph(json), indoors: [] };
      const { graph: kg, overlay: ov } = combineIndoor(ok.map((x) => ({ ...x, code: x.b.code, bridges: x.b.bridges })));
      let n0 = 0; // each building's indoor node range in the merged graph (step texts name its building)
      const indoors = ok.map((x) => ({ ...indoorOf(x.b, dir), nodeRange: [n0, (n0 += x.graph.nodes.length)] }));
      return { json, graph: loadIndoor(json, kg, ov), indoors };
    }));
  }
  return routingCache.get(c.id);
}
let { graph, json: outdoorJson } = PILOT_ROUTING; // of the selected campus (setCampus)
const SNAP_M = 50; // a chosen point farther than this from the network is not used
const byId = new Map(rooms.map((r) => [r.id, r]));
const duplicateNumbers = new Set(rooms.map((r) => r.number).filter((n, i, a) => a.indexOf(n) !== i));
const LEVELS = levelsJson.levels.map((l) => l.level).sort((a, b) => b - a); // top floor first
for (const r of rooms) r.bldg ??= 'P';
// indoor building of the selected campus (state.indoor): P at the pilot campus, a local plan-derived one elsewhere
// (indoorOf), else none.
const INDOOR_P = { code: 'P', name: 'P Building', levels: LEVELS, bounds: levelsJson.bounds, rooms,
  outlines: levelsJson.levels.map((l) => ({ level: l.level, outline: l.outline })),
  roomsUrl: dataUrl('rooms.geojson'), wallsUrl: dataUrl('walls.geojson') };
const P_LIST = [INDOOR_P], NO_INDOOR = []; // the pilot campus's indoor buildings (its files are the map sources at start)
function indoorOf(b, dir) {
  const rs = b.search.map((r) => ({ ...r, bldg: b.code }));
  for (const r of rs) byId.set(r.id, r);
  addLabels(rs);
  addLabels((b.labels ?? []).map((r) => ({ ...r, bldg: b.code, unassigned: true }))); // inferred <id>_(n) rooms: map label only, not searched
  return { id: b.id, code: b.code, name: b.name, alias: b.alias ?? [], levels: b.levels.map((l) => l.level).sort((x, y) => y - x), bounds: b.bounds,
    approximate: b.approximate === true, rooms: rs, outlines: b.levels, roomsUrl: dataUrl(dir + b.rooms), wallsUrl: dataUrl(dir + b.walls) };
}

// from / to: {id} a room, {node, label} a graph node (entrance), {at: [lon, lat], label, footprint?, note?} a point
// (snapped to the outdoor network when routing; footprint: a building without indoor data)
const state = { level: 1, from: null, to: null, selected: null, stepFree: false, result: null, tilt: false, indoor: null,
  indoors: P_LIST, // all indoor buildings of the selected campus
  entered: [], // entered buildings [{ind, level, own}], oldest first (at most MAX_ENTERED); state.indoor / state.level: the one last used
  parked: null, // photo view: the building the app itself would have entered (start view, route), seen from outside instead
  contours: false, buildings: [], campus: CAMPUSES.has(campusesJson?.default) ? campusesJson.default : CAMPUSES.keys().next().value ?? null };

let urlReady = false; // initFromUrl done: syncUrl may write the URL
let campusSet = false; // the first campus is set up (setCampus)
const metres = ([x0, y0], [x1, y1]) => Math.hypot((x1 - x0) * graph.kx, (y1 - y0) * graph.ky);
const outdoorOn = () => !!outdoorJson; // point routing on the selected campus
// layout (2026-12-17): 'sheet' (<= 600 px wide: bottom sheet), 'side' (landscape phone, height <= 500 px: left panel), 'desk'
const MQ_SHEET = matchMedia('(max-width: 600px)'), MQ_SIDE = matchMedia('(max-height: 500px) and (min-width: 601px) and (max-width: 1000px)');
const layout = () => (MQ_SHEET.matches ? 'sheet' : MQ_SIDE.matches ? 'side' : 'desk');
const isMobile = () => layout() !== 'desk';
const sheet = { snap: 'default', h: 0, w: 0, kb: 0, fit: null, t: 0 }; // mobile sheet state (setSheet)
// map padding beside the panel / sheet for fitBounds. MapLibre adds the map's current padding (cur) to it,
// so clamp the sum to leave >= 80 px of the canvas free (a tall sheet with the profile would otherwise
// make fitBounds fail on phones)
const padding = (cur = { top: 0, right: 0, bottom: 0, left: 0 }) => {
  const L = layout(), pr = $('panel').getBoundingClientRect();
  const p = L === 'sheet' ? { top: 60, right: 70, left: 20, bottom: (sheet.h || pr.height) + sheet.kb + 20 } // the visible map above the sheet
    : L === 'side' ? (sheet.snap === 'min' ? { top: pr.height + 20, right: 70, left: 20, bottom: 20 } : { top: 20, right: 70, bottom: 20, left: sheet.w + 20 })
    : { top: 60, right: 80, bottom: 60, left: $('panel').offsetWidth + 40 };
  const el = $('map'), h = (el.clientHeight || innerHeight) - cur.top - cur.bottom,
    w = (el.clientWidth || innerWidth) - cur.left - cur.right;
  if (p.top + p.bottom > h - 80) { p.top = Math.min(p.top, Math.max(0, (h - 80) / 2)); p.bottom = Math.max(0, h - 80 - p.top); }
  if (p.left + p.right > w - 80) { p.right = Math.min(p.right, Math.max(0, (w - 80) / 2)); p.left = Math.max(0, w - 80 - p.right); }
  return p;
};
const roomLabel = (r) => `${r.number}${r.name ? ` ${r.name.toLowerCase()}` : ''}`;

// ---------- map ----------
const pmProtocol = new pmtiles.Protocol(); // vendor/pmtiles/pmtiles.js (global)
maplibregl.addProtocol('pmtiles', pmProtocol.tile);
const map = new maplibregl.Map({
  container: 'map',
  style: basemapStyle(dataUrl),
  bounds: levelsJson.bounds,
  fitBoundsOptions: { padding: padding() },
  maxPitch: 0, // 2D at start: tilt only in 3D mode
  attributionControl: { compact: true, customAttribution: '<a href="#about" class="about-link">Data &amp; attribution</a>' },
});
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'bottom-right');
const photoCredit = document.querySelector('.maplibregl-ctrl-bottom-right').appendChild(document.createElement('div')); // owner of the aerial photo in the photo view
photoCredit.id = 'photo-credit';
photoCredit.hidden = true;
map.touchPitch.disable();
window.campusnav = { map, state, get graph() { return graph; }, visibleCentre: () => visibleCentre(), appStateUrl: () => appStateUrl(), get flatBuildings() { return occ.ids.map((i) => occ.data.features[i].properties); },
  get scans() { return scans; }, get walk() { return walker; },
  get hiddenLabels() { return occ.hidden.map((i) => occ.data.features[i].properties); } }; // handle for debugging and checks

const empty = { type: 'FeatureCollection', features: [] };
// entered buildings (2026-12-15; replace the campus-wide floor and the dark "no such floor" footprints): only entered buildings
// show indoor floors, each at its own floor; nothing entered -> no indoor floors at any zoom. At most two; a third replaces the
// one entered first.
const MAX_ENTERED = 2;
const BLDG = ['coalesce', ['get', 'bldg'], 'P']; // P's own files carry no building code
const NONE = ['==', ['get', 'level'], -9999];
const enteredCodes = () => state.entered.map((e) => e.ind.code);
const onLevel = () => (state.entered.length
  ? ['any', ...state.entered.map((e) => ['all', ['==', BLDG, e.ind.code], ['==', ['get', 'level'], e.level]])] : NONE);
const levelOf = (code) => state.entered.find((e) => e.ind.code === code)?.level;
const scans = new Map(); // building code -> its laser scan's manifest (Round 16), {} while asked for or without one
// all floors of the campus's indoor buildings, top first (3D: floor heights above the campus's lowest floor)
const campusLevels = () => {
  const set = new Set((state.indoors?.length ? state.indoors : [INDOOR_P]).flatMap((i) => i.levels));
  return [...set].sort((a, b) => b - a);
};
// a building's floors as ranges; a dropped (missing) floor shows as a gap: "L2–L3, L5–L6" (2026-12-14)
const levelRange = (ind) => {
  const ls = [...ind.levels].sort((a, b) => a - b), out = [];
  for (const l of ls) { const r = out[out.length - 1]; if (r && l === r[1] + 1) r[1] = l; else out.push([l, l]); }
  return out.map(([a, b]) => (a === b ? `L${a}` : `L${a}–L${b}`)).join(', ');
};

map.on('load', () => {
  // app layers go under the basemap labels; building labels, route ends and the blue dot above them
  const under = map.getStyle().layers.find((l) => l.type === 'symbol')?.id;
  const add = (layer, top = false) => map.addLayer(layer, top ? undefined : under);
  map.addSource('outline', { type: 'geojson', data: outlineData(INDOOR_P) });
  map.addSource('rooms', { type: 'geojson', data: dataUrl('rooms.geojson') });
  // no tile simplification: simplified many-holed wall polygons triangulate wrongly below zoom ~18.5
  map.addSource('walls', { type: 'geojson', data: dataUrl('walls.geojson'), tolerance: 0 });
  for (const id of ['route', 'ends', 'me', 'contours', 'walk-net', 'profile-pt']) map.addSource(id, { type: 'geojson', data: empty });
  map.addSource('campus-bldg', { type: 'geojson', data: empty,
    attribution: 'Buildings © OpenStreetMap contributors, Microsoft Building Footprints (ODbL)' });
  map.addSource('campus-bldg-pt', { type: 'geojson', data: empty }); // label anchors: one point per building
  for (const l of contourLayers()) add({ ...l, layout: { ...l.layout, visibility: 'none' } });
  // campus buildings (file may be missing): light-grey extrusions (flat at pitch 0); the building with
  // indoor data (has_indoor) is drawn as its footprint only below INDOOR_SWITCH_ZOOM
  const indoor = ['to-boolean', ['get', 'has_indoor']];
  const height = BLDG_HEIGHT;
  // building view: other buildings fade to 35 %, P's extrusion fades out (zoom-driven; opacity cannot be data-driven)
  const fade = (from, to, z0, z1) => ['interpolate', ['linear'], ['zoom'], z0, from, z1, to];
  // university buildings darker (full data); public data has no au_building: all darker
  const bcol = ['case', ['any', ['to-boolean', ['get', 'au_building']], ['has', 'src_id']], '#d6d3cc', '#e4e2dd'];
  add({ id: 'campus-bldg-3d', type: 'fill-extrusion', source: 'campus-bldg', filter: ['!', indoor], layout: { visibility: 'none' }, // 3D mode
    paint: { 'fill-extrusion-color': bcol, 'fill-extrusion-height': height, 'fill-extrusion-opacity': fade(0.51, 0.21, 17, 18) } }); // 0.6 x (0.85, 0.35): more transparent (2026-12-14)
  // 2D mode: the non-modelled buildings flat (fill + outline)
  add({ id: 'campus-bldg-flat', type: 'fill', source: 'campus-bldg', filter: ['!', indoor],
    paint: { 'fill-color': bcol, 'fill-opacity': fade(0.9, 0.4, 17, 18) } });
  add({ id: 'campus-bldg-flat-line', type: 'line', source: 'campus-bldg', filter: ['!', indoor],
    paint: { 'line-color': '#b5b1a8', 'line-width': 0.8, 'line-opacity': fade(1, 0.5, 17, 18) } });
  // modelled buildings: 2D flat (footprint fill + outline, like the others), 3D extruded (-3d); no extrusion in 2D (2026-12-15)
  add({ id: 'campus-bldg-indoor-3d', type: 'fill-extrusion', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    layout: { visibility: 'none' }, paint: { 'fill-extrusion-color': '#e7b3cf', 'fill-extrusion-height': height,
      'fill-extrusion-opacity': fade(0.9, 0.3, 17, INDOOR_SWITCH_ZOOM) } });
  add({ id: 'campus-bldg-indoor', type: 'fill', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'fill-color': '#e7b3cf', 'fill-opacity': fade(0.9, 0.4, 17, INDOOR_SWITCH_ZOOM) } });
  add({ id: 'campus-bldg-indoor-line', type: 'line', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'line-color': '#b07a98', 'line-width': 0.8 } });
  // building view: modelled buildings not entered stay footprints / extrusions (filter set in applyLevel)
  add({ id: 'campus-bldg-indoor-out-3d', type: 'fill-extrusion', source: 'campus-bldg', filter: indoor, minzoom: INDOOR_SWITCH_ZOOM,
    layout: { visibility: 'none' }, paint: { 'fill-extrusion-color': '#e7b3cf', 'fill-extrusion-height': height, 'fill-extrusion-opacity': 0.3 } });
  add({ id: 'campus-bldg-indoor-out', type: 'fill', source: 'campus-bldg', filter: indoor, minzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'fill-color': '#e7b3cf', 'fill-opacity': 0.4 } });
  add({ id: 'campus-bldg-indoor-out-line', type: 'line', source: 'campus-bldg', filter: indoor, minzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'line-color': '#b07a98', 'line-width': 0.8 } });
  // 3D: buildings between the viewer and the entered floors / the route, drawn flat (updateOccluders)
  const flatNow = ['in', ['get', 'occ_id'], ['literal', []]];
  add({ id: 'campus-bldg-occ', type: 'fill', source: 'campus-bldg', filter: flatNow, layout: { visibility: 'none' },
    paint: { 'fill-color': ['case', indoor, '#e7b3cf', bcol], 'fill-opacity': fade(0.9, 0.4, 17, 18) } });
  add({ id: 'campus-bldg-occ-line', type: 'line', source: 'campus-bldg', filter: flatNow, layout: { visibility: 'none' },
    paint: { 'line-color': ['case', indoor, '#b07a98', '#b5b1a8'], 'line-width': 0.8 } });
  add({ id: 'outline-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'outline',
    paint: { 'fill-color': '#ffffff', 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'outline-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'outline', paint: { 'line-color': '#9a968e', 'line-width': 1 } });
  add({ id: 'rooms-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'rooms',
    paint: { 'fill-color': ROOM_COLOUR, 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'rooms-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'rooms', paint: { 'line-color': '#b9b4aa', 'line-width': 0.6 } });
  add({ id: 'walls-flat', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'walls', paint: { 'fill-color': '#5b5f66' } });
  // stacked floors (3D on): selected floor (-3d) and the other floors (-3d-other); heights set in applyStack
  const stack = (id, source, extra, opacity) => add({ id, minzoom: INDOOR_SWITCH_ZOOM, type: 'fill-extrusion', source,
    layout: { visibility: 'none' }, paint: { 'fill-extrusion-opacity': opacity, 'fill-extrusion-base': 0, 'fill-extrusion-height': 1, ...extra } });
  stack('rooms-3d', 'rooms', { 'fill-extrusion-color': ROOM_COLOUR }, 1);
  stack('walls-3d', 'walls', { 'fill-extrusion-color': '#8d929b' }, 1);
  // photo view from outside: walls and roof behind the scanned facade (setBodies)
  map.addSource('photo-body', { type: 'geojson', data: empty });
  for (const [id, colour, lo, hi] of [['photo-walls', ['get', 'wall'], ['get', 'lo'], ['get', 'hi']], ['photo-roof', '#cbc8c1', ['get', 'hi'], ['+', ['get', 'hi'], 0.15]]]) {
    add({ id, type: 'fill-extrusion', source: 'photo-body', paint: { 'fill-extrusion-color': colour, 'fill-extrusion-base': lo, 'fill-extrusion-height': hi } });
  }
  map.addSource('route3d', { type: 'geojson', data: empty });
  stack('route-3d', 'route3d', { 'fill-extrusion-color': ROUTE }, 0.95);
  stack('room-hl-3d', 'rooms', { 'fill-extrusion-color': ROUTE }, 0.9);
  // last: see-through walls drawn earlier would block the selected floor and the route behind them (depth test), 2026-12-22
  stack('walls-3d-other', 'walls', { 'fill-extrusion-color': OTHER_FLOOR.colour }, OTHER_FLOOR.opacity);
  add({ id: 'room-hl', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'rooms', paint: { 'line-width': 3, 'line-color': '#222' } });
  // outdoor walking network (Phase 2f): shown while choosing a point on the map
  add({ id: 'walk-net', type: 'line', source: 'walk-net', layout: { visibility: 'none', 'line-cap': 'round' },
    paint: { 'line-color': '#2e7d32', 'line-width': ['match', ['get', 'kind'], 'steps', 3.5, 1.6], 'line-opacity': 0.75 } });
  add({ id: 'route-other', type: 'line', source: 'route', layout: { 'line-cap': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 3, 'line-opacity': 0.35, 'line-dasharray': [1.5, 1.5] } });
  add({ id: 'route-casing', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ffffff', 'line-width': 9 } });
  add({ id: 'route-active', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 5 } });
  const labelPaint = { 'text-color': '#4a4740', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 };
  // labels by zoom (2026-12-14): the full name from the campus's name zoom (labelZoom), below it the code; never overlapping
  // (collision, 2 px padding); modelled buildings' labels are placed first (their layer above, sort key), others may drop out
  add({ id: 'campus-bldg-label', type: 'symbol', source: 'campus-bldg-pt', minzoom: 15, filter: PLAIN_LABELS,
  layout: { ...labelLayout(LABEL_NAME_ZOOM_DEFAULT, false), 'text-font': ['Noto Sans Medium'] }, paint: labelPaint }, true);
  add({ id: 'campus-bldg-indoor-label', type: 'symbol', source: 'campus-bldg-pt', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    layout: { ...labelLayout(LABEL_NAME_ZOOM_DEFAULT, true), 'text-font': ['Noto Sans Medium'] },
    paint: { ...labelPaint, 'text-color': ROUTE } }, true);
  add({ id: 'campus-bldg-indoor-label-out', type: 'symbol', source: 'campus-bldg-pt', filter: indoor, minzoom: INDOOR_SWITCH_ZOOM,
    layout: { ...labelLayout(LABEL_NAME_ZOOM_DEFAULT, true), 'text-font': ['Noto Sans Medium'] },
    paint: { ...labelPaint, 'text-color': ROUTE } }, true);
  map.addLayer({ id: 'ends', type: 'circle', source: 'ends', paint: {
    'circle-radius': 7, 'circle-stroke-width': 3, 'circle-stroke-color': ROUTE,
    'circle-color': ['match', ['get', 'role'], 'to', ROUTE, '#ffffff'],
  } });
  map.addLayer({ id: 'me', type: 'circle', source: 'me', paint: {
    'circle-radius': 8, 'circle-color': '#1a73e8', 'circle-stroke-width': 3, 'circle-stroke-color': '#ffffff' } });
  map.addLayer({ id: 'profile-pt', type: 'circle', source: 'profile-pt', paint: {
    'circle-radius': 6, 'circle-color': '#222222', 'circle-stroke-width': 2, 'circle-stroke-color': '#ffffff' } });

  map.on('click', 'rooms-fill', (e) => {
    if (state.choosing) return;
    const room = byId.get(e.features[0].properties.room_id);
    if (room) openCard(room, e.lngLat);
  });
  map.on('mouseenter', 'rooms-fill', () => { map.getCanvas().style.cursor = 'pointer'; });
  map.on('mouseleave', 'rooms-fill', () => { map.getCanvas().style.cursor = ''; });
  // popups only for modelled (indoor) buildings; a click on any other building does nothing (2026-12-14)
  for (const id of ['campus-bldg-indoor', 'campus-bldg-indoor-out', 'campus-bldg-indoor-3d', 'campus-bldg-indoor-out-3d', 'campus-bldg-occ', 'photo-walls', 'photo-roof']) {
    map.on('click', id, (e) => {
      if (state.choosing || !e.features[0].properties.has_indoor) return;
      if (map.queryRenderedFeatures(e.point, { layers: ['rooms-fill'] }).length) return; // rooms first
      openBuilding(e.features[0].properties, e.lngLat);
    });
    map.on('mouseenter', id, (e) => { if (!state.choosing && e.features[0].properties.has_indoor) map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', id, () => { if (!state.choosing) map.getCanvas().style.cursor = ''; });
  }
  map.on('zoom', updateLabels);
  // Phase 2f: choose on map (next click), right-click / long-press menu "Route from here / to here"
  map.on('click', (e) => {
    if (!state.choosing) return;
    const which = state.choosing;
    endChoose();
    setPoint(which, e.lngLat);
  });
  map.on('contextmenu', (e) => openPointMenu(e.lngLat, e.point));
  map.on('click', () => { if (Date.now() - menuAt > 700) pmenu.remove(); });
  onLongPress(openPointMenu);
  // compact attribution: MapLibre opens it on load; folded on every screen size (the (i) button, a <summary>
  // reachable by keyboard, opens it with the Data & attribution link)
  map.once('idle', () => document.querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show'));

  applyLevel();
  // the campus (and its routing graph) first, so coordinate deep links snap to that campus's network (Phase 2h)
  initCampus().then(initFromUrl);
});

// ---------- campus selector and limits (Phase 2b, 2d) ----------
// No navigation between campuses (AGENTS.md): a switch is a view change and clears From / To.
let limits = null;
const STORE_KEY = 'campusnav.campus';
const remembered = () => { try { return localStorage.getItem(STORE_KEY); } catch { return null; } };
const remember = (id) => { try { localStorage.setItem(STORE_KEY, id); } catch { /* storage blocked: not remembered */ } };

// hillshade faded out below the campus fit zoom (over one zoom level), so the edge of the DEM coverage does not
// show as a hard line when zoomed out (Phase 2g)
function fadeHillshade() {
  const f = limits?.fitZoom();
  if (!f || !map.getLayer('hillshade')) return;
  map.setPaintProperty('hillshade', 'hillshade-exaggeration',
    ['interpolate', ['linear'], ['zoom'], f - 1, 0, f, HILLSHADE_EXAGGERATION]);
}

async function initCampus() {
  if (!CAMPUSES.size) { $('campus').hidden = true; campusSet = true; enter(INDOOR_P); return; }
  $('campus').hidden = CAMPUSES.size < 2; // one enabled campus: no selector
  $('campus').innerHTML = [...CAMPUSES.values()].map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join('');
  limits = createLimits(map, { LngLat: maplibregl.LngLat, extra: campusesJson.min_zoom_extra_levels, onApply: fadeHillshade });
  // room link -> pilot campus; ?campus= -> remembered -> default
  const id = startCampus({ params: new URLSearchParams(location.search), stored: remembered(), ids: [...CAMPUSES.keys()],
    pilot: PILOT, fallback: campusesJson.default, isPilotRoom: (v) => !!findRoom(rooms, v) });
  // the pilot campus opens on P (the start view, room links); another campus whole, at its min zoom
  $('campus').onchange = (e) => setCampus(e.target.value, { move: 'fly' });
  await setCampus(id, { move: id === PILOT ? 'none' : 'jump' });
}

function clearTrip() {
  endChoose();
  pmenu.remove();
  state.from = null;
  state.to = null;
  state.selected = null;
  popup.remove();
  bpopup?.remove();
  showMessage('');
  update();
}

// move: 'fly' (user switch: relaxed limits while flying), 'jump' (start), 'none' (start on P)
async function setCampus(id, { move }) {
  const c = CAMPUSES.get(id);
  if (move === 'fly' && id !== state.campus) clearTrip();
  state.campus = id;
  $('campus').value = id;
  remember(id);
  if (move === 'fly') limits.flyTo(c, { offset: visibleOffset() });
  else {
    limits.set(c);
    if (move === 'jump') map.easeTo({ center: bboxCentre(c.aoi_bbox), zoom: limits.startZoom(), offset: visibleOffset(), duration: 0 });
  }
  // building data: full (local, campus codes and names) -> public (OSM / MS footprints, OSM names) -> none
  // contours only where campuses.json lists them (Phase 2g: WAITE); elsewhere no button and no layer data
  $('contours').hidden = !c.contours;
  if (!c.contours && state.contours) setContours(false);
  const [contours, full, rt] = await Promise.all([c.contours ? optionalJson(c.contours) : null, optionalJson(c.buildings),
    routingFor(c)]);
  const buildings = full ?? (c.buildings_public ? await optionalJson(c.buildings_public) : null);
  if (state.campus !== id) return; // switched again meanwhile
  ({ graph, json: outdoorJson } = rt);
  const indoors = c.pilot ? P_LIST : rt.indoors?.length ? rt.indoors : NO_INDOOR;
  if (buildings) for (const ind of indoors) if (ind !== INDOOR_P) markIndoor(buildings, ind);
  if (indoors !== state.indoors) {
    state.indoors = indoors;
    const d = await campusIndoorData(indoors);
    if (state.campus !== id) return;
    map.getSource('rooms').setData(d.rooms);
    map.getSource('walls').setData(d.walls);
    map.getSource('outline').setData(outlineData(indoors));
  }
  // nothing entered on a campus switch; the pilot campus opens on P (its start view), so P is entered there
  campusSet = true;
  state.entered = [];
  state.indoor = null;
  if (indoors === P_LIST) enter(INDOOR_P, move === 'fly' ? undefined : state.level); else applyLevel();
  const nz = LABEL_NAME_ZOOM[id] ?? LABEL_NAME_ZOOM_DEFAULT;
  for (const [layer, mod] of [['campus-bldg-label', false], ['campus-bldg-indoor-label', true], ['campus-bldg-indoor-label-out', true]]) {
    for (const [k, v] of Object.entries(labelLayout(nz, mod))) map.setLayoutProperty(layer, k, v);
  }
  // walking network (with any local overlay paths and the splits at its joins)
  map.getSource('walk-net').setData(outdoorJson ? { type: 'FeatureCollection', features: graph.geom.flatMap((g, i) => (g ? [{
    type: 'Feature', properties: { kind: graph.edges[i][4] },
    geometry: { type: 'LineString', coordinates: g.map(([x, y]) => [x, y]) } }] : [])) } : empty);
  map.getSource('contours').setData(contours ?? empty);
  buildings?.features.forEach((f, i) => { f.properties.occ_id = i; });
  map.getSource('campus-bldg').setData(buildings ?? empty);
  map.getSource('campus-bldg-pt').setData({ type: 'FeatureCollection', features: (buildings?.features ?? []).map((f) => ({ type: 'Feature',
    properties: f.properties, geometry: { type: 'Point', coordinates: anchorIn(f.geometry) } })) });
  state.bldgData = buildings;
  resetOccluders();
  for (const k of ['from', 'to']) $(`${k}-pick`).hidden = !outdoorOn();
  updateHints(); // From / To hints of this campus
  state.campusData = { contours: !!contours, buildings: full ? 'full' : buildings ? 'public' : 'none' };
  // modelled buildings by their indoor name (index.json, e.g. "101 Currie" for AU, 2026-12-15)
  const named = (p) => ({ code: full ? p.bldg_no ?? '' : '', name: p.indoor_name ?? (full ? p.bldg_name : p.osm_name) ?? '' });
  // search aliases: the indoor building's name (e.g. Sports Science Hub), its index.json aliases and the OSM name
  // (South Australian Sports Institute)
  const aliasOf = (p) => indoors.find((i) => i.code === p.has_indoor)?.alias ?? [];
  state.buildings = (buildings?.features ?? []).map((f) => ({ kind: 'building', ...named(f.properties),
    alias: [f.properties.indoor_name, f.properties.osm_name, f.properties.bldg_name, ...aliasOf(f.properties)]
      .filter((s, i, a) => typeof s === 'string' && s && a.indexOf(s) === i),
    props: f.properties, center: centre(f.geometry) })).filter((b) => b.code || b.name || b.alias.length);
  applyTerrain();
  const u = new URL(location.href);
  if (id === campusesJson.default) u.searchParams.delete('campus'); else u.searchParams.set('campus', id);
  history.replaceState(null, '', u.href.replace(/%2C/gi, ',')); // readable lat,lng (Phase 2f)
}

// rooms and walls of all the campus's plan-derived indoor buildings, each feature tagged with its building code
// (bldg) for the per-building floor filter; P alone: its files as URLs
async function campusIndoorData(list) {
  if (!list.length || (list.length === 1 && list[0] === INDOOR_P)) return { rooms: list[0]?.roomsUrl ?? empty, walls: list[0]?.wallsUrl ?? empty };
  const fc = async (key) => ({ type: 'FeatureCollection', features: (await Promise.all(list.map((i) => fetch(i[key])
    .then((r) => r.json()).then((x) => x.features.map((f) => ({ ...f, properties: { ...f.properties, bldg: i.code } }))))))
    .flat() });
  const [rooms, walls] = await Promise.all([fc('roomsUrl'), fc('wallsUrl')]);
  return { rooms, walls };
}
// enter a building (2026-12-15): at `level` if it has it, else the floor it shows (a new entry: its lowest); entering it again makes
// it the newest; a third replaces the one entered first ("Left <name>"). focus: it becomes state.indoor / state.level.
// own: the user's own wish (Enter building, a room searched for); only this leads inside in the photo view (Stefan, 2026-12-24)
function enter(ind, level, { focus = true, own = false } = {}) {
  if (!ind) return;
  let e = state.entered.find((x) => x.ind === ind);
  if (!e && !own && photoCodes().includes(ind.code)) { state.parked = { ind, level: level ?? state.parked?.level }; applyLevel(); return; }
  if (state.parked?.ind === ind) { level ??= state.parked.level; state.parked = null; }
  if (e) state.entered.splice(state.entered.indexOf(e), 1);
  else {
    e = { ind, level: Math.min(...ind.levels), own };
    if (state.entered.length >= MAX_ENTERED) toast(`Left ${state.entered.shift().ind.name}`);
  }
  state.entered.push(e);
  e.own ||= own;
  if (ind.levels.includes(level)) e.level = level;
  if (focus || !state.indoor || !state.entered.some((x) => x.ind === state.indoor)) { state.indoor = ind; state.level = e.level; }
  applyLevel();
}
// exit a building: its floors hidden, its row removed
function leave(code) {
  state.entered = state.entered.filter((e) => e.ind.code !== code);
  state.parked = null;
  if (state.indoor?.code === code) {
    const last = state.entered[state.entered.length - 1];
    state.indoor = last?.ind ?? null;
    if (last) state.level = last.level;
  }
  applyLevel();
}
// enter the campus indoor building with this code (a room, footprint or route end in it)
function useBuilding(code, level, opts) {
  const ind = state.indoors.find((i) => i.code === code);
  if (ind) enter(ind, level, opts);
}
let toastTimer = 0;
function toast(text) {
  const t = $('toast');
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2500);
}
// the building of a graph node (indoor nodes come first; each campus building has its node range, P at the pilot none)
function indOfNode(n) {
  if (n == null || n >= (graph.outdoor?.node0 ?? graph.n)) return null;
  return state.indoors.find((i) => i.nodeRange && n >= i.nodeRange[0] && n < i.nodeRange[1])
    ?? (state.indoors.length === 1 && !state.indoors[0].nodeRange ? state.indoors[0] : null);
}
const edgeBldg = (edge) => { const [a, b] = graph.edges[edge]; return (indOfNode(a) ?? indOfNode(b))?.code ?? ''; };
// a building's graph may hold nodes at a level it publishes no floor for (SA: the invented ground entrance and footpath to its
// lift, 2026-12-15): those count as outdoors
const ownFloor = (code, level) => !code || (state.indoors.find((i) => i.code === code)?.levels.includes(level) ?? true);
const allRooms = () => state.indoors.flatMap((i) => i.rooms); // search: all buildings of the selected campus
const indoorAt = (lon, lat) => state.indoors.find((i) => insidePolygon(lowest(i).outline, lon, lat)) ?? null;
function outlineData(list) {
  if (list && !Array.isArray(list)) list = [list];
  return { type: 'FeatureCollection', features: (list ?? []).flatMap((ind) => ind.outlines.map((l) => ({ type: 'Feature',
    properties: { level: l.level, bldg: ind.code }, geometry: l.outline }))) };
}
// footprint of a plan-derived indoor building: has_indoor (its code) on the feature with its bldg_uid (full data),
// else on the footprint covering most of its lowest floor outline (public data; sampled on a 12 x 12 grid, so a
// concave building whose bbox centre lies outside it still finds its footprint)
function markIndoor(fc, ind) {
  const f = fc.features.find((x) => x.properties.bldg_uid === ind.id) ?? bestFootprint(fc, lowest(ind).outline);
  if (!f) return;
  const mark = { has_indoor: ind.code, indoor_name: ind.name ?? ind.code, indoor_range: levelRange(ind) };
  // one footprint record for two modelled buildings (N and ER; full data: CS and HH, the same geometry twice): each gets its
  // own lowest floor outline, so both keep their label, popup and Enter building
  const same = (x) => x !== f && x.properties.has_indoor && JSON.stringify(x.geometry) === JSON.stringify(f.geometry);
  const other = f.properties.has_indoor && f.properties.has_indoor !== ind.code ? f : fc.features.find(same);
  if (other) {
    const o = state.indoors?.find((i) => i.code === other.properties.has_indoor) ?? marked.get(other.properties.has_indoor);
    if (o) other.geometry = lowest(o).outline;
  }
  marked.set(ind.code, ind);
  if (other === f) fc.features.push({ ...f, id: undefined, properties: { ...f.properties, bldg_uid: ind.id, ...mark }, geometry: lowest(ind).outline });
  else { Object.assign(f.properties, mark); if (other) f.geometry = lowest(ind).outline; }
}
const marked = new Map(); // code -> building already on a footprint
const lowest = (ind) => ind.outlines.reduce((a, b) => (a.level < b.level ? a : b));
function bbox(g) {
  const pts = (g.type === 'Polygon' ? [g.coordinates] : g.coordinates).flatMap((p) => p[0]);
  const xs = pts.map((c) => c[0]), ys = pts.map((c) => c[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}
function bestFootprint(fc, outline) {
  const [x0, y0, x1, y1] = bbox(outline), N = 12, pts = [];
  for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) {
    const x = x0 + (i + 0.5) * (x1 - x0) / N, y = y0 + (j + 0.5) * (y1 - y0) / N;
    if (insidePolygon(outline, x, y)) pts.push([x, y]);
  }
  let best = null, bn = 0;
  for (const f of fc.features) {
    const [a0, b0, a1, b1] = bbox(f.geometry);
    if (a1 < x0 || a0 > x1 || b1 < y0 || b0 > y1) continue;
    const n = pts.filter(([x, y]) => insidePolygon(f.geometry, x, y)).length;
    if (n > bn) { bn = n; best = f; }
  }
  return best;
}

// ---------- floors ----------
// the floor of an entered building (default: the one last used); a building not entered is entered at that floor
function setLevel(level, code = state.indoor?.code) {
  const e = state.entered.find((x) => x.ind.code === code);
  if (!e) { if (code) useBuilding(code, level); return; }
  if (e.ind.levels.includes(level)) e.level = level;
  state.indoor = e.ind;
  state.level = e.level;
  applyLevel();
}

// stacked floors: floor index = level - the campus's lowest level; floor base = index x floor_gap_m
function applyStack(f = onLevel()) {
  if (!map.getLayer('rooms-3d')) return;
  const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M;
  const base = ['*', ['max', 0, ['-', ['get', 'level'], Math.min(...campusLevels())]], gap];
  const ids = [state.from?.id, state.to?.id, state.selected].filter(Boolean);
  // the photo view: the scan's picture of the floor lies on the rooms (js/cloud.js); no room colours, start and destination are points, the
  // room under the pointer is lit; open-air parts of the plan belong to the scanned surroundings
  const scanned = ['in', BLDG, ['literal', photoFloors()]], over = ['==', ['get', 'room_id'], hovered ?? ''];
  const hl = ['all', f, ['case', scanned, over, ['in', ['get', 'room_id'], ['literal', ids]]]];
  for (const [id, filter, lo, hi] of [
    ['rooms-3d', ['all', f, ['!', ['all', scanned, ['==', ['get', 'category'], 'external']]]], base, ['+', base, SLAB_M]],
    ['walls-3d', f, ['+', base, SLAB_M], ['+', base, SLAB_M + STACK_WALL_M]],
    // the other floors of the entered buildings only
    ['walls-3d-other', ['all', ['in', BLDG, ['literal', enteredCodes().filter((c) => !photoFloors().includes(c))]], ['!', f]], ['+', base, SLAB_M], ['+', base, SLAB_M + STACK_WALL_M]],
    ['route-3d', ['!=', ['get', 'bldg'], ''], ['+', base, SLAB_M + 0.1], ['+', base, SLAB_M + 0.7]],
    ['room-hl-3d', hl, ['+', base, SLAB_M], ['+', base, SLAB_M + 0.2]]]) {
    map.setFilter(id, filter);
    map.setPaintProperty(id, 'fill-extrusion-base', lo);
    map.setPaintProperty(id, 'fill-extrusion-height', hi);
  }
  if (photoFloors().length) { // the scan's own walls stand there: the plan's stay as a low rim
    map.setPaintProperty('walls-3d', 'fill-extrusion-height', ['+', base, ['case', ['in', BLDG, ['literal', photoFloors()]], SLAB_M + 0.12, SLAB_M + STACK_WALL_M]]);
    map.setPaintProperty('route-3d', 'fill-extrusion-height', ['+', base, SLAB_M + 0.2]); // a flat band on the photographed floor
  }
  map.setPaintProperty('rooms-3d', 'fill-extrusion-color', photoFloors().length ? ['match', BLDG, ...photoFloors().flatMap((c) => [c, scanFloorColour(c)]), ROOM_COLOUR] : ROOM_COLOUR);
  map.setPaintProperty('room-hl-3d', 'fill-extrusion-color', ['case', scanned, '#ffffff', ['==', ['get', 'room_id'], state.selected ?? ''], '#222222', ROUTE]);
  map.setPaintProperty('room-hl-3d', 'fill-extrusion-opacity', photoFloors().length ? 0.4 : 0.9);
  if (state.tilt) { // the route lines stay for the outdoor run; indoors the 3D strips are drawn
    for (const id of ['route-casing', 'route-active', 'route-other']) map.setFilter(id, ['==', ['get', 'bldg'], '']);
  }
}

function applyLevel() {
  if (!map.getLayer('rooms-fill')) return; // before map load
  wantScans(); // Round 16: the laser scan of a building just entered
  const f = onLevel(), codes = enteredCodes();
  for (const id of ['outline-fill', 'outline-line', 'rooms-fill', 'rooms-line', 'walls-flat']) map.setFilter(id, f);
  const out = ['all', ['to-boolean', ['get', 'has_indoor']], ['!', ['in', ['get', 'has_indoor'], ['literal', codes]]]];
  for (const id of ['campus-bldg-indoor-out', 'campus-bldg-indoor-out-line']) map.setFilter(id, out);
  applyOccluders(); // campus-bldg-indoor-out-3d, -label-out: the same without the buildings in the way / the labels over the floors
  // route parts outdoors, on an entered building's floor and in buildings not entered (their line only) are drawn active,
  // other floors dashed
  const active = ['any', ['==', ['get', 'bldg'], ''], f, ['!', ['in', ['get', 'bldg'], ['literal', codes]]]];
  for (const id of ['route-casing', 'route-active']) map.setFilter(id, active);
  map.setFilter('route-other', ['!', active]);
  applyStack(f);
  for (const [prop, on, off] of [['circle-opacity', 1, 0.35], ['circle-stroke-opacity', 1, 0.35]]) {
    map.setPaintProperty('ends', prop, ['case', active, on, off]);
  }
  const ids = [state.from?.id, state.to?.id, state.selected].filter(Boolean);
  map.setFilter('room-hl', ['all', f, ['in', ['get', 'room_id'], ['literal', ids]]]);
  map.setPaintProperty('room-hl', 'line-color', ['case', ['==', ['get', 'room_id'], state.selected ?? ''], '#222222', ROUTE]);
  renderFloorSel();
  renderStrip();
  updateLabels();
  updateOccluders();
  if (urlReady) syncUrl();
}

// ---------- 3D: buildings in the way are drawn flat (2026-12-22) ----------
// While floors are shown (a building entered, building view), every other building in the view corridor (from the viewer over the
// entered building to CORRIDOR.behind m past it) loses its extrusion (campus-bldg-occ: flat footprint) and gets it back when the
// view turns; for a route, the buildings that hide part of it. The others stay 3D.
const CORRIDOR = { side: 20, behind: 100 }; // m: kept free on both sides of the entered building / behind it (round 15)
const OCC_EVERY_MS = 120, OCC_HOLD_MS = 400; // recomputed while moving; a building stays flat this long after it last was in the way
const occ = { ids: [], seen: new Map(), last: 0, timer: 0, data: null, toLocal: null, bldgs: [], grids: new Map(), hidden: [], anchors: [] };
const bldgHeight = (p) => Math.max(MIN_EXTRUDE_M, p.extrude_m ?? p.height_m ?? (p.floors ?? DEFAULT_FLOORS) * STOREY_M);
function resetOccluders() {
  occ.data = state.bldgData;
  occ.seen.clear();
  occ.grids.clear();
  occ.ids = [];
  occ.hidden = [];
  const f = occ.data?.features ?? [];
  occ.toLocal = f.length ? localFrame(centre(f[0].geometry)) : null;
  occ.bldgs = f.length ? prepareBuildings(f, bldgHeight, occ.toLocal) : [];
  occ.anchors = f.map((x) => [...occ.toLocal(anchorIn(x.geometry)), 0]);
}
function applyOccluders() {
  const indoor = ['to-boolean', ['get', 'has_indoor']], flat = ['in', ['get', 'occ_id'], ['literal', occ.ids]];
  const out = ['all', indoor, ['!', ['in', ['get', 'has_indoor'], ['literal', enteredCodes()]]]];
  const up = (f) => (occ.ids.length ? ['all', f, ['!', flat]] : f);
  const block = (f) => (photoOutside().length ? ['all', f, ['!', ['in', ['get', 'has_indoor'], ['literal', photoOutside()]]]] : f); // not where the scan stands
  map.setFilter('campus-bldg-3d', up(['!', indoor]));
  map.setFilter('campus-bldg-indoor-3d', up(block(indoor)));
  map.setFilter('campus-bldg-indoor-out-3d', up(block(out)));
  for (const id of ['campus-bldg-occ', 'campus-bldg-occ-line']) map.setFilter(id, block(flat));
  const show = (f) => (occ.hidden.length ? ['all', f, ['!', ['in', ['get', 'occ_id'], ['literal', occ.hidden]]]] : f);
  map.setFilter('campus-bldg-label', show(PLAIN_LABELS));
  map.setFilter('campus-bldg-indoor-label-out', show(out));
}
// names of other buildings that would lie over the entered buildings' floors on screen (all their stacked floors): not shown
function labelsOverFloors(cam, view) {
  if (map.getZoom() < INDOOR_SWITCH_ZOOM || !state.entered.length) return [];
  const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M, lo = Math.min(...campusLevels()), zoom = map.getZoom();
  const hulls = state.entered.map(({ ind }) => hull(ind.outlines.flatMap(({ level, outline }) => {
    const z = Math.max(0, level - lo) * gap;
    return (outline.type === 'Polygon' ? [outline.coordinates] : outline.coordinates).flatMap((p) => p[0])
      .flatMap((c) => { const [x, y] = occ.toLocal(c); return [toScreen(cam, [x, y, z], view), toScreen(cam, [x, y, z + SLAB_M + STACK_WALL_M], view)]; });
  }).filter(Boolean)));
  const nz = LABEL_NAME_ZOOM[state.campus] ?? LABEL_NAME_ZOOM_DEFAULT, full = zoom >= nz, codes = enteredCodes(), out = [];
  const size = full ? Math.min(14, 11 + ((zoom - nz) / (Math.max(18, nz + 0.5) - nz)) * 3) : 11;
  occ.data.features.forEach(({ properties: p }, i) => {
    if (codes.includes(p.has_indoor)) return;
    const at = toScreen(cam, occ.anchors[i], view);
    if (!at) return;
    const code = p.bldg_no || p.osm_name || '', name = p.indoor_name ?? p.bldg_name ?? p.osm_name ?? code;
    const [w, h] = labelSize(!full ? [[code, 1]] : p.has_indoor ? [[name, 1.1], [`indoor map${p.indoor_range ? ` · ${p.indoor_range}` : ''}`, 0.8]] : [[name, 1]], size);
    if (hulls.some((q) => boxHitsHull([at[0] - w / 2 - 3, at[1] - h / 2 - 3, at[0] + w / 2 + 3, at[1] + h / 2 + 3], q))) out.push(i);
  });
  return out;
}
// what must stay visible, as [x, y, z]: the shown floor and the lowest floor of each entered building, and the route
function occlusionTargets() {
  const near = map.getZoom() >= INDOOR_SWITCH_ZOOM, pts = [];
  const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M, lo = Math.min(...campusLevels());
  const z = (level) => Math.max(0, level - lo) * gap + SLAB_M;
  if (near) for (const { ind, level } of state.entered) for (const l of new Set([level, Math.min(...ind.levels)])) {
    const key = `${ind.code}:${l}`;
    if (!occ.grids.has(key)) occ.grids.set(key, ind.outlines.filter((o) => o.level === l).flatMap((o) => gridIn(o.outline, occ.toLocal)));
    for (const [x, y] of occ.grids.get(key)) pts.push([x, y, z(l)]);
  }
  if (state.result?.found) for (const [a, b] of state.routeLine ?? []) {
    if (a[3] !== '' && !near) continue; // indoor strips are drawn in the building view only
    const p = occ.toLocal(a), q = occ.toLocal(b), n = Math.max(1, Math.ceil(Math.hypot(q[0] - p[0], q[1] - p[1]) / 5));
    for (let i = 0; i <= n; i++) pts.push([p[0] + ((q[0] - p[0]) * i) / n, p[1] + ((q[1] - p[1]) * i) / n, a[3] === '' ? 0 : z(a[2])]);
  }
  return pts;
}
function updateOccluders() {
  if (!map.getLayer('campus-bldg-occ')) return;
  clearTimeout(occ.timer);
  const now = performance.now(), wait = occ.last + OCC_EVERY_MS - now;
  if (wait > 0) { occ.timer = setTimeout(updateOccluders, wait); return; }
  occ.last = now;
  let hits = new Set(), hidden = [];
  const pts = state.tilt && occ.bldgs.length ? occlusionTargets() : [];
  if (pts.length) {
    const c = map.getCenter(), el = map.getContainer(), width = el.clientWidth, height = el.clientHeight;
    const cam = cameraOf({ center: [c.lng, c.lat], zoom: map.getZoom(), pitch: map.getPitch(), bearing: map.getBearing(),
      fov: map.getVerticalFieldOfView(), width, height }, occ.toLocal);
    const near = map.getZoom() >= INDOOR_SWITCH_ZOOM, mid = map.project(c);
    // the entered buildings themselves have no extrusion in the building view
    hits = occluders(cam, pts, near ? occ.bldgs.filter((b) => !enteredCodes().includes(occ.data.features[b.id].properties.has_indoor)) : occ.bldgs);
    hidden = labelsOverFloors(cam, { width, height, shift: [mid.x - width / 2, mid.y - height / 2] });
    if (near) for (const { ind } of state.entered) {
      const area = corridor(cam, ind.outlines.flatMap((o) => (o.outline.type === 'Polygon' ? [o.outline.coordinates] : o.outline.coordinates))
        .flatMap((p) => p[0].map(occ.toLocal)), CORRIDOR);
      for (const i of buildingsIn(area, occ.bldgs)) if (!enteredCodes().includes(occ.data.features[i].properties.has_indoor)) hits.add(i);
    }
    for (const i of hits) occ.seen.set(i, now);
    for (const [i, t] of occ.seen) if (now - t > OCC_HOLD_MS) occ.seen.delete(i);
    if (occ.seen.size > hits.size) occ.timer = setTimeout(updateOccluders, OCC_HOLD_MS); // give the others back when the view rests
  } else occ.seen.clear();
  const ids = [...occ.seen.keys()].sort((a, b) => a - b);
  if (ids.join() !== occ.ids.join() || hidden.join() !== occ.hidden.join()) { occ.ids = ids; occ.hidden = hidden; applyOccluders(); }
}
map.on('move', () => { if (state.tilt) updateOccluders(); });

// floors the route uses, per building: "JS:4"
function usedLevels() { return new Set(state.result?.found ? state.result.legs.map(([l, b]) => `${b}:${l}`) : []); }

// floor selector (2026-12-15; replaces the campus-wide dropdown): one row per entered building, "<code> [L4 v] [up] [down] [x]";
// each dropdown lists only that building's floors (route floors marked); x exits the building. No row when nothing is entered.
let floorKey = '';
function renderFloorSel() {
  const box = $('floorsel'), used = usedLevels();
  const key = JSON.stringify([enteredCodes(), [...used]]);
  if (key !== floorKey) {
    floorKey = key;
    box.innerHTML = state.entered.map(({ ind }) => {
      const c = esc(ind.code), n = esc(ind.name ?? ind.code);
      return `<div class="frow" data-code="${c}" role="group" aria-label="${n}">
        <span class="fcode" title="${n}">${c}</span>
        <select aria-label="Floor of ${n}" title="Floor">${ind.levels.map((l) => `<option value="${l}"${used.has(`${ind.code}:${l}`)
          ? ' class="used"' : ''}>L${l}</option>`).join('')}</select>
        <button class="fstep up" type="button" aria-label="One floor up in ${n}" title="One floor up">&#9650;</button>
        <button class="fstep down" type="button" aria-label="One floor down in ${n}" title="One floor down">&#9660;</button>
        <button class="fx" type="button" aria-label="Leave ${n}" title="Leave building">&#215;</button></div>`;
    }).join('');
  }
  for (const row of box.children) {
    const e = state.entered.find((x) => x.ind.code === row.dataset.code);
    row.querySelector('select').value = String(e.level);
    row.classList.toggle('active', e.ind === state.indoor && state.entered.length > 1);
    row.querySelector('.up').disabled = e.level >= Math.max(...e.ind.levels);
    row.querySelector('.down').disabled = e.level <= Math.min(...e.ind.levels);
  }
  box.hidden = !state.entered.length || map.getZoom() < INDOOR_SWITCH_ZOOM; // building view only
}
function stepFloor(code, d) { // d = +1 up, -1 down: that building's next floor
  const e = state.entered.find((x) => x.ind.code === code);
  const lv = [...(e?.ind.levels ?? [])].sort((a, b) => a - b), j = lv.indexOf(e?.level) + d;
  if (e && j >= 0 && j < lv.length) setLevel(lv[j], code);
}
$('floorsel').addEventListener('change', (e) => {
  const row = e.target.closest('.frow');
  if (row && e.target.tagName === 'SELECT') setLevel(Number(e.target.value), row.dataset.code);
});
$('floorsel').addEventListener('click', (e) => {
  const b = e.target.closest('button'), row = b?.closest('.frow');
  if (!row) return;
  if (b.classList.contains('fx')) leave(row.dataset.code); else stepFloor(row.dataset.code, b.classList.contains('up') ? 1 : -1);
});

// ---------- room labels ----------
const labels = [];
function addLabels(rs) {
  for (const r of rs) {
    const el = document.createElement('div');
    el.className = r.unassigned ? 'label unassigned' : 'label';
    el.textContent = r.number;
    labels.push({ room: r, marker: new maplibregl.Marker({ element: el }).setLngLat([r.lon, r.lat]), shown: false });
  }
}
addLabels(rooms);
function updateLabels() {
  map.getContainer().classList.toggle('hide-labels', map.getZoom() < LABEL_MIN_ZOOM);
  $('floorsel').hidden = !state.entered.length || map.getZoom() < INDOOR_SWITCH_ZOOM; // floor selector only in building view
  for (const l of labels) { // entered buildings only, at their floor
    const photo = photoFloors().includes(l.room.bldg), over = photo && l.room.id === hovered; // photo view: only the room under the pointer
    const show = levelOf(l.room.bldg) === l.room.level && state.indoors.some((i) => i.code === l.room.bldg) && (!photo || over);
    if (show !== l.shown) { show ? l.marker.addTo(map) : l.marker.remove(); l.shown = show; }
    l.marker.getElement().classList.toggle('over', over);
  }
  showEnds();
  liftLabels();
}
// Round 16: in the photo view a room's number is shown while the pointer is over it (touch: after a tap)
let hovered = null;
function hoverRoom(e) {
  const id = e && photoFloors().length && !state.choosing ? map.queryRenderedFeatures(e.point, { layers: ['rooms-3d'] })[0]?.properties.room_id ?? null : null;
  if (id === hovered) return;
  hovered = id;
  if (photoFloors().length) { applyStack(); updateLabels(); }
}
map.on('mousemove', hoverRoom);
map.on('mouseout', () => hoverRoom(null));
map.on('click', hoverRoom);
// ... and the route's two ends are markers at the height of their floor (the map's own points lie on the ground)
const endMarks = ['from', 'to'].map((role) => { const el = document.createElement('div'); el.className = `endmark ${role}`; return { marker: new maplibregl.Marker({ element: el }), shown: false }; });
function showEnds() {
  const on = photoFloors().length > 0;
  $('legend').parentElement.hidden = photoCodes().length > 0; // the colours of the rooms
  if (map.getLayer('ends')) map.setLayoutProperty('ends', 'visibility', on ? 'none' : 'visible');
  endMarks.forEach((m, i) => {
    const e = on ? state.ends?.[i] : null;
    m.at = e;
    if (e) m.marker.setLngLat([e.lon, e.lat]).setOpacity(e.bldg === '' || levelOf(e.bldg) === e.level ? '1' : '0.35');
    if (!!e !== m.shown) { e ? m.marker.addTo(map) : m.marker.remove(); m.shown = !!e; }
  });
}
// 3D: a room label at its floor's height in the stack (slab top), as a screen offset: markers have no altitude. A height h at
// pitch p rises h x sin(p) x (pixels per ground metre across the view, not foreshortened) up the screen (2026-12-15)
function liftLabels() {
  const p = state.tilt ? (map.getPitch() * Math.PI) / 180 : 0, b = (map.getBearing() * Math.PI) / 180;
  const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M, lo = Math.min(...campusLevels());
  for (const l of [...labels, ...endMarks]) {
    if (!l.shown) continue;
    let dy = 0;
    if (p > 0.01) {
      const { lon, lat, level } = l.room ?? l.at, k = 111320 * Math.cos((lat * Math.PI) / 180);
      const a = map.project([lon, lat]), c = map.project([lon + Math.cos(b) / k, lat - Math.sin(b) / 111320]);
      dy = -(level > 0 ? Math.max(0, level - lo) * gap + SLAB_M : 0) * Math.hypot(c.x - a.x, c.y - a.y) * Math.sin(p);
    }
    if (Math.abs(dy - (l.dy ?? 0)) > 0.5) { l.dy = dy; l.marker.setOffset([0, dy]); }
  }
}
map.on('move', () => { if (state.tilt) liftLabels(); });

// ---------- room card ----------
const popup = new maplibregl.Popup({ closeButton: true, maxWidth: '260px', offset: 4 });
// building popups: a new popup per click (reusing one lets its close-on-click handler close it in the same click)
let bpopup = null;
popup.on('close', () => { if (state.selected) { state.selected = null; applyLevel(); } });

function openCard(room, lngLat) {
  bpopup?.remove();
  state.selected = room.id;
  const el = document.createElement('div');
  el.className = 'card';
  el.innerHTML = `<h3>${esc(room.number)}</h3><p>${esc(room.name || 'Room')} · Level ${room.level}</p>
    <div class="btns"><button class="go" type="button">Go here</button>
    <button class="start" type="button">Start here</button></div>`;
  el.querySelector('.go').onclick = () => setEnd('to', { id: room.id });
  el.querySelector('.start').onclick = () => setEnd('from', { id: room.id });
  popup.setLngLat(lngLat).setDOMContent(el).addTo(map);
  applyLevel();
}

// ---------- campus buildings: popup, Enter building (Phase 2c) ----------
const isPublic = (p) => 'src_id' in p; // public data: OSM / MS footprint, OSM name, no codes

function floorsText(p) {
  if (p.has_indoor) {
    const ind = state.indoors.find((i) => i.code === p.has_indoor) ?? state.indoor;
    if (!ind || ind === INDOOR_P) return `${LEVELS.length} floors (indoor map)`;
    return `Indoor map: ${ind.name ? `${ind.name}, ` : ''}${levelRange(ind)}`;
  }
  if (isPublic(p)) return p.floors > 0 ? `${p.floors} floor${p.floors > 1 ? 's' : ''} · estimated`
    : `Floors unknown · drawn as ${DEFAULT_FLOORS} floors, estimated`;
  if (p.floors > 0) return `${p.floors} floor${p.floors > 1 ? 's' : ''} · provisional${
    p.floors_src === 'est_ms_height' || p.floors_src === 'est_osm_height' ? ', estimated from height' : ''}`;
  return `Floors unknown · drawn as ${DEFAULT_FLOORS} floors, estimated`;
}

// --autofix buildings with > 10 % low-confidence fixes (index.json approximate: true)
const approxIndoor = (p) => p.has_indoor && state.indoors.find((i) => i.code === p.has_indoor)?.approximate === true;

function openBuilding(p, lngLat, { hover = false } = {}) {
  popup.remove();
  bpopup?.remove();
  state.selected = null;
  const el = document.createElement('div');
  el.className = 'card bcard';
  const pub = isPublic(p);
  const title = (p.indoor_name ?? (pub ? p.osm_name : p.bldg_no || p.bldg_name)) || 'Building'; // modelled: its indoor name
  const src = pub ? `Footprint: ${p.geom_src === 'MS' ? 'Microsoft Building Footprints' : 'OpenStreetMap'}`
    : NAME_SOURCES[p.name_src] ? `Name: ${NAME_SOURCES[p.name_src]}` : p.name_src ? `Name: ${p.name_src}` : '';
  el.innerHTML = `<h3>${esc(title)}</h3>${p.bldg_name && p.bldg_name !== title ? `<p>${esc(p.bldg_name)}</p>` : ''}
    <p class="floors">${esc(floorsText(p))}</p>
    ${approxIndoor(p) ? '<p class="approx">Approximate indoor map</p>' : ''}
    ${src ? `<p class="src">${esc(src)}</p>` : p.bldg_no || p.bldg_name ? '' : '<p class="src">No code or name</p>'}
    ${p.has_indoor ? '<div class="btns"><button class="go enter" type="button">Enter building</button></div>' : ''}`;
  el.querySelector('.enter')?.addEventListener('click', () => { useBuilding(p.has_indoor, undefined, { own: true }); enterBuilding(); });
  bpopup = new maplibregl.Popup({ closeButton: true, maxWidth: '260px', offset: 4, focusAfterOpen: !hover }).setLngLat(lngLat).setDOMContent(el).addTo(map);
  applyLevel();
}

// photo view from outside: the card with "Enter building" opens while the pointer is over the building, at any zoom, and stays while the
// pointer is over the card (touch: a tap on the building opens it, as in the other views)
const peek = { card: null, off: false, timer: 0 };
function peekBuilding(e) {
  if (!photoOutside().length || state.choosing || pmenu.isOpen()) return;
  const f = e && map.queryRenderedFeatures(e.point, { layers: ['photo-walls', 'photo-roof'] })[0];
  if (f) {
    clearTimeout(peek.timer);
    if (peek.off || bpopup?.isOpen()) return;
    openBuilding(f.properties, e.lngLat, { hover: true });
    const card = peek.card = bpopup;
    // closed by hand: not again until the pointer comes back
    card.on('close', () => { if (peek.card === card) { peek.card = null; peek.off = photoOutside().length > 0; } });
    card.getElement().addEventListener('mouseenter', () => clearTimeout(peek.timer));
    card.getElement().addEventListener('mouseleave', endPeek);
  } else { if (e) peek.off = false; endPeek(); }
}
function endPeek() {
  clearTimeout(peek.timer);
  peek.timer = setTimeout(() => { const { card } = peek; peek.card = null; card?.remove(); }, 400);
}
if (matchMedia('(hover: hover)').matches) {
  map.on('mousemove', peekBuilding);
  map.on('mouseout', () => peekBuilding(null));
}

// centre in the part of the map not covered by the panel; an offset, not padding (flyTo padding persists
// on the map and breaks later fitBounds calls on phones)
const visibleOffset = () => { const p = padding(); return [(p.left - p.right) / 2, (p.top - p.bottom) / 2]; };

// P fully in the visible map, at most BUILDING_ZOOM (phones: a little less, so P is not cut off)
function enterBuilding() { // after useBuilding: a new entry shows its lowest (entrance) floor, an entered one keeps its floor
  bpopup?.remove();
  const bounds = state.indoor?.bounds ?? levelsJson.bounds, view = { padding: padding(map.getPadding()), maxZoom: BUILDING_ZOOM };
  const least = INDOOR_SWITCH_ZOOM + 0.1; // where its floors are shown, also if only a small part of the map is free (phones)
  if ((map.cameraForBounds(bounds, view)?.zoom ?? 0) >= least) { map.fitBounds(bounds, { ...view, duration: 800 }); return; }
  const [w, s, e, n] = bounds.flat();
  map.flyTo({ center: [(w + e) / 2, (s + n) / 2], zoom: least, offset: visibleOffset(), duration: 800 });
}

function visibleCentre() { // centre of the part of the map not covered by the panel
  const p = padding(), el = map.getContainer();
  return map.unproject([(el.clientWidth + p.left - p.right) / 2, (el.clientHeight + p.top - p.bottom) / 2]);
}

function centre(g) { // bbox centre of a (Multi)Polygon's outer rings
  const pts = (g.type === 'Polygon' ? [g.coordinates] : g.coordinates).flatMap((p) => p[0]);
  const xs = pts.map((c) => c[0]), ys = pts.map((c) => c[1]);
  return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
}

function selectBuilding(b) {
  if (photoOutside().includes(b.props.has_indoor)) { toScan(b.props.has_indoor); openBuilding(b.props, b.center); return; } // seen from outside first
  if (b.props.has_indoor) { useBuilding(b.props.has_indoor, undefined, { own: true }); enterBuilding(); return; }
  map.flyTo({ center: b.center, zoom: Math.min(Math.max(map.getZoom(), 17), 17.4), offset: visibleOffset() });
  openBuilding(b.props, b.center);
}

function selectRoom(room) { // enters its building at the room's floor
  useBuilding(room.bldg, room.level, { own: true });
  map.flyTo({ center: [room.lon, room.lat], zoom: Math.max(map.getZoom(), 19.3), padding: padding() });
  openCard(room, [room.lon, room.lat]);
}

// ---------- search ----------
let hits = [];
function renderResults() {
  const q = $('q').value;
  hits = search(allRooms(), state.buildings, q); // selected campus only
  const list = $('results');
  list.hidden = !q.trim();
  list.innerHTML = hits.length
    ? hits.map((r, i) => (r.kind === 'building'
      ? `<li role="option" data-i="${i}" aria-selected="${i === 0}" class="bldg"><b>${esc(r.code)}</b>
        <span>${esc(r.name)}</span><span class="lvl">Building</span></li>`
      : `<li role="option" data-i="${i}" aria-selected="${i === 0}"><b>${esc(r.number)}</b>
        <span>${esc(r.name)}</span><span class="lvl">L${r.level}</span></li>`)).join('')
    : `<li class="empty">No ${state.indoors.length ? 'rooms or buildings' : 'buildings'} match</li>`;
}
function pick(i) {
  const room = hits[i];
  if (!room) return;
  $('q').value = '';
  renderResults();
  $('q').blur();
  if (isMobile()) setSheet('default');
  if (room.kind === 'building') selectBuilding(room); else selectRoom(room);
}
$('q').addEventListener('input', renderResults);
$('q').addEventListener('focus', () => { if (isMobile()) setSheet('max'); }); // typing (keyboard open): sheet to max
$('q').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') pick(0);
  if (e.key === 'Escape') { $('q').value = ''; renderResults(); }
});
$('results').addEventListener('click', (e) => {
  const li = e.target.closest('li[data-i]');
  if (li) pick(Number(li.dataset.i));
});

// ---------- from / to and routing ----------
function placeLabel(p) { return p.id ? roomLabel(byId.get(p.id)) : p.label; }

function setEnd(which, place, { quiet = false } = {}) {
  state[which] = place;
  popup.remove();
  state.selected = null;
  if (!quiet) showMessage('');
  update();
}

function update() {
  updateHints();
  computeRoute();
  if (!state.result?.found) for (const p of [state.from, state.to]) { const b = endBuilding(p); if (b) useBuilding(b.code, b.level); }
  updateOccluders();
  syncUrl();
}

// the modelled building of a From / To place and its floor (a room, or a node inside a building), else null
function endBuilding(p) {
  const room = p?.id ? byId.get(p.id) : null;
  if (room) return { code: room.bldg, level: room.level };
  const ind = p?.node !== undefined ? indOfNode(p.node) : null;
  return ind ? { code: ind.code, level: graph.level[p.node] } : null;
}

// hints: rooms where the campus has indoor buildings; points where the campus has a walking network (Phase 2f / 2h)
function updateHints() {
  const roomsHere = state.indoors.length > 0, pts = outdoorOn();
  $('from-label').textContent = state.from ? placeLabel(state.from)
    : !roomsHere && pts ? 'Choose on map or use my location'
      : pts ? 'Search, tap a room, choose on map, or use my location' : 'Search, tap a room, or use my location';
  $('to-label').textContent = state.to ? placeLabel(state.to)
    : !roomsHere && pts ? 'Choose on map' : pts ? 'Search, tap a room or choose on map' : 'Search or tap a room';
  $('from-label').classList.toggle('muted', !state.from);
  $('to-label').classList.toggle('muted', !state.to);
  $('from-clear').hidden = !state.from;
  $('to-clear').hidden = !state.to;
  $('stepfree').checked = state.stepFree;
}

// route argument of a place: room id, node index, or the point snapped to the outdoor network (null: too far)
function routeArg(p) {
  if (p.id) return p.id;
  if (p.node !== undefined) return p.node;
  if (!outdoorJson) return null;
  const opts = { maxM: SNAP_M, stepFree: state.stepFree };
  return p.footprint ? snapFootprint(graph, p.footprint, opts) : snap(graph, p.at[0], p.at[1], opts);
}

function computeRoute() {
  state.result = null;
  $('route').hidden = true;
  for (const id of ['route', 'route3d', 'ends', 'profile-pt']) map.getSource(id)?.setData(empty); // every route layer
  state.ends = null;
  $('steps').innerHTML = '';
  $('summary').textContent = '';
  $('profile').hidden = true;
  walker.prof = null;
  renderWalk();
  if (state.from && state.to) {
    const a = routeArg(state.from), b = routeArg(state.to);
    if (a == null || b == null) {
      showMessage(`No path within ${SNAP_M} m of the chosen point. Choose a point nearer a path.`, 'warn');
    } else {
      const r = route(graph, a, b, { stepFree: state.stepFree });
      state.result = r;
      if (r.found) drawRoute(r); else showMessage(r.message, 'warn');
    }
  }
  applyLevel();
}

// 3D: a route part as thin quads (MapLibre has no elevated lines), 1.2 m wide, one per segment
function routeStrips(seg) {
  const level = seg[0][2], W = 0.6, M_LAT = 111320, out = [];
  for (let i = 1; i < seg.length; i++) {
    const [x0, y0] = seg[i - 1], [x1, y1] = seg[i], k = Math.cos((y0 * Math.PI) / 180);
    const dx = (x1 - x0) * M_LAT * k, dy = (y1 - y0) * M_LAT, L = Math.hypot(dx, dy);
    if (L < 0.05) continue;
    const nx = (-dy / L) * W / (M_LAT * k), ny = (dx / L) * W / M_LAT;
    out.push({ type: 'Feature', properties: { level }, geometry: { type: 'Polygon', coordinates: [[
      [x0 + nx, y0 + ny], [x1 + nx, y1 + ny], [x1 - nx, y1 - ny], [x0 - nx, y0 - ny], [x0 + nx, y0 + ny]]] } });
  }
  return out;
}

// the route's coordinates [lon, lat, level, building code ('' outdoors)]: a piece is in the building of its indoor node(s);
// on an entrance edge only its indoor end
function routeCoords(r) {
  const out = [];
  for (const p of r.pieces) {
    const [a, b] = graph.edges[p.edge], code = edgeBldg(p.edge), both = !!(indOfNode(a) && indOfNode(b));
    for (const c of cutLine(graph, edgeLine(graph, p.edge), p.a, p.b)) {
      const last = out[out.length - 1], cd = (both || c[2] !== 0) && ownFloor(code, c[2]) ? code : '';
      if (!last || last[0] !== c[0] || last[1] !== c[1] || last[2] !== c[2]) out.push([c[0], c[1], c[2], cd]);
    }
  }
  return out;
}

function drawRoute(r) {
  const features = [], T = routeCoords(r);
  let seg = [T[0]];
  for (const c of T.slice(1)) {
    const prev = seg[seg.length - 1];
    if (c[2] !== prev[2] || c[3] !== prev[3]) { // floor or building change: split; an entrance connector stays on the outdoor run
      if (prev[3] === '') seg.push([c[0], c[1], prev[2], '']);
      features.push(seg);
      seg = c[3] === '' ? [[prev[0], prev[1], c[2], '']] : [];
    }
    seg.push(c);
  }
  features.push(seg);
  state.routeLine = features.flatMap((s) => s.slice(1).map((c, i) => [s[i], c])); // for the buildings in the way (3D)
  map.getSource('route').setData({ type: 'FeatureCollection', features: features.filter((s) => s.length > 1).map((s) => ({
    type: 'Feature', properties: { level: s[0][2], bldg: s[0][3] },
    geometry: { type: 'LineString', coordinates: s.map(([x, y]) => [x, y]) } })) });
  map.getSource('route3d').setData({ type: 'FeatureCollection', features: features.filter((s) => s.length > 1 && s[0][3] !== '')
    .flatMap((s) => routeStrips(s).map((f) => ({ ...f, properties: { ...f.properties, bldg: s[0][3] } }))) });
  const first = T[0], last = T[T.length - 1];
  state.ends = [first, last].map((c) => ({ lon: c[0], lat: c[1], level: c[2], bldg: c[3] }));
  map.getSource('ends').setData({ type: 'FeatureCollection', features: [['from', first], ['to', last]].map(([role, c]) => ({
    type: 'Feature', properties: { role, level: c[2], bldg: c[3] }, geometry: { type: 'Point', coordinates: [c[0], c[1]] } })) });
  // the route's legs (floor, building) in order; the start and destination buildings entered, each at the first floor the
  // route uses in it, the start building's floor shown (2026-12-15)
  r.legs = T.map((c) => [c[2], c[3]]).filter((c, k, a) => k === 0 || c[0] !== a[k - 1][0] || c[1] !== a[k - 1][1]);
  const firstIn = (code) => r.legs.find(([, b]) => b === code)?.[0];
  const ends = [first[3], last[3]].filter((b, k, a) => b && a.indexOf(b) === k);
  for (const code of ends) useBuilding(code, firstIn(code), { focus: false });
  if (ends.length) setLevel(firstIn(ends[0]), ends[0]);

  const steps = buildSteps(r);
  const prof = Number.isFinite(r.coords[0][3]) ? profileData(graph, r) : null;
  const walk = prof?.length ?? steps.reduce((sum, s) => sum + (s.metres || 0), 0);
  $('summary').textContent = `About ${formatTime(r.seconds)} · ${Math.round(walk)} m walking`
    + `${state.stepFree ? ' · step-free' : ''}`;
  $('steps').innerHTML = steps.map((s, i) => `<li data-i="${i}" data-level="${s.level}" data-bldg="${esc(s.bldg ?? '')}"
    class="${s.floorChange ? 'floor' : ''}">${esc(s.text)}</li>`).join('');
  $('route').hidden = false;
  renderRouteProfile(prof);
  const b = new maplibregl.LngLatBounds();
  r.coords.forEach(([x, y]) => b.extend([x, y]));
  sheet.fit = b; // refit to the visible map when the sheet height changes
  if (isMobile()) setSheet('default', { fit: false }); // route: map >= 50 % (default sheet 1/3); the steps scroll in the sheet
  walker.prof = prof;
  walker.steps = steps;
  renderWalk();
  map.fitBounds(b, { padding: padding(map.getPadding()), maxZoom: 20, duration: 600 });
}

// steps from the route pieces: walking runs (outside / on a floor), stairs and lift, entering / leaving the building
const connName = (via) => CONNECTOR_NAMES[via] ?? (graph.connectors[via] === 'lift' ? 'lift' : 'stairs');
const SHAFT_M = 1.5; // connector stops this close on consecutive rides: the same lift / stair
const isDoor = (k) => k === 'entrance' || k === 'entrance_steps'; // entrance_steps: an entry with steps (Phase 3a)
function buildSteps(r) {
  const bname0 = state.indoor?.name ?? 'P Building';
  const bnameOf = (edge) => { // the building of an entrance edge's indoor node
    const n = Math.min(graph.edges[edge][0], graph.edges[edge][1]);
    return state.indoors.find((i) => i.nodeRange && n >= i.nodeRange[0] && n < i.nodeRange[1])?.name ?? bname0;
  };
  const start = r.coords[0][2], end = r.legs?.[r.legs.length - 1] ?? [0, ''];
  const steps = [{ text: `Start at ${placeLabel(state.from)}${start > 0 ? ` (L${start})` : ''}`, level: start, bldg: r.legs?.[0]?.[1] ?? '' }];
  const runs = [];
  for (const p of r.pieces) {
    const cs = cutLine(graph, edgeLine(graph, p.edge), p.a, p.b);
    const lvA = cs[0][2], lvB = cs[cs.length - 1][2];
    // a P door is an entrance edge between outside and a floor; an OSM building entrance edge stays outdoors
    const type = graph.connectors[p.kind] ? 'conn' : isDoor(p.kind) && lvA !== lvB ? 'door' : p.kind === 'ramp' || p.kind === 'bridge' ? p.kind
      : lvA === 0 ? 'out' : 'in';
    let m = 0;
    for (let k = 1; k < cs.length; k++) m += metres(cs[k - 1], cs[k]);
    const last = runs[runs.length - 1];
    if (last && last.type === type && (type === 'out' || type === 'ramp' || (type === 'in' && last.level === lvA))) {
      last.m += m;
      last.z1 = cs[cs.length - 1][3];
      last.steps ||= p.kind === 'steps';
      last.approx ||= /_approx$/.test(p.kind); // an invented walk (walk_approx: deck path, ground walk)
      continue;
    }
    // a ride on in the same lift / stair: consecutive connector edges of one kind whose stops lie within 1.5 m (or the same
    // connector id), across a negligible walk between the stops, are one step "from L<a> to L<b>" (2026-12-14)
    if (type === 'conn') {
      const k = runs.length - 1, gap = runs[k]?.type === 'in' && runs[k].m <= SHAFT_M && runs[k - 1]?.type === 'conn' ? 1 : 0;
      const prev = runs[k - gap];
      if (prev?.type === 'conn' && connName(prev.via) === connName(p.kind) && (CONNECTOR_NAMES[p.kind] && prev.via === p.kind
        || metres(prev.end, cs[0]) <= SHAFT_M)) {
        if (gap) runs.pop();
        Object.assign(prev, { to: lvB, end: cs[cs.length - 1], approx: prev.approx || /_approx$/.test(p.kind) });
        continue;
      }
    }
    runs.push({ type, m, level: lvA, to: lvB, via: p.kind, steps: p.kind === 'steps' || p.kind === 'entrance_steps', bldg: type === 'out' ? '' : edgeBldg(p.edge),
      bname: type === 'door' ? bnameOf(p.edge) : type === 'bridge' || type === 'ramp' ? indOfNode(graph.edges[p.edge][p.b > p.a ? 1 : 0])?.name ?? bname0 : bname0, end: cs[cs.length - 1], approx: /_approx$/.test(p.kind),
      z0: cs[0][3], z1: cs[cs.length - 1][3], across: type === 'ramp' && indOfNode(graph.edges[p.edge][0]) !== indOfNode(graph.edges[p.edge][1]) });
  }
  runs.forEach((run, i) => {
    const next = runs[i + 1];
    if (run.type === 'conn') {
      const name = connName(run.via);
      const approx = run.approx ? ' (approximate)' : ''; // inferred stair / lift connector (--autofix)
      const ind = state.indoors.find((i) => i.code === run.bldg);
      steps.push({ text: ind && !ownFloor(run.bldg, run.level) // from a ground level without a floor: entering by this lift
        ? `Enter ${ind.name} and take the ${name} to L${run.to}${approx}`
        : ind && !ownFloor(run.bldg, run.to) ? `Take the ${name} down and leave ${ind.name}${approx}`
          : `Take the ${name} from L${run.level} to L${run.to}${approx}`,
      level: run.to, bldg: run.bldg, floorChange: true });
    } else if (run.type === 'ramp') { // Phase 3a: a ramp inside the building (K_access.gpkg); round 13: or to the next building
      steps.push({ text: `Take the ramp ${run.z1 < run.z0 ? 'down' : 'up'}${run.across ? ` to ${run.bname} (L${run.level}, about` : ' (about'} ${roundTo5(run.m)} m)`, level: run.level, bldg: run.bldg, metres: run.m });
    } else if (run.type === 'bridge') { // a level link to the next building
      steps.push({ text: `Cross the bridge to ${run.bname} (L${run.level}, about ${roundTo5(run.m)} m)`, level: run.level, bldg: run.bldg, metres: run.m });
    } else if (run.type === 'door') {
      const st = run.steps ? ', with steps' : '';
      steps.push(run.to > 0 ? { text: `Enter ${run.bname} (L${run.to}${st})`, level: run.to, bldg: run.bldg, floorChange: true }
        : { text: `Leave ${run.bname}${st ? ' (with steps)' : ''}`, level: 0, floorChange: true });
    } else if (run.m > 0 || !next) {
      const enterBy = next?.type === 'conn' && !ownFloor(next.bldg, next.level) && state.indoors.find((i) => i.code === next.bldg);
      const target = !next ? placeLabel(state.to) : enterBy ? enterBy.name : next.type === 'conn' ? `the ${connName(next.via)}`
        : next.type === 'door' ? (run.type === 'out' ? `the ${next.bname} entrance` : 'the exit') : next.type === 'ramp' ? 'the ramp' : next.type === 'bridge' ? 'the bridge' : '';
      steps.push({ text: `Walk about ${roundTo5(run.m)} m${run.type === 'out' ? ' outside' : ''}${run.steps ? ' (with steps)' : ''}`
        + `${target ? ` to ${target}` : ''}${run.approx ? ' (approximate)' : ''}`, level: run.level, bldg: run.type === 'out' ? '' : run.bldg, metres: run.m });
    }
  });
  if (!runs.length || runs[runs.length - 1].type === 'conn' || runs[runs.length - 1].type === 'door' || runs[runs.length - 1].type === 'bridge') {
    steps.push({ text: `Arrive at ${placeLabel(state.to)}`, level: end[0], bldg: end[1], metres: 0 });
  }
  return steps;
}

// elevation profile below the steps (Phase 2f): hover / tap moves a marker on the route
function renderRouteProfile(prof) {
  $('profile').hidden = !prof;
  if (!prof) return;
  $('profile-totals').textContent = `↑ ${prof.climb.toFixed(1)} m · ↓ ${prof.descent.toFixed(1)} m`;
  const mark = (p) => map.getSource('profile-pt').setData(p ? { type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } } : empty);
  const flat = scanCodes().size && layout() === 'sheet' && innerHeight <= 720; // small phone: room for the camera window
  walker.cursor = renderProfile($('profile-svg'), prof, { width: 320, height: flat ? 84 : 120, onHover: (p) => mark(p ?? (walker.line ? walker.pose : null)),
    onPick: (d) => { if (walker.line) { stopGps(); walkTo(d); } } });
  const kinds = [...new Set(prof.pts.map((p) => p.seg))].filter((k) => k !== 'start');
  $('profile-legend').innerHTML = kinds.map((k) => `<span><i style="background:${PROFILE_KINDS[k]}"></i>${k}</span>`).join('');
}
const roundTo5 = (m) => Math.max(5, Math.round(m / 5) * 5);
const formatTime = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} s` : `${Math.round(s / 60)} min`);

function renderStrip() {
  const r = state.result;
  if (!r?.found || !r.legs) { $('strip').innerHTML = ''; return; }
  // the route's floors per building ("K L2 → outside → DB L3 → DB L8"; one building: "L1 → L2"); current = the building's floor
  const many = new Set(r.legs.map(([, b]) => b).filter(Boolean)).size > 1;
  $('strip').innerHTML = r.legs.map(([l, b]) => (!b ? '<span class="outside">outside</span>' : `<button type="button" data-level="${l}"
    data-bldg="${esc(b)}" class="${levelOf(b) === l ? 'active' : ''}">${many ? `${esc(b)} ` : ''}L${l}</button>`)).join('<span class="arrow">→</span>');
  for (const li of $('steps').children) li.classList.toggle('current', !!li.dataset.bldg && levelOf(li.dataset.bldg) === Number(li.dataset.level));
}
// a floor of the route (strip button or route step) switches that building's floor if it is entered (a building the route only
// passes through shows its route line only)
const showLeg = (el) => { if (el?.dataset.bldg && levelOf(el.dataset.bldg) !== undefined) setLevel(Number(el.dataset.level), el.dataset.bldg); };
$('strip').addEventListener('click', (e) => showLeg(e.target.closest('button')));
$('steps').addEventListener('click', (e) => showLeg(e.target.closest('li')));

$('from-clear').onclick = () => setEnd('from', null);
$('to-clear').onclick = () => setEnd('to', null);
$('swap').onclick = () => {
  [state.from, state.to] = [state.to, state.from];
  showMessage('');
  update();
};
$('stepfree').onchange = (e) => { state.stepFree = e.target.checked; showMessage(''); update(); };

// ---------- any point as From / To (Phase 2f) ----------
function startChoose(which) {
  if (!outdoorOn()) return;
  pmenu.remove();
  state.choosing = which;
  map.getCanvas().style.cursor = 'crosshair';
  map.setLayoutProperty('walk-net', 'visibility', 'visible');
  for (const k of ['from', 'to']) $(`${k}-pick`).setAttribute('aria-pressed', k === which);
  showMessage(`${isMobile() ? 'Tap' : 'Click'} the map to set the ${which === 'from' ? 'start' : 'destination'} (paths in green; Esc cancels).`);
  if (isMobile()) setSheet('min');
}
function endChoose() {
  if (!state.choosing) return;
  state.choosing = null;
  map.getCanvas().style.cursor = '';
  map.setLayoutProperty('walk-net', 'visibility', 'none');
  for (const k of ['from', 'to']) $(`${k}-pick`).setAttribute('aria-pressed', 'false');
}
$('from-pick').onclick = () => (state.choosing === 'from' ? (endChoose(), showMessage('')) : startChoose('from'));
$('to-pick').onclick = () => (state.choosing === 'to' ? (endChoose(), showMessage('')) : startChoose('to'));
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && state.choosing) { endChoose(); showMessage(''); } });

// closed on map clicks by hand: the click that ends a long-press must not close it
const pmenu = new maplibregl.Popup({ closeButton: true, closeOnClick: false, maxWidth: '240px', offset: 4 });
let menuAt = 0;
function openPointMenu(lngLat, point) {
  if (!outdoorOn() || Date.now() - menuAt < 800) return; // long-press may also fire contextmenu
  menuAt = Date.now();
  popup.remove();
  bpopup?.remove();
  const el = document.createElement('div');
  el.className = 'card pmenu';
  const inside = enteredAt(point, lngLat);
  el.innerHTML = `<div class="btns"><button class="start" type="button">Route from here</button>
    <button class="go" type="button">Route to here</button>
    ${inside ? '<button class="exit" type="button">Exit building</button>' : ''}</div>`;
  if (inside) el.querySelector('.exit').onclick = () => { pmenu.remove(); leave(inside); };
  el.querySelector('.start').onclick = () => { pmenu.remove(); setPoint('from', lngLat); };
  el.querySelector('.go').onclick = () => { pmenu.remove(); setPoint('to', lngLat); };
  pmenu.setLngLat(lngLat).setDOMContent(el).addTo(map);
}
// code of the entered building under the pointer: its floors as drawn (in 3D they stand above the ground), else its outline
function enteredAt(point, { lng, lat }) {
  if (!state.entered.length || map.getZoom() < INDOOR_SWITCH_ZOOM) return null;
  const f = point && map.queryRenderedFeatures(point, { layers: ['rooms-3d', 'walls-3d', 'walls-3d-other', 'rooms-fill', 'walls-flat', 'outline-fill'] })[0];
  const code = f ? f.properties.bldg ?? 'P' : indoorAt(lng, lat)?.code;
  return enteredCodes().includes(code) ? code : null;
}
// touch long-press (550 ms, finger still): the same menu
function onLongPress(cb) {
  const c = map.getCanvasContainer();
  let timer = null, x0 = 0, y0 = 0;
  c.addEventListener('touchstart', (e) => {
    clearTimeout(timer);
    if (e.touches.length !== 1) return;
    x0 = e.touches[0].clientX; y0 = e.touches[0].clientY;
    timer = setTimeout(() => { const r = c.getBoundingClientRect(), p = [x0 - r.left, y0 - r.top]; cb(map.unproject(p), p); }, 550);
  }, { passive: true });
  c.addEventListener('touchmove', (e) => {
    if (Math.hypot(e.touches[0].clientX - x0, e.touches[0].clientY - y0) > 10) clearTimeout(timer);
  }, { passive: true });
  for (const ev of ['touchend', 'touchcancel']) c.addEventListener(ev, () => clearTimeout(timer));
}

let roomsGeo = null;
// place at a map point: inside the campus's indoor building the room under it on the active floor (else the nearest
// point of that floor); inside another building its OSM entrance if mapped, else the network point nearest its
// footprint; else the point
async function placeAt({ lng, lat }) {
  const ind = indoorAt(lng, lat);
  if (ind) {
    useBuilding(ind.code); // entered: its floor; else entered at its lowest floor
    const lv = levelOf(ind.code) ?? Math.min(...ind.levels); // photo view from outside: the entrance floor
    roomsGeo = roomsGeo?.url === ind.roomsUrl ? roomsGeo : { url: ind.roomsUrl, fc: await fetch(ind.roomsUrl).then((r) => r.json()) };
    const f = roomsGeo.fc.features.find((x) => x.properties.level === lv && insidePolygon(x.geometry, lng, lat));
    if (f && byId.has(f.properties.room_id)) return { id: f.properties.room_id };
    let best = -1, bd = Infinity;
    const [i0, i1] = ind.nodeRange ?? [0, graph.outdoor?.node0 ?? graph.n];
    for (let i = i0; i < i1; i++) {
      const d = graph.level[i] === lv ? metres([lng, lat], [graph.lon[i], graph.lat[i]]) : Infinity;
      if (d < bd) { bd = d; best = i; }
    }
    return { node: best, label: `${ind.name}, L${lv}`, at: [lng, lat] };
  }
  const bf = state.bldgData?.features.find((f) => !f.properties.has_indoor && insidePolygon(f.geometry, lng, lat));
  if (bf) {
    const p = bf.properties, name = (isPublic(p) ? p.osm_name : p.bldg_no || p.bldg_name) || 'Building';
    const ents = (graph.outdoor?.entrances ?? []).filter((e) => metresToPolygon(bf.geometry, e.lon, e.lat) <= 3)
      .sort((a, b) => metres([lng, lat], [a.lon, a.lat]) - metres([lng, lat], [b.lon, b.lat]));
    if (ents.length) {
      return { node: ents[0].node, label: `${name} (entrance)`, at: [lng, lat],
        note: `${name}: indoor map not available; the route uses its mapped entrance.` };
    }
    return { at: [lng, lat], footprint: bf.geometry, label: name,
      note: `${name}: indoor map not available; the route uses the nearest path outside it.` };
  }
  return { at: [lng, lat], label: 'Point on the map' };
}

async function setPoint(which, lngLat) {
  if (!outdoorOn()) return;
  const place = await placeAt(lngLat);
  if (!place.id && place.node === undefined && routeArg(place) == null) {
    showMessage(`No path within ${SNAP_M} m of this point. Choose a point nearer a path.`, 'warn');
    return;
  }
  showMessage(place.note ?? '');
  setEnd(which, place, { quiet: true });
}

function metresToPolygon(g, lon, lat) {
  let best = Infinity;
  for (const poly of (g.type === 'Polygon' ? [g.coordinates] : g.coordinates)) {
    for (const ring of poly) {
      for (let i = 1; i < ring.length; i++) {
        const ax = (ring[i - 1][0] - lon) * graph.kx, ay = (ring[i - 1][1] - lat) * graph.ky;
        const dx = (ring[i][0] - ring[i - 1][0]) * graph.kx, dy = (ring[i][1] - ring[i - 1][1]) * graph.ky;
        const l2 = dx * dx + dy * dy, u = l2 > 0 ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / l2)) : 0;
        best = Math.min(best, Math.hypot(ax + u * dx, ay + u * dy));
      }
    }
  }
  return best;
}

function showMessage(text, kind = 'info', action = null) {
  const m = $('message');
  m.hidden = !text;
  m.textContent = text;
  m.className = `message ${kind}`;
  if (action) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'action';
    b.textContent = action.label;
    b.onclick = action.run;
    m.append(' ', b);
  }
}

// ---------- URL deep links: ?from=P1-70&to=P2-28&stepfree=1; points ?from=lat,lng (Phase 2f) ----------
const COORD = /^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$/;
function urlPlace(v) {
  const m = v ? COORD.exec(v) : null;
  if (m && outdoorJson) return { at: [Number(m[2]), Number(m[1])], label: `Point ${Number(m[1]).toFixed(5)}, ${Number(m[2]).toFixed(5)}` };
  const r = findRoom(allRooms(), v);
  return r ? { id: r.id } : null;
}
function initFromUrl() {
  const p = new URLSearchParams(location.search);
  const from = urlPlace(p.get('from')), to = urlPlace(p.get('to'));
  state.stepFree = ['1', 'true', 'yes'].includes((p.get('stepfree') || '').toLowerCase());
  state.from = from;
  state.to = to;
  const unknown = ['from', 'to'].filter((k) => p.get(k) && !urlPlace(p.get(k)));
  update();
  if (unknown.length) showMessage(`Room or point not found: ${unknown.map((k) => p.get(k)).join(', ')}`, 'warn');
  const only = from && !to ? from : !from && to ? to : null;
  if (only?.id) {
    const room = byId.get(only.id);
    useBuilding(room.bldg, room.level);
    map.flyTo({ center: [room.lon, room.lat], zoom: 19.3, padding: padding(), duration: 0 });
  } else if (only?.at) map.flyTo({ center: only.at, zoom: 18, padding: padding(), duration: 0 });
  // ?enter=JS:L4,DB:L6 (2026-12-15): those buildings entered at those floors. Old ?level= links: the building of the link's room
  // entered at that floor, else ignored
  const ents = (p.get('enter') ?? '').split(',').map((s) => /^([A-Za-z0-9_]+):L?(-?\d+)$/.exec(s.trim())).filter(Boolean)
    .map(([, code, l]) => [code, Number(l)]).filter(([code]) => state.indoors.some((i) => i.code === code));
  if (!ents.length && p.has('level')) {
    const room = [from, to].map((x) => x?.id && byId.get(x.id)).find(Boolean);
    if (room) ents.push([room.bldg, Number(p.get('level'))]);
  }
  for (const [code, l] of ents) useBuilding(code, l);
  if (ents.length && !from && !to) {
    const b = new maplibregl.LngLatBounds();
    for (const e of state.entered) b.extend(e.ind.bounds);
    map.fitBounds(b, { padding: padding(map.getPadding()), maxZoom: BUILDING_ZOOM, duration: 0 });
  }
  urlReady = true;
  syncUrl();
}

// the URL follows the entered buildings once the deep link is read (?enter=, left out when it is the campus's default)
const defaultEnter = () => (state.campus === PILOT || !CAMPUSES.size ? `P:L${Math.min(...LEVELS)}` : '');
function syncUrl() {
  const u = new URL(location.href);
  for (const k of ['from', 'to']) {
    const id = state[k]?.id, at = state[k]?.at;
    if (id) u.searchParams.set(k, duplicateNumbers.has(byId.get(id).number) ? id : byId.get(id).number);
    else if (at) u.searchParams.set(k, `${at[1].toFixed(6)},${at[0].toFixed(6)}`);
    else u.searchParams.delete(k);
  }
  if (state.stepFree) u.searchParams.set('stepfree', '1'); else u.searchParams.delete('stepfree');
  const ent = state.entered.map((e) => `${e.ind.code}:L${e.level}`).join(',');
  if (ent && ent !== defaultEnter()) u.searchParams.set('enter', ent); else u.searchParams.delete('enter');
  u.searchParams.delete('level'); // replaced by ?enter=
  const href = u.href.replace(/%2C/gi, ',').replace(/%3A/gi, ':'); // readable lat,lng and JS:L4
  if (href !== location.href) history.replaceState(null, '', href);
}

// ---------- use my location (outdoors) ----------
$('locate').onclick = () => {
  if (!window.isSecureContext) {
    showMessage('Location needs a secure (https) page. It works on the published site; choose a start point instead.', 'warn');
    return;
  }
  if (!('geolocation' in navigator)) { showMessage('Location is not available in this browser.', 'warn'); return; }
  showMessage('Finding your location…');
  navigator.geolocation.getCurrentPosition(onPosition, (err) => showMessage(err.code === err.PERMISSION_DENIED
    ? 'Location permission was denied. Choose a start point by search or by tapping a room.'
    : `Could not get your location (${err.message}). Choose a start point instead.`, 'warn'),
  { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
};

async function onPosition(pos) {
  const { longitude: lon, latitude: lat, accuracy } = pos.coords;
  map.getSource('me').setData({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [lon, lat] } });
  if (accuracy > MAX_ACCURACY_M) {
    showMessage(`Location accuracy is poor (±${Math.round(accuracy)} m). Choose a start point by search or by tapping a room.`, 'warn');
    return;
  }
  const here = CAMPUSES.get(state.campus);
  if (here) {
    const at = await campusAt(lon, lat);
    if (at !== state.campus) {
      const other = CAMPUSES.get(at);
      if (other) {
        showMessage(`You are at ${other.name}, not ${here.name}.`, 'warn',
          { label: `Switch to ${other.name}`, run: () => setCampus(at, { move: 'fly' }) }); // view only, no route
      } else showMessage(`You are outside ${here.name}. Use my location works on campus.`, 'warn');
      return;
    }
    if (state.campus !== PILOT && !outdoorOn()) {
      showMessage(`You are at ${here.name}. Routes are not available on this campus yet.`);
      return;
    }
  }
  if (state.indoors.length && insideOutline(lon, lat)) {
    showMessage('You seem to be inside the building, where GPS is unreliable. Choose a start point by search or by tapping a room.', 'warn');
    return;
  }
  if (outdoorOn()) { // Phase 2f: start at your position on the walking network
    const s = snap(graph, lon, lat, { maxM: SNAP_M, stepFree: state.stepFree });
    if (!s) { showMessage(`No path within ${SNAP_M} m of your location. Choose a start point on the map instead.`, 'warn'); return; }
    setEnd('from', { at: [lon, lat], label: 'Your location' }, { quiet: true });
    showMessage(`Starting from your location (±${Math.round(accuracy)} m, ${Math.round(s.dist)} m from the nearest path).`);
    return;
  }
  const entrances = graph.entrances.filter((n) => graph.level[n] === 1);
  const dist = (n) => metres([lon, lat], [graph.lon[n], graph.lat[n]]);
  const nearest = entrances.reduce((a, b) => (dist(b) < dist(a) ? b : a));
  const d = dist(nearest);
  if (d > MAX_DISTANCE_M) {
    showMessage(`You are about ${(d / 1000).toFixed(1)} km from P Building. Use my location works outdoors near the building.`, 'warn');
    return;
  }
  setEnd('from', { node: nearest, label: 'Entrance nearest to you' }, { quiet: true });
  showMessage(`Starting from the L1 entrance nearest to you (${Math.round(d)} m away, ±${Math.round(accuracy)} m).`);
}

function insideOutline(lon, lat) { // lowest floor of one of the campus's indoor buildings
  return !!indoorAt(lon, lat);
}
// campus whose outer boundary (dem_coverage.geojson: aoi_dem ∩ DEM, published) contains the point, else null
let coverage = null;
async function campusAt(lon, lat) {
  coverage ??= await optionalJson('dem_coverage.geojson');
  return coverage?.features.find((f) => insidePolygon(f.geometry, lon, lat))?.properties.campus_id ?? null;
}
function insidePolygon(g, lon, lat) {
  const polys = g.type === 'Polygon' ? [g.coordinates] : g.coordinates;
  return polys.some((rings) => rings.reduce((inside, ring) => (pointInRing(lon, lat, ring) ? !inside : inside), false));
}
function pointInRing(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

// ---------- tilt, mobile sheet, legend ----------
$('tilt').onclick = () => setView(state.tilt ? '2d' : '3d');
for (const b of $('viewsw').children) b.onclick = () => setView(b.dataset.view);
function setView(view) { // '2d', '3d', 'photo' (3D with the scan of a building, Round 16)
  const tilt = view !== '2d', turn = tilt !== state.tilt, was = state.photo;
  state.photo = view === 'photo';
  state.tilt = tilt;
  if (state.photo && !was) park(); else if (was && !state.photo) unpark();
  showPhoto();
  const [out] = state.photo && !was ? photoOutside() : [];
  if (out) toast(`${matchMedia('(hover: hover)').matches ? 'Point at' : 'Tap'} ${state.indoors.find((i) => i.code === out).name} to enter it`);
  if (!turn) { applyLevel(); if (out && !inView(out)) toScan(out); return; }
  $('tilt').setAttribute('aria-pressed', state.tilt);
  $('tilt').textContent = state.tilt ? '2D' : '3D';
  const vis = (on) => (on ? 'visible' : 'none');
  for (const id of ['rooms-3d', 'walls-3d', 'walls-3d-other', 'route-3d', 'room-hl-3d']) map.setLayoutProperty(id, 'visibility', vis(state.tilt));
  for (const id of ['outline-fill', 'outline-line', 'rooms-fill', 'rooms-line', 'walls-flat', 'room-hl']) map.setLayoutProperty(id, 'visibility', vis(!state.tilt));
  // 2D: every building flat, no extrusion, no tilt (maxPitch 0, no touch pitch); 3D: every building extruded, tilt up to MAX_PITCH_3D
  for (const id of ['campus-bldg-3d', 'campus-bldg-indoor-3d', 'campus-bldg-indoor-out-3d']) map.setLayoutProperty(id, 'visibility', vis(state.tilt));
  for (const id of ['campus-bldg-occ', 'campus-bldg-occ-line']) map.setLayoutProperty(id, 'visibility', vis(state.tilt));
  for (const id of ['campus-bldg-flat', 'campus-bldg-flat-line', 'campus-bldg-indoor', 'campus-bldg-indoor-line',
    'campus-bldg-indoor-out', 'campus-bldg-indoor-out-line']) map.setLayoutProperty(id, 'visibility', vis(!state.tilt));
  map.setMaxPitch(state.tilt ? MAX_PITCH_3D : 0);
  if (state.tilt) map.touchPitch.enable(); else map.touchPitch.disable();
  applyLevel();
  applyTerrain();
  const view3 = { pitch: state.tilt ? TILT_PITCH : 0, bearing: state.tilt ? -20 : 0 };
  if (out && !inView(out)) toScan(out, view3); else map.easeTo({ ...view3, duration: 600 });
}

// ---------- laser scans of buildings (Round 16) ----------
// data/pointcloud/<code>/ (scripts/pointcloud/): 3D photo view (js/cloud.js) and the camera window on a route (js/walk.js, js/walkview.js).
// Buildings with a published scan: campuses.json "scans"; ?scan=P tries one that is not listed yet. Without a scan nothing changes.
// Photo view (Stefan, 2026-12-24): a building is seen from outside with its surroundings, at any zoom; its scanned floor only after "Enter
// building", then without the surroundings; zooming out past the building view, "Exit building" or the x of its floor row lead outside again.
function scanCodes() { return new Set([...(campusesJson?.scans ?? []), new URL(location.href).searchParams.get('scan')].filter((c) => /^[A-Z]{1,4}$/.test(c ?? ''))); }
const photoCodes = () => (state.photo ? state.indoors.map((i) => i.code).filter((c) => scans.get(c)?.levels) : []);
const photoFloors = () => photoCodes().filter((c) => scans.get(c).levels[levelOf(c)]); // entered, and the floor shown was scanned
const photoOutside = () => photoCodes().filter((c) => levelOf(c) === undefined);
const scanFloorColour = (c) => `rgb(${(scans.get(c).levels[levelOf(c)].floor?.rgb ?? [120, 120, 116]).join(',')})`; // until its picture is there; edges
function wantScans() { // called when the campus or the entered buildings change
  if (!campusSet) return; // another campus may be meant: nothing of the start campus is loaded for it
  for (const { code } of state.indoors) {
    if (!scanCodes().has(code) || scans.has(code)) continue;
    scans.set(code, {}); // asked for
    loadScan(code, dataUrl('')).then((s) => { if (s) { scans.set(code, s); showPhoto(); renderWalk(); applyLevel(); } });
  }
  showPhoto();
}
function showPhoto() {
  const can = state.indoors.some((i) => scans.get(i.code)?.levels);
  $('viewsw').hidden = !can;
  $('tilt').hidden = can;
  if (!can) state.photo = false;
  for (const b of $('viewsw').children) b.setAttribute('aria-pressed', b.dataset.view === (state.photo ? 'photo' : state.tilt ? '3d' : '2d'));
  for (const [code, scan] of scans) {
    const id = `photo-${code}`, on = photoCodes().includes(code), layer = map.getLayer(id);
    if (on && !layer) {
      const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M;
      const toLocal = ([lon, lat]) => [(lon - scan.anchor[0]) * scan.kx, (lat - scan.anchor[1]) * scan.ky];
      scan.layer = photoLayer(scan, { id, budget: window.matchMedia('(pointer: coarse)').matches ? 1.2e6 : 3.5e6,
        shown: () => { // the surroundings with the building from outside, or its floor
          const l = levelOf(code);
          return l === undefined ? { level: 0, base: 0 } : map.getZoom() < INDOOR_SWITCH_ZOOM ? null
            : { level: l, base: Math.max(0, l - Math.min(...campusLevels())) * gap + SLAB_M, glass: !!state.result?.found }; // no wall hides the route
        },
        eye: () => { const c = map.getCenter(), el = map.getContainer(); return cameraOf({ center: [c.lng, c.lat], zoom: map.getZoom(), pitch: map.getPitch(),
          bearing: map.getBearing(), fov: map.getVerticalFieldOfView(), width: el.clientWidth, height: el.clientHeight }, toLocal).pos; } });
      map.addLayer(scan.layer, 'route-3d');
    } else if (!on && layer) map.removeLayer(id);
  }
  if (map.getLayer('road-labels-c')) map.setLayerZoomRange('road-labels-c', 14, photoCodes().length ? 18 : 24); // close up, street names would lie on the photo
  const key = photoOutside().join(), credit = photoOutside().map((c) => scans.get(c).levels[0].aerial?.credit).find(Boolean);
  photoCredit.hidden = !credit;
  photoCredit.textContent = credit ?? '';
  if (key !== bodies) { bodies = key; map.getSource('photo-body')?.setData({ type: 'FeatureCollection', features: photoOutside().flatMap(bodyOf) }); }
}
// what stands behind the scanned facade, which has gaps and no roof: the floors' outlines, as high as the scan measured
let bodies = '';
function bodyOf(code) {
  const { anchor: [lon, lat], kx, ky, levels: { 0: { body } } } = scans.get(code);
  const props = state.bldgData?.features.find((f) => f.properties.has_indoor === code)?.properties ?? { has_indoor: code };
  return body.parts.map(({ lo, hi, ring }) => ({ type: 'Feature', properties: { ...props, wall: `rgb(${body.rgb.join(',')})`, lo, hi },
    geometry: { type: 'Polygon', coordinates: [ring.map(([x, y]) => [lon + x / kx, lat + y / ky])] } }));
}
// photo view switched on: a building the app itself entered (start view, route) is seen from outside; switched off: it is entered again
function park() {
  for (const e of [...state.entered]) if (!e.own && photoCodes().includes(e.ind.code)) { leave(e.ind.code); state.parked = e; }
}
function unpark() {
  const p = state.parked;
  state.parked = null;
  if (p && levelOf(p.ind.code) === undefined) enter(p.ind, p.level);
}
let zoomWas = 0;
map.on('zoom', () => { // photo view: zoomed out past the building view: outside again
  const z = map.getZoom(), out = zoomWas >= INDOOR_SWITCH_ZOOM && z < INDOOR_SWITCH_ZOOM;
  zoomWas = z;
  if (out) for (const e of [...state.entered]) if (photoCodes().includes(e.ind.code)) { leave(e.ind.code); state.parked = e; }
});
const boundsOf = (code) => state.indoors.find((i) => i.code === code).bounds;
function inView(code) { // the building's middle is on the part of the map not covered by the panel
  const [w, s, e, n] = boundsOf(code).flat(), q = map.project([(w + e) / 2, (s + n) / 2]), p = padding(), el = map.getContainer();
  return q.x > p.left - 20 && q.x < el.clientWidth - p.right + 20 && q.y > p.top - 20 && q.y < el.clientHeight - p.bottom + 20;
}
function toScan(code, view = {}) { map.fitBounds(boundsOf(code), { padding: padding(map.getPadding()), maxZoom: 18.2, duration: 800, ...view }); }

// ---------- camera window ----------
const GPS_MAX_M = 25, OFF_ROUTE_M = 20; // a fix less accurate, or farther from the route, does not move the view
const walker = { view: null, scan: null, line: null, prof: null, starts: [], d: 0, gps: null, cursor: null };
function renderWalk() { // for the route shown, if it enters a scanned building
  const r = state.result, code = r?.found && walker.prof ? r.legs?.map(([, b]) => b).find((b) => scans.get(b)?.levels) : null;
  $('walk').hidden = $('walk-pos').hidden = !code;
  $('route').insertBefore($('profile'), code ? $('steps') : null); // the profile with its slider right below the picture
  if (!code) { stopGps(); walker.line = null; walker.cursor?.setAt(null); return; }
  const scan = scans.get(code);
  if (walker.scan !== scan) {
    walker.view?.destroy();
    if (walker.view) $('walk-view').replaceWith($('walk-view').cloneNode()); // a lost context cannot be used again
    walker.scan = scan;
    walker.view = createWalkView($('walk-view'), scan, { onState: walkNote, onLabel: (at) => {
      $('walk-dest').hidden = !at;
      if (at) { $('walk-dest').style.left = `${at[0] * 100}%`; $('walk-dest').style.top = `${at[1] * 100}%`; } } });
  }
  if (!walker.view) { $('walk').hidden = $('walk-pos').hidden = true; return; } // no WebGL 2
  walker.line = walkLine({ pts: walker.prof.pts.map((p) => (p.level > 0 && edgeBldg(p.edge) !== code ? { ...p, level: 0 } : p)) }, scan);
  walker.view.setLine(walker.line);
  walker.starts = stepStarts(walker.steps, walker.prof.length);
  $('walk-src').textContent = '';
  $('walk-dest').textContent = placeLabel(state.to);
  $('walk-pos').max = walker.prof.length.toFixed(1);
  walkTo(0);
  if (isMobile()) { // picture, profile and slider together, half of the screen stays map
    setSheet('default'); // taller while the picture is shown: sheetHeights
    $('panel').scrollTop = $('walk').offsetTop - 62;
  }
}
function walkTo(d) {
  if (!walker.line) return;
  walker.d = Math.min(walker.prof.length, Math.max(0, d));
  const p = poseAt(walker.line, walker.d), s = stepAt(walker.starts, walker.d);
  $('walk-pos').value = walker.d;
  $('walk-pos').setAttribute('aria-valuetext', `${Math.round(walker.d)} m of ${Math.round(walker.prof.length)} m`);
  walker.cursor?.setAt(walker.d);
  map.getSource('profile-pt').setData({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } });
  const left = s.step.metres > 0 && s.step.end - s.step.start - s.left > 1 ? s.step.text.replace(/about \d+ m/, `${Math.max(1, Math.round(s.left))} m`) : s.step.text;
  $('walk-step').textContent = left;
  walker.pose = p;
  if (p.level > 0 && levelOf(walker.scan.building) !== undefined && levelOf(walker.scan.building) !== p.level) setLevel(p.level, walker.scan.building);
  const at = shownAt(walker.line, walker.scan.levels, walker.d);
  if (at === null) walkNote('none'); else walker.view.show({ ...poseAt(walker.line, at), towards: at < walker.d ? p : at > walker.d ? pointAt(walker.line, at + 4) : floorEnd(walker.line, at) }); // leaving a room: along the route
}
function walkNote(s, info) {
  const n = $('walk-note');
  if (walker.gps === null) $('walk-src').textContent = s === 'ok' ? (info.photo ? `Photo, ${walker.scan.date}` : 'Drawn from the laser scan') : '';
  if (s === 'none') {
    const on = nextScanned(walker.line, walker.scan.levels, walker.d) ?? nextScanned(walker.line, walker.scan.levels, walker.d, -1);
    n.innerHTML = `<span>${walker.pose.level > 0 ? 'No scan picture at this place.' : 'No pictures here. They begin near the building.'}</span>`
      + `${on === null ? '' : `<button type="button" data-d="${on}">${on > walker.d ? `Go ${Math.round(on - walker.d)} m ahead` : 'Go back to it'}</button>`}`;
  } else if (s === 'error') n.textContent = 'The pictures could not be loaded. Check your connection and move the slider.';
  n.classList.toggle('none', s === 'none');
  n.hidden = s !== 'none' && s !== 'error';
}
$('walk-note').onclick = (e) => { if (e.target.dataset.d) walkTo(Number(e.target.dataset.d)); };
$('walk-pos').oninput = () => { stopGps(); walkTo(Number($('walk-pos').value)); };
$('walk-gps').onclick = () => {
  if (walker.gps !== null) { stopGps(); return; }
  if (!window.isSecureContext || !('geolocation' in navigator)) { showMessage('Location is not available here. Move the slider under the elevation profile instead.', 'warn'); return; }
  $('walk-gps').setAttribute('aria-pressed', 'true');
  $('walk-src').textContent = 'Waiting for GPS…';
  walker.gps = navigator.geolocation.watchPosition(onWalkFix, (err) => { // no fix for a while is normal indoors: keep listening
    if (err.code === err.PERMISSION_DENIED) stopGps();
    $('walk-src').textContent = err.code === err.PERMISSION_DENIED ? 'Location permission denied: use the slider' : 'No GPS here: use the slider';
  },
    { enableHighAccuracy: true, maximumAge: 2000, timeout: 20000 });
};
function onWalkFix(pos) {
  if (!walker.line) return;
  const { longitude: lon, latitude: lat, accuracy } = pos.coords, { anchor, kx, ky } = walker.scan;
  map.getSource('me').setData({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [lon, lat] } });
  if (accuracy > GPS_MAX_M) { $('walk-src').textContent = `GPS too weak (±${Math.round(accuracy)} m): use the slider`; return; }
  const at = nearestAlong(walker.line, (lon - anchor[0]) * kx, (lat - anchor[1]) * ky, walker.d);
  if (at.off > OFF_ROUTE_M + accuracy) { $('walk-src').textContent = `You are ${Math.round(at.off)} m from the route`; return; }
  $('walk-src').textContent = `Following GPS (±${Math.round(accuracy)} m)`;
  walkTo(at.d);
}
function stopGps() {
  if (walker.gps !== null) { navigator.geolocation.clearWatch(walker.gps); $('walk-src').textContent = ''; }
  walker.gps = null;
  $('walk-gps').setAttribute('aria-pressed', 'false');
}
// 3D terrain only when tilted and the campus has relief worth it (campuses.json terrain_3d). MapLibre stands
// each extrusion on the DEM at its centroid (walls from 10 m below it), so on slopes the uphill side sinks:
// with terrain on, buildings with roof_ahd (Phase 2e) are extruded to that absolute roof level instead.
function applyTerrain() {
  const on = state.tilt && CAMPUSES.get(state.campus)?.terrain_3d === true;
  if (on === !!map.getTerrain()) return;
  map.setTerrain(on ? { source: 'dem3d', exaggeration: 1 } : null);
  map.setPaintProperty('campus-bldg-3d', 'fill-extrusion-height', on ? BLDG_HEIGHT_TERRAIN : BLDG_HEIGHT);
}
function setContours(on) {
  state.contours = on;
  $('contours').setAttribute('aria-pressed', on);
  for (const id of ['contours', 'contour-labels']) map.setLayoutProperty(id, 'visibility', on ? 'visible' : 'none');
}
$('contours').onclick = () => setContours(!state.contours);
// "Data & attribution" (link in the (i) attribution; the attribution HTML is re-rendered, so delegate)
document.addEventListener('click', (e) => {
  if (e.target.closest('a.about-link')) { e.preventDefault(); $('about').showModal(); }
});
$('about-close').onclick = () => $('about').close();
// ---------- mobile sheet (2026-12-17) ----------
// 'sheet': height snaps min (handle + one-line summary, ~72 px + safe area) / default (1/3 of the visible screen) / max (85 %);
// drag with velocity snap, "Map" (-> min) / "Menu" (-> max) buttons, tapping the handle toggles min <-> default. 'side'
// (landscape phones): left panel 33 % (map >= 66 %; max 60 %), min = a header card. The user's last choice is kept for the session; the
// keyboard inset (visualViewport) lifts the sheet; map.resize() and a refit of the route after every change.
function safeBottom() { const v = parseFloat(getComputedStyle($('panel')).paddingBottom) - 12; return Number.isFinite(v) ? Math.max(0, v) : 0; }
function vview() { const v = window.visualViewport; return v ? { h: v.height, kb: Math.max(0, Math.round(innerHeight - v.height - v.offsetTop)) } : { h: innerHeight, kb: 0 }; }
// default: a third; with the camera window (Round 16) the picture, the profile and its slider, at most 65 %
const sheetHeights = (h) => ({ min: Math.round(72 + safeBottom()), max: Math.round(h * 0.85),
  default: Math.round($('walk').hidden ? h / 3 : Math.min(h * 0.65, $('profile-legend').offsetTop - $('walk').offsetTop + 66 + safeBottom())) });
function setSheet(snap, { user = false, px = null, fit = true } = {}) {
  const p = $('panel'), L = layout(), root = document.documentElement.style;
  if (L === 'desk') { p.classList.remove('min', 'max'); root.removeProperty('--sheet-h'); root.removeProperty('--kb'); sheet.h = 0; sheet.kb = 0; return; }
  if (snap) sheet.snap = snap;
  if (user && snap) sessionStorage.setItem('campusnav.sheet', snap);
  const { h, kb } = vview();
  sheet.kb = L === 'sheet' ? kb : 0;
  p.classList.toggle('min', sheet.snap === 'min' && px == null);
  p.classList.toggle('max', sheet.snap === 'max' && px == null);
  if (L === 'sheet') sheet.h = px ?? sheetHeights(h)[sheet.snap];
  else sheet.w = Math.round(innerWidth * (sheet.snap === 'max' ? 0.6 : 0.33));
  root.setProperty('--sheet-h', `${sheet.h}px`);
  root.setProperty('--kb', `${sheet.kb}px`);
  if (px != null) return; // dragging
  clearTimeout(sheet.t);
  sheet.t = setTimeout(() => { // after the CSS transition
    map.resize();
    if (fit && sheet.fit && !$('route').hidden) map.fitBounds(sheet.fit, { padding: padding(map.getPadding()), maxZoom: 20, duration: 300 });
  }, 230);
}
const SNAPS = ['min', 'default', 'max'];
$('sheet-min').onclick = () => setSheet('min', { user: true });
$('sheet-max').onclick = () => setSheet('max', { user: true });
const toggleSheet = () => setSheet(sheet.snap === 'min' ? 'default' : 'min', { user: true });
$('handle').onclick = () => { if (sheet.dragged) { sheet.dragged = false; return; } toggleSheet(); }; // a tap, not the end of a drag
$('handle').onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleSheet(); } };
$('sheethead').addEventListener('pointerdown', (e) => {
  if (layout() !== 'sheet' || e.target.closest('button')) return;
  const p = $('panel'), y0 = e.clientY, h0 = sheet.h, hs = sheetHeights(vview().h), pts = [[e.timeStamp, e.clientY]];
  let moved = false;
  $('sheethead').setPointerCapture(e.pointerId);
  p.classList.add('dragging');
  const move = (ev) => {
    if (Math.abs(ev.clientY - y0) > 6) moved = true;
    pts.push([ev.timeStamp, ev.clientY]);
    if (pts.length > 6) pts.shift();
    if (moved) setSheet(null, { px: Math.max(hs.min, Math.min(hs.max, h0 - (ev.clientY - y0))) });
  };
  const up = (ev) => {
    $('sheethead').removeEventListener('pointermove', move);
    $('sheethead').removeEventListener('pointerup', up);
    $('sheethead').removeEventListener('pointercancel', up);
    p.classList.remove('dragging');
    if (!moved) return; // a tap: the handle's click toggles
    sheet.dragged = true;
    setTimeout(() => { sheet.dragged = false; }, 400);
    const [t0, ya] = pts[0], [t1, yb] = pts[pts.length - 1], v = t1 > t0 ? (yb - ya) / (t1 - t0) : 0; // px / ms, + = down
    const cur = sheet.h;
    let snap = SNAPS.reduce((a, k) => (Math.abs(hs[k] - cur) < Math.abs(hs[a] - cur) ? k : a), 'default');
    if (Math.abs(v) > 0.4) { // a flick: the next snap in its direction
      const order = SNAPS.filter((k) => (v < 0 ? hs[k] > cur + 1 : hs[k] < cur - 1));
      if (order.length) snap = v < 0 ? order[0] : order[order.length - 1];
    }
    setSheet(snap, { user: true });
  };
  $('sheethead').addEventListener('pointermove', move);
  $('sheethead').addEventListener('pointerup', up);
  $('sheethead').addEventListener('pointercancel', up);
});
// one-line summary in the sheet header: the route, else From -> To
const sheetSum = () => {
  const val = (id) => ($(id).classList.contains('muted') ? '' : $(id).textContent.trim()); // muted: the empty-state hint
  const f = val('from-label'), t = val('to-label');
  const v = !$('route').hidden && $('summary').textContent ? $('summary').textContent
    : f || t ? `${f || 'Start?'} → ${t || 'Destination?'}` : 'Search a room or building';
  if ($('sheet-sum').textContent !== v) $('sheet-sum').textContent = v;
};
const sumObs = new MutationObserver(sheetSum);
for (const id of ['from-label', 'to-label', 'summary']) sumObs.observe($(id), { subtree: true, childList: true, characterData: true, attributes: true });
sumObs.observe($('route'), { attributes: true, attributeFilter: ['hidden'] });
sheetSum();
const relayout = () => setSheet(sheet.snap, { fit: true });
for (const mq of [MQ_SHEET, MQ_SIDE]) mq.addEventListener('change', relayout);
addEventListener('resize', relayout);
window.visualViewport?.addEventListener('resize', relayout);
setSheet(sessionStorage.getItem('campusnav.sheet') || 'default');
$('legend').innerHTML = LEGEND.map(([name, cat]) => `<li><i style="background:${CATEGORY_COLOURS[cat]}"></i>${name}</li>`).join('');

// ---------- feedback (2026-12-14): in-app form -> Cloudflare Turnstile -> Worker -> GitHub issue (no account needed) ----------
// The Turnstile script loads only when the form first opens; the Worker verifies the token (siteverify) and files the issue.
export function appStateUrl() {
  const app = new URL(location.href);
  const c = map.getCenter();
  app.searchParams.set('at', `${c.lat.toFixed(6)},${c.lng.toFixed(6)}`);
  app.searchParams.set('z', map.getZoom().toFixed(2));
  app.searchParams.delete('level');
  const ent = state.entered.map((e) => `${e.ind.code}:L${e.level}`).join(','); // the entered buildings and their floors
  if (ent) app.searchParams.set('enter', ent); else app.searchParams.delete('enter');
  return app.href.replace(/%2C/gi, ',').replace(/%3A/gi, ':');
}
let tsWidget = null;
let tsLoading = null;
function loadTurnstile() {
  if (window.turnstile) return Promise.resolve();
  tsLoading ??= new Promise((resolve, reject) => {
    window.campusnavTurnstileReady = () => resolve();
    const sc = document.createElement('script');
    sc.src = `${TURNSTILE_JS}?render=explicit&onload=campusnavTurnstileReady`;
    sc.async = true;
    sc.defer = true;
    sc.onerror = () => { tsLoading = null; reject(new Error('turnstile')); };
    document.head.appendChild(sc);
  });
  return tsLoading;
}
function fbStatus(text, kind = '') {
  const el = $('fb-status');
  el.textContent = text;
  el.className = `fb-status ${kind}`;
}
async function openFeedback() {
  const where = [state.indoor?.name, state.selected, state.from?.id && `from ${state.from.id}`, state.to?.id && `to ${state.to.id}`]
    .filter(Boolean).join(', ');
  $('fb-campus').value = (CAMPUSES.get(state.campus)?.name ?? state.campus ?? '') + (where ? ` (${where})` : '');
  $('fb-app').value = appStateUrl();
  $('fb-version').value = APP_VERSION;
  fbStatus('');
  $('fb-send').disabled = false;
  $('feedback').showModal();
  try {
    await loadTurnstile();
    const box = $('fb-turnstile');
    if (tsWidget === null) {
      tsWidget = window.turnstile.render(box, { sitekey: LOCAL_HOST ? TURNSTILE_TEST_SITEKEY : box.dataset.sitekey, action: box.dataset.action });
    }
  } catch {
    fbStatus('The spam check could not load. Please try again later.', 'err');
  }
}
async function sendFeedback(e) {
  e.preventDefault();
  const f = $('fb-form');
  const desc = $('fb-desc').value.trim();
  if (desc.length < 5 || desc.length > 4000) { fbStatus('Please describe it in 5 to 4000 characters.', 'err'); $('fb-desc').focus(); return; }
  if ($('fb-email').value && !$('fb-email').checkValidity()) { fbStatus('Please check the email address (or leave it empty).', 'err'); return; }
  const tsResponse = tsWidget !== null ? window.turnstile?.getResponse(tsWidget) : '';
  if (!tsResponse) { fbStatus('Please wait for the spam check to finish, then send again.', 'err'); return; }
  const body = Object.fromEntries(new FormData(f));
  body.description = desc;
  body['cf-turnstile-response'] = tsResponse;
  $('fb-send').disabled = true;
  fbStatus('Sending…');
  try {
    const r = await fetch(FEEDBACK_ENDPOINT, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (r.ok && j.ok) {
      fbStatus(`Thank you – sent${j.issue ? ` as #${j.issue}` : ''}.`, 'ok');
      $('fb-desc').value = '';
    } else {
      fbStatus(j.error || 'Feedback could not be sent. Please try again later.', 'err');
    }
  } catch {
    fbStatus('Feedback could not be sent (no connection). Please try again later.', 'err');
  } finally {
    $('fb-send').disabled = false;
    if (tsWidget !== null) window.turnstile?.reset(tsWidget); // tokens are single-use
  }
}
$('fb-open').onclick = openFeedback;
$('fb-form').onsubmit = sendFeedback;
$('fb-close').onclick = () => $('feedback').close();
