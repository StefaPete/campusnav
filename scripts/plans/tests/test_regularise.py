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
print("regularise tests: " + ("all passed" if not fails else f"{len(fails)} failed"))
sys.exit(1 if fails else 0)
