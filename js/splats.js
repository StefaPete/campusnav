// Round 18: Gaussian splats for the photo view (js/cloud.js): furniture as small soft discs that lie in the surfaces the scan found, each as large as
// the gap to its neighbours (scripts/pointcloud/splats.py). They are laid over each other from far to near; a worker sorts them.
import { program } from './cloud.js';

// tile file (see scripts/pointcloud/tiles.py, columns: splats.py) -> four numbers per splat: x | y << 16, z | sizes << 16 | turn << 28,
// normal's direction | its height << 8, r, g, b, mark
export function unpackSplats(u8, n) {
  const o = new Uint32Array(n * 4), un = (v) => (v >>> 1) ^ -(v & 1), full = (v) => (v << 2) | (v >> 4), at = [0, 0, 0];
  for (let i = 0, r = 0, g = 0, b = 0; i < n; i++) {
    for (let a = 0; a < 3; a++) at[a] = (at[a] + un(u8[2 * a * n + i] + (u8[(2 * a + 1) * n + i] << 8))) & 65535;
    g += un(u8[6 * n + i]); r += un(u8[7 * n + i]); b += un(u8[8 * n + i]);
    const s = u8[10 * n + i], t = u8[11 * n + i];
    o[4 * i] = at[0] | (at[1] << 16);
    o[4 * i + 1] = at[2] | (s << 16) | (t << 24);
    o[4 * i + 2] = u8[12 * n + i] | (u8[13 * n + i] << 8);
    o[4 * i + 3] = full(g + r) | (full(g) << 8) | (full(g + b) << 16) | (u8[9 * n + i] << 24);
  }
  return o;
}

const COLS = 2048;
const VS = `#version 300 es
precision highp float; precision highp usampler2D;
uniform usampler2D u_d; uniform sampler2D u_t; uniform mat4 u_m; uniform vec3 u_eye; uniform vec2 u_view; uniform float u_lift;
in vec2 a_q; in uint a_i; out vec2 v_q; out vec3 v_c;
void main() {
  gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
  uvec4 d = texelFetch(u_d, ivec2(a_i & 2047u, a_i >> 11u), 0);
  vec4 t = texelFetch(u_t, ivec2(int(d.z >> 16u), 0), 0); // the tile's place, the length of a step
  vec3 p = t.xyz + vec3(float(d.x & 65535u), float(d.x >> 16u), float(d.y & 65535u)) * t.w;
  vec3 e = u_eye - p;
  uint mark = d.w >> 24u;
  float side = (float(mark) - 0.5) / 32.0 * 6.2831853;
  if (mark > 0u && dot(vec2(sin(side), cos(side)), e.xy) < 0.0) return;
  vec4 c = u_m * vec4(p + e * min(0.5, u_lift / length(e)), 1.0); // before the walls, which lie in the same place
  if (c.w <= 0.0 || any(greaterThan(abs(c.xy), vec2(1.1 * c.w)))) return;
  vec3 s = 0.6 * t.w * pow(vec3(16.0), vec3(float((d.y >> 16u) & 15u), float((d.y >> 20u) & 15u), float((d.y >> 24u) & 15u)) / 15.0); // six steps are one spacing
  float az = float(d.z & 255u) / 256.0 * 6.2831853, el = float((d.z >> 8u) & 255u) / 63.0 * 1.5707963, turn = float(d.y >> 28u) / 16.0 * 3.1415927;
  vec3 n = vec3(sin(az) * cos(el), cos(az) * cos(el), sin(el)), level = vec3(cos(az), -sin(az), 0.0), along = cos(turn) * level + sin(turn) * cross(n, level);
  mat3 A = mat3(n * s.x, cross(n, along) * s.y, along * s.z);
  // its shadow on the screen, in pixels: an ellipse
  vec2 o = c.xy / c.w, J[3];
  for (int i = 0; i < 3; i++) { vec4 v = u_m * vec4(A[i], 0.0); J[i] = (v.xy - o * v.w) / c.w * u_view * 0.5; }
  float a = J[0].x * J[0].x + J[1].x * J[1].x + J[2].x * J[2].x + 0.25, b = J[0].x * J[0].y + J[1].x * J[1].y + J[2].x * J[2].y, g = J[0].y * J[0].y + J[1].y * J[1].y + J[2].y * J[2].y + 0.25;
  float mid = 0.5 * (a + g), r = length(vec2(0.5 * (a - g), b));
  vec2 x = r < 1e-5 ? vec2(1.0, 0.0) : abs(b) > 1e-5 ? normalize(vec2(b, mid + r - a)) : a >= g ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
  v_q = a_q * 2.6;
  v_c = vec3(float(d.w & 255u), float((d.w >> 8u) & 255u), float((d.w >> 16u) & 255u)) / 255.0;
  vec2 q = x * v_q.x * sqrt(mid + r) + vec2(-x.y, x.x) * v_q.y * sqrt(max(mid - r, 0.05));
  gl_Position = vec4(c.xy + q * 2.0 / u_view * c.w, c.zw);
}`;
const FS = `#version 300 es
precision mediump float; in vec2 v_q; in vec3 v_c; out vec4 o;
void main() { float a = dot(v_q, v_q); if (a > 6.76) discard; a = 0.97 * exp(-0.5 * a); o = vec4(v_c * a, a); }`;

