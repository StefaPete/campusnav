// Live-site check of the published app (GitHub Pages) in headless Chrome via CDP, P Building and all six campuses
// (Phase 2d: public data, min zoom, clamp). Read-only; run on
// demand after a push (not part of verify.ps1). Expects the public variant: no full buildings.geojson (404).
//   node tests/live_check.mjs [site URL, default the Pages URL] [screenshot dir, default gis/footprints/qa/app/live_latest/ (gitignored)]
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as sleep } from 'node:timers/promises';
import { bboxCentre, fitZoomFor, minZoomFor, START_MARGIN } from '../js/limits.js';

const BASE = process.argv[2] ?? 'https://stefapete.github.io/campusnav/';
const SHOTS = process.argv[3] ?? fileURLToPath(new URL('../gis/footprints/qa/app/live_latest/', import.meta.url)); // gitignored
mkdirSync(SHOTS, { recursive: true });
const ORIGIN = new URL(BASE).origin;
const chrome = [process.env.CHROME_PATH,
  join(process.env.ProgramFiles ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env.LOCALAPPDATA ?? '', 'Google/Chrome/Application/chrome.exe'),
  join(process.env['ProgramFiles(x86)'] ?? '', 'Microsoft/Edge/Application/msedge.exe'),
].find((p) => p && existsSync(p));
const work = mkdtempSync(join(tmpdir(), 'campusnav-live-'));
const profile = join(work, 'profile');
const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-first-run', '--no-default-browser-check', 'about:blank'], { stdio: 'ignore' });

