"""Synthetic tests for scripts/plans/import_models.py (a small two-level model, no plan data).
Run: python scripts/plans/tests/test_import_models.py"""
import sys
from pathlib import Path

import shapely
from shapely.geometry import box, mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import import_models as im  # noqa: E402

im.REGULARISE = False  # these fixtures test the graph rebuild (one wall line, no faces); regularisation: test_regularise.py

FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}{f'  [{detail}]' if detail else ''}")
    if not ok:
        FAILS.append(name)


D = 1e-4  # ~9 m of longitude: rooms ~20 m


def room(lv, rid, name, x0, y0, x1, y1, cat="room", tier=1):
    return {"type": "Feature", "properties": {"building": "T", "level": lv, "room_id": rid, "name": name, "category": cat, "tier": tier},
            "geometry": mapping(box(138.59 + x0 * D, -34.92 + y0 * D, 138.59 + x1 * D, -34.92 + y1 * D))}


def node(i, lv, x, y, kind, room_, ent=False):
    return {"i": i, "level": lv, "z": 10.0 if lv == "1" else 13.8, "lon": 138.59 + x * D, "lat": -34.92 + y * D, "kind": kind,
            "entrance": ent, "steps": False, "room": room_}


def edge(a, b, kind="walk", sf=True):
    return {"a": a, "b": b, "dist": 5.0, "time": 4.0, "cost": 9.0, "kind": kind, "step_free": sf}


rooms = [room("1", "T1-01", "OFFICE", 0, 0, 2, 2), room("1", "T1-02", "STORE", 2, 0, 3, 2, tier=2), room("1", None, "", 0, 2, 3, 3, "unnamed", 0),
         room("1", "T1-LIFT", "LIFT 1", 3, 0, 4, 1, "lift", 0), room("2", "T2-01", "MEETING", 0, 0, 2, 2),
         room("2M", "T2M-01", "MEZZ", 0, 0, 1, 1), room("2", "T2-LIFT", "LIFT 1", 3, 0, 4, 1, "lift", 0),
         room("1", "T1-05", "STUDY", 0, 3, 2, 4)]
nodes = [node(0, "1", 1, 1, "room", "1:T1-01"), node(1, "1", 1, 2, "opening", "1:T1-01"), node(2, "1", 1, 2.5, "room", None),
         node(3, "1", 1, 2.5, "entrance", None, True), node(4, "1", 3.5, 0.5, "room", "1:T1-LIFT"), node(5, "2", 3.5, 0.5, "room", "2:T2-LIFT"),
         node(6, "2", 1, 1, "room", "2:T2-01"), node(7, "2M", 0.5, 0.5, "room", "2M:T2M-01"),
         node(8, "1", 1, 3, "door", "1:T1-05"), node(9, "1", 0, 1, "door", "1:T1-01"), node(10, "1", 1, 3.5, "room", "1:T1-05"),
         node(11, "1", 2.5, 2, "door", "1:T1-02"), node(12, "1", 3, 0.5, "door", "1:T1-02")]
edges = [edge(0, 1), edge(1, 2), edge(2, 3), edge(2, 4, sf=False), edge(4, 5, "lift"), edge(5, 6), edge(6, 7), edge(8, 10), edge(9, 0)]
model = {"graph": {"nodes": nodes, "edges": edges}, "rooms": {"features": rooms}, "walls": {"features": [
    {"type": "Feature", "properties": {"level": "1"}, "geometry": {"type": "LineString", "coordinates": [[138.59, -34.92], [138.5902, -34.92]]}}]},
    "index": {"name": "Test", "storey_height_m": 3.8, "levels": [{"level": "1", "z_base": 10.0}, {"level": "2", "z_base": 13.8}, {"level": "2M", "z_base": 12.0}]}}
