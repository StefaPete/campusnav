"""Correct the size and direction of published City West buildings (2026-12-22). The preprocessed models read every sheet as
1:200 and were fitted to footprints without their north arrow, so some buildings went live too small or turned. Each building in
FIX is taken from BASE (its published files), scaled to the sheet's scale bar, turned to its north arrow and refitted to its
footprint (rotation within 6 degrees, shift); all levels move as one, so rooms, doors, stairs and lifts keep their topology.
Walk edges are scaled, lifts / stairs keep their seconds, and every entrance is linked again to the nearest walk edge its link
can reach without crossing the building. AU also gets back the search entries lost in 4727cd3.
    python scripts/plans/correct_placement.py [CODE ...]"""
import json
import subprocess
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
import shapely.ops
from pyproj import Transformer
from shapely import affinity

ROOT = Path(__file__).resolve().parents[2]
CW = ROOT / "data" / "campus" / "CITY_WEST"
OUT = CW / "indoor"
BASE = "292462f"
# scale: sheet scale / published scale; turn: degrees anticlockwise to the sheet's north arrow; fp: area (m2) of the footprint
FIX = {
    "BH": {"scale": 1.5, "turn": 0, "why": "sheets 1:300 read as 1:200", "keep": [1, 2],
           # floor plate on A704PL03-05 (m from the sheet corner at 1:300): body with the south-east notch, balcony, lift, stairs
           "plate": {"levels": [3, 4, 5], "frame": {"BH3-11": [80.46, 46.0], "BH3-12": [73.52, 46.0]}, "rings": [
               [[4.63, 36.4], [103.0, 36.4], [103.0, 52.2], [63.2, 52.2], [63.2, 53.8], [4.63, 53.8]], [[63.0, 33.1], [66.0, 33.1], [66.0, 36.5], [63.0, 36.5]],
               [[8.9, 32.9], [15.6, 32.9], [15.6, 36.5], [8.9, 36.5]], [[48.5, 32.9], [55.3, 32.9], [55.3, 36.5], [48.5, 36.5]],
               [[91.7, 32.9], [98.5, 32.9], [98.5, 36.5], [91.7, 36.5]]]}},
    "Y": {"scale": 1.25, "turn": 0, "why": "sheets 1:250 read as 1:200", "z": 9.9, "keep": [1, 2],
          "plate": {"levels": [3, 4], "footprint": 1.0}},
    "HB": {"scale": 1.2, "turn": 0, "why": "sheets 1:300 published at 1:250"},
    "BE": {"scale": 1.0, "turn": 90, "why": "north arrow up, published a quarter turn off",
           "door": {"level": 1, "room": "BE1-07"}},  # main foyer: lifts down to Hindley Street (street level not on the sheet)
    "AU": {"scale": 1.0, "turn": 180, "why": "north arrow right, published upside down",
           "door": {"level": 0, "north_at": 0.8},  # Currie Street doors beside the lifts (sheet A716PL0G), 80 % along from the west
           "levels": {0: (2.8, 15.2)}},  # mezzanine sheet without a lift or stair core: placed by the frame it shares with L1
    "PH": {"scale": 1.0, "turn": 180, "why": "north arrow up, published upside down", "keep": [1]},
    "7B": {"scale": 1.0, "turn": 180, "why": "north arrow up, published upside down"},
    # placed right, but on wrong floor heights (level 2 is the plaza level of the whole core: bridges run level to BH, GK, HH)
    "CS": {"z": 7.6, "keep": [], "doors": [("CS2-40", "W"), ("CS2-44", "N")], "why": "level 2 at the plaza, as HH and BH"},
    # EM / WL: two storeys / one storey, then level with RR / GK, whose links the sheets draw level (A702 / A705, A703 / A706 PL03-05)
    "EM": {"z": 9.26, "keep": [], "doors": [("EM2-14", "S")], "why": "level 2 at the plaza, level with RR (bridges L3-L5)"},
    "WL": {"z": 4.51, "keep": [], "doors": [("WL2-23", "S"), ("WL2-19", "S")], "why": "level 2 at the plaza, level with GK (bridges L3-L5)"},
    # RR: a plan build since round 13 (build_building.py, z_ground 38.37: its published floors). H (round 13): floors as BH's, so the
    # bridge H5-E02 to BH level 5 is level (user, 2026-12-22); level 2 then 1.76 m above the street DEM at its entrances
    "H": {"z": 1.76, "join": False, "why": "floors as BH's: level 5 level with BH level 5 (bridge)"},
}
# z: m added to every floor; keep: levels whose street entrances stay (the others were floors far above / below the street);
# doors: entrances read from the level 2 sheet (room, side); plate: levels cut to the floor plate of the sheet, its frame fitted to the named rooms
# "door" replaces a building's guessed entrances (made for the wrong direction) by its street entrance, linked north
AU_SEARCH = "18fa74b"  # last commit with AU's full search list
ND = 7
TO_M = Transformer.from_crs(4326, 7854, always_xy=True)
TO_D = Transformer.from_crs(7854, 4326, always_xy=True)


