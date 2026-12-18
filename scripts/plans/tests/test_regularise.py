"""Synthetic check of regularise.py (no plan data): a jagged room beside a wall with a 1 m door gap becomes its wall-bounded face;
the door still joins the room and the corridor; the corridor is outline - room - walls."""
import sys
from pathlib import Path

import shapely

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import regularise as RG  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        fails.append(name)


walls = shapely.MultiLineString([[(0, 0), (10, 0), (10, 6), (0, 6), (0, 0)], [(4, 0), (4, 2.5)], [(4, 3.5), (4, 6)]])
blob = shapely.Polygon([(0.3, 0.4), (3.5, 0.2), (3.7, 2.9), (3.4, 5.7), (0.5, 5.5), (0.2, 3.0)])  # jagged model room
corr = shapely.Polygon([(4.3, 0.3), (9.7, 0.3), (9.7, 5.7), (4.3, 5.7)])
rooms = [{"room_id": "T1-01", "level": 1, "category": "office", "g7": blob, "geometry": blob, "printed": 24.0},
         {"room_id": "T1-U01", "level": 1, "category": "circulation", "g7": corr, "geometry": corr}]
nodes = {1: [("door", shapely.Point(4, 3), None, ""), ("room", shapely.Point(2, 3), None, "T1-01")]}
summ = RG.apply("T", rooms, {1: walls}, nodes, lambda g: g, {"door": 0.5, "opening": 1.0}, write=False)
a, c = rooms[0]["g7"], rooms[1]["g7"]
check("room takes the wall-bounded face (4 x 6 m)", abs(a.area - 24) < 0.1 and abs(a.bounds[2] - 4) < 0.01, f"{a.area:.2f} m2 {a.bounds}")
check("the door gap is a sill, not a wall closure", summ["levels"][1]["sills"] >= 1, summ["levels"][1])
check("door joins the room and the corridor", {k for k, g in {"T1-01": a, "T1-U01": c}.items() if g.distance(shapely.Point(4, 3)) <= 0.5} == {"T1-01", "T1-U01"})
check("corridor = outline - room - walls, no overlap", a.intersection(c).area < 0.01 and c.area > 0.9 * corr.area, f"{c.area:.2f} m2")

# an unlabelled wall-bounded face beside a labelled room becomes a new room <id>_(1): unassigned, tier 2, inferred
walls2 = shapely.MultiLineString([[(0, 0), (10, 0), (10, 6), (0, 6), (0, 0)], [(4, 0), (4, 1)], [(4, 2), (4, 6)], [(0, 3), (4, 3)]])
r1 = shapely.Polygon([(0.2, 0.2), (3.8, 0.3), (3.7, 2.8), (0.3, 2.7)])
rooms2 = [{"room_id": "T1-01", "level": 1, "category": "office", "g7": r1, "geometry": r1},
          {"room_id": "T1-U01", "level": 1, "category": "circulation", "g7": corr, "geometry": corr}]
nodes2 = {1: [("door", shapely.Point(4, 1.5), None, ""), ("room", shapely.Point(2, 1.5), None, "T1-01")]}
RG.apply("T", rooms2, {1: walls2}, nodes2, lambda g: g, write=False)
got = {r["room_id"]: r for r in rooms2}
n1 = got.get("T1-01_(1)")
check("room takes its 4 x 3 m face", abs(got["T1-01"]["g7"].area - 12) < 0.1, f"{got['T1-01']['g7'].area:.2f} m2")
check("unlabelled face -> new room T1-01_(1) (unassigned, tier 2, inferred)", n1 is not None and abs(n1["g7"].area - 12) < 0.1
      and n1["category"] == "unassigned" and n1["tier"] == 2 and n1["inferred"], str(sorted(got)))
# round 3: a double-line wall (two lines 0.3 m apart) is one wall band: the strip is never a face; rooms fill up to it
walls3 = shapely.MultiLineString([[(0, 0), (10, 0), (10, 6), (0, 6), (0, 0)], [(4, 0), (4, 2.5)], [(4, 3.5), (4, 6)],
                                  [(4.3, 0), (4.3, 2.5)], [(4.3, 3.5), (4.3, 6)]])
band = RG.bands(RG.segments(walls3))
check("two parallel wall lines 0.3 m apart -> one wall band", abs(band.area - 0.3 * 5) < 0.1, f"{band.area:.2f} m2")
rooms3 = [{"room_id": "T1-01", "level": 1, "category": "office", "g7": blob, "geometry": blob},
          {"room_id": "T1-U01", "level": 1, "category": "circulation", "g7": corr, "geometry": corr}]
RG.apply("T", rooms3, {1: walls3}, nodes, lambda g: g, {"door": 0.5, "opening": 1.0}, write=False)
g3 = {r["room_id"]: r["g7"] for r in rooms3}
check("rooms fill up to the band, never into it", all(g.intersection(band).area < 0.02 for g in g3.values())
      and abs(g3["T1-01"].bounds[2] - 4) < 0.02 and g3["T1-U01"].bounds[0] <= 4.32, {k: [round(x, 2) for x in g.bounds] for k, g in g3.items()})