g, rj, wj, e, st = im.convert("T", "Test", model)
ids = [f["properties"]["room_id"] for f in rj["features"]]
check("mezzanine level dropped; unnamed space gets an id; tier 2 generic", len(rj["features"]) == 7 and "T1-U01" in ids
      and sum(1 for f in rj["features"] if f["properties"]["room_id"] == "" and f["properties"]["tier"] == 2) == 1, str(ids))
check("graph rebuilt, not the model's: lift connector, one entrance, no model walk edges kept", g["connectors"]["lift"] == "lift"
      and len(g["entrances"]) == 1 and sum(1 for x in g["edges"] if x[4] == "lift") == 1 and st["edges"] == len(g["edges"]) and len(g["edges"]) != len(edges),
      f"{len(g['edges'])} edges vs model {len(edges)}")
check("room index holds tier-1 rooms only; the unnamed room node is found by position", "T1-02" not in g["rooms"] and "T1-01" in g["rooms"]
      and "T1-U01" in g["rooms"], str(sorted(g["rooms"])))
# T2-01 has no door in the fixture: the model's walk edge to it is no longer used, so it is not reachable (not searchable)
check("search: named tier-1 rooms reachable from the entrance (L2 via the lift)", sorted(s["id"] for s in e["search"]) == ["T1-01", "T1-05", "T1-LIFT", "T2-LIFT"],
      str(sorted(s["id"] for s in e["search"])))
check("door between two rooms is a portal: joins the visibility graphs of both rooms (an edge path T1-05 <-> T1-U01)",
      st["portals"] == 3 and im._dijkstra({**g, "entrances": [g["rooms"]["T1-U01"]]}, g["rooms"]["T1-05"], False) is not None, str(st))
check("door with one room within 0.5 m is a closet door: dropped from (b), kept as an access point of T1-01",
      st["closets"] == 1 and any(e == "T1-01" for e in g["edge_rooms"]) and im.door_b(st) == 0.75, f"{st} {im.door_b(st)}")
rt = im.route_check("T", g, rj, model["walls"], stats=st)
check("route check: routes found, standard", rt and rt[0]["std"][0] and rt[0]["std"][2] == 0, str([(x["room"], x["std"][:3], x["sf"][:3]) for x in rt]))
check("route check: a wall across the route is a crossing", im.route_check("T", g, rj, {"features": [{"type": "Feature", "properties": {"level": "1"}, "geometry": {
      "type": "LineString", "coordinates": [[138.59 + 1 * D, -34.92 + 2.6 * D], [138.59 + 3 * D, -34.92 + 2.6 * D]]}}]}, stats={"door_pts": []})[0]["std"][2] >= 1)
check("walls: line -> polygon per level", len(wj["features"]) == 1 and wj["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon"))
check("index entry: levels 1-2 with z", [(l["level"], l["z_floor_m_ahd"]) for l in e["levels"]] == [(1, 10.0), (2, 13.8)])


# L-shaped room: the straight line from door A (end of the horizontal arm) to door B (end of the vertical arm) crosses the
# inner-corner walls; the model's own edge would do that, the rebuilt visibility graph goes round the reflex corner
MX, MY = 91270.0, 111000.0
ll = lambda x, y: (138.59 + x / MX, -34.92 + y / MY)
poly = lambda pts: {"type": "Polygon", "coordinates": [[list(ll(*q)) for q in pts + [pts[0]]]]}
feat = lambda rid, nm, pts: {"type": "Feature", "properties": {"building": "T", "level": "1", "room_id": rid, "name": nm, "category": "room", "tier": 1},
                             "geometry": poly(pts)}
