// A* router over data/graph.json (edge table: source, target, cost, seconds, kind), or over the indoor graph
// merged with an outdoor network (js/outdoor.js, Phase 2f: optional node z, edge geometry, step kinds).
// Profiles: standard, and stepFree (skips edges of stair connectors and of step kinds, e.g. outdoor steps).
// Search cost: edges inside a room carry cost = seconds x a through-room factor (scripts/app/config.yaml routing);
// inside the start and end rooms (edge_rooms) the router uses seconds, so only passing through a room costs more.
// Routes stay in corridors (Stefan, 2026-12-23): passing through such a room also costs PASS_ROOM_S once, however far one walks in it;
// half at each of its doors. So a room is passed only where there is no other way or the way round takes about that much longer.
export const PASS_ROOM_S = 120;

const EARTH_M_PER_DEG = 6371008.8 * Math.PI / 180;

export const NO_STEP_FREE_L3 =
  'No step-free route: the lift serves L1 and L2 only, so L3 can only be reached by stairs.';

// Build compact adjacency arrays (both directions) from the graph.json object.
export function loadGraph(json, { passRoomS = PASS_ROOM_S } = {}) {
  const n = json.nodes.length;
  const er = json.edge_rooms ?? [];
  const only = new Array(n); // the room all edges of a node lie in, null: edges of several rooms or none (a door, a stair, an entrance)
  json.edges.forEach(([s, t], e) => { for (const v of [s, t]) only[v] = only[v] === undefined || only[v] === (er[e] ?? null) ? er[e] ?? null : null; });
  const avoided = new Set(); // rooms with a through-room factor; by room, as very short edges (a door on the walkable area's rim) cost 0 either way
  json.edges.forEach(([, , c, sec], e) => { if (er[e] && c > sec * 1.05 + 0.006) avoided.add(er[e]); });
  const start = new Int32Array(n + 1);
  for (const [s, t] of json.edges) { start[s + 1]++; start[t + 1]++; }
  for (let i = 0; i < n; i++) start[i + 1] += start[i];
  const m = start[n];
  const to = new Int32Array(m), cost = new Float64Array(m), seconds = new Float64Array(m);
  const kind = new Array(m), stair = new Uint8Array(m), fill = start.slice(0, n);
  const eid = new Int32Array(m), fwd = new Uint8Array(m);
  const stepKinds = new Set(json.step_kinds ?? []);
  const isStair = (k) => json.connectors[k] === 'stair' || stepKinds.has(k);
  json.edges.forEach(([s, t, c, sec, k], e) => {
    for (const [a, b, f] of [[s, t, 1], [t, s, 0]]) {
      const i = fill[a]++;
      to[i] = b; cost[i] = c + (avoided.has(er[e]) ? ((only[s] === null) + (only[t] === null)) * passRoomS / 2 : 0); seconds[i] = sec; kind[i] = k; eid[i] = e; fwd[i] = f;
      stair[i] = isStair(k) ? 1 : 0;
    }
  });
  const lon = new Float64Array(n), lat = new Float64Array(n), level = new Int8Array(n), z = new Float64Array(n);
  json.nodes.forEach(([x, y, l, h], i) => { lon[i] = x; lat[i] = y; level[i] = l; z[i] = h ?? NaN; });
  const lat0 = lat.reduce((a, b) => a + b, 0) / n;
  return {
    n, start, to, cost, seconds, kind, stair, lon, lat, level, z, eid, fwd,
    edges: json.edges, geom: json.geom ?? null, isStair, edgeRooms: json.edge_rooms ?? null,
    rooms: json.rooms, entrances: json.entrances, connectors: json.connectors,
    kx: EARTH_M_PER_DEG * Math.cos(lat0 * Math.PI / 180), ky: EARTH_M_PER_DEG,
    speed: json.heuristic_speed,
    l3StepFree: json.l3_step_free === true, // P: L3 has no lift (NO_STEP_FREE_L3); other buildings' levels differ
  };
}

