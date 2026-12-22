"""Bridges between City West buildings (2026-12-22): level links drawn on both buildings' sheets ("LINK", doors at each end, no
steps or ramp), walked indoors and step-free; round 13: also ramps between buildings whose floors differ (kind "ramp", the data's
height difference, step-free; the app says "Take the ramp up / down to ..."). Writes a door node at each end into the published graphs, the bridge floor as a room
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
# (x, y): EPSG:7854 point read from the sheets (round 13): the door is the from-room's point nearest to it, the link runs to the
#        to-room's nearest point (where the sheets draw the link through a space the data does not hold, e.g. Hawke's court H5-E01);
#        ((x, y), (x, y)): the door at the first point itself (the link's end on the sheet, in a space the data does not hold),
#        walked to the from-room's nearest walk nodes; the link runs to the to-room's point nearest to the second
# optional 5th: "ramp" (the floors differ; default "bridge": level)
BRIDGES = [
    # A707PL03-05 / A704PL03-05: HH foyers to BH lobbies
    ("HH3-01", "BH3-18", "BH3-E04", "mid"), ("HH4-01", "BH4-25", "BH4-E04", "mid"), ("HH5-01", "BH5-14", "BH5-E04", "mid"),
    # A701PL03-04: Y corridors between the named rooms (west, east); A704PL03-04: to the BH balcony (BH3-06, BH4-05), here its
    # pieces west of stair BH3-E02 / BH4-E02 and at BH3-09A / BH4-08
    ("Y3-56|Y3-58", "BH3-U04", "Y3-E02", "out"), ("Y3-20A|Y3-77", "BH3-U03", "Y3-E01", "out"),
    ("Y4-19|Y4-17", "BH4-U09", "Y4-E02", "out"), ("Y4-83", "BH4-U01", "Y4-E01", "out"),  # Y4-01 is not in the model
    # A703PL03-05 / A706PL03-05: WL corridors (west, east) straight out to the GK balcony
    *((f"WL{n}-{c}", f"GK{n}-01", f"WL{n}-{e}", "out") for n in (3, 4, 5) for c, e in (("22", "E02"), ("18", "E01"))),
    # A702PL03-05 / A705PL03-05: EM corridors to the RR balcony (round 13: RR built from its sheets, levels 3 and 4 published)
    ("EM3-14", "RR3-01", "EM3-E01", "out"), ("EM4-13", "RR4-01", "EM4-E01", "out"), ("EM5-13", "RR5-01", "EM5-E01", "out"),
    # round 13 (2026-12-22). A705PL04-05 / A706PL04-05: the RR balcony west to the GK balcony (LINK RR4-E03 / RR5-E03, level)
    ("RR4-01", "GK4-01", "RR4-E03", "out"), ("RR5-01", "GK5-01", "RR5-E03", "out"),
    # A720PL05 / A704PL05: LINK H5-E02 from Hawke's court (H5-E01, open, not in the data: walked from corridor H5-03's court door
    # south of forum H5-02 to the link's end at the court's east side) to the BH balcony's west end; level (user: Hawke's storeys as BH's)
    ("H5-03", "BH5-U02", "H5-E02", ((279985.5, 6132894.5), (279993.5, 6132899.5))),
    # A705PL05 / A720PL05: the ramp on the RR balcony (from its foot) and the passage into Hawke beside H5-03A-D to corridor H5-03;
    # the sheets draw it up to Hawke, the data has RR 1.83 m higher (user: a ramp with the data's heights); no number on the sheets
    ("RR5-01", "H5-03", "RR5-RAMP", (279949.2, 6132897.5), "ramp"),
    # A720PL05 / A718PL05: LINK H5-E03 from Hawke's court to the Kaurna exhibition K5-13 (a ramp: Kaurna 1.17 m higher in the data)
    ("H5-03", "K5-13", "H5-E03", (279973.3, 6132891.0), "ramp"),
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
    for a, b, rid, door, *kind in BRIDGES:
        A, lv = code_level(a)
        B = code_level(b)[0]
        kind = kind[0] if kind else "bridge"
        if isinstance(door, tuple):  # points read from the sheets: the rooms' nearest points to them
            at, to_at = door if isinstance(door[0], tuple) else (door, None)
            p = np.array(at, float) if to_at else shapely.get_coordinates(shapely.ops.nearest_points(poly[a], shapely.Point(at))[0])[0]
            q = shapely.get_coordinates(shapely.ops.nearest_points(shapely.Point(to_at or p), poly[b])[1])[0]
            up = q - p
        elif door == "mid":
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
        if not isinstance(door, tuple):  # straight across, as drawn, unless that misses the to-room or reaches it > 3 m further than its nearest point
            q = shapely.get_coordinates(shapely.ops.nearest_points(shapely.Point(p), poly[b])[1])[0]
            ray = shapely.get_coordinates(shapely.LineString([p, p + 40 * up]).intersection(poly[b]))
            if len(ray):
                hit = min(ray, key=lambda c: np.hypot(*(c - p)))
                q = hit if np.hypot(*(hit - p)) <= np.hypot(*(q - p)) + 3 else q
        d = float(np.hypot(*(q - p)))
        off = float(np.degrees(np.arccos(np.clip(np.dot(q - p, up) / (d * np.hypot(*up)), -1, 1))))
        na, nb = add_door(G[A], a, lv, p, xy[A]), add_door(G[B], b, lv, q, xy[B])
        link = {"node": na, "to": B, "to_node": nb, "length_m": round(d, 2), "level": lv}
        dz = round(G[B]["nodes"][nb][3] - G[A]["nodes"][na][3], 2)
        if kind == "ramp":  # js/outdoor.js: a 'ramp' edge (step-free), the app's step "Take the ramp up / down to ..."
            link.update(kind="ramp", rise_m=dz)
        elif abs(dz) > 0.5:
            raise SystemExit(f"{a} - {b}: floors {dz:+} m apart; a level bridge needs them within 0.5 m (or kind ramp)")
        entry[A].setdefault("bridges", []).append(link)
        w = np.array([-(q - p)[1], (q - p)[0]]) / d * WIDTH / 2
        ring = shapely.Polygon([deg(v) for v in (p - w, p + w, q + w, q - w)])
        R[code_level(rid)[0]]["features"].append({"type": "Feature", "properties": {"room_id": rid, "level": lv, "name": "RAMP" if kind == "ramp" else "LINK",
                                                  "category": "circulation", "tier": 1}, "geometry": shapely.geometry.mapping(ring)})
        print(f"{a} - {b}: {kind} {d:.1f} m, {off:.0f} deg off straight, floors {G[A]['nodes'][na][3]} / {G[B]['nodes'][nb][3]} m"
              + (f" (1:{d / abs(dz):.0f})" if kind == "ramp" and dz else ""))
    for c in codes:
        save(f"{c}_graph.json", G[c])
        save(f"{c}_rooms.geojson", R[c])
    save("index.json", index)


if __name__ == "__main__":
    main()