def published(name, rev=BASE):
    return json.loads(subprocess.check_output(["git", "show", f"{rev}:data/campus/CITY_WEST/indoor/{name}"], cwd=ROOT))


def metric(geom):
    return shapely.make_valid(shapely.transform(geom, lambda c: np.c_[TO_M.transform(c[:, 0], c[:, 1])]))


def iou(a, b):
    return a.intersection(b).area / a.union(b).area


def footprints(near):
    fs = [gpd.read_file(CW / "buildings_public.geojson").to_crs(7854)]
    if (ROOT / "data" / "OSM_CW.gpkg").exists():
        fs.append(gpd.read_file(ROOT / "data" / "OSM_CW.gpkg", layer="multipolygons").to_crs(7854))
    return [g for f in fs for g in f.geometry if g is not None and g.distance(near) < 4 and g.area > 120]


def fit(levels, prints, scale, turn):
    """best (iou, matrix) of the rigid fit of any level outline to any footprint; matrix as shapely affine_transform wants it"""
    best = (0, None)
    for u in levels:
        for f in prints:
            for r in np.arange(-6, 6.1, 1.0):
                c = u.centroid
                v = affinity.rotate(affinity.scale(u, scale, scale, origin=c), turn + r, origin=c)
                x, y = f.centroid.x - v.centroid.x, f.centroid.y - v.centroid.y
                s, st = iou(affinity.translate(v, x, y), f), 4.0
                while st > 0.1:
                    q = max((iou(affinity.translate(v, x + i * st, y + j * st), f), x + i * st, y + j * st) for i in (-1, 0, 1) for j in (-1, 0, 1))
                    if q[0] > s + 1e-6:
                        s, x, y = q
                    else:
                        st /= 2
                if s > best[0]:
                    a = np.radians(turn + r)
                    m = scale * np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
                    t = np.array([c.x + x, c.y + y]) - m @ np.array([c.x, c.y])
                    best = (s, (m, t), f, turn + r)
    return best


def mover(m, t):
    def f(c):
        x, y = TO_M.transform(c[:, 0], c[:, 1])
        q = np.c_[x, y] @ m.T + t
        return np.round(np.c_[TO_D.transform(q[:, 0], q[:, 1])], ND)
    return f


