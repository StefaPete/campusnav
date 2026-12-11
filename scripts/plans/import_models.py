"""Phase 3a slice 3 - import a preprocessed City West building model (data/building_models_json/CW/<code>/) into
the app's indoor files (data/campus/CITY_WEST/indoor/<code>_graph.json, _rooms.geojson, _walls.geojson and an index.json
entry, as scripts/plans/indoor_web.py writes them).

A model holds <code>_graph.json (nodes / edges as dicts), <code>_rooms.geojson (EPSG:4326, level as text, tier 0-2),
<code>_rooms_public.geojson, <code>_walls.geojson (lines), <code>_index.json (levels, z_base, entrances),
<code>_qa_report.json (per-level target counts) and <code>_summary.json. Only the JSON / GeoJSON files are read;
the model's labels/ and qa/ folders (plan-derived CSVs and renders) are never copied or published.

Gate (Phase 3a targets (a)-(d), per level; one listed exception per level and target is allowed, as for the plan
builds): (a) <= 1 label outside its polygon; (b) >= 95 % of the drawn doors join two rooms, else at most one
same-room door; (c) <= 1 tier-1 room without a door or not reachable (standard / step-free); (d) overlaps 0 and
>= 95 % covered. A building also needs >= 1 entrance. Mezzanine levels (level names that are not whole numbers) are
not imported. Tier-2 rooms are written as generic blocks (no id / name, category only, not searchable).

    python -I scripts/plans/import_models.py <code> [--out DIR]    gate + report (gis/plans/<code>_model_report.md);
                                                                   writes the web files to DIR only when the gate passes
"""
import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import nearest_points
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from room_partition import room_class  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "data" / "building_models_json" / "CW"
PUB = ROOT / "data" / "campus" / "CITY_WEST" / "indoor"
OUTDOOR = ROOT / "data" / "campus" / "CITY_WEST" / "outdoor_graph.json"
EXISTING = {"K", "DP", "L", "LB", "JS"}
ROUND = 7
LINK_FLAG_M = 30.0
WALL_W_M = 0.2
WALK_SPEED = 1.2


def whole(level):
    return re.fullmatch(r"\d+", str(level)) is not None


def gate(qa, entrances):
    """{level: [failed targets]} (empty lists pass); level 'all' for a building-wide failure."""
    out = {}
    for lv, d in qa.items():
        if not whole(lv):
            continue
        a, b, c, g = d["a_location"], d["b_doors"], d["c_reach"], d["d_geometry"]
        f = []
        if a["of"] - a["ok"] > 1:
            f.append(f"(a) {a['of'] - a['ok']} labels outside their polygon")
        if b["total"] and b["joined"] / b["total"] < 0.95 and b["same_room"] > 1:
            f.append(f"(b) {b['pct']} % of {b['total']} doors ({b['same_room']} same-room)")
        miss = c["tier1"] - min(c["with_door"], c["reach_std"], c["reach_stepfree"]) if c["tier1"] else 0
        if miss > 1:
            f.append(f"(c) {miss} of {c['tier1']} tier-1 rooms without a door or not reachable")
        if g["overlap_m2"] > 0 or g["coverage_pct"] < 95:
            f.append(f"(d) overlap {g['overlap_m2']} m2, coverage {g['coverage_pct']} %")
        out[lv] = f
    if not entrances:
        out["all"] = ["no entrance in the model"]
    return out


