"""Synthetic tests for scripts/plans/room_partition.py (no plan data). Run: python scripts/plans/tests/test_room_partition.py"""
import sys
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from room_partition import door_sides, partition_face, room_class, topology_qa  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}{f'  [{detail}]' if detail else ''}")
    if not ok:
        FAILS.append(name)


def near(a, b, tol):
    return abs(a - b) <= tol * b


# 1. open plan: three labelled rooms + corridor in one 20 x 10 m face (the Voronoi / "split" case)
face = box(0, 0, 20, 10)
seeds = [{"x": 3, "y": 7, "target_m2": 30}, {"x": 10, "y": 7, "target_m2": 40}, {"x": 17, "y": 7, "target_m2": 20}]
rooms, left = partition_face(face, seeds, res=0.1)
areas = [r.area for r in rooms]
check("open plan: each room within 12 % of its printed area (corners fill up)", all(near(a, s["target_m2"], 0.12) for a, s in zip(areas, seeds)),
      ", ".join(f"{a:.1f}" for a in areas))
check("open plan: each room holds its label point", all(r.contains(Point(s["x"], s["y"])) for r, s in zip(rooms, seeds)))
check("open plan: leftover = corridor (~110 m2), one piece", len(left) == 1 and near(left[0].area, 110, 0.05),
      f"{[round(g.area, 1) for g in left]}")
union = sum(areas) + sum(g.area for g in left)
check("open plan: rooms + leftover cover the face, no overlaps", near(union, 200, 0.02)
      and all(rooms[i].intersection(rooms[j]).area < 0.5 for i in range(3) for j in range(i + 1, 3)), f"{union:.1f}")

# 2. "over": one room whose face also holds the corridor; the room keeps its printed area
face2 = Polygon([(0, 0), (12, 0), (12, 8), (0, 8)])
rooms2, left2 = partition_face(face2, [{"x": 3, "y": 4, "target_m2": 24}], res=0.1)
check("over: room shrinks to its printed area (24 m2), rest is leftover", near(rooms2[0].area, 24, 0.03)
      and near(sum(g.area for g in left2), 72, 0.05), f"{rooms2[0].area:.1f} / {sum(g.area for g in left2):.1f}")

# 3. printed areas larger than the face: scaled together, relative sizes kept, nothing left over
rooms3, left3 = partition_face(box(0, 0, 10, 10), [{"x": 2, "y": 5, "target_m2": 90}, {"x": 8, "y": 5, "target_m2": 60}], res=0.1)
check("overfull: whole face shared 60 / 40, no leftover", near(rooms3[0].area, 60, 0.04) and near(rooms3[1].area, 40, 0.06)
      and not left3, f"{rooms3[0].area:.1f} / {rooms3[1].area:.1f} / {len(left3)}")

# 4. L-shaped face: growth follows walking distance, not straight lines through the wall corner
L = Polygon([(0, 0), (10, 0), (10, 3), (3, 3), (3, 10), (0, 10)])
rooms4, _ = partition_face(L, [{"x": 1.5, "y": 8.5, "target_m2": 15}, {"x": 8.5, "y": 1.5, "target_m2": 15}], res=0.1)
check("L-shape: both rooms connected single polygons with their labels", all(r.geom_type == "Polygon" for r in rooms4)
      and rooms4[0].contains(Point(1.5, 8.5)) and rooms4[1].contains(Point(8.5, 1.5)))
check("L-shape: the upper-arm room stays in the upper arm (y > 2.5)", rooms4[0].bounds[1] > 2.5, f"{rooms4[0].bounds}")

# 5. unknown printed area: room takes what it reaches (like Voronoi), no leftover
rooms5, left5 = partition_face(box(0, 0, 10, 4), [{"x": 2, "y": 2, "target_m2": 8}, {"x": 8, "y": 2, "target_m2": None}], res=0.1)
check("unknown area: room 1 = 8 m2, room 2 takes the rest", near(rooms5[0].area, 8, 0.04) and near(rooms5[1].area, 32, 0.04)
      and not left5, f"{rooms5[0].area:.1f} / {rooms5[1].area:.1f}")

# 6. door sides and topology QA
regions = [box(0, 0, 5, 5), box(5.2, 0, 10, 5)]
ch = LineString([(5.1, 2), (5.1, 3)])
check("door sides: joins the two rooms", set(door_sides(ch, regions)) == {0, 1}, f"{door_sides(ch, regions)}")
check("door sides: external door has one side outside", None in door_sides(LineString([(0, 2), (0, 3)]), regions))
qa = topology_qa([{"room_id": "A", "geometry": regions[0], "tier": 1, "label_xy": (2, 2)},
                  {"room_id": "B", "geometry": regions[1], "tier": 2, "label_xy": (7, 2)}],
                 [ch, LineString([(0, 2), (0, 3)])])
check("topology QA: 1 of 1 internal door resolved, 1 outside, labels inside", qa["doors_resolved"] == 1 and qa["doors_outside"] == 1
      and qa["label_inside_all"] == 1 and qa["pairs"] == [("A", "B")], f"{qa}")

# 7. room classes / tiers
cases = {"LECTURE THEATRE": ("teaching", 1), "OFFICE": ("office", 1), "MEETING": ("meeting", 1), "STORE": ("storage", 2),
         "COMMS": ("services", 2), "SWITCHROOM": ("services", 2), "ACCESSIBLE WC": ("toilet", 1), "FOYER": ("circulation", 1),
         "KITCHENETTE": ("amenity", 1), "KITCHEN": ("other", 2), "STUDIO": ("lab", 1), "GALLERY": ("lab", 1),
         "LIFT 1": ("lift", 1), "STAIR": ("stair", 1), "": ("unnamed", 2)}
bad = {k: room_class(k) for k, v in cases.items() if room_class(k) != v}
check("room classes and tiers", not bad, f"{bad}")
check("external id without a name", room_class("", "K2-E02") == ("external", 2))

print(f"room_partition tests: {'all passed' if not FAILS else f'{len(FAILS)} failed'}")
sys.exit(1 if FAILS else 0)