// far to near, by 16 bits of the distance along the view (counting sort). Messages: a tile (its number, places, step) to keep, or the tiles to
// draw ([number, first place in the texture]), the direction of the view and the floor they belong to
const SORT = `const T = new Map(); onmessage = ({ data: m }) => {
  if (m.tile) { T.set(m.tile[0], m); return; } if (m.drop) { for (const k of m.drop) T.delete(k); return; }
  let n = 0; const L = m.list.filter(([k]) => T.has(k)); for (const [k] of L) n += T.get(k).d.length / 4;
  const v = new Float32Array(n), at = new Uint32Array(65537), out = new Uint32Array(n), id = new Uint32Array(n), key = new Uint16Array(n), [x, y, z] = m.dir; let i = 0, lo = Infinity, hi = -Infinity;
  for (const [k, first] of L) { const { d, tile: [, tx, ty, tz, s] } = T.get(k), o = tx * x + ty * y + tz * z, a = s * x, b = s * y, c = s * z;
    for (let j = 0, q = 0; j < d.length; j += 4, q++, i++) { const t = v[i] = o + a * (d[j] & 65535) + b * (d[j] >>> 16) + c * (d[j + 1] & 65535); id[i] = first + q; if (t < lo) lo = t; if (t > hi) hi = t; } }
  const f = 65535 / (hi - lo || 1); for (i = 0; i < n; i++) { key[i] = 65535 - (v[i] - lo) * f; at[key[i] + 1]++; }
  for (i = 0; i < 65536; i++) at[i + 1] += at[i]; for (i = 0; i < n; i++) out[at[key[i]]++] = id[i]; postMessage({ out, of: m.of }, [out.buffer]); };`;

