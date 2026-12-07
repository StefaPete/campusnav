// P Building navigator: map, floors, search, room card, route panel, location; campus switcher,
// basemap, hillshade, contours and 3D terrain (Phase 2b).
import * as maplibregl from '../vendor/maplibre-gl/maplibre-gl.mjs';
import { basemapStyle, contourLayers } from './basemap.js';
import { loadGraph, route } from './router.js';
import { searchRooms, findRoom } from './search.js';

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

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const dataUrl = (p) => new URL(`data/${p}`, location.href).href;

const [graphJson, rooms, levelsJson] = await Promise.all(
  ['graph.json', 'search.json', 'levels.json'].map((p) => fetch(dataUrl(p)).then((r) => r.json())));
// optional files: null if missing (campus building files are not published yet)
const optionalJson = (p) => fetch(dataUrl(p)).then((r) => (r.ok ? r.json() : null)).catch(() => null);
const campusesJson = await optionalJson('campuses.json');
const CAMPUSES = new Map((campusesJson?.campuses ?? []).map((c) => [c.id, c]));
const graph = loadGraph(graphJson);
const byId = new Map(rooms.map((r) => [r.id, r]));
const duplicateNumbers = new Set(rooms.map((r) => r.number).filter((n, i, a) => a.indexOf(n) !== i));
const LEVELS = levelsJson.levels.map((l) => l.level).sort((a, b) => b - a); // top floor first

// from / to: {id, label} for a room or {node, label} for an entrance
const state = { level: 1, from: null, to: null, selected: null, stepFree: false, result: null, tilt: false,
  campus: campusesJson?.default ?? null };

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
  maxPitch: 60,
  attributionControl: { compact: true },
});
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'bottom-right');
window.campusnav = { map, state }; // handle for debugging and checks

const empty = { type: 'FeatureCollection', features: [] };
const onLevel = () => ['==', ['get', 'level'], state.level];

