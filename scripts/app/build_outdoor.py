"""Phase 2f - outdoor walking network for campuses with outdoor_routing (PLAN.md "Phase 2f").

OSM ways (Overpass, cached in the work dir; network at build time only) within the campus bbox (aoi_dem) + pad:
footway / path / pedestrian / steps / service / living_street / cycleway (foot or access = no / private dropped);
residential / unclassified / tertiary (+ outdoor.join_extra per campus, Phase 2h) only where a way joins two
components; the largest component kept.
Topology nodes at junctions, ends and kind changes; each edge keeps its geometry densified to <= densify_m with
z (DEM, AHD) per vertex: nodata interpolated, interior smoothed (moving median), bridges linear between their
ends. Footpaths that OSM lacks: config extra_ways. Connectors: each P entrance (graph.json entrances, matched later by position) and each OSM entrance node to
a new node at the nearest walk edge; longer than connector_flag_m is flagged.
-> data/campus/<ID>/outdoor_graph.json (ODbL): nodes [lon, lat, z], edges [source, target, cost, seconds, kind]
(walk | steps | entrance; seconds = length / walk speed, cost = seconds), geom per edge [[lon, lat, z], ...],
connectors [{entrance: [lon, lat], node, length_m}], entrances [{node, osm_id, lon, lat}].
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import LineString, Point, box

log = logging.getLogger("app")
WALK = {"footway", "path", "pedestrian", "steps", "service", "living_street", "cycleway"}
JOIN = {"residential", "unclassified", "tertiary"}


def foot_ok(t):
    if t.get("foot") in ("yes", "designated", "permissive"):
        return True
    return t.get("foot") not in ("no", "private") and t.get("access") not in ("no", "private")


def fetch(cfg, cid, bbox, path: Path):
    """Overpass: highway ways and entrance nodes in bbox + pad (cached; delete the file to refetch)."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    from s01_aoi import overpass_post
    w, s, e, n = bbox
    p = cfg["outdoor"]["pad_deg"]
    q = (f'[out:json][timeout:90];(way["highway"]({s - p},{w - p},{n + p},{e + p});'
         f'node["entrance"]({s - p},{w - p},{n + p},{e + p}););out geom;')
    js = overpass_post(cfg["fp"]["aoi"]["overpass_url"], q)
    path.write_text(json.dumps(js), encoding="utf-8")
    log.info("%s: Overpass %d elements -> %s", cid, len(js["elements"]), path.name)
    return js


def components(n, pairs):
    if not pairs:
        return np.arange(n)
    a = np.array(pairs)
    m = coo_matrix((np.ones(len(a)), (a[:, 0], a[:, 1])), shape=(n, n))
    return connected_components(m, directed=False)[1]


