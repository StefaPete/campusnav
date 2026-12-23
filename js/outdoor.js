// Phase 2f: indoor graph (data/graph.json, unchanged) merged with a campus outdoor network
// (data/campus/<ID>/outdoor_graph.json) for point-to-point routing; snapping points to the network.
import { loadGraph } from './router.js';

// Merged graph JSON for loadGraph: indoor nodes (z = ground_m + z_floor), outdoor nodes (level 0, z AHD),
// indoor + outdoor edges, connector edges (kind 'entrance') from each P entrance (matched by position,
// <= 1 m) to its outdoor node ('entrance_steps' where it has a step: indoor.stepped_entrances). Outdoor steps and such
// entrances are step kinds (skipped in step-free mode).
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
    edges.push([near[0], c.node + n0, sec, sec, indoor.stepped_entrances?.includes(near[0]) ? 'entrance_steps' : 'entrance']);
  }
  const geom = new Array(e0).fill(null).concat(outdoor.geom, new Array(edges.length - e0 - outdoor.geom.length).fill(null));
  return {
    ...indoor, nodes, edges, geom, step_kinds: ['steps', 'entrance_steps'],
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

// Phase 3a slice 2a: a building's indoor graph from floor plans (K_graph.json: nodes [lon, lat, level, z?]; z per node,
// else levels[].z_floor_m_ahd) merged into a campus outdoor network at load. Indoor nodes first (node0 = their
// count), then the outdoor nodes (level 0). Each entrance link joins its entrance node to a point on the nearest
// outdoor edge (split there): kind 'entrance', or 'entrance_steps' (a step kind, skipped step-free) for an entry
// with steps. The local overlay (plan-derived outdoor paths, e.g. a walkway) joins its nodes to points on the given
// outdoor edges; its indoor_links join an overlay node to an indoor node (a step-free entrance, e.g. a ramp foot). Returns the graph JSON for loadGraph (with outdoor: {node0, edge0, edges, missing, entrances}).
export function mergeIndoor(outdoor, indoor, overlay = null) {
  const zf = new Map(indoor.levels.map((l) => [l.level, l.z_floor_m_ahd]));
  const n0 = indoor.nodes.length, e0 = indoor.edges.length, speed = outdoor.walk_speed;
  const nodes = indoor.nodes.map(([x, y, l, z]) => [x, y, l, z ?? zf.get(l)]).concat(outdoor.nodes.map(([x, y, z]) => [x, y, 0, z]));
  const edges = indoor.edges.concat(outdoor.edges.map(([s, t, c, sec, k]) => [s + n0, t + n0, c, sec, k]));
  const geom = new Array(e0).fill(null).concat(outdoor.geom);
  const kx = 6371008.8 * Math.PI / 180 * Math.cos(outdoor.nodes[0][1] * Math.PI / 180), ky = 6371008.8 * Math.PI / 180;
  const len = (a, b) => Math.hypot((b[0] - a[0]) * kx, (b[1] - a[1]) * ky);
  const parts = new Map(); // outdoor edge (merged index) -> the edges it was split into
  // nearest point on one of the given edges (default: all outdoor walk / steps edges) -> {e, i, u, d, at}
  const nearest = (lon, lat, cands) => {
    let best = null;
    for (const e of cands) {
      const geo = geom[e];
      for (let i = 1; i < geo.length; i++) {
        const ax = (geo[i - 1][0] - lon) * kx, ay = (geo[i - 1][1] - lat) * ky, dx = (geo[i][0] - geo[i - 1][0]) * kx,
          dy = (geo[i][1] - geo[i - 1][1]) * ky, l2 = dx * dx + dy * dy;
        const u = l2 > 0 ? Math.min(1, Math.max(0, -(ax * dx + ay * dy) / l2)) : 0, d = Math.hypot(ax + u * dx, ay + u * dy);
        if (!best || d < best.d) best = { e, i, u, d };
      }
    }
    return best;
  };
  const outdoorEdges = () => { const r = []; for (let e = e0; e < edges.length; e++) if (geom[e] && edges[e][4] !== 'entrance') r.push(e); return r; };
  // node at the point of edge e nearest (lon, lat): an end node, or a new node splitting the edge
  const splitAt = (lon, lat, e = null) => {
    const p = nearest(lon, lat, e === null ? outdoorEdges() : parts.get(e) ?? [e]);
    if (!p) return null;
    const geo = geom[p.e], a = geo[p.i - 1], b = geo[p.i];
    const at = [a[0] + p.u * (b[0] - a[0]), a[1] + p.u * (b[1] - a[1]), a[2] + p.u * (b[2] - a[2])];
    const A = [...geo.slice(0, p.i), at], B = [at, ...geo.slice(p.i)];
    let la = 0, lb = 0;
    for (let k = 1; k < A.length; k++) la += len(A[k - 1], A[k]);
    for (let k = 1; k < B.length; k++) lb += len(B[k - 1], B[k]);
    const [s, t, c, sec, kind] = edges[p.e];
    if (la < 0.01) return { node: s, d: p.d };
    if (lb < 0.01) return { node: t, d: p.d };
    const v = nodes.length, f = la / (la + lb);
    nodes.push([at[0], at[1], 0, at[2]]);
    edges[p.e] = [s, v, c * f, sec * f, kind];
    geom[p.e] = A;
    edges.push([v, t, c * (1 - f), sec * (1 - f), kind]);
    geom.push(B);
    const root = [...parts].find(([, l]) => l.includes(p.e))?.[0] ?? p.e;
    parts.set(root, [...(parts.get(root) ?? [root]), edges.length - 1]);
    return { node: v, d: p.d };
  };
  const link = (a, b, m, kind, g = null) => {
    const sec = Math.round((m / speed) * 100) / 100;
    edges.push([a, b, sec, sec, kind]);
    geom.push(g);
  };
  const missing = [];
  for (const l of indoor.entrance_links ?? []) {
    const j = splitAt(l.walk_lon, l.walk_lat);
    if (!j || j.d > 1) { missing.push(l.rooms?.[0] ?? l.node); continue; }
    link(j.node, l.node, l.length_m, l.step_free ? 'entrance' : 'entrance_steps');
  }
  if (overlay) {
    const o0 = nodes.length;
    for (const [x, y, z] of overlay.nodes) nodes.push([x, y, 0, z]);
    const zAt = (n) => nodes[n][3];
    overlay.edges.forEach(([s, t, c, sec, k], i) => {
      const g = overlay.geom[i], L = g.reduce((m, p, k2) => m + (k2 ? len(g[k2 - 1], p) : 0), 0);
      let run = 0;
      edges.push([s + o0, t + o0, c, sec, k]);
      geom.push(g.map((p, k2) => { run += k2 ? len(g[k2 - 1], p) : 0; const f = L > 0 ? run / L : 0;
        return [p[0], p[1], zAt(s + o0) + f * (zAt(t + o0) - zAt(s + o0))]; }));
    });
    for (const j of overlay.joins) {
      const at = splitAt(j.lon, j.lat, e0 + j.walk_edge);
      if (!at || at.d > 1) { missing.push(`overlay ${j.node}`); continue; }
      const a = nodes[j.node + o0], b = nodes[at.node];
      link(j.node + o0, at.node, j.length_m, 'walk', [[a[0], a[1], a[3]], [b[0], b[1], b[3]]]);
    }
    for (const l of overlay.indoor_links ?? []) link(l.node + o0, l.indoor_node, l.length_m, l.kind ?? 'entrance');
  }
  return {
    nodes, edges, geom, step_kinds: ['steps', 'entrance_steps'], connectors: indoor.connectors, rooms: indoor.rooms,
    edge_rooms: indoor.edge_rooms, // indoor edges keep their indices (first in edges)
    entrances: indoor.entrances, heuristic_speed: speed, l3_step_free: true,
    outdoor: { node0: n0, edge0: e0, edges: outdoor.edges.length, missing,
      entrances: outdoor.entrances.map((e) => ({ ...e, node: e.node + n0 })) },
  };
}

// Phase 3a slice 2b: the indoor graphs of several buildings of one campus as one graph for mergeIndoor: each
// building's nodes and edges after the previous ones (the first keeps its indices), node references offset
// (rooms, entrances, entrance links, overlay indoor links); overlays concatenated. parts: [{graph, overlay}].
// Bridges (part.bridges: [{node, to, to_node, length_m, kind?}], to = the other part's code) join two buildings on one floor;
// kind 'ramp' (round 13: floors that differ) becomes a 'ramp' edge, step-free like a bridge.
export function combineIndoor(parts) {
  if (parts.length === 1) return parts[0];
  const first = new Map(); // code -> first node
  const g = { nodes: [], edges: [], edge_rooms: [], connectors: {}, rooms: {}, entrances: [], entrance_links: [], levels: [],
    topology_src: parts[0].graph.topology_src };
  const ov = { nodes: [], edges: [], geom: [], joins: [], indoor_links: [] };
  let any = false;
  for (const { graph: b, overlay: o, code } of parts) {
    const n0 = g.nodes.length, e0 = g.edges.length;
    first.set(code ?? b.building, n0);
    g.nodes.push(...b.nodes);
    g.edges.push(...b.edges.map(([s, t, c, sec, k]) => [s + n0, t + n0, c, sec, k]));
    g.edge_rooms.length = e0;
    g.edge_rooms.push(...(b.edge_rooms ?? new Array(b.edges.length).fill(null)));
    Object.assign(g.connectors, b.connectors);
    for (const [id, n] of Object.entries(b.rooms)) g.rooms[id] = n + n0;
    g.entrances.push(...b.entrances.map((n) => n + n0));
    g.entrance_links.push(...(b.entrance_links ?? []).map((l) => ({ ...l, node: l.node + n0 })));
    g.levels.push(...b.levels);
    if (o) {
      any = true;
      const o0 = ov.nodes.length;
      ov.nodes.push(...o.nodes);
      ov.edges.push(...o.edges.map(([s, t, c, sec, k]) => [s + o0, t + o0, c, sec, k]));
      ov.geom.push(...o.geom);
      ov.joins.push(...o.joins.map((j) => ({ ...j, node: j.node + o0 })));
      ov.indoor_links.push(...(o.indoor_links ?? []).map((l) => ({ ...l, node: l.node + o0, indoor_node: l.indoor_node + n0 })));
    }
  }
  for (const { graph: b, code, bridges } of parts) {
    for (const x of bridges ?? []) {
      if (!first.has(x.to)) continue; // the other building's file did not load
      const sec = Math.round((x.length_m / b.walk_speed) * 100) / 100;
      g.edges.push([x.node + first.get(code ?? b.building), x.to_node + first.get(x.to), sec, sec, x.kind ?? 'bridge']);
      g.edge_rooms.push(null);
    }
  }
  return { graph: g, overlay: any ? ov : null };
}

export const loadIndoor = (outdoor, indoor, overlay) => {
  const json = mergeIndoor(outdoor, indoor, overlay);
  const g = loadGraph(json);
  g.outdoor = json.outdoor;
  return g;
};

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