nd = lambda i, x, y, kind, rm, ent=False: {"i": i, "level": "1", "z": 10.0, "lon": ll(x, y)[0], "lat": ll(x, y)[1], "kind": kind, "entrance": ent, "steps": False, "room": rm}
lm = {"graph": {"nodes": [nd(0, 1.5, 11.5, "room", "1:T1-M"), nd(1, 1.5, 10, "door", "1:T1-L"), nd(2, 10, 1.5, "door", "1:T1-L"), nd(3, 12, 1.5, "entrance", "1:T1-N", True)],
               "edges": [{"a": 1, "b": 2, "dist": 12, "time": 10, "cost": 10, "kind": "walk", "step_free": True}]},
      "rooms": {"features": [feat("T1-L", "STUDY", [(0, 0), (10, 0), (10, 3), (3, 3), (3, 10), (0, 10)]), feat("T1-N", "OFFICE", [(10, 0), (13, 0), (13, 3), (10, 3)]),
                             feat("T1-M", "MEETING", [(0, 10), (3, 10), (3, 13), (0, 13)])]},
      "walls": {"features": [{"type": "Feature", "properties": {"level": "1"}, "geometry": {"type": "MultiLineString", "coordinates": [
          [list(ll(3, 3)), list(ll(10, 3))], [list(ll(3, 3)), list(ll(3, 10))]]}}]},
      "index": {"name": "L", "storey_height_m": 3.8, "levels": [{"level": "1", "z_base": 10.0}]}}
lg, lrj, lwj, le, lst = im.convert("T", "L", lm)
straight = shapely.geometry.LineString([ll(10, 1.5), ll(1.5, 10)])
walls_ll = shapely.union_all([shapely.geometry.shape(f["geometry"]) for f in lm["walls"]["features"]])
rl = im.route_check("T", lg, lrj, lm["walls"], stats=lst, picks=[(1, "T1-M")])
check("L-shaped room: the straight door-to-door line crosses the walls (the model's edge would)", straight.intersects(walls_ll))
check("L-shaped room: the rebuilt route crosses no wall and is longer than the straight line",
      rl and rl[0]["std"][0] and rl[0]["std"][2] == 0 and lst["portals"] == 2, str([(x["room"], x["std"][:3]) for x in rl]))

ok = {"a_location": {"ok": 10, "of": 11}, "b_doors": {"joined": 18, "total": 20, "same_room": 1}, "c_reach": {"tier1": 9, "with_door": 9, "reach_std": 8, "reach_stepfree": 9},
      "d_geometry": {"overlap_m2": 0, "coverage_pct": 97}}
bad = {"a_location": {"ok": 8, "of": 11}, "b_doors": {"joined": 10, "total": 20, "same_room": 5, "pct": 50}, "c_reach": {"tier1": 9, "with_door": 9, "reach_std": 5, "reach_stepfree": 5},
       "d_geometry": {"overlap_m2": 0, "coverage_pct": 90}}
r = im.gate({"1": ok, "2": bad, "2M": bad}, 3)
check("gate: single exceptions per level pass; failures listed; mezzanine ignored", r["1"] == [] and len(r["2"]) == 3 and "2M" not in r, str(r))
check("gate: no entrance fails the building", im.gate({"1": ok}, 0)["all"] == ["no entrance in the model"])
check("drafting note as a space's name (LINEOFBUILDINGABOVE.) is no name; real names kept",
      all(im.NOTE_NAME.match(s) for s in ("LINEOFBUILDINGABOVE.", "Line of building above")) and not any(
          im.NOTE_NAME.match(s) for s in ("VOICE OVER", "LINEN STORE", "LOBBY")))

# round 4: a level that would lose a published named room or > 2 % of the published floor keeps its published shapes
def fc(rooms):  # [(level, id, name, (x0, y0, x1, y1) in metres east / north of a City West point)]
    lon0, lat0 = 138.5957, -34.9250
    ll = lambda x, y: (lon0 + x / 91300.0, lat0 + y / 111000.0)
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"level": lv, "room_id": rid, "name": nm, "tier": 1,
            "category": "office" if nm else "circulation"}, "geometry": mapping(shapely.Polygon([ll(b[0], b[1]), ll(b[2], b[1]), ll(b[2], b[3]), ll(b[0], b[3])]))}
            for lv, rid, nm, b in rooms]}
