"""Bridges between City West buildings (2026-12-22): level links drawn on both buildings' sheets ("LINK", doors at each end, no
steps or ramp), walked indoors and step-free. Writes a door node at each end into the published graphs, the bridge floor as a room
of the building whose sheet numbers it, and the link itself as "bridges" of the first building's index.json entry (js/outdoor.js
combineIndoor joins the two graphs). Safe to run again. Run after indoor_web.py / correct_placement.py.
    python scripts/plans/bridges.py"""
import json
import re

import numpy as np
import shapely

from correct_placement import ND, OUT, TO_D, metric

# from, to room, id of the link on the sheet that numbers it, door:
# "mid": from is a room; sliding doors in the middle of its wall facing the to-room
# "out": from is the room (or "room|room": the two rooms) the link leaves straight out of, as drawn; the door is where that line
#        crosses the from-building's facade, in its nearest walkable circulation room; the link runs to the nearest point of the to-room
BRIDGES = [
    # A707PL03-05 / A704PL03-05: HH foyers to BH lobbies
    ("HH3-01", "BH3-18", "BH3-E04", "mid"), ("HH4-01", "BH4-25", "BH4-E04", "mid"), ("HH5-01", "BH5-14", "BH5-E04", "mid"),
    # A701PL03-04: Y corridors between the named rooms (west, east); A704PL03-04: to the BH balcony (BH3-06, BH4-05), here its
    # pieces west of stair BH3-E02 / BH4-E02 and at BH3-09A / BH4-08
    ("Y3-56|Y3-58", "BH3-U04", "Y3-E02", "out"), ("Y3-20A|Y3-77", "BH3-U03", "Y3-E01", "out"),
    ("Y4-19|Y4-17", "BH4-U09", "Y4-E02", "out"), ("Y4-83", "BH4-U01", "Y4-E01", "out"),  # Y4-01 is not in the model
    # A703PL03-05 / A706PL03-05: WL corridors (west, east) straight out to the GK balcony
    *((f"WL{n}-{c}", f"GK{n}-01", f"WL{n}-{e}", "out") for n in (3, 4, 5) for c, e in (("22", "E02"), ("18", "E01"))),
    # A702PL05 / A705PL05: EM corridor to the RR balcony (RR5-01); RR's levels 3 and 4 (links on A705PL03-04) are not published
    ("EM5-13", "RR5-U01", "EM5-E01", "out"),
]
NOT_WALKABLE = {"STAIR", "LIFT"}
WIDTH = 3.4  # m between the balustrades


def code_level(room):
    m = re.match(r"(.+?)(\d+)-", room)
    return m[1], int(m[2])


def walkable(graph, rooms, level):
    """circulation rooms with walk edges on the level, no stairs or lifts"""
    walk = {r for e, r in zip(graph["edges"], graph["edge_rooms"]) if r and graph["nodes"][e[0]][2] == level}
    return [f["properties"]["room_id"] for f in rooms["features"] if f["properties"]["level"] == level and f["properties"]["room_id"] in walk
            and f["properties"].get("category") == "circulation" and f["properties"].get("name") not in NOT_WALKABLE]


