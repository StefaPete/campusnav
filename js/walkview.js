// Round 16: the camera window: what a walker would see on the route, with the route drawn on the floor (WebGL 2, no library).
// The view is made from the scanner's 360 degree photos (where there are none: pictures drawn from the scan) that stand every 1 - 2 m along
// the way (scripts/pointcloud/), each with its depth: a relief around its viewpoint, so the picture moves correctly between two of them;
// the two nearest are blended.
import { mul, program } from './cloud.js';
import { apart, cameraAt, panosFor, pointAt } from './walk.js';

const VS = `#version 300 es
uniform mat4 u_m; uniform vec3 u_at, u_off; uniform mat3 u_turn; uniform sampler2D u_d; uniform vec4 u_g; uniform float u_cut; // u_g: columns, rows, max elevation (rad), log depth range
in vec2 a_i; out vec2 v_t; out float v_cut;
float inv(ivec2 i) { i.x = (i.x + int(u_g.x)) % int(u_g.x); i.y = clamp(i.y, 0, int(u_g.y) - 1); return exp(-texelFetch(u_d, i, 0).r * u_g.w) / 0.3; }
void main() {
  ivec2 i = ivec2(a_i); float q = inv(i);
  float a = inv(i + ivec2(1, 0)), b = inv(i - ivec2(1, 0)), c = inv(i + ivec2(0, 1)), d = inv(i - ivec2(0, 1));
  vec2 bend = abs(vec2(a + b, c + d) - 2.0 * q) / q;
  float m = max(bend.x, bend.y); // edge of something near before something far (flat surfaces: 1 / depth is linear)
  v_cut = m > 1.0 ? 40.0 : m > 0.25 ? 1.0 : 0.0; // the larger the value, the less of the stretched triangles stays
  if (v_cut > 0.5 && u_cut < 0.5) q = min(q, min(min(a, b), min(c, d))); // not cut out: the edge goes with what is behind, it does not smear
  v_t = vec2((a_i.x + 0.5) / u_g.x, (a_i.y + 0.5) / u_g.y);
  float az = v_t.x * 6.2831853, el = u_g.z * (1.0 - 2.0 * v_t.y);
  vec3 p = vec3(sin(az) * cos(el), cos(az) * cos(el), sin(el)) / q;
  gl_Position = u_m * vec4(u_at + p, 1.0);
  p = u_turn * (p - u_off); // the picture was taken a little beside the place that its distances are from, and is a little turned
  float to = atan(p.x, p.y) / 6.2831853 - v_t.x;
  v_t = vec2(v_t.x + to - floor(to + 0.5), 0.5 - asin(p.z / length(p)) / (2.0 * u_g.z));
}`;
const FS = `#version 300 es
precision mediump float; uniform sampler2D u_s; uniform float u_a; uniform vec3 u_tone; uniform highp float u_cut; in vec2 v_t; in float v_cut; out vec4 o;
void main() { if (v_cut * u_cut > 0.35) discard; o = vec4(texture(u_s, v_t).rgb * u_tone, u_a); }`;
const PATH_VS = `#version 300 es
uniform mat4 u_v, u_p; in vec4 a_q; out vec2 v_q;
void main() { v_q = a_q.zw; vec4 e = u_v * vec4(a_q.xy, 0.03, 1.0); gl_Position = u_p * vec4(e.xyz * 0.9, 1.0); }`; // same place on screen, a little nearer
const PATH_FS = `#version 300 es
precision highp float; uniform float u_now, u_end; in vec2 v_q; out vec4 o; // along (m), across (-1..1)
void main() {
  float a = smoothstep(u_now + 0.3, u_now + 1.1, v_q.x) * (1.0 - smoothstep(u_now + 18.0, u_now + 26.0, v_q.x));
  float c = fract((v_q.x + abs(v_q.y) * 0.32) / 1.1), arrow = step(0.42, c) * step(c, 0.68) * step(abs(v_q.y), 0.72);
  float rim = smoothstep(0.84, 0.92, abs(v_q.y));
  vec3 k = mix(mix(vec3(0.83, 0.0, 0.48), vec3(1.0), arrow), vec3(1.0), rim);
  o = vec4(k, a * 0.9 * (1.0 - smoothstep(0.97, 1.0, abs(v_q.y))));
}`;

