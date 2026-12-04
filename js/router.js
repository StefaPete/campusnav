// A* router over data/graph.json (edge table: source, target, cost, seconds, kind).
// Profiles: standard, and stepFree (skips edges of stair connectors).

const EARTH_M_PER_DEG = 6371008.8 * Math.PI / 180;

export const NO_STEP_FREE_L3 =
  'No step-free route: the lift serves L1 and L2 only, so L3 can only be reached by stairs.';

// Build compact adjacency arrays (both directions) from the graph.json object.
export function loadGraph(json) {
  const n = json.nodes.length;
  const start = new Int32Array(n + 1);
  for (const [s, t] of json.edges) { start[s + 1]++; start[t + 1]++; }
  for (let i = 0; i < n; i++) start[i + 1] += start[i];
  const m = start[n];
  const to = new Int32Array(m), cost = new Float64Array(m), seconds = new Float64Array(m);
  const kind = new Array(m), stair = new Uint8Array(m), fill = start.slice(0, n);
  for (const [s, t, c, sec, k] of json.edges) {
    for (const [a, b] of [[s, t], [t, s]]) {
      const i = fill[a]++;
      to[i] = b; cost[i] = c; seconds[i] = sec; kind[i] = k;
      stair[i] = json.connectors[k] === 'stair' ? 1 : 0;
    }
  }
  const lon = new Float64Array(n), lat = new Float64Array(n), level = new Int8Array(n);
  json.nodes.forEach(([x, y, l], i) => { lon[i] = x; lat[i] = y; level[i] = l; });
  const lat0 = lat.reduce((a, b) => a + b, 0) / n;
  return {
    n, start, to, cost, seconds, kind, stair, lon, lat, level,
    rooms: json.rooms, entrances: json.entrances, connectors: json.connectors,
    kx: EARTH_M_PER_DEG * Math.cos(lat0 * Math.PI / 180), ky: EARTH_M_PER_DEG,
    speed: json.heuristic_speed,
  };
}

// Route between two places, each a room id or a node index (e.g. an entrance).
// Returns {found: true, path, coords, seconds, levels, vertical} or
// {found: false, message}.
export function route(g, fromId, toId, { stepFree = false } = {}) {
  const node = (x) => (typeof x === 'number' && x >= 0 && x < g.n ? x : g.rooms[x]);
  const s = node(fromId), t = node(toId);
  if (s === undefined || t === undefined) {
    return { found: false, message: `Unknown room: ${s === undefined ? fromId : toId}` };
  }
  const h = (i) => Math.hypot((g.lon[i] - g.lon[t]) * g.kx, (g.lat[i] - g.lat[t]) * g.ky) / g.speed;
  const dist = new Float64Array(g.n).fill(Infinity);
  const prev = new Int32Array(g.n).fill(-1), via = new Int32Array(g.n).fill(-1);
  const heap = new MinHeap();
  dist[s] = 0;
  heap.push(h(s), s);
  while (heap.size) {
    const [f, u] = heap.pop();
    if (u === t) break;
    if (f > dist[u] + h(u) + 1e-9) continue; // stale entry
    for (let i = g.start[u]; i < g.start[u + 1]; i++) {
      if (stepFree && g.stair[i]) continue;
      const v = g.to[i], d = dist[u] + g.cost[i];
      if (d < dist[v]) { dist[v] = d; prev[v] = u; via[v] = i; heap.push(d + h(v), v); }
    }
  }
  if (dist[t] === Infinity) {
    const l3 = g.level[s] === 3 || g.level[t] === 3;
    return {
      found: false,
      message: stepFree ? (l3 ? NO_STEP_FREE_L3 : 'No step-free route between these rooms.')
        : 'No route found between these rooms.',
    };
  }
  const edges = [];
  for (let v = t; v !== s; v = prev[v]) edges.push(via[v]);
  edges.reverse();
  const path = [s, ...edges.map((i) => g.to[i])];
  const levels = path.map((i) => g.level[i]).filter((l, k, a) => k === 0 || l !== a[k - 1]);
  const vertical = edges.filter((i) => g.connectors[g.kind[i]])
    .map((i) => ({ via: g.kind[i], type: g.connectors[g.kind[i]], to: g.level[g.to[i]] }));
  return {
    found: true,
    path,
    coords: path.map((i) => [g.lon[i], g.lat[i], g.level[i]]),
    seconds: edges.reduce((sum, i) => sum + g.seconds[i], 0),
    levels,
    vertical,
  };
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
