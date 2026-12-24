// Round 16: browser check of a building's laser scan (3D photo view, camera window on a route) in headless Chrome via CDP.
//   node tests/scan_check.mjs [building code, default P] [from room] [to room] [screenshot folder]
// Needs data/pointcloud/<code>/ (scripts/pointcloud/build_cloud.py); without it: NOT RUN (exit 0), the app itself is ui_check's matter.
// Serves the repo itself on a free port. Exit code 1 = a check failed, 2 = no Chrome.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as sleep } from 'node:timers/promises';

const [CODE = 'P', FROM = 'P1-34', TO = 'P2-17'] = process.argv.slice(2);
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const SHOTS = process.argv[5] ?? join(ROOT, 'gis/footprints/qa/app/scan_latest/'); // gitignored
const manifest = join(ROOT, 'data/pointcloud', CODE, 'manifest.json');
if (!existsSync(manifest)) { console.log(`NOT RUN  no scan of ${CODE} (data/pointcloud/${CODE}/manifest.json)`); process.exit(0); }
const chrome = [process.env.CHROME_PATH, ...['ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'].map((v) => join(process.env[v] ?? '', 'Google/Chrome/Application/chrome.exe')),
  join(process.env['ProgramFiles(x86)'] ?? '', 'Microsoft/Edge/Application/msedge.exe')].find((p) => p && existsSync(p));
if (!chrome || typeof WebSocket === 'undefined') { console.log('NOT RUN  Chrome / Edge or Node >= 22 missing (set CHROME_PATH)'); process.exit(2); }
mkdirSync(SHOTS, { recursive: true });

const results = [];
const check = (name, ok, detail = '') => results.push({ name, ok: !!ok, detail: typeof detail === 'string' ? detail : JSON.stringify(detail) });

// ---------- files ----------
const man = JSON.parse(readFileSync(manifest, 'utf8')), dir = join(ROOT, 'data/pointcloud', CODE);
const files = Object.values(man.levels).flatMap((l) => [...l.tiles.map((t) => t.f), ...(l.floor ? [l.floor.f] : []), ...(l.aerial ? [l.aerial.f] : []), ...(l.walls ?? []).map((w) => w.f), ...l.panos.flatMap((p) => [`${p.f}.webp`, `${p.f}.png`])]);
const sizes = files.map((f) => (existsSync(join(dir, f)) ? statSync(join(dir, f)).size : -1));
check('every file of the manifest exists', sizes.every((s) => s > 0), `${files.length} files, ${(sizes.reduce((a, b) => a + b, 0) / 1e6).toFixed(1)} MB`);
const { aerial: air, roof } = man.levels[0] ?? {};
if (roof) {
  const at = (i) => roof.v.slice(i * 6, i * 6 + 5), inside = (x, y) => x >= air.x0 && x <= air.x1 && y >= air.y0 && y <= air.y1;
  check('roof: triangles complete, inside the aerial photo, 2 to 16 m high', roof.i.length % 3 === 0 && roof.v.length % 6 === 0
    && roof.i.every((i) => { const [x, y, z, u, v] = at(i); return inside(x, y) && inside(u, v) && z > 2 && z < 16; }), `${roof.i.length / 3} triangles`);
}
const faces = Object.entries(man.levels).flatMap(([l, e]) => (e.walls ?? []).flatMap((p) => p.walls.map((w) => ({ l: Number(l), p, w }))));
check('walls: upright rectangles with a part of their picture each', faces.length > 0 && faces.every(({ l, p, w: [ax, ay, bx, by, , , , , lo, hi, x0, y0, x1, y1] }) => Math.hypot(bx - ax, by - ay) > 0.05 && hi > lo
  && (l === 0 || (lo === 0 && hi === man.cut_m)) && x0 >= 0 && y0 >= 0 && x1 > x0 && y1 > y0 && x1 <= p.w && y1 <= p.h && Math.abs((x1 - x0) / (y1 - y0) / (Math.hypot(bx - ax, by - ay) / (hi - lo)) - 1) < 0.2), `${faces.length} walls`);
check('no file over 5 MB (public repo rule)', Math.max(...sizes) < 5e6, `largest ${(Math.max(...sizes) / 1e6).toFixed(2)} MB`);

// ---------- browser ----------
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.geojson': 'application/json',
  '.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml' };