# round 3: no lost floor: rooms + the wall band cover the level (10 x 6 m) up to the wall lines
tot3 = shapely.union_all([r["g7"] for r in rooms3] + [band]).area
check("no floor lost: rooms + wall band cover the level", tot3 > 0.97 * 60, f"{tot3:.2f} m2")
# round 7 size correction: target = printed area, else the pre-v2 area; only when the pre-v2 area was closer to it
def run7(printed, pre, walls_, room, door=True, circ=corr):
    rs = [{"room_id": "T1-01", "level": 1, "category": "office", "name": "OFFICE", "g7": room, "geometry": room, "printed": printed,
           "pre_area": pre},
          {"room_id": "T1-U01", "level": 1, "category": "circulation", "g7": circ, "geometry": circ}]
    nd = {1: ([("door", shapely.Point(4, 3), None, "")] if door else []) + [("room", shapely.Point(1, 1), None, "T1-01")]}
    sm = RG.apply("T", rs, {1: walls_}, nd, lambda g: g, {"door": 0.5, "opening": 1.0}, write=False)
    return {r["room_id"]: r for r in rs}, sm["levels"][1].get("size", [])
box4 = shapely.box(0.2, 0.2, 3.8, 5.8)
got7d, sz7d = run7(6.0, 6.0, walls, box4)
check("too big, but no corner rectangle reaches the room's door (4, 3): not carved (the room keeps its door)",
      abs(got7d["T1-01"]["g7"].area - 24) < 0.1 and sz7d and sz7d[0][1].startswith("too big"), sz7d)
got7, sz7 = run7(6.0, 6.0, walls, box4, door=False)
g7_ = got7["T1-01"]["g7"]
x0, y0, x1, y1 = g7_.bounds
check("too big (24 m2 face, printed 6): carved to a ~6 m2 rectangle in the wall corner by the label, aspect <= 3",
      4.0 <= g7_.area <= 9.0 and abs(g7_.area - (x1 - x0) * (y1 - y0)) < 0.05 and max(x1 - x0, y1 - y0) <= 3.01 * min(x1 - x0, y1 - y0)
      and g7_.contains(shapely.Point(1, 1)) and x0 < 0.05 and y0 < 0.05, (round(g7_.area, 2), [round(v, 2) for v in g7_.bounds], sz7))
check("the rest of the face, open through the wall gap, joins the circulation", not any(k.startswith("T1-01_(") for k in got7)
      and got7["T1-U01"]["g7"].area > 0.9 * (corr.area + 24 - g7_.area) - 2, (sorted(got7), round(got7["T1-U01"]["g7"].area, 1)))
walls7c = shapely.MultiLineString([[(0, 0), (10, 0), (10, 6), (0, 6), (0, 0)], [(4, 0), (4, 6)]])
got7c, _ = run7(6.0, 6.0, walls7c, box4, door=False)
check("closed face: the rest becomes a new room T1-01_(1) (unassigned, tier 2)", "T1-01_(1)" in got7c
      and got7c["T1-01_(1)"]["tier"] == 2 and got7c["T1-01_(1)"]["g7"].area > 10, sorted(got7c))
got7n, sz7n = run7(6.0, 30.0, walls, box4)
check("the v2 area already closer to the target than the pre-v2 area: unchanged", abs(got7n["T1-01"]["g7"].area - 24) < 0.1 and not sz7n, sz7n)
hall = shapely.MultiLineString([[(0, 0), (10, 0), (10, 6), (0, 6), (0, 0)]])
small = shapely.box(0.0, 0.0, 2.0, 2.0)
got7g, sz7g = run7(8.0, 8.0, hall, small, door=False, circ=shapely.box(0, 0, 10, 6).difference(small))
gg = got7g["T1-01"]["g7"]
check("too small (4 m2 in an open hall, printed 8): grown into the circulation along its longest shared edge, ~8 m2",
      6.0 <= gg.area <= 9.0 and gg.contains(shapely.Point(1, 1)) and gg.intersection(got7g["T1-U01"]["g7"]).area < 0.01, (round(gg.area, 2), sz7g))

# round 9 carve fallback: no two-wall corner fits -> on the longest wall by the label, else a label-centred rectangle
long_room = shapely.box(0, 0, 10, 2)
qf = RG.carve(long_room, shapely.Point(5, 1), 6.0, shapely.MultiLineString([list(long_room.exterior.coords)]))
check("no corner fits (label mid-room): rectangle of ~6 m2 on the longest wall, centred on the label",
      qf is not None and 4.0 <= qf.area <= 9.0 and abs((qf.bounds[0] + qf.bounds[2]) / 2 - 5) < 0.3 and qf.contains(shapely.Point(5, 1))
      and (qf.bounds[1] < 0.01 or qf.bounds[3] > 1.99), qf and ([round(v, 2) for v in qf.bounds], round(qf.area, 2)))
qc = RG.carve(shapely.box(0, 0, 10, 10), shapely.Point(5, 5), 6.0, shapely.MultiLineString([[(50, 50), (60, 50)]]))
check("no wall at all: label-centred rectangle of ~6 m2", qc is not None and 4.0 <= qc.area <= 9.0 and qc.contains(shapely.Point(5, 5)),
      qc and [round(v, 2) for v in qc.bounds])
qd = RG.carve(shapely.box(0, 0, 10, 10), shapely.Point(5, 5), 6.0, shapely.MultiLineString([[(50, 50), (60, 50)]]), [shapely.Point(0, 9)])
check("fallback keeps the door rule: a door far from every rectangle -> not carved", qd is None, qd)

print("regularise tests: " + ("all passed" if not fails else f"{len(fails)} failed"))
sys.exit(1 if fails else 0)