def build(cfg, cid, bbox, data_dir: Path, work: Path, P_entrances, summary: dict):
    O = cfg["outdoor"]
    join_hw = JOIN | set((O.get("join_extra") or {}).get(cid, []))
    js = fetch(cfg, cid, bbox, work / f"{cid}_osm_paths.json")
    to7854 = lambda xy: gpd.GeoSeries.from_xy(*np.array(xy).T, crs=4326).to_crs(7854)  # noqa: E731
    clip = gpd.GeoSeries([box(*bbox)], crs=4326).to_crs(7854).iloc[0].buffer(O["clip_buffer_m"])
    ways = [x for x in js["elements"] if x["type"] == "way" and foot_ok(x.get("tags", {}))
            and x["tags"].get("highway") in WALK | join_hw]
    # segments (osm node pairs) inside the clip area, per way
    xy = {}
    for w in ways:
        for nid, g in zip(w["nodes"], w["geometry"]):
            xy[nid] = (g["lon"], g["lat"])
    ids = list(xy)
    idx = {k: i for i, k in enumerate(ids)}
    P = to7854([xy[k] for k in ids])
    PX, PY = P.x.to_numpy(), P.y.to_numpy()
    inside = np.array([clip.contains(Point(x, y)) for x, y in zip(PX, PY)])
    segs = []  # (a, b, way index)
    for wi, w in enumerate(ways):
        for a, b in zip(w["nodes"], w["nodes"][1:]):
            i, j = idx[a], idx[b]
            if inside[i] and inside[j] and i != j:
                segs.append((i, j, wi))
    base = [s for s in segs if ways[s[2]]["tags"]["highway"] in WALK]
    join = {}
    for s in segs:
        if ways[s[2]]["tags"]["highway"] in join_hw:
            join.setdefault(s[2], []).append(s)
    used = list(base)
    for _ in range(3):  # joining ways: added if they touch >= 2 components of the network so far
        comp = components(len(ids), [(a, b) for a, b, _ in used])
        touched = {i for a, b, _ in used for i in (a, b)}
        added = 0
        for wi, ss in list(join.items()):
            ends = {comp[i] for a, b, _ in ss for i in (a, b) if i in touched}
            if len(ends) >= 2:
                used += ss
                del join[wi]
                added += 1
        if not added:
            break
    comp = components(len(ids), [(a, b) for a, b, _ in used])
    nodes_used = sorted({i for a, b, _ in used for i in (a, b)})
    sizes = np.bincount(comp[nodes_used])
    big = int(np.argmax(sizes))
    keep = [s for s in used if comp[s[0]] == big]
    summary.update({"osm_ways": len(ways), "components": int((sizes > 0).sum()),
                    "largest_share": round(float(sizes[big] / sizes.sum()), 3),
                    "joining_ways": len({w for _, _, w in used if ways[w]["tags"]["highway"] in join_hw}),
                    "join_highways": sorted(join_hw),
                    "osm_timestamp": js.get("osm3s", {}).get("timestamp_osm_base")})
    # kind per segment: steps | walk; bridges marked for z
    kind = lambda wi: "steps" if ways[wi]["tags"]["highway"] == "steps" else "walk"  # noqa: E731
    bridge = lambda wi: ways[wi]["tags"].get("bridge", "no") not in ("no",)  # noqa: E731
    adj = {}
    for a, b, wi in keep:
        adj.setdefault(a, []).append((b, wi))
        adj.setdefault(b, []).append((a, wi))
    topo = {i for i, nb in adj.items() if len(nb) != 2
            or (kind(nb[0][1]), bridge(nb[0][1])) != (kind(nb[1][1]), bridge(nb[1][1]))}
    chains, seen = [], set()

    def walk_from(s, n0, wi0):
        ch, prev, cur, wi = [s], s, n0, wi0
        while True:
            seen.add(frozenset((prev, cur)))
            ch.append(cur)
            if cur in topo or cur == s:
                return ch, wi
            nxt = [(b, w) for b, w in adj[cur] if b != prev]
            if not nxt:
                return ch, wi
            prev, (cur, wi) = cur, nxt[0]

    for s in sorted(topo):
        for b, wi in adj[s]:
            if frozenset((s, b)) not in seen:
                chains.append(walk_from(s, b, wi))
    for s in list(adj):  # loops without a topology node
        for b, wi in adj[s]:
            if frozenset((s, b)) not in seen:
                topo.add(s)
                chains.append(walk_from(s, b, wi))
    # densify + z
    vrt = rasterio.open(work / "dem.vrt")

    def zs(x, y):
        z = np.array([v[0] for v in vrt.sample(list(zip(x, y)))], dtype=float)
        z[(z < -1000) | (z > 5000)] = np.nan
        return z

    def dense(ch):
        line = LineString([(PX[i], PY[i]) for i in ch])
        k = max(1, int(np.ceil(line.length / O["densify_m"])))
        pts = [line.interpolate(t, normalized=True) for t in np.linspace(0, 1, k + 1)]
        return np.array([p.x for p in pts]), np.array([p.y for p in pts]), line.length

    edges = []  # [a, b, x, y, z, length, kind, bridge]
    for ch, wi in chains:
        x, y, length = dense(ch)
        edges.append([ch[0], ch[-1], x, y, None, length, kind(wi), bridge(wi)])
    # node z (raw DEM at the node), then per edge: interior samples, nodata interpolated, smoothed, bridges linear
    tnodes = sorted({e[0] for e in edges} | {e[1] for e in edges})
    nz = dict(zip(tnodes, zs(PX[tnodes], PY[tnodes])))
    for e in edges:
        z = zs(e[2], e[3])
        z[0], z[-1] = nz[e[0]], nz[e[1]]
        e[4] = z
    summary["z_filled_edges"] = fill_nan(edges, nz)
    for e in edges:
        z = e[4]
        if e[7] or len(z) < 3:
            e[4] = np.linspace(z[0], z[-1], len(z))
        else:
            m = np.median(np.vstack([z[:-2], z[1:-1], z[2:]]), axis=0)
            e[4] = np.concatenate([[z[0]], m, [z[-1]]])
    # connectors: split the nearest walk edge at the projected point
    node_xy = {i: (PX[i], PY[i]) for i in tnodes}
    next_id = [len(ids)]

    def new_node(x, y, z):
        i = next_id[0]
        next_id[0] += 1
        node_xy[i] = (x, y)
        nz[i] = z
        return i

    def attach(x, y, within=None):
        """Node of the network nearest (x, y), its walk edge split there; farther than 'within': a new node of its own."""
        best = None
        for k, e in enumerate(edges):
            if e[6] != "walk":
                continue
            line = LineString(np.column_stack([e[2], e[3]]))
            d = line.distance(Point(x, y))
            if best is None or d < best[0]:
                best = (d, k, line.project(Point(x, y)), line)
        d, k, m, line = best
        if within is not None and d > within:
            return new_node(x, y, float(zs([x], [y])[0])), 0.0
        e = edges[k]
        cum = np.concatenate([[0], np.cumsum(np.hypot(np.diff(e[2]), np.diff(e[3])))])
        if m <= 0.5:
            return e[0], d
        if m >= cum[-1] - 0.5:
            return e[1], d
        j = int(np.searchsorted(cum, m))  # split point between vertex j-1 and j
        t = (m - cum[j - 1]) / (cum[j] - cum[j - 1])
        px, py = e[2][j - 1] + t * (e[2][j] - e[2][j - 1]), e[3][j - 1] + t * (e[3][j] - e[3][j - 1])
        pz = e[4][j - 1] + t * (e[4][j] - e[4][j - 1])
        nn = new_node(px, py, pz)
        a = [e[0], nn, np.r_[e[2][:j], px], np.r_[e[3][:j], py], np.r_[e[4][:j], pz], m, e[6], e[7]]
        b = [nn, e[1], np.r_[px, e[2][j:]], np.r_[py, e[3][j:]], np.r_[pz, e[4][j:]], cum[-1] - m, e[6], e[7]]
        edges[k] = a
        edges.append(b)
        return nn, d

    for way in (O.get("extra_ways") or {}).get(cid, []):  # footpaths that OSM lacks
        pts = [(q.x, q.y) for q in to7854(way)]
        a, b = attach(*pts[0], within=1.0)[0], attach(*pts[-1], within=1.0)[0]
        line = LineString([node_xy[a], *pts[1:-1], node_xy[b]])
        k = max(1, int(np.ceil(line.length / O["densify_m"])))
        cuts = sorted({*np.linspace(0, line.length, k + 1), *(line.project(Point(q)) for q in pts[1:-1])})
        x, y = np.array([line.interpolate(t).coords[0] for t in cuts]).T
        z = zs(x, y)
        z[0], z[-1] = nz[a], nz[b]
        edges.append([a, b, x, y, z, line.length, "walk", False])

    E = gpd.GeoSeries.from_xy(*np.array([p[:2] for p in P_entrances]).T, crs=4326).to_crs(7854) if P_entrances else []
    connectors = []
    for (lon, lat), p in zip([q[:2] for q in P_entrances], E):
        node, d = attach(p.x, p.y)
        connectors.append({"entrance": [round(lon, 7), round(lat, 7)], "node": node, "length_m": round(d, 2)})
    osm_ent = []
    for x in js["elements"]:
        if x["type"] == "node" and "entrance" in x.get("tags", {}):
            q = to7854([(x["lon"], x["lat"])]).iloc[0]
            if not clip.contains(q):
                continue
            node, d = attach(q.x, q.y)
            if d <= O.get("entrance_on_path_m", 0.5):  # on the path: the network node is the entrance, no edge
                osm_ent.append({"osm_id": x["id"], "node": node, "length_m": round(d, 2)})
                continue
            en = new_node(q.x, q.y, nz[node])
            edges.append([en, node, np.array([q.x, node_xy[node][0]]), np.array([q.y, node_xy[node][1]]),
                          np.array([nz[node], nz[node]]), d, "entrance", False])
            osm_ent.append({"osm_id": x["id"], "node": en, "length_m": round(d, 2)})
    # index + write
    order = sorted({e[0] for e in edges} | {e[1] for e in edges})
    ni = {k: i for i, k in enumerate(order)}
    ll = gpd.GeoSeries.from_xy([node_xy[k][0] for k in order], [node_xy[k][1] for k in order], crs=7854).to_crs(4326)
    speed = O["walk_speed"]
    allx = np.concatenate([e[2] for e in edges])
    ally = np.concatenate([e[3] for e in edges])
    gll = gpd.GeoSeries.from_xy(allx, ally, crs=7854).to_crs(4326)
    glon, glat = gll.x.to_numpy(), gll.y.to_numpy()
    out_edges, geom, o = [], [], 0
    for e in edges:
        n = len(e[2])
        sec = round(e[5] / speed, 2)
        out_edges.append([ni[e[0]], ni[e[1]], sec, sec, e[6]])
        geom.append([[round(glon[o + k], 7), round(glat[o + k], 7), round(float(e[4][k]), 2)] for k in range(n)])
        o += n
    doc = {"crs": "EPSG:4326", "z": "m AHD (DEM)", "walk_speed": speed,
           "source": "OpenStreetMap contributors (ODbL); elevation: ELVIS / Geoscience Australia, DEW / Location SA",
           "osm_timestamp": summary["osm_timestamp"],
           "node_fields": ["lon", "lat", "z"],
           "nodes": [[round(p.x, 7), round(p.y, 7), round(float(nz[k]), 2)] for k, p in zip(order, ll)],
           "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": out_edges, "geom": geom,
           "connectors": [{**c, "node": ni[c["node"]]} for c in connectors],
           "entrances": [{"osm_id": c["osm_id"], "node": ni[c["node"]], "length_m": c["length_m"],
                          "lon": round(ll.iloc[ni[c["node"]]].x, 7), "lat": round(ll.iloc[ni[c["node"]]].y, 7)}
                         for c in osm_ent]}
    out = data_dir / "campus" / cid / "outdoor_graph.json"
    out.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    ln = sum(e[5] for e in edges if e[6] != "entrance") / 1000
    zz = np.concatenate([e[4] for e in edges])
    summary.update({"nodes": len(order), "edges": len(out_edges), "vertices": int(sum(len(g) for g in geom)),
                    "km": round(ln, 1), "steps_edges": sum(e[6] == "steps" for e in edges),
                    "bridge_edges": sum(bool(e[7]) for e in edges), "z_min": round(float(np.nanmin(zz)), 2),
                    "z_max": round(float(np.nanmax(zz)), 2),
                    "connectors": [c["length_m"] for c in connectors],
                    "connectors_flagged": [c["length_m"] for c in connectors if c["length_m"] > O["connector_flag_m"]],
                    "osm_entrances": len(osm_ent), "kb": round(out.stat().st_size / 1e3, 1)})
    log.info("%s: outdoor graph %d nodes, %d edges, %d vertices, %.1f km (%d components before, largest %.0f %%, "
             "%d joining ways), connectors %s m, %d OSM entrances, %.0f kB -> %s", cid, summary["nodes"],
             summary["edges"], summary["vertices"], ln, summary["components"], 100 * summary["largest_share"],
             summary["joining_ways"], summary["connectors"], len(osm_ent), summary["kb"], out.name)
    if summary["largest_share"] < O.get("largest_min_share", 0.9):  # Phase 2h: the rest of the paths is dropped
        log.warning("%s: largest path component only %.0f %% of the nodes (the others are dropped): check OSM coverage "
                    "or outdoor.join_extra", cid, 100 * summary["largest_share"])
    if summary["connectors_flagged"]:
        log.warning("%s: connectors longer than %g m: %s", cid, O["connector_flag_m"], summary["connectors_flagged"])