def convert(code, name, model, outdoor=None):
    """(graph, rooms geojson, walls geojson, index entry) in the app's shape from the model's parsed JSON."""
    mg, mr, mw, mi = model["graph"], model["rooms"], model["walls"], model["index"]
    zs = {int(l["level"]): l["z_base"] for l in mi["levels"] if whole(l["level"])}
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    to4326 = Transformer.from_crs(7854, 4326, always_xy=True)
    rooms, n_u = [], {}
    for f in mr["features"]:
        p = f["properties"]
        if not whole(p["level"]):
            continue
        lv = int(p["level"])
        rid, nm = p.get("room_id"), p.get("name") or ""
        if rid:
            cat, tier = room_class(nm, rid)
        else:  # unnamed space = circulation (a void is a tier-2 block)
            n_u[lv] = n_u.get(lv, 0) + 1
            rid = f"{code}{lv}-U{n_u[lv]:02d}"
            cat, tier = ("services", 2) if p["category"] == "void" else ("circulation", 1)
        if p["category"] in ("lift", "stair"):
            cat, tier = p["category"], 1
        rooms.append({"room_id": rid, "level": lv, "name": nm, "category": cat, "tier": tier, "geometry": shape(f["geometry"])})
    tree = {lv: STRtree([r["geometry"] for r in rooms if r["level"] == lv]) for lv in zs}
    by_lv = {lv: [r for r in rooms if r["level"] == lv] for lv in zs}
    hidden = {r["room_id"] for r in rooms if r["tier"] == 2}
    # graph: nodes [lon, lat, level, z]; edges [source, target, cost, seconds, kind]
    keep = {n["i"]: k for k, n in enumerate(x for x in mg["nodes"] if whole(x["level"]))}
    nodes, room_node, node_room = [], {}, {}
    for n in (x for x in mg["nodes"] if whole(x["level"])):
        lv = int(n["level"])
        nodes.append([n["lon"], n["lat"], lv, n["z"]])
        rid = (n.get("room") or "").split(":", 1)[-1] or None
        if not rid or rid not in {r["room_id"] for r in by_lv[lv]}:  # unnamed room: the polygon holding the node
            hit = tree[lv].query(shapely.Point(n["lon"], n["lat"]), predicate="within")
            rid = by_lv[lv][int(hit[0])]["room_id"] if len(hit) else None
        node_room[keep[n["i"]]] = rid
        if n["kind"] == "room" and rid:
            room_node.setdefault(rid, keep[n["i"]])
    edges, edge_rooms = [], []
    for e in mg["edges"]:
        if e["a"] not in keep or e["b"] not in keep:
            continue
        a, b = keep[e["a"]], keep[e["b"]]
        kind = e["kind"] if e["kind"] in ("stair", "lift") else ("walk" if e["step_free"] else "steps")
        edges.append([a, b, round(e["cost"], 2), round(e["time"], 2), kind])
        r = node_room.get(a) if node_room.get(a) == node_room.get(b) else None
        edge_rooms.append(None if r in hidden else r)
    ent = [keep[n["i"]] for n in mg["nodes"] if n["entrance"] and n["i"] in keep]
    graph = {"crs": "EPSG:4326", "building": code, "topology_src": "models", "walk_speed": WALK_SPEED,
             "levels": [{"level": l, "z_floor_m_ahd": z, "storey_height_m": mi.get("storey_height_m", 3.8)} for l, z in sorted(zs.items())],
             "zones": [], "z_note": "node z = floor (model z_base)", "node_fields": ["lon", "lat", "level", "z"], "nodes": nodes,
             "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": edges, "edge_rooms": edge_rooms,
             "connectors": {"stair": "stair", "lift": "lift"},
             "rooms": {k: v for k, v in room_node.items() if k not in hidden}, "entrances": ent, "entrance_links": []}
    if outdoor:  # entrances joined to the nearest City West walk edge (flag > LINK_FLAG_M)
        walk = [shapely.LineString(np.c_[to7854.transform([v[0] for v in g], [v[1] for v in g])])
                for g, ed in zip(outdoor["geom"], outdoor["edges"]) if ed[4] == "walk"]
        wt = STRtree(walk)
        for n in ent:
            p = shapely.Point(*to7854.transform(nodes[n][0], nodes[n][1]))
            q = nearest_points(walk[int(wt.nearest(p))], p)[0]
            lon, lat = to4326.transform(q.x, q.y)
            steps = any(e[4] == "steps" and n in e[:2] for e in edges)
            graph["entrance_links"].append({"node": n, "kind": "steps" if steps else "walk", "step_free": not steps,
                                            "rooms": [node_room.get(n)] if node_room.get(n) not in hidden else [],
                                            "walk_lon": round(lon, ROUND), "walk_lat": round(lat, ROUND),
                                            "length_m": round(q.distance(p), 2), "flag": bool(q.distance(p) > LINK_FLAG_M)})
    rj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"room_id": "" if r["tier"] == 2 else r["room_id"], "level": r["level"],
                                           "name": "" if r["tier"] == 2 else r["name"], "category": r["category"], "tier": r["tier"]},
         "geometry": shapely.geometry.mapping(shapely.set_precision(r["geometry"], 10 ** -ROUND))} for r in rooms]}
    wf = []  # model walls are lines: a thin polygon (WALL_W_M) per level, as the plan walls
    for lv in zs:
        ls = [shape(f["geometry"]) for f in mw["features"] if f["properties"]["level"] == str(lv)]
        if ls:
            xy = shapely.transform(shapely.union_all(ls), lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])])
            poly = shapely.transform(xy.buffer(WALL_W_M / 2, cap_style="flat"), lambda c: np.c_[to4326.transform(c[:, 0], c[:, 1])])
            wf.append({"type": "Feature", "properties": {"level": lv},
                       "geometry": shapely.geometry.mapping(shapely.set_precision(poly, 10 ** -ROUND))})
    wj = {"type": "FeatureCollection", "features": wf}
    reach, todo = set(ent), list(ent)
    adj = {}
    for a, b, *_ in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    while todo:
        for m in adj.get(todo.pop(), []):
            if m not in reach:
                reach.add(m)
                todo.append(m)
    search = [{"id": r["room_id"], "number": r["room_id"], "name": r["name"], "category": r["category"], "level": r["level"],
               "lon": round(r["geometry"].representative_point().x, ROUND), "lat": round(r["geometry"].representative_point().y, ROUND),
               "bldg": code, "tier": 1} for r in rooms
              if r["tier"] == 1 and r["name"] and graph["rooms"].get(r["room_id"]) in reach]
    allb = shapely.union_all([r["geometry"] for r in rooms]).bounds
    entry = {"id": f"CITY_WEST_{code}", "code": code, "name": name, "topology_src": "models",
             "bounds": [[round(allb[0], ROUND), round(allb[1], ROUND)], [round(allb[2], ROUND), round(allb[3], ROUND)]],
             "levels": [{"level": l, "name": f"L{l}", "z_floor_m_ahd": z,
                         "outline": shapely.geometry.mapping(shapely.set_precision(shapely.union_all(
                             [r["geometry"] for r in by_lv[l]]).buffer(1e-6).buffer(-1e-6), 10 ** -ROUND))} for l, z in sorted(zs.items())],
             "graph": f"{code}_graph.json", "rooms": f"{code}_rooms.geojson", "walls": f"{code}_walls.geojson", "search": search}
    return graph, rj, wj, entry


