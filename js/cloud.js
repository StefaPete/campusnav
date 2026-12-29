// Rounds 16 and 17: 3D photo view. A building as its coloured laser scan, a MapLibre custom layer without any library.
// Data: data/pointcloud/<code>/manifest.json (scripts/pointcloud/build_cloud.py). Per floor: pictures of the floor and of the walls, and what stands in
// the rooms as points; level 0: the building from outside with its surroundings (facade, ground, trees), an aerial photo under it and on the roof.
// Indoors the points are drawn as splats (Round 18, js/splats.js), outdoors as dots. They are a pyramid of tiles: every level stands alone, and the view
// takes at each place the one whose points lie about a pixel apart.
// Walls, and points that belong to them, are drawn only from the side they face, so near walls never hide what is behind them.

import { splatPool, unpackSplats } from './splats.js';

export async function loadScan(code, base) {
  const dir = new URL(`pointcloud/${code}/`, base).href;
  const man = await fetch(`${dir}manifest.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  return man?.version === 3 ? joinGround({ ...man, dir }) : null;
}
// the camera window's pictures of the lowest floor and of the surroundings are one set: doors are seen through from both sides
export function joinGround(scan) {
  const low = scan.levels[Math.min(...Object.keys(scan.levels).map(Number).filter((l) => l > 0))], out = scan.levels[0];
  if (low && out) low.panos = out.panos = [...low.panos, ...out.panos];
  return scan;
}

// tile file (gzip inside, see scripts/pointcloud/tiles.py) -> interleaved buffer: x, y, z, 0 as uint16, r, g, b, mark as uint8 (12 bytes)
export const STRIDE = 12;
export function unpackTile(u8, n) {
  const buf = new ArrayBuffer(n * STRIDE), q = new Uint16Array(buf), c = new Uint8Array(buf), un = (v) => (v >>> 1) ^ -(v & 1);
  for (let a = 0; a < 3; a++) {
    const lo = 2 * a * n, hi = lo + n;
    for (let i = 0, v = 0; i < n; i++) { v += un(u8[lo + i] + (u8[hi + i] << 8)); q[i * 6 + a] = v; }
  }
  const full = (v) => (v << 2) | (v >> 4);
  for (let i = 0, g = 0, r = 0, b = 0, o = 8; i < n; i++, o += STRIDE) {
    g += un(u8[6 * n + i]); r += un(u8[7 * n + i]); b += un(u8[8 * n + i]);
    c[o] = full(g + r); c[o + 1] = full(g); c[o + 2] = full(g + b); c[o + 3] = u8[9 * n + i];
  }
  return buf;
}
export async function fetchTile(url, n, unpack = unpackTile) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  const s = r.body.pipeThrough(new DecompressionStream('gzip'));
  return unpack(new Uint8Array(await new Response(s).arrayBuffer()), n);
}

// a coarse tile knows the finer ones in its place (tiles are as large as those of the level before, or half as large); returns the coarsest
export function linkTiles({ tiles, tile_m: size }, level) {
  const at = new Map(tiles.map((t) => [`${t.lod}_${t.x}_${t.y}`, Object.assign(t, { finer: [], level })])), first = [];
  for (const t of tiles) {
    const s = size[t.lod - 1];
    t.up = at.get(`${t.lod - 1}_${Math.floor(t.x / s) * s}_${Math.floor(t.y / s) * s}`);
    (t.up ? t.up.finer : first).push(t);
  }
  return first;
}
// tiles to draw: beginning with the coarsest, the one whose points lie farthest apart on the screen gives way to the finer ones, until they lie at
// most 'gap' px apart everywhere or the budget of points is used up. ppm(tile): px per metre at its nearest place, 0: not in the view
export function wantedTiles(first, spacing, { ppm, gap, budget }) {
  const seen = (list) => list.map((t) => ({ t, ppm: ppm(t) })).filter((w) => w.ppm), px = (w) => spacing[w.t.lod] * w.ppm;
  const count = (list) => list.reduce((s, w) => s + w.t.n, 0), done = [], open = seen(first);
  let sum = count(open);
  while (open.length) {
    const [w] = open.splice(open.reduce((m, o, i) => (px(o) > px(open[m]) ? i : m), 0), 1), finer = w.t.finer.length && px(w) > gap ? seen(w.t.finer) : [];
    if (finer.length && sum - w.t.n + count(finer) <= budget) { sum += count(finer) - w.t.n; open.push(...finer); } else done.push(w);
  }
  return done.sort((a, b) => b.ppm - a.ppm).map((w) => w.t);
}
// what is drawn while tiles are still missing: in their place the finer ones, if they are all there, else the next coarser one
export function drawnTiles(want, ready) {
  const finer = (t) => { const all = t.finer.flatMap((f) => (ready(f) ? [f] : finer(f) ?? [null])); return all.length && !all.includes(null) ? all : null; };
  const coarser = (t) => { for (let u = t.up; u; u = u.up) if (ready(u)) return [u]; return []; };
  const out = new Set(want.flatMap((t) => (ready(t) ? [t] : finer(t) ?? coarser(t))));
  for (const t of out) for (let u = t.up; u; u = u.up) if (out.has(u)) { out.delete(t); break; }
  return [...out];
}

// points; mark: 1..32 the side an upright surface faces (clockwise from north), 33 leaves
const DOTS_VS = `#version 300 es
uniform mat4 u_m; uniform vec4 u_tile; uniform vec3 u_eye; uniform float u_px, u_size, u_lift;
in vec3 a_p; in vec4 a_c; out vec3 v_c; flat out vec3 v_s;
void main() {
  vec3 p = vec3(u_tile.xy, u_tile.w) + a_p * u_tile.z, e = u_eye - p;
  float n = floor(a_c.a * 255.0 + 0.5), az = (n - 0.5) / 32.0 * 6.2831853, h = fract(float(gl_VertexID) * 0.61803399);
  bool leaf = n > 32.5;
  if (n > 0.5 && !leaf && dot(vec2(sin(az), cos(az)), e.xy) < 0.0) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; }
  p += e * min(0.5, u_lift / length(e)); // before the walls of the plan or of the building's body, which lie in the same place
  gl_Position = u_m * vec4(p, 1.0);
  float s = clamp(u_size * u_px / gl_Position.w, 1.5, 64.0);
  bool shaped = leaf && s > 3.0;
  gl_PointSize = shaped ? s * 1.5 : s;
  v_s = vec3(s, shaped ? vec2(cos(h * 6.2831853), sin(h * 6.2831853)) : vec2(0.0));
  v_c = a_c.rgb * (leaf ? 0.88 + 0.24 * fract(h * 7.0) : 1.0);
}`;
const DOTS_FS = `#version 300 es
precision mediump float; in vec3 v_c; flat in vec3 v_s; out vec4 o;
void main() {
  vec2 q = gl_PointCoord - 0.5;
  if (v_s.y != 0.0 || v_s.z != 0.0) { q = vec2(q.x * v_s.y + q.y * v_s.z, q.y * v_s.y - q.x * v_s.z); if (dot(q * q, vec2(4.0, 16.0)) > 1.0) discard; }
  else if (v_s.x > 5.0 && dot(q, q) > 0.25) discard;
  o = vec4(v_c, 1.0);
}`;
// a picture of the floor or the ground; u_soft: it fades into the picture under it
const FLOOR_VS = `#version 300 es
uniform mat4 u_m; uniform vec4 u_box; in vec2 a_q; out vec2 v_t;
void main() { v_t = vec2(a_q.x, 1.0 - a_q.y); gl_Position = u_m * vec4(mix(u_box.xy, u_box.zw, a_q), 0.02, 1.0); }`;
const FLOOR_FS = `#version 300 es
precision mediump float; uniform sampler2D u_s; uniform float u_soft; in vec2 v_t; out vec4 o;
void main() { vec4 c = texture(u_s, v_t); if (c.a < 0.5 && u_soft < 0.5) discard; o = vec4(c.rgb, max(c.a, 1.0 - u_soft)); }`;
// walls and roof: triangles with a picture. a_t: place in it, brightness (-1: the light top of a wall); a_n: direction the wall faces, its distance
const MESH_VS = `#version 300 es
uniform mat4 u_m; uniform vec3 u_eye; uniform float u_lift; in vec3 a_p, a_t, a_n; out vec3 v_t;
void main() {
  vec3 e = u_eye - a_p;
  v_t = a_t; gl_Position = dot(a_n.xy, u_eye.xy) < a_n.z ? vec4(2.0, 2.0, 2.0, 1.0) : u_m * vec4(a_p + e * min(0.5, u_lift / length(e)), 1.0);
}`;
const MESH_FS = `#version 300 es
precision mediump float; uniform sampler2D u_s; uniform float u_clear; in vec3 v_t; out vec4 o;
void main() { vec4 c = texture(u_s, v_t.xy); if (c.a < 0.5) discard; o = vec4(v_t.z < 0.0 ? mix(c.rgb, vec3(0.96, 0.96, 0.95), 0.8) : c.rgb * v_t.z, u_clear); }`;

export function program(gl, vs, fs, attribs) {
  const p = gl.createProgram();
  for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    gl.attachShader(p, s);
  }
  attribs.forEach((a, i) => gl.bindAttribLocation(p, i, a));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  const u = {};
  for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) { const { name } = gl.getActiveUniform(p, i); u[name] = gl.getUniformLocation(p, name); }
  return { p, u };
}
export const mul = (a, b) => { // column-major 4 x 4, double precision
  const o = new Float64Array(16);
  for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
  return o;
};
// smallest distance (clip w) of a box from the viewer, 0: outside the view. m: local metres -> clip coordinates
function boxDepth(m, x0, y0, x1, y1, z) {
  let near = Infinity, l = 0, r = 0, b = 0, t = 0, behind = 0;
  for (let i = 0; i < 8; i++) {
    const p = [i & 1 ? x1 : x0, i & 2 ? y1 : y0, i & 4 ? z : 0, 1], [x, y, w] = [0, 1, 3].map((k) => m[k] * p[0] + m[4 + k] * p[1] + m[8 + k] * p[2] + m[12 + k]);
    near = Math.min(near, w); l += x < -w; r += x > w; b += y < -w; t += y > w; behind += w <= 0;
  }
  return [l, r, b, t, behind].includes(8) ? 0 : Math.max(near, 1e-9);
}
// walls (see scripts/pointcloud/surfaces.py): each a rectangle with its part of the picture; indoors also the top, as thick as a wall
function wallMesh({ w, h, walls }, tops) {
  const v = [], ix = [];
  for (const [ax, ay, bx, by, cx, cy, dx, dy, lo, hi, l, t, r, b] of walls) {
    const len = Math.hypot(bx - ax, by - ay), nx = (ay - by) / len, ny = (bx - ax) / len, put = (x, y, z, px, py, light) => v.push(x, y, z, px / w, py / h, light, nx, ny, nx * ax + ny * ay);
    const four = (n = v.length / 9) => ix.push(n, n + 1, n + 2, n + 2, n + 1, n + 3);
    four(); put(ax, ay, lo, l, b, 1); put(bx, by, lo, r, b, 1); put(ax, ay, hi, l, t, 1); put(bx, by, hi, r, t, 1);
    if (tops) { four(); put(ax, ay, hi, l, t + 1.5, -1); put(bx, by, hi, r, t + 1.5, -1); put(cx, cy, hi, l, t + 1.5, -1); put(dx, dy, hi, r, t + 1.5, -1); }
  }
  return { v, i: ix };
}
const roofMesh = ({ v, i }, { x0, y0, x1, y1 }) => ({ i, v: Array.from({ length: v.length / 6 }, (_, k) => v.slice(k * 6, k * 6 + 6))
  .flatMap(([x, y, z, tx, ty, light]) => [x, y, z, (tx - x0) / (x1 - x0), (y1 - ty) / (y1 - y0), light, 0, 0, 0]) });

const DEG = Math.PI / 180, LOADS = 8, GAP = 1.4, SIZE = 1.4; // points are drawn at most about GAP px apart, SIZE times as large as their spacing
const SOFT_GAP = 1.5, SOFT_SHARE = 0.43; // splats: twice as far apart look the same, and fewer of them are drawn at a time
// scan: loadScan(); shown(): {level, base (m above ground), glass: walls are seen through} or null; eye(): viewer in the scan's local metres;
// budget: most points at a time
export function photoLayer(scan, { id, shown, eye, budget }) {
  const lat = scan.anchor[1], k = 1 / (360 * scan.kx); // local metre in map units (mercator 0..1), the same in x, y and height
  const ax = scan.anchor[0] / 360 + 0.5, ay = 0.5 - Math.log(Math.tan(Math.PI / 4 + (lat * DEG) / 2)) / (2 * Math.PI);
  const tiles = new Map(), photos = new Map(), meshes = new Map(), first = {}, queue = [], ready = (t) => { const e = tiles.get(t.f); return !!(e?.vao || e?.soft); };
  let map, gl, dots, floor, mesh, quad, sharp, pool, busy = 0, failed = 0, points = 0, frame = 0, finest = Infinity;
  const layer = {
    id, type: 'custom', renderingMode: '3d',
    stats: () => ({ level: shown()?.level ?? null, points, pictures: [...photos.values()].filter((p) => p.tex).length, loaded: [...tiles.values()].filter((t) => t.vao || t.soft).length, splats: pool?.count() ?? 0, waiting: queue.length + busy, failed,
      finest: finest === Infinity ? null : finest }),
    onAdd(m, g) {
      map = m; gl = g; sharp = gl.getExtension('EXT_texture_filter_anisotropic');
      dots = program(gl, DOTS_VS, DOTS_FS, ['a_p', 'a_c']);
      floor = program(gl, FLOOR_VS, FLOOR_FS, ['a_q']);
      mesh = program(gl, MESH_VS, MESH_FS, ['a_p', 'a_t', 'a_n']);
      quad = gl.createVertexArray();
      gl.bindVertexArray(quad);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);
    },
    onRemove() { // what is still on its way finds its place gone (pump, loadPhoto)
      for (const f of [...tiles.keys()]) drop(f);
      for (const p of photos.values()) if (p.tex) gl.deleteTexture(p.tex);
      for (const { vao, buffers } of meshes.values()) { gl.deleteVertexArray(vao); buffers.forEach((b) => gl.deleteBuffer(b)); }
      for (const { p } of [dots, floor, mesh]) gl.deleteProgram(p);
      pool?.destroy();
      photos.clear(); meshes.clear(); queue.length = 0;
    },
    render(g, args) {
      const f = shown(), level = f && scan.levels[f.level];
      if (!level) return;
      const c = map.getCenter(), zoom = map.getZoom(), pxPerM = 512 * 2 ** zoom * k;
      const main = args.defaultProjectionData.mainMatrix, e = eye(), dpr = map.getPixelRatio?.() ?? window.devicePixelRatio;
      const m = mul(main, [k, 0, 0, 0, 0, -k, 0, 0, 0, 0, k, 0, ax, ay, f.base * k, 1]);
      // clip w is the distance in px at the map's scale: px per metre at the centre x the centre's w
      const cx = c.lng / 360 + 0.5, cy = 0.5 - Math.log(Math.tan(Math.PI / 4 + (c.lat * DEG) / 2)) / (2 * Math.PI);
      const far = pxPerM * (main[3] * cx + main[7] * cy + main[15]);
      const soft = level.splats, want = wantedTiles(first[f.level] ??= linkTiles(level, f.level), level.lod_m, { gap: (soft ? SOFT_GAP : GAP) / Math.sqrt(Math.min(2, dpr)), budget: soft ? budget * SOFT_SHARE : budget,
        ppm: (t) => { const s = level.tile_m[t.lod], w = boxDepth(m, t.x, t.y, t.x + s, t.y + s, t.z); return w && far / w; } });
      ask(want, f.level);
      gl.enable(gl.DEPTH_TEST); gl.depthMask(true); gl.depthFunc(gl.LEQUAL); gl.disable(gl.BLEND); gl.disable(gl.CULL_FACE); gl.disable(gl.STENCIL_TEST);
      const lift = f.level ? 0.06 : 0.6, use = (pr, pic) => {
        gl.useProgram(pr.p);
        gl.uniformMatrix4fv(pr.u.u_m, false, new Float32Array(m));
        if (pr.u.u_eye) { gl.uniform3f(pr.u.u_eye, e[0], e[1], e[2] - f.base); gl.uniform1f(pr.u.u_lift, lift); }
        if (pr.u.u_box) gl.uniform4f(pr.u.u_box, pic.x0, pic.y0, pic.x1, pic.y1);
        if (pic) { gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, pic.tex); gl.uniform1i(pr.u.u_s, 0); }
      };
      const under = f.level ? null : photos.get('aerial');
      gl.depthMask(!!f.level); // nothing lies under the ground, and its two pictures lie in one plane
      for (const pic of [under, photos.get(level.floor?.f)]) if (pic?.tex) {
        use(floor, pic);
        const fade = pic !== under && !!under?.tex;
        gl.uniform1f(floor.u.u_soft, fade ? 1 : 0);
        if (fade) { gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE); }
        gl.bindVertexArray(quad); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        gl.disable(gl.BLEND);
      }
      gl.depthMask(true);
      const surfaces = (keys, clear) => { for (const [key, make] of keys) if (photos.get(key)?.tex) {
        use(mesh, photos.get(key));
        gl.uniform1f(mesh.u.u_clear, clear);
        const { vao, n } = meshes.get(key) ?? addMesh(key, make());
        gl.bindVertexArray(vao); gl.drawElements(gl.TRIANGLES, n, gl.UNSIGNED_INT, 0);
      } };
      const walls = (level.walls ?? []).map((w) => [w.f, () => wallMesh(w, !!f.level)]);
      if (level.roof) surfaces([['aerial', () => roofMesh(level.roof, level.aerial)]], 1);
      if (!f.glass) surfaces(walls, 1);
      const now = drawnTiles(want, ready);
      frame++;
      for (const t of now) tiles.get(t.f).used = frame;
      if (soft) pool?.draw(m, [e[0], e[1], e[2] - f.base], [gl.drawingBufferWidth, gl.drawingBufferHeight], now.map((t) => t.f), f.level, lift / 2);
      else { use(dots); gl.uniform1f(dots.u.u_px, far * dpr); }
      for (const t of soft ? [] : now) {
        const gap = level.lod_m[t.lod], entry = tiles.get(t.f);
        gl.uniform4f(dots.u.u_tile, t.x, t.y, gap / level.parts, level.z0);
        gl.uniform1f(dots.u.u_size, gap * SIZE);
        gl.bindVertexArray(entry.vao);
        gl.drawArrays(gl.POINTS, 0, t.n);
      }
      if (f.glass) { // last, and without depth: the route is drawn after this layer
        gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE); gl.depthMask(false);
        surfaces(walls, 0.45);
        gl.disable(gl.BLEND); gl.depthMask(true);
      }
      gl.bindVertexArray(null);
      points = now.reduce((s, t) => s + t.n, 0);
      finest = Math.min(...now.map((t) => level.lod_m[t.lod]));
      tidy();
    },
  };
  function drop(f) { const t = tiles.get(f); if (t.soft) pool.drop(f); if (t.vao) { gl.deleteVertexArray(t.vao); gl.deleteBuffer(t.vbo); } tiles.delete(f); }
  function tidy() { // memory: tiles not drawn for the longest time go
    const there = [...tiles].filter(([, t]) => t.vao || t.soft);
    let held = there.reduce((s, [, t]) => s + t.n / (t.soft ? SOFT_SHARE : 1), 0);
    if (held < 2 * budget) return;
    for (const [f, t] of there.sort((a, b) => a[1].used - b[1].used)) if (held > 1.6 * budget && t.used < frame && t.lod) { held -= t.n / (t.soft ? SOFT_SHARE : 1); drop(f); }
  }
  function ask(want, level) {
    const l = scan.levels[level];
    for (const p of [l.floor, l.aerial, ...(l.walls ?? [])]) if (p) loadPhoto(p === l.aerial ? 'aerial' : p.f, p);
    queue.length = 0; // what is not needed any more is not loaded
    queue.push(...[...first[level], ...want.filter((t) => t.up)].filter((t) => !tiles.has(t.f)));
    pump();
  }
  function pump() {
    while (busy < LOADS && queue.length) {
      const t = queue.shift(), entry = { n: t.n, lod: t.lod, used: frame }, level = scan.levels[t.level];
      tiles.set(t.f, entry);
      busy++;
      fetchTile(scan.dir + t.f, t.n, level.splats ? unpackSplats : unpackTile).then((buf) => {
        if (tiles.get(t.f) !== entry) return;
        if (level.splats) {
          pool ??= splatPool(gl, 2.4 * budget * SOFT_SHARE, () => map.triggerRepaint());
          const add = () => pool.add(t.f, buf, { x: t.x, y: t.y, z: level.z0, step: level.lod_m[t.lod] / level.parts });
          const old = [...tiles].filter(([, o]) => o.soft && o.used < frame).sort((x, y) => y[1].used - x[1].used);
          while (!(entry.soft = add()) && old.length) drop(old.pop()[0]); // full: what was not drawn for the longest time goes
          return;
        }
        entry.vao = gl.createVertexArray();
        entry.vbo = gl.createBuffer();
        gl.bindVertexArray(entry.vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, entry.vbo);
        gl.bufferData(gl.ARRAY_BUFFER, buf, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.UNSIGNED_SHORT, false, STRIDE, 0);
        gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, STRIDE, 8);
        gl.bindVertexArray(null);
      }).catch(() => { failed++; }).finally(() => { busy--; map.triggerRepaint(); pump(); });
    }
  }
  function addMesh(key, { v, i }) {
    const vao = gl.createVertexArray(), buffers = [gl.createBuffer(), gl.createBuffer()];
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffers[0]);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(v), gl.STATIC_DRAW);
    for (const a of [0, 1, 2]) { gl.enableVertexAttribArray(a); gl.vertexAttribPointer(a, 3, gl.FLOAT, false, 36, 12 * a); }
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, buffers[1]);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(i), gl.STATIC_DRAW);
    meshes.set(key, { vao, buffers, n: i.length });
    return meshes.get(key);
  }
  function loadPhoto(key, { f, x0, y0, x1, y1 }) {
    if (photos.has(key)) return;
    const box = { x0, y0, x1, y1 };
    photos.set(key, box);
    const as = { premultiplyAlpha: 'none', colorSpaceConversion: 'none' }, most = Math.min(gl.getParameter(gl.MAX_TEXTURE_SIZE), budget < 2e6 ? 2048 : 8192); // phones: half as sharp
    fetch(scan.dir + f).then((r) => r.blob()).then((b) => createImageBitmap(b, as)).then((im) => (im.width > most ? createImageBitmap(im, { ...as, resizeWidth: most, resizeQuality: 'medium' }) : im)).then((im) => {
      if (photos.get(key) !== box) return;
      box.tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, box.tex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, im);
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      if (sharp) gl.texParameterf(gl.TEXTURE_2D, sharp.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(8, gl.getParameter(sharp.MAX_TEXTURE_MAX_ANISOTROPY_EXT))); // walls and floors seen at a flat angle
      gl.bindTexture(gl.TEXTURE_2D, null);
      map.triggerRepaint();
    }).catch(() => { failed++; });
  }
  return layer;
}