def fill_nan(edges, nz):
    """nodata vertices: linear between the valid neighbours along the edge. Edges wholly outside the DEM: from
    the z of their end nodes, propagated through the network (linear between two known ends, constant from
    one); 0 only if no neighbour has z. Returns the number of edges filled from neighbours."""
    blank = []
    for e in edges:
        z = e[4]
        bad = np.isnan(z)
        if bad.all():
            blank.append(e)
        elif bad.any():
            k = np.arange(len(z))
            z[bad] = np.interp(k[bad], k[~bad], z[~bad])
        e[4] = z
        if not bad.all():  # node z consistent with the edge ends
            nz[e[0]] = e[4][0] if np.isnan(nz.get(e[0], np.nan)) else nz[e[0]]
            nz[e[1]] = e[4][-1] if np.isnan(nz.get(e[1], np.nan)) else nz[e[1]]
    todo = blank
    while todo:
        rest = []
        for e in todo:
            a, b = nz.get(e[0], np.nan), nz.get(e[1], np.nan)
            if np.isnan(a) and np.isnan(b):
                rest.append(e)
                continue
            a, b = (b, b) if np.isnan(a) else (a, a) if np.isnan(b) else (a, b)
            e[4] = np.linspace(a, b, len(e[4]))
            nz[e[0]], nz[e[1]] = a, b
        if len(rest) == len(todo):
            for e in rest:
                e[4] = np.zeros(len(e[4]))
            break
        todo = rest
    return len(blank)