def correct(code, entry, walk):
    cfg = FIX[code]
    graph, rooms, walls = (published(f"{code}_{k}") for k in ("graph.json", "rooms.geojson", "walls.geojson"))
    if code == "AU":
        restore_search(entry, graph, rooms)
    if "scale" not in cfg:
        heights(graph, entry, cfg)
        if cfg.get("join", True):  # join: False = floor heights only (a plan build's topology as published)
            join_parts(graph, entry)
        relink(graph, entry, walk, only_new=True)
        graph["placement"] = {"z_shift_m": cfg.get("z", 0), "why": cfg["why"], "base": BASE}
        write(code, graph, rooms, walls)
        print(f"{code}: floors {cfg.get('z', 0):+} m; {len(graph['entrance_links'])} entrances, links {sorted(x['length_m'] for x in graph['entrance_links'])} m")
        return
    outlines = [metric(shapely.geometry.shape(lv["outline"])).buffer(1).buffer(-1) for lv in entry["levels"]]
    near = shapely.union_all(outlines)
    s0 = max(iou(u, f) for u in outlines for f in footprints(near))
    s, (m, t), print_, turn = fit(outlines, footprints(near), cfg["scale"], cfg["turn"])
    mv = mover(m, t)
    pt = lambda lon, lat: [float(v) for v in mv(np.array([[lon, lat]]))[0]]
    geo = lambda g: shapely.geometry.mapping(shapely.transform(shapely.geometry.shape(g), mv))
    xy = mv(np.array([n[:2] for n in graph["nodes"]], float))
    graph["nodes"] = [[float(p[0]), float(p[1]), *n[2:]] for p, n in zip(xy, graph["nodes"])]
    k = cfg["scale"]
    graph["edges"] = [e if e[4] in graph["connectors"] else [e[0], e[1], round(e[2] * k, 2), round(e[3] * k, 2), e[4]] for e in graph["edges"]]
    for fc in (rooms, walls):
        for f in fc["features"]:
            f["geometry"] = geo(f["geometry"])
    for lv in entry["levels"]:
        lv["outline"] = geo(lv["outline"])
    for r in entry["search"] + entry.get("labels", []):
        r["lon"], r["lat"] = pt(r["lon"], r["lat"])
    b = shapely.union_all([shapely.make_valid(shapely.geometry.shape(lv["outline"])) for lv in entry["levels"]]).bounds
    entry["bounds"] = [[round(b[0], ND), round(b[1], ND)], [round(b[2], ND), round(b[3], ND)]]
    for lv, d in cfg.get("levels", {}).items():
        shift_level(graph, rooms, walls, entry, lv, d)
    if "door" in cfg:
        street_door(graph, entry, cfg["door"], print_)
    if "plate" in cfg:
        cut_plate(graph, rooms, entry, cfg["plate"], print_)
    heights(graph, entry, cfg)
    join_parts(graph, entry)
    relink(graph, entry, walk, north="door" in cfg)
    graph["placement"] = {"scale": k, "turn_deg": round(float(turn), 1), "why": cfg["why"], "base": BASE}
    write(code, graph, rooms, walls)
    ln = [x["length_m"] for x in graph["entrance_links"]]
    print(f"{code}: x{k}, turned {turn:.0f} deg; footprint match {s0:.2f} -> {s:.2f} ({print_.area:.0f} m2); "
          f"{len(ln)} entrances, links {min(ln)}-{max(ln)} m; {len(entry['search'])} searchable rooms")


def write(code, graph, rooms, walls):
    for n, d in (("graph.json", graph), ("rooms.geojson", rooms), ("walls.geojson", walls)):
        (OUT / f"{code}_{n}").write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")