def load(code, root=MODELS):
    d = Path(root) / code
    rd = lambda s: json.loads((d / f"{code}_{s}").read_text(encoding="utf-8"))
    return {"graph": rd("graph.json"), "rooms": rd("rooms.geojson"), "walls": rd("walls.geojson"), "index": rd("index.json"),
            "qa": rd("qa_report.json")["qa"], "summary": rd("summary.json")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--out", type=Path, help="write the web files here when the gate passes")
    args = ap.parse_args()
    m = load(args.code)
    name = m["index"]["name"]
    res = gate(m["qa"], m["summary"]["entrances"])
    failed = {k: v for k, v in res.items() if v}
    L = [f"# {args.code} {name}: model import (Phase 3a slice 3)", "",
         f"Model: {len(m['qa'])} levels, {m['summary']['rooms']} rooms, {m['summary']['entrances']} entrances, fit IoU {m['summary'].get('iou')}.",
         f"Existing building (K, DP, L, LB, JS): {'yes: not overwritten' if args.code in EXISTING else 'no'}", "",
         "| level | result |", "|---|---|"]
    L += [f"| {k} | {'; '.join(v) if v else 'pass'} |" for k, v in res.items()]
    L += ["", f"Gate: {'PASS' if not failed else 'FAIL (' + str(len(failed)) + ' levels / items): not published'}"]
    rep = ROOT / "gis" / "plans" / f"{args.code}_model_report.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    if failed or args.code in EXISTING:
        return 1
    if args.out:
        outdoor = json.loads(OUTDOOR.read_text(encoding="utf-8")) if OUTDOOR.exists() else None
        g, r, w, e = convert(args.code, name, m, outdoor)
        args.out.mkdir(parents=True, exist_ok=True)
        for fn, obj in ((e["graph"], g), (e["rooms"], r), (e["walls"], w), (f"{args.code}_index_entry.json", e)):
            (args.out / fn).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        print(f"written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