const server = createServer((q, r) => {
  const f = join(ROOT, normalize(decodeURIComponent(new URL(q.url, 'http://x').pathname)).replace(/[\\/]$/, '/index.html'));
  if (!f.startsWith(ROOT) || !existsSync(f) || statSync(f).isDirectory()) { r.writeHead(404); r.end(); return; }
  const b = readFileSync(f), m = /bytes=(\d+)-(\d*)/.exec(q.headers.range ?? ''), type = { 'content-type': MIME[extname(f)] ?? 'application/octet-stream', 'accept-ranges': 'bytes' };
  if (m) { const a = Number(m[1]), z = Math.min(b.length - 1, m[2] ? Number(m[2]) : b.length - 1); r.writeHead(206, { ...type, 'content-range': `bytes ${a}-${z}/${b.length}` }); r.end(b.subarray(a, z + 1)); } else { r.writeHead(200, type); r.end(b); }
});
await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
const BASE = `http://127.0.0.1:${server.address().port}/`;
const work = mkdtempSync(join(tmpdir(), 'campusnav-scan-')), profile = join(work, 'profile'), errors = [];
const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
  '--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4', // a desktop with a mouse
  '--no-first-run', '--no-default-browser-check', 'about:blank'], { stdio: 'ignore' });
try {
  let port;
  for (let i = 0; i < 150 && !port; i++) { try { port = readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch { await sleep(100); } }
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener('open', r, { once: true }));
  let seq = 0; const pending = new Map();
  ws.addEventListener('message', (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id) { pending.get(msg.id)?.(msg); pending.delete(msg.id); }
    if (msg.method === 'Runtime.exceptionThrown') errors.push(msg.params.exceptionDetails.exception?.description ?? msg.params.exceptionDetails.text);
  });
  const send = (method, params = {}) => new Promise((res, rej) => { const id = ++seq; pending.set(id, (m) => (m.error ? rej(new Error(`${method}: ${m.error.message}`)) : res(m.result))); ws.send(JSON.stringify({ id, method, params })); });
  const ev = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
    return r.result.value;
  };
  const until = async (e, ms = 60000) => { for (const t = Date.now(); Date.now() - t < ms; await sleep(250)) if (await ev(e)) return true; return false; };
  const shot = async (n) => writeFileSync(join(SHOTS, `${n}.png`), Buffer.from((await send('Page.captureScreenshot')).data, 'base64'));
  const size = (width, height, mobile) => send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile });
  const slide = (d) => ev(`(() => { const s = document.getElementById('walk-pos'); s.value = ${d}; s.oninput(); })()`);
  const lit = (sel) => ev(`!!document.querySelector('${sel}').getClientRects().length`);
  // mean brightness spread of the camera picture: a grey or black window has none
  const picture = () => ev(`new Promise((ok) => requestAnimationFrame(() => { const v = document.getElementById('walk-view'), c = document.createElement('canvas'); c.width = 64; c.height = 40;
    campusnav.walk.view.show(campusnav.walk.pose); requestAnimationFrame(() => { const x = c.getContext('2d'); x.drawImage(v, 0, 0, 64, 40); const d = x.getImageData(0, 0, 64, 40).data; let s = 0, q = 0;
      for (let i = 0; i < d.length; i += 4) { s += d[i]; q += d[i] * d[i]; } const n = d.length / 4; ok(Math.sqrt(q / n - (s / n) ** 2)); }); }))`);
  await send('Page.enable'); await send('Runtime.enable');
  const open = async (query) => { await send('Page.navigate', { url: `${BASE}?campus=MAWSON_LAKES${query}` }); await sleep(500); };

  await size(1300, 900, false);
  await open(`&from=${FROM}&to=${TO}`);
  await until('window.campusnav?.state.result?.found'); await sleep(1500);
  const listed = (JSON.parse(readFileSync(join(ROOT, 'data/campuses.json'), 'utf8')).scans ?? []).includes(CODE);
  if (!listed) check('scan not listed in campuses.json: app as before', !(await lit('#viewsw')) && !(await lit('#walk')) && await lit('#tilt'));
  await open(`&scan=${CODE}&from=${FROM}&to=${TO}`);
  check('scan found, route with camera window', await until('!!window.campusnav?.walk?.line'));
  await sleep(2500);
  check('view switch 2D / 3D / Photo replaces the 3D button', await lit('#viewsw') && !(await lit('#tilt')));
  const len = await ev('campusnav.walk.prof.length'), seen = [];
  for (let d = 0; d <= len; d += Math.max(4, len / 12)) { await slide(d); await sleep(500); await until('!campusnav.walk.view.waiting', 8000); await sleep(400); seen.push([Math.round(d), await ev(`document.getElementById('walk-note').hidden`), Math.round(await picture())]); }
  check('camera window: pictures along the route', seen.filter(([, ok, sd]) => ok && sd > 8).length >= seen.length * 0.7, seen.map(([d, ok, sd]) => `${d} m ${ok ? sd : 'none'}`).join(', '));
  await slide(len * 0.3); await sleep(1500);
  await shot('camera');
  await slide(len); await sleep(800);
  check('map shows the floor of the place on the route', await ev(`campusnav.state.entered.find((e) => e.ind.code === '${CODE}').level === campusnav.walk.pose.level`));
  await slide(0);
  // photo view: from outside at any zoom; inside only after "Enter building"; outside again by the menu, or zoomed out
  const layer = `campusnav.scans.get('${CODE}').layer?.stats()`, inside = () => ev(`campusnav.state.entered.some((e) => e.ind.code === '${CODE}')`);
  const ready = () => until(`(() => { const s = ${layer}; return s && s.points > 0 && !s.waiting; })()`);
  const zoomTo = async (z) => { await ev(`void campusnav.map.jumpTo({ center: campusnav.scans.get('${CODE}').anchor, zoom: ${z} })`); await sleep(900); };
  const middle = () => ev(`(() => { const q = campusnav.map.project(campusnav.scans.get('${CODE}').anchor); return [q.x, q.y]; })()`);
  const mouse = (type, x, y, button = 'none') => send('Input.dispatchMouseEvent', { type, x, y, button, clickCount: button === 'none' ? 0 : 1 });
  const point = async (x, y) => { await mouse('mouseMoved', x + 3, y); await mouse('mouseMoved', x, y); await sleep(700); };
  const click = async (x, y, button) => { await mouse('mousePressed', x, y, button); await mouse('mouseReleased', x, y, button); await sleep(700); };
  const buttons = (sel) => ev(`[...document.querySelectorAll('${sel} button:not(.maplibregl-popup-close-button)')].map((b) => b.textContent)`);
  await ev(`document.querySelector('[data-view=photo]').click()`); await sleep(1000);
  await ready();
  const out = await ev(layer);
  check('photo view: the building from outside with its surroundings', out.level === 0 && out.points > 0 && !out.failed && !(await inside()), out);
  await zoomTo(17); await ready();
  const wide = await ev(layer);
  await zoomTo(20.8); await ready();
  const close = await ev(layer), { lod_m: gaps } = man.levels[0];
  check('photo view: closer, finer points', close.finest === gaps.at(-1) && wide.finest > close.finest && !close.failed, [wide, close]);
  await shot('photo_close');
  await zoomTo(18.4); await ready();
  await shot('photo_outside');
  if (air) { // seen from above, the whole area of the aerial photo is covered: nothing of the base map shows through
    await ev(`void campusnav.map.jumpTo({ center: campusnav.scans.get('${CODE}').anchor, zoom: 18.3, pitch: 0, bearing: 0, padding: { left: 0, top: 0, right: 0, bottom: 0 } })`);
    await sleep(900); await ready(); await sleep(600);
    const png = (await send('Page.captureScreenshot')).data;
    const gap = await ev(`(async () => {
      const s = campusnav.scans.get('${CODE}'), at = (x, y) => campusnav.map.project([s.anchor[0] + x / s.kx, s.anchor[1] + y / s.ky]), a = at(${air.x0}, ${air.y1}), b = at(${air.x1}, ${air.y0});
      const im = await createImageBitmap(await (await fetch('data:image/png;base64,${png}')).blob()), c = new OffscreenCanvas(im.width, im.height), g = c.getContext('2d'); g.drawImage(im, 0, 0);
      const x0 = Math.max(400, Math.ceil(a.x) + 2), y0 = Math.max(80, Math.ceil(a.y) + 2), w = Math.min(im.width - 60, Math.floor(b.x) - 2) - x0, h = Math.min(im.height, Math.floor(b.y) - 2) - y0;
      const d = g.getImageData(x0, y0, w, h).data; let n = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] > 225 && d[i + 1] > 225 && d[i + 2] > 215 && Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) < 14) n++;
      return [w, h, n / (w * h)]; })()`);
    const { pictures } = await ev(layer);
    check('photo view: aerial photo on the roof and wherever the scan has no ground', pictures === 2 + man.levels[0].walls.length && gap[2] < 0.02, { pictures, part: gap });
    await shot('photo_above');
  }
  const cards = [];
  for (const z of [15.5, 17, 19.5]) {
    await zoomTo(z);
    await point(...await middle());
    cards.push([z, await inside(), await buttons('.bcard')]);
    await point(20, 20); await sleep(500);
  }
  check('photo view: at any zoom from outside, "Enter building" while the pointer is over it', cards.every(([, n, b]) => !n && b.join() === 'Enter building') && !(await buttons('.bcard')).length, cards);
  const enter = async () => { await zoomTo(18.4); await point(...await middle()); await ev(`document.querySelector('.bcard .enter').click()`); await sleep(1500); await ready(); };
  await enter();
  const st = await ev(layer);
  check('Enter building: the scanned floor alone, without the surroundings', await inside() && st.level > 0 && st.points > 0 && !st.failed, st);
  await shot('photo');
  const numbers = () => ev(`[...document.querySelectorAll('.label')].map((e) => e.textContent)`);
  await point(20, 20);
  const none = await numbers(), [mx, my] = await middle();
  await point(mx, my);
  const one = await numbers();
  check('photo view: no room numbers but the one under the pointer', !none.length && one.length === 1 && one[0].startsWith(CODE), [none, one]);
  await click(mx, my, 'right');
  const menu = await buttons('.pmenu');
  await shot('photo_menu');
  await ev(`document.querySelector('.pmenu .exit').click()`); await sleep(800);
  check('right click in the building: "Exit building" below the two route buttons leads outside', menu.join() === 'Route from here,Route to here,Exit building' && !(await inside()) && (await ev(layer)).level === 0, menu);
  await enter();
  const before = await inside();
  await zoomTo(16.8); const far = await inside();
  await zoomTo(19); const near = await inside();
  check('zoomed out: outside again, and it stays so when zooming in', before && !far && !near && (await ev(layer)).level === 0, [before, far, near]);
  await ev(`document.querySelector('[data-view="3d"]').click()`); await sleep(900);
  check('back to 3D: the floors as before', await inside() && await ev(`!campusnav.map.getLayer('photo-${CODE}')`));
  await ev(`document.querySelector('[data-view="2d"]').click()`); await sleep(1200);
  check('back to 2D: flat, scan layer removed', await ev(`campusnav.map.getPitch() < 1 && !campusnav.map.getLayer('photo-${CODE}')`));
  if (CODE === 'P') { // a corridor north of the teaching rooms, seen from the south: their walls stand before the route, but are see-through
    await open('&scan=P&from=P1-45&to=P1-36');
    await until('!!window.campusnav?.walk?.line'); await sleep(2500);
    await ev(`document.querySelector('[data-view=photo]').click()`); await sleep(1000);
    await enter();
    const band = async (pitch) => {
      await ev(`(() => { const s = campusnav.scans.get('P'); campusnav.map.jumpTo({ center: [s.anchor[0] + 6 / s.kx, s.anchor[1] + 10 / s.ky], zoom: 19.6, pitch: ${pitch}, bearing: 0 }); })()`); await sleep(900); await ready(); await sleep(500);
      const png = (await send('Page.captureScreenshot')).data;
      return ev(`(async () => { const im = await createImageBitmap(await (await fetch('data:image/png;base64,${png}')).blob()), c = new OffscreenCanvas(im.width, im.height), g = c.getContext('2d'); g.drawImage(im, 0, 0);
        const d = g.getImageData(380, 0, im.width - 380, im.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] > 190 && d[i + 1] < 60 && d[i + 2] > 90 && d[i + 2] < 190) n++; return n; })()`);
    };
    const [above, tilted] = [await band(0), await band(50)];
    check('the route is seen through the walls that stand before it', above > 1000 && tilted > 0.35 * above, [above, tilted]);
    await shot('photo_route');
  }
  await size(390, 844, true);
  await open(`&scan=${CODE}&from=${FROM}&to=${TO}`);
  await until('!!window.campusnav?.walk?.line'); await sleep(3000);
  const at = await ev(`['walk-view', 'walk-pos', 'panel'].map((i) => { const b = document.getElementById(i).getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)]; })`);
  check('phone: picture and slider together above the screen edge', at[0][0] >= at[2][0] && at[1][1] <= 844, at);
  await shot('phone');
  check('no script errors', !errors.length, errors.slice(0, 3).join(' | '));
  ws.close();
} catch (e) { check('run', false, e.message); }
proc.kill(); server.close(); await sleep(300);
try { rmSync(work, { recursive: true, force: true }); } catch { /* still in use on Windows */ }
for (const r of results) console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.detail ? `  (${r.detail})` : ''}`);
const bad = results.filter((r) => !r.ok).length;
console.log(`scan_check: ${results.length - bad}/${results.length} passed${bad ? `, ${bad} FAILED` : ''}; screenshots in ${SHOTS}`);
process.exit(bad ? 1 : 0);
