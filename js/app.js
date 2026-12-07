// P Building navigator: map, floors, search, room card, route panel, location; campus switcher,
// basemap, hillshade, contours and 3D terrain (Phase 2b); campus buildings as extrusions with code
// labels and the indoor-available marker; campus view (zoom < 17.5) and building view (>= 17.5: indoor
// layers and floor rail, other buildings faded), building popups, Enter building, building search; building data
// full (local) -> public (OSM / MS, published) -> none (Phase 2c). All app campuses with a selector, per-campus
// map limits (js/limits.js), search and routing within the selected campus only (Phase 2d).
import * as maplibregl from '../vendor/maplibre-gl/maplibre-gl.mjs';
import { basemapStyle, contourLayers } from './basemap.js';
import { bboxCentre, createLimits, startCampus } from './limits.js';
import { loadGraph, route } from './router.js';
import { search, findRoom } from './search.js';

const ROUTE = '#d4007a';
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
const WALL_HEIGHT_M = 3;
const INDOOR_SWITCH_ZOOM = 17.5; // below: P as a footprint extrusion with its marker; from here: indoor layers
const STOREY_M = 3.8, DEFAULT_FLOORS = 2; // extrusion fallback for files without extrude_m
const MIN_EXTRUDE_M = 3;      // display only: no building drawn lower than this (data unchanged)
const BLDG_HEIGHT = ['max', MIN_EXTRUDE_M, ['coalesce', ['get', 'extrude_m'], ['get', 'height_m'],
  ['*', ['coalesce', ['get', 'floors'], DEFAULT_FLOORS], STOREY_M]]];
// with 3D terrain (Phase 2e): absolute roof level roof_ahd minus the DEM at MapLibre's centroid (ground_ctr_m)
const BLDG_HEIGHT_TERRAIN = ['case', ['all', ['==', ['typeof', ['get', 'roof_ahd']], 'number'],
  ['==', ['typeof', ['get', 'ground_ctr_m']], 'number']],
['max', MIN_EXTRUDE_M, ['-', ['get', 'roof_ahd'], ['get', 'ground_ctr_m']]], BLDG_HEIGHT];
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
const TILT_PITCH = 50; // also the max pitch (Phase 2d)
const graph = loadGraph(graphJson);
const byId = new Map(rooms.map((r) => [r.id, r]));
const duplicateNumbers = new Set(rooms.map((r) => r.number).filter((n, i, a) => a.indexOf(n) !== i));
const LEVELS = levelsJson.levels.map((l) => l.level).sort((a, b) => b - a); // top floor first

// from / to: {id, label} for a room or {node, label} for an entrance
const state = { level: 1, from: null, to: null, selected: null, stepFree: false, result: null, tilt: false,
  contours: false, buildings: [], campus: CAMPUSES.has(campusesJson?.default) ? campusesJson.default : CAMPUSES.keys().next().value ?? null };

const metres = ([x0, y0], [x1, y1]) => Math.hypot((x1 - x0) * graph.kx, (y1 - y0) * graph.ky);
const isMobile = () => matchMedia('(max-width: 700px)').matches;
const padding = () => (isMobile()
  ? { top: 60, right: 70, left: 20, bottom: $('panel').offsetHeight + 20 }
  : { top: 60, right: 80, bottom: 60, left: $('panel').offsetWidth + 40 });
const roomLabel = (r) => `${r.number}${r.name ? ` ${r.name.toLowerCase()}` : ''}`;

// ---------- map ----------
const pmProtocol = new pmtiles.Protocol(); // vendor/pmtiles/pmtiles.js (global)
maplibregl.addProtocol('pmtiles', pmProtocol.tile);
const map = new maplibregl.Map({
  container: 'map',
  style: basemapStyle(dataUrl),
  bounds: levelsJson.bounds,
  fitBoundsOptions: { padding: padding() },
  maxPitch: TILT_PITCH,
  attributionControl: { compact: true, customAttribution: '<a href="#about" class="about-link">Data &amp; attribution</a>' },
});
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'bottom-right');
window.campusnav = { map, state }; // handle for debugging and checks