def load(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def save(name, d):
    (OUT / name).write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")


def deg(p):
    return [round(float(v), ND) for v in TO_D.transform(p[0], p[1])]


def add_door(graph, room, level, p, nodes_m):
    """a door node at p, joined to the two nearest walk nodes of its room"""
    ids = sorted({n for e, r in zip(graph["edges"], graph["edge_rooms"]) if r == room for n in e[:2]
                  if graph["nodes"][n][2] == level and n < len(nodes_m)})  # not another bridge's door
    near = sorted(ids, key=lambda i: np.hypot(*(nodes_m[i] - p)))[:2]
    k = len(graph["nodes"])
    graph["nodes"].append([*deg(p), level, graph["nodes"][near[0]][3]])
    for i in near:
        sec = round(float(np.hypot(*(nodes_m[i] - p))) / graph["walk_speed"], 2)
        graph["edges"].append([k, i, sec, sec, "walk"])
        graph["edge_rooms"].append(room)
    return k


def main():
    from correct_placement import TO_M
    index = load("index.json")
    entry = {b["code"]: b for b in index["buildings"]}
    codes = sorted({code_level(r)[0] for b in BRIDGES for r in b[:2]})
    G = {c: load(f"{c}_graph.json") for c in codes}
    R = {c: load(f"{c}_rooms.geojson") for c in codes}
    ids = {b[2] for b in BRIDGES}
    for c in codes:  # what an earlier run added
        b = G[c].pop("bridge_base", None)
        if b:
            for k, n in b.items():
                G[c][k] = G[c][k][:n]
        R[c]["features"] = [f for f in R[c]["features"] if f["properties"]["room_id"] not in ids]
        entry[c].pop("bridges", None)
        G[c]["bridge_base"] = {k: len(G[c][k]) for k in ("nodes", "edges", "edge_rooms")}
    xy = {c: np.array([TO_M.transform(n[0], n[1]) for n in G[c]["nodes"]]) for c in codes}
    poly = {f["properties"]["room_id"]: metric(shapely.geometry.shape(f["geometry"])) for c in codes for f in R[c]["features"]}
    for a, b, rid, door in BRIDGES:
        A, lv = code_level(a)
        B = code_level(b)[0]
        if door == "mid":
            box = np.array(poly[a].minimum_rotated_rectangle.exterior.coords)[:4]
            nw, ne = sorted(box[np.argsort(-box[:, 1])[:2]], key=lambda p: p[0])
            p = (nw + ne) / 2  # the sliding doors are in the middle of the foyer's north wall
            ax = (ne - nw) / np.hypot(*(ne - nw))
            up = np.array([-ax[1], ax[0]])
        else:  # straight out of the from-room(s) through the facade facing the to-building
            plate = {c: metric(shapely.geometry.shape(next(x["outline"] for x in entry[c]["levels"] if x["level"] == lv))) for c in (A, B)}
            box = np.array(plate[A].minimum_rotated_rectangle.exterior.coords)[:5]
            mid, to = box[:4].mean(axis=0), np.array(plate[B].centroid.coords[0]) - np.array(plate[A].centroid.coords[0])
            normals = [np.array([s[1], -s[0]]) / np.hypot(*s) for s in np.diff(box, axis=0)]
            up = max((n if np.dot(n, (u + v) / 2 - mid) > 0 else -n for n, u, v in zip(normals, box[:4], box[1:])), key=lambda n: np.dot(n, to))
            c = np.mean([poly[r].centroid.coords[0] for r in a.split("|")], axis=0)
            p = max(shapely.get_coordinates(shapely.LineString([c, c + 80 * up]).intersection(plate[A])), key=lambda v: np.dot(v, up))
            a = min(walkable(G[A], R[A], lv), key=lambda r: poly[r].distance(shapely.Point(p)))
        # straight across, as drawn, unless that misses the to-room or reaches it more than 3 m further than its nearest point
        q = shapely.get_coordinates(shapely.ops.nearest_points(shapely.Point(p), poly[b])[1])[0]
        ray = shapely.get_coordinates(shapely.LineString([p, p + 40 * up]).intersection(poly[b]))
        if len(ray):
            hit = min(ray, key=lambda c: np.hypot(*(c - p)))
            q = hit if np.hypot(*(hit - p)) <= np.hypot(*(q - p)) + 3 else q
        d = float(np.hypot(*(q - p)))
        off = float(np.degrees(np.arccos(np.clip(np.dot(q - p, up) / (d * np.hypot(*up)), -1, 1))))
        na, nb = add_door(G[A], a, lv, p, xy[A]), add_door(G[B], b, lv, q, xy[B])
        entry[A].setdefault("bridges", []).append({"node": na, "to": B, "to_node": nb, "length_m": round(d, 2), "level": lv})
        w = np.array([-(q - p)[1], (q - p)[0]]) / d * WIDTH / 2
        ring = shapely.Polygon([deg(v) for v in (p - w, p + w, q + w, q - w)])
        R[code_level(rid)[0]]["features"].append({"type": "Feature", "properties": {"room_id": rid, "level": lv, "name": "LINK",
                                                  "category": "circulation", "tier": 1}, "geometry": shapely.geometry.mapping(ring)})
        print(f"{a} - {b}: {d:.1f} m, {off:.0f} deg off straight, floors {G[A]['nodes'][na][3]} / {G[B]['nodes'][nb][3]} m")
    for c in codes:
        save(f"{c}_graph.json", G[c])
        save(f"{c}_rooms.geojson", R[c])
    save("index.json", index)


if __name__ == "__main__":
    main()