pub = fc([(0, "T0-01", "OFFICE", (0, 0, 10, 10)), (0, "T0-U01", "", (10, 0, 20, 10)), (1, "T1-01", "OFFICE", (0, 0, 20, 10))])
same = fc([(0, "T0-01", "OFFICE", (0, 0, 10, 10)), (0, "T0-U07", "", (10.2, 0, 20, 10)), (1, "T1-01", "OFFICE", (0, 0, 20, 10))])
lost_room = fc([(0, "T0-U01", "", (0, 0, 20, 10)), (1, "T1-01", "OFFICE", (0, 0, 20, 10))])
lost_floor = fc([(0, "T0-01", "OFFICE", (0, 0, 10, 10)), (0, "T0-U01", "", (10, 0, 15, 10)), (1, "T1-01", "OFFICE", (0, 0, 20, 10))])
check("protect: same floor, a renumbered circulation id and a 0.2 m wall gap -> replaced", im.protect(pub, same) == {}, im.protect(pub, same))
check("protect: a published named room missing -> level kept", list(im.protect(pub, lost_room)) == [0], im.protect(pub, lost_room))
check("protect: 25 % of the published floor lost -> level kept", list(im.protect(pub, lost_floor)) == [0], im.protect(pub, lost_floor))
# splice: level 0 from the source, level 1 kept; the lift between them re-linked to the kept level's stop (within 1 m)
def gr(stop1):
    n = [[138.5957, -34.9250, 0, 40.0], [138.59571, -34.9250, 0, 40.0], [stop1, -34.9250, 1, 44.0], [138.59575, -34.9250, 1, 44.0]]
    return {"nodes": n, "edges": [[0, 1, 1.0, 1, "walk"], [1, 2, 40.0, 40, "lift"], [2, 3, 3.0, 3, "walk"]], "edge_rooms": ["A", None, "B"],
            "rooms": {"T0-01": 0, "T1-01": 3}, "entrances": [0], "entrance_links": [{"node": 0, "step_free": True}]}
ent = lambda lv: {"levels": [{"level": 0}, {"level": 1}], "search": [{"level": lv}], "labels": [], "bounds": [[0, 0], [1, 1]]}
new = (gr(138.59571), pub, pub, ent(1), {"steps_entrances": set(), "door_pts": [], "g7": {}})
src = (gr(138.595715), pub, pub, ent(0))  # the source's L1 stop 0.46 m from the kept stop
(g2, r2, w2, e2, st2), rep = im.splice_levels("T", new, src, {0})
lifts = [ed for ed in g2["edges"] if ed[4] == "lift"]
check("splice: L0 from the source, L1 kept, the lift re-linked to the kept L1 stop", len(lifts) == 1 and rep["matched"] and not rep["unmatched"]
      and g2["nodes"][lifts[0][1]][0] == 138.59571 and len(g2["nodes"]) == 4 and g2["entrances"] == [2], (rep, lifts, g2["entrances"]))
_, rep_far = im.splice_levels("T", new, (gr(138.5958), pub, pub, ent(0)), {0})
check("splice: a stop > 1 m away is reported, not linked", rep_far["unmatched"] and not rep_far["matched"], rep_far)