// Route between two places, each a room id, a node index (e.g. an entrance) or a point on an edge
// {edge, t, lon, lat} (t: 0..1 along the edge from its source, e.g. from js/outdoor.js snap()).
// Returns {found: true, path, coords, pieces, seconds, levels, vertical} or {found: false, message}.
// pieces: [{edge, a, b, kind}] edge fractions in travel order (a -> b); coords: [lon, lat, level, z] along them.
export function route(g, fromId, toId, { stepFree = false } = {}) {
  const S = g.n, T = g.n + 1; // virtual start / end for points on edges
  const pt = (x) => x !== null && typeof x === 'object' && Number.isInteger(x.edge);
  const node = (x) => (typeof x === 'number' && x >= 0 && x < g.n ? x : pt(x) ? undefined : g.rooms[x]);
  const s = pt(fromId) ? S : node(fromId), t = pt(toId) ? T : node(toId);
  // start / end rooms (also the room around a start / end point) are never penalised: their own edges cost their seconds
  const ends = new Set([fromId, toId].map((x) => (typeof x === 'string' ? x : pt(x) ? g.edgeRooms?.[x.edge] : null)).filter(Boolean));
  const er = ends.size && g.edgeRooms ? g.edgeRooms : null;
  if (s === undefined || t === undefined) {
    return { found: false, message: `Unknown room: ${s === undefined ? fromId : toId}` };
  }
  const tx = t === T ? toId.lon : g.lon[t], ty = t === T ? toId.lat : g.lat[t];
  const h = (i) => (i === S ? 0 : Math.hypot(((i === T ? tx : g.lon[i]) - tx) * g.kx, ((i === T ? ty : g.lat[i]) - ty) * g.ky) / g.speed);
  // virtual edges: [from, to, cost, seconds, piece {edge, a, b}]
  const extra = new Map();
  const addExtra = (u, v, c, sec, piece) => {
    if (stepFree && g.isStair(g.edges[piece.edge][4])) return;
    if (!extra.has(u)) extra.set(u, []);
    extra.get(u).push([v, c, sec, piece]);
  };
  const part = (p, other, frac) => { const [es, et, c, sec] = g.edges[p.edge]; return [es, et, (er && ends.has(er[p.edge]) ? sec : c) * frac, sec * frac]; };
  if (s === S) {
    const [es, et] = g.edges[fromId.edge];
    addExtra(S, es, ...part(fromId, es, fromId.t).slice(2), { edge: fromId.edge, a: fromId.t, b: 0 });
    addExtra(S, et, ...part(fromId, et, 1 - fromId.t).slice(2), { edge: fromId.edge, a: fromId.t, b: 1 });
  }
  if (t === T) {
    const [es, et] = g.edges[toId.edge];
    addExtra(es, T, ...part(toId, es, toId.t).slice(2), { edge: toId.edge, a: 0, b: toId.t });
    addExtra(et, T, ...part(toId, et, 1 - toId.t).slice(2), { edge: toId.edge, a: 1, b: toId.t });
    if (s === S && fromId.edge === toId.edge) {
      const f = Math.abs(fromId.t - toId.t);
      addExtra(S, T, part(toId, T, f)[2], g.edges[toId.edge][3] * f, { edge: toId.edge, a: fromId.t, b: toId.t });
    }
  }
  const N = g.n + 2;
  const dist = new Float64Array(N).fill(Infinity);
  const prev = new Int32Array(N).fill(-1), via = new Int32Array(N).fill(-1), viaX = new Array(N);
  const heap = new MinHeap();
  dist[s] = 0;
  heap.push(h(s), s);
  while (heap.size) {
    const [f, u] = heap.pop();
    if (u === t) break;
    if (f > dist[u] + h(u) + 1e-9) continue; // stale entry
    if (u < g.n) {
      for (let i = g.start[u]; i < g.start[u + 1]; i++) {
        if (stepFree && g.stair[i]) continue;
        const v = g.to[i], d = dist[u] + (er && ends.has(er[g.eid[i]]) ? g.seconds[i] : g.cost[i]);
        if (d < dist[v]) { dist[v] = d; prev[v] = u; via[v] = i; viaX[v] = null; heap.push(d + h(v), v); }
      }
    }
    for (const [v, c, sec, piece] of extra.get(u) ?? []) {
      const d = dist[u] + c;
      if (d < dist[v]) { dist[v] = d; prev[v] = u; via[v] = -1; viaX[v] = { sec, piece }; heap.push(d + h(v), v); }
    }
  }
  if (dist[t] === Infinity) {
    const l3 = !g.l3StepFree && ((s < g.n && g.level[s] === 3) || (t < g.n && g.level[t] === 3));
    return {
      found: false,
      message: stepFree ? (l3 ? NO_STEP_FREE_L3 : 'No step-free route between these places.')
        : 'No route found between these places.',
    };
  }
  const steps = []; // {i: adjacency index} or {x: virtual}
  for (let v = t; v !== s; v = prev[v]) steps.push(via[v] >= 0 ? { i: via[v] } : { x: viaX[v] });
  steps.reverse();
  const edges = steps.filter((st) => st.i !== undefined).map((st) => st.i);
  const path = [s, ...steps.map((st, k) => (st.i !== undefined ? g.to[st.i] : k === steps.length - 1 ? t : null))]
    .filter((v) => v !== null && v < g.n);
  const pieces = steps.map((st) => (st.i !== undefined
    ? { edge: g.eid[st.i], a: g.fwd[st.i] ? 0 : 1, b: g.fwd[st.i] ? 1 : 0, kind: g.kind[st.i] }
    : { ...st.x.piece, kind: g.edges[st.x.piece.edge][4] }));
  const coords = piecesCoords(g, pieces);
  const levels = coords.map((c) => c[2]).filter((l, k, a) => k === 0 || l !== a[k - 1]);
  const vertical = edges.filter((i) => g.connectors[g.kind[i]])
    .map((i) => ({ via: g.kind[i], type: g.connectors[g.kind[i]], to: g.level[g.to[i]] }));
  return {
    found: true,
    path,
    coords,
    pieces,
    seconds: steps.reduce((sum, st) => sum + (st.i !== undefined ? g.seconds[st.i] : st.x.sec), 0),
    levels,
    vertical,
  };
}