const empty = { type: 'FeatureCollection', features: [] };
const onLevel = () => ['==', ['get', 'level'], state.level];

map.on('load', () => {
  // app layers go under the basemap labels; building labels, route ends and the blue dot above them
  const under = map.getStyle().layers.find((l) => l.type === 'symbol')?.id;
  const add = (layer, top = false) => map.addLayer(layer, top ? undefined : under);
  map.addSource('outline', { type: 'geojson', data: {
    type: 'FeatureCollection',
    features: levelsJson.levels.map((l) => ({ type: 'Feature', properties: { level: l.level }, geometry: l.outline })),
  } });
  map.addSource('rooms', { type: 'geojson', data: dataUrl('rooms.geojson') });
  // no tile simplification: simplified many-holed wall polygons triangulate wrongly below zoom ~18.5
  map.addSource('walls', { type: 'geojson', data: dataUrl('walls.geojson'), tolerance: 0 });
  for (const id of ['route', 'ends', 'me', 'contours']) map.addSource(id, { type: 'geojson', data: empty });
  map.addSource('campus-bldg', { type: 'geojson', data: empty,
    attribution: 'Buildings © OpenStreetMap contributors, Microsoft Building Footprints (ODbL)' });
  for (const l of contourLayers()) add({ ...l, layout: { ...l.layout, visibility: 'none' } });
  // campus buildings (file may be missing): light-grey extrusions (flat at pitch 0); the building with
  // indoor data (has_indoor) is drawn as its footprint only below INDOOR_SWITCH_ZOOM
  const indoor = ['to-boolean', ['get', 'has_indoor']];
  const height = BLDG_HEIGHT;
  // building view: other buildings fade to 35 %, P's extrusion fades out (zoom-driven; opacity cannot be data-driven)
  const fade = (from, to, z0, z1) => ['interpolate', ['linear'], ['zoom'], z0, from, z1, to];
  add({ id: 'campus-bldg-3d', type: 'fill-extrusion', source: 'campus-bldg', filter: ['!', indoor],
    // university buildings darker (full data); public data has no au_building: all darker
    paint: { 'fill-extrusion-color': ['case', ['any', ['to-boolean', ['get', 'au_building']], ['has', 'src_id']], '#d6d3cc', '#e4e2dd'],
      'fill-extrusion-height': height, 'fill-extrusion-opacity': fade(0.85, 0.35, 17, 18) } });
  add({ id: 'campus-bldg-indoor', type: 'fill-extrusion', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    paint: { 'fill-extrusion-color': '#e7b3cf', 'fill-extrusion-height': height,
      'fill-extrusion-opacity': fade(0.9, 0.3, 17, INDOOR_SWITCH_ZOOM) } });

  const colour = ['match', ['get', 'category'], ...Object.entries(CATEGORY_COLOURS).flat(), '#efece6'];
  add({ id: 'outline-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'outline',
    paint: { 'fill-color': '#ffffff', 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'outline-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'outline', paint: { 'line-color': '#9a968e', 'line-width': 1 } });
  add({ id: 'rooms-fill', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'rooms',
    paint: { 'fill-color': colour, 'fill-opacity': fade(0.5, 1, INDOOR_SWITCH_ZOOM, 18) } });
  add({ id: 'rooms-line', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'rooms', paint: { 'line-color': '#b9b4aa', 'line-width': 0.6 } });
  add({ id: 'walls-flat', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill', source: 'walls', paint: { 'fill-color': '#5b5f66' } });
  add({ id: 'walls-3d', minzoom: INDOOR_SWITCH_ZOOM, type: 'fill-extrusion', source: 'walls', layout: { visibility: 'none' },
    paint: { 'fill-extrusion-color': '#8d929b', 'fill-extrusion-height': WALL_HEIGHT_M, 'fill-extrusion-opacity': 0.9 } });
  add({ id: 'room-hl', minzoom: INDOOR_SWITCH_ZOOM, type: 'line', source: 'rooms', paint: { 'line-width': 3, 'line-color': '#222' } });
  add({ id: 'route-other', type: 'line', source: 'route', layout: { 'line-cap': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 3, 'line-opacity': 0.35, 'line-dasharray': [1.5, 1.5] } });
  add({ id: 'route-casing', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ffffff', 'line-width': 9 } });
  add({ id: 'route-active', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 5 } });
  const labelPaint = { 'text-color': '#4a4740', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 };
  // label: campus code (full data) or OSM name (public data)
  const code = ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ''];
  add({ id: 'campus-bldg-label', type: 'symbol', source: 'campus-bldg', minzoom: 15, filter: ['all', ['!', indoor],
    ['!=', code, '']],
  layout: { 'text-field': code, 'text-font': ['Noto Sans Medium'], 'text-size': 12 }, paint: labelPaint }, true);
  add({ id: 'campus-bldg-indoor-label', type: 'symbol', source: 'campus-bldg', filter: indoor, maxzoom: INDOOR_SWITCH_ZOOM,
    layout: { 'text-field': ['format', ['coalesce', ['get', 'bldg_no'], ['get', 'osm_name'], ['get', 'has_indoor']], { 'font-scale': 1.2 },
      '\nindoor map', { 'font-scale': 0.8 }], 'text-font': ['Noto Sans Medium'], 'text-size': 12, 'text-allow-overlap': true },
    paint: { ...labelPaint, 'text-color': ROUTE } }, true);
  map.addLayer({ id: 'ends', type: 'circle', source: 'ends', paint: {
    'circle-radius': 7, 'circle-stroke-width': 3, 'circle-stroke-color': ROUTE,
    'circle-color': ['match', ['get', 'role'], 'to', ROUTE, '#ffffff'],
  } });
  map.addLayer({ id: 'me', type: 'circle', source: 'me', paint: {
    'circle-radius': 8, 'circle-color': '#1a73e8', 'circle-stroke-width': 3, 'circle-stroke-color': '#ffffff' } });

  map.on('click', 'rooms-fill', (e) => {
    const room = byId.get(e.features[0].properties.room_id);
    if (room) openCard(room, e.lngLat);
  });
  map.on('mouseenter', 'rooms-fill', () => { map.getCanvas().style.cursor = 'pointer'; });
  map.on('mouseleave', 'rooms-fill', () => { map.getCanvas().style.cursor = ''; });
  for (const id of ['campus-bldg-3d', 'campus-bldg-indoor']) {
    map.on('click', id, (e) => {
      if (map.queryRenderedFeatures(e.point, { layers: ['rooms-fill'] }).length) return; // rooms first
      openBuilding(e.features[0].properties, e.lngLat);
    });
    map.on('mouseenter', id, () => { map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', id, () => { map.getCanvas().style.cursor = ''; });
  }
  map.on('zoom', updateLabels);
  // compact attribution: MapLibre opens it on load; folded on every screen size (the (i) button, a <summary>
  // reachable by keyboard, opens it with the Data & attribution link)
  map.once('idle', () => document.querySelector('.maplibregl-ctrl-attrib')?.classList.remove('maplibregl-compact-show'));

  applyLevel();
  initFromUrl();
  initCampus();
});

// ---------- campus selector and limits (Phase 2b, 2d) ----------
// No navigation between campuses (AGENTS.md): a switch is a view change and clears From / To.
let limits = null;
const STORE_KEY = 'campusnav.campus';
const remembered = () => { try { return localStorage.getItem(STORE_KEY); } catch { return null; } };
const remember = (id) => { try { localStorage.setItem(STORE_KEY, id); } catch { /* storage blocked: not remembered */ } };

function initCampus() {
  if (!CAMPUSES.size) { $('campus').hidden = true; return; }
  $('campus').hidden = CAMPUSES.size < 2; // one enabled campus: no selector
  $('campus').innerHTML = [...CAMPUSES.values()].map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join('');
  limits = createLimits(map, { LngLat: maplibregl.LngLat });
  // room link -> pilot campus; ?campus= -> remembered -> default
  const id = startCampus({ params: new URLSearchParams(location.search), stored: remembered(), ids: [...CAMPUSES.keys()],
    pilot: PILOT, fallback: campusesJson.default });
  // the pilot campus opens on P (the start view, room links); another campus whole, at its min zoom
  setCampus(id, { move: id === PILOT ? 'none' : 'jump' });
  $('campus').onchange = (e) => setCampus(e.target.value, { move: 'fly' });
}

function clearTrip() {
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
    if (move === 'jump') map.easeTo({ center: bboxCentre(c.aoi_bbox), zoom: limits.minZoom(), offset: visibleOffset(), duration: 0 });
  }
  // building data: full (local, campus codes and names) -> public (OSM / MS footprints, OSM names) -> none
  const [contours, full] = await Promise.all([optionalJson(c.contours), optionalJson(c.buildings)]);
  const buildings = full ?? (c.buildings_public ? await optionalJson(c.buildings_public) : null);
  if (state.campus !== id) return; // switched again meanwhile
  map.getSource('contours').setData(contours ?? empty);
  map.getSource('campus-bldg').setData(buildings ?? empty);
  state.campusData = { contours: !!contours, buildings: full ? 'full' : buildings ? 'public' : 'none' };
  const named = (p) => (full ? { code: p.bldg_no ?? '', name: p.bldg_name ?? '' } : { code: '', name: p.osm_name ?? '' });
  state.buildings = (buildings?.features ?? []).map((f) => ({ kind: 'building', ...named(f.properties),
    props: f.properties, center: centre(f.geometry) })).filter((b) => b.code || b.name);
  applyTerrain();
  const u = new URL(location.href);
  if (id === campusesJson.default) u.searchParams.delete('campus'); else u.searchParams.set('campus', id);
  history.replaceState(null, '', u);
}

// ---------- floors ----------
function setLevel(level) {
  state.level = level;
  applyLevel();
}

function applyLevel() {
  if (!map.getLayer('rooms-fill')) return; // before map load
  const f = onLevel();
  for (const id of ['outline-fill', 'outline-line', 'rooms-fill', 'rooms-line', 'walls-flat', 'walls-3d',
    'route-casing', 'route-active']) map.setFilter(id, f);
  map.setFilter('route-other', ['!=', ['get', 'level'], state.level]);
  for (const [prop, on, off] of [['circle-opacity', 1, 0.35], ['circle-stroke-opacity', 1, 0.35]]) {
    map.setPaintProperty('ends', prop, ['case', f, on, off]);
  }
  const ids = [state.from?.id, state.to?.id, state.selected].filter(Boolean);
  map.setFilter('room-hl', ['all', f, ['in', ['get', 'room_id'], ['literal', ids]]]);
  map.setPaintProperty('room-hl', 'line-color', ['case', ['==', ['get', 'room_id'], state.selected ?? ''], '#222222', ROUTE]);
  renderRail();
  renderStrip();
  updateLabels();
}

function usedLevels() { return new Set(state.result?.found ? state.result.levels : []); }

function renderRail() {
  const used = usedLevels();
  $('rail').innerHTML = LEVELS.map((l) => `<button type="button" data-level="${l}" aria-pressed="${l === state.level}"
    class="${l === state.level ? 'active' : ''} ${used.has(l) ? 'used' : ''}"
    title="Level ${l}${used.has(l) ? ' (on route)' : ''}">L${l}</button>`).join('');
}
$('rail').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (b) setLevel(Number(b.dataset.level));
});

// ---------- room labels ----------
const labels = rooms.map((r) => {
  const el = document.createElement('div');
  el.className = 'label';
  el.textContent = r.number;
  return { room: r, marker: new maplibregl.Marker({ element: el }).setLngLat([r.lon, r.lat]), shown: false };
});
function updateLabels() {
  map.getContainer().classList.toggle('hide-labels', map.getZoom() < LABEL_MIN_ZOOM);
  $('rail').hidden = map.getZoom() < INDOOR_SWITCH_ZOOM; // floor rail only in building view
  for (const l of labels) {
    const show = l.room.level === state.level;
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
  if (p.has_indoor) return `${LEVELS.length} floors (indoor map)`;
  if (isPublic(p)) return p.floors > 0 ? `${p.floors} floor${p.floors > 1 ? 's' : ''} · estimated`
    : `Floors unknown · drawn as ${DEFAULT_FLOORS} floors, estimated`;
  if (p.floors > 0) return `${p.floors} floor${p.floors > 1 ? 's' : ''} · provisional${
    p.floors_src === 'est_ms_height' || p.floors_src === 'est_osm_height' ? ', estimated from height' : ''}`;
  return `Floors unknown · drawn as ${DEFAULT_FLOORS} floors, estimated`;
}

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
    ${src ? `<p class="src">${esc(src)}</p>` : p.bldg_no || p.bldg_name ? '' : '<p class="src">No code or name</p>'}
    ${p.has_indoor ? '<div class="btns"><button class="go enter" type="button">Enter building</button></div>' : ''}`;
  el.querySelector('.enter')?.addEventListener('click', enterBuilding);
  bpopup = new maplibregl.Popup({ closeButton: true, maxWidth: '260px', offset: 4 }).setLngLat(lngLat).setDOMContent(el).addTo(map);
  applyLevel();
}

// centre in the part of the map not covered by the panel; an offset, not padding (flyTo padding persists
// on the map and breaks later fitBounds calls on phones)
const visibleOffset = () => { const p = padding(); return [(p.left - p.right) / 2, (p.top - p.bottom) / 2]; };

// P fully in the visible map, at most BUILDING_ZOOM (phones: a little less, so P is not cut off)
function enterBuilding() {
  bpopup?.remove();
  map.fitBounds(levelsJson.bounds, { padding: padding(), maxZoom: BUILDING_ZOOM, duration: 800 });
}

function centre(g) { // bbox centre of a (Multi)Polygon's outer rings
  const pts = (g.type === 'Polygon' ? [g.coordinates] : g.coordinates).flatMap((p) => p[0]);
  const xs = pts.map((c) => c[0]), ys = pts.map((c) => c[1]);
  return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
}

function selectBuilding(b) {
  if (b.props.has_indoor) { enterBuilding(); return; }
  map.flyTo({ center: b.center, zoom: Math.min(Math.max(map.getZoom(), 17), 17.4), offset: visibleOffset() });
  openBuilding(b.props, b.center);
}

function selectRoom(room) {
  setLevel(room.level);
  map.flyTo({ center: [room.lon, room.lat], zoom: Math.max(map.getZoom(), 19.3), padding: padding() });
  openCard(room, [room.lon, room.lat]);
}

// ---------- search ----------
let hits = [];
function renderResults() {
  const q = $('q').value;
  hits = search(!CAMPUSES.size || state.campus === PILOT ? rooms : [], state.buildings, q); // selected campus only
  const list = $('results');
  list.hidden = !q.trim();
  list.innerHTML = hits.length
    ? hits.map((r, i) => (r.kind === 'building'
      ? `<li role="option" data-i="${i}" aria-selected="${i === 0}" class="bldg"><b>${esc(r.code)}</b>
        <span>${esc(r.name)}</span><span class="lvl">Building</span></li>`
      : `<li role="option" data-i="${i}" aria-selected="${i === 0}"><b>${esc(r.number)}</b>
        <span>${esc(r.name)}</span><span class="lvl">L${r.level}</span></li>`)).join('')
    : `<li class="empty">No ${state.campus === PILOT || !CAMPUSES.size ? 'rooms or buildings' : 'buildings'} match</li>`;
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
  $('from-label').textContent = state.from ? placeLabel(state.from) : 'Search, tap a room, or use my location';
  $('to-label').textContent = state.to ? placeLabel(state.to) : 'Search or tap a room';
  $('from-label').classList.toggle('muted', !state.from);
  $('to-label').classList.toggle('muted', !state.to);
  $('from-clear').hidden = !state.from;
  $('to-clear').hidden = !state.to;
  $('stepfree').checked = state.stepFree;
  computeRoute();
  syncUrl();
}

function computeRoute() {
  state.result = null;
  $('route').hidden = true;
  map.getSource('route')?.setData(empty);
  map.getSource('ends')?.setData(empty);
  if (state.from && state.to) {
    const r = route(graph, state.from.node ?? state.from.id, state.to.id, { stepFree: state.stepFree });
    state.result = r;
    if (r.found) drawRoute(r); else showMessage(r.message, 'warn');
  }
  applyLevel();
}

function drawRoute(r) {
  const features = [];
  let seg = [r.coords[0]];
  for (const c of r.coords.slice(1)) {
    if (c[2] !== seg[seg.length - 1][2]) { features.push(seg); seg = []; }
    seg.push(c);
  }
  features.push(seg);
  map.getSource('route').setData({ type: 'FeatureCollection', features: features.filter((s) => s.length > 1).map((s) => ({
    type: 'Feature', properties: { level: s[0][2] },
    geometry: { type: 'LineString', coordinates: s.map(([x, y]) => [x, y]) } })) });
  const first = r.coords[0], last = r.coords[r.coords.length - 1];
  map.getSource('ends').setData({ type: 'FeatureCollection', features: [['from', first], ['to', last]].map(([role, c]) => ({
    type: 'Feature', properties: { role, level: c[2] }, geometry: { type: 'Point', coordinates: [c[0], c[1]] } })) });

  const steps = buildSteps(r);
  const walk = steps.reduce((sum, s) => sum + (s.metres || 0), 0);
  $('summary').textContent = `About ${formatTime(r.seconds)} · ${Math.round(walk)} m walking`
    + `${state.stepFree ? ' · step-free' : ''}`;
  $('steps').innerHTML = steps.map((s, i) => `<li data-i="${i}" data-level="${s.level}"
    class="${s.floorChange ? 'floor' : ''}">${esc(s.text)}</li>`).join('');
  $('route').hidden = false;
  setLevel(first[2]);
  const b = new maplibregl.LngLatBounds();
  r.coords.forEach(([x, y]) => b.extend([x, y]));
  map.fitBounds(b, { padding: padding(), maxZoom: 20, duration: 600 });
}

function buildSteps(r) {
  const steps = [{ text: `Start at ${placeLabel(state.from)} (L${r.coords[0][2]})`, level: r.coords[0][2] }];
  let dist = 0, v = 0;
  for (let i = 1; i < r.coords.length; i++) {
    const a = r.coords[i - 1], b = r.coords[i];
    if (a[2] === b[2]) { dist += metres(a, b); continue; }
    const name = CONNECTOR_NAMES[r.vertical[v++].via] ?? 'stairs';
    if (dist > 0) steps.push({ text: `Walk about ${roundTo5(dist)} m to the ${name}`, level: a[2], metres: dist });
    steps.push({ text: `Take the ${name} ${b[2] > a[2] ? 'up' : 'down'} to L${b[2]}`, level: b[2], floorChange: true });
    dist = 0;
  }
  const end = r.coords[r.coords.length - 1][2];
  steps.push({ text: `Walk about ${roundTo5(dist)} m to ${placeLabel(state.to)}`, level: end, metres: dist });
  return steps;
}
const roundTo5 = (m) => Math.max(5, Math.round(m / 5) * 5);
const formatTime = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} s` : `${Math.round(s / 60)} min`);

function renderStrip() {
  const r = state.result;
  if (!r?.found) { $('strip').innerHTML = ''; return; }
  $('strip').innerHTML = r.levels.map((l) => `<button type="button" data-level="${l}"
    class="${l === state.level ? 'active' : ''}">L${l}</button>`).join('<span class="arrow">→</span>');
  for (const li of $('steps').children) li.classList.toggle('current', Number(li.dataset.level) === state.level);
}
$('strip').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (b) setLevel(Number(b.dataset.level));
});
$('steps').addEventListener('click', (e) => {
  const li = e.target.closest('li');
  if (li) setLevel(Number(li.dataset.level));
});

$('from-clear').onclick = () => setEnd('from', null);
$('to-clear').onclick = () => setEnd('to', null);
$('swap').onclick = () => {
  if (state.to && !state.to.id) return;
  if (state.from && !state.from.id) { showMessage('An entrance from your location can only be a start point.', 'warn'); return; }
  [state.from, state.to] = [state.to, state.from];
  showMessage('');
  update();
};
$('stepfree').onchange = (e) => { state.stepFree = e.target.checked; showMessage(''); update(); };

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

// ---------- URL deep links: ?from=P1-70&to=P2-28&stepfree=1 ----------
function initFromUrl() {
  const p = new URLSearchParams(location.search);
  const from = findRoom(rooms, p.get('from')), to = findRoom(rooms, p.get('to'));
  state.stepFree = ['1', 'true', 'yes'].includes((p.get('stepfree') || '').toLowerCase());
  state.from = from ? { id: from.id } : null;
  state.to = to ? { id: to.id } : null;
  const unknown = ['from', 'to'].filter((k) => p.get(k) && !findRoom(rooms, p.get(k)));
  update();
  if (unknown.length) showMessage(`Room not found: ${unknown.map((k) => p.get(k)).join(', ')}`, 'warn');
  const only = from && !to ? from : !from && to ? to : null;
  if (only) {
    setLevel(only.level);
    map.flyTo({ center: [only.lon, only.lat], zoom: 19.3, padding: padding(), duration: 0 });
  }
}

function syncUrl() {
  const u = new URL(location.href);
  for (const k of ['from', 'to']) {
    const id = state[k]?.id;
    if (id) u.searchParams.set(k, duplicateNumbers.has(byId.get(id).number) ? id : byId.get(id).number);
    else u.searchParams.delete(k);
  }
  if (state.stepFree) u.searchParams.set('stepfree', '1'); else u.searchParams.delete('stepfree');
  history.replaceState(null, '', u);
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
    if (state.campus !== PILOT) {
      showMessage(`You are at ${here.name}. Routes are only available inside P Building (Mawson Lakes).`);
      return;
    }
  }
  if (insideOutline(lon, lat)) {
    showMessage('You seem to be inside the building, where GPS is unreliable. Choose a start point by search or by tapping a room.', 'warn');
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

function insideOutline(lon, lat) {
  return insidePolygon(levelsJson.levels.find((l) => l.level === 1).outline, lon, lat);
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
  map.setLayoutProperty('walls-3d', 'visibility', state.tilt ? 'visible' : 'none');
  map.setLayoutProperty('walls-flat', 'visibility', state.tilt ? 'none' : 'visible');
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
$('contours').onclick = () => {
  state.contours = !state.contours;
  $('contours').setAttribute('aria-pressed', state.contours);
  for (const id of ['contours', 'contour-labels']) map.setLayoutProperty(id, 'visibility', state.contours ? 'visible' : 'none');
};
// "Data & attribution" (link in the (i) attribution; the attribution HTML is re-rendered, so delegate)
document.addEventListener('click', (e) => {
  if (e.target.closest('a.about-link')) { e.preventDefault(); $('about').showModal(); }
});
$('about-close').onclick = () => $('about').close();
const toggleSheet = () => $('panel').classList.toggle('open');
$('handle').onclick = toggleSheet;
$('handle').onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleSheet(); } };
$('legend').innerHTML = LEGEND.map(([name, cat]) => `<li><i style="background:${CATEGORY_COLOURS[cat]}"></i>${name}</li>`).join('');