const results = [], errors = [], external = new Set(), statuses = new Map(), failed = [];
const check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail });
let ws;
try {
  let port;
  for (let i = 0; i < 100 && !port; i++) { try { port = readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch { await sleep(100); } }
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener('open', r, { once: true }));
  let seq = 0; const pending = new Map(), reqUrl = new Map();
  ws.addEventListener('message', (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
    const p = msg.params;
    if (msg.method === 'Runtime.exceptionThrown') errors.push(p.exceptionDetails.exception?.description ?? p.exceptionDetails.text);
    if (msg.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(p.type)) errors.push(`console.${p.type}: ${p.args.map((a) => a.value ?? a.description).join(' ')}`);
    if (msg.method === 'Log.entryAdded' && p.entry.level === 'error') errors.push(`${p.entry.text} ${p.entry.url ?? ''}`);
    if (msg.method === 'Network.requestWillBeSent') {
      const u = p.request.url; reqUrl.set(p.requestId, u);
      if (!u.startsWith(ORIGIN) && !/^(data|blob|about|chrome-extension):/.test(u)) external.add(u);
    }
    if (msg.method === 'Network.responseReceived') {
      const u = p.response.url.split('?')[0].replace(ORIGIN, '');
      if (!statuses.has(u)) statuses.set(u, new Set());
      statuses.get(u).add(p.response.status);
    }
    if (msg.method === 'Network.loadingFailed' && !p.canceled) failed.push(`${reqUrl.get(p.requestId)} ${p.errorText}`);
  });
  const send = (method, params = {}) => new Promise((res, rej) => {
    const id = ++seq; pending.set(id, (msg) => (msg.error ? rej(new Error(`${method}: ${msg.error.message}`)) : res(msg.result)));
    ws.send(JSON.stringify({ id, method, params }));
  });
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`eval failed: ${expr.slice(0, 80)}\n${r.exceptionDetails.exception?.description}`);
    return r.result.value;
  };
  const waitFor = async (expr, ms = 30000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { try { if (await ev(expr)) return true; } catch { /* loading */ } await sleep(200); }
    throw new Error(`timeout waiting for ${expr}`);
  };
  const idle = () => waitFor('window.campusnav && campusnav.map.loaded() && !campusnav.map.isMoving()');
  const tiles = () => waitFor('campusnav.map.loaded() && campusnav.map.areTilesLoaded() && !campusnav.map.isMoving()');
  const shot = async (name) => { await sleep(600); const { data } = await send('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(SHOTS, `${name}.png`), Buffer.from(data, 'base64')); };
  // the remembered campus (localStorage) is cleared before each load, so '' opens the default campus
  const open = async (path) => { try { await ev('localStorage.clear()'); } catch { /* about:blank */ }
    await send('Page.navigate', { url: BASE + path }); await sleep(500); await idle(); await sleep(500); };
  const q = (layers) => `campusnav.map.queryRenderedFeatures({ layers: ${JSON.stringify(layers)} }).length`;
  const p110 = `(await (await fetch('data/search.json')).json()).find((x) => x.number === 'P1-10')`;
  const campusView = async (mobile) => {
    await ev(`(async () => { const r = ${p110}; campusnav.map.jumpTo({ center: [r.lon, r.lat], zoom: 16 });
      ${mobile ? "campusnav.map.panBy([0, document.getElementById('panel').offsetHeight / 2], { duration: 0 });" : ''} })()`);
    await tiles();
  };

  await send('Runtime.enable'); await send('Log.enable'); await send('Page.enable');
  await send('Network.enable'); await send('Network.setCacheDisabled', { cacheDisabled: true });

  // ---------- desktop ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  await open('');
  check('app loads, P indoor map (L1 rooms) at the start view', await ev(`campusnav.state.level === 1 && ${q(['rooms-fill'])} > 20`));
  check('building data mode: public (full file absent on Pages)', await ev(`campusnav.state.campusData?.buildings === 'public'`),
    await ev(`JSON.stringify(campusnav.state.campusData)`));
  await campusView(false);
  check('basemap rendered (earth, landuse, roads)', await ev(`${q(['earth-c', 'earth-o', 'landuse-c', 'roads-c'])} > 0`));
  check('hillshade: DEM source loaded', await ev(`campusnav.map.isSourceLoaded('dem') && campusnav.map.getLayer('hillshade') && ${q(['hillshade'])} >= 0`));
  check('public buildings: flat in 2D, OSM-name labels, P marker', await ev(`${q(['campus-bldg-flat'])} > 5 && ${q(['campus-bldg-label'])} > 3
    && ${q(['campus-bldg-indoor-label'])} === 1`));
  check('Mawson Lakes: no Contours button (Phase 2g: contours only at Waite)', await ev(`document.getElementById('contours').hidden`));
  check('title: AU Campus Navi; prototype note in Data & attribution', await ev(`document.title === 'AU Campus Navi'
    && /Prototype – not an official university service/.test(document.getElementById('about').textContent)`));
  await shot('live_desktop_campus_view');
  // building popup (P) and Enter building
  const pp = await ev(`(async () => { const [w, s, e, n] = (await (await fetch('data/levels.json')).json()).bounds;
    const p = campusnav.map.project([(w + e) / 2, (s + n) / 2]); return [p.x, p.y]; })()`);
  for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x: pp[0], y: pp[1], button: 'left', clickCount: 1 });
  await sleep(500);
  check('P popup (public: OSM name P, Enter building)', await ev(`document.querySelector('.bcard h3')?.textContent === 'P' && !!document.querySelector('.bcard .enter')`));
  await shot('live_desktop_p_popup');
  await ev(`document.querySelector('.bcard .enter').click()`);
  await sleep(400); await tiles();
  check('Enter building: building view with rooms and floor selector', await ev(`campusnav.map.getZoom() > 18 && ${q(['rooms-fill'])} > 20 && !document.getElementById('floorsel').hidden`));
  // routing fixtures vs the committed snapshot, in the live page
  const fx = await ev(`(async () => { const { loadGraph, route } = await import('./js/router.js');
    const g = loadGraph(await (await fetch('data/graph.json')).json());
    const snap = await (await fetch('tests/route_snapshot.json')).json();
    return snap.map((w) => { const r = route(g, w.from, w.to, { stepFree: w.stepFree });
      const ok = r.found === w.found && (!w.found ? r.message === w.message
        : Math.abs(r.seconds - w.seconds) <= 0.01 && r.levels.join() === w.levels.join() && r.vertical.map((v) => v.via).join() === w.connectors.join());
      return [w.from + '->' + w.to + (w.stepFree ? ' sf' : ''), ok, r.found ? r.seconds.toFixed(2) + ' s' : 'no route']; }); })()`);
  check('routing fixtures match tests/route_snapshot.json (live graph)', fx.every((f) => f[1]), fx.map((f) => `${f[0]} ${f[2]}`).join('; '));
  await open('?from=P1-10&to=P2-28');
  check('deep link route P1-10 -> P2-28 drawn with steps', await ev(`campusnav.state.result?.found && ${q(['route-active'])} > 0
    && document.querySelectorAll('#steps li').length >= 3`), await ev(`document.getElementById('summary').textContent`));
  await shot('live_desktop_route');
  await open('?from=P1-10&to=P3-03&stepfree=1');
  check('step-free to L3: "no step-free route" message', await ev(`/no step-free route/i.test(document.getElementById('message').textContent)`));
  await open('');
  const folded = `(() => { const a = document.querySelector('.maplibregl-ctrl-attrib');
    return !!a && a.classList.contains('maplibregl-compact') && !a.classList.contains('maplibregl-compact-show'); })()`;
  check('desktop 1280 x 800: attribution folded on load', await waitFor(folded, 8000).then(() => true, () => false));
  await ev(`document.querySelector('.maplibregl-ctrl-attrib-button').click()`);
  await sleep(300);
  check('desktop: (i) expands the attribution with the Data & attribution link', await ev(`(() => {
    const a = document.querySelector('.maplibregl-ctrl-attrib'), l = a.querySelector('a.about-link'), t = a.textContent;
    return a.classList.contains('maplibregl-compact-show') && l.getBoundingClientRect().width > 0
      && ['Microsoft Building Footprints (ODbL)', 'ELVIS / Geoscience Australia', 'DEW / Location SA', 'Protomaps'].every((x) => t.includes(x)); })()`));
  await shot('live_desktop_attribution_open');
  await ev(`document.querySelector('.maplibregl-ctrl-attrib a.about-link').click()`);
  check('Data & attribution note opens', await ev(`(() => { const d = document.getElementById('about'), t = d.textContent;
    return d.open && /OpenStreetMap/.test(t) && /Microsoft/.test(t) && /ELVIS/.test(t) && /DEW/.test(t); })()`));
  await shot('live_desktop_about');
  await ev(`document.getElementById('about-close').click()`);

  // ---------- mobile 390 x 844 ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await send('Emulation.setTouchEmulationEnabled', { enabled: true });
  await open('');
  check('mobile: attribution collapsed on load', await waitFor(`(() => { const a = document.querySelector('.maplibregl-ctrl-attrib');
    return a && a.classList.contains('maplibregl-compact') && !a.classList.contains('maplibregl-compact-show'); })()`, 8000).then(() => true, () => false));
  await shot('live_mobile_building_view');
  await campusView(true);
  check('mobile campus view: public buildings and P marker', await ev(`${q(['campus-bldg-flat'])} > 5 && ${q(['campus-bldg-indoor-label'])} === 1`));
  await shot('live_mobile_campus_view');
  await open('?from=P1-70&to=P2-28');
  check('mobile route P1-70 -> P2-28', await ev(`campusnav.state.result?.found === true`));
  await shot('live_mobile_route');
  await ev(`document.querySelector('.maplibregl-ctrl-attrib-button').click()`);
  await sleep(300);
  await ev(`document.querySelector('.maplibregl-ctrl-attrib a.about-link').click()`);
  check('mobile: Data & attribution note opens from (i)', await ev(`document.getElementById('about').open`));
  await shot('live_mobile_about');

  // ---------- Phase 2f (Mawson Lakes): choose on map, right-click / long-press menu, ?from=lat,lng, profile ----------
  const screenAt = (lng, lat) => ev(`(() => { const p = campusnav.map.project([${lng}, ${lat}]), r = campusnav.map.getCanvas().getBoundingClientRect();
    return [r.left + p.x, r.top + p.y]; })()`);
  const mouse = async ([x, y], button = 'left') => {
    for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button, clickCount: 1 });
    await sleep(400);
  };
  const profileState = () => ev(`(() => { const f = document.getElementById('profile'), svg = document.getElementById('profile-svg');
    return { shown: !f.hidden && svg.getBoundingClientRect().width > 0, segs: [...new Set([...svg.querySelectorAll('polyline')].map((x) => x.classList[1]))],
      totals: document.getElementById('profile-totals').textContent, width: f.getBoundingClientRect().width }; })()`);
  const routeInfo = () => ev(`(() => { const r = campusnav.state.result; return { found: r?.found === true, levels: r?.levels?.join() ?? '',
    summary: document.getElementById('summary').textContent, steps: [...document.querySelectorAll('#steps li')].map((l) => l.textContent.trim()) }; })()`);
  const OUT_PT = [138.6205, -34.808]; // outdoors, east of P
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28`);
  await waitFor('campusnav.state.result?.found === true', 15000).catch(() => {});
  await tiles();
  let ri = await routeInfo(), pr = await profileState();
  check('?from=lat,lng&to=P2-28: outdoor -> P route (outside, L1, L2), "Enter P Building"', ri.found && ri.levels === '0,1,2'
    && ri.steps.some((s) => /Enter P Building/.test(s)), `${ri.summary}; ${ri.levels}`);
  check('elevation profile: outdoor / indoor / stairs, totals ↑ / ↓', pr.shown && ['outdoor', 'indoor', 'stairs'].every((k) => pr.segs.includes(k))
    && /↑ [0-9.]+ m · ↓ [0-9.]+ m/.test(pr.totals), `${pr.segs.join('/')}; ${pr.totals}`);
  const pbox = await ev(`(() => { const r = document.getElementById('profile-svg').getBoundingClientRect(); return [r.left + r.width * 0.5, r.top + r.height / 2]; })()`);
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: pbox[0], y: pbox[1] });
  await sleep(400);
  const hov = await ev(`(async () => { const d = await campusnav.map.getSource('profile-pt').getData();
    const f = d?.type === 'Feature' ? d : d?.features?.[0];
    return { point: f?.geometry?.type === 'Point', cursor: document.querySelector('#profile-svg .cursor')?.getAttribute('visibility'),
      rendered: campusnav.map.queryRenderedFeatures({ layers: ['profile-pt'] }).length }; })()`);
  check('profile hover: cursor in the profile, marker point on the route', hov.point && hov.cursor === 'visible', JSON.stringify(hov));
  await shot('live_desktop_p2f_route_profile');
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28&stepfree=1`);
  await waitFor('campusnav.state.result?.found === true', 15000).catch(() => {});
  await tiles();
  ri = await routeInfo(); pr = await profileState();
  check('step-free coordinate route: lift in the profile, no stairs', ri.found && pr.segs.includes('lift') && !pr.segs.includes('stairs'),
    `${ri.summary}; ${pr.segs.join('/')}`);
  await shot('live_desktop_p2f_stepfree');
  await open('?to=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6195, -34.8092], zoom: 16.8 })`);
  await tiles();
  await ev(`document.getElementById('from-pick').click()`);
  await sleep(500);
  const choosing = await ev(`campusnav.state.choosing === 'from' && campusnav.map.getLayoutProperty('walk-net', 'visibility') === 'visible'`);
  await shot('live_desktop_p2f_choose_on_map');
  await mouse(await screenAt(...OUT_PT));
  await waitFor('campusnav.state.result?.found === true', 8000).catch(() => {});
  check('choose on map: walking network shown, click sets From, route to P1-10', choosing
    && await ev(`Array.isArray(campusnav.state.from?.at) && campusnav.state.result?.found === true`));
  await open('?from=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6180, -34.8080], zoom: 16.8 })`);
  await tiles();
  await mouse(await screenAt(138.6175, -34.807), 'right');
  const menu = await ev(`[...document.querySelectorAll('.pmenu button')].map((b) => b.textContent).join(' | ')`);
  await shot('live_desktop_p2f_rightclick');
  await ev(`document.querySelector('.pmenu .go')?.click()`);
  await waitFor('campusnav.state.result?.found === true', 8000).catch(() => {});
  check('right-click menu: Route from here / to here -> route P1-10 to the point', menu === 'Route from here | Route to here'
    && await ev(`Array.isArray(campusnav.state.to?.at) && campusnav.state.result?.found === true`), menu);
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
  await open(`?from=${OUT_PT[1]},${OUT_PT[0]}&to=P2-28`);
  await waitFor('campusnav.state.result?.found === true', 15000).catch(() => {});
  await tiles();
  await ev(`(() => { document.getElementById('panel').classList.add('open'); document.getElementById('profile').scrollIntoView({ block: 'end' }); })()`);
  await sleep(500);
  pr = await profileState();
  check('mobile: coordinate route with the profile in the bottom sheet (<= 390 px)', pr.shown && pr.width <= 390 && pr.width > 250, `${pr.width} px`);
  await shot('live_mobile_p2f_profile');
  await open('?from=P1-10');
  await ev(`void campusnav.map.jumpTo({ center: [138.6180, -34.8080], zoom: 16.8 })`);
  await tiles();
  const lp = await screenAt(138.6175, -34.807);
  await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: lp[0], y: lp[1] }] });
  await sleep(800);
  await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await sleep(300);
  const lmenu = await ev(`[...document.querySelectorAll('.pmenu button')].map((b) => b.textContent).join(' | ')`);
  await shot('live_mobile_p2f_longpress');
  check('mobile long-press: Route from here / to here menu', lmenu === 'Route from here | Route to here', lmenu);

  // ---------- Phase 2h: City East / West point to point on their own walking networks (outdoor only) ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  for (const cid of ['CITY_EAST', 'CITY_WEST']) {
    await open(`?campus=${cid}`);
    await waitFor(`campusnav.graph?.n > 0 && !document.getElementById('from-pick').hidden`, 15000).catch(() => {});
    // walk-edge nodes (not entrance-only) a third in from opposite corners of the campus box, as in ui_check
    const pts = await ev(`(async () => { const c = (await (await fetch('data/campuses.json')).json()).campuses.find((x) => x.id === '${cid}');
      const [w, s, e, n] = c.aoi_bbox, g = campusnav.graph;
      const walk = (i) => { for (let j = g.start[i]; j < g.start[i + 1]; j++) if (g.kind[j] === 'walk') return true; return false; };
      const near = (x, y) => { let b = 0, d = Infinity; for (let i = 0; i < g.n; i++) { if (!walk(i)) continue; const q = Math.hypot((g.lon[i] - x) * g.kx, (g.lat[i] - y) * g.ky); if (q < d) { d = q; b = i; } } return [g.lon[b], g.lat[b]]; };
      return [near(w + (e - w) / 3, s + (n - s) / 3), near(e - (e - w) / 3, n - (n - s) / 3)]; })()`);
    const f6 = (p) => `${p[1].toFixed(6)},${p[0].toFixed(6)}`;
    await open(`?campus=${cid}&from=${f6(pts[0])}&to=${f6(pts[1])}`);
    await waitFor('campusnav.state.result?.found === true', 15000).catch(() => {});
    await tiles();
    ri = await routeInfo(); pr = await profileState();
    const apart = Math.hypot((pts[1][0] - pts[0][0]) * 91300, (pts[1][1] - pts[0][1]) * 111195); // m at -35 deg
    check(`${cid}: point-to-point route (${Math.round(apart)} m apart), outdoors only, outside walk steps, profile`,
      ri.found && ri.levels === '0' && apart >= 100 && /^Start at /.test(ri.steps[0] ?? '') && ri.steps.some((s) => /^Walk about \d+ m outside/.test(s))
        && !ri.steps.some((s) => /P Building|Take the/.test(s)) && pr.shown, `${ri.summary}; levels ${ri.levels}; ${pr.segs.join('/')}`);
    await shot(`live_desktop_p2h_${cid}_route`);
  }

  // ---------- all six campuses (Phase 2d): public data, deep link, min zoom, clamp at four edges ----------
  const live = await ev(`(async () => (await (await fetch('data/campuses.json')).json()).campuses.filter((c) => c.enabled))()`);
  check('six campuses enabled on the site', live.length === 6, live.map((c) => c.id).join(' '));
  const near = (a, b, eps) => Math.abs(a - b) <= eps;
  for (const [vw, vh, mobile, tag] of [[1280, 800, false, 'desktop'], [390, 844, true, 'mobile']]) {
    await send('Emulation.setDeviceMetricsOverride', { width: vw, height: vh, deviceScaleFactor: mobile ? 2 : 1, mobile });
    for (const c of live) {
      await open(`?campus=${c.id}`);
      // Phase 2g: opens at fit zoom - 0.25 (whole campus; the pilot campus opens on P); hillshade fades below the fit zoom
      const o = await ev(`(() => { const k = campusnav.map.getContainer(); return { zoom: campusnav.map.getZoom(), w: k.clientWidth, h: k.clientHeight,
        hs: campusnav.map.getPaintProperty('hillshade', 'hillshade-exaggeration') }; })()`);
      const zFit = fitZoomFor(c.aoi_bbox, o.w, o.h);
      check(`${tag} ${c.id}: ${c.pilot ? 'opens on P' : `opens whole (fit ${zFit.toFixed(2)} - 0.25)`}, hillshade fades below the fit zoom`,
        (c.pilot ? o.zoom > 17 : near(o.zoom, zFit - START_MARGIN, 0.01)) && Array.isArray(o.hs) && o.hs[0] === 'interpolate'
        && near(o.hs[3], zFit - 1, 1e-6) && o.hs[4] === 0 && near(o.hs[5], zFit, 1e-6), `zoom ${o.zoom.toFixed(2)}; ${JSON.stringify(o.hs)}`);
      if (!c.pilot) await shot(`live_${tag}_${c.id}_open`);
      const [cx, cy] = bboxCentre(c.bbox), [w, s, e, n] = c.bbox;
      await ev(`void campusnav.map.jumpTo({ center: [${cx}, ${cy}], zoom: 0, pitch: 0, bearing: 0 })`);
      await tiles();
      const v = await ev(`(() => { const m = campusnav.map, k = m.getContainer();
        return { campus: campusnav.state.campus, mode: campusnav.state.campusData?.buildings, zoom: m.getZoom(), w: k.clientWidth, h: k.clientHeight,
          basemap: ${q(['earth-c', 'landuse-c', 'roads-c'])}, bldg: m.querySourceFeatures('campus-bldg').length }; })()`);
      const zMin = minZoomFor(c.aoi_bbox, v.w, v.h);
      await shot(`live_${tag}_${c.id}_minzoom`);
      if (c.id === 'WAITE') {
        await ev(`document.getElementById('contours').click()`);
        await ev(`void campusnav.map.jumpTo({ zoom: 16 })`);
        await tiles();
        check(`${tag} WAITE: Contours button, contours rendered`, await ev(`!document.getElementById('contours').hidden && ${q(['contours'])} > 0`));
        await ev(`document.getElementById('contours').click()`);
      } else check(`${tag} ${c.id}: no Contours button`, await ev(`document.getElementById('contours').hidden`));
      const out = [];
      for (const [name, dx, dy] of [['N', 0, 1], ['E', 1, 0], ['S', 0, -1], ['W', -1, 0]]) {
        const ll = await ev(`(() => { campusnav.map.jumpTo({ center: [${cx + dx}, ${cy + dy}], zoom: 17 }); return campusnav.map.getCenter().toArray(); })()`);
        if (!(dx ? near(ll[0], dx > 0 ? e : w, 1e-7) && near(ll[1], cy, 1e-7) : near(ll[1], dy > 0 ? n : s, 1e-7) && near(ll[0], cx, 1e-7))) out.push(name);
      }
      check(`${tag} ${c.id}: loads (public data, basemap, buildings), min zoom ${zMin.toFixed(2)} (fit - 2), clamp N / E / S / W`,
        v.campus === c.id && v.mode === 'public' && v.basemap > 0 && v.bldg > 0 && near(v.zoom, zMin, 0.01) && !out.length,
        `mode ${v.mode}, zoom ${v.zoom.toFixed(2)}, buildings ${v.bldg}${out.length ? `, clamp failed ${out.join('')}` : ''}`);
    }
  }

  // ---------- 1920 x 1080: attribution folded; Phase 2e: CITY_EAST 3D terrain on / off ----------
  await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
  await open('?campus=CITY_EAST');
  check('desktop 1920 x 1080: attribution folded on load', await waitFor(folded, 8000).then(() => true, () => false));
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  await open('?campus=CITY_EAST');
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900);
  await ev(`void campusnav.map.jumpTo({ center: [138.6047, -34.9190], zoom: 18.3, pitch: 50, bearing: 0 })`);
  await tiles();
  const t3 = await ev(`(() => { const m = campusnav.map;
    const f = m.querySourceFeatures('campus-bldg').find((x) => x.properties.osm_name === 'Barr Smith Library');
    if (!f) return { terrain: !!m.getTerrain() };
    const pts = (f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates).flatMap((q) => q.flatMap((r) => r.slice(0, -1)));
    const t = m.queryTerrainElevation([pts.reduce((a, q) => a + q[0], 0) / pts.length, pts.reduce((a, q) => a + q[1], 0) / pts.length]);
    const p = f.properties;
    return { terrain: m.getTerrain()?.source === 'dem3d', expr: JSON.stringify(m.getPaintProperty('campus-bldg-3d', 'fill-extrusion-height')).includes('roof_ahd'),
      roof: t + Math.max(3, p.roof_ahd - p.ground_ctr_m), roof_ahd: p.roof_ahd, pitch: m.getPitch() }; })()`);
  check('CITY_EAST 3D: terrain on, Barr Smith Library roof at roof_ahd (+-1 m)', t3.terrain && t3.expr && t3.pitch > 49.9
    && Math.abs(t3.roof - t3.roof_ahd) < 1, `roof ${t3.roof?.toFixed(1)} m, roof_ahd ${t3.roof_ahd}`);
  await shot('live_CITY_EAST_3d');
  await ev(`document.getElementById('tilt').click()`);
  await sleep(900); await idle();
  check('CITY_EAST flat: terrain off, plain heights', await ev(`!campusnav.map.getTerrain() && campusnav.map.getPitch() < 1
    && !JSON.stringify(campusnav.map.getPaintProperty('campus-bldg-3d', 'fill-extrusion-height')).includes('roof_ahd')`));
  await shot('live_CITY_EAST_flat');

  // ---------- Phase 3a slice 2b: City West indoor buildings (published plan-derived data) ----------
  {
    await open('?campus=CITY_WEST');
    await waitFor('campusnav.state.indoors?.length >= 2', 20000).catch(() => {});
    const pair = await ev(`(() => { const L = campusnav.state.indoors; if (L.length < 2) return null;
      const pick = (b) => b.rooms.find((r) => r.level === Math.min(...b.levels) && !['circulation', 'stair', 'lift'].includes(r.category) && r.tier === 1);
      return [pick(L[0]).id, pick(L[1]).id, L.map((b) => b.code).join(',')]; })()`);
    check('CITY_WEST: indoor buildings published and loaded (two or more)', !!pair, pair?.[2] ?? 'none');
    for (const sf of [false, true]) {
      if (!pair) break;
      await open(`?campus=CITY_WEST&from=${pair[0]}&to=${pair[1]}${sf ? '&stepfree=1' : ''}`);
      await waitFor('campusnav.state.result?.found === true', 20000).catch(() => {});
      await tiles();
      ri = await routeInfo();
      const kinds = await ev(`(() => { const r = campusnav.state.result, g = campusnav.graph; return r?.found ? r.pieces.map((x) => x.kind) : []; })()`);
      check(`CITY_WEST indoor route ${pair[0]} -> ${pair[1]}${sf ? ' step-free' : ''}: via the outdoor network, leave and enter steps`,
        ri.found && ri.levels.split(',').includes('0') && ri.steps.some((x) => /^Leave /.test(x)) && ri.steps.some((x) => /^Enter /.test(x))
          && (!sf || !kinds.some((k) => /^stair|^steps$|^entrance_steps$/.test(k))),
        `${ri.summary}; ${ri.steps.length} steps`);
      await shot(`live_CITY_WEST_indoor${sf ? '_sf' : ''}`);
    }
    // Kaurna -> Jeffrey Smart (once JS is published): standard and step-free
    const hasJS = await ev(`campusnav.state.indoors.some((b) => b.code === 'JS')`);
    for (const sf of hasJS ? [false, true] : []) {
      await open(`?campus=CITY_WEST&from=K2-08&to=JS2-09A${sf ? '&stepfree=1' : ''}`);
      await waitFor('campusnav.state.result?.found === true', 20000).catch(() => {});
      await tiles();
      ri = await routeInfo();
      const kinds = await ev(`(() => { const r = campusnav.state.result; return r?.found ? r.pieces.map((x) => x.kind) : []; })()`);
      check(`CITY_WEST route K2-08 -> JS2-09A (Jeffrey Smart)${sf ? ' step-free' : ''}: leave Kaurna, outdoor network, enter Jeffrey Smart`,
        ri.found && ri.levels.split(',').includes('0') && ri.steps.some((x) => /^Leave Kaurna/.test(x))
          && ri.steps.some((x) => /^Enter Jeffrey Smart/.test(x))
          && (!sf || !kinds.some((k) => /^stair|^steps$|^entrance_steps$/.test(k))), `${ri.summary}; ${ri.steps.length} steps`);
      await shot(`live_CITY_WEST_k_js${sf ? '_sf' : ''}`);
    }
  }

  // ---------- network ----------
  const pm = [...statuses].filter(([u]) => u.endsWith('.pmtiles'));
  check('pmtiles served with HTTP Range (206)', pm.length >= 3 && pm.every(([, s]) => s.has(206) && [...s].every((x) => x === 206 || x === 200)),
    pm.map(([u, s]) => `${u.replace(/.*\/data\//, '')}: ${[...s].join('/')}`).join(', '));
  const bad = [...statuses].filter(([u, s]) => [...s].some((x) => x >= 400));
  // full buildings.geojson per campus; indoor index of campuses without published indoor data (City West: published)
  const expected404 = ([u, s]) => (/\/data\/campus\/[A-Z_]+\/buildings\.geojson$/.test(u)
    || (/\/data\/campus\/[A-Z_]+\/indoor\/index\.json$/.test(u) && !/CITY_WEST/.test(u))) && [...s].every((x) => x === 404);
  check('only the expected 404s (full buildings.geojson per campus, indoor index outside City West)', bad.every(expected404)
    && bad.filter(([u]) => /buildings\.geojson$/.test(u)).length === 6,
    bad.map(([u, s]) => `${u} ${[...s].join('/')}`).join(', '));
  check('no requests outside the github.io origin', external.size === 0, [...external].slice(0, 5).join(', '));
  check('no failed requests', failed.length === 0, failed.slice(0, 3).join(' || '));
  const unexpected = errors.filter((e) => !/404/.test(e) || !/buildings\.geojson|indoor\/index\.json/.test(e));
  check('no console errors / exceptions except the expected 404', unexpected.length === 0, unexpected.slice(0, 3).join(' || '));
  console.log(`requests: ${statuses.size} URLs; status counts: ${JSON.stringify([...statuses.values()].flatMap((s) => [...s]).reduce((a, x) => ((a[x] = (a[x] || 0) + 1), a), {}))}`);
} catch (e) {
  check('live check ran to completion', false, e.message.split('\n')[0]);
} finally {
  ws?.close(); proc.kill(); await sleep(500);
  try { rmSync(profile, { recursive: true, force: true }); } catch { /* Chrome may hold files */ }
}
for (const r of results) console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.detail ? `  [${r.detail}]` : ''}`);
const nf = results.filter((r) => !r.ok).length;
console.log(`live_check: ${results.length - nf}/${results.length} passed; screenshots in ${SHOTS}`);
process.exit(nf ? 1 : 0);