def heights(graph, entry, cfg):
    """floor heights, and street entrances only on the street level"""
    dz = cfg.get("z", 0)
    graph["nodes"] = [[*n[:3], round(n[3] + dz, 2)] for n in graph["nodes"]]
    for lv in graph["levels"] + entry["levels"]:
        lv["z_floor_m_ahd"] = round(lv["z_floor_m_ahd"] + dz, 2)
    for zn in graph.get("zones", []):  # plan builds: zone floors move with the rest, entrances keep their DEM
        zn["z_m_ahd"] = round(zn["z_m_ahd"] + dz, 2)
    for k in graph["entrance_links"]:
        if "dz_to_l02_m" in k:
            k["dz_to_l02_m"] = round(k["dz_to_l02_m"] - dz, 2)
    if "keep" in cfg:
        ok = {k["node"] for k in graph["entrance_links"] if graph["nodes"][k["node"]][2] in cfg["keep"]}
        graph["entrance_links"] = [k for k in graph["entrance_links"] if k["node"] in ok]
        graph["entrances"] = [n for n in graph["entrances"] if n in ok]
    polys = {f["properties"]["room_id"]: metric(shapely.geometry.shape(f["geometry"])) for f in published(f"{entry['code']}_rooms.geojson")["features"]}
    xy = np.array([TO_M.transform(n[0], n[1]) for n in graph["nodes"]])
    for room, side in cfg.get("doors", []):
        c = polys[room].centroid
        d = {"N": (0, 1), "S": (0, -1), "W": (-1, 0)}[side]
        ray = shapely.LineString([(c.x, c.y), (c.x + 60 * d[0], c.y + 60 * d[1])]).intersection(polys[room])
        p = max(shapely.get_coordinates(ray), key=lambda q: np.dot(q, d))
        ids = {n for e, r in zip(graph["edges"], graph["edge_rooms"]) if r == room for n in e[:2]} or {graph["rooms"][room]}
        near = min(ids, key=lambda i: np.hypot(*(xy[i] - p)))
        k, sec = len(graph["nodes"]), round(float(np.hypot(*(xy[near] - p))) / graph["walk_speed"], 2)
        graph["nodes"].append([*(round(v, ND) for v in TO_D.transform(*p)), *graph["nodes"][near][2:]])
        graph["edges"].append([k, near, sec, sec, "walk"])
        graph["edge_rooms"].append(None)
        graph["entrances"].append(k)
        graph["entrance_links"].append({"node": k, "kind": "walk", "step_free": True, "rooms": [room], "approximate": True})


def join_parts(graph, entry):
    """rooms that only a false street entrance reached: their part of the floor is joined to the reached part at the nearest points
    of the same level (step-free first, then standard; approximate, logged). A level no lift reaches stays without step-free access."""
    xy = np.array([TO_M.transform(n[0], n[1]) for n in graph["nodes"]])
    lev = np.array([n[2] for n in graph["nodes"]])
    want = {graph["rooms"][r["id"]] for r in entry["search"] if r["id"] in graph["rooms"]}
    stairs = {k for k, v in graph["connectors"].items() if v == "stair"} | {"steps"}
    done = []
    for flat in (True, False):
        while True:
            adj = {}
            for a, b, _, _, k in graph["edges"]:
                if not (flat and k in stairs):
                    adj.setdefault(a, []).append(b)
                    adj.setdefault(b, []).append(a)
            seen = {k["node"] for k in graph["entrance_links"] if k["step_free"] or not flat}
            todo = list(seen)
            while todo:
                for m in adj.get(todo.pop(), []):
                    if m not in seen:
                        seen.add(m)
                        todo.append(m)
            best = None
            for lv in sorted({int(lev[n]) for n in want - seen}):
                rest = [n for n in adj if n not in seen and lev[n] == lv and (n in want or adj[n])]
                ins = [n for n in seen if lev[n] == lv]
                if not rest or not ins:
                    continue
                d = np.hypot(*(xy[rest][:, None] - xy[ins][None]).transpose(2, 0, 1))
                i, j = np.unravel_index(d.argmin(), d.shape)
                if d[i, j] <= 12 and (best is None or d[i, j] < best[0]):
                    best = (float(d[i, j]), rest[i], ins[j], lv)
            if best is None:
                break
            sec = round(best[0] / graph["walk_speed"], 2)
            graph["edges"].append([best[1], best[2], sec, sec, "walk"])
            graph["edge_rooms"].append(None)
            done.append(best[0])
    if done:
        graph["placement_joins"] = len(done)
        print(f"  {entry['code']}: {len(done)} cut-off parts joined, {max(done):.1f} m at most")


