// Browser check of the web app (PLAN.md acceptance items) in headless Chrome via
// the DevTools protocol. No packages: Node >= 22 (global WebSocket) + installed Chrome.
//   node tests/ui_check.mjs http://127.0.0.1:8765/ [screenshot folder]
// Chrome: $CHROME_PATH, else the standard Windows install folders. Profile in the
// system temp folder; screenshots to gis/footprints/qa/app/ui_latest/ (gitignored) by default. Exit code 0 = all checks passed,
// 1 = a check failed, 2 = could not run (no Chrome / no WebSocket).
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as sleep } from 'node:timers/promises';
import { bboxCentre, fitZoomFor, minZoomFor, START_MARGIN, visibleArea } from '../js/limits.js';

const BASE = process.argv[2] ?? 'http://127.0.0.1:8000/';
const ORIGIN = new URL(BASE).origin;
const SHOTS = process.argv[3] ?? fileURLToPath(new URL('../gis/footprints/qa/app/ui_latest/', import.meta.url));
mkdirSync(SHOTS, { recursive: true });
const chrome = [process.env.CHROME_PATH,
  join(process.env.ProgramFiles ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env.LOCALAPPDATA ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] ?? '', 'Microsoft/Edge/Application/msedge.exe'),
].find((p) => p && existsSync(p));
if (!chrome || typeof WebSocket === 'undefined') {
  console.log(`NOT RUN  ${chrome ? 'Node has no global WebSocket (need Node >= 22)' : 'Chrome/Edge not found (set CHROME_PATH)'}`);
  process.exit(2);
}

const work = mkdtempSync(join(tmpdir(), 'campusnav-ui-'));
const profile = join(work, 'profile');
const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-first-run', '--no-default-browser-check',
  'about:blank'], { stdio: 'ignore' });

const results = [];
const notes = []; // reported, never failing (frame rate)
const errors = [];
const external = new Set();   // any request not to the local origin (Network domain: page and workers)
const missingBuildings = []; // 404 for campus buildings / local indoor files: expected while they are unpublished
// Phase 3a slice 2a: Kaurna (City West) from local plan files, never published; its checks run only where they exist
const KAURNA = existsSync(fileURLToPath(new URL('../data/campus/CITY_WEST/indoor/index.json', import.meta.url)));
const KAURNA_INDEX = 'campus/CITY_WEST/indoor/index.json';
const check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });
// test-only responses (CDP Fetch): URL suffix -> body (200) or a status number; e.g. campuses.json with every
// campus enabled, or 404 for buildings.geojson to simulate the published site (public building data only)
const overrides = new Map();
let ws;

