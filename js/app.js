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
import { PROFILE_KINDS, profileData, renderProfile } from './profile.js';
import { search, findRoom } from './search.js';

const ROUTE = '#d4007a';
export const APP_VERSION = '2026-12-14'; // shown in feedback reports
const FEEDBACK_REPO = 'https://github.com/StefaPete/campusnav-feedback/issues/new';
const CATEGORY_COLOURS = {
  office: '#a9c8ec', teaching: '#f6c86b', lab: '#cdb8ea', meeting: '#a9d9a0',
  circulation: '#e4e4e2', toilet: '#86d0c9', stair: '#e98b8b', lift: '#e98b8b',
  services: '#e9dfc8', storage: '#e9dfc8', amenity: '#f3dcc8', other: '#efece6',
  external: '#e3ead9', unnamed: '#efece6',
};
const LEGEND = [['Office', 'office'], ['Teaching', 'teaching'], ['Lab', 'lab'], ['Meeting', 'meeting'],
  ['Circulation', 'circulation'], ['Toilet', 'toilet'], ['Stair / lift', 'stair'],
  ['Services / storage', 'services'], ['Amenity', 'amenity'], ['Other', 'other']];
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
  const full = modelled ? ['format', name, { 'font-scale': 1.1 }, '\n', {}, ['concat', 'indoor map · ', ['coalesce', ['get', 'indoor_range'], '']],
    { 'font-scale': 0.8 }] : name;
  return { 'text-field': ['step', ['zoom'], code, nz, full],
    'text-size': ['interpolate', ['linear'], ['zoom'], 15, 9, nz - 0.01, 11, nz, 11, Math.max(18, nz + 0.5), 14],
    'text-allow-overlap': false, 'text-padding': 2, 'text-max-width': 9,
    'symbol-sort-key': modelled ? 0 : ['case', ['to-boolean', ['get', 'bldg_no']], 1, 2] };
}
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
      const { graph: kg, overlay: ov } = combineIndoor(ok);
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
  return { id: b.id, code: b.code, name: b.name, levels: b.levels.map((l) => l.level).sort((x, y) => y - x), bounds: b.bounds,
    approximate: b.approximate === true, rooms: rs, outlines: b.levels, roomsUrl: dataUrl(dir + b.rooms), wallsUrl: dataUrl(dir + b.walls) };
}

// from / to: {id} a room, {node, label} a graph node (entrance), {at: [lon, lat], label, footprint?, note?} a point
// (snapped to the outdoor network when routing; footprint: a building without indoor data)
const state = { level: 1, from: null, to: null, selected: null, stepFree: false, result: null, tilt: false, indoor: INDOOR_P,
  indoors: P_LIST, // all indoor buildings of the selected campus (state.indoor: the one entered, its floors in the floor selector)
  contours: false, buildings: [], campus: CAMPUSES.has(campusesJson?.default) ? campusesJson.default : CAMPUSES.keys().next().value ?? null };