// room for 'most' splats on the graphics card. Everything is handed over while the map draws (draw), as it keeps its own record of what is bound
export function splatPool(gl, most, redraw) {
  const rows = Math.min(gl.getParameter(gl.MAX_TEXTURE_SIZE), Math.ceil(most / COLS)), pr = program(gl, VS, FS, ['a_q', 'a_i']);
  const worker = new Worker(URL.createObjectURL(new Blob([SORT], { type: 'text/javascript' })));
  const vao = gl.createVertexArray(), quad = gl.createBuffer(), ids = gl.createBuffer(), data = gl.createTexture(), places = gl.createTexture();
  const tiles = new Map(), used = new Uint8Array(rows), slots = new Uint8Array(1024), fresh = [];
  let made = false, order = null, count = 0, busy = false, asked = '', at = null, floor = null;
  worker.onmessage = ({ data: { out, of } }) => { if (of === floor) order = out; busy = false; redraw(); };
  function make() {
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, quad); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, ids); gl.bufferData(gl.ARRAY_BUFFER, 4, gl.DYNAMIC_DRAW);
    gl.enableVertexAttribArray(1); gl.vertexAttribIPointer(1, 1, gl.UNSIGNED_INT, 0, 0); gl.vertexAttribDivisor(1, 1);
    gl.bindVertexArray(null);
    for (const [t, f, w, h] of [[data, gl.RGBA32UI, COLS, rows], [places, gl.RGBA32F, slots.length, 1]]) {
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.texStorage2D(gl.TEXTURE_2D, 1, f, w, h);
      for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, k, gl.NEAREST);
    }
    made = true;
  }
  function room(n) { // so many free rows one after the other
    for (let i = 0, free = 0; i < rows; i++) { free = used[i] ? 0 : free + 1; if (free === n) return i - n + 1; }
    return -1;
  }
  const pool = {
    has: (key) => tiles.has(key),
    count: () => count,
    // d: unpackSplats(); step: metres per unit. false: no room
    add(key, d, { x, y, z, step }) {
      const h = Math.ceil(d.length / 4 / COLS), row = room(h), slot = slots.indexOf(0);
      if (row < 0 || slot < 0) return false;
      used.fill(1, row, row + h); slots[slot] = 1;
      for (let i = 2; i < d.length; i += 4) d[i] |= slot << 16;
      tiles.set(key, { row, h, slot, n: d.length / 4 });
      fresh.push({ d, row, h, slot, at: [x, y, z, step] });
      worker.postMessage({ tile: [key, x, y, z, step], d });
      return true;
    },
    drop(key) {
      const t = tiles.get(key);
      if (!t) return;
      used.fill(0, t.row, t.row + t.h); slots[t.slot] = 0; tiles.delete(key);
      worker.postMessage({ drop: [key] });
    },
    // m: local metres -> clip, eye: viewer, view: size of the picture in pixels, keys: the tiles to draw, of: their floor
    draw(m, eye, view, keys, of, lift) {
      if (!made) make();
      if (of !== floor) { floor = of; order = null; count = 0; }
      for (const k of [gl.UNPACK_FLIP_Y_WEBGL, gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL]) gl.pixelStorei(k, false);
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
      gl.activeTexture(gl.TEXTURE0);
      for (const { d, row, h, slot, at: place } of fresh.splice(0)) {
        const whole = new Uint32Array(COLS * h * 4); whole.set(d);
        gl.bindTexture(gl.TEXTURE_2D, data); gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, row, COLS, h, gl.RGBA_INTEGER, gl.UNSIGNED_INT, whole);
        gl.bindTexture(gl.TEXTURE_2D, places); gl.texSubImage2D(gl.TEXTURE_2D, 0, slot, 0, 1, 1, gl.RGBA, gl.FLOAT, new Float32Array(place));
      }
      const l = Math.hypot(m[3], m[7], m[11]), dir = [m[3] / l, m[7] / l, m[11] / l], list = keys.filter((k) => tiles.has(k)), now = list.join();
      if (!busy && (now !== asked || !at || dir.some((v, i) => Math.abs(v - at[i]) > 0.01))) {
        busy = true; asked = now; at = dir;
        worker.postMessage({ dir, of, list: list.map((k) => [k, tiles.get(k).row * COLS]) });
      }
      if (order) { gl.bindBuffer(gl.ARRAY_BUFFER, ids); gl.bufferData(gl.ARRAY_BUFFER, order, gl.DYNAMIC_DRAW); count = order.length; order = null; }
      if (!count) return;
      gl.useProgram(pr.p);
      gl.uniformMatrix4fv(pr.u.u_m, false, new Float32Array(m)); gl.uniform3fv(pr.u.u_eye, eye); gl.uniform2fv(pr.u.u_view, view); gl.uniform1f(pr.u.u_lift, lift);
      gl.uniform1i(pr.u.u_d, 0); gl.uniform1i(pr.u.u_t, 1);
      gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, places); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, data);
      gl.enable(gl.DEPTH_TEST); gl.depthMask(false); gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.ONE, gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE);
      gl.bindVertexArray(vao); gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count); gl.bindVertexArray(null);
      gl.disable(gl.BLEND); gl.depthMask(true);
    },
    destroy() {
      worker.terminate(); gl.deleteVertexArray(vao); gl.deleteBuffer(quad); gl.deleteBuffer(ids); gl.deleteTexture(data); gl.deleteTexture(places); gl.deleteProgram(pr.p);
    },
  };
  return pool;
}