const RAD = Math.PI / 180, FADE_M = 0.3;
const PHONE = window.matchMedia('(pointer: coarse)').matches;
const KEEP = PHONE ? 9 : 16, MOST = PHONE ? 3 : 5; // pictures held in memory (about 10 MB each); drawn at once
const EYE_DOWN = 7; // degrees: the view looks slightly down, so the route on the floor is in the picture

export function createWalkView(canvas, scan, { onState = () => {}, onLabel = () => {} } = {}) {
  const gl = canvas.getContext('webgl2', { antialias: true, alpha: false });
  if (!gl) return null;
  const mesh = program(gl, VS, FS, ['a_i']), path = program(gl, PATH_VS, PATH_FS, ['a_q']);
  const cache = new Map(); // file -> {ti, td (picture and depth textures), w, h, used, ready}
  const up = scan.pano.up_deg * RAD, [dLo, dHi] = scan.pano.depth, logR = Math.log(dHi / dLo);
  let grid = null, line = null, pose = null, cam = null, ribbon = null, look = { yaw: 0, pitch: 0 }, raf = 0, dead = false, tick = 0, blank = true, waiting = 0;

  function gridFor(w, h) { // one vertex per depth value, closed around
    if (grid?.w === w && grid.h === h) return grid;
    const v = new Float32Array((w + 1) * h * 2), idx = new Uint32Array(w * (h - 1) * 6);
    for (let j = 0, k = 0; j < h; j++) for (let i = 0; i <= w; i++) { v[k++] = i; v[k++] = j; }
    for (let j = 0, k = 0; j < h - 1; j++) for (let i = 0; i < w; i++) {
      const a = j * (w + 1) + i, b = a + w + 1;
      idx.set([a, b, a + 1, a + 1, b, b + 1], k); k += 6;
    }
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, v, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, idx, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
    return (grid = { w, h, vao, n: idx.length });
  }
  const texture = (filter) => {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  };
  const bitmap = (url) => fetch(url).then((r) => { if (!r.ok) throw new Error(url); return r.blob(); })
    .then((b) => createImageBitmap(b, { premultiplyAlpha: 'none', colorSpaceConversion: 'none' }));
  function load(p) {
    let c = cache.get(p.f);
    if (c) { c.used = ++tick; return c; }
    c = { used: ++tick, ready: false };
    cache.set(p.f, c);
    Promise.all([bitmap(`${scan.dir}${p.f}.webp`), bitmap(`${scan.dir}${p.f}.png`)]).then(([im, dep]) => {
      if (dead) return;
      const cv = new OffscreenCanvas(dep.width, dep.height), cx = cv.getContext('2d', { willReadFrequently: true });
      cx.drawImage(dep, 0, 0);
      const px = cx.getImageData(0, 0, dep.width, dep.height).data;
      const depth = Uint8Array.from({ length: dep.width * dep.height }, (_, i) => px[i * 4]);
      [c.w, c.h] = [dep.width, dep.height];
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
      c.td = texture(gl.NEAREST); gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, c.w, c.h, 0, gl.RED, gl.UNSIGNED_BYTE, depth);
      c.ti = texture(gl.LINEAR); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, im);
      im.close(); dep.close();
      c.ready = true;
      for (const [f, old] of [...cache].sort((a, b) => a[1].used - b[1].used).slice(0, Math.max(0, cache.size - KEEP))) {
        if (!old.ready) continue;
        gl.deleteTexture(old.ti); gl.deleteTexture(old.td); cache.delete(f);
      }
      request();
    }).catch(() => { c.failed = true; request(); });
    return c;
  }
  function buildRibbon() { // the route on the walker's floor, corners rounded
    const level = pose.level, from = pose.d - 1, to = pose.d + 27;
    if (ribbon && ribbon.level === level && ribbon.from <= from + 1 && ribbon.to >= Math.min(to, line[line.length - 1].d) - 1) return;
    const a = Math.max(0, from - 6), b = Math.min(line[line.length - 1].d, to + 8);
    let pts = [], last = null;
    for (let d = a; d <= b; d += 0.25) {
      const q = pointAt(line, d);
      if (last && apart(last, q)) { if (d > pose.d) break; pts = []; }
      pts.push([q.x, q.y, d]);
      last = q;
    }
    for (let n = 0; n < 6; n++) pts = pts.map((q, i) => (i && i < pts.length - 1 ? [(pts[i - 1][0] + 2 * q[0] + pts[i + 1][0]) / 4, (pts[i - 1][1] + 2 * q[1] + pts[i + 1][1]) / 4, q[2]] : q));
    const v = [];
    pts.forEach((q, i) => {
      const p0 = pts[Math.max(0, i - 1)], p1 = pts[Math.min(pts.length - 1, i + 1)], dx = p1[0] - p0[0], dy = p1[1] - p0[1], h = Math.hypot(dx, dy) || 1;
      for (const s of [-1, 1]) v.push(q[0] - (dy / h) * s * 0.3, q[1] + (dx / h) * s * 0.3, q[2], s);
    });
    ribbon ??= { vao: gl.createVertexArray(), vbo: gl.createBuffer() };
    Object.assign(ribbon, { level, from: a, to: b, n: pts.length * 2 });
    gl.bindVertexArray(ribbon.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, ribbon.vbo); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(v), gl.DYNAMIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);
  }

  // near the stairs, the lift or the destination's door the camera stays in the corridor and looks at it (towards)
  function heading() {
    const to = pose.towards;
    return (to && Math.hypot(to.x - cam.x, to.y - cam.y) > 0.6 ? Math.atan2(to.x - cam.x, to.y - cam.y) / RAD : pose.heading ?? 0) + look.yaw;
  }
  function matrices() {
    const h = heading() * RAD, t = (look.pitch - EYE_DOWN) * RAD;
    const f = [Math.sin(h) * Math.cos(t), Math.cos(h) * Math.cos(t), Math.sin(t)], r = [Math.cos(h), -Math.sin(h), 0];
    const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]], e = [cam.x, cam.y, cam.z];
    const dot = (a) => -(a[0] * e[0] + a[1] * e[1] + a[2] * e[2]);
    const V = [r[0], u[0], -f[0], 0, r[1], u[1], -f[1], 0, r[2], u[2], -f[2], 0, dot(r), dot(u), -dot(f), 1];
    const asp = canvas.width / canvas.height, tan = Math.tan((asp > 1.3 ? 31 : 37) * RAD), n = 0.05, z = 90;
    return { V, P: [1 / (tan * asp), 0, 0, 0, 0, 1 / tan, 0, 0, 0, 0, -(z + n) / (z - n), -1, 0, 0, (-2 * z * n) / (z - n), 0] };
  }

  function draw() {
    raf = 0;
    if (dead || !pose || !line) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1), w = Math.round(canvas.clientWidth * dpr), h = Math.round(canvas.clientHeight * dpr);
    if (!w || !h) return;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const panos = scan.levels[pose.level]?.panos ?? [];
    cam = cameraAt(panos, pose);
    cam.heading = heading();
    const best = panosFor(panos, cam);
    if (!best.length) {
      if (blank) { gl.clearColor(0.81, 0.825, 0.835, 1); gl.clear(gl.COLOR_BUFFER_BIT); }
      onLabel(null); onState('none'); return;
    }
    best.forEach((b) => load(b.p));
    waiting = best.filter((b) => !cache.get(b.p.f).ready && !cache.get(b.p.f).failed).length;
    for (const a of [2, 4, 6]) { // ahead on the route: loaded before they are needed
      const q = pointAt(line, pose.d + a);
      if (!apart(q, pose)) panosFor(scan.levels[q.level]?.panos ?? [], cameraAt(panos, { ...q, heading: pose.heading }), { most: 1 }).forEach((b) => load(b.p));
    }
    const ready = panosFor(panos, cam, { maxM: pose.level ? 5 : 8, most: MOST }).filter((b) => cache.get(b.p.f)?.ready);
    if (!ready.length) { onState(best.every((b) => cache.get(b.p.f)?.failed) ? 'error' : 'loading'); return; }
    const { V, P } = matrices(), m = new Float32Array(mul(P, V));
    gl.viewport(0, 0, w, h);
    gl.clearColor(0.81, 0.825, 0.835, 1); gl.clearDepth(1);
    gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.depthMask(true); gl.disable(gl.CULL_FACE); gl.disable(gl.BLEND);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const [A, B] = ready, share = B ? Math.min(1, 0.5 + (B.cost - A.cost) / (2 * FADE_M)) : 1;
    const relief = (b, alpha, cut) => {
      const c = cache.get(b.p.f), g = gridFor(c.w, c.h);
      gl.useProgram(mesh.p);
      gl.uniformMatrix4fv(mesh.u.u_m, false, m);
      const [rx, ry, rz, x, y, z, floor] = b.p.c ?? [0, 0, 0, 0, 0, 0, 0]; // measured on the walls (scripts/pointcloud/sharpen.py): turn (deg), shift (cm), height of the floor there (cm)
      gl.uniform3f(mesh.u.u_at, b.p.x, b.p.y, b.p.z + floor / 100);
      gl.uniform3f(mesh.u.u_off, x / 100, y / 100, z / 100);
      gl.uniformMatrix3fv(mesh.u.u_turn, false, [1, -rz * RAD, ry * RAD, rz * RAD, 1, -rx * RAD, -ry * RAD, rx * RAD, 1]); // back into the picture (small angles)
      gl.uniform3fv(mesh.u.u_tone, b.p.g ?? [1, 1, 1]);
      gl.uniform4f(mesh.u.u_g, g.w, g.h, up, logR);
      gl.uniform1f(mesh.u.u_a, alpha); gl.uniform1f(mesh.u.u_cut, cut ? 1 : 0);
      gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, c.td); gl.uniform1i(mesh.u.u_d, 1);
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, c.ti); gl.uniform1i(mesh.u.u_s, 0);
      gl.bindVertexArray(g.vao);
      gl.drawElements(gl.TRIANGLES, g.n, gl.UNSIGNED_INT, 0);
    };
    // where A looks past an edge and has no picture: B, then the others, last A's own stretched one
    if (B) for (const [b, cut] of [[A, false], ...ready.slice(1).reverse().map((b) => [b, true])]) { relief(b, 1, cut); gl.clear(gl.DEPTH_BUFFER_BIT); }
    const cut = !!B && A.r > 0.12;
    if (share < 1) { gl.colorMask(false, false, false, false); relief(A, 1, cut); gl.colorMask(true, true, true, true); gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA); }
    relief(A, share, cut);
    buildRibbon();
    gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false);
    gl.useProgram(path.p);
    gl.uniformMatrix4fv(path.u.u_v, false, new Float32Array(V)); gl.uniformMatrix4fv(path.u.u_p, false, new Float32Array(P));
    gl.uniform1f(path.u.u_now, pose.d); if (path.u.u_end) gl.uniform1f(path.u.u_end, 0);
    gl.bindVertexArray(ribbon.vao);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, ribbon.n);
    gl.bindVertexArray(null); gl.depthMask(true);
    // the destination's name, where it is in the picture
    const end = line[line.length - 1], q = [end.x, end.y, 2.25, 1], r = [0, 1, 2, 3].map((i) => m[i] * q[0] + m[4 + i] * q[1] + m[8 + i] * q[2] + m[12 + i]);
    const near = end.level === pose.level && end.d - pose.d < 5 && r[3] > 0.6 && Math.abs(r[0]) < r[3] * 0.95 && Math.abs(r[1]) < r[3] * 0.95;
    onLabel(near ? [(r[0] / r[3] + 1) / 2, (1 - r[1] / r[3]) / 2] : null);
    blank = false;
    onState('ok', { from: A.p.f, off: A.r, photo: A.p.h !== undefined });
  }
  const request = () => { if (!raf && !dead) raf = requestAnimationFrame(draw); };
  const seen = new ResizeObserver(request);
  seen.observe(canvas);
  let grab = null;
  canvas.addEventListener('pointerdown', (e) => { grab = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener('pointermove', (e) => {
    if (!grab) return;
    const k = 62 / canvas.clientHeight;
    look = { yaw: look.yaw - (e.clientX - grab[0]) * k, pitch: Math.max(-22, Math.min(28, look.pitch + (e.clientY - grab[1]) * k)) };
    grab = [e.clientX, e.clientY];
    request();
  });
  for (const t of ['pointerup', 'pointercancel']) canvas.addEventListener(t, () => { grab = null; });
  return {
    setLine(l) { line = l; ribbon && (ribbon.level = null); pose = null; blank = true; look = { yaw: 0, pitch: 0 }; },
    show(p) { if (pose && Math.abs(p.d - pose.d) > 0.4) look = { yaw: 0, pitch: 0 }; pose = { ...p, heading: p.heading ?? pose?.heading ?? 0 }; request(); },
    get look() { return look; },
    get waiting() { return waiting; }, // pictures of this place still loading (tests)
    destroy() { dead = true; cancelAnimationFrame(raf); seen.disconnect(); gl.getExtension('WEBGL_lose_context')?.loseContext(); },
  };
}