const metres = ([x0, y0], [x1, y1]) => Math.hypot((x1 - x0) * graph.kx, (y1 - y0) * graph.ky);
const outdoorOn = () => !!outdoorJson; // point routing on the selected campus
const isMobile = () => matchMedia('(max-width: 700px)').matches;
// map padding beside the panel / sheet for fitBounds. MapLibre adds the map's current padding (cur) to it,
// so clamp the sum to leave >= 80 px of the canvas free (a tall sheet with the profile would otherwise
// make fitBounds fail on phones)
const padding = (cur = { top: 0, right: 0, bottom: 0, left: 0 }) => {
  const p = isMobile()
    ? { top: 60, right: 70, left: 20, bottom: $('panel').offsetHeight + 20 }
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
map.touchPitch.disable();
window.campusnav = { map, state, get graph() { return graph; }, visibleCentre: () => visibleCentre(), feedbackUrl: (t) => feedbackUrl(t) }; // handle for debugging and checks

const empty = { type: 'FeatureCollection', features: [] };
// campus-wide floor (2026-12-09 redesign): every indoor building of the campus shows the selected floor only; a
// building without that floor shows no plan but a dark footprint with its name and floor range
const onLevel = () => ['==', ['get', 'level'], state.level];
// floors offered by the floor selector: all floors of the campus's indoor buildings, top first
const campusLevels = () => {
  const set = new Set((state.indoors?.length ? state.indoors : [INDOOR_P]).flatMap((i) => i.levels));
  return [...set].sort((a, b) => b - a);
};
const noLevelCodes = () => (state.indoors ?? []).filter((i) => i.code && i !== INDOOR_P && !i.levels.includes(state.level)).map((i) => i.code);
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
  // 2D mode: the non-modelled buildings flat (fill + outline); modelled buildings keep their extrusion (campus-bldg-indoor)
  add({ id: 'campus-bldg-flat', type: 'fill', source: 'campus-bldg', filter: ['!', indoor],
    paint: { 'fill-color': bcol, 'fill-opacity': fade(0.9, 0.4, 17, 18) } });
  add({ id: 'campus-bldg-flat-line', type: 'line', source: 'campus-bldg', filter: ['!', indoor],
    paint: { 'line-color': '#b5b1a8', 'line-width': 0.8, 'line-opacity': fade(1, 0.5, 17, 18) } });
  add({ id: 'campus-bldg-indoor', type: 'fill-extrusion', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'fill-extrusion-color': '#e7b3cf', 'fill-extrusion-height': height,
      'fill-extrusion-opacity': fade(0.9, 0.3, 17, INDOOR_SWITCH_ZOOM) } });

  // building view: indoor buildings without the selected floor as a dark footprint (filter set in applyLevel)
  const none = ['in', ['get', 'has_indoor'], ['literal', []]];
  add({ id: 'bldg-nolevel-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'campus-bldg', filter: none,
    paint: { 'fill-color': '#6f747c', 'fill-opacity': fade(0.4, 0.85, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'bldg-nolevel-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'campus-bldg', filter: none,
    paint: { 'line-color': '#4a4e55', 'line-width': 1 } });
  const colour = ['match', ['get', 'category'], ...Object.entries(CATEGORY_COLOURS).flat(), '#efece6'];
  add({ id: 'outline-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'outline',
    paint: { 'fill-color': '#ffffff', 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'outline-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'outline', paint: { 'line-color': '#9a968e', 'line-width': 1 } });
  add({ id: 'rooms-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'rooms',
    paint: { 'fill-color': colour, 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'rooms-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'rooms', paint: { 'line-color': '#b9b4aa', 'line-width': 0.6 } });
  add({ id: 'walls-flat', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'walls', paint: { 'fill-color': '#5b5f66' } });
  // stacked floors (3D on): selected floor (-3d) and the other floors (-3d-other); heights set in applyStack
  const stack = (id, source, extra, opacity) => add({ id, minzoom: INDOOR_SWITCH_ZOOM, type: 'fill-extrusion', source,
    layout: { visibility: 'none' }, paint: { 'fill-extrusion-opacity': opacity, 'fill-extrusion-base': 0, 'fill-extrusion-height': 1, ...extra } });
  stack('walls-3d-other', 'walls', { 'fill-extrusion-color': OTHER_FLOOR.colour }, OTHER_FLOOR.opacity);
  stack('rooms-3d', 'rooms', { 'fill-extrusion-color': colour }, 1);
  stack('walls-3d', 'walls', { 'fill-extrusion-color': '#8d929b' }, 1);
  map.addSource('route3d', { type: 'geojson', data: empty });
  stack('route-3d', 'route3d', { 'fill-extrusion-color': ROUTE }, 0.95);
  stack('room-hl-3d', 'rooms', { 'fill-extrusion-color': ROUTE }, 0.9);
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
  add({ id: 'campus-bldg-label', type: 'symbol', source: 'campus-bldg', minzoom: 15, filter: ['all', ['!', indoor],
    ['!=', ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ['get', 'bldg_name'], ''], '']],
  layout: { ...labelLayout(LABEL_NAME_ZOOM_DEFAULT, false), 'text-font': ['Noto Sans Medium'] }, paint: labelPaint }, true);
  add({ id: 'bldg-nolevel-label', type: 'symbol', source: 'campus-bldg', minzoom: INDOOR_SWITCH_ZOOM, filter: none,
    layout: { 'text-field': ['format', ['coalesce', ['get', 'indoor_name'], ['get', 'bldg_name'], ['get', 'osm_name'], ['get', 'has_indoor']],
      { 'font-scale': 1.1 }, '\n', {}, ['coalesce', ['get', 'indoor_range'], ''], { 'font-scale': 0.95 }],
      'text-font': ['Noto Sans Medium'], 'text-size': 12, 'text-allow-overlap': false, 'text-padding': 2, 'text-max-width': 9 },
    paint: { 'text-color': '#ffffff', 'text-halo-color': '#3c4046', 'text-halo-width': 1.4 } }, true);
  add({ id: 'campus-bldg-indoor-label', type: 'symbol', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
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
  map.on('click', 'campus-bldg-indoor', (e) => {
    if (state.choosing) return;
    if (map.queryRenderedFeatures(e.point, { layers: ['rooms-fill'] }).length) return; // rooms first
    openBuilding(e.features[0].properties, e.lngLat);
  });
  map.on('mouseenter', 'campus-bldg-indoor', () => { if (!state.choosing) map.getCanvas().style.cursor = 'pointer'; });
  map.on('mouseleave', 'campus-bldg-indoor', () => { if (!state.choosing) map.getCanvas().style.cursor = ''; });
  map.on('zoom', updateLabels);
  // Phase 2f: choose on map (next click), right-click / long-press menu "Route from here / to here"
  map.on('click', (e) => {
    if (!state.choosing) return;
    const which = state.choosing;
    endChoose();
    setPoint(which, e.lngLat);
  });
  map.on('contextmenu', (e) => openPointMenu(e.lngLat));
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
  if (!CAMPUSES.size) { $('campus').hidden = true; return; }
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
  setIndoor(indoors[0] ?? null, { keepLevel: true });
  if (move === 'fly' || !campusLevels().includes(state.level)) setLevel(Math.min(...campusLevels())); // a switch: the lowest floor
  const nz = LABEL_NAME_ZOOM[id] ?? LABEL_NAME_ZOOM_DEFAULT;
  for (const [layer, mod] of [['campus-bldg-label', false], ['campus-bldg-indoor-label', true]]) {
    for (const [k, v] of Object.entries(labelLayout(nz, mod))) map.setLayoutProperty(layer, k, v);
  }
  // walking network (with any local overlay paths and the splits at its joins)
  map.getSource('walk-net').setData(outdoorJson ? { type: 'FeatureCollection', features: graph.geom.flatMap((g, i) => (g ? [{
    type: 'Feature', properties: { kind: graph.edges[i][4] },
    geometry: { type: 'LineString', coordinates: g.map(([x, y]) => [x, y]) } }] : [])) } : empty);
  map.getSource('contours').setData(contours ?? empty);
  map.getSource('campus-bldg').setData(buildings ?? empty);
  state.bldgData = buildings;
  for (const k of ['from', 'to']) $(`${k}-pick`).hidden = !outdoorOn();
  updateHints(); // From / To hints of this campus
  state.campusData = { contours: !!contours, buildings: full ? 'full' : buildings ? 'public' : 'none' };
  const named = (p) => (full ? { code: p.bldg_no ?? '', name: p.bldg_name ?? '' } : { code: '', name: p.osm_name ?? '' });
  // search aliases: the indoor building's name (e.g. Sports Science Hub) and the OSM name (South Australian Sports Institute)
  state.buildings = (buildings?.features ?? []).map((f) => ({ kind: 'building', ...named(f.properties),
    alias: [f.properties.indoor_name, f.properties.osm_name].filter((s) => typeof s === 'string' && s),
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
// the indoor building entered (state.indoor): its floors in the floor selector, its name in the steps; the lowest floor shown
function setIndoor(ind, { keepLevel = false } = {}) {
  if (ind !== state.indoor) {
    state.indoor = ind;
    if (ind && !keepLevel && !ind.levels.includes(state.level)) state.level = Math.min(...ind.levels);
  }
  applyLevel();
}
// switch to the campus indoor building with this code (a room or footprint of another building chosen)
function useBuilding(code) {
  const ind = state.indoors.find((i) => i.code === code);
  if (ind && ind !== state.indoor) setIndoor(ind);
}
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
  if (f) Object.assign(f.properties, { has_indoor: ind.code, indoor_name: ind.name ?? ind.code, indoor_range: levelRange(ind) });
}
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
function setLevel(level) {
  state.level = level;
  applyLevel();
}

// stacked floors: floor index = level - the campus's lowest level; floor base = index x floor_gap_m
function applyStack(f = onLevel()) {
  if (!map.getLayer('rooms-3d')) return;
  const gap = campusesJson?.floor_gap_m ?? DEFAULT_FLOOR_GAP_M;
  const base = ['*', ['max', 0, ['-', ['get', 'level'], Math.min(...campusLevels())]], gap];
  const ids = [state.from?.id, state.to?.id, state.selected].filter(Boolean);
  const hl = ['all', f, ['in', ['get', 'room_id'], ['literal', ids]]];
  for (const [id, filter, lo, hi] of [
    ['rooms-3d', f, base, ['+', base, SLAB_M]],
    ['walls-3d', f, ['+', base, SLAB_M], ['+', base, SLAB_M + STACK_WALL_M]],
    ['walls-3d-other', ['!', f], ['+', base, SLAB_M], ['+', base, SLAB_M + STACK_WALL_M]],
    ['route-3d', ['>', ['get', 'level'], 0], ['+', base, SLAB_M + 0.1], ['+', base, SLAB_M + 0.7]],
    ['room-hl-3d', hl, ['+', base, SLAB_M], ['+', base, SLAB_M + 0.2]]]) {
    map.setFilter(id, filter);
    map.setPaintProperty(id, 'fill-extrusion-base', lo);
    map.setPaintProperty(id, 'fill-extrusion-height', hi);
  }
  map.setPaintProperty('room-hl-3d', 'fill-extrusion-color', ['case', ['==', ['get', 'room_id'], state.selected ?? ''], '#222222', ROUTE]);
  if (state.tilt) { // the route lines stay for the outdoor run (level 0); indoors the 3D strips are drawn
    for (const id of ['route-casing', 'route-active']) map.setFilter(id, ['==', ['get', 'level'], 0]);
    map.setFilter('route-other', ['==', ['get', 'level'], 0]);
  }
}

function applyLevel() {
  if (!map.getLayer('rooms-fill')) return; // before map load
  const f = onLevel();
  for (const id of ['outline-fill', 'outline-line', 'rooms-fill', 'rooms-line', 'walls-flat']) map.setFilter(id, f);
  const none = ['in', ['get', 'has_indoor'], ['literal', noLevelCodes()]];
  for (const id of ['bldg-nolevel-fill', 'bldg-nolevel-line', 'bldg-nolevel-label']) map.setFilter(id, none);
  // route parts on the active floor and outdoors (level 0) are drawn active, other floors dashed
  const active = ['any', f, ['==', ['get', 'level'], 0]];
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
}

function usedLevels() { return new Set(state.result?.found ? state.result.levels : []); }

// floor selector (2026-12-14; replaces the floor rail): a native <select> of the campus's floors, top first, with up / down
// steps. Closed it shows the floor ("L4"); opened, each floor names how many modelled buildings in view have it (floors with
// none in view greyed) and whether the route uses it.
function floorsInView() {
  const v = map.getBounds(), n = new Map();
  for (const i of state.indoors ?? []) {
    const [w, s, e, no] = i.bounds.flat(); // [[w, s], [e, n]] (index.json) or [w, s, e, n] (levels.json)
    if (e < v.getWest() || w > v.getEast() || no < v.getSouth() || s > v.getNorth()) continue;
    for (const l of i.levels) n.set(l, (n.get(l) ?? 0) + 1);
  }
  return n;
}
let floorOpen = false; // long entries while the list is open / focused
function renderFloorSel() {
  const sel = $('floor'), lv = campusLevels(), used = usedLevels(), inView = floorsInView();
  sel.innerHTML = lv.map((l) => {
    const c = inView.get(l) ?? 0;
    const text = floorOpen ? `L${l} · ${c ? `${c} building${c > 1 ? 's' : ''}` : 'none in view'}${used.has(l) ? ' · on route' : ''}` : `L${l}`;
    return `<option value="${l}" class="${c ? '' : 'out'}${used.has(l) ? ' used' : ''}" data-count="${c}">${esc(text)}</option>`;
  }).join('');
  sel.value = String(state.level);
  $('floor-up').disabled = !lv.length || state.level >= lv[0];
  $('floor-down').disabled = !lv.length || state.level <= lv[lv.length - 1];
}
function stepFloor(d) { // d = +1 up, -1 down: the next campus floor
  const lv = campusLevels(), i = lv.indexOf(state.level), j = i < 0 ? 0 : i - d;
  if (j >= 0 && j < lv.length) setLevel(lv[j]);
}
const expandFloors = (on) => { if (floorOpen !== on) { floorOpen = on; renderFloorSel(); } };
for (const ev of ['pointerdown', 'focus']) $('floor').addEventListener(ev, () => expandFloors(true));
$('floor').addEventListener('blur', () => expandFloors(false));
$('floor').addEventListener('change', (e) => { floorOpen = false; setLevel(Number(e.target.value)); });
$('floor-up').onclick = () => stepFloor(1);
$('floor-down').onclick = () => stepFloor(-1);
map.on('moveend', () => renderFloorSel());

// ---------- room labels ----------
const labels = [];
function addLabels(rs) {
  for (const r of rs) {
    const el = document.createElement('div');
    el.className = 'label';
    el.textContent = r.number;
    labels.push({ room: r, marker: new maplibregl.Marker({ element: el }).setLngLat([r.lon, r.lat]), shown: false });
  }
}
addLabels(rooms);
function updateLabels() {
  map.getContainer().classList.toggle('hide-labels', map.getZoom() < LABEL_MIN_ZOOM);
  $('floorsel').hidden = map.getZoom() < INDOOR_SWITCH_ZOOM; // floor selector only in building view
  for (const l of labels) {
    const show = state.indoors.some((i) => i.code === l.room.bldg) && l.room.level === state.level;
    if (show !== l.shown) { show ? l.marker.addTo(map) : l.marker.remove(); l.shown = show; }
  }
}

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

function openBuilding(p, lngLat) {
  popup.remove();
  bpopup?.remove();
  state.selected = null;
  const el = document.createElement('div');
  el.className = 'card bcard';
  const pub = isPublic(p);
  const title = (pub ? p.osm_name : p.bldg_no || p.bldg_name) || 'Building';
  const src = pub ? `Footprint: ${p.geom_src === 'MS' ? 'Microsoft Building Footprints' : 'OpenStreetMap'}`
    : NAME_SOURCES[p.name_src] ? `Name: ${NAME_SOURCES[p.name_src]}` : p.name_src ? `Name: ${p.name_src}` : '';
  el.innerHTML = `<h3>${esc(title)}</h3>${p.bldg_name && p.bldg_name !== title ? `<p>${esc(p.bldg_name)}</p>` : ''}
    <p class="floors">${esc(floorsText(p))}</p>
    ${approxIndoor(p) ? '<p class="approx">Approximate indoor map</p>' : ''}
    ${src ? `<p class="src">${esc(src)}</p>` : p.bldg_no || p.bldg_name ? '' : '<p class="src">No code or name</p>'}
    ${p.has_indoor ? '<div class="btns"><button class="go enter" type="button">Enter building</button></div>' : ''}`;
  el.querySelector('.enter')?.addEventListener('click', () => { useBuilding(p.has_indoor); enterBuilding(); });
  bpopup = new maplibregl.Popup({ closeButton: true, maxWidth: '260px', offset: 4 }).setLngLat(lngLat).setDOMContent(el).addTo(map);
  applyLevel();
}

// centre in the part of the map not covered by the panel; an offset, not padding (flyTo padding persists
// on the map and breaks later fitBounds calls on phones)
const visibleOffset = () => { const p = padding(); return [(p.left - p.right) / 2, (p.top - p.bottom) / 2]; };

// P fully in the visible map, at most BUILDING_ZOOM (phones: a little less, so P is not cut off)
function enterBuilding() {
  bpopup?.remove();
  // a plan-derived building is entered at its lowest (entrance) floor; P keeps its floor (accepted behaviour)
  if (state.indoor && state.indoor !== INDOOR_P && state.level !== Math.min(...state.indoor.levels)) setLevel(Math.min(...state.indoor.levels));
  map.fitBounds(state.indoor?.bounds ?? levelsJson.bounds, { padding: padding(map.getPadding()), maxZoom: BUILDING_ZOOM, duration: 800 });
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
  if (b.props.has_indoor) { useBuilding(b.props.has_indoor); enterBuilding(); return; }
  map.flyTo({ center: b.center, zoom: Math.min(Math.max(map.getZoom(), 17), 17.4), offset: visibleOffset() });
  openBuilding(b.props, b.center);
}

function selectRoom(room) {
  useBuilding(room.bldg);
  setLevel(room.level);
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
    : `<li class="empty">No ${state.indoor ? 'rooms or buildings' : 'buildings'} match</li>`;
}
function pick(i) {
  const room = hits[i];
  if (!room) return;
  $('q').value = '';
  renderResults();
  $('q').blur();
  if (isMobile()) $('panel').classList.remove('open');
  if (room.kind === 'building') selectBuilding(room); else selectRoom(room);
}
$('q').addEventListener('input', renderResults);
$('q').addEventListener('focus', () => { if (isMobile()) $('panel').classList.add('open'); });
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
  syncUrl();
}

// hints: rooms only at the pilot campus; points where the campus has a walking network (Phase 2f / 2h)
function updateHints() {
  const roomsHere = !!state.indoor, pts = outdoorOn();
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
  $('steps').innerHTML = '';
  $('summary').textContent = '';
  $('profile').hidden = true;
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

function drawRoute(r) {
  const features = [];
  let seg = [r.coords[0]];
  for (const c of r.coords.slice(1)) {
    const prev = seg[seg.length - 1];
    if (c[2] !== prev[2]) { // floor change: split; an entrance connector (outside <-> L1) stays on the outdoor run
      if (prev[2] === 0) seg.push([c[0], c[1], 0]);
      features.push(seg);
      seg = c[2] === 0 ? [[prev[0], prev[1], 0]] : [];
    }
    seg.push(c);
  }
  features.push(seg);
  map.getSource('route').setData({ type: 'FeatureCollection', features: features.filter((s) => s.length > 1).map((s) => ({
    type: 'Feature', properties: { level: s[0][2] },
    geometry: { type: 'LineString', coordinates: s.map(([x, y]) => [x, y]) } })) });
  map.getSource('route3d').setData({ type: 'FeatureCollection', features: features.filter((s) => s.length > 1 && s[0][2] > 0)
    .flatMap((s) => routeStrips(s)) });
  const first = r.coords[0], last = r.coords[r.coords.length - 1];
  map.getSource('ends').setData({ type: 'FeatureCollection', features: [['from', first], ['to', last]].map(([role, c]) => ({
    type: 'Feature', properties: { role, level: c[2] }, geometry: { type: 'Point', coordinates: [c[0], c[1]] } })) });

  const steps = buildSteps(r);
  const prof = Number.isFinite(r.coords[0][3]) ? profileData(graph, r) : null;
  const walk = prof?.length ?? steps.reduce((sum, s) => sum + (s.metres || 0), 0);
  $('summary').textContent = `About ${formatTime(r.seconds)} · ${Math.round(walk)} m walking`
    + `${state.stepFree ? ' · step-free' : ''}`;
  $('steps').innerHTML = steps.map((s, i) => `<li data-i="${i}" data-level="${s.level}"
    class="${s.floorChange ? 'floor' : ''}">${esc(s.text)}</li>`).join('');
  $('route').hidden = false;
  renderRouteProfile(prof);
  const firstIn = r.coords.find((c) => c[2] > 0);
  setLevel(firstIn ? firstIn[2] : state.level);
  const b = new maplibregl.LngLatBounds();
  r.coords.forEach(([x, y]) => b.extend([x, y]));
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
  const start = r.coords[0][2];
  const steps = [{ text: `Start at ${placeLabel(state.from)}${start > 0 ? ` (L${start})` : ''}`, level: start }];
  const runs = [];
  for (const p of r.pieces) {
    const cs = cutLine(graph, edgeLine(graph, p.edge), p.a, p.b);
    const lvA = cs[0][2], lvB = cs[cs.length - 1][2];
    // a P door is an entrance edge between outside and a floor; an OSM building entrance edge stays outdoors
    const type = graph.connectors[p.kind] ? 'conn' : isDoor(p.kind) && lvA !== lvB ? 'door' : p.kind === 'ramp' ? 'ramp'
      : lvA === 0 ? 'out' : 'in';
    let m = 0;
    for (let k = 1; k < cs.length; k++) m += metres(cs[k - 1], cs[k]);
    const last = runs[runs.length - 1];
    if (last && last.type === type && (type === 'out' || type === 'ramp' || (type === 'in' && last.level === lvA))) {
      last.m += m;
      last.z1 = cs[cs.length - 1][3];
      last.steps ||= p.kind === 'steps';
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
    runs.push({ type, m, level: lvA, to: lvB, via: p.kind, steps: p.kind === 'steps' || p.kind === 'entrance_steps',
      bname: type === 'door' ? bnameOf(p.edge) : bname0, end: cs[cs.length - 1], approx: /_approx$/.test(p.kind),
      z0: cs[0][3], z1: cs[cs.length - 1][3] });
  }
  runs.forEach((run, i) => {
    const next = runs[i + 1];
    if (run.type === 'conn') {
      const name = connName(run.via);
      const approx = run.approx ? ' (approximate)' : ''; // inferred stair / lift connector (--autofix)
      steps.push({ text: `Take the ${name} from L${run.level} to L${run.to}${approx}`, level: run.to, floorChange: true });
    } else if (run.type === 'ramp') { // Phase 3a: a ramp inside the building (K_access.gpkg)
      steps.push({ text: `Take the ramp ${run.z1 < run.z0 ? 'down' : 'up'} (about ${roundTo5(run.m)} m)`, level: run.level, metres: run.m });
    } else if (run.type === 'door') {
      const st = run.steps ? ', with steps' : '';
      steps.push(run.to > 0 ? { text: `Enter ${run.bname} (L${run.to}${st})`, level: run.to, floorChange: true }
        : { text: `Leave ${run.bname}${st ? ' (with steps)' : ''}`, level: 0, floorChange: true });
    } else if (run.m > 0 || !next) {
      const target = !next ? placeLabel(state.to) : next.type === 'conn' ? `the ${connName(next.via)}`
        : next.type === 'door' ? (run.type === 'out' ? `the ${next.bname} entrance` : 'the exit') : next.type === 'ramp' ? 'the ramp' : '';
      steps.push({ text: `Walk about ${roundTo5(run.m)} m${run.type === 'out' ? ' outside' : ''}${run.steps ? ' (with steps)' : ''}`
        + `${target ? ` to ${target}` : ''}`, level: run.level, metres: run.m });
    }
  });
  if (!runs.length || runs[runs.length - 1].type === 'conn' || runs[runs.length - 1].type === 'door') {
    steps.push({ text: `Arrive at ${placeLabel(state.to)}`, level: r.coords[r.coords.length - 1][2], metres: 0 });
  }
  return steps;
}

// elevation profile below the steps (Phase 2f): hover / tap moves a marker on the route
function renderRouteProfile(prof) {
  $('profile').hidden = !prof;
  if (!prof) return;
  $('profile-totals').textContent = `↑ ${prof.climb.toFixed(1)} m · ↓ ${prof.descent.toFixed(1)} m`;
  renderProfile($('profile-svg'), prof, { width: 320, height: 120, onHover: (p) => map.getSource('profile-pt').setData(p
    ? { type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } } : empty) });
  const kinds = [...new Set(prof.pts.map((p) => p.seg))].filter((k) => k !== 'start');
  $('profile-legend').innerHTML = kinds.map((k) => `<span><i style="background:${PROFILE_KINDS[k]}"></i>${k}</span>`).join('');
}
const roundTo5 = (m) => Math.max(5, Math.round(m / 5) * 5);
const formatTime = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} s` : `${Math.round(s / 60)} min`);

function renderStrip() {
  const r = state.result;
  if (!r?.found) { $('strip').innerHTML = ''; return; }
  $('strip').innerHTML = r.levels.map((l) => (l === 0 ? '<span class="outside">outside</span>' : `<button type="button" data-level="${l}"
    class="${l === state.level ? 'active' : ''}">L${l}</button>`)).join('<span class="arrow">→</span>');
  for (const li of $('steps').children) li.classList.toggle('current', Number(li.dataset.level) === state.level);
}
$('strip').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (b) setLevel(Number(b.dataset.level));
});
$('steps').addEventListener('click', (e) => {
  const li = e.target.closest('li');
  if (li && Number(li.dataset.level) > 0) setLevel(Number(li.dataset.level));
});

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
  if (isMobile()) $('panel').classList.remove('open');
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
function openPointMenu(lngLat) {
  if (!outdoorOn() || Date.now() - menuAt < 800) return; // long-press may also fire contextmenu
  menuAt = Date.now();
  popup.remove();
  bpopup?.remove();
  const el = document.createElement('div');
  el.className = 'card pmenu';
  el.innerHTML = `<div class="btns"><button class="start" type="button">Route from here</button>
    <button class="go" type="button">Route to here</button></div>`;
  el.querySelector('.start').onclick = () => { pmenu.remove(); setPoint('from', lngLat); };
  el.querySelector('.go').onclick = () => { pmenu.remove(); setPoint('to', lngLat); };
  pmenu.setLngLat(lngLat).setDOMContent(el).addTo(map);
}
// touch long-press (550 ms, finger still): the same menu
function onLongPress(cb) {
  const c = map.getCanvasContainer();
  let timer = null, x0 = 0, y0 = 0;
  c.addEventListener('touchstart', (e) => {
    clearTimeout(timer);
    if (e.touches.length !== 1) return;
    x0 = e.touches[0].clientX; y0 = e.touches[0].clientY;
    timer = setTimeout(() => { const r = c.getBoundingClientRect(); cb(map.unproject([x0 - r.left, y0 - r.top])); }, 550);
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
    useBuilding(ind.code);
    roomsGeo = roomsGeo?.url === ind.roomsUrl ? roomsGeo : { url: ind.roomsUrl, fc: await fetch(ind.roomsUrl).then((r) => r.json()) };
    const f = roomsGeo.fc.features.find((x) => x.properties.level === state.level && insidePolygon(x.geometry, lng, lat));
    if (f && byId.has(f.properties.room_id)) return { id: f.properties.room_id };
    let best = -1, bd = Infinity;
    for (let i = 0; i < (graph.outdoor?.node0 ?? graph.n); i++) {
      const d = graph.level[i] === state.level ? metres([lng, lat], [graph.lon[i], graph.lat[i]]) : Infinity;
      if (d < bd) { bd = d; best = i; }
    }
    return { node: best, label: `${ind.name}, L${state.level}`, at: [lng, lat] };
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
  const lvl = Number(p.get('level')); // ?level=: that floor (a room link below shows the room's floor)
  if (p.has('level') && campusLevels().includes(lvl)) setLevel(lvl);
  const only = from && !to ? from : !from && to ? to : null;
  if (only?.id) {
    const room = byId.get(only.id);
    useBuilding(room.bldg);
    setLevel(room.level);
    map.flyTo({ center: [room.lon, room.lat], zoom: 19.3, padding: padding(), duration: 0 });
  } else if (only?.at) map.flyTo({ center: only.at, zoom: 18, padding: padding(), duration: 0 });
}

function syncUrl() {
  const u = new URL(location.href);
  for (const k of ['from', 'to']) {
    const id = state[k]?.id, at = state[k]?.at;
    if (id) u.searchParams.set(k, duplicateNumbers.has(byId.get(id).number) ? id : byId.get(id).number);
    else if (at) u.searchParams.set(k, `${at[1].toFixed(6)},${at[0].toFixed(6)}`);
    else u.searchParams.delete(k);
  }
  if (state.stepFree) u.searchParams.set('stepfree', '1'); else u.searchParams.delete('stepfree');
  history.replaceState(null, '', u.href.replace(/%2C/gi, ',')); // readable lat,lng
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
  if (state.indoor && insideOutline(lon, lat)) {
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
$('tilt').onclick = () => {
  state.tilt = !state.tilt;
  $('tilt').setAttribute('aria-pressed', state.tilt);
  $('tilt').textContent = state.tilt ? '2D' : '3D';
  const vis = (on) => (on ? 'visible' : 'none');
  for (const id of ['rooms-3d', 'walls-3d', 'walls-3d-other', 'route-3d', 'room-hl-3d']) map.setLayoutProperty(id, 'visibility', vis(state.tilt));
  for (const id of ['outline-fill', 'outline-line', 'rooms-fill', 'rooms-line', 'walls-flat', 'room-hl']) map.setLayoutProperty(id, 'visibility', vis(!state.tilt));
  // 2D: non-modelled buildings flat, no tilt (maxPitch 0, no touch pitch); 3D: every building extruded, tilt up to MAX_PITCH_3D
  map.setLayoutProperty('campus-bldg-3d', 'visibility', vis(state.tilt));
  for (const id of ['campus-bldg-flat', 'campus-bldg-flat-line']) map.setLayoutProperty(id, 'visibility', vis(!state.tilt));
  map.setMaxPitch(state.tilt ? MAX_PITCH_3D : 0);
  if (state.tilt) map.touchPitch.enable(); else map.touchPitch.disable();
  applyLevel();
  applyTerrain();
  map.easeTo({ pitch: state.tilt ? TILT_PITCH : 0, bearing: state.tilt ? -20 : 0, duration: 600 });
};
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
const toggleSheet = () => $('panel').classList.toggle('open');
$('handle').onclick = toggleSheet;
$('handle').onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleSheet(); } };
$('legend').innerHTML = LEGEND.map(([name, cat]) => `<li><i style="background:${CATEGORY_COLOURS[cat]}"></i>${name}</li>`).join('');

// ---------- feedback (2026-12-14): prefilled GitHub issue forms (campus, app link with view / floor / route, version) ----------
export function feedbackUrl(template) {
  const app = new URL(location.href);
  const c = map.getCenter();
  app.searchParams.set('at', `${c.lat.toFixed(6)},${c.lng.toFixed(6)}`);
  app.searchParams.set('z', map.getZoom().toFixed(2));
  app.searchParams.set('level', String(state.level));
  const where = [state.indoor?.name, state.selected, state.from?.id && `from ${state.from.id}`, state.to?.id && `to ${state.to.id}`]
    .filter(Boolean).join(', ');
  const u = new URL(FEEDBACK_REPO);
  u.searchParams.set('template', `${template}.yml`);
  u.searchParams.set('campus', CAMPUSES.get(state.campus)?.name ?? state.campus ?? '');
  if (where) u.searchParams.set('location', where);
  u.searchParams.set('app_state', app.href.replace(/%2C/gi, ','));
  u.searchParams.set('version', APP_VERSION);
  return u.href;
}
for (const [id, tpl] of [['fb-bug', 'bug'], ['fb-idea', 'suggestion']]) {
  const a = $(id);
  const set = () => { a.href = feedbackUrl(tpl); };
  for (const ev of ['pointerdown', 'focus', 'click']) a.addEventListener(ev, set);
}