// polyline of an edge (its geometry, else its two nodes) as [lon, lat, level, z]
export function edgeLine(g, e) {
  const [a, b] = g.edges[e];
  const geo = g.geom?.[e];
  if (geo) return geo.map(([x, y, h], k) => [x, y, k === 0 ? g.level[a] : k === geo.length - 1 ? g.level[b] : g.level[a], h]);
  return [[g.lon[a], g.lat[a], g.level[a], g.z[a]], [g.lon[b], g.lat[b], g.level[b], g.z[b]]];
}

// part of a polyline between length fractions a and b (a > b: reversed); z interpolated
export function cutLine(g, line, a, b) {
  const cum = [0];
  for (let k = 1; k < line.length; k++) {
    cum.push(cum[k - 1] + Math.hypot((line[k][0] - line[k - 1][0]) * g.kx, (line[k][1] - line[k - 1][1]) * g.ky));
  }
  const L = cum[cum.length - 1];
  const at = (f) => {
    const m = f * L;
    let k = 1;
    while (k < line.length - 1 && cum[k] < m) k++;
    const span = cum[k] - cum[k - 1], u = span > 0 ? Math.min(1, Math.max(0, (m - cum[k - 1]) / span)) : 0;
    const p = line[k - 1], q = line[k];
    return [p[0] + u * (q[0] - p[0]), p[1] + u * (q[1] - p[1]), u < 0.5 ? p[2] : q[2], p[3] + u * (q[3] - p[3])];
  };
  const lo = Math.min(a, b), hi = Math.max(a, b);
  const out = [at(lo)];
  for (let k = 1; k < line.length - 1; k++) if (cum[k] > lo * L && cum[k] < hi * L) out.push(line[k]);
  out.push(at(hi));
  if (lo === 0) out[0] = line[0];
  if (hi === 1) out[out.length - 1] = line[line.length - 1];
  return a <= b ? out : out.reverse();
}

export function piecesCoords(g, pieces) {
  const out = [];
  for (const p of pieces) {
    const seg = cutLine(g, edgeLine(g, p.edge), p.a, p.b);
    for (const c of seg) {
      const last = out[out.length - 1];
      if (!last || last[0] !== c[0] || last[1] !== c[1] || last[2] !== c[2]) out.push(c);
    }
  }
  return out;
}

class MinHeap {
  constructor() { this.keys = []; this.vals = []; }
  get size() { return this.keys.length; }
  push(k, v) {
    const { keys, vals } = this;
    let i = keys.length;
    keys.push(k); vals.push(v);
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (keys[p] <= k) break;
      keys[i] = keys[p]; vals[i] = vals[p]; i = p;
    }
    keys[i] = k; vals[i] = v;
  }
  pop() {
    const { keys, vals } = this;
    const top = [keys[0], vals[0]];
    const k = keys.pop(), v = vals.pop();
    if (keys.length) {
      let i = 0;
      for (;;) {
        let c = 2 * i + 1;
        if (c >= keys.length) break;
        if (c + 1 < keys.length && keys[c + 1] < keys[c]) c++;
        if (keys[c] >= k) break;
        keys[i] = keys[c]; vals[i] = vals[c]; i = c;
      }
      keys[i] = k; vals[i] = v;
    }
    return top;
  }
}
