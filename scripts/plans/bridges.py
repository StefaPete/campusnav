"""Bridges between City West buildings (2026-12-22): level links drawn on both buildings' sheets ("LINK", sliding doors at each
end), walked indoors and step-free. Writes a door node at each end into the published graphs, the bridge floor as a room of the
building whose sheet numbers it, and the link itself as "bridges" of the first building's index.json entry (js/outdoor.js
combineIndoor joins the two graphs). Safe to run again. Run after indoor_web.py / correct_placement.py.
    python scripts/plans/bridges.py"""
import json

import numpy as np
import shapely

from correct_placement import ND, OUT, TO_D, metric

# from room, to room, id of the bridge on the to-building's sheet (A707PL03-05, A704PL03-05)
BRIDGES = [("HH3-01", "BH3-18", "BH3-E04"), ("HH4-01", "BH4-25", "BH4-E04"), ("HH5-01", "BH5-14", "BH5-E04")]
WIDTH = 3.4  # m between the balustrades


def load(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def save(name, d):
    (OUT / name).write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")


def deg(p):
    return [round(float(v), ND) for v in TO_D.transform(p[0], p[1])]


def add_door(graph, room, level, p, nodes_m):
    """a door node at p, joined to the two nearest walk nodes of its room"""
    ids = sorted({n for e, r in zip(graph["edges"], graph["edge_rooms"]) if r == room for n in e[:2] if graph["nodes"][n][2] == level})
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
    codes = sorted({r[:2] for b in BRIDGES for r in b[:2]})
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
    for a, b, rid in BRIDGES:
        A, B, lv = a[:2], b[:2], int(a[2])
        box = np.array(poly[a].minimum_rotated_rectangle.exterior.coords)[:4]
        nw, ne = sorted(box[np.argsort(-box[:, 1])[:2]], key=lambda p: p[0])
        p = (nw + ne) / 2  # the sliding doors are in the middle of the foyer's north wall
        ax = (ne - nw) / np.hypot(*(ne - nw))
        up = np.array([-ax[1], ax[0]])
        ray = shapely.LineString([p, p + 40 * up]).intersection(poly[b])  # straight across, as drawn
        q = np.array(min(shapely.get_coordinates(ray), key=lambda c: np.hypot(*(c - p)))) if not ray.is_empty \
            else shapely.get_coordinates(shapely.ops.nearest_points(shapely.Point(p), poly[b])[1])[0]
        d = float(np.hypot(*(q - p)))
        off = float(np.degrees(np.arccos(np.clip(np.dot(q - p, up) / d, -1, 1))))
        na, nb = add_door(G[A], a, lv, p, xy[A]), add_door(G[B], b, lv, q, xy[B])
        entry[A].setdefault("bridges", []).append({"node": na, "to": B, "to_node": nb, "length_m": round(d, 2), "level": lv})
        w = np.array([-(q - p)[1], (q - p)[0]]) / d * WIDTH / 2
        ring = shapely.Polygon([deg(v) for v in (p - w, p + w, q + w, q - w)])
        R[B]["features"].append({"type": "Feature", "properties": {"room_id": rid, "level": lv, "name": "LINK", "category": "circulation", "tier": 1},
                                 "geometry": shapely.geometry.mapping(ring)})
        print(f"{a} - {b}: {d:.1f} m, {off:.0f} deg off straight, floors {G[A]['nodes'][na][3]} / {G[B]['nodes'][nb][3]} m")
    for c in codes:
        save(f"{c}_graph.json", G[c])
        save(f"{c}_rooms.geojson", R[c])
    save("index.json", index)


if __name__ == "__main__":
    main()