def cut_plate(graph, rooms, entry, cfg, print_):
    """sheet frame -> map from rooms closed by walls (frame: centre on the sheet), then everything on the levels cut to the plate"""
    if "footprint" in cfg:  # the two wings and the atrium between them, plus this many m
        plate = shapely.convex_hull(print_).buffer(cfg["footprint"])
        print(f"  floor plate = footprint hull, {plate.area:.0f} m2")
    else:
        polys = {f["properties"]["room_id"]: f for f in rooms["features"]}
        turn = np.radians(3.0)
        r = np.array([[np.cos(turn), -np.sin(turn)], [np.sin(turn), np.cos(turn)]])
        near = [np.array(metric(shapely.geometry.shape(polys[k]["geometry"])).centroid.coords[0]) - r @ np.array([x, -y]) for k, (x, y) in cfg["frame"].items()]
        t = np.mean(near, axis=0)
        plate = shapely.union_all([shapely.Polygon([r @ np.array([x, -y]) + t for x, y in ring]) for ring in cfg["rings"]]).buffer(0.3)
        print(f"  floor plate {plate.area:.0f} m2; frame spread {np.ptp(near, axis=0).round(1)} m")
    deg = lambda g: shapely.set_precision(shapely.transform(g, lambda c: np.c_[TO_D.transform(c[:, 0], c[:, 1])]), 10 ** -ND)
    out = []
    for f in rooms["features"]:
        if f["properties"]["level"] in cfg["levels"]:
            g = metric(shapely.geometry.shape(f["geometry"])).intersection(plate)
            if g.area < 0.3:
                continue
            f["geometry"] = shapely.geometry.mapping(deg(shapely.union_all([p for p in shapely.get_parts(g) if p.geom_type in ("Polygon", "MultiPolygon")])))
        out.append(f)
    gone = {f["properties"]["room_id"] for f in rooms["features"]} - {f["properties"]["room_id"] for f in out}
    assert not gone & {r["id"] for r in entry["search"]}, "the plate removes a searchable room"
    rooms["features"] = out
    graph["rooms"] = {k: v for k, v in graph["rooms"].items() if k not in gone}
    graph["edge_rooms"] = [None if r in gone else r for r in graph["edge_rooms"]]
    for o in entry["levels"]:
        if o["level"] in cfg["levels"]:
            o["outline"] = shapely.geometry.mapping(deg(metric(shapely.geometry.shape(o["outline"])).intersection(plate)))
    inner = plate.buffer(-0.6)
    for n in graph["nodes"]:
        if n[2] in cfg["levels"]:
            p = shapely.Point(*TO_M.transform(n[0], n[1]))
            if not plate.covers(p):
                q = shapely.ops.nearest_points(inner, p)[0]
                n[0], n[1] = (round(v, ND) for v in TO_D.transform(q.x, q.y))


def restore_search(entry, graph, rooms):
    have = {f["properties"]["room_id"]: f["properties"] for f in rooms["features"] if f["properties"]["room_id"]}
    old = next(b for b in published("index.json", AU_SEARCH)["buildings"] if b["code"] == "AU")["search"]
    known = {r["id"] for r in entry["search"]}
    for r in old:
        if r["id"] in have and r["id"] in graph["rooms"] and r["id"] not in known:
            n = graph["nodes"][graph["rooms"][r["id"]]]
            entry["search"].append({**r, "level": int(have[r["id"]]["level"]), "lon": n[0], "lat": n[1]})
    entry["search"].sort(key=lambda r: (r["level"], r["id"]))


def shift_level(graph, rooms, walls, entry, lv, d):
    mv = mover(np.eye(2), np.array(d, float))
    sh = lambda g: shapely.geometry.mapping(shapely.transform(shapely.geometry.shape(g), mv))
    pt = lambda p: [float(v) for v in mv(np.array([p[:2]], float))[0]]
    graph["nodes"] = [[*pt(n), *n[2:]] if n[2] == lv else n for n in graph["nodes"]]
    for f in rooms["features"] + walls["features"]:
        if f["properties"]["level"] == lv:
            f["geometry"] = sh(f["geometry"])
    for o in entry["levels"]:
        if o["level"] == lv:
            o["outline"] = sh(o["outline"])
    for r in entry["search"] + entry.get("labels", []):
        if r["level"] == lv:
            r["lon"], r["lat"] = pt([r["lon"], r["lat"]])