try {
  let port;
  for (let i = 0; i < 100 && !port; i++) {
    try { port = readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch { await sleep(100); }
  }
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener('open', r, { once: true }));
  let seq = 0;
  const pending = new Map();
  ws.addEventListener('message', (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
    const p = msg.params;
    if (msg.method === 'Runtime.exceptionThrown') errors.push(p.exceptionDetails.exception?.description ?? p.exceptionDetails.text);
    if (msg.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(p.type)) {
      const at = (p.stackTrace?.callFrames ?? []).filter((f) => !/maplibre/.test(f.url)).slice(0, 2)
        .map((f) => `${f.url.split('/').pop()}:${f.lineNumber + 1}`).join(' < ');
      errors.push(`console.${p.type}: ${p.args.map((a) => a.value ?? a.description).join(' ')}${at ? ` (at ${at})` : ''}`);
    }
    if (msg.method === 'Log.entryAdded' && p.entry.level === 'error') {
      if (/\/buildings(_public)?\.geojson$|\/indoor\/index\.json$/.test(p.entry.url ?? '') && /404/.test(p.entry.text)) missingBuildings.push(p.entry.url);
      else errors.push(`${p.entry.text} ${p.entry.url ?? ''}`);
    }
    if (msg.method === 'Fetch.requestPaused') {
      const body = [...overrides].find(([suffix]) => p.request.url.split('?')[0].endsWith(suffix))?.[1];
      if (body === undefined) send('Fetch.continueRequest', { requestId: p.requestId });
      else if (typeof body === 'number') send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: body,
        responseHeaders: [{ name: 'Content-Type', value: 'text/plain' }], body: Buffer.from('simulated').toString('base64') });
      else send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: 200,
        responseHeaders: [{ name: 'Content-Type', value: 'application/json' }], body: Buffer.from(body).toString('base64') });
    }
    if (msg.method === 'Network.requestWillBeSent') {
      const u = p.request.url;
      if (!u.startsWith(ORIGIN) && !/^(data|blob|about|chrome-extension):/.test(u)) external.add(u);
    }
  });
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, (msg) => (msg.error ? rej(new Error(`${method}: ${msg.error.message}`)) : res(msg.result)));
    ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`eval failed: ${expr}\n${r.exceptionDetails.exception?.description}`);
    return r.result.value;
  };
  const waitFor = async (expr, ms = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { try { if (await ev(expr)) return true; } catch { /* page loading */ } await sleep(150); }
    throw new Error(`timeout waiting for ${expr}`);
  };
  const idle = () => waitFor('window.campusnav && campusnav.map.loaded() && !campusnav.map.isMoving()');
  const pressEnter = async () => {
    for (const type of ['keyDown', 'keyUp']) {
      await send('Input.dispatchKeyEvent', { type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, ...(type === 'keyDown' ? { text: String.fromCharCode(13) } : {}) });
    }
  };
  const attribFolded = `(() => { const a = document.querySelector('.maplibregl-ctrl-attrib');
    return !!a && a.classList.contains('maplibregl-compact') && !a.classList.contains('maplibregl-compact-show'); })()`;
  const attribOpen = `(() => { const a = document.querySelector('.maplibregl-ctrl-attrib'), l = a?.querySelector('a.about-link');
    return !!a && a.classList.contains('maplibregl-compact-show') && !!l && l.getBoundingClientRect().width > 0; })()`;
  const shot = async (name) => {
    await sleep(400);
    const { data } = await send('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
  };
  // the remembered campus (localStorage) is cleared before each page load unless keep (Phase 2d)
  const open = async (path, { keep = false } = {}) => {
    if (!keep) await ev(`(() => { try { localStorage.clear(); } catch { /* about:blank */ } })()`);
    await send('Page.navigate', { url: BASE + path }); await sleep(300); await idle(); await sleep(300); };
  const text = (id) => ev(`document.getElementById('${id}').textContent.trim()`);
  const click = async ([x, y]) => {
    for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 });
    await sleep(400);
  };
  // screen point inside P (centre of the levels bounds)
  const pPoint = () => ev(`(async () => { const [w, s, e, n] = (await (await fetch('data/levels.json')).json()).bounds;
    const p = campusnav.map.project([(w + e) / 2, (s + n) / 2]); return [p.x, p.y]; })()`);
  const room = (number) => ev(`(async () => (await (await fetch('data/search.json')).json()).find((r) => r.number === '${number}'))()`);

  await send('Runtime.enable'); await send('Log.enable'); await send('Page.enable'); await send('Network.enable');

  // ---------- desktop 1280 x 800 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  await open('');
  await shot('desktop_initial');
  check('map loads with L1 rooms', await ev(`campusnav.state.level === 1 && campusnav.map.queryRenderedFeatures({layers:['rooms-fill']}).length > 20`));
  check('all requests same origin (no tiles/CDN)', await ev(`performance.getEntriesByType('resource').every((e) => e.name.startsWith(location.origin))`));

  for (const q of ['P2-43', '2-43', '243', 'planetarium']) {
    const first = await ev(`(() => { const i = document.getElementById('q'); i.value = ${JSON.stringify(q)};
      i.dispatchEvent(new Event('input')); return document.querySelector('#results li')?.textContent.replace(/\\s+/g, ' ').trim(); })()`);
    check(`search "${q}"`, q === 'planetarium' ? /planetarium/i.test(first) : /^P2-43/.test(first), first);
  }
  await ev(`(() => { const i = document.getElementById('q'); i.value = 'P2-43'; i.dispatchEvent(new Event('input'));
    document.querySelector('#results li[data-i="0"]').click(); })()`);
  await idle();
  check('search result switches floor and highlights room', await ev(`campusnav.state.level === 2 && campusnav.state.selected === 'L2-P2-43'
    && !!document.querySelector('.card') && campusnav.map.queryRenderedFeatures({layers:['room-hl']}).length > 0`));
  await ev(`[...document.querySelectorAll('.card button')].find((b) => b.textContent === 'Go here').click()`);
  check('Go here sets destination', await ev(`campusnav.state.to?.id === 'L2-P2-43'`));

  await ev(`((l) => { const s = document.querySelector('#floorsel .frow[data-code="' + campusnav.state.indoor.code + '"] select'); s.value = String(l); s.dispatchEvent(new Event('change', { bubbles: true })); })(1)`);
  const p110 = await room('P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [${p110.lon}, ${p110.lat}], zoom: 19.5 })`);
  await idle();
  const [x, y] = await ev(`(() => { const p = campusnav.map.project([${p110.lon}, ${p110.lat}]); return [p.x, p.y]; })()`);
  for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 });
  await sleep(400);
  check('tap room on visible floor offers Go here / Start here', await ev(`document.querySelector('.card h3')?.textContent === 'P1-10'
    && [...document.querySelectorAll('.card button')].map((b) => b.textContent).join('|') === 'Go here|Start here'`));
  await ev(`[...document.querySelectorAll('.card button')].find((b) => b.textContent === 'Start here').click()`);
  await idle();
  check('map click sets start and route is computed', await ev(`campusnav.state.from?.id === 'L1-P1-10' && campusnav.state.result?.found === true`));
  check('URL carries from/to', await ev(`(() => { const p = new URLSearchParams(location.search); return p.get('from') === 'P1-10' && p.get('to') === 'P2-43'; })()`));
  check('route solid on active floor, dashed elsewhere', await ev(`(() => { const f = campusnav.map.queryRenderedFeatures({layers:['route-active']});
    return f.length > 0 && f.every((x) => x.properties.level === campusnav.state.level || x.properties.level === 0)
      && JSON.stringify(campusnav.map.getFilter('route-other')).startsWith('["!"'); })()`)); // outdoors (level 0): solid (Phase 2f)
  check('floor strip and floor selector mark used floors', await ev(`[...document.querySelectorAll('#strip button')].map((b) => b.textContent).join('>') === 'L1>L2'
    && [...document.querySelectorAll('#floorsel .frow[data-code="P"] option.used')].map((o) => 'L' + o.value).sort().join() === 'L1,L2'`));
  check('step list shown', await ev(`document.querySelectorAll('#steps li').length >= 3`), await text('summary'));
  await shot('desktop_route');
  await ev(`document.querySelector('#steps li.floor').click()`);
  await idle();
  check('floor-change step switches visible floor', await ev(`campusnav.state.level === 2`));

  await open('?from=P1-14&to=P2-41&stepfree=1');
  check('?stepfree=1 P1-14 -> P2-41 uses the lift', await ev(`campusnav.state.result?.found && document.getElementById('stepfree').checked
    && campusnav.state.result.vertical.map((v) => v.via).join() === 'lift'`));
  await open('?from=P1-10&to=P3-03&stepfree=1');
  const msg = await text('message');
  check('step-free to L3 shows "no step-free route"', /no step-free route/i.test(msg) && await ev(`document.getElementById('route').hidden`), msg);
  await ev(`document.getElementById('stepfree').click()`);
  await idle();
  check('standard P1-10 -> P3-03 uses the central stair', await ev(`campusnav.state.result?.found
    && campusnav.state.result.vertical.some((v) => v.via === 'stair_central')`));

  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await idle();
  check('tilt extrudes active-floor walls', await ev(`(() => { const f = campusnav.map.queryRenderedFeatures({layers:['walls-3d']});
    return campusnav.map.getPitch() > 49.9 && f.length > 0 && f.every((x) => x.properties.level === campusnav.state.level)
      && !campusnav.map.getTerrain(); })()`), 'Mawson Lakes: no 3D terrain (terrain_3d false)');
  // 2026-12-14 stacked floors: 3D on -> slab / wall layers of the selected floor and the other floors (grey, transparent); the rail switches the filter
  await ev(`window.__lv0 = campusnav.state.level`);
  const stackState = () => ev(`(() => { const m = campusnav.map, v = (id) => m.getLayoutProperty(id, 'visibility'), L = campusnav.state.level;
    const eq = (id, op) => JSON.stringify(m.getFilter(id)).includes(op === '!' ? '["!",["==",["get","level"],' + L + ']]' : '["==",["get","level"],' + L + ']');
    return { vis: ['rooms-3d', 'walls-3d', 'walls-3d-other'].every((id) => v(id) === 'visible'), flatOff: v('rooms-fill') === 'none',
      cur: eq('rooms-3d', '=') && eq('walls-3d', '='), oth: JSON.stringify(m.getFilter('walls-3d-other')).includes('["!",["any",["all",') && eq('walls-3d-other', '='), noOtherFill: !m.getLayer('rooms-3d-other'),
      grey: m.getPaintProperty('walls-3d-other', 'fill-extrusion-opacity') === 0.22 && m.getPaintProperty('rooms-3d', 'fill-extrusion-opacity') === 1,
      baseLevel: JSON.stringify(m.getPaintProperty('rooms-3d', 'fill-extrusion-base')).includes('"*"') }; })()`);
  const s3 = await stackState();
  check('3D on: stacked floors (selected floor full colour; other floors: no room fill, grey walls at opacity 0.22), flat layers off', Object.values(s3).every(Boolean), JSON.stringify(s3));
  await ev(`void ((l) => { const s = document.querySelector('#floorsel .frow[data-code="' + campusnav.state.indoor.code + '"] select'); s.value = String(l); s.dispatchEvent(new Event('change', { bubbles: true })); })((window.__lv0 === 2 ? 3 : 2))`);
  await sleep(500);
  const s3b = await stackState();
  check('3D on: the rail switch moves the highlighted floor (filters follow the selected level)', await ev(`campusnav.state.level !== window.__lv0`) && s3b.cur && s3b.oth, JSON.stringify(s3b));
  // 2026-12-15: room labels at their floor's height in the stack (L2 / L3: 6.3 / 12.3 m up), a screen offset upwards
  await ev(`void campusnav.map.jumpTo({ zoom: 19.2 })`); await sleep(500); await idle();
  const lift = await ev(`(async () => { const rs = await (await fetch('data/search.json')).json(), m = campusnav.map, by = new Map(rs.map((r) => [r.number, r]));
    const c = m.getCanvas().getBoundingClientRect(), d = [...document.querySelectorAll('.maplibregl-marker.label')].filter((e) => e.getBoundingClientRect().width > 0)
      .map((e) => { const r = by.get(e.textContent), q = e.getBoundingClientRect(), p = m.project([r.lon, r.lat]); return (q.top + q.height / 2) - (c.top + p.y); });
    return { n: d.length, level: campusnav.state.level, dy: d.length ? Math.round(d.reduce((a, x) => a + x, 0) / d.length) : null }; })()`);
  check('3D: room labels of the selected floor drawn at its height in the stack (offset up the screen)', lift.n > 0 && lift.dy < -5, JSON.stringify(lift));
  await ev(`void ((l) => { const s = document.querySelector('#floorsel .frow[data-code="' + campusnav.state.indoor.code + '"] select'); s.value = String(l); s.dispatchEvent(new Event('change', { bubbles: true })); })(window.__lv0)`);
  await sleep(500);
  await shot('desktop_tilt');
  check('3D: the toggle tilts to 50 deg; maxPitch 75, touch pitch on', await ev(`campusnav.map.getMaxPitch() === 75 && campusnav.map.touchPitch.isEnabled()`));
  await ev(`void campusnav.map.jumpTo({ pitch: 75 })`); await sleep(500); await idle();
  // at pitch 75 a whole-viewport query reaches the horizon and returns nothing: the lower part of the map is queried
  check('3D at pitch 75: selected floor, other floors, room labels still drawn', await ev(`(() => { const m = campusnav.map, k = m.getContainer();
    const q = (l) => m.queryRenderedFeatures([[k.clientWidth * 0.35, k.clientHeight * 0.4], [k.clientWidth, k.clientHeight]], { layers: [l] }).length;
    const labs = [...document.querySelectorAll('.maplibregl-marker.label, .label')].filter((e) => e.getBoundingClientRect().width > 0).length;
    return Math.abs(m.getPitch() - 75) < 0.1 && q('rooms-3d') > 10 && q('walls-3d-other') > 0 && labs > 0; })()`),
    await ev(`(() => { const m = campusnav.map, k = m.getContainer();
      const q = (l) => m.queryRenderedFeatures([[k.clientWidth * 0.35, k.clientHeight * 0.4], [k.clientWidth, k.clientHeight]], { layers: [l] }).length;
      return JSON.stringify({ pitch: m.getPitch(), zoom: m.getZoom(), rooms: q('rooms-3d'), other: q('walls-3d-other'), level: campusnav.state.level,
        labs: [...document.querySelectorAll('.label')].filter((e) => e.getBoundingClientRect().width > 0).length }); })()`));
  await shot('desktop_tilt_75');
  await ev(`void campusnav.map.jumpTo({ pitch: 50 })`);
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await idle();
  check('3D off: stacked layers hidden, 2D plan layers back', await ev(`['rooms-3d', 'walls-3d', 'walls-3d-other', 'route-3d'].every((id) => campusnav.map.getLayoutProperty(id, 'visibility') === 'none')
    && campusnav.map.getLayoutProperty('rooms-fill', 'visibility') !== 'none'`));
  check('flat view restored', await ev(`campusnav.map.getPitch() < 1 && campusnav.map.getLayoutProperty('walls-flat', 'visibility') !== 'none'
    && !campusnav.map.getTerrain()`));
  // 2026-12-14 tilt: 2D no tilt at all (maxPitch 0, no touch pitch, drag / jump cannot tilt); 3D up to 75
  check('2D: tilt disabled (maxPitch 0, touch pitch off, a tilt request stays at 0)', await ev(`(() => { const m = campusnav.map;
    m.jumpTo({ pitch: 60 }); const p = m.getPitch(); return m.getMaxPitch() === 0 && p === 0 && !m.touchPitch.isEnabled(); })()`));

  // ---------- campus view (Phase 2c): buildings, labels, indoor marker, contours toggle, layer order ----------
  const tilesReady = () => waitFor(`campusnav.map.loaded() && campusnav.map.areTilesLoaded() && !campusnav.map.isMoving()`);
  const campusJson = JSON.parse(readFileSync(new URL('../data/campuses.json', import.meta.url), 'utf8'));
  const enabled = campusJson.campuses.filter((c) => c.enabled).map((c) => c.id);
  check('only enabled campuses offered; switcher hidden with one', await ev(`(() => { const s = document.getElementById('campus');
    return s.options.length === ${enabled.length} && s.hidden === ${enabled.length < 2}; })()`), enabled.join(', '));
  check('title and header: AU Campus Navi / Adelaide University indoor navigation app; prototype note in Data & attribution',
    await ev(`document.title === 'AU Campus Navi' && document.querySelector('header h1').textContent === 'AU Campus Navi'
      && document.querySelector('header .sub').textContent === 'Adelaide University indoor navigation app'
      && /Prototype – not an official university service/.test(document.getElementById('about').textContent)`));
  await open('?campus=NOWHERE');
  check('unknown campus in ?campus= is ignored', await ev(`campusnav.state.campus === '${campusJson.default}'`));
  const mode = await ev(`campusnav.state.campusData?.buildings`);
  const hasBldg = mode === 'full'; // local only: campus codes and names (not run where the file is absent)
  check(`building data mode: ${mode}`, ['full', 'public'].includes(mode));
  await ev(`(async () => { const r = (await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10');
    campusnav.map.jumpTo({ center: [r.lon, r.lat], zoom: 16 }); })()`);
  await tilesReady();
  check(`campus view z16 (2D): other buildings flat, P extruded, code labels, P indoor marker (buildings ${hasBldg ? 'loaded' : 'missing, handled'})`,
    !hasBldg || await ev(`(() => { const q = (l) => campusnav.map.queryRenderedFeatures({ layers: [l] });
      return q('campus-bldg-flat').length > 5 && campusnav.map.getLayoutProperty('campus-bldg-3d', 'visibility') === 'none'
        && q('campus-bldg-label').length > 5 && q('campus-bldg-indoor').length > 0
        && q('campus-bldg-indoor-label').length === 1; })()`));
  check('campus view z16: floor rail hidden', await ev(`document.getElementById('floorsel').hidden === true
    && getComputedStyle(document.getElementById('floorsel')).display === 'none'`));
  check('buildings: min display extrusion 3 m; zoom fades (non-modelled 0.51 -> 0.21, 0.6 x the former 0.85 -> 0.35; P out)', await ev(`(() => {
    const g = (l, k) => JSON.stringify(campusnav.map.getPaintProperty(l, k));
    return g('campus-bldg-3d', 'fill-extrusion-height').startsWith('["max",3,') && g('campus-bldg-indoor-3d', 'fill-extrusion-height').startsWith('["max",3,')
      && g('campus-bldg-3d', 'fill-extrusion-opacity') === '["interpolate",["linear"],["zoom"],17,0.51,18,0.21]'
      && g('campus-bldg-indoor-3d', 'fill-extrusion-opacity').includes('"interpolate"'); })()`));
  check('2D z16: no extrusion at all (no visible fill-extrusion layer with features in view); P flat with its outline', await ev(`(() => {
    const m = campusnav.map, q = (l) => m.queryRenderedFeatures({ layers: [l] });
    const ext = m.getStyle().layers.filter((l) => l.type === 'fill-extrusion' && m.getLayoutProperty(l.id, 'visibility') !== 'none').map((l) => l.id);
    return (ext.length === 0 || m.queryRenderedFeatures({ layers: ext }).length === 0) && (${!hasBldg} || q('campus-bldg-indoor-line').length > 0); })()`));
  check('layer order: buildings, indoor, route under basemap labels; building labels, ends, dot above', await ev(`(() => {
    const ids = campusnav.map.getStyle().layers.map((l) => l.id), at = (i) => ids.indexOf(i), lab = at('road-labels-o');
    return at('hillshade') < at('contours') && at('contours') < at('campus-bldg-3d') && at('campus-bldg-3d') < at('rooms-fill')
      && at('rooms-fill') < at('route-active') && at('route-active') < lab && lab < at('campus-bldg-label')
      && at('campus-bldg-label') < at('ends') && at('ends') < at('me'); })()`));
  check('Mawson Lakes: no Contours button and no contour data (Phase 2g: contours only at Waite)', await ev(`(() => {
    const b = document.getElementById('contours');
    return b.hidden && getComputedStyle(b).display === 'none' && campusnav.map.getLayoutProperty('contours', 'visibility') === 'none'
      && campusnav.map.querySourceFeatures('contours').length === 0 && campusnav.state.campusData?.contours === false; })()`));
  await shot('desktop_campus_view');
  await ev(`void campusnav.map.jumpTo({ zoom: 19 })`);
  await tilesReady();
  check('building view z19: P footprint extrusion and marker hidden, indoor rooms shown', await ev(`(() => {
    const q = (l) => campusnav.map.queryRenderedFeatures({ layers: [l] });
    return q('campus-bldg-indoor').length === 0 && q('campus-bldg-indoor-label').length === 0 && q('rooms-fill').length > 20
      && !document.getElementById('floorsel').hidden && (${!hasBldg} || q('campus-bldg-flat').length > 0); })()`), 'floor selector shown, other buildings faded');
  await ev(`void campusnav.map.jumpTo({ zoom: 16 })`);
  await tilesReady();
  check('campus view z16: indoor layers hidden', await ev(`campusnav.map.queryRenderedFeatures({ layers: ['rooms-fill', 'walls-flat'] }).length === 0`));
  if (hasBldg) {
    // a coded building (not P) clear of the panel: click its centre -> popup with code, floors, name source
    const hit = await ev(`(() => { const m = campusnav.map;
      for (const f of m.queryRenderedFeatures({ layers: ['campus-bldg-flat'] })) {
        if (!f.properties.bldg_no) continue;
        const g = f.geometry, ring = (g.type === 'Polygon' ? g.coordinates : g.coordinates[0])[0];
        const c = ring.reduce((a, p) => [a[0] + p[0] / ring.length, a[1] + p[1] / ring.length], [0, 0]), p = m.project(c);
        const top = m.queryRenderedFeatures([p.x, p.y], { layers: ['campus-bldg-flat', 'campus-bldg-indoor'] })[0];
        if (top?.properties.bldg_uid === f.properties.bldg_uid && p.x > 440 && p.x < 1150 && p.y > 120 && p.y < 700)
          return [p.x, p.y, f.properties.bldg_no];
      } return null; })()`);
    // 2026-12-14: a non-modelled building has no popup (a click does nothing) and no pointer cursor
    if (hit) { await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: hit[0], y: hit[1] }); await sleep(200); }
    const cur = await ev(`campusnav.map.getCanvas().style.cursor`);
    if (hit) await click(hit);
    check('non-modelled building: click opens no popup, no pointer cursor', !!hit && cur !== 'pointer'
      && await ev(`!document.querySelector('.bcard')`), `${hit?.[2]}; cursor "${cur}"`);
    await shot('desktop_building_popup');
    await click(await pPoint());
    check('P popup: indoor map floors and Enter building', await ev(`(() => { const c = document.querySelector('.bcard');
      return c?.querySelector('h3').textContent === 'P' && /3 floors/.test(c.textContent) && !!c.querySelector('.enter'); })()`),
      await ev(`document.querySelector('.bcard')?.innerText.replace(/\\s+/g, ' ')`));
    await shot('desktop_p_popup');
    await ev(`document.querySelector('.bcard .enter').click()`);
    await sleep(300); await tilesReady();
    check('Enter building: building view at 18.6 (rooms, rail, P extrusion hidden)', await ev(`(() => {
      const m = campusnav.map, q = (l) => m.queryRenderedFeatures({ layers: [l] });
      return Math.abs(m.getZoom() - 18.6) < 0.05 && q('rooms-fill').length > 20 && q('campus-bldg-indoor').length === 0
        && !document.getElementById('floorsel').hidden && !document.querySelector('.bcard'); })()`), await ev(`campusnav.map.getZoom().toFixed(2)`));
    await shot('desktop_building_view');
    // building search: "P" -> P Building first (enters it); a building code -> its popup
    await ev(`void campusnav.map.jumpTo({ zoom: 16 })`);
    await tilesReady();
    const typeQ = (q) => ev(`(() => { const i = document.getElementById('q'); i.value = ${JSON.stringify(q)}; i.dispatchEvent(new Event('input'));
      const li = document.querySelector('#results li'); return li ? [li.className, li.innerText.replace(/\\s+/g, ' ').trim()] : null; })()`);
    let first = await typeQ('P');
    check('search "P": P Building first, then rooms', first?.[0] === 'bldg' && /^P P Building/.test(first[1])
      && await ev(`!!document.querySelector('#results li:nth-child(2):not(.bldg)')`), first?.[1]);
    await ev(`document.querySelector('#results li[data-i="0"]').click()`);
    await sleep(300); await tilesReady();
    check('search P Building enters the building', await ev(`Math.abs(campusnav.map.getZoom() - 18.6) < 0.05`));
    first = await typeQ(hit?.[2] ?? '?');
    check(`search building code "${hit?.[2]}": building first, opens its popup`, first?.[0] === 'bldg', first?.[1]);
    await ev(`document.querySelector('#results li[data-i="0"]').click()`);
    await sleep(300); await tilesReady();
    check('building search result: campus view with its popup', await ev(`campusnav.map.getZoom() < 17.5
      && document.querySelector('.bcard h3')?.textContent === '${hit?.[2]}'`));
  }
  await ev(`void campusnav.map.jumpTo({ zoom: 16 })`);
  await tilesReady();
  await ev(`void campusnav.map.jumpTo({ zoom: 19 })`);
  await tilesReady();

  // ---------- frame rate: all layers on (buildings, indoor, 3D walls), rotating ----------
  await ev(`(async () => { const r = (await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10');
    campusnav.map.jumpTo({ center: [r.lon, r.lat], zoom: 17.6 }); })()`);
  const extIn = (want3d) => ev(`(() => { const m = campusnav.map;
    const ext = m.getStyle().layers.filter((l) => l.type === 'fill-extrusion' && m.getLayoutProperty(l.id, 'visibility') !== 'none').map((l) => l.id);
    const n = ext.length ? m.queryRenderedFeatures({ layers: ext }).length : 0;
    const bl = ext.filter((l) => l.startsWith('campus-bldg')), b = bl.length ? m.queryRenderedFeatures({ layers: bl }).length : 0;
    return ${want3d} ? n > 0 && (${!hasBldg} || b > 0) : n === 0; })()`);
  check('2D z17.6: no fill-extrusion layer visible with features in view', await extIn(false));
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await tilesReady();
  check('3D z17.6: extrusions back (buildings and stacked floors)', await extIn(true));
  const fps = await ev(`(async () => { const m = campusnav.map; let n = 0; const on = () => n++; m.on('render', on);
    const t0 = performance.now(); m.easeTo({ bearing: m.getBearing() + 90, duration: 3000, easing: (t) => t });
    await new Promise((r) => m.once('moveend', r)); m.off('render', on); return n / ((performance.now() - t0) / 1000); })()`);
  // reported only: headless software rendering is far slower than a phone GPU; warns below 20 fps, never fails
  notes.push(`${fps >= 20 ? 'FPS ' : 'WARN'}  frame rate with all layers on (headless, software rendering): ${fps.toFixed(1)} fps`
    + (fps >= 20 ? '' : ' - below 20 fps'));
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await idle();

  // ---------- public building data (published site): buildings.geojson missing -> buildings_public.geojson ----------
  const bFetch = [{ urlPattern: '*buildings*.geojson*', requestStage: 'Request' }, { urlPattern: '*campuses.json*', requestStage: 'Request' }];
  const mawson = '/data/campus/MAWSON_LAKES/';
  overrides.set(`${mawson}buildings.geojson`, 404);
  await send('Fetch.enable', { patterns: bFetch });
  const publicView = async () => {
    await open('');
    await ev(`(async () => { const r = (await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10');
      campusnav.map.jumpTo({ center: [r.lon, r.lat], zoom: 16 });
      if (innerWidth < 700) campusnav.map.panBy([0, document.getElementById('panel').offsetHeight / 2], { duration: 0 }); })()`);
    await tilesReady();
  };
  await publicView();
  check('public mode: buildings_public.geojson loaded when buildings.geojson is missing', await ev(`campusnav.state.campusData?.buildings === 'public'`),
    await ev(`JSON.stringify(campusnav.state.campusData)`));
  check('public mode: flat buildings (2D), OSM-name labels, P marker; no campus codes in the data', await ev(`(() => {
    const q = (l) => campusnav.map.queryRenderedFeatures({ layers: [l] });
    const f = campusnav.map.querySourceFeatures('campus-bldg');
    return q('campus-bldg-flat').length > 5 && q('campus-bldg-label').length > 3 && q('campus-bldg-indoor-label').length === 1
      && f.length > 0 && f.every((x) => !('bldg_no' in x.properties) && !('bldg_name' in x.properties) && 'src_id' in x.properties); })()`));
  await shot('desktop_public_campus_view');
  const pubHit = await ev(`(() => { const m = campusnav.map;
    for (const f of m.queryRenderedFeatures({ layers: ['campus-bldg-flat'] })) {
      if (!f.properties.osm_name) continue;
      const g = f.geometry, ring = (g.type === 'Polygon' ? g.coordinates : g.coordinates[0])[0];
      const c = ring.reduce((a, p) => [a[0] + p[0] / ring.length, a[1] + p[1] / ring.length], [0, 0]), p = m.project(c);
      const top = m.queryRenderedFeatures([p.x, p.y], { layers: ['campus-bldg-flat', 'campus-bldg-indoor'] })[0];
      if (top?.properties.src_id === f.properties.src_id && p.x > 440 && p.x < 1150 && p.y > 120 && p.y < 700)
        return [p.x, p.y, f.properties.osm_name];
    } return null; })()`);
  if (pubHit) await click(pubHit);
  check('public mode: a non-modelled building click opens no popup', !!pubHit && await ev(`!document.querySelector('.bcard')`), pubHit?.[2]);
  await shot('desktop_public_popup');
  await click(await pPoint());
  check('public mode: P popup with Enter building', await ev(`document.querySelector('.bcard h3')?.textContent === 'P' && !!document.querySelector('.bcard .enter')`));
  const pubSearch = await ev(`(() => { const i = document.getElementById('q'); const out = {};
    for (const q of ['P', 'mawson centre', 'P Building']) { i.value = q; i.dispatchEvent(new Event('input'));
      out[q] = [...document.querySelectorAll('#results li')].map((li) => [li.className, li.innerText.replace(/\\s+/g, ' ').trim()]); }
    i.value = ''; i.dispatchEvent(new Event('input')); return out; })()`);
  check('public search: OSM names only ("P" -> P first, "mawson centre" found, campus-map name "P Building" not found)',
    pubSearch.P[0]?.[0] === 'bldg' && /^P\b/.test(pubSearch.P[0][1]) && pubSearch['mawson centre'][0]?.[0] === 'bldg'
      && !pubSearch['P Building'].some(([c]) => c === 'bldg'), JSON.stringify([pubSearch.P[0], pubSearch['mawson centre'][0]]));
  check('desktop: compact attribution folded on load', await waitFor(attribFolded, 5000).then(() => true, () => false));
  await ev(`document.querySelector('.maplibregl-ctrl-attrib-button').focus()`);
  await pressEnter();
  await sleep(300);
  check('desktop: (i) opens the attribution by keyboard (focus + Enter)', await ev(attribOpen)
    && await ev(`document.activeElement?.classList.contains('maplibregl-ctrl-attrib-button')`));
  check('desktop: Data & attribution link visible right of the panel', await ev(`(() => {
    const r = document.querySelector('.maplibregl-ctrl-attrib a.about-link').getBoundingClientRect();
    return r.width > 0 && r.left > document.getElementById('panel').getBoundingClientRect().right && r.right <= innerWidth; })()`));
  check('Data & attribution: link in the attribution opens the note (OSM / Protomaps, MS ODbL, ELVIS / DEW)', await ev(`(() => {
    document.querySelector('.maplibregl-ctrl-attrib a.about-link').click(); const d = document.getElementById('about');
    const t = d.textContent, ok = d.open && /OpenStreetMap/.test(t) && /Protomaps/.test(t) && /Microsoft/.test(t) && /ODbL/.test(t)
      && /ELVIS/.test(t) && /DEW/.test(t); return ok; })()`));
  await shot('desktop_about');
  await ev(`document.getElementById('about-close').click()`);
  check('Data & attribution note closes', await ev(`!document.getElementById('about').open`));
  // attribution folded on load at 1920 x 1080 too (also after a campus switch); (i) click opens it, the link opens the note
  await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  await open('?campus=CITY_EAST');
  check('1920 x 1080: attribution folded on load', await waitFor(attribFolded, 5000).then(() => true, () => false));
  await shot('desktop1920_attribution_folded');
  await ev(`(() => { const s = document.getElementById('campus'); s.value = 'WAITE'; s.dispatchEvent(new Event('change')); })()`);
  await idle();
  check('1920 x 1080: still folded after a campus switch', await ev(attribFolded));
  await ev(`document.querySelector('.maplibregl-ctrl-attrib-button').click()`);
  await sleep(300);
  check('1920 x 1080: (i) click expands it (Data & attribution link, Buildings, ELVIS, Protomaps)', await ev(attribOpen)
    && await ev(`(() => { const t = document.querySelector('.maplibregl-ctrl-attrib').textContent;
      return ['Buildings © OpenStreetMap contributors, Microsoft Building Footprints (ODbL)', 'ELVIS / Geoscience Australia',
        'DEW / Location SA', 'Protomaps'].every((x) => t.includes(x)); })()`));
  await shot('desktop1920_attribution_open');
  await ev(`document.querySelector('.maplibregl-ctrl-attrib a.about-link').click()`);
  check('1920 x 1080: Data & attribution note opens from the expanded attribution', await ev(`document.getElementById('about').open`));
  await ev(`document.getElementById('about-close').click()`);
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  overrides.set(`${mawson}buildings_public.geojson`, 404);
  await open('');
  check('no building data: mode none, indoor map still works', await ev(`campusnav.state.campusData?.buildings === 'none'
    && campusnav.map.queryRenderedFeatures({ layers: ['rooms-fill'] }).length > 20`));
  await send('Fetch.disable');
  overrides.clear();

  // ---------- all campuses (Phase 2b; all enabled since Phase 2d) ----------
  const campuses = campusJson.campuses.map((c) => c.id);
  for (const id of campuses) {
    await open(`?campus=${id}`);
    const waite = id === 'WAITE';
    if (waite) await ev(`document.getElementById('contours').click()`);
    await waitFor(`campusnav.state.campus === '${id}' && !!campusnav.state.campusData`, 60000); // campus data (City West: all indoor files) can finish after the tiles
    await tilesReady();
    check(`campus ${id}: switcher, basemap, hillshade, ${waite ? 'Contours button and contours' : 'no Contours button, no contours'}`,
      await ev(`(() => { const m = campusnav.map, b = document.getElementById('contours');
      return campusnav.state.campus === '${id}' && document.getElementById('campus').value === '${id}'
        && m.queryRenderedFeatures({ layers: ['earth-c', 'earth-o', 'landuse-c', 'roads-c'] }).length > 0 && m.isSourceLoaded('dem')
        && (${waite} ? !b.hidden && b.getAttribute('aria-pressed') === 'true' && m.queryRenderedFeatures({ layers: ['contours'] }).length > 0
          : b.hidden && m.querySourceFeatures('contours').length === 0); })()`));
    // building files are local only (unpublished): if present they render, if missing nothing breaks
    check(`campus ${id}: buildings ${await ev(`campusnav.state.campusData?.buildings`)}`,
      await ev(`campusnav.state.campusData?.contours === ${waite} && (campusnav.state.campusData.buildings === 'none'
        || campusnav.map.querySourceFeatures('campus-bldg').length > 0)`), await ev(`JSON.stringify(campusnav.state.campusData)`));
    await shot(`campus_${id}`);
  }
  await ev(`(() => { const s = document.getElementById('campus'); s.value = 'MAWSON_LAKES'; s.dispatchEvent(new Event('change')); })()`);
  await tilesReady();
  check('switcher select changes campus and URL', await ev(`campusnav.state.campus === 'MAWSON_LAKES' && !new URLSearchParams(location.search).has('campus')`));
  await open('?campus=WAITE');
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await tilesReady();
  const elev = await ev(`campusnav.map.queryTerrainElevation(campusnav.map.getCenter())`);
  check('3D toggle: terrain on (WAITE elevation from the DEM)', await ev(`campusnav.map.getTerrain()?.source === 'dem3d' && campusnav.map.getPitch() > 49.9`)
    && elev > 80 && elev < 300, `${elev?.toFixed?.(1)} m`);
  await shot('campus_WAITE_3d');
  // Phase 2e: CITY_EAST 3D terrain; buildings extruded to roof_ahd (absolute) while terrain is on: the rendered roof
  // (terrain at MapLibre's centroid + height) matches roof_ahd; terrain off restores the plain heights
  await open('?campus=CITY_EAST');
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900);
  await ev(`void campusnav.map.jumpTo({ center: [138.6046, -34.9192], zoom: 17.5, pitch: 50, bearing: 0 })`);
  await tilesReady();
  const roofs = await ev(`(() => { const m = campusnav.map, seen = new Set(), d = [];
    for (const f of m.querySourceFeatures('campus-bldg')) {
      const p = f.properties, id = p.src_id ?? p.bldg_uid;
      if (typeof p.roof_ahd !== 'number' || seen.has(id)) continue;
      seen.add(id);
      const polys = f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates;
      const pts = polys.flatMap((poly) => poly.flatMap((r) => r.slice(0, -1)));
      const c = [pts.reduce((a, q) => a + q[0], 0) / pts.length, pts.reduce((a, q) => a + q[1], 0) / pts.length];
      const t = m.queryTerrainElevation(c);
      if (t != null) d.push(Math.abs(t + Math.max(3, p.roof_ahd - p.ground_ctr_m) - p.roof_ahd));
    }
    d.sort((x, y) => x - y);
    return { n: d.length, p50: d[d.length >> 1], p90: d[Math.floor(d.length * 0.9)] }; })()`);
  check('CITY_EAST 3D: terrain on, buildings extruded to roof_ahd (rendered roof vs roof_ahd: p50 < 0.5 m, p90 < 1.5 m)',
    await ev(`campusnav.map.getTerrain()?.source === 'dem3d' && JSON.stringify(campusnav.map.getPaintProperty('campus-bldg-3d',
      'fill-extrusion-height')).includes('roof_ahd')`) && roofs.n > 10 && roofs.p50 < 0.5 && roofs.p90 < 1.5,
    `${roofs.n} buildings in view, |roof - roof_ahd| p50 ${roofs.p50?.toFixed(2)} m, p90 ${roofs.p90?.toFixed(2)} m`);
  await shot('campus_CITY_EAST_3d');
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await idle();
  check('CITY_EAST flat: terrain off, plain building heights', await ev(`!campusnav.map.getTerrain()
    && !JSON.stringify(campusnav.map.getPaintProperty('campus-bldg-3d', 'fill-extrusion-height')).includes('roof_ahd')`));

  // ---------- Phase 2d: every campus: deep link, min zoom, clamp at four edges, coarse tiles, selector, data modes ----------
  const CS = campusJson.campuses.filter((c) => c.enabled);
  const near = (a, b, eps) => Math.abs(a - b) <= eps;
  const cam = () => ev(`(() => { const m = campusnav.map, c = m.getCenter(), k = m.getContainer();
    return { campus: campusnav.state.campus, zoom: m.getZoom(), min: m.getMinZoom(), lng: c.lng, lat: c.lat,
      w: k.clientWidth, h: k.clientHeight, sel: document.getElementById('campus').value, moving: m.isMoving() }; })()`);
  // basemap tiles behind sample points of the view (canvas grid, 0.5 px inset): missing in campus.pmtiles = the coarse
  // overview shows there. Tile zoom: floor(view zoom) clamped to the archive (11-15); also checked at 11 (any detail).
  const coarse = (n = 9) => ev(`(async () => {
    const m = campusnav.map, k = m.getContainer(), W = k.clientWidth, H = k.clientHeight;
    window.__campusPm ??= new pmtiles.PMTiles(new URL('data/basemap/campus.pmtiles', location.href).href);
    window.__tileHas ??= new Map();
    const has = async (z, lng, lat) => { const s = Math.sin(lat * Math.PI / 180), N = 2 ** z;
      const x = Math.floor((lng + 180) / 360 * N), y = Math.floor((0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * N);
      const key = z + '/' + x + '/' + y;
      if (!__tileHas.has(key)) __tileHas.set(key, !!(await __campusPm.getZxy(z, x, y)));
      return __tileHas.get(key); };
    const z = Math.min(15, Math.max(11, Math.floor(m.getZoom())));
    let total = 0, missZ = 0, miss11 = 0; const where = [];
    for (let i = 0; i < ${n}; i++) for (let j = 0; j < ${n}; j++) {
      const ll = m.unproject([0.5 + (W - 1) * i / (${n} - 1), 0.5 + (H - 1) * j / (${n} - 1)]);
      total++;
      if (!(await has(z, ll.lng, ll.lat))) { missZ++; if (where.length < 2) where.push(ll.lng.toFixed(4) + ',' + ll.lat.toFixed(4)); }
      if (!(await has(11, ll.lng, ll.lat))) miss11++;
    }
    return { z, total, missZ, miss11, where }; })()`);
  const EDGES = [['north', 0, 1, 0], ['east', 1, 0, 90], ['south', 0, -1, 180], ['west', -1, 0, 270]];
  const EXTRA = JSON.parse(readFileSync(new URL('../data/campuses.json', import.meta.url), 'utf8')).min_zoom_extra_levels;
  const VIEWS = [[2560, 1440, false], [1920, 1080, false], [390, 844, true]];
  const pitchNotes = [];
  let pitchMiss11 = 0;
  for (const c of CS) {
    const [w, s, e, n] = c.bbox, [cx, cy] = bboxCentre(c.bbox);
    // deep link: campus, selector; a campus other than the pilot opens whole at its min zoom
    await open(`?campus=${c.id}`);
    let v = await cam();
    const zMin = minZoomFor(c.aoi_bbox, v.w, v.h, EXTRA), zStart = Math.max(zMin, fitZoomFor(c.aoi_bbox, v.w, v.h) - START_MARGIN);
    check(`${c.id}: deep link ?campus= opens it (selector, ${c.pilot ? 'P start view' : 'whole campus: fit zoom - 0.25'})`, v.campus === c.id && v.sel === c.id
      && near(v.min, zMin, 0.005) && (c.pilot ? v.zoom > 17 : near(v.zoom, zStart, 0.01)), `zoom ${v.zoom.toFixed(2)}, min ${v.min.toFixed(2)}`);
    // min zoom enforced
    await ev(`void campusnav.map.jumpTo({ center: [${cx}, ${cy}], zoom: 0, pitch: 0, bearing: 0 })`);
    v = await cam();
    check(`${c.id}: min zoom enforced (${v.w} x ${v.h}: ${zMin.toFixed(2)})`, near(v.zoom, zMin, 0.005), v.zoom.toFixed(3));
    // centre clamp at the four edges (from 1 deg outside)
    const clamped = [];
    for (const [name, dx, dy] of EDGES) {
      await ev(`void campusnav.map.jumpTo({ center: [${cx + dx}, ${cy + dy}], zoom: 17 })`);
      v = await cam();
      const ok = dx ? near(v.lng, dx > 0 ? e : w, 1e-7) && near(v.lat, cy, 1e-7) : near(v.lat, dy > 0 ? n : s, 1e-7) && near(v.lng, cx, 1e-7);
      if (!ok) clamped.push(`${name}: ${v.lng.toFixed(6)},${v.lat.toFixed(6)}`);
    }
    check(`${c.id}: centre clamped to the campus outer boundary at N / E / S / W`, !clamped.length, clamped.join('; '));
    // coarse tiles at min zoom: centre and four edges; pitch 0 (must be none) and pitch 50 looking outwards (reported)
    const bad = [];
    for (const [vw, vh, mobile] of VIEWS) {
      await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: 1, mobile });
      // wait until the map has taken the new size (and its min zoom with it) before measuring: up to 5 s
      for (let k = 0; k < 20; k++) {
        await sleep(250);
        if (await ev(`window.innerWidth === ${vw} && campusnav.map.getCanvas().clientWidth === campusnav.map.getContainer().clientWidth`)) break;
      }
      await sleep(250);
      for (const [name, dx, dy, bearing] of [['centre', 0, 0, 0], ...EDGES]) {
        await ev(`void campusnav.map.jumpTo({ center: [${cx + dx}, ${cy + dy}], zoom: 0, pitch: 0, bearing: 0 })`);
        const r0 = await coarse();
        if (r0.missZ) bad.push(`${vw}x${vh} ${name}: ${r0.missZ}/${r0.total} at z${r0.z} (${r0.where.join(' ')})`);
        await ev(`void (campusnav.map.setMaxPitch(75), campusnav.map.jumpTo({ pitch: 50, bearing: ${bearing} }))`); // the view a 3D user gets (2D: maxPitch 0)
        const r50 = await coarse();
        pitchMiss11 += r50.miss11;
        if (r50.missZ || r50.miss11) pitchNotes.push(`${c.id} ${vw}x${vh} ${name} (bearing ${bearing}): ${r50.missZ}/${r50.total} at z${r50.z}, ${r50.miss11} at z11`);
      }
    }
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(250);
    check(`${c.id}: no coarse basemap tiles in view at min zoom, pitch 0 (2560 x 1440, 1920 x 1080, 390 x 844; centre + 4 edges)`,
      !bad.length, bad.slice(0, 2).join('; '));
  }
  notes.push(pitchNotes.length
    ? `NOTE  pitch 50 at min zoom, looking outwards at the edges: z15 tile missing at the top in ${pitchNotes.length} of ${CS.length * 15} views, sample points without any campus tile (z11): ${pitchMiss11}; first: ${pitchNotes.slice(0, 3).join(' | ')}`
    : `NOTE  pitch 50 at min zoom, looking outwards at the edges: no coarse overview in view (${CS.length * 15} views)`);

  // ---------- Phase 2g: min zoom = fit zoom (visible area) - 2; City East fits with room; hillshade fade ----------
  {
    const ce = CS.find((c) => c.id === 'CITY_EAST');
    for (const [vw, vh] of [[1920, 1080], [1280, 800], [390, 844]]) {
      await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: 1, mobile: vw <= 700 });
      await open('?campus=CITY_EAST');
      const [aw, ah] = visibleArea(vw, vh), left = vw <= 600 ? 0 : vw - aw;
      const corners = (await ev(`(() => { const m = campusnav.map, b = ${JSON.stringify(ce.aoi_bbox)};
        return [[b[0], b[1]], [b[0], b[3]], [b[2], b[1]], [b[2], b[3]]].map((p) => { const q = m.project(p); return [q.x, q.y]; }); })()`));
      const inside = (m) => corners.every(([x, y]) => x >= left + m && x <= left + aw - m && y >= m && y <= ah - m);
      check(`CITY_EAST ${vw} x ${vh}: opens with the whole campus in the visible map area`, inside(0),
        corners.map((p) => p.map(Math.round).join(',')).join(' '));
      await ev(`void campusnav.map.jumpTo({ zoom: 0 })`);
      await idle(); await sleep(300);
      const z = await ev('campusnav.map.getZoom()'), zf = fitZoomFor(ce.aoi_bbox, vw, vh);
      const c2 = await ev(`(() => { const m = campusnav.map, b = ${JSON.stringify(ce.aoi_bbox)};
        return [[b[0], b[1]], [b[2], b[3]]].map((p) => { const q = m.project(p); return [q.x, q.y]; }); })()`);
      const [[x0, y1], [x1, y0]] = c2, w = x1 - x0, h = y1 - y0;
      check(`CITY_EAST ${vw} x ${vh}: min zoom ${z.toFixed(2)} = fit ${zf.toFixed(2)} - 2; campus a quarter of the visible area, room around it`,
        near(z, zf - EXTRA, 0.01) && (Math.abs(w - aw / 4) < 2 || Math.abs(h - ah / 4) < 2) && w <= aw / 4 + 2 && h <= ah / 4 + 2,
        `campus ${Math.round(w)} x ${Math.round(h)} px of ${Math.round(aw)} x ${Math.round(ah)}`);
      if (vw === 1920) await shot('p2g_city_east_min_zoom');
      if (vw === 390) await shot('p2g_city_east_min_zoom_390');
      const hs = await ev(`JSON.stringify(campusnav.map.getPaintProperty('hillshade', 'hillshade-exaggeration'))`);
      check(`CITY_EAST ${vw} x ${vh}: hillshade fades out below the fit zoom`, hs === JSON.stringify(['interpolate', ['linear'], ['zoom'], zf - 1, 0, zf, 0.35])
        || (() => { const a = JSON.parse(hs); return a[0] === 'interpolate' && near(a[3], zf - 1, 1e-6) && a[4] === 0 && near(a[5], zf, 1e-6) && a[6] === 0.35; })(), hs);
    }
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(250);
  }

  // selector: fly from the default to every campus (relaxed limits while flying, the campus's limits on arrival,
  // remembered across reloads); then Roseworthy -> Waite, the farthest pair
  const select = (id) => ev(`(() => { const s = document.getElementById('campus'); s.value = '${id}'; s.dispatchEvent(new Event('change')); })()`);
  const flight = async (id) => {
    await select(id);
    await sleep(120);
    const mid = await cam();
    await idle(); await sleep(200);
    const v2 = await cam();
    const bb = CS.find((c) => c.id === id).aoi_bbox;
    const zMin = minZoomFor(bb, v2.w, v2.h, EXTRA), zStart = Math.max(zMin, fitZoomFor(bb, v2.w, v2.h) - START_MARGIN);
    return { mid, v2, zMin, zStart };
  };
  await open('?from=P1-10&to=P2-28');
  for (const c of CS.filter((x) => !x.pilot)) {
    const { mid, v2, zMin, zStart } = await flight(c.id);
    const url = await ev(`new URLSearchParams(location.search).get('campus')`);
    check(`selector -> ${c.id}: relaxed while flying, limits on arrival, URL, From / To cleared`,
      mid.moving && near(mid.min, 10, 1e-9) && v2.campus === c.id && near(v2.min, zMin, 0.005) && near(v2.zoom, zStart, 0.01)
      && url === c.id && await ev(`!campusnav.state.from && !campusnav.state.to && !new URLSearchParams(location.search).has('from')`),
      `mid-flight min ${mid.min.toFixed(2)} moving ${mid.moving}; arrival zoom ${v2.zoom.toFixed(2)} / ${zStart.toFixed(2)}, `
      + `min ${v2.min.toFixed(3)} / ${zMin.toFixed(3)}, campus ${v2.campus}, url ${url}`);
  }
  await open('', { keep: true });
  check('last campus remembered across reloads (localStorage)', await ev(`campusnav.state.campus`) === CS.filter((x) => !x.pilot).at(-1).id);
  await open('?campus=ROSEWORTHY');
  const far = await flight('WAITE');
  check('fly ROSEWORTHY -> WAITE (farthest pair): relaxed during, WAITE limits on arrival', far.mid.moving && near(far.mid.min, 10, 1e-9)
    && far.v2.campus === 'WAITE' && near(far.v2.min, far.zMin, 0.005) && far.v2.lat > CS.find((c) => c.id === 'WAITE').bbox[1] - 1e-7,
    `arrival ${far.v2.lng.toFixed(4)},${far.v2.lat.toFixed(4)} z${far.v2.zoom.toFixed(2)}`);
  await open('?campus=WAITE');
  check('room link beats ?campus= and the remembered campus: Mawson Lakes', await (async () => {
    await open('?campus=WAITE&from=P1-10', { keep: true });
    return ev(`campusnav.state.campus === 'MAWSON_LAKES' && campusnav.state.from?.id === 'L1-P1-10'`); })());

  // data modes per campus: full (local file) -> public (buildings.geojson 404) -> none (both 404)
  await send('Fetch.enable', { patterns: bFetch });
  for (const c of CS) {
    const dir = `/data/campus/${c.id}/`;
    const modes = [];
    for (const [mode, blocked] of [['full', []], ['public', ['buildings.geojson']], ['none', ['buildings.geojson', 'buildings_public.geojson']]]) {
      overrides.clear();
      for (const f of blocked) overrides.set(dir + f, 404);
      await open(`?campus=${c.id}`);
      await waitFor(`!!campusnav.state.campusData`, 60000).catch(() => {}); // City West: all indoor files load first
      const got = await ev(`campusnav.state.campusData?.buildings`);
      // wait for the building source to load (setData is async; counting too early gave 0 once): up to 10 s
      let n = 0;
      for (let k = 0; k < 40; k++) {
        n = await ev(`campusnav.map.isSourceLoaded('campus-bldg') ? campusnav.map.querySourceFeatures('campus-bldg').length : -1`);
        if (mode === 'none' ? n === 0 : n > 0) break;
        await sleep(250);
      }
      const pub = mode === 'public' ? await ev(`(() => { const f = campusnav.map.querySourceFeatures('campus-bldg');
        return f.every((x) => 'src_id' in x.properties && !('bldg_no' in x.properties)); })()`) : true;
      // full: the local file; where it is absent (published checkout) public is the fallback
      const want = mode === 'full' ? ['full', 'public'] : [mode];
      modes.push({ mode, got, n, ok: want.includes(got) && (mode === 'none' ? n === 0 : n > 0) && pub });
    }
    check(`${c.id}: building data modes full / public / none`, modes.every((m) => m.ok), modes.map((m) => `${m.mode}->${m.got} (${m.n})`).join(', '));
  }
  overrides.clear();
  await send('Fetch.disable');
  check('no external requests (page and workers)', external.size === 0, [...external].slice(0, 3).join(', '));

  const ms = await ev(`(async () => { const { loadGraph, route } = await import('./js/router.js');
    const g = loadGraph(await (await fetch('data/graph.json')).json()); const out = [];
    for (const [a, b, sf] of [['L1-P1-10','L2-P2-28',false], ['L1-P1-52','L3-P3-03',false], ['L1-P1-14','L2-P2-41',true], ['L1-P1-10','L3-P3-03',true]]) {
      const t0 = performance.now(); route(g, a, b, { stepFree: sf }); out.push(performance.now() - t0); }
    return out; })()`);
  check('fixture routes < 50 ms in the browser', ms.every((t) => t < 50), `${ms.map((t) => t.toFixed(2)).join(', ')} ms`);

  // Phase 2f helpers: screen point of a lng/lat, right click, profile state
  const screenAt = (lng, lat) => ev(`(() => { const p = campusnav.map.project([${lng}, ${lat}]), r = campusnav.map.getCanvas().getBoundingClientRect();
    return [r.left + p.x, r.top + p.y]; })()`);
  const rightClick = async ([x, y]) => {
    for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'right', clickCount: 1 });
    await sleep(400);
  };
  const profileState = () => ev(`(() => { const f = document.getElementById('profile'), svg = document.getElementById('profile-svg');
    const ys = [...svg.querySelectorAll('text')].slice(0, 3).map((t) => Number(t.textContent));
    return { shown: !f.hidden && svg.getBoundingClientRect().width > 0, segs: [...svg.querySelectorAll('polyline')].map((x) => x.classList[1]),
      totals: document.getElementById('profile-totals').textContent, range: Math.max(...ys) - Math.min(...ys),
      width: f.getBoundingClientRect().width, legend: document.getElementById('profile-legend').textContent }; })()`);
  const OUT_PT = [138.6205, -34.808]; // outdoors, east of P (route fixtures)

  // ---------- Phase 2f (desktop): choose on map, right-click menu, coordinate deep links, profile ----------
  await open('?to=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6195, -34.8092], zoom: 16.8 })`);
  await tilesReady();
  await ev(`document.getElementById('from-pick').click()`);
  const choosing = await ev(`campusnav.state.choosing === 'from' && campusnav.map.getLayoutProperty('walk-net', 'visibility') === 'visible'
    && /the map to set the start/.test(document.getElementById('message').textContent)`);
  await shot('p2f_choose_on_map_network');
  await click(await screenAt(...OUT_PT));
  await waitFor('campusnav.state.result?.found === true', 5000).catch(() => {});
  check('choose on map: network shown while choosing, click sets From (point), route to P1-10, URL from=lat,lng', choosing
    && await ev(`!campusnav.state.choosing && Array.isArray(campusnav.state.from?.at) && campusnav.state.result?.found === true
      && campusnav.state.result.levels.join() === '0,1' && /from=-34[.]80[0-9]+,138[.]62[0-9]+/.test(location.search)
      && campusnav.map.getLayoutProperty('walk-net', 'visibility') === 'none'`), await ev('location.search'));
  await shot('p2f_choose_on_map_route');
  await open('?to=P2-28');
  await ev(`((l) => { const s = document.querySelector('#floorsel .frow[data-code="' + campusnav.state.indoor.code + '"] select'); s.value = String(l); s.dispatchEvent(new Event('change', { bubbles: true })); })(1)`); // the deep link shows L2; the room is on L1
  await ev(`(async () => { const b = (await (await fetch('data/levels.json')).json()).bounds; campusnav.map.fitBounds(b, { duration: 0, maxZoom: 19 }); })()`);
  await tilesReady();
  const room110 = await ev(`(async () => (await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10'))()`);
  await ev(`document.getElementById('from-pick').click()`);
  await click(await screenAt(room110.lon, room110.lat));
  await waitFor('campusnav.state.result?.found === true', 5000).catch(() => {});
  check('choose on map inside P: the room under the point on the active floor (P1-10)', await ev(`campusnav.state.from?.id === 'L1-P1-10'`),
    await ev(`JSON.stringify(campusnav.state.from)`));
  await open('?from=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6190, -34.8085], zoom: 16.8 })`);
  await tilesReady();
  await rightClick(await screenAt(138.6175, -34.807));
  const menu = await ev(`[...document.querySelectorAll('.pmenu button')].map((b) => b.textContent).join(' | ')`);
  await shot('p2f_rightclick_menu');
  await ev(`document.querySelector('.pmenu .go')?.click()`);
  await waitFor('campusnav.state.result?.found === true', 5000).catch(() => {});
  check('right-click menu: "Route from here | Route to here"; to here -> route P1-10 -> point (L1 -> outside)',
    menu === 'Route from here | Route to here' && await ev(`Array.isArray(campusnav.state.to?.at) && campusnav.state.result?.levels.join() === '1,0'`),
    menu);
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28`);
  await sleep(500);
  let pr = await profileState();
  check('coordinate deep link ?from=lat,lng&to=P2-28: route outside -> L1 -> L2 with steps "Enter P Building"',
    await ev(`campusnav.state.result?.found === true && campusnav.state.result.levels.join() === '0,1,2'
      && [...document.querySelectorAll('#steps li')].some((l) => /Enter P Building/.test(l.textContent))`));
  check('route line: the outdoor run reaches the P entrance (connector drawn, no gap at the door)',
    await ev(`(async () => { const d = await campusnav.map.getSource('route').getData(), c = campusnav.state.result.coords;
      const out = d.features.filter((f) => f.properties.level === 0), l1 = c.filter((p) => p[2] === 1);
      return out.length === 1 && l1.some(([x, y]) => out[0].geometry.coordinates.some(([a, b]) => a === x && b === y)); })()`));
  check('profile: shown with outdoor / indoor / stairs segments, totals ↑ / ↓, y range >= 5 m',
    pr.shown && ['outdoor', 'indoor', 'stairs'].every((k) => pr.segs.includes(k)) && /↑ [\d.]+ m · ↓ [\d.]+ m/.test(pr.totals) && pr.range >= 4.99,
    `${pr.segs.join('/')}; ${pr.totals}; range ${pr.range}`);
  const box = await ev(`(() => { const r = document.getElementById('profile-svg').getBoundingClientRect(); return [r.left + r.width * 0.4, r.top + r.height / 2]; })()`);
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: box[0], y: box[1] });
  await sleep(400);
  check('profile hover: marker on the route line', await ev(`campusnav.map.querySourceFeatures('profile-pt').length === 1`));
  await shot('p2f_deeplink_profile');
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28&stepfree=1`);
  await sleep(500);
  pr = await profileState();
  check('step-free coordinate route: lift (vertical step in the profile), no stairs or steps', await ev(`campusnav.state.result?.found === true
    && campusnav.state.result.vertical.map((v) => v.via).join() === 'lift'
    && campusnav.state.result.pieces.every((p) => !campusnav.graph.isStair(p.kind))`) && pr.segs.includes('lift') && !pr.segs.includes('stairs'),
    pr.segs.join('/'));
  await shot('p2f_stepfree_profile');
  await open('?from=-34.8300,138.6000&to=P1-10');
  check('point > 50 m from any path: clear message, no route', await ev(`!campusnav.state.result
    && /No path within 50 m/.test(document.getElementById('message').textContent)`), await text('message'));
  await open('?from=P1-10');
  check('no route: profile hidden', await ev(`document.getElementById('profile').hidden && document.getElementById('route').hidden`));
  await open('?campus=WAITE');
  check('other campus (no outdoor routing): no Choose on map buttons', await ev(`document.getElementById('from-pick').hidden
    && document.getElementById('to-pick').hidden`));

  // ---------- Phase 2h (desktop): City East / West, point to point on their own walking networks (outdoor only) ----------
  // as on Pages: no local Kaurna files (404 for the indoor index)
  const noKaurna = async (on) => {
    if (on) { overrides.set(KAURNA_INDEX, 404); await send('Fetch.enable', { patterns: [{ urlPattern: '*indoor/index.json*', requestStage: 'Request' }] }); }
    else { overrides.delete(KAURNA_INDEX); await send('Fetch.disable'); }
  };
  await noKaurna(true);
  for (const cid of ['CITY_EAST', 'CITY_WEST']) {
    await open(`?campus=${cid}`);
    await waitFor(`!document.getElementById('from-pick').hidden`, 8000).catch(() => {});
    const ce = await ev(`(async () => ({ outdoorOnly: campusnav.graph.outdoor?.node0 === 0 && !Object.keys(campusnav.graph.rooms).length,
      from: document.getElementById('from-label').textContent, to: document.getElementById('to-label').textContent,
      net: (await campusnav.map.getSource('walk-net').getData()).features.length }))()`);
    check(`${cid}: Choose on map buttons, its own outdoor-only graph and network, hints without rooms`,
      ce.outdoorOnly && ce.net > 0 && ce.from === 'Choose on map or use my location' && ce.to === 'Choose on map', JSON.stringify(ce));
    // network nodes with a walk edge (not entrance-only) a third in from opposite corners of the campus box
    const cePts = await ev(`(async () => { const c = (await (await fetch('data/campuses.json')).json()).campuses.find((x) => x.id === '${cid}');
      const [w, s, e, n] = c.aoi_bbox, g = campusnav.graph;
      const walk = (i) => { for (let j = g.start[i]; j < g.start[i + 1]; j++) if (g.kind[j] === 'walk') return true; return false; };
      const near = (x, y) => { let b = 0, d = Infinity; for (let i = 0; i < g.n; i++) { if (!walk(i)) continue; const q = Math.hypot((g.lon[i] - x) * g.kx, (g.lat[i] - y) * g.ky); if (q < d) { d = q; b = i; } } return [g.lon[b], g.lat[b]]; };
      return [near(w + (e - w) / 3, s + (n - s) / 3), near(e - (e - w) / 3, n - (n - s) / 3)]; })()`);
    await ev(`void campusnav.map.fitBounds([${JSON.stringify(cePts[0])}, ${JSON.stringify(cePts[1])}], { padding: { top: 120, bottom: 120, left: 420, right: 120 }, duration: 0, maxZoom: 18 })`);
    await tilesReady();
    await ev(`document.getElementById('from-pick').click()`);
    const ceChoosing = await ev(`campusnav.state.choosing === 'from' && campusnav.map.getLayoutProperty('walk-net', 'visibility') === 'visible'`);
    await shot(`p2h_${cid}_choose_on_map`);
    await click(await screenAt(...cePts[0]));
    await ev(`document.getElementById('to-pick').click()`);
    await click(await screenAt(...cePts[1]));
    await waitFor('campusnav.state.result?.found === true', 5000).catch(() => {});
    const ceSteps = await ev(`[...document.querySelectorAll('#steps li')].map((l) => l.textContent).join(' | ')`);
    pr = await profileState();
    const apart = Math.hypot((cePts[1][0] - cePts[0][0]) * 91300, (cePts[1][1] - cePts[0][1]) * 111195); // m at -35 deg
    check(`${cid} choose on map: From and To points (${Math.round(apart)} m apart, >= 100), route outdoors only (level 0), URL campus + from + to`,
      ceChoosing && apart >= 100 && await ev(`Array.isArray(campusnav.state.from?.at) && Array.isArray(campusnav.state.to?.at)
        && campusnav.state.result?.found === true && campusnav.state.result.levels.join() === '0'
        && /campus=${cid}/.test(location.search) && /from=-34[.]9/.test(location.search) && /to=-34[.]9/.test(location.search)`),
      await ev('location.search'));
    check(`${cid} steps: outside walk only, no P Building or floor steps`, /^Start at .+ \| Walk about \d+ m outside/.test(ceSteps)
      && !/P Building|Take the|L\d/.test(ceSteps), ceSteps);
    check(`${cid} profile: outdoor (and steps) only, totals ↑ / ↓`, pr.shown && pr.segs.every((k) => k === 'outdoor' || k === 'stairs')
      && /↑ [\d.]+ m · ↓ [\d.]+ m/.test(pr.totals), `${pr.segs.join('/')}; ${pr.totals}`);
    await shot(`p2h_${cid}_route`);
    await ev(`document.getElementById('stepfree').click()`);
    await sleep(300);
    check(`${cid} step-free: route found without steps (or a clear message)`, await ev(`(() => { const r = campusnav.state.result;
      return r?.found ? r.pieces.every((p) => !campusnav.graph.isStair(p.kind))
        : /step-free|No path within/.test(document.getElementById('message').textContent); })()`));
    const ceUrl = await ev('location.search');
    const outcome = `JSON.stringify([campusnav.state.result?.found ?? null, Math.round(campusnav.state.result?.seconds ?? 0),
      document.getElementById('message').textContent])`;
    const ceBefore = await ev(outcome);
    await open(ceUrl);
    await waitFor('campusnav.state.result !== null || !document.getElementById("message").hidden', 8000).catch(() => {});
    check(`${cid} coordinate deep link (?campus=${cid}&from=lat,lng&to=lat,lng&stepfree=1): opens that campus, same outcome`,
      await ev(`campusnav.state.campus === '${cid}' && campusnav.state.stepFree === true && campusnav.state.result !== null`)
      && await ev(outcome) === ceBefore, `${ceUrl}; ${ceBefore}`);
    await rightClick(await screenAt(...cePts[0]));
    check(`${cid} right-click menu: Route from here | Route to here`,
      await ev(`[...document.querySelectorAll('.pmenu button')].map((b) => b.textContent).join(' | ')`) === 'Route from here | Route to here');
    await send('Browser.grantPermissions', { origin: ORIGIN, permissions: ['geolocation'] });
    await send('Emulation.setGeolocationOverride', { longitude: cePts[1][0], latitude: cePts[1][1], accuracy: 8 });
    await open(`?campus=${cid}`);
    await waitFor(`!document.getElementById('from-pick').hidden`, 8000).catch(() => {});
    await ev(`document.getElementById('locate').click()`);
    await waitFor(`/Starting from your location/.test(document.getElementById('message').textContent)`, 8000).catch(() => {});
    check(`${cid} Use my location: start at your position on its walking network`, await ev(`campusnav.state.from?.label === 'Your location'
      && /Starting from your location/.test(document.getElementById('message').textContent)`), await text('message'));
    await send('Emulation.clearGeolocationOverride');
  }
  await noKaurna(false);

  // ---------- Phase 3a slice 2a (desktop): Kaurna in the City West app, from local plan files (skipped without them) ----------
  if (KAURNA) {
    await open('?campus=CITY_WEST');
    await waitFor(`!document.getElementById('from-pick').hidden && campusnav.state.indoors.length > 0`, 8000).catch(() => {});
    const k = await ev(`(() => { const s = campusnav.state, g = campusnav.graph;
      return { entered: s.entered.length, indoor: s.indoor?.code ?? null, node0: g.outdoor?.node0, rooms: Object.keys(g.rooms).length,
        levels: s.indoors.find((i) => i.code === 'K')?.levels.join(), noteGone: !document.getElementById('note'),
        filter: JSON.stringify(campusnav.map.getFilter('rooms-fill')), rows: document.querySelectorAll('#floorsel .frow').length,
        to: document.getElementById('to-label').textContent,
        marked: (s.bldgData?.features ?? []).filter((f) => f.properties.has_indoor === 'K').length }; })()`);
    check('Kaurna: City West has its indoor buildings merged into the walking network (K floors L5-L2); nothing entered at the start (no indoor floors, no floor rows)',
      k.entered === 0 && k.indoor === null && k.node0 > 0 && k.rooms > 100 && k.levels === '5,4,3,2' && k.marked === 1
      && k.filter === '["==",["get","level"],-9999]' && k.rows === 0, JSON.stringify(k));
    check('Kaurna: no demo note on the page (removed everywhere); room hints', k.noteGone && /tap a room/.test(k.to), k.to);
    // 2026-12-14: Sports Science Hub (S, L2) found by its name and by its alias (OSM name)
    const sHits = [];
    for (const q of ['Sports Science Hub', 'South Australian Sports Institute']) {
      await ev(`(() => { document.getElementById('q').value = ${JSON.stringify(q)}; document.getElementById('q').dispatchEvent(new Event('input')); })()`);
      await sleep(200);
      sHits.push(await ev(`document.querySelectorAll('#results li').length`));
    }
    check('City West search: "Sports Science Hub" and its alias "South Australian Sports Institute" find the building; S indoor marked',
      sHits.every((n) => n > 0) && await ev(`campusnav.state.bldgData.features.some((x) => x.properties.has_indoor === 'S')`), JSON.stringify(sHits));
    await ev(`(() => { document.getElementById('q').value = ''; document.getElementById('q').dispatchEvent(new Event('input')); })()`);
    // 2026-12-14 feedback form: in-app dialog, Turnstile (stubbed) rendered on first open with sitekey / action, posts to the
    // Worker endpoint (fetch mocked), success / error messages, widget reset by id after each submit; no script loaded at start
    const fbStart = await ev(`!document.querySelector('script[src*="challenges.cloudflare.com"]')`);
    await ev(`(() => { window.__fb = { posts: [], resets: [], renders: 0, reply: { status: 201, body: { ok: true, issue: 42 } } };
      window.turnstile = { render: (el, o) => { window.__fb.renders++; window.__fb.opts = o; return 'w1'; },
        getResponse: (id) => id === 'w1' ? 'tok-' + (window.__fb.posts.length + 1) : '', reset: (id) => window.__fb.resets.push(id) };
      const of = window.fetch;
      window.fetch = (u, o) => /\\/feedback$/.test(String(u)) ? (window.__fb.posts.push({ url: String(u), body: JSON.parse(o.body) }),
        Promise.resolve(new Response(JSON.stringify(window.__fb.reply.body), { status: window.__fb.reply.status }))) : of(u, o);
      document.getElementById('fb-open').click(); })()`);
    await sleep(300);
    const fbOpen = await ev(`(() => { const d = document.getElementById('feedback'), t = document.getElementById('fb-turnstile');
      return { open: d.open, renders: window.__fb.renders, sitekey: t.dataset.sitekey, action: t.dataset.action, cls: t.classList.contains('cf-turnstile'),
        opts: window.__fb.opts, campus: document.getElementById('fb-campus').value, app: document.getElementById('fb-app').value,
        version: document.getElementById('fb-version').value, all: document.getElementById('fb-all').href }; })()`);
    await ev(`(() => { document.getElementById('fb-desc').value = 'ab'; document.getElementById('fb-send').click(); })()`);
    await sleep(200);
    const fbShort = await ev(`({ posts: window.__fb.posts.length, msg: document.getElementById('fb-status').textContent })`);
    await ev(`(() => { document.querySelector('#fb-form input[value=suggestion]').checked = true;
      document.getElementById('fb-desc').value = 'Lift route test feedback'; document.getElementById('fb-send').click(); })()`);
    await sleep(400);
    const fbOk = await ev(`({ p: window.__fb.posts[0], resets: window.__fb.resets.slice(), msg: document.getElementById('fb-status').textContent,
      cls: document.getElementById('fb-status').className, cleared: document.getElementById('fb-desc').value === '' })`);
    await ev(`(() => { window.__fb.reply = { status: 429, body: { ok: false, error: 'Too many submissions. Please try again in an hour.' } };
      document.getElementById('fb-desc').value = 'Second feedback'; document.getElementById('fb-send').click(); })()`);
    await sleep(400);
    const fbErr = await ev(`({ n: window.__fb.posts.length, tok: window.__fb.posts[1]?.body['cf-turnstile-response'], resets: window.__fb.resets.length,
      msg: document.getElementById('fb-status').textContent, cls: document.getElementById('fb-status').className })`);
    await ev(`(() => { document.getElementById('fb-close').click(); document.getElementById('fb-open').click(); })()`);
    await sleep(200);
    const fbAgain = await ev(`({ renders: window.__fb.renders, open: document.getElementById('feedback').open })`);
    await ev(`document.getElementById('fb-close').click()`);
    check('feedback form: opens in-app, Turnstile rendered once (page sitekey; local run renders the test sitekey; action campusnav_feedback), hidden campus / app link (view, no level / enter at the start) / version, View all feedback link, no Turnstile script at start',
      fbStart && fbOpen.open && fbOpen.renders === 1 && fbOpen.cls && fbOpen.sitekey === '0x4AAAAAAGu02BjZLow6LsqT' && fbOpen.action === 'campusnav_feedback'
        && fbOpen.opts?.sitekey === '1x00000000000000000000AA' && fbOpen.opts?.action === 'campusnav_feedback' && fbOpen.campus.startsWith('Adelaide City Campus West')
        && /[?&]at=/.test(fbOpen.app) && !/[?&]level=/.test(fbOpen.app) && !/[?&]enter=/.test(fbOpen.app) && !!fbOpen.version && fbOpen.all === 'https://stefapete.github.io/campusnav-feedback/'
        && fbAgain.renders === 1 && fbAgain.open, JSON.stringify({ fbStart, fbOpen, fbAgain }));
    check('feedback form: too-short description not sent; submit posts type / description / token / campus / app link / version to the Worker, success message, widget reset by id',
      fbShort.posts === 0 && /5 to 4000/.test(fbShort.msg) && fbOk.p?.url.endsWith('/feedback') && fbOk.p.body.type === 'suggestion'
        && fbOk.p.body.description === 'Lift route test feedback' && fbOk.p.body['cf-turnstile-response'] === 'tok-1' && fbOk.p.body.campus && fbOk.p.body.app_state
        && fbOk.p.body.version && /#42/.test(fbOk.msg) && /ok/.test(fbOk.cls) && fbOk.cleared && fbOk.resets.join() === 'w1', JSON.stringify({ fbShort, fbOk }));
    check('feedback form: Worker error (429) shown, fresh token per submit, widget reset again',
      fbErr.n === 2 && fbErr.tok === 'tok-2' && fbErr.resets === 2 && /Too many/.test(fbErr.msg) && /err/.test(fbErr.cls), JSON.stringify(fbErr));
    // building popup and Enter building
    await ev(`(() => { const f = campusnav.state.bldgData.features.find((x) => x.properties.has_indoor === 'K');
      const b = campusnav.state.buildings.find((x) => x.props === f.properties); document.getElementById('q').value = b.code || b.name;
      document.getElementById('q').dispatchEvent(new Event('input')); })()`);
    const kSearchB = await ev(`[...(document.querySelector('#results li')?.children ?? [])].map((c) => c.textContent.trim()).join(' ')`);
    await ev(`document.querySelector('#results li[data-i="0"]').click()`);
    await sleep(1200);
    await tilesReady().catch(() => {});
    const kv = await ev(`(() => { const rail = [...document.querySelectorAll('#floorsel .frow')].map((r) => r.dataset.code + ' '
        + [...r.querySelectorAll('option')].map((o) => 'L' + o.value).join()).join('|');
      return { zoom: campusnav.map.getZoom(), rail, railShown: !document.getElementById('floorsel').hidden,
        rooms: campusnav.map.queryRenderedFeatures({ layers: ['rooms-fill'] }).length,
        walls: campusnav.map.queryRenderedFeatures({ layers: ['walls-flat'] }).length }; })()`);
    check('Kaurna: building search "K" (public data: its name) -> Enter building: building view, one floor row "K" with its floors L5-L2, its rooms and walls drawn',
      /^(K |Kaurna)/.test(kSearchB.trim()) && kv.zoom >= 17.5 && kv.railShown && kv.rail === 'K L5,L4,L3,L2' && kv.rooms > 10 && kv.walls > 0,
      `${kSearchB}; ${JSON.stringify(kv)}`);
    await shot('p3a_kaurna_building_view');
    // 2026-12-09 fixes: Enter building from a popup enters THAT building; the floor rail and the floors drawn follow
    // each building (own floors; the other buildings their ground floor where they lack the selected one)
    const bldgClick = (code) => ev(`(() => { const m = campusnav.map;
      const f = campusnav.state.bldgData.features.find((x) => x.properties.has_indoor === '${code}'); if (!f) return null;
      const g = f.geometry, ring = (g.type === 'Polygon' ? g.coordinates : g.coordinates[0])[0];
      const c = ring.reduce((a, q) => [a[0] + q[0] / ring.length, a[1] + q[1] / ring.length], [0, 0]);
      m.jumpTo({ center: c, zoom: 17 }); const p = m.project(c); return [p.x, p.y]; })()`);
    // a point on the building itself (the vertex mean of a concave footprint can fall outside it): after the tiles
    const bldgPick = (code) => ev(`(() => { const m = campusnav.map;
      const f = campusnav.state.bldgData.features.find((x) => x.properties.has_indoor === '${code}'); if (!f) return null;
      const g = f.geometry, ring = (g.type === 'Polygon' ? g.coordinates : g.coordinates[0])[0];
      const c = ring.reduce((a, q) => [a[0] + q[0] / ring.length, a[1] + q[1] / ring.length], [0, 0]);
      for (const k of [c, ...ring.map((q) => [(c[0] + q[0]) / 2, (c[1] + q[1]) / 2])]) {
        const p = m.project(k);
        if (m.queryRenderedFeatures([p.x, p.y]).some((x) => x.properties.has_indoor === '${code}')) return [p.x, p.y]; }
      const p = m.project(c); return [p.x, p.y]; })()`);
    // 2026-12-09 redesign: the rail offers the campus's floors (L8-L1, DB reaches L8); Enter opens the building's lowest floor
    for (const [code, range, lowest] of [['DP', 'L1–L2', 1], ['L', 'L1', 1], ['LB', 'L1–L2', 1], ['JS', 'L1–L2, L4–L7', 1], ['DB', 'L3–L8', 3], ['K', 'L2–L5', 2]]) {
      await ev(`void campusnav.map.setPadding({ top: 0, right: 0, bottom: 0, left: 0 })`);
      await bldgClick(code);
      await tilesReady().catch(() => {});
      const pt = await bldgPick(code);
      if (pt) await click(pt);
      const pop = await ev(`document.querySelector('.bcard .floors')?.textContent ?? ''`);
      await ev(`document.querySelector('.bcard .enter')?.click()`);
      await sleep(1200); await tilesReady().catch(() => {});
      const st = await ev(`(() => { const s = campusnav.state, b = s.indoor?.bounds, c = campusnav.visibleCentre();
        const inB = b && c.lng >= b[0][0] - 1e-4 && c.lng <= b[1][0] + 1e-4 && c.lat >= b[0][1] - 1e-4 && c.lat <= b[1][1] + 1e-4;
        const row = document.querySelector('#floorsel .frow[data-code="${code}"]'), q = campusnav.map.queryRenderedFeatures({ layers: ['rooms-fill'] });
        return { indoor: s.indoor?.code, inB, rail: row ? [...row.querySelectorAll('option')].map((o) => 'L' + o.value).join() : null,
          own: s.indoors.find((i) => i.code === '${code}').levels.map((l) => 'L' + l).join(), entered: s.entered.map((e) => e.ind.code).join(),
          level: s.level, rooms: q.filter((f) => f.properties.bldg === '${code}').length,
          others: q.filter((f) => !s.entered.some((e) => e.ind.code === f.properties.bldg)).length }; })()`);
      check(`popup Enter building ${code}: enters ${code}, its floor row lists only its floors, its lowest floor L${lowest}, its rooms drawn (none of a building not entered); popup ${range}`,
        st.indoor === code && st.inB && st.rail === st.own && st.others === 0 && st.rooms > 0 && st.level === lowest && pop.endsWith(range), `${pop}; ${JSON.stringify(st)}`);
    }
    // 2026-12-14 --autofix: a building with > 10 % low-confidence fixes says "Approximate indoor map" in its popup; DB does not
    {
      const approx = await ev(`campusnav.state.indoors.filter((i) => i.approximate).map((i) => i.code)`);
      const note = async (code) => {
        await ev(`void campusnav.map.setPadding({ top: 0, right: 0, bottom: 0, left: 0 })`);
        await bldgClick(code); await tilesReady().catch(() => {});
        const pt = await bldgPick(code); if (pt) await click(pt);
        return ev(`(() => { const c = document.querySelector('.bcard'); return c ? (c.querySelector('.approx')?.textContent ?? '-') : null; })()`);
      };
      const nDB = await note('DB');
      const nA = approx.length ? await note(approx[0]) : 'none published';
      check(`popup note: approximate indoor building (${approx.join() || 'none published'}) says "Approximate indoor map", DB has none`,
        nDB === '-' && (approx.length ? nA === 'Approximate indoor map' : true), `DB ${nDB}; ${approx[0] ?? '-'} ${nA}`);
      await ev(`document.querySelector('.maplibregl-popup-close-button')?.click()`);
    }
    await ev(`void campusnav.map.setPadding({ top: 0, right: 0, bottom: 0, left: 0 })`);
    // 2026-12-15 entered buildings (replace the campus-wide floor and the dark "no such floor" footprints), at 1280 x 800 and 375 x 667
    const panTo = (code, z = 18) => ev(`(() => { const b = campusnav.state.indoors.find((i) => i.code === '${code}').bounds, m = campusnav.map;
      const c = [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2]; m.jumpTo({ center: c, zoom: ${z}, pitch: m.getPitch() });
      const v = campusnav.visibleCentre(); m.jumpTo({ center: [2 * c[0] - v.lng, 2 * c[1] - v.lat] }); })()`);
    const ent = () => ev(`(() => { const s = campusnav.state, m = campusnav.map, q = (l) => m.queryRenderedFeatures({ layers: [l] });
      const rows = [...document.querySelectorAll('#floorsel .frow')], t = document.getElementById('toast');
      const codes = s.entered.map((e) => e.ind.code), labs = [...document.querySelectorAll('.maplibregl-marker.label')].map((e) => e.textContent);
      return { entered: s.entered.map((e) => e.ind.code + ':L' + e.level).join(), rows: rows.map((r) => r.dataset.code + ':L' + r.querySelector('select').value).join(),
        opts: Object.fromEntries(rows.map((r) => [r.dataset.code, [...r.querySelectorAll('option')].map((o) => o.value).join()])),
        own: Object.fromEntries(s.entered.map((e) => [e.ind.code, e.ind.levels.join()])),
        lvBy: [...new Set(['rooms-fill', 'walls-flat'].flatMap(q).map((f) => (f.properties.bldg ?? 'P') + ':L' + f.properties.level))].sort().join(),
        out: [...new Set(q('campus-bldg-indoor-out').map((f) => f.properties.has_indoor))].sort().join(),
        labels: labs.length, labelsOk: labs.every((x) => codes.some((c) => x.startsWith(c))),
        toast: t.hidden ? '' : t.textContent, shown: !document.getElementById('floorsel').hidden, url: new URLSearchParams(location.search).get('enter') }; })()`);
    const enterBy = async (code) => { // building search by its indoor name -> enters it
      await ev(`(() => { const q = document.getElementById('q'); q.value = campusnav.state.indoors.find((i) => i.code === '${code}').name;
        q.dispatchEvent(new Event('input')); document.querySelector('#results li.bldg')?.click(); })()`);
      await sleep(1000); await tilesReady().catch(() => {});
    };
    const rowSet = (code, l) => ev(`void ((l) => { const s = document.querySelector('#floorsel .frow[data-code="${code}"] select');
      s.value = String(l); s.dispatchEvent(new Event('change', { bubbles: true })); })(${l})`);
    // floors drawn in view: this one, and nothing but the entered floors (JS and DB are neighbours)
    const only = (lvBy, want) => lvBy.split(',').includes(want) && lvBy.split(',').every((x) => ['JS:L4', 'DB:L6'].includes(x));
    const settle = async () => { await sleep(500); await tilesReady().catch(() => {}); };
    for (const [vw, vh, mob] of [[1280, 800, false], [375, 667, true]]) {
      const tag = `${vw} x ${vh}`;
      await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: 1, mobile: mob });
      await open('?campus=CITY_WEST');
      await waitFor('campusnav.state.indoors.length > 0', 8000).catch(() => {});
      await panTo('JS'); await settle();
      const e0 = await ent();
      await ev(`document.getElementById('tilt').click()`); await sleep(900); await panTo('JS', 19); await settle();
      const e0t = await ev(`(() => { const m = campusnav.map; return ['rooms-fill', 'walls-flat', 'rooms-3d', 'walls-3d', 'walls-3d-other']
        .map((l) => m.queryRenderedFeatures({ layers: [l] }).length).join(); })()`);
      await ev(`document.getElementById('tilt').click()`); await sleep(900);
      check(`entered ${tag}: nothing entered -> no indoor floors (2D, 3D at z19), no floor rows, JS as an extrusion; modelled popups kept`,
        e0.entered === '' && e0.lvBy === '' && e0t === '0,0,0,0,0' && e0.rows === '' && !e0.shown && /JS/.test(e0.out) && e0.labels === 0,
        `${JSON.stringify(e0)}; 3D ${e0t}`);
      await enterBy('JS'); await panTo('JS'); await settle();
      const e1 = await ent();
      check(`entered ${tag}: enter JS -> JS floors only (L1), one row "JS" whose dropdown lists only JS's floors; room labels of JS only`,
        e1.entered === 'JS:L1' && e1.rows === 'JS:L1' && e1.opts.JS === e1.own.JS && e1.lvBy === 'JS:L1' && e1.shown && e1.labelsOk
        && e1.url === 'JS:L1', JSON.stringify(e1));
      if (!mob) await shot('entered_js');
      await enterBy('DB');
      await rowSet('DB', 6); await rowSet('JS', 4);
      await panTo('JS'); await settle();
      const e2a = await ent();
      await panTo('DB'); await settle();
      const e2 = await ent();
      check(`entered ${tag}: enter DB -> two rows, a different floor each (JS L4 drawn at JS, DB L6 at DB, no other floor), each dropdown its own floors`,
        e2.entered === 'JS:L4,DB:L6' && e2.rows === 'JS:L4,DB:L6' && only(e2a.lvBy, 'JS:L4') && only(e2.lvBy, 'DB:L6') && e2.opts.DB === e2.own.DB
        && e2.opts.JS === e2.own.JS && e2.labelsOk && e2.url === 'JS:L4,DB:L6', JSON.stringify([e2a.lvBy, e2]));
      if (!mob) await shot('entered_js_db');
      await ev(`document.querySelector('#floorsel .frow[data-code="DB"] .up').click()`); await sleep(200);
      await ev(`document.querySelector('#floorsel .frow[data-code="DB"] .down').click()`); await ev(`document.querySelector('#floorsel .frow[data-code="DB"] .down').click()`);
      await sleep(200);
      const e2b = await ent();
      check(`entered ${tag}: up / down step that building's floors only (DB L6 -> L7 -> L5; JS stays L4)`, e2b.rows === 'JS:L4,DB:L5', JSON.stringify(e2b));
      // floor rows: top right below the 3D button, in the map area (phone: above the sheet), clear of the zoom controls, labelled, touch targets
      const lay = await ev(`(() => { const g = document.getElementById('floorsel').getBoundingClientRect(), rows = [...document.querySelectorAll('#floorsel .frow')];
        const t = document.getElementById('tilt').getBoundingClientRect(), z = document.querySelector('.maplibregl-ctrl-bottom-right').getBoundingClientRect();
        const lim = innerWidth <= 700 ? document.getElementById('panel').getBoundingClientRect().top : innerHeight;
        const ov = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
        const btn = rows.flatMap((r) => [...r.querySelectorAll('button, select')].map((x) => x.getBoundingClientRect()));
        return { below3d: g.top >= t.bottom + 4, inMap: g.bottom <= lim && g.right <= innerWidth && g.left >= 0, clear: !ov(g, z),
          stacked: rows.length === 2 && rows[1].getBoundingClientRect().top >= rows[0].getBoundingClientRect().bottom,
          a11y: rows.every((r) => /^Floor of /.test(r.querySelector('select').getAttribute('aria-label')) && /^Leave /.test(r.querySelector('.fx').getAttribute('aria-label'))),
          target: Math.round(Math.min(...btn.map((r) => Math.min(r.width, r.height)))) }; })()`);
      check(`entered ${tag}: rows below the 3D button, in the map area, clear of the zoom controls, stacked, labelled, touch targets ${mob ? '>= 44' : '>= 34'} px`,
        lay.below3d && lay.inMap && lay.clear && lay.stacked && lay.a11y && lay.target >= (mob ? 44 : 34), JSON.stringify(lay));
      if (mob) await shot('entered_rows_375');
      await enterBy('K'); await panTo('JS'); await settle();
      const e3 = await ent();
      check(`entered ${tag}: enter K (a third) -> JS (entered first) replaced, toast "Left Jeffrey Smart Building", JS floors gone`,
        e3.entered === 'DB:L5,K:L2' && e3.rows === 'DB:L5,K:L2' && /^Left Jeffrey Smart/.test(e3.toast) && !/JS/.test(e3.lvBy) && /JS/.test(e3.out),
        JSON.stringify(e3));
      await ev(`document.querySelector('#floorsel .frow[data-code="K"] .fx').click()`);
      await panTo('K'); await settle();
      const e4 = await ent();
      check(`entered ${tag}: x on K -> K floors gone, its row removed (DB stays)`, e4.entered === 'DB:L5' && e4.rows === 'DB:L5' && !/K:/.test(e4.lvBy)
        && /(^|,)K(,|$)/.test(e4.out), JSON.stringify(e4));
      // a route from a K room to a DB room enters both; its stair / lift step switches DB's dropdown; clearing keeps them entered
      await open('?campus=CITY_WEST&from=K2-08&to=DB5-11');
      await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
      const r0 = await ent();
      const stepLv = await ev(`(() => { const li = [...document.querySelectorAll('#steps li')].find((l) => /^Take the .* to L5/.test(l.textContent));
        li?.click(); return [Number(li?.dataset.level), li?.dataset.bldg]; })()`);
      await sleep(300);
      const r1 = await ent();
      await ev(`document.getElementById('from-clear').click()`); await ev(`document.getElementById('to-clear').click()`); await sleep(300);
      const r2 = await ent();
      check(`entered ${tag}: route K2-08 -> DB5-11 enters K and DB; the step "Take the .. to L5" switches DB's dropdown to L5; clearing keeps both`,
        /^K:L2,DB:L\d$/.test(r0.entered) && stepLv[0] === 5 && stepLv[1] === 'DB' && /DB:L5/.test(r1.rows) && r2.entered === r1.entered,
        JSON.stringify({ r0: r0.entered, stepLv, r1: r1.rows, r2: r2.entered }));
      // deep link
      await open('?campus=CITY_WEST&enter=JS:L4,DB:L6');
      await waitFor('campusnav.state.entered.length === 2', 8000).catch(() => {});
      await panTo('DB'); await settle();
      const d1 = await ent();
      check(`entered ${tag}: deep link ?enter=JS:L4,DB:L6 -> both entered at those floors (DB L6 drawn), URL kept`,
        d1.entered === 'JS:L4,DB:L6' && d1.rows === 'JS:L4,DB:L6' && only(d1.lvBy, 'DB:L6') && d1.url === 'JS:L4,DB:L6', JSON.stringify(d1));
    }
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(400);
    // old ?level= links: with a room, its building at that floor; without, ignored
    await open('?campus=CITY_WEST&to=K3-01&level=4');
    await waitFor('campusnav.state.entered.length > 0', 8000).catch(() => {});
    const lv1 = await ent();
    await open('?campus=CITY_WEST&level=4');
    await waitFor('campusnav.state.indoors.length > 0', 8000).catch(() => {});
    const lv2 = await ent();
    check('old ?level= links: with a room -> its building at that floor (K L4); without one -> ignored (nothing entered)',
      lv1.entered === 'K:L4' && lv2.entered === '', JSON.stringify([lv1.entered, lv2.entered]));
    // 2026-12-22 3D, round 15: buildings in the view corridor (in front, beside, behind) are flat, the others extruded; it follows the view; names of
    // other buildings over the floors are hidden; all back when the building is left or in 2D
    await open('?campus=CITY_WEST&enter=BH:L4');
    await waitFor('campusnav.state.entered.length > 0', 8000).catch(() => {});
    await ev(`document.getElementById('tilt').click()`); await sleep(900);
    const occAt = async (bearing) => {
      await ev(`(() => { const b = campusnav.state.entered[0].ind.bounds; campusnav.map.jumpTo({ center: [(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2],
        zoom: 18.1, pitch: 60, bearing: ${bearing} }); })()`);
      await sleep(1000); await tilesReady().catch(() => {}); await sleep(600);
      return ev(`(() => { const m = campusnav.map, ids = (l) => new Set(m.queryRenderedFeatures({ layers: l }).map((f) => f.properties.occ_id));
        const flat = campusnav.flatBuildings, up = ids(['campus-bldg-3d', 'campus-bldg-indoor-3d', 'campus-bldg-indoor-out-3d']), fl = ids(['campus-bldg-occ']);
        const hid = campusnav.hiddenLabels, labs = ids(['campus-bldg-label', 'campus-bldg-indoor-label-out']);
        const e = campusnav.state.entered[0], xy = e.ind.rooms.filter((r) => r.level === e.level).map((r) => m.project([r.lon, r.lat]));
        return { flat: flat.map((p) => p.has_indoor || p.osm_name || p.bldg_name || '?'), up: up.size, noneUp: flat.every((p) => !up.has(p.occ_id)),
          drawn: flat.some((p) => fl.has(p.occ_id)), hid: hid.map((p) => p.has_indoor ?? '').filter(Boolean), noneLab: hid.every((p) => !labs.has(p.occ_id)), labs: labs.size,
          rooms: xy.length }; })()`);
    };
    const oN = await occAt(-20), oS = await occAt(197), oW = await occAt(85);
    await shot('occluders_3d');
    const all = (o, ...c) => c.every((x) => o.flat.includes(x)), noBH = [oN, oS, oW].every((o) => !o.flat.includes('BH') && o.noneUp && o.noneLab && o.up > 0);
    check('3D, BH entered: every building in the view corridor is flat, in front and behind (N, Y, HH, H, CS seen from north and south; DP in front from the south, but further than 100 m behind from the north), others extruded; names over the floors hidden, others kept',
      all(oN, 'HH', 'N', 'Y', 'H', 'CS', 'DP') && all(oS, 'HH', 'N', 'Y', 'H', 'CS') && !oS.flat.includes('DP') && !oW.flat.includes('DP') && noBH && oN.drawn && oN.hid.includes('Y') && oN.labs > 0,
      JSON.stringify({ oN, oS, oW }));
    check('3D: the other floors\' faint walls are drawn after the selected floor (they do not cut holes into it)', await ev(`(() => {
      const o = campusnav.map.getStyle().layers.map((l) => l.id); return o.indexOf('walls-3d-other') > Math.max(o.indexOf('rooms-3d'), o.indexOf('route-3d')); })()`));
    await occAt(-20);
    await ev(`document.querySelector('#floorsel .fx').click()`); await sleep(1200);
    const oL = await ev(`[campusnav.flatBuildings.length, campusnav.hiddenLabels.length].join()`);
    await ev(`document.getElementById('tilt').click()`); await sleep(900);
    check('3D: leaving the building gives every building its height and name back; 2D has no such layer', oL === '0,0'
      && await ev(`campusnav.flatBuildings.length === 0 && campusnav.map.getLayoutProperty('campus-bldg-occ', 'visibility') === 'none'`), oL);
    // 2026-12-15 AU shown as "101 Currie" (index.json name, aliases "101 Currie Street" and "AU")
    const auHits = {};
    for (const q of ['101 Currie', '101 Currie Street', 'AU']) {
      auHits[q] = await ev(`(() => { const i = document.getElementById('q'); i.value = ${JSON.stringify(q)}; i.dispatchEvent(new Event('input'));
        const li = document.querySelector('#results li'); return li ? [li.className, li.innerText.replace(/\\s+/g, ' ').trim()] : null; })()`);
    }
    await ev(`(() => { const i = document.getElementById('q'); i.value = ''; i.dispatchEvent(new Event('input')); })()`);
    await bldgClick('AU'); await tilesReady().catch(() => {});
    { const pt = await bldgPick('AU'); if (pt) await click(pt); }
    const auPop = await ev(`document.querySelector('.bcard h3')?.textContent ?? null`);
    const auLabel = await ev(`campusnav.state.bldgData.features.find((f) => f.properties.has_indoor === 'AU')?.properties.indoor_name`);
    check('AU: search "101 Currie", "101 Currie Street" and "AU" find the building first; popup and map label show "101 Currie"',
      Object.values(auHits).every((h) => h?.[0] === 'bldg' && /101 Currie/.test(h[1])) && auPop === '101 Currie' && auLabel === '101 Currie',
      JSON.stringify({ auHits, auPop, auLabel }));
    await shot('au_101_currie_popup');
    await ev(`document.querySelector('.maplibregl-popup-close-button')?.click()`);
    await open('?campus=CITY_WEST');
    await waitFor('campusnav.state.indoors.length > 0', 8000).catch(() => {});
    // 2026-12-14 building labels by zoom (City West, densest): codes below the name zoom, full names above; no two placed
    // label boxes intersect (MapLibre collision grid: the boxes of the building label layers), at 1280 x 800 and 375 x 667
    const labelState = (z) => ev(`(async () => { const m = campusnav.map, c = m.getCenter();
      const ours = ['campus-bldg-label', 'campus-bldg-indoor-label', 'campus-bldg-indoor-label-out'];
      const pl = m.style.placement, g = pl.collisionIndex.grid, b = [];
      g.boxKeys.forEach((k, i) => { const q = pl.retainedQueryData[k.bucketInstanceId];
        const ids = q?.featureIndex?.bucketLayerIDs?.[q.bucketIndex] ?? [];
        if (ids.some((id) => ours.includes(id))) b.push(g.bboxes.slice(4 * i, 4 * i + 4)); });
      let hits = 0;
      for (let i = 0; i < b.length; i++) for (let j = i + 1; j < b.length; j++) {
        const [a0, a1, a2, a3] = b[i], [c0, c1, c2, c3] = b[j];
        if (a0 < c2 - 0.5 && c0 < a2 - 0.5 && a1 < c3 - 0.5 && c1 < a3 - 0.5) hits++; }
      const f = m.queryRenderedFeatures({ layers: ['campus-bldg-label'] });
      const txt = (x) => { try { const v = m.getLayer('campus-bldg-label').layout.get('text-field').evaluate({ type: 'Polygon', properties: x.properties }, {});
        return v?.sections ? v.sections.map((s) => s.text).join('') : String(v); } catch (e) { return '?' + e.message; } };
      const t = f.map((x) => [x.properties.bldg_no ?? '', x.properties.bldg_name ?? '', txt(x)]);
      return { z: Number(m.getZoom().toFixed(2)), boxes: b.length, hits, n: f.length,
        codes: t.filter(([c, , x]) => c && x === c).length, names: t.filter(([c, nm, x]) => nm && x === nm && nm !== c).length, sample: t.slice(0, 3) }; })()`);
    const cw = campusJson.campuses.find((c) => c.id === 'CITY_WEST');
    for (const [vw, vh, mob] of [[1280, 800, false], [375, 667, true]]) {
      await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: 1, mobile: mob });
      await sleep(400);
      const out = {};
      for (const z of [15, 16.5, 18]) { // z18: at a named building that has no indoor map (AHMS)
        await ev(`(() => { const m = campusnav.map, f = campusnav.state.bldgData.features.find((x) => x.properties.bldg_no === 'AHMS');
          const r = (f.geometry.type === 'Polygon' ? f.geometry.coordinates : f.geometry.coordinates[0])[0];
          const c = ${z} < 18 ? [${(cw.aoi_bbox[0] + cw.aoi_bbox[2]) / 2}, ${(cw.aoi_bbox[1] + cw.aoi_bbox[3]) / 2}]
            : r.reduce((a, p) => [a[0] + p[0] / r.length, a[1] + p[1] / r.length], [0, 0]);
          m.jumpTo({ center: c, zoom: ${z}, pitch: 0, bearing: 0 });
          if (innerWidth < 700) m.panBy([0, document.getElementById('panel').offsetHeight / 2], { duration: 0 }); })()`);
        await tilesReady(); await sleep(400);
        out[z] = await labelState(z);
      }
      check(`building labels City West ${vw} x ${vh}: no label boxes intersect at z15 / z16.5 / z18; codes at z15, names at z18`,
        [15, 16.5, 18].every((z) => out[z].hits === 0 && out[z].boxes > 0) && out[15].codes > 0 && out[15].names === 0 && out[18].names > 0,
        JSON.stringify(out));
    }
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(400);
    // room search (City West only) and floor change
    await ev(`(() => { const q = document.getElementById('q'); q.value = 'K4-19'; q.dispatchEvent(new Event('input')); })()`);
    const kHit = await ev(`[...(document.querySelector('#results li')?.children ?? [])].map((c) => c.textContent.trim()).join(' ')`);
    await ev(`document.querySelector('#results li[data-i="0"]').click()`);
    await sleep(1500);
    check('Kaurna: room search K4-19 -> L4 shown, its card', /^K4-19 .*L4$/.test(kHit) && await ev(`campusnav.state.level === 4
      && campusnav.state.selected === 'K4-19' && /K4-19/.test(document.querySelector('.maplibregl-popup .card h3')?.textContent ?? '')`), kHit);
    await ev(`(() => { const q = document.getElementById('q'); q.value = 'P1-10'; q.dispatchEvent(new Event('input')); })()`);
    check('Kaurna: search covers City West only (no P rooms)', await ev(`!document.querySelector('#results li[data-i]')
      || [...document.querySelectorAll('#results li[data-i]')].every((li) => !/^P1-10/.test(li.textContent.trim()))`));
    // publication rule (2026-12-09): tier-2 rooms (staff-only / service) are generic blocks: no room id or name,
    // drawn in the services / storage colour, not searchable (no search entries, a service name finds nothing); exception
    // (2026-12-17, regularise v2 spec): inferred rooms are generic blocks in the unassigned colour; their <id>_(n) is only the
    // index's map label (labels), not searchable
    const t2 = await ev(`(async () => { const all = []; for (const b of (await (await fetch('data/campus/CITY_WEST/indoor/index.json')).json()).buildings) {
      const f = (await (await fetch('data/campus/CITY_WEST/indoor/' + b.rooms)).json()).features.filter((x) => x.properties.tier === 2);
      all.push(...f.map((x) => x.properties)); } return { n: all.length,
      generic: all.every((p) => !p.room_id && !p.name && ['services', 'storage', 'unassigned'].includes(p.category)),
      searchable: campusnav.state.indoors.flatMap((i) => i.rooms).filter((r) => r.tier === 2).length }; })()`);
    const listed = async (q) => ev(`(async () => { const q = document.getElementById('q'); q.value = ${JSON.stringify(q)};
      q.dispatchEvent(new Event('input')); await new Promise((r) => setTimeout(r, 150));
      return [...document.querySelectorAll('#results li[data-i]')].map((li) => li.textContent.trim().split(/\\s+/)[0]); })()`);
    const riser = await listed('riser');
    check('City West tier rule: tier-2 rooms are generic blocks (no id / name, services / storage colour), not searchable',
      t2.n > 0 && t2.generic && t2.searchable === 0 && riser.every((x) => !/^[A-Z]+\d/.test(x)), `${JSON.stringify(t2)}; riser -> [${riser}]`);
    await ev(`(() => { const q = document.getElementById('q'); q.value = ''; q.dispatchEvent(new Event('input')); })()`);
    // through-room rule: a tier-1 pair whose shortest walk (seconds only) cuts through a small room (factor >= 5)
    // routes around it in the app when a corridor exists
    const thr = await ev(`(async () => { const { route } = await import('./js/router.js');
      const g = campusnav.graph, er = g.edgeRooms, fac = {};
      g.edges.forEach(([, , c, s], e) => { const r = er?.[e]; if (r && s > 0) fac[r] = Math.max(fac[r] ?? 1, c / s); });
      const g0 = { ...g, cost: g.seconds };
      const ids = campusnav.state.indoor.rooms.filter((r) => r.tier !== 2 && r.id in g.rooms).map((r) => r.id);
      const small = (r, a, b) => [...new Set(r.pieces.map((p) => er[p.edge]).filter((x) => x && x !== a && x !== b && fac[x] >= 5))];
      for (const a of ids) for (const b of ids) {
        if (a >= b) continue;
        const r0 = route(g0, a, b), via = r0.found ? small(r0, a, b) : [];
        if (!via.length) continue;
        const r1 = route(g, a, b);
        if (r1.found && !small(r1, a, b).length) return { a, b, via, s0: r0.seconds, s1: r1.seconds };
      }
      return null; })()`);
    if (thr) {
      await open(`?campus=CITY_WEST&from=${thr.a}&to=${thr.b}`);
      await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    }
    const thrApp = thr && await ev(`(() => { const r = campusnav.state.result, er = campusnav.graph.edgeRooms;
      return r?.found ? { via: [...new Set(r.pieces.map((p) => er[p.edge]).filter((x) => ${JSON.stringify(thr.via)}.includes(x)))],
        sec: r.seconds } : null; })()`);
    check('Kaurna through-room rule: a route whose shortest walk cuts through a small room goes round it by corridor in the app',
      thr && thrApp && thrApp.via.length === 0 && Math.abs(thrApp.sec - thr.s1) < 0.5 && thr.s1 >= thr.s0,
      JSON.stringify({ thr, thrApp }));
    if (thr) {
      await open('?campus=CITY_WEST');
      await waitFor(`!document.getElementById('from-pick').hidden && campusnav.state.indoors.length > 0`, 8000).catch(() => {});
    }
    // a route from outside (the walk point of the entry with steps) to a room on L4: deep link with ?campus=
    const kFrom = await ev(`(async () => { const kg = await (await fetch('data/campus/CITY_WEST/indoor/K_graph.json')).json();
      const l = kg.entrance_links.find((x) => !x.step_free) ?? kg.entrance_links[0]; return [l.walk_lat, l.walk_lon]; })()`);
    const kUrl = `?campus=CITY_WEST&from=${kFrom[0].toFixed(6)},${kFrom[1].toFixed(6)}&to=K4-19`;
    await open(kUrl);
    await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    const kSteps = await ev(`[...document.querySelectorAll('#steps li')].map((l) => l.textContent).join(' | ')`);
    pr = await profileState();
    check('Kaurna route (point outside -> K4-19): outside, L2 .. L4, enter Kaurna Building, stairs or lift, URL keeps campus and room',
      await ev(`campusnav.state.campus === 'CITY_WEST' && campusnav.state.result?.found === true
        && campusnav.state.result.levels[0] === 0 && campusnav.state.result.levels.at(-1) === 4
        && /campus=CITY_WEST/.test(location.search) && /to=K4-19/.test(location.search)`)
      && /Enter Kaurna Building \(L2/.test(kSteps) && /Take the (stairs|lift) from L\d+ to L4/.test(kSteps) && /Arrive at K4-19|to K4-19/.test(kSteps),
      kSteps);
    check('Kaurna profile: outdoor, indoor and stairs / lift, totals ↑ / ↓', pr.shown && pr.segs.includes('outdoor') && pr.segs.includes('indoor')
      && (pr.segs.includes('stairs') || pr.segs.includes('lift')) && /↑ [\d.]+ m · ↓ [\d.]+ m/.test(pr.totals), `${pr.segs.join('/')}; ${pr.totals}`);
    await shot('p3a_kaurna_route');
    await ev(`document.getElementById('stepfree').click()`);
    await sleep(400);
    const kSf = await ev(`(() => { const r = campusnav.state.result; return r?.found
      ? { found: true, noStairs: r.pieces.every((p) => !campusnav.graph.isStair(p.kind)), ramp: r.pieces.some((p) => p.kind === 'ramp'),
        lift: r.vertical.some((v) => v.type === 'lift'), steps: [...document.querySelectorAll('#steps li')].map((l) => l.textContent).join(' | ') }
      : { found: false, msg: document.getElementById('message').textContent }; })()`);
    const kPr = await profileState();
    check('Kaurna step-free (point outside -> K4-19): through the ramp K2-02A and a lift, no steps or stairs; steps name the ramp and lift',
      kSf.found && kSf.noStairs && kSf.ramp && kSf.lift && /Take the ramp up/.test(kSf.steps) && /Take the lift from L\d+ to L4/.test(kSf.steps),
      JSON.stringify(kSf));
    check('Kaurna step-free profile: ramp (sloped) and lift', kPr.shown && kPr.segs.includes('ramp') && kPr.segs.includes('lift')
      && /ramp/.test(kPr.legend), `${kPr.segs.join('/')}; ${kPr.legend}`);
    await shot('p3a_kaurna_stepfree');
    // Kaurna -> Jeffrey Smart: two buildings joined through the City West walking network, standard and step-free
    await open('?campus=CITY_WEST&from=K2-08&to=JS2-09A');
    await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    const kjs = async () => ev(`(() => { const r = campusnav.state.result; return r?.found
      ? { found: true, outdoor: r.levels.includes(0), noStairs: r.pieces.every((p) => !campusnav.graph.isStair(p.kind)),
        steps: [...document.querySelectorAll('#steps li')].map((l) => l.textContent).join(' | ') }
      : { found: false, msg: document.getElementById('message').textContent }; })()`);
    const kj = await kjs();
    check('City West route K2-08 -> JS2-09A (Jeffrey Smart L2): leaves Kaurna, outdoor network, enters Jeffrey Smart',
      kj.found && kj.outdoor && /Leave Kaurna Building/.test(kj.steps) && /Enter Jeffrey Smart Building/.test(kj.steps)
      && /JS2-09A/.test(kj.steps), JSON.stringify(kj));
    await ev(`document.getElementById('stepfree').click()`);
    await sleep(400);
    const kjSf = await kjs();
    check('City West route K2-08 -> JS2-09A step-free: found, no stairs or steps, enters Jeffrey Smart',
      kjSf.found && kjSf.noStairs && /Enter Jeffrey Smart Building/.test(kjSf.steps), JSON.stringify(kjSf));
    await shot('p3a_k_to_js');
    await ev(`document.getElementById('stepfree').click()`);
    // Jeffrey Smart upper floor (L06, over the missing L03): standard and step-free (lift)
    await open('?campus=CITY_WEST&from=K2-08&to=JS6-17');
    await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    const ju = await kjs();
    check('City West route K2-08 -> JS6-17 (Jeffrey Smart L6): found, enters Jeffrey Smart, ends on L6',
      ju.found && /Enter Jeffrey Smart Building/.test(ju.steps) && /JS6-17/.test(ju.steps), JSON.stringify(ju));
    await ev(`document.getElementById('stepfree').click()`);
    await sleep(400);
    const juSf = await kjs();
    check('City West route K2-08 -> JS6-17 step-free: found, no stairs or steps, takes a lift',
      juSf.found && juSf.noStairs && /lift/i.test(juSf.steps), JSON.stringify(juSf));
    await ev(`document.getElementById('stepfree').click()`);
    // Dorrit Black (imported model, L3-L8): outside -> tier-1 room on an upper floor, standard and step-free (lift)
    await open('?campus=CITY_WEST&from=K2-08&to=DB5-11');
    await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    const dbr = await kjs();
    check('City West route K2-08 -> DB5-11 (Dorrit Black L5): found, enters Dorrit Black',
      dbr.found && /Enter Dorrit Black/.test(dbr.steps) && /DB5-11/.test(dbr.steps), JSON.stringify(dbr));
    await ev(`document.getElementById('stepfree').click()`);
    await sleep(400);
    const dbSf = await kjs();
    check('City West route K2-08 -> DB5-11 step-free: found, no stairs or steps, takes a lift',
      dbSf.found && dbSf.noStairs && /lift/i.test(dbSf.steps), JSON.stringify(dbSf));
    await ev(`document.getElementById('stepfree').click()`);
    // 2026-12-14 one step per lift / stair ride: Dorrit Black L8, step-free (a ride over 3+ floors in one shaft)
    await open('?campus=CITY_WEST&from=K2-08&to=DB8-01&stepfree=1');
    await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
    const ride = await ev(`(() => { const st = [...document.querySelectorAll('#steps li')].map((l) => l.textContent);
      const lifts = st.filter((t) => /^Take the lift/.test(t)), m = /from L(\\d+) to L(\\d+)/.exec(lifts[0] ?? '');
      return { found: campusnav.state.result?.found, lifts, span: m ? Number(m[2]) - Number(m[1]) : 0,
        noUp: !st.some((t) => /Take the \\w+ (up|down) to/.test(t)) }; })()`);
    check('lift ride K2-08 -> DB8-01 step-free: one step "Take the lift from L<a> to L8" for a ride over >= 3 floors',
      ride.found && ride.lifts.length === 1 && /to L8( \(approximate\))?$/.test(ride.lifts[0]) && ride.span >= 2 && ride.noUp, JSON.stringify(ride));
    // a route step switches the floor (and the floor selector)
    const stepLv = await ev(`(() => { const li = [...document.querySelectorAll('#steps li')].find((l) => /^Take the lift/.test(l.textContent));
      li?.click(); return Number(li?.dataset.level); })()`);
    await sleep(300);
    check('route step "Take the lift from .. to L8" switches the floor selector to L8', stepLv === 8
      && await ev(`campusnav.state.level === 8 && document.querySelector('#floorsel .frow[data-code="DB"] select')?.value === '8'`));
    // clearing From and To removes every route layer: lines, 3D strips, ends, profile marker, steps, profile
    for (const tilt of [false, true]) {
      await open('?campus=CITY_WEST&from=K2-08&to=DB8-01&stepfree=1');
      await waitFor('campusnav.state.result !== null', 8000).catch(() => {});
      if (tilt) { await ev(`document.getElementById('tilt').click()`); await sleep(900); }
      await ev(`document.getElementById('from-clear').click()`); await sleep(200);
      await ev(`document.getElementById('to-clear').click()`); await sleep(600); await idle();
      const left = await ev(`(async () => { const m = campusnav.map, layers = ['route-other', 'route-casing', 'route-active', 'route-3d', 'ends', 'profile-pt'];
        const src = await Promise.all(['route', 'route3d', 'ends', 'profile-pt'].map(async (id) => (await m.getSource(id).getData())?.features?.length ?? 0));
        return { rendered: m.queryRenderedFeatures({ layers }).length, src, steps: document.querySelectorAll('#steps li').length,
          route: document.getElementById('route').hidden, profile: document.getElementById('profile').hidden, result: campusnav.state.result }; })()`);
      check(`step-free route then clear From and To${tilt ? ' (3D)' : ''}: no route features, ends, profile or steps left`,
        left.rendered === 0 && left.src.every((n) => n === 0) && left.steps === 0 && left.route && left.profile && left.result === null, JSON.stringify(left));
    }
    // the room links: a Kaurna room link with ?campus= opens City West
    await open('?campus=CITY_WEST&to=K3-01');
    await waitFor('campusnav.state.indoors.length > 0', 8000).catch(() => {});
    check('Kaurna room link ?campus=CITY_WEST&to=<room> opens City West with that room', await ev(`campusnav.state.campus === 'CITY_WEST'
      && campusnav.state.to?.id === 'K3-01' && campusnav.state.level === 3`));
    // Pages variant (no local files): City West outdoor only, no note, no rooms
    await noKaurna(true);
    await open('?campus=CITY_WEST');
    await waitFor(`!document.getElementById('from-pick').hidden`, 8000).catch(() => {});
    check('Kaurna files missing (as on Pages): City West outdoor only, footprint without has_indoor', await ev(`!campusnav.state.indoor
      && campusnav.graph.outdoor?.node0 === 0
      && !(campusnav.state.bldgData?.features ?? []).some((f) => f.properties.has_indoor)`));
    await noKaurna(false);
  } else notes.push('note: Kaurna checks skipped (no local data/campus/CITY_WEST/indoor/: unpublished)');

  await ev(`(() => { const s = document.getElementById('campus'); s.value = 'MAWSON_LAKES'; s.dispatchEvent(new Event('change')); })()`);
  await waitFor(`campusnav.graph.outdoor?.node0 > 0`, 8000).catch(() => {});
  check('switch CITY_WEST -> MAWSON_LAKES: trip cleared, P + Mawson Lakes graph back, rooms in the hints', await ev(`!campusnav.state.from
    && !campusnav.state.to && campusnav.graph.outdoor.node0 > 0 && !!campusnav.graph.rooms['L1-P1-10']
    && /tap a room/.test(document.getElementById('to-label').textContent)`));

  // ---------- mobile sheet (2026-12-17): bottom sheet <= 600 px, side panel on landscape phones ----------
  {
    const R = (sel) => `(() => { const e = document.querySelector('${sel}'); if (!e) return null; const r = e.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height, r: r.right, b: r.bottom }; })()`;
    const hit = (a, b) => a && b && a.w > 0 && b.w > 0 && a.x < b.r && b.x < a.r && a.y < b.b && b.y < a.b;
    const settle = () => sleep(450);
    const tap = async (sel) => { const r = await ev(R(sel)); const x = r.x + r.w / 2, y = r.y + r.h / 2;
      await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
      await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); await settle(); };
    const drag = async (dy, ms) => { const r = await ev(R('#handle')); const x = r.x + r.w / 2, y0 = r.y + 2, n = 8;
      await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y: y0 }] });
      for (let i = 1; i <= n; i++) { await sleep(ms / n); await send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y0 + dy * i / n }] }); }
      await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); await settle(); };
    for (const [vw, vh] of [[360, 640], [375, 667], [390, 844], [667, 375]]) {
      const side = vw > vh, tag = `${vw}x${vh}`;
      await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: 2, mobile: true });
      await send('Emulation.setTouchEmulationEnabled', { enabled: true });
      await ev(`(() => { try { sessionStorage.clear(); } catch { /* about:blank */ } })()`);
      await open('?from=P1-70');
      await settle();
      const share = () => ev(`(() => { const r = document.getElementById('panel').getBoundingClientRect();
        return ${side} ? 1 - r.width / innerWidth : 1 - r.height / innerHeight; })()`);
      const s0 = await share();
      check(`mobile ${tag}: default map share >= 66 %`, s0 >= 0.66, s0.toFixed(3));
      const covered = async () => { const p = await ev(R('#panel'));
        const cs = await Promise.all(['#tilt', '.maplibregl-ctrl-bottom-right .maplibregl-ctrl-group', '#floorsel:not([hidden])', '.maplibregl-ctrl-attrib'].map((s) => ev(R(s))));
        return cs.filter((c) => hit(c, p)).length; };
      check(`mobile ${tag}: map controls clear of the sheet`, await covered() === 0);
      check(`mobile ${tag}: page never scrolls, no horizontal overflow`, await ev(`document.scrollingElement.scrollTop === 0 && document.documentElement.scrollWidth <= innerWidth`));
      await shot(`sheet_${tag}_default`);
      await tap('#sheet-max');
      const mx = await ev(`(() => { const r = document.getElementById('panel').getBoundingClientRect(); return ${side} ? r.width / innerWidth : r.height / innerHeight; })()`);
      check(`mobile ${tag}: "Menu" maximises the sheet`, side ? Math.abs(mx - 0.6) < 0.03 : Math.abs(mx - 0.85) < 0.03 && (await ev(R('#panel'))).y > 0, mx.toFixed(3));
      await shot(`sheet_${tag}_max`);
      await tap('#sheet-min');
      const mn = await ev(R('#panel'));
      check(`mobile ${tag}: "Map" minimises the sheet (map almost full screen)`, side ? mn.h <= 90 : mn.h <= 110 && mn.h >= 60, `${mn.w}x${mn.h}`);
      await shot(`sheet_${tag}_min`);
      if (!side) {
        await tap('#handle');
        check(`mobile ${tag}: tapping the handle toggles min -> default`, Math.abs(await share() - 2 / 3) < 0.02);
        await drag(220, 120); // a quick flick down -> min
        check(`mobile ${tag}: flick down snaps to min`, (await ev(R('#panel'))).h <= 110);
        await drag(-(vh * 0.3), 900); // a slow drag up by 30 % -> the nearest snap (default)
        const d = await share();
        check(`mobile ${tag}: slow drag snaps to the nearest height`, Math.abs(d - 2 / 3) < 0.02, d.toFixed(3));
      } else await tap('#sheet-max').then(() => tap('#sheet-min')).then(() => tap('#sheet-max'));
      await ev(`document.getElementById('q').focus()`);
      await settle();
      const fx = await ev(`(() => { const r = document.getElementById('panel').getBoundingClientRect(), q = document.getElementById('q').getBoundingClientRect();
        return { max: ${side} ? r.width / innerWidth : r.height / innerHeight, qIn: q.top >= r.top && q.bottom <= Math.min(r.bottom, (visualViewport?.height ?? innerHeight)) }; })()`);
      check(`mobile ${tag}: search focus -> sheet at max, input visible`, (side ? fx.max > 0.55 : fx.max > 0.8) && fx.qIn, JSON.stringify(fx));
      await ev(`(() => { const q = document.getElementById('q'); q.value = 'P2-28'; q.dispatchEvent(new Event('input')); })()`);
      await sleep(300);
      await pressEnter();
      await settle();
      // a route into a building with a laser scan (Round 16): the sheet is as tall as the camera window with profile and slider needs
      const walk = () => ev(`!document.getElementById('walk').hidden`), after = await share();
      check(`mobile ${tag}: after a choice the sheet goes back to default`, await ev(`!document.getElementById('panel').classList.contains('max')`)
        && (!side && await walk() ? after >= 0.4 : Math.abs(after - (side ? 0.66 : 2 / 3)) < 0.02), after.toFixed(3));
      await open('?from=P1-70&to=P2-28');
      await sleep(900); await idle();
      const rt = await ev(`(() => { const p = document.getElementById('panel'), r = p.getBoundingClientRect(), m = campusnav.map;
        const src = m.getSource('route'), ls = src?.serialize?.().data ?? src?._data, cs = [];
        const walk = (g) => { if (!g) return; if (g.type === 'FeatureCollection') g.features.forEach((f) => walk(f.geometry ?? f)); else if (g.type === 'Feature') walk(g.geometry);
          else if (g.type === 'LineString') cs.push(...g.coordinates); else if (g.type === 'MultiLineString') g.coordinates.forEach((c) => cs.push(...c)); };
        walk(ls);
        const pts = cs.map((c) => m.project(c));
        const vis = pts.filter((q) => ${side} ? q.x > r.right && q.x < innerWidth && q.y > 0 && q.y < innerHeight : q.y > 0 && q.y < r.top && q.x > 0 && q.x < innerWidth).length;
        return { share: ${side} ? 1 - r.width / innerWidth : 1 - r.height / innerHeight, steps: document.querySelectorAll('#steps li').length,
          scroll: p.scrollHeight > p.clientHeight, pts: pts.length, vis }; })()`);
      check(`mobile ${tag}: route -> map >= 50 % (40 % with the camera window), steps scroll in the sheet, route in the visible map`, rt.share >= (await walk() ? 0.4 : 0.5) && rt.steps >= 3 && rt.scroll && rt.pts > 0 && rt.vis >= rt.pts * 0.95, JSON.stringify(rt));
      await shot(`sheet_${tag}_route`);
      await tap('#sheet-max');
      await open('?from=P1-70');
      await settle();
      check(`mobile ${tag}: the last sheet choice is kept for the session`, await ev(`document.getElementById('panel').classList.contains('max')`));
      await ev(`sessionStorage.clear()`);
    }
    await send('Emulation.setTouchEmulationEnabled', { enabled: false });
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
    await open('');
    check('desktop 1280x800: side panel unchanged (left 12, width 360), no sheet header', await ev(`(() => { const r = document.getElementById('panel').getBoundingClientRect();
      return r.left === 12 && r.top === 12 && r.width === 360 && getComputedStyle(document.getElementById('sheethead')).display === 'none'; })()`));
  }

  // ---------- mobile 390 x 844 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await send('Emulation.setTouchEmulationEnabled', { enabled: true });
  await open('?from=P1-70');
  check('mobile ?from=P1-70 deep link', await ev(`campusnav.state.from?.id === 'L1-P1-70' && campusnav.state.level === 1`), await text('from-label'));
  check('mobile: compact attribution collapsed on load', await waitFor(attribFolded, 5000).then(() => true, () => false));
  check('bottom sheet: full width, at bottom, <= half height', await ev(`(() => { const r = document.getElementById('panel').getBoundingClientRect();
    return r.width === innerWidth && Math.abs(r.bottom - innerHeight) < 2 && r.height <= innerHeight * 0.5; })()`));
  check('no horizontal overflow at 390 px', await ev(`document.documentElement.scrollWidth <= 390`));
  await open('?from=P1-70&to=P2-28');
  check('mobile route with steps; floor rail above sheet', await ev(`(() => { const r = document.getElementById('floorsel').getBoundingClientRect(),
    p = document.getElementById('panel').getBoundingClientRect();
    return !document.getElementById('route').hidden && document.querySelectorAll('#steps li').length >= 3 && r.bottom < p.top; })()`));
  await shot('mobile_route');
  await ev(`(async () => { const r = (await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10');
    campusnav.map.jumpTo({ center: [r.lon, r.lat], zoom: 16 });
    campusnav.map.panBy([0, document.getElementById('panel').offsetHeight / 2], { duration: 0 }); })()`);
  await tilesReady();
  check('mobile campus view z16: buildings and P marker rendered', !hasBldg || await ev(`(() => {
    const q = (l) => campusnav.map.queryRenderedFeatures({ layers: [l] });
    return q('campus-bldg-flat').length > 5 && q('campus-bldg-indoor-label').length === 1; })()`));
  check('mobile: 3D button (2D / 3D / Photo with a scan) visible above the sheet; no Contours button at Mawson Lakes', await ev(`(() => { const r = document.querySelector('#tilt:not([hidden]), #viewsw:not([hidden])').getBoundingClientRect(),
    p = document.getElementById('panel').getBoundingClientRect(); return r.width > 0 && r.bottom < p.top && document.getElementById('contours').hidden; })()`));
  await shot('mobile_campus_view');
  check('mobile campus view: floor rail hidden', await ev(`document.getElementById('floorsel').hidden === true`));
  if (hasBldg) {
    await click(await pPoint());
    check('mobile: P popup with Enter building', await ev(`!!document.querySelector('.bcard .enter')`));
    await shot('mobile_building_popup');
    await ev(`document.querySelector('.bcard .enter').click()`);
    await sleep(300); await tilesReady();
    check('mobile: Enter building -> building view, P fully above the sheet, rail shown', await ev(`(async () => {
      const r = document.getElementById('floorsel').getBoundingClientRect(), p = document.getElementById('panel').getBoundingClientRect();
      const [w, s, e, n] = (await (await fetch('data/levels.json')).json()).bounds, m = campusnav.map;
      const a = m.project([w, n]), b = m.project([e, s]);
      return m.getZoom() >= 17.5 && m.getZoom() <= 18.61 && a.x >= 0 && b.x <= innerWidth && a.y >= 0 && b.y <= p.top
        && !document.getElementById('floorsel').hidden && r.bottom < p.top
        && campusnav.map.queryRenderedFeatures({ layers: ['rooms-fill'] }).length > 20; })()`));
    await shot('mobile_building_view');
  }
  overrides.set(`${mawson}buildings.geojson`, 404);
  await send('Fetch.enable', { patterns: bFetch });
  await publicView();
  check('mobile public mode: buildings and P marker, attribution collapsed', await ev(`campusnav.state.campusData?.buildings === 'public'
    && campusnav.map.queryRenderedFeatures({ layers: ['campus-bldg-flat'] }).length > 5
    && campusnav.map.queryRenderedFeatures({ layers: ['campus-bldg-indoor-label'] }).length === 1`)
    && await waitFor(attribFolded, 5000).then(() => true, () => false));
  await shot('mobile_public_campus_view');
  await click(await pPoint());
  check('mobile public mode: P popup', await ev(`document.querySelector('.bcard h3')?.textContent === 'P'`));
  await shot('mobile_public_popup');
  await ev(`document.querySelector('.maplibregl-ctrl-attrib-button').click()`);
  await sleep(300);
  check('mobile: (i) opens the attribution with the Data & attribution link', await ev(`(() => {
    const a = document.querySelector('.maplibregl-ctrl-attrib a.about-link'); return !!a && a.getBoundingClientRect().width > 0; })()`));
  await ev(`document.querySelector('.maplibregl-ctrl-attrib a.about-link').click()`);
  check('mobile: Data & attribution note fits the screen', await ev(`(() => { const r = document.getElementById('about').getBoundingClientRect();
    return document.getElementById('about').open && r.left >= 0 && r.right <= innerWidth; })()`));
  await shot('mobile_about');
  await ev(`document.getElementById('about-close').click()`);
  await send('Fetch.disable');
  overrides.clear();
  await open('?from=P1-70&to=P2-28'); // location checks below replace the start of this route

  const b = await ev(`(async () => (await (await fetch('data/levels.json')).json()).bounds)()`);
  const outside = { latitude: b[1] - 0.0003, longitude: (b[0] + b[2]) / 2 };
  const locate = async (expect) => {
    await ev(`document.getElementById('locate').click()`);
    await waitFor(`${expect}.test(document.getElementById('message').textContent)`, 8000).catch(() => {});
    return text('message');
  };
  await send('Browser.grantPermissions', { origin: ORIGIN, permissions: ['geolocation'] });
  await send('Emulation.setGeolocationOverride', { ...outside, accuracy: 8 });
  let m = await locate('/Starting from/');
  // wait for the success state (blue dot rendered from its source, start set, route found) instead of
  // checking once: the 'me' source is filled asynchronously by the GeoJSON worker
  const located = `campusnav.map.querySourceFeatures('me').length > 0
    && Array.isArray(campusnav.state.from?.at) && campusnav.state.result?.found === true`;
  check('Use my location outdoors: blue dot, start at your position on the walking network (Phase 2f)',
    await waitFor(located, 10000).then(() => true, () => false), m);
  await shot('mobile_location');
  await send('Emulation.setGeolocationOverride', { ...outside, accuracy: 250 });
  m = await locate('/accuracy is poor/i');
  check('poor GPS accuracy: clear message', /accuracy is poor/i.test(m), m);
  await send('Emulation.setGeolocationOverride', { latitude: (b[1] + b[3]) / 2, longitude: (b[0] + b[2]) / 2, accuracy: 8 });
  m = await locate('/inside the building/i');
  check('inside the building: clear message', /inside the building/i.test(m), m);
  await send('Browser.setPermission', { origin: ORIGIN, permission: { name: 'geolocation' }, setting: 'denied' });
  m = await locate('/denied/i');
  check('location permission denied: clear message', /denied/i.test(m), m);

  // Phase 2f on 390 px: profile in the bottom sheet, long-press menu
  await send('Emulation.setGeolocationOverride', {});
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28`);
  await ev(`document.getElementById('panel').classList.add('open')`);
  await sleep(400);
  await ev(`document.getElementById('profile').scrollIntoView({ block: 'end' })`);
  await sleep(300);
  const mp = await profileState();
  check('mobile: profile in the bottom sheet, within 390 px', mp.shown && mp.width <= 390 && mp.width > 250, `${mp.width} px`);
  await shot('p2f_mobile_profile');
  await open('?from=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6180, -34.8080], zoom: 16.8 })`);
  await tilesReady();
  const lp = await screenAt(138.6175, -34.807);
  await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: lp[0], y: lp[1] }] });
  await sleep(800);
  await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await sleep(300);
  const lmenu = await ev(`[...document.querySelectorAll('.pmenu button')].map((b) => b.textContent).join(' | ')`);
  await shot('p2f_mobile_longpress');
  await ev(`document.querySelector('.pmenu .go')?.click()`);
  await waitFor('campusnav.state.result?.found === true', 5000).catch(() => {});
  check('mobile long-press: menu, Route to here -> route from P1-10 to the point', lmenu === 'Route from here | Route to here'
    && await ev(`Array.isArray(campusnav.state.to?.at) && campusnav.state.result?.found === true`), lmenu);

  check('no console errors or exceptions', errors.length === 0, errors.slice(0, 3).join(' || '));
  check('no external requests at the end', external.size === 0, [...external].slice(0, 3).join(', '));
  if (missingBuildings.length) console.log(`note: ${new Set(missingBuildings).size} campus building files missing (unpublished; handled)`);
} catch (e) {
  check('ui check ran to completion', false, e.message.split('\n')[0] + (errors.length ? ` | page errors: ${errors.slice(0, 3).join(' || ')}` : ''));
} finally {
  ws?.close();
  proc.kill();
  await sleep(500);
  try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may still hold files */ }
}

for (const r of results) console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.detail ? `  [${r.detail}]` : ''}`);
for (const n of notes) console.log(n);
const failed = results.filter((r) => !r.ok).length;
console.log(`ui_check: ${results.length - failed}/${results.length} passed; screenshots in ${SHOTS}`);
process.exit(failed ? 1 : 0);