map.on('load', () => {
  map.addSource('outline', { type: 'geojson', data: {
    type: 'FeatureCollection',
    features: levelsJson.levels.map((l) => ({ type: 'Feature', properties: { level: l.level }, geometry: l.outline })),
  } });
  map.addSource('rooms', { type: 'geojson', data: dataUrl('rooms.geojson') });
  map.addSource('walls', { type: 'geojson', data: dataUrl('walls.geojson') });
  for (const id of ['route', 'ends', 'me', 'contours', 'campus-bldg']) map.addSource(id, { type: 'geojson', data: empty });
  for (const l of contourLayers()) map.addLayer(l);
  // campus buildings (campus-map derived; file may be missing): P is drawn from the indoor data
  const notP = ['!=', ['get', 'bldg_no'], 'P'];
  map.addLayer({ id: 'campus-bldg-fill', type: 'fill', source: 'campus-bldg', filter: notP,
    paint: { 'fill-color': ['case', ['to-boolean', ['get', 'au_building']], '#d9d3e6', '#e3e0da'], 'fill-outline-color': '#b8b2a7' } });
  map.addLayer({ id: 'campus-bldg-3d', type: 'fill-extrusion', source: 'campus-bldg', filter: notP, layout: { visibility: 'none' },
    paint: { 'fill-extrusion-color': ['case', ['to-boolean', ['get', 'au_building']], '#cfc8df', '#dcd8d1'],
      'fill-extrusion-height': ['*', ['coalesce', ['get', 'floors'], 1], 3.5], 'fill-extrusion-opacity': 0.85 } });

  const colour = ['match', ['get', 'category'], ...Object.entries(CATEGORY_COLOURS).flat(), '#efece6'];
  map.addLayer({ id: 'outline-fill', type: 'fill', source: 'outline', paint: { 'fill-color': '#ffffff' } });
  map.addLayer({ id: 'outline-line', type: 'line', source: 'outline', paint: { 'line-color': '#9a968e', 'line-width': 1 } });
  map.addLayer({ id: 'rooms-fill', type: 'fill', source: 'rooms', paint: { 'fill-color': colour } });
  map.addLayer({ id: 'rooms-line', type: 'line', source: 'rooms', paint: { 'line-color': '#b9b4aa', 'line-width': 0.6 } });
  map.addLayer({ id: 'walls-flat', type: 'fill', source: 'walls', paint: { 'fill-color': '#5b5f66' } });
  map.addLayer({ id: 'walls-3d', type: 'fill-extrusion', source: 'walls', layout: { visibility: 'none' },
    paint: { 'fill-extrusion-color': '#8d929b', 'fill-extrusion-height': WALL_HEIGHT_M, 'fill-extrusion-opacity': 0.9 } });
  map.addLayer({ id: 'room-hl', type: 'line', source: 'rooms', paint: { 'line-width': 3, 'line-color': '#222' } });
  map.addLayer({ id: 'route-other', type: 'line', source: 'route', layout: { 'line-cap': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 3, 'line-opacity': 0.35, 'line-dasharray': [1.5, 1.5] } });
  map.addLayer({ id: 'route-casing', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#ffffff', 'line-width': 9 } });
  map.addLayer({ id: 'route-active', type: 'line', source: 'route', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': ROUTE, 'line-width': 5 } });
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
  map.on('zoom', updateLabels);

  applyLevel();
  initFromUrl();
  initCampus();
});

// ---------- campus switcher (Phase 2b) ----------
function initCampus() {
  if (!CAMPUSES.size) { $('campus').hidden = true; return; }
  $('campus').innerHTML = [...CAMPUSES.values()].map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join('');
  const asked = new URLSearchParams(location.search).get('campus')?.toUpperCase();
  setCampus(CAMPUSES.has(asked) ? asked : state.campus, { fit: CAMPUSES.has(asked) && asked !== campusesJson.default });
  $('campus').onchange = (e) => setCampus(e.target.value, { fit: true });
}

async function setCampus(id, { fit }) {
  const c = CAMPUSES.get(id);
  state.campus = id;
  $('campus').value = id;
  if (fit) map.fitBounds(c.bbox, { padding: padding(), duration: 0 });
  const [contours, buildings] = await Promise.all([optionalJson(c.contours), optionalJson(c.buildings)]);
  if (state.campus !== id) return; // switched again meanwhile
  map.getSource('contours').setData(contours ?? empty);
  map.getSource('campus-bldg').setData(buildings ?? empty);
  state.campusData = { contours: !!contours, buildings: !!buildings };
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
  for (const l of labels) {
    const show = l.room.level === state.level;
    if (show !== l.shown) { show ? l.marker.addTo(map) : l.marker.remove(); l.shown = show; }
  }
}

// ---------- room card ----------
const popup = new maplibregl.Popup({ closeButton: true, maxWidth: '260px', offset: 4 });
popup.on('close', () => { if (state.selected) { state.selected = null; applyLevel(); } });

function openCard(room, lngLat) {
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

function selectRoom(room) {
  setLevel(room.level);
  map.flyTo({ center: [room.lon, room.lat], zoom: Math.max(map.getZoom(), 19.3), padding: padding() });
  openCard(room, [room.lon, room.lat]);
}

// ---------- search ----------
let hits = [];
function renderResults() {
  const q = $('q').value;
  hits = searchRooms(rooms, q);
  const list = $('results');
  list.hidden = !q.trim();
  list.innerHTML = hits.length
    ? hits.map((r, i) => `<li role="option" data-i="${i}" aria-selected="${i === 0}"><b>${esc(r.number)}</b>
        <span>${esc(r.name)}</span><span class="lvl">L${r.level}</span></li>`).join('')
    : '<li class="empty">No rooms match</li>';
}
function pick(i) {
  const room = hits[i];
  if (!room) return;
  $('q').value = '';
  renderResults();
  $('q').blur();
  if (isMobile()) $('panel').classList.remove('open');
  selectRoom(room);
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

function showMessage(text, kind = 'info') {
  const m = $('message');
  m.hidden = !text;
  m.textContent = text;
  m.className = `message ${kind}`;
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

function onPosition(pos) {
  const { longitude: lon, latitude: lat, accuracy } = pos.coords;
  map.getSource('me').setData({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [lon, lat] } });
  if (accuracy > MAX_ACCURACY_M) {
    showMessage(`Location accuracy is poor (±${Math.round(accuracy)} m). Choose a start point by search or by tapping a room.`, 'warn');
    return;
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
  const g = levelsJson.levels.find((l) => l.level === 1).outline;
  const polys = g.type === 'Polygon' ? [g.coordinates] : g.coordinates;
  return polys.some((rings) => rings.reduce((inside, ring, k) => (pointInRing(lon, lat, ring) ? !inside : inside), false));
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
  map.setLayoutProperty('campus-bldg-3d', 'visibility', state.tilt ? 'visible' : 'none');
  map.setTerrain(state.tilt ? { source: 'dem3d', exaggeration: 1 } : null);
  map.easeTo({ pitch: state.tilt ? 55 : 0, bearing: state.tilt ? -20 : 0, duration: 600 });
};
const toggleSheet = () => $('panel').classList.toggle('open');
$('handle').onclick = toggleSheet;
$('handle').onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleSheet(); } };
$('legend').innerHTML = LEGEND.map(([name, cat]) => `<li><i style="background:${CATEGORY_COLOURS[cat]}"></i>${name}</li>`).join('');
