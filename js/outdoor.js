// Phase 2f: indoor graph (data/graph.json, unchanged) merged with a campus outdoor network
// (data/campus/<ID>/outdoor_graph.json) for point-to-point routing; snapping points to the network.
import { loadGraph } from './router.js';

// Merged graph JSON for loadGraph: indoor nodes (z = ground_m + z_floor), outdoor nodes (level 0, z AHD),
// indoor + outdoor edges, connector edges (kind 'entrance') from each P entrance (matched by position,
// <= 1 m) to its outdoor node. Outdoor steps are a step kind (skipped in step-free mode).
export function mergeGraph(indoor, outdoor, { groundM, levels }) {
  const zf = new Map(levels.map((l) => [l.level, l.z_floor]));
  const n0 = indoor.nodes.length, e0 = indoor.edges.length;
  const kx = 6371008.8 * Math.PI / 180 * Math.cos(indoor.nodes[0][1] * Math.PI / 180), ky = 6371008.8 * Math.PI / 180;
  const nodes = indoor.nodes.map(([x, y, l]) => [x, y, l, groundM + (zf.get(l) ?? 0)])
    .concat(outdoor.nodes.map(([x, y, z]) => [x, y, 0, z]));
  const edges = indoor.edges.concat(outdoor.edges.map(([s, t, c, sec, k]) => [s + n0, t + n0, c, sec, k]));
  const missing = [];
  for (const c of outdoor.connectors) {
    const near = indoor.entrances.map((i) => [i, Math.hypot((indoor.nodes[i][0] - c.entrance[0]) * kx,
      (indoor.nodes[i][1] - c.entrance[1]) * ky)]).sort((a, b) => a[1] - b[1])[0];
    if (!near || near[1] > 1) { missing.push(c.entrance); continue; }
    const sec = Math.round((c.length_m / outdoor.walk_speed) * 100) / 100;
    edges.push([near[0], c.node + n0, sec, sec, 'entrance']);
  }
  const geom = new Array(e0).fill(null).concat(outdoor.geom, new Array(edges.length - e0 - outdoor.geom.length).fill(null));
  return {
    ...indoor, nodes, edges, geom, step_kinds: ['steps'],
    outdoor: { node0: n0, edge0: e0, edges: outdoor.edges.length, missing,
      entrances: outdoor.entrances.map((e) => ({ ...e, node: e.node + n0 })) },
  };
}

export const loadMerged = (indoor, outdoor, opts) => {
  const json = mergeGraph(indoor, outdoor, opts);
  const g = loadGraph(json);
  g.outdoor = json.outdoor;
  return g;
};

// Phase 2h: an outdoor network alone as a routing graph (campus without indoor data yet, e.g. City East):
// nodes at level 0 with z AHD, no rooms or connectors; outdoor steps are a step kind (skipped step-free).
// Phase 3 merges the campus indoor graphs into it like mergeGraph does for P.
export function outdoorGraph(outdoor) {
  const g = loadGraph({
    nodes: outdoor.nodes.map(([x, y, z]) => [x, y, 0, z]), edges: outdoor.edges, geom: outdoor.geom,
    step_kinds: ['steps'], connectors: {}, rooms: {}, entrances: [], heuristic_speed: outdoor.walk_speed,
  });
  g.outdoor = { node0: 0, edge0: 0, edges: outdoor.edges.length, missing: [], entrances: outdoor.entrances };
  return g;
}

// cumulative lengths (m) per outdoor edge geometry, cached per graph
const cache = new WeakMap();
function lengths(g) {
  if (cache.has(g)) return cache.get(g);
  const out = g.geom.map((geo) => {
    if (!geo) return null;
    const cum = [0];
    for (let k = 1; k < geo.length; k++) cum.push(cum[k - 1] + Math.hypot((geo[k][0] - geo[k - 1][0]) * g.kx, (geo[k][1] - geo[k - 1][1]) * g.ky));
    return cum;
  });
  cache.set(g, out);
  return out;
}

// nearest point on an outdoor walk (or steps, unless stepFree) edge: {edge, t, lon, lat, z, dist} or null if
// farther than maxM. t: length fraction from the edge source.
export function snap(g, lon, lat, { maxM = 50, stepFree = false } = {}) {
  const L = lengths(g);
  let best = null;
  g.geom.forEach((geo, e) => {
    if (!geo) return;
    const k = g.edges[e][4];
    if (k === 'entrance' || (stepFree && g.isStair(k))) return;
    for (let i = 1; i < geo.length; i++) {
      const ax = (geo[i - 1][0] - lon) * g.kx, ay = (geo[i - 1][1] - lat) * g.ky;
      const bx = (geo[i][0] - lon) * g.kx, by = (geo[i][1] - lat) * g.ky;
      const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
      const u = len2 > 0 ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / len2)) : 0;
      const d = Math.hypot(ax + u * dx, ay + u * dy);
      if (!best || d < best.dist) {
        const total = L[e][L[e].length - 1];
        best = { edge: e, t: total > 0 ? (L[e][i - 1] + u * (L[e][i] - L[e][i - 1])) / total : 0, dist: d,
          lon: geo[i - 1][0] + u * (geo[i][0] - geo[i - 1][0]), lat: geo[i - 1][1] + u * (geo[i][1] - geo[i - 1][1]),
          z: geo[i - 1][2] + u * (geo[i][2] - geo[i - 1][2]) };
      }
    }
  });
  return best && best.dist <= maxM ? best : null;
}

// network point nearest to a building footprint ((Multi)Polygon): snapped from its outer-ring vertices
export function snapFootprint(g, geometry, opts) {
  const rings = (geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates).map((p) => p[0]);
  let best = null;
  for (const ring of rings) {
    for (const [x, y] of ring) {
      const s = snap(g, x, y, opts);
      if (s && (!best || s.dist < best.dist)) best = s;
    }
  }
  return best;
}