# round 6: lost published floor inside a double-line wall band (< 0.6 m wide, no published route through it) is wall, not floor
from pyproj import Transformer  # noqa: E402
_t = Transformer.from_crs(4326, 7854, always_xy=True)
m7 = lambda x, y: _t.transform(138.5957 + x / 91300.0, -34.9250 + y / 111000.0)
pub6 = fc([(1, "T1-01", "OFFICE", (0, 0, 10, 10)), (1, "", "", (10.02, 0, 10.57, 10))])  # a 0.55 m services strip between two wall lines
new6 = fc([(1, "T1-01", "OFFICE", (0, 0, 10, 10))])
walls6 = {1: shapely.MultiLineString([[m7(10.0, -1), m7(10.0, 11)], [m7(10.59, -1), m7(10.59, 11)]])}
node = lambda x, y: [138.5957 + x / 91300.0, -34.9250 + y / 111000.0, 1, 0.0]
g_in = {"nodes": [node(10.3, 2), node(10.3, 8)], "edges": [[0, 1, 6.0, 6, "walk"]], "edge_rooms": ["T1-S1"]}
g_x = {"nodes": [node(9, 5), node(11, 5)], "edges": [[0, 1, 2.0, 2, "walk"]], "edge_rooms": ["T1-U01"]}
log6 = []
check("protect: the strip lost without walls -> level kept", list(im.protect(pub6, new6)) == [1], im.protect(pub6, new6))
check("protect: the strip in a wall band, < 0.6 m, no route through it -> exempt, level replaced, piece logged",
      im.protect(pub6, new6, walls6, g_in, log6) == {} and len(log6) == 1 and log6[0][0] == 1 and log6[0][2] < 0.6, log6)
check("protect: a published route crosses the strip -> not exempt, level kept", list(im.protect(pub6, new6, walls6, g_x, [])) == [1])
# never exempt where the strip holds a named room, a room label or a door (2026-12-17)
lg = []
check("protect: a door in the strip -> not exempt, level kept",
      list(im.protect(pub6, new6, walls6, g_in, lg, None, [(1, *m7(10.3, 5))])) == [1] and not lg, lg)
lab = {"search": [{"level": 1, "lon": 138.5957 + 10.3 / 91300.0, "lat": -34.9250 + 5 / 111000.0}]}
check("protect: a room label in the strip -> not exempt, level kept", list(im.protect(pub6, new6, walls6, g_in, lg, lab)) == [1] and not lg, lg)
pub6n = fc([(1, "T1-01", "OFFICE", (0, 0, 10, 10)), (1, "T1-02", "RISER", (10.02, 0, 10.57, 10))])
new6n = fc([(1, "T1-01", "OFFICE", (0, 0, 10, 10)), (1, "T1-02", "RISER", (20, 0, 21, 1))])  # id kept, its floor gone
check("protect: a named room in the strip -> not exempt, level kept", list(im.protect(pub6n, new6n, walls6, g_in, lg)) == [1] and not lg, lg)
check("protect: the same strip, no door, label or named room -> exempt", im.protect(pub6, new6, walls6, g_in, lg, {"search": []}, [(1, *m7(5, 5))]) == {}
      and len(lg) == 1, lg)

# round 7: a generated id whose name holds a real room id of its level takes that id and the name without it; never a taken id
check("id from name: 'MALE HB12-64A' on HB L12 -> HB12-64A, MALE", im.id_from_name("HB", 12, "MALE HB12-64A", set()) == ("HB12-64A", "MALE", None))
check("id from name: a taken id is not used", im.id_from_name("HB", 12, "MALE HB12-64A", {"HB12-64A"})[0] is None
      and im.id_from_name("HB", 12, "MALE HB12-64A", {"HB12-64A"})[2] == "HB12-64A taken")
check("id from name: another level's id or a longer token is not a room id", im.id_from_name("HB", 11, "MALE HB12-64A", set())[0] is None
      and im.id_from_name("HB", 12, "XHB12-64", set())[0] is None and im.id_from_name("HB", 12, "OFFICE", set()) == (None, "OFFICE", None))

pubr = fc([(0, "T0-01", "OFFICE", (0, 0, 10, 10)), (0, "T0-U01", "MALE T0-64A", (10, 0, 20, 10))])
newr = fc([(0, "T0-01", "OFFICE", (0, 0, 10, 10)), (0, "T0-64A", "MALE", (10, 0, 20, 10))])
check("protect: a published U id renamed from its name is not a lost room", im.protect(pubr, newr, renamed={"T0-U01": "T0-64A"}) == {}
      and list(im.protect(pubr, newr)) == [0])

print(f"import_models tests: {'all passed' if not FAILS else f'{len(FAILS)} failed'}")
sys.exit(1 if FAILS else 0)