def street_door(graph, entry, d, print_):
    xy = np.array([TO_M.transform(n[0], n[1]) for n in graph["nodes"]])
    if "room" in d:
        node = graph["rooms"][d["room"]]
    else:  # a new node on the north edge of the footprint, joined to the nearest floor node of the entrance level
        c = np.array(print_.minimum_rotated_rectangle.exterior.coords)[:4]
        a, b = sorted(c[np.argsort(-c[:, 1])[:2]], key=lambda p: p[0])
        p = a + d["north_at"] * (b - a) + np.array([0, -0.5])
        used = {i for e in graph["edges"] for i in e[:2]}
        near = min((i for i in used if graph["nodes"][i][2] == d["level"]), key=lambda i: np.hypot(*(xy[i] - p)))
        dist = float(np.hypot(*(xy[near] - p)))
        node = len(graph["nodes"])
        graph["nodes"].append([*(round(v, ND) for v in TO_D.transform(*p)), d["level"], graph["nodes"][near][3]])
        sec = round(dist / graph["walk_speed"], 2)
        graph["edges"].append([node, near, sec, sec, "walk"])
        graph["edge_rooms"].append(None)
        print(f"  street door {dist:.1f} m from the floor network")
    graph["entrances"] = [node]
    graph["entrance_links"] = [{"node": node, "kind": "walk", "step_free": True, "rooms": [d["room"]] if "room" in d else [], "approximate": True}]


def relink(graph, entry, walk, north=False, only_new=False):
    floor = {lv["level"]: metric(shapely.geometry.shape(lv["outline"])) for lv in entry["levels"]}
    drop = set()
    for lk in graph["entrance_links"]:
        if only_new and "walk_lon" in lk:
            continue
        n = graph["nodes"][lk["node"]]
        p = shapely.Point(*TO_M.transform(n[0], n[1]))
        body = floor.get(n[2], shapely.Polygon()).buffer(-0.5)
        best = None
        for w in sorted(walk, key=lambda w: w.distance(p))[:40]:
            for q in [w.interpolate(w.project(p)), *[w.interpolate(d) for d in np.arange(0, w.length, 2.0)]]:
                ln = shapely.LineString([p, q])
                if north and not (q.y > p.y and abs(q.x - p.x) < 0.35 * (q.y - p.y)):
                    continue
                c = ln.length + (0 if north else 3) * ln.intersection(body).length  # through the building only if nothing else is near
                if best is None or c < best[0]:
                    best = (c, q, ln.length)
        lon, lat = TO_D.transform(best[1].x, best[1].y)
        if abs(n[3] - ground(best[1])) > 3:  # a door this far above / below the street is not a street door
            drop.add(lk["node"])
        lk.update(walk_lon=round(lon, ND), walk_lat=round(lat, ND), length_m=round(best[2], 2), flag=bool(best[2] > 10))
    graph["entrance_links"] = [k for k in graph["entrance_links"] if k["node"] not in drop]
    graph["entrances"] = [n for n in graph["entrances"] if n not in drop]


def ground(p, cache=[]):
    if not cache:
        n = np.array([q[:3] for q in json.loads((CW / "outdoor_graph.json").read_text(encoding="utf-8"))["nodes"]], float)
        cache.append((np.c_[TO_M.transform(n[:, 0], n[:, 1])], n[:, 2]))
    xy, z = cache[0]
    return float(z[np.hypot(xy[:, 0] - p.x, xy[:, 1] - p.y).argmin()])


def walk_lines():
    o = json.loads((CW / "outdoor_graph.json").read_text(encoding="utf-8"))
    return [shapely.LineString(np.c_[TO_M.transform([v[0] for v in g], [v[1] for v in g])])
            for g, e in zip(o["geom"], o["edges"]) if g and e[4] == "walk"]


def main():
    codes = sys.argv[1:] or list(FIX)
    index = json.loads((OUT / "index.json").read_text(encoding="utf-8"))
    base = {b["code"]: b for b in published("index.json")["buildings"]}
    walk = walk_lines()
    for i, b in enumerate(index["buildings"]):
        if b["code"] in codes:
            index["buildings"][i] = base[b["code"]]
            correct(b["code"], base[b["code"]], walk)
    (OUT / "index.json").write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
