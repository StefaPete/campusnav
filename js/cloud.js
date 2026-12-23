// Round 16: 3D photo view. The entered building's corridors as their coloured laser scan, a MapLibre custom layer without any library.
// Data: data/pointcloud/<code>/manifest.json (scripts/pointcloud/build_cloud.py): per floor a picture of the floor surface and point
// tiles in additive levels of detail; level 0: the surroundings (ground, trees, neighbours). Points of upright surfaces know which way
// they face: those facing away from the viewer are not drawn, so near walls never hide the corridor behind them. Of the surroundings,
// whatever stands between the viewer and the building's floor is left out.

export async function loadScan(code, base) {
  const dir = new URL(`pointcloud/${code}/`, base).href;
  const man = await fetch(`${dir}manifest.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  return man?.version === 2 ? joinGround({ ...man, dir }) : null;
}
// the camera window's pictures of the lowest floor and of the surroundings are one set: doors are seen through from both sides
export function joinGround(scan) {
  const low = scan.levels[Math.min(...Object.keys(scan.levels).map(Number).filter((l) => l > 0))], out = scan.levels[0];
  if (low && out) low.panos = out.panos = [...low.panos, ...out.panos];
  return scan;
}

// tile file (gzip inside, see build_cloud.py pack) -> interleaved buffer: x, y, z, 0 as uint16, r, g, b, facing as uint8 (12 bytes)
export const STRIDE = 12;
export function unpackTile(u8, n) {
  const buf = new ArrayBuffer(n * STRIDE), q = new Uint16Array(buf), c = new Uint8Array(buf);
  for (let a = 0; a < 3; a++) {
    const lo = 2 * a * n, hi = lo + n;
    for (let i = 0, v = 0; i < n; i++) { v = (v + u8[lo + i] + (u8[hi + i] << 8)) & 65535; q[i * 6 + a] = v; }
  }
  for (let a = 0; a < 4; a++) for (let i = 0, v = 0, o = (6 + a) * n; i < n; i++) { v = (v + u8[o + i]) & 255; c[i * STRIDE + 8 + a] = v; }
  return buf;
}
export async function fetchTile(url, n) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  const s = r.body.pipeThrough(new DecompressionStream('gzip'));
  return unpackTile(new Uint8Array(await new Response(s).arrayBuffer()), n);
}

// tiles to load, most useful first: coarse before fine, the floor before the surroundings, near the view centre first; a finer level only
// when the coarser one's points would stand more than about a pixel apart (ppm: pixels per metre); within a point budget
export function wantedTiles(floors, { ppm, at, budget }) {
  const all = floors.flatMap(({ level, tiles, lod_m: gap, tile_m: s }) => tiles.filter((t) => !t.lod || gap[t.lod - 1] * ppm > 0.8)
    .map((t) => ({ t, level, d: Math.hypot(Math.max(0, Math.abs(t.x + s / 2 - at[0]) - s / 2), Math.max(0, Math.abs(t.y + s / 2 - at[1]) - s / 2)) })))
    .filter((w) => w.t.lod < 2 || w.d < 45);
  const rank = (w) => w.t.lod + (w.level === 0 ? 0.5 : 0);
  all.sort((a, b) => rank(a) - rank(b) || a.d - b.d);
  let sum = 0;
  return all.filter((w) => (sum += w.t.n) <= budget || w.t.lod === 0);
}

const VS = `#version 300 es
uniform mat4 u_m; uniform vec4 u_tile, u_box, u_half; uniform vec2 u_z; uniform vec3 u_eye; uniform float u_px, u_size;
in vec3 a_p; in vec4 a_c; out vec3 v_c; flat out float v_s;
void main() {
  vec3 p = vec3(u_tile.xy + a_p.xy * u_tile.z, u_z.x + a_p.z * u_z.y), e = u_eye - p;
  float n = a_c.a * 255.0;
  if (u_half.x > 0.0 && p.z > u_half.z && e.z > 0.0) { // surroundings: does the line of sight through the point meet the building's floor?
    vec2 g = p.xy - e.xy * (p.z - u_half.z) / e.z - u_box.xy;
    if (abs(dot(g, u_box.zw)) < u_half.x && abs(dot(g, vec2(-u_box.w, u_box.z))) < u_half.y) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; }
  }
  if (n > 0.5) { float az = (n - 1.0) / 255.0 * 6.2831853; if (dot(vec2(sin(az), cos(az)), e.xy) < 0.0) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; } }
  p += e * min(0.5, 0.06 / length(e)); // before the plan's walls, which lie in the same faces
  gl_Position = u_m * vec4(p, 1.0);
  v_s = clamp(u_size * u_px / gl_Position.w, 1.5, 48.0);
  gl_PointSize = v_s; v_c = a_c.rgb;
}`;
const FS = `#version 300 es
precision mediump float; in vec3 v_c; flat in float v_s; out vec4 o;
void main() { vec2 q = gl_PointCoord - 0.5; if (v_s > 5.0 && dot(q, q) > 0.25) discard; o = vec4(v_c, 1.0); }`;
const FLOOR_VS = `#version 300 es
uniform mat4 u_m; uniform vec4 u_box; in vec2 a_q; out vec2 v_t;
void main() { v_t = vec2(a_q.x, 1.0 - a_q.y); gl_Position = u_m * vec4(mix(u_box.xy, u_box.zw, a_q), 0.02, 1.0); }`;
const FLOOR_FS = `#version 300 es
precision mediump float; uniform sampler2D u_s; in vec2 v_t; out vec4 o;
void main() { vec4 c = texture(u_s, v_t); if (c.a < 0.5) discard; o = vec4(c.rgb, 1.0); }`;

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

const DEG = Math.PI / 180, LOADS = 6;
// scan: loadScan(); floorsShown(): [{level, base (m above ground)}]; eye(): viewer in the scan's local metres
export function photoLayer(scan, { id, floorsShown, eye, budget }) {
  const lat = scan.anchor[1], k = 1 / (360 * scan.kx); // local metre in map units (mercator 0..1), the same in x, y and height
  const ax = scan.anchor[0] / 360 + 0.5, ay = 0.5 - Math.log(Math.tan(Math.PI / 4 + (lat * DEG) / 2)) / (2 * Math.PI);
  const tiles = new Map(), photos = new Map(), queue = [];
  const [a, b, c2, d2] = scan.box, side = (p, q) => Math.hypot(q[0] - p[0], q[1] - p[1]), w0 = side(a, b); // the building's rectangle
  const box = [(a[0] + c2[0]) / 2, (a[1] + c2[1]) / 2, (b[0] - a[0]) / w0, (b[1] - a[1]) / w0], half = [w0 / 2, side(a, d2) / 2];
  let map, gl, dots, floor, quad, busy = 0, failed = 0, points = 0;
  const layer = {
    id, type: 'custom', renderingMode: '3d',
    stats: () => ({ points, loaded: [...tiles.values()].filter((t) => t.vao).length, waiting: queue.length + busy, failed }),
    onAdd(m, g) {
      map = m; gl = g;
      dots = program(gl, VS, FS, ['a_p', 'a_c']);
      floor = program(gl, FLOOR_VS, FLOOR_FS, ['a_q']);
      quad = gl.createVertexArray();
      gl.bindVertexArray(quad);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 1, 1]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);
    },
    onRemove() { for (const t of tiles.values()) if (t.vao) { gl.deleteVertexArray(t.vao); gl.deleteBuffer(t.vbo); } tiles.clear(); photos.clear(); },
    render(g, args) {
      const shown = floorsShown().filter((f) => scan.levels[f.level]);
      if (!shown.length) return;
      const c = map.getCenter(), zoom = map.getZoom(), at = [(c.lng - scan.anchor[0]) * scan.kx, (c.lat - scan.anchor[1]) * scan.ky];
      const want = wantedTiles(shown.map((f) => ({ level: f.level, ...scan.levels[f.level] })), { ppm: 512 * 2 ** zoom * k, at, budget });
      const top = Math.max(...shown.map((f) => f.base)); // the floor that must not be hidden
      ask(want, shown);
      const main = args.defaultProjectionData.mainMatrix, e = eye();
      const dpr = map.getPixelRatio?.() ?? window.devicePixelRatio;
      // clip w is the distance in px at the map's scale: px per metre at the centre x the centre's w
      const cx = c.lng / 360 + 0.5, cy = 0.5 - Math.log(Math.tan(Math.PI / 4 + (c.lat * DEG) / 2)) / (2 * Math.PI);
      const wc = main[3] * cx + main[7] * cy + main[15], pxPerM = 512 * 2 ** zoom * k;
      gl.enable(gl.DEPTH_TEST); gl.depthMask(true); gl.depthFunc(gl.LEQUAL); gl.disable(gl.BLEND); gl.disable(gl.CULL_FACE); gl.disable(gl.STENCIL_TEST);
      for (const f of shown) {
        const m = new Float32Array(mul(main, [k, 0, 0, 0, 0, -k, 0, 0, 0, 0, k, 0, ax, ay, f.base * k, 1]));
        const ph = photos.get(f.level);
        if (ph?.tex) {
          gl.useProgram(floor.p);
          gl.uniformMatrix4fv(floor.u.u_m, false, m);
          gl.uniform4f(floor.u.u_box, ph.x0, ph.y0, ph.x1, ph.y1);
          gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, ph.tex); gl.uniform1i(floor.u.u_s, 0);
          gl.bindVertexArray(quad); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        }
        gl.useProgram(dots.p);
        gl.uniformMatrix4fv(dots.u.u_m, false, m);
        const { z, tile_m: size, lod_m: gap } = scan.levels[f.level];
        gl.uniform2f(dots.u.u_z, z[0], z[1]);
        gl.uniform4f(dots.u.u_box, ...box);
        gl.uniform4f(dots.u.u_half, f.level === 0 && shown.length > 1 ? half[0] : 0, half[1], top + 0.1, 0);
        gl.uniform3f(dots.u.u_eye, e[0], e[1], e[2] - f.base);
        gl.uniform1f(dots.u.u_px, pxPerM * wc * dpr);
        const mine = want.filter((w) => w.level === f.level && tiles.get(w.t.f)?.vao);
        const finest = new Map(); // point size: the spacing of the finest level loaded in that tile place
        for (const { t } of mine) finest.set(`${t.x}_${t.y}`, Math.max(finest.get(`${t.x}_${t.y}`) ?? 0, t.lod));
        for (const { t } of mine) {
          gl.uniform4f(dots.u.u_tile, t.x, t.y, size, 0);
          gl.uniform1f(dots.u.u_size, gap[finest.get(`${t.x}_${t.y}`)] * 1.45);
          gl.bindVertexArray(tiles.get(t.f).vao);
          gl.drawArrays(gl.POINTS, 0, t.n);
        }
      }
      points = want.reduce((s, w) => s + (tiles.get(w.t.f)?.vao ? w.t.n : 0), 0);
      gl.bindVertexArray(null);
    },
  };
  function ask(want, shown) {
    for (const f of shown) if (!photos.has(f.level) && scan.levels[f.level].floor) loadPhoto(f.level);
    queue.length = 0; // what is not needed any more is not loaded
    for (const w of want) if (!tiles.has(w.t.f)) queue.push(w.t);
    pump();
  }
  function pump() {
    while (busy < LOADS && queue.length) {
      const t = queue.shift(), entry = {};
      tiles.set(t.f, entry);
      busy++;
      fetchTile(scan.dir + t.f, t.n).then((buf) => {
        entry.vao = gl.createVertexArray();
        entry.vbo = gl.createBuffer();
        gl.bindVertexArray(entry.vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, entry.vbo);
        gl.bufferData(gl.ARRAY_BUFFER, buf, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.UNSIGNED_SHORT, true, STRIDE, 0);
        gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 4, gl.UNSIGNED_BYTE, true, STRIDE, 8);
        gl.bindVertexArray(null);
      }).catch(() => { failed++; }).finally(() => { busy--; map.triggerRepaint(); pump(); });
    }
  }
  function loadPhoto(level) {
    const { f, ...box } = scan.levels[level].floor;
    photos.set(level, box);
    const as = { premultiplyAlpha: 'none', colorSpaceConversion: 'none' }, most = gl.getParameter(gl.MAX_TEXTURE_SIZE);
    fetch(scan.dir + f).then((r) => r.blob()).then((b) => createImageBitmap(b, as)).then((im) => (im.width > most ? createImageBitmap(im, { ...as, resizeWidth: most }) : im)).then((im) => {
      box.tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, box.tex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, im);
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.bindTexture(gl.TEXTURE_2D, null);
      map.triggerRepaint();
    }).catch(() => { failed++; });
  }
  return layer;
}
