"""Phase 3a slice 3 - import a preprocessed City West building model (data/building_models_json/CW/<code>/) into
the app's indoor files (data/campus/CITY_WEST/indoor/<code>_graph.json, _rooms.geojson, _walls.geojson and an index.json
entry, as scripts/plans/indoor_web.py writes them).

A model holds <code>_graph.json (nodes / edges as dicts), <code>_rooms.geojson (EPSG:4326, level as text, tier 0-2),
<code>_rooms_public.geojson, <code>_walls.geojson (lines), <code>_index.json (levels, z_base, entrances),
<code>_qa_report.json (per-level target counts) and <code>_summary.json. Only the JSON / GeoJSON files are read;
the model's labels/ and qa/ folders (plan-derived CSVs and renders) are never copied or published.

Doors: each door node is linked by position: the room polygons within DOOR_TOL_M (0.5 m, the wall thickness) of
the door point are its sides. Two (or more: the two nearest) sides: a portal, linked to both room nodes. One side: a
closet / cupboard door, left out of (b) and kept as an access point of that room. None: external, left out of (b).

Gate for imported models (per level; one listed exception per level and target): (a) <= 1 label outside its polygon;
(c) <= 1 tier-1 room without a door or not reachable (standard / step-free); (d) overlaps 0 and >= 95 % covered;
(b) is reported (model value and after door linking) but does not block. A building also needs >= 1 entrance, and a
route check: 3 tier-1 rooms per building (lowest, middle and highest level), standard and step-free from the entrances;
a route that crosses a wall line fails the gate. The route PNG is local (gis/plans/<code>_route_check.png, gitignored). Mezzanine levels (level names that are not whole numbers) are
not imported. Tier-2 rooms are written as generic blocks (no id / name, category only, not searchable).

    python -I scripts/plans/import_models.py <code> [--out DIR]    gate + report (gis/plans/<code>_model_report.md);
                                                                   writes the web files to DIR only when the gate passes
"""
import argparse
import heapq
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import nearest_points, substring
from shapely.strtree import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_data import LIFT_FLOOR_S, LIFT_S, SHRINK, STAIR_S, Graph, room_graph, through_factor  # noqa: E402
from room_partition import room_class  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "data" / "building_models_json" / "CW"
PUB = ROOT / "data" / "campus" / "CITY_WEST" / "indoor"
OUTDOOR = ROOT / "data" / "campus" / "CITY_WEST" / "outdoor_graph.json"
EXISTING = {"K", "DP", "L", "LB", "JS"}
ROUND = 7
LINK_FLAG_M = 30.0
WALL_W_M = 0.2
DOOR_TOL_M = 0.5
OPENING_TOL_M = 1.0  # an opening is a passage between two spaces (never a closet): thicker walls are bridged
WALL_CROSS_TRIM_M = 0.2  # route segments are trimmed by this at both ends before the wall test (door gaps)
PART_GAP_M = 1.2  # parts of a room closer than this, with no wall line between, are joined (see room_graph_walls)
WALL_OBSTACLE_M = 0.05  # model wall lines (half width) are obstacles inside the room polygons for the visibility graph
SIMPLIFY_M = 0.15  # room polygons are simplified by this for the graph (model outlines are jagged)
DOOR_PASSAGE_M = 0.6  # a wall crossing within this of a door / opening point is the door passage itself
WALK_SPEED = 1.2


def polys_of(g):
    """Polygonal part of a geometry (a difference can leave lines / points in a collection)."""
    ps = [q for q in shapely.get_parts(shapely.get_parts(g)) if q.geom_type == "Polygon" and not q.is_empty]  # nested collections too
    return shapely.union_all(ps) if ps else shapely.Polygon()


def room_graph_walls(g, row, anchors, factor, rid, walls):
    """build_data.room_graph per part when the wall obstacles split the room's walkable area (shrunk by SHRINK) into parts:
    anchors go to the nearest part; two parts within PART_GAP_M of each other are joined by a gap node (an anchor in both)
    when the line between their nearest points crosses no wall line (a passage the shrink closed); a wall between parts is
    never a passage. The room's node is in the part with most anchors (else the largest)."""
    area = row.geometry.simplify(0.05).buffer(-SHRINK, join_style="mitre")
    if area.geom_type != "MultiPolygon":
        return room_graph(g, row, anchors, factor, rid)
    parts = sorted(area.geoms, key=lambda a: -a.area)
    mine = {i: [] for i in range(len(parts))}
    for n, p in anchors:
        mine[min(mine, key=lambda i: parts[i].distance(p))].append((n, p))
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            if parts[i].distance(parts[j]) > PART_GAP_M:
                continue
            pa, pb = nearest_points(parts[i], parts[j])
            seg = shapely.LineString([pa, pb])
            if not seg.intersects(walls):
                mid = seg.interpolate(0.5, normalized=True)
                n = g.node(mid, row["level"])
                mine[i].append((n, mid))
                mine[j].append((n, mid))
    order = sorted((i for i in mine if mine[i]), key=lambda i: (-len([1 for n, p in mine[i] if p in [q for _, q in anchors]]), i))
    if not order:
        order = [0]
    sub = lambda i: pd.Series({"level": row["level"], "geometry": parts[i].buffer(SHRINK, join_style="mitre")})
    main = None
    for i in order:
        c = room_graph(g, sub(i), mine[i], factor, rid)
        main = c if main is None else main
    return main


def whole(level):
    return re.fullmatch(r"\d+", str(level)) is not None


def gate(qa, entrances):
    """{level: [failed targets (a), (c), (d)]} (empty lists pass); level 'all' for a building-wide failure. (b) is reported."""
    out = {}
    for lv, d in qa.items():
        if not whole(lv):
            continue
        a, b, c, g = d["a_location"], d["b_doors"], d["c_reach"], d["d_geometry"]
        f = []
        if a["of"] - a["ok"] > 1:
            f.append(f"(a) {a['of'] - a['ok']} labels outside their polygon")
        miss = c["tier1"] - min(c["with_door"], c["reach_std"], c["reach_stepfree"]) if c["tier1"] else 0
        if miss > 1:
            f.append(f"(c) {miss} of {c['tier1']} tier-1 rooms without a door or not reachable")
        if g["overlap_m2"] > 0 or g["coverage_pct"] < 95:
            f.append(f"(d) overlap {g['overlap_m2']} m2, coverage {g['coverage_pct']} %")
        out[lv] = f
    if not entrances:
        out["all"] = ["no entrance in the model"]
    return out


# drafting notes the models carry as a space's name (2026-12-15: Y0 / EH0 / EM1 "LINEOFBUILDINGABOVE.", an overhang line): no name,
# so the space stays circulation as before 54169c8 classified unnumbered spaces by their name
NOTE_NAME = re.compile(r"^\s*LINE\s*OF\s*(BUILDING|ROOF|SLAB|CANOPY|BALCONY)\s*(ABOVE|OVER)\W*$", re.I)
# the app's display name and search aliases where the model's name is not the one people use (2026-12-15); the code stays
NAMES = {"AU": {"name": "101 Currie", "alias": ["101 Currie Street", "AU"]}}
# levels pinned to a published commit (2026-12-17): AU L0 from fec6baf, the pre-round-2 build with the open hall north of AU0-01,
# which the current model has no rooms for; every re-export takes these levels from that commit's published files
# 7B (2026-12-17): every level pinned to the live files (4bb6a54, batch 1) until the question why today's build differs is resolved
# ER (2026-12-17): every level pinned to the live files (8bae9c8); the v2 work on ER is closed (round 6: L1 loses 7.3 % with the
# exemption, the mixed build fails the route check)
# DB (2026-12-18): keeps its published files (735711f). Freeze (round 9, 2026-12-18): every published level of every building is
# pinned to the last commit that changed its files (AU L0 = the fec6baf hall, carried by 4727cd3); later code changes cannot alter
# them. To rebuild a building, remove it here (unpin) explicitly.
PINNED_LEVELS = {
    "CC": {lv: "27f5700" for lv in (1,)},  # plan build (indoor_web.py EXTRA, round 10)
    "GK": {lv: "393b8b1" for lv in (2, 3, 4, 5)},  # plan build (indoor_web.py EXTRA, round 10, 12 and 13)
    "H": {lv: "393b8b1" for lv in (2, 3, 4, 5, 6)},  # plan build (indoor_web.py EXTRA, round 10; round 13 floors +1.76 m, links)
    "RR": {lv: "393b8b1" for lv in (2, 3, 4, 5)},  # plan build (indoor_web.py EXTRA, round 13)
    "HC": {lv: "27f5700" for lv in (1,)},  # plan build (indoor_web.py EXTRA, round 10)
    "HH": {lv: "95a01ca" for lv in (2, 3, 4, 5)},  # plan build (indoor_web.py EXTRA, rounds 10 and 11)
    "LS": {lv: "95a01ca" for lv in (2,)},  # plan build (indoor_web.py EXTRA, round 11)
    "N": {lv: "27f5700" for lv in (1, 2)},  # plan build (indoor_web.py EXTRA, round 10)
    "7B": {lv: "95a01ca" for lv in (1,)},
    "AU": {lv: "95a01ca" for lv in (0, 1, 2, 3)},
    "BE": {lv: "95a01ca" for lv in (1,)},
    "BH": {lv: "393b8b1" for lv in (1, 2, 3, 4, 5, 6)},
    "CS": {lv: "95a01ca" for lv in (2, 3, 4, 5, 6)},
    "DB": {lv: "735711f" for lv in (3, 4, 5, 6, 7, 8)},
    "DP": {lv: "602344e" for lv in (1, 2)},  # plan build (indoor_web.py)
    "EH": {lv: "a586883" for lv in (0, 1, 2)},
    "EM": {lv: "393b8b1" for lv in (1, 2, 3, 4, 5, 6)},
    "ER": {lv: "8bae9c8" for lv in (0, 1, 2)},
    "HB": {lv: "95a01ca" for lv in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)},
    "JS": {lv: "602344e" for lv in (1, 2, 4, 5, 6, 7)},  # plan build (indoor_web.py)
    "K": {**{lv: "7d7c4f4" for lv in (2, 3, 4)}, 5: "393b8b1"},  # plan build (indoor_web.py; L5 added in round 13)
    "L": {lv: "7d7c4f4" for lv in (1,)},  # plan build (indoor_web.py)
    "LB": {lv: "602344e" for lv in (1, 2)},  # plan build (indoor_web.py)
    "PH": {lv: "95a01ca" for lv in (0, 1, 2)},
    "S": {lv: "a34a5c7" for lv in (2,)},  # plan build (indoor_web.py)
    "SA": {lv: "3b5c414" for lv in (8,)},
    "WL": {lv: "ffaf02b" for lv in (1, 2, 3, 4, 5)},
    "Y": {lv: "ffaf02b" for lv in (0, 1, 2, 3, 4, 5)},
}
# round 7 (2026-12-18): the published state before each building's first v2 commit: the size correction's pre-v2 areas / shapes
PRE_V2 = {**{c: "4bb6a54^" for c in ("EH", "RR", "LS", "EM")}, **{c: "fec6baf^" for c in ("BE", "Y")},
          **{c: "930deb9^" for c in ("PH", "AU", "CS", "WL")}, **{c: "735711f^" for c in ("BH", "DB", "HB")}}
PROTECT_AREA = 0.02
# a level that would lose a published named room or > 2 % of the published floor keeps its published shapes (round 4); lost
# published floor inside a wall band, narrower than EXEMPT_W_M, crossed by no published route and holding no named room (share of
# its area), room label or door is wall, not lost (round 6, 2026-12-17)
EXEMPT_W_M = 0.6
EXEMPT_ROOM_SHARE = 0.1
REGULARISE = True  # regularise.py in the web export: rooms -> wall-bounded faces (batch 2, 2026-12-14)


def convert(code, name, model, outdoor=None):
    """(graph, rooms geojson, walls geojson, index entry, stats) in the app's shape from the model's parsed JSON; rooms regularised
    (regularise.py v2, 2026-12-17: walls authoritative, every level, plan builds too) unless REGULARISE is off. No level is
    reverted: unreachable rooms get inferred doors (autofix rule 8 / --infer) on the regularised shapes; stats["regularise"]
    holds the per-level QA."""
    if not REGULARISE:
        return _convert(code, name, model, outdoor)
    # per-level acceptance (round 2, 2026-12-17): a level keeps its old (model) shapes when v2 fails its QA (boundary on walls
    # < 70 % and improved < 5 points, or worse than the old shapes) or when it is listed in OLD_LEVELS (gate failures)
    reg = {"skip": set()}  # first pass: v2 on every level, so the report has every level's QA
    out = _convert(code, name, model, outdoor, reg)
    summ = reg["summary"]
    bad = {lv for lv, q in summ["levels"].items() if q.get("fail")}
    if bad or OLD_LEVELS:
        reg = {"skip": bad | {int(l) for l in OLD_LEVELS}}
        out = _convert(code, name, model, outdoor, reg)
        for lv in bad:
            reg["summary"]["levels"][lv] = {**summ["levels"][lv], "old": "v2 QA failed: old shapes"}
    for lv in OLD_LEVELS:
        if int(lv) in summ["levels"] and int(lv) not in bad:
            reg["summary"]["levels"][int(lv)] = {**summ["levels"][int(lv)], "old": "gate failed with v2 (--old-levels): old shapes"}
    out[4]["regularise"] = reg["summary"]
    out[4]["ids_fixed"] = reg.get("ids_fixed", [])
    for lv, u, new_id, nm in out[4]["ids_fixed"]:
        print(f"id from name: L{lv} {u} -> {new_id} ({nm})" if new_id else f"id from name: L{lv} {u} not renamed ({nm})")
    for lv, q in sorted(reg["summary"]["levels"].items()):
        for rid, k, a0, a1, t in q.get("size", []):
            print(f"size: L{lv} {rid} {k}: {a0} -> {a1} m2 (target {t})")
    # protection (round 4): compared with the currently published shapes, a level that loses a published named room or > 2 % of the
    # published floor is not replaced (published level spliced in); pinned levels come from their commit
    src = {}
    pub = published(code)
    if pub is not None:
        wl = {}
        for f in model["walls"]["features"]:
            if whole(f["properties"]["level"]):
                wl.setdefault(int(f["properties"]["level"]), []).append(shapely.transform(shape(f["geometry"]), lambda c: np.c_[Transformer.from_crs(4326, 7854, always_xy=True).transform(c[:, 0], c[:, 1])]))
        wl = {lv: shapely.union_all(v) for lv, v in wl.items()}
        ex = []
        prot = protect(pub[1], out[1], wl, pub[0], ex, pub[3], out[4].get("door_pts", []),
                       {u: nid for _, u, nid, _ in out[4].get("ids_fixed", []) if nid})
        out[4]["protect_exempt"] = ex
        for lv, a_, w_ in ex:
            print(f"protect: exempt L{lv} piece {a_} m2, width {w_} m (wall band, < {EXEMPT_W_M} m, no published route)")
        for lv, why in prot.items():
            src[lv] = ("published", why)
    for lv, commit in PINNED_LEVELS.get(code, {}).items():
        src[lv] = (commit, f"pinned to {commit}")
    for c in sorted({v[0] for v in src.values()}):
        files = pub if c == "published" else published(code, c)
        if files is None:
            print(f"keep levels: no {c} files for {code}: levels {sorted(src)} not spliced")
            continue
        lvs = {lv for lv, v in src.items() if v[0] == c}
        out, rep_ = splice_levels(code, out, files, lvs)
        for lv in lvs:
            q = out[4]["regularise"]["levels"].setdefault(lv, {})
            q["old"] = f"kept the {'published' if c == 'published' else c} shapes: {src[lv][1]}"
        out[4]["splice"] = {**out[4].get("splice", {}), c: rep_}
        print(f"keep levels {sorted(lvs)} from {c}: {rep_}")
    return out


def published(code, commit=None):
    """(graph, rooms, walls, index entry) as published in data/campus/CITY_WEST/indoor (commit: as published in that commit), or None."""
    names = (f"{code}_graph.json", f"{code}_rooms.geojson", f"{code}_walls.geojson", "index.json")
    try:
        if commit is None:
            raw = [(PUB / n).read_text(encoding="utf-8") for n in names]
        else:
            import subprocess
            rel = PUB.relative_to(ROOT).as_posix()
            raw = [subprocess.run(["git", "show", f"{commit}:{rel}/{n}"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
                   for n in names]
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    g, r, w, ix = (json.loads(x) for x in raw)
    e = next((b for b in ix["buildings"] if b.get("code") == code), None)
    return (g, r, w, e) if e else None


def protect(pub_rooms, new_rooms, walls=None, pub_graph=None, exempt_log=None, pub_entry=None, doors=(), renamed=None):
    """{level: reason} for levels whose new rooms lose a published named room or > PROTECT_AREA of the published floor (published
    union minus the new union grown by 0.3 m: wall thickness is not floor lost). Exempt (round 6, approved 2026-12-17): lost floor
    the band rule treats as wall (inside a double-line wall band of walls {level: lines, EPSG:7854}) that is narrower than
    EXEMPT_W_M and that no published route crosses (no published edge passes through it, and its own graph does not join two
    different rooms on its outside); each exempted piece is appended to exempt_log as (level, area m2, width m). Never exempt
    (2026-12-17) a piece that holds a named room (>= EXEMPT_ROOM_SHARE of a published named room's area), a room label (a published
    search point or room node of pub_entry / pub_graph) or a door (doors: (level, x, y) EPSG:7854, the model's doors, openings,
    entrances and connector stops) within 0.1 m. renamed {published U id: id taken from its name} (round 7): not a lost room."""
    import regularise
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    xy = lambda f: shapely.transform(shape(f["geometry"]), lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])])
    by = lambda fc: {lv: [f for f in fc["features"] if int(f["properties"]["level"]) == lv] for lv in {int(f["properties"]["level"]) for f in fc["features"]}}
    P, N = by(pub_rooms), by(new_rooms)
    pts = [shapely.Point(*to7854.transform(n[0], n[1])) for n in pub_graph["nodes"]] if pub_graph else []

    labels = [(int(s["level"]), shapely.Point(*to7854.transform(s["lon"], s["lat"]))) for s in (pub_entry or {}).get("search", [])
              if "lon" in s and "lat" in s]
    labels += [(int(pub_graph["nodes"][i][2]), pts[i]) for i in (pub_graph or {}).get("rooms", {}).values()]
    dpts = [(int(lv), shapely.Point(x, y)) for lv, x, y in doors]

    def holds(lv, q, fs):
        near = q.buffer(0.1)
        if any(l == lv and near.contains(p) for l, p in dpts):
            return "door"
        if any(l == lv and q.buffer(0.05).contains(p) for l, p in labels):
            return "room label"
        for f in fs:
            if f["properties"].get("name") and f["properties"].get("room_id"):
                g = xy(f)
                if g.area and g.intersection(q).area >= EXEMPT_ROOM_SHARE * g.area:
                    return "named room"
        return None

    def crossed(lv, q):
        if not pub_graph:
            return True  # no published graph to prove it: not exempt
        qi, qb = q.buffer(-0.01), q.buffer(0.02)
        outside_rooms = set()
        for ed, rm in zip(pub_graph["edges"], pub_graph["edge_rooms"]):
            a, b = ed[0], ed[1]
            if int(pub_graph["nodes"][a][2]) != lv or int(pub_graph["nodes"][b][2]) != lv:
                continue
            ain, bin_ = qb.contains(pts[a]), qb.contains(pts[b])
            if not ain and not bin_:
                if not qi.is_empty and shapely.LineString([pts[a], pts[b]]).intersects(qi):
                    return True  # a published edge passes through the piece
            elif ain != bin_:
                outside_rooms.add(rm)
        return len(outside_rooms - {None}) >= 2  # its graph joins two rooms outside it: a route can pass through

    out = {}
    for lv, fs in P.items():
        named = {f["properties"]["room_id"] for f in fs if f["properties"].get("room_id") and f["properties"].get("name")}
        have = {f["properties"]["room_id"] for f in N.get(lv, []) if f["properties"].get("room_id")}
        have |= {u for u, nid in (renamed or {}).items() if nid in have}  # round 7: a U id renamed from its name is not lost
        gone = sorted(named - have)
        pu = shapely.union_all([xy(f) for f in fs])
        nu = shapely.union_all([xy(f) for f in N.get(lv, [])]) if N.get(lv) else shapely.Polygon()
        lostg = pu.difference(nu.buffer(0.3))
        if walls and lv in walls and not lostg.is_empty:
            B = regularise.bands(regularise.segments(walls[lv]))
            for q in (shapely.get_parts(polys_of(lostg.intersection(B))) if not B.is_empty and lostg.intersects(B) else []):
                w_ = 2 * q.area / q.length if q.length else 0.0
                if q.area >= 0.05 and w_ < EXEMPT_W_M and not holds(lv, q, fs) and not crossed(lv, q):
                    lostg = lostg.difference(q.buffer(0.01))
                    if exempt_log is not None:
                        exempt_log.append((lv, round(q.area, 2), round(w_, 2)))
        lost = lostg.area / pu.area if pu.area else 0.0
        why = ([f"loses published room(s) {', '.join(gone[:5])}"] if gone else []) + ([f"loses {lost:.1%} of the published floor"] if lost > PROTECT_AREA else [])
        if why:
            out[lv] = "; ".join(why)
    return out


def splice_levels(code, out, src, levels):
    """out (graph, rooms, walls, entry, stats) with the given levels replaced by those of src (graph, rooms, walls, entry): their
    rooms, walls, nodes and edges; connectors between a spliced and a kept level re-linked to the kept level's connector stop within
    1 m (reported when none); entrances / links, search, labels and level outlines likewise. Returns (out, report)."""
    g, r, w, e, st = out
    sg, sr, sw, se = src
    lvl = lambda n: int(n[2])
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    CONN = ("stair", "lift", "stair_approx", "lift_approx")
    nodes, mn, ms = [], {}, {}
    for i, n in enumerate(g["nodes"]):
        if lvl(n) not in levels:
            mn[i] = len(nodes)
            nodes.append(n)
    for i, n in enumerate(sg["nodes"]):
        if lvl(n) in levels:
            ms[i] = len(nodes)
            nodes.append(n)
    stops = {}
    for a, b, *_rest in g["edges"]:
        if _rest[2] in CONN:
            for x in (a, b):
                if x in mn:
                    stops.setdefault(lvl(g["nodes"][x]), set()).add(mn[x])
    rep_ = {"matched": [], "unmatched": []}
    edges, erooms = [], []
    for ed, rm in zip(g["edges"], g["edge_rooms"]):
        if ed[0] in mn and ed[1] in mn:
            edges.append([mn[ed[0]], mn[ed[1]], *ed[2:]])
            erooms.append(rm)
    for ed, rm in zip(sg["edges"], sg["edge_rooms"]):
        a, b = ed[0], ed[1]
        if a in ms and b in ms:
            edges.append([ms[a], ms[b], *ed[2:]])
            erooms.append(rm)
        elif (a in ms) != (b in ms):
            other = b if a in ms else a
            olv = lvl(sg["nodes"][other])
            if olv in levels or ed[4] not in CONN:
                continue
            p = to7854.transform(*sg["nodes"][other][:2])
            best = min(((math.dist(p, to7854.transform(*nodes[j][:2])), j) for j in stops.get(olv, ())), default=None)
            if best is not None and best[0] <= 1.0:
                edges.append([ms[a], best[1], *ed[2:]] if a in ms else [best[1], ms[b], *ed[2:]])
                erooms.append(rm)
                rep_["matched"].append(f"{ed[4]} L{lvl(sg['nodes'][a])}-L{lvl(sg['nodes'][b])} {best[0]:.2f} m")
            else:
                rep_["unmatched"].append(f"{ed[4]} L{lvl(sg['nodes'][a])}-L{lvl(sg['nodes'][b])}" + (f" nearest {best[0]:.1f} m" if best else " no stop"))
    g2 = dict(g)
    g2["nodes"], g2["edges"], g2["edge_rooms"] = nodes, edges, erooms
    g2["rooms"] = {**{k: mn[v] for k, v in g["rooms"].items() if v in mn}, **{k: ms[v] for k, v in sg["rooms"].items() if v in ms}}
    g2["entrances"] = [mn[x] for x in g["entrances"] if x in mn] + [ms[x] for x in sg["entrances"] if x in ms]
    g2["entrance_links"] = [{**x, "node": mn[x["node"]]} for x in g.get("entrance_links", []) if x["node"] in mn] + \
                           [{**x, "node": ms[x["node"]]} for x in sg.get("entrance_links", []) if x["node"] in ms]
    keep = lambda fc_new, fc_src: {**fc_new, "features": [f for f in fc_src["features"] if int(f["properties"]["level"]) in levels]
                                   + [f for f in fc_new["features"] if int(f["properties"]["level"]) not in levels]}
    r2, w2 = keep(r, sr), keep(w, sw)
    e2 = dict(e)
    e2["levels"] = sorted([x for x in se["levels"] if x["level"] in levels] + [x for x in e["levels"] if x["level"] not in levels], key=lambda x: x["level"])
    for k in ("search", "labels"):
        e2[k] = [x for x in se.get(k, []) if x["level"] in levels] + [x for x in e.get(k, []) if x["level"] not in levels]
    e2["bounds"] = [[min(se["bounds"][0][0], e["bounds"][0][0]), min(se["bounds"][0][1], e["bounds"][0][1])],
                    [max(se["bounds"][1][0], e["bounds"][1][0]), max(se["bounds"][1][1], e["bounds"][1][1])]]
    st2 = dict(st)
    st2["steps_entrances"] = {mn[x] for x in st.get("steps_entrances", ()) if x in mn} | \
                             {ms[x["node"]] for x in sg.get("entrance_links", []) if x["node"] in ms and not x.get("step_free", True)}
    inc = {}  # door passages of the spliced levels for the route check: nodes where two rooms' walk edges meet, entrances, stops
    for ed, rm in zip(sg["edges"], sg["edge_rooms"]):
        for x in (ed[0], ed[1]):
            if x in ms:
                inc.setdefault(x, set()).add(rm if ed[4] == "walk" else "__connector")
    pts = [x for x, v in inc.items() if len({y for y in v if y}) >= 2] + [x for x in sg["entrances"] if x in ms]
    st2["door_pts"] = [d for d in st.get("door_pts", []) if d[0] not in levels] + \
                      [(lvl(sg["nodes"][x]),) + tuple(to7854.transform(*sg["nodes"][x][:2])) for x in pts]
    st2["g7"] = {k: v for k, v in st.get("g7", {}).items() if k[0] not in levels}
    return (g2, r2, w2, e2, st2), rep_


OLD_LEVELS = set()  # levels published with their old shapes (--old-levels)


def reg_failures(st):
    """{level: [failures]} from the regularise QA: boundary on walls < QA_FAIL, (a) > 1 label outside its regularised room,
    (d) overlap > 0.05 m2 or coverage < 95 %."""
    import regularise
    out = {}
    for lv, q in (st.get("regularise") or {}).get("levels", {}).items():
        if "share_after" not in q or q.get("old"):
            continue
        f = []
        if q.get("fail"):
            f.append(f"regularise: room boundary on walls {q['share_after']:.0%} (< {regularise.QA_FAIL:.0%}, +{q['share_after'] - q['share_before']:.0%})")
        if len(q["labels_outside"]) > 1:
            f.append(f"(a) regularised: {len(q['labels_outside'])} labels outside their room ({', '.join(q['labels_outside'][:5])})")
        if q["overlap_m2"] > 0.05 or q["coverage_pct"] < 95:
            f.append(f"(d) regularised: overlap {q['overlap_m2']} m2, coverage {q['coverage_pct']} %")
        out[str(lv)] = f
    return out


def reg_lines(st):
    """Report lines: the regularise QA per level."""
    lv = (st.get("regularise") or {}).get("levels", {})
    return ["Regularisation v2 (walls authoritative; boundary-on-wall share before -> after, target >= 85 %; a level keeps its old "
            "shapes when < 70 % and improved < 5 points, worse, or listed in --old-levels):"] + [
        f"- L{k}: {'OLD (' + q['old'] + ')' if q.get('old') else 'v2'} {q['share_before']:.0%} -> {q['share_after']:.0%}; faces {q['faces']}, split {q['split']}, "
        f"squared {q['squared']}, kept old {q['kept']}, new _(n) rooms {q['new']}; closures {q['closures']}, sills {q['sills']}; "
        f"labels outside {len(q['labels_outside'])}, overlap {q['overlap_m2']} m2, coverage {q['coverage_pct']} %"
        for k, q in sorted(lv.items()) if "share_after" in q]


def id_from_name(code, lv, nm, taken):
    """(room id, name without it, None) when nm holds a room id of this building and level ("MALE HB12-64A" on HB L12) that is
    not in taken; (None, nm, reason) when it is taken; (None, nm, None) when nm holds none (round 7)."""
    m = re.search(rf"(?<![A-Z0-9]){re.escape(code)}{lv}-\d+[A-Z]?(?![A-Z0-9])", nm or "")
    if not m:
        return None, nm, None
    if m.group(0) in taken:
        return None, nm, f"{m.group(0)} taken"
    return m.group(0), re.sub(r"\s{2,}", " ", nm[:m.start()] + nm[m.end():]).strip(" -,/"), None


def _convert(code, name, model, outdoor=None, reg=None):
    mg, mr, mw, mi = model["graph"], model["rooms"], model["walls"], model["index"]
    zs = {int(l["level"]): l["z_base"] for l in mi["levels"] if whole(l["level"])}
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    to4326 = Transformer.from_crs(7854, 4326, always_xy=True)
    rooms, n_u, ids_fixed, old_id = [], {}, [], {}
    taken = {f["properties"].get("room_id") for f in mr["features"]} - {None, ""}  # a new U id never repeats a model id (ER2-U01)
    for f in mr["features"]:
        p = f["properties"]
        if not whole(p["level"]):
            continue
        lv = int(p["level"])
        rid, nm = p.get("room_id"), p.get("name") or ""
        if NOTE_NAME.match(nm):  # a drafting note in the room's label ("LINE OF BUILDING ABOVE"), not its name
            nm = ""
        if rid:
            cat, tier = room_class(nm, rid)
        else:  # unnamed space = circulation (a void is a tier-2 block); a name without an id is classified by the name
            n_u[lv] = n_u.get(lv, 0) + 1
            rid = f"{code}{lv}-U{n_u[lv]:02d}"
            if rid in taken:  # only the colliding id moves (above every U id of the level); the others keep their numbers
                hi = max([int(t.rsplit("-U", 1)[1]) for t in taken if t.startswith(f"{code}{lv}-U") and t.rsplit("-U", 1)[1].isdigit()] + [n_u[lv]])
                rid = f"{code}{lv}-U{hi + 1:02d}"
            taken.add(rid)
            # round 7: a name holding this level's room id ("MALE HB12-64A") gives the room that id and the name without it,
            # unless the id is taken (then logged); the U number is still used, so the other U ids keep theirs
            nid, nnm, why = id_from_name(code, lv, nm, taken)
            if nid:
                ids_fixed.append((lv, rid, nid, nm))
                old_id[nid] = rid
                rid, nm = nid, nnm
                taken.add(rid)
            elif why:
                ids_fixed.append((lv, rid, None, f"{nm}: {why}"))
            cat, tier = ("services", 2) if p["category"] == "void" else room_class(nm, rid) if nm else ("circulation", 1)
        if p["category"] in ("lift", "stair"):
            cat, tier = p["category"], 1
        rooms.append({"room_id": rid, "level": lv, "name": nm, "category": cat, "tier": tier, "geometry": shape(f["geometry"]),
                      "inferred": bool(p.get("inferred")), "printed": p.get("printed_area_m2"), **({"id_from_name": True} if rid in old_id else {})})
    by_lv = {lv: [r for r in rooms if r["level"] == lv] for lv in zs}
    hidden = {r["room_id"] for r in rooms if r["tier"] == 2}
    # The models' edges are not used. Rooms, doors, entrances, connector stops and levels are kept; the edges are built as the
    # plan builds do: build_data room_graph per room polygon (EPSG:7854), anchored on the portals, entrance nodes and
    # connector stops, through_factor costs, connectors between levels.
    for r in rooms:
        r["g7"] = shapely.make_valid(shapely.transform(r["geometry"], lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])]))
        if r["g7"].geom_type != "Polygon":
            r["g7"] = max(shapely.get_parts(polys_of(r["g7"])), key=lambda q: q.area, default=shapely.Polygon())
    wb = {}  # wall lines per level (EPSG:7854), buffered: obstacles in the rooms' walkable area
    for f in mw["features"]:
        if whole(f["properties"]["level"]):
            wb.setdefault(int(f["properties"]["level"]), []).append(shapely.transform(shape(f["geometry"]), lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])]))
    wl = {lv: shapely.union_all(v) for lv, v in wb.items()}
    if reg is not None:  # regularise.py: label / door / opening nodes per level, EPSG:7854
        import regularise
        reg["ids_fixed"] = ids_fixed
        pre = published(code, PRE_V2[code]) if code in PRE_V2 else None
        if pre is not None:  # round 7: pre-v2 area / shape per room (by its pre-v2 id: the U id for a room renamed from its name)
            pg = {}
            for f in pre[1]["features"]:
                q = f["properties"]
                if q.get("room_id"):
                    pg.setdefault((int(q["level"]), q["room_id"]), []).append(
                        shapely.transform(shape(f["geometry"]), lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])]))
            for r in rooms:
                g0 = pg.get((r["level"], old_id.get(r["room_id"], r["room_id"])))
                if g0:
                    r["pre_g7"] = shapely.union_all(g0)
                    r["pre_area"] = r["pre_g7"].area
        rn = {}
        for n in mg["nodes"]:
            if whole(n["level"]) and n["kind"] in ("door", "opening", "room"):
                p = shapely.Point(*to7854.transform(n["lon"], n["lat"]))
                rn.setdefault(int(n["level"]), []).append((n["kind"], p, n.get("link"), (n.get("room") or "").split(":", 1)[-1]))
        reg["summary"] = regularise.apply(code, rooms, wl, rn, lambda g: shapely.transform(g, lambda c: np.c_[to4326.transform(c[:, 0], c[:, 1])]),
                                          {"door": DOOR_TOL_M, "opening": OPENING_TOL_M}, reg["skip"])
        by_lv = {lv: [r for r in rooms if r["level"] == lv] for lv in zs}  # new rooms (_(n), circulation pieces) included
        hidden = {r["room_id"] for r in rooms if r["tier"] == 2}
    wb = {lv: v.buffer(WALL_OBSTACLE_M) for lv, v in wl.items()}
    for r in rooms:
        sg = shapely.make_valid(r["g7"].simplify(SIMPLIFY_M))  # a regularised face can be pinched at a vertex
        r["gw"] = polys_of(sg.difference(wb[r["level"]]) if r["level"] in wb else sg)
        if r["gw"].is_empty:
            r["gw"] = r["g7"]
    G = Graph()
    anchors = {(r["level"], r["room_id"]): [] for r in rooms}
    ids7 = {(r["level"], r["room_id"]): r["g7"] for r in rooms}
    pt7 = lambda n: shapely.Point(*to7854.transform(n["lon"], n["lat"]))

    def sides(lv, p, tol=DOOR_TOL_M):  # room ids whose polygon lies within tol of the point, nearest first
        return [rid for _, rid in sorted((g.distance(p), rid) for (l2, rid), g in ids7.items() if l2 == lv and g.distance(p) <= tol)]

    def in_room(n, lv, p):  # the room a model node belongs to: its own id, else the polygon holding / nearest the point
        rid = (n.get("room") or "").split(":", 1)[-1]
        if (lv, rid) in ids7:
            return rid
        return (sides(lv, p, 2.0) or [None])[0]

    stats = {"doors": 0, "portals": 0, "closets": 0, "external": 0, "openings": 0, "door_pts": [], "steps_entrances": set(), "unanchored": {},
             "g7": {(r["level"], r["room_id"]): r["g7"] for r in rooms}}
    ent, ent_room, stop_node = [], {}, {}
    for n in (x for x in mg["nodes"] if whole(x["level"])):
        lv, p = int(n["level"]), pt7(n)
        if n["kind"] in ("door", "opening"):  # two-room linking by position: two = portal, one = closet door (access point)
            near = sides(lv, p, DOOR_TOL_M if n["kind"] == "door" else OPENING_TOL_M)
            if n.get("link"):  # --autofix: an invented opening across a gap joins the two rooms it was made for
                near = [rid for rid in n["link"] if (lv, rid) in ids7] or near
            stats["doors" if n["kind"] == "door" else "openings"] += 1
            if not near:
                stats["external"] += n["kind"] == "door"
                continue
            if n["kind"] == "door":
                stats["closets" if len(near) == 1 else "portals"] += 1
            stats["door_pts"].append((lv, p.x, p.y))
            node = G.node(p, lv)
            for rid in near[:2]:
                anchors[(lv, rid)].append((node, p))
        elif n["entrance"]:
            rid = in_room(n, lv, p)
            if rid is None:
                stats["unanchored"][lv] = stats["unanchored"].get(lv, 0) + 1
                continue
            node = G.node(p, lv)
            anchors[(lv, rid)].append((node, p))
            ent.append(node)
            ent_room[node] = rid
            stats["door_pts"].append((lv, p.x, p.y))  # an entrance is an external door: its wall crossing is the passage
            if n.get("steps"):
                stats["steps_entrances"].add(node)
    for e in mg["edges"]:  # connectors between levels: the stop nodes by position, anchored in their room
        if e["kind"] not in ("stair", "lift"):
            continue
        ends = []
        for k in (e["a"], e["b"]):
            n = next(x for x in mg["nodes"] if x["i"] == k) if k not in stop_node else None
            if k not in stop_node:
                if n is None or not whole(n["level"]):
                    break
                lv, p = int(n["level"]), pt7(n)
                rid = in_room(n, lv, p)
                if rid is None:
                    stats["unanchored"][lv] = stats["unanchored"].get(lv, 0) + 1
                    break
                node = G.node(p, lv)
                anchors[(lv, rid)].append((node, p))
                stop_node[k] = (node, lv)
                stats["door_pts"].append((lv, p.x, p.y))  # a connector stop: its crossing is the stair / lift passage
            ends.append(stop_node[k])
        if len(ends) == 2 and ends[0][1] != ends[1][1]:
            fl = abs(ends[1][1] - ends[0][1])
            G.edge(ends[0][0], ends[1][0], STAIR_S * fl if e["kind"] == "stair" else LIFT_S + LIFT_FLOOR_S * fl,
                   e["kind"] + ("_approx" if e.get("approximate") else ""))  # --autofix: inferred connectors (route step "(approximate)")
    centres = {}
    for r in rooms:
        row = pd.Series({"level": r["level"], "geometry": r["gw"]})
        centres[r["room_id"]] = room_graph_walls(G, row, anchors[(r["level"], r["room_id"])],
                                                 through_factor(r["category"], r["tier"], r["g7"].area), r["room_id"],
                                                 wl.get(r["level"], shapely.Polygon()))
    nodes = []
    for x, y, lv in G.nodes:
        lon, lat = to4326.transform(x, y)
        nodes.append([round(lon, ROUND), round(lat, ROUND), lv, zs[lv]])
    edges = [[a, b, c, sec, k] for a, b, c, sec, k in G.edges]
    edge_rooms = [None if r in hidden else r for r in G.edge_rooms]
    graph = {"crs": "EPSG:4326", "building": code, "topology_src": "models", "walk_speed": WALK_SPEED,
             "levels": [{"level": l, "z_floor_m_ahd": z, "storey_height_m": mi.get("storey_height_m", 3.8)} for l, z in sorted(zs.items())],
             "zones": [], "z_note": "node z = floor (model z_base)", "node_fields": ["lon", "lat", "level", "z"], "nodes": nodes,
             "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": edges, "edge_rooms": edge_rooms,
             "connectors": {"stair": "stair", "lift": "lift", "stair_approx": "stair", "lift_approx": "lift"},
             "rooms": {k: v for k, v in centres.items() if k not in hidden}, "entrances": ent, "entrance_links": []}
    stats["edges"] = len(edges)
    stats["centres"] = centres
    approx = {n for n in ent if mg_approx(mg, G, n)}
    if outdoor:  # entrances joined to the nearest City West walk edge (flag > LINK_FLAG_M)
        walk = [shapely.LineString(np.c_[to7854.transform([v[0] for v in g], [v[1] for v in g])])
                for g, ed in zip(outdoor["geom"], outdoor["edges"]) if ed[4] == "walk"]
        wt = STRtree(walk)
        for n in ent:
            p = shapely.Point(*G.nodes[n][:2])
            q = nearest_points(walk[int(wt.nearest(p))], p)[0]
            lon, lat = to4326.transform(q.x, q.y)
            steps = n in stats["steps_entrances"]
            graph["entrance_links"].append({"node": n, "kind": "steps" if steps else "walk", "step_free": not steps,
                                            "rooms": [ent_room[n]] if ent_room[n] not in hidden else [],
                                            "walk_lon": round(lon, ROUND), "walk_lat": round(lat, ROUND),
                                            "length_m": round(q.distance(p), 2), "flag": bool(q.distance(p) > LINK_FLAG_M),
                                            **({"approximate": True} if n in approx else {})})
    gen = lambda r: r["tier"] == 2  # tier 2: generic blocks (an unassigned _(n) room too: its id is only the index's map label)
    rj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"room_id": "" if gen(r) else r["room_id"], "level": r["level"],
                                           "name": "" if gen(r) else r["name"],
                                           "category": r["category"] if not gen(r) or r["category"] in ("storage", "unassigned") else "services",
                                           "tier": r["tier"], **({"inferred": True} if r["inferred"] else {})},
         "geometry": shapely.geometry.mapping(shapely.set_precision(r["geometry"] if r["geometry"].is_valid
                                                                    else polys_of(shapely.make_valid(r["geometry"])), 10 ** -ROUND))} for r in rooms]}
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
    allb = tuple(shapely.total_bounds([r["geometry"] for r in rooms]))
    name = NAMES.get(code, {}).get("name", name)
    entry = {"id": f"CITY_WEST_{code}", "code": code, "name": name, "topology_src": "models",
             **({"alias": NAMES[code]["alias"]} if NAMES.get(code, {}).get("alias") else {}),
             "bounds": [[round(allb[0], ROUND), round(allb[1], ROUND)], [round(allb[2], ROUND), round(allb[3], ROUND)]],
             "levels": [{"level": l, "name": f"L{l}", "z_floor_m_ahd": z,
                         "outline": shapely.geometry.mapping(shapely.set_precision(shapely.union_all(  # snapped union: robust to near-coincident rings
                             [r["geometry"] if r["geometry"].is_valid else shapely.make_valid(r["geometry"]) for r in by_lv[l]], grid_size=1e-9).buffer(1e-6).buffer(-1e-6), 10 ** -ROUND))} for l, z in sorted(zs.items())],
             "graph": f"{code}_graph.json", "rooms": f"{code}_rooms.geojson", "walls": f"{code}_walls.geojson", "search": search}
    unas = [r for r in rooms if r["category"] == "unassigned"]  # regularise v2: unassigned _(n) rooms are labelled on the map, not searched
    if unas:
        entry["labels"] = [{"id": r["room_id"], "number": r["room_id"], "level": r["level"], "lon": round(r["geometry"].representative_point().x, ROUND),
                            "lat": round(r["geometry"].representative_point().y, ROUND)} for r in unas]
    return graph, rj, wj, entry, stats


def mg_approx(mg, G, n):
    """Entrance node n of the rebuilt graph comes from an approximate model entrance (same position)."""
    x, y = G.nodes[n][:2]
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    for k in mg["nodes"]:
        if k.get("approximate") and k.get("entrance"):
            kx, ky = to7854.transform(k["lon"], k["lat"])
            if abs(kx - x) < 0.01 and abs(ky - y) < 0.01:
                return True
    return False


def door_b(stats):
    """(b) after door linking: the share of doors with two sides (portals / (portals + closets)); closets (one side) are
    dropped from (b) as the rule says, external doors (no side) are left out."""
    n = stats["portals"] + stats["closets"]
    return stats["portals"] / n if n else 1.0


def reach_check(graph, rooms, no_steps_ent=()):
    """(c) on the rebuilt graph: {level: (tier-1 named rooms, unreachable standard, unreachable step-free, ids)}; rooms of
    category stair are not asked to be step-free."""
    def comps(skip, ents):
        adj = {}
        for a, b, _, _, k in graph["edges"]:
            if k in skip:
                continue
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
        seen, todo = set(ents), list(ents)
        while todo:
            for m in adj.get(todo.pop(), []):
                if m not in seen:
                    seen.add(m)
                    todo.append(m)
        return seen
    std = comps((), graph["entrances"])
    sf = comps(("stair", "stair_approx", "steps"), [e for e in graph["entrances"] if e not in set(no_steps_ent)])
    out = {}
    for f in rooms["features"]:
        p = f["properties"]
        if p["tier"] != 1 or not p["name"] or p["room_id"] not in graph["rooms"]:
            continue
        n = graph["rooms"][p["room_id"]]
        o = out.setdefault(p["level"], [0, 0, 0, []])
        o[0] += 1
        if n not in std:
            o[1] += 1
            o[3].append(p["room_id"])
        if n not in sf and p["category"] != "stair":
            o[2] += 1
            o[3].append(p["room_id"] + " (step-free)")
    return {k: tuple(v) for k, v in out.items()}


def _dijkstra(graph, src, stepfree, no_steps_ent=()):
    """Shortest path from node src to the nearest entrance: (cost, [nodes]) or None. Step-free skips stair / steps edges."""
    adj = {}
    for a, b, c, _, k in graph["edges"]:
        if stepfree and k in ("stair", "stair_approx", "steps"):
            continue
        adj.setdefault(a, []).append((b, c))
        adj.setdefault(b, []).append((a, c))
    ent = set(graph["entrances"]) - (set(no_steps_ent) if stepfree else set())
    dist, prev, todo = {src: 0.0}, {}, [(0.0, src)]
    while todo:
        d, u = heapq.heappop(todo)
        if d > dist.get(u, 1e18):
            continue
        if u in ent:
            path = [u]
            while path[-1] != src:
                path.append(prev[path[-1]])
            return d, path[::-1]
        for v, c in adj.get(u, []):
            if d + c < dist.get(v, 1e18):
                dist[v], prev[v] = d + c, u
                heapq.heappush(todo, (d + c, v))
    return None


def route_check(code, graph, rooms, model_walls, png=None, stats=None, picks=None):
    """3 tier-1 named rooms (lowest, middle, highest level), route from the nearest entrance, standard and step-free;
    a route segment (trimmed WALL_CROSS_TRIM_M at both ends) that crosses a model wall line is a failure, except a
    crossing within DOOR_PASSAGE_M of a door / opening point (stats["door_pts"]): that is the door passage.
    Returns [{room, level, std: (found, m, crossings), sf: ...}]; writes the PNG (local only) when png is given."""
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    xy = lambda g: shapely.transform(g, lambda c: np.c_[to7854.transform(c[:, 0], c[:, 1])])
    walls = {}
    for f in model_walls["features"]:
        if whole(f["properties"]["level"]):
            walls.setdefault(int(f["properties"]["level"]), []).append(xy(shape(f["geometry"])))
    walls = {lv: shapely.union_all(g) for lv, g in walls.items()}
    cand = {}
    for f in rooms["features"]:
        p = f["properties"]
        if p["tier"] == 1 and p["name"] and p["category"] not in ("lift", "stair", "circulation") and p["room_id"] in graph["rooms"]:
            cand.setdefault(p["level"], []).append(p["room_id"])
    lvls = sorted(cand)
    if picks is None:
        picks = []
        for lv in ([lvls[0], lvls[len(lvls) // 2], lvls[-1]] if lvls else []):
            rid = sorted(cand[lv])[len(cand[lv]) // 2]
            if rid not in [x[1] for x in picks]:
                picks.append((lv, rid))
    stats = stats or {}
    doors = {}
    for lv, x, y in stats.get("door_pts", []):
        doors.setdefault(lv, []).append(shapely.Point(x, y))
    doors = {lv: shapely.MultiPoint(v) for lv, v in doors.items()}
    out = []
    for lv, rid in picks:
        row = {"room": rid, "level": lv}
        for key, sf in (("std", False), ("sf", True)):
            r = _dijkstra(graph, graph["rooms"][rid], sf, stats.get("steps_entrances", ()))
            if r is None:
                row[key] = (False, None, 0, [])
                continue
            segs, cross = [], 0
            for a, b in zip(r[1], r[1][1:]):
                (x0, y0, l0, _), (x1, y1, l1, _) = graph["nodes"][a], graph["nodes"][b]
                if l0 != l1:
                    continue
                seg = shapely.LineString(np.c_[to7854.transform([x0, x1], [y0, y1])])
                segs.append((l0, seg))
                if seg.length > 2 * WALL_CROSS_TRIM_M and l0 in walls:
                    core = substring(seg, WALL_CROSS_TRIM_M, seg.length - WALL_CROSS_TRIM_M)
                    hit = core.intersection(walls[l0])
                    if not hit.is_empty:
                        pts = [shapely.Point(c) for q in shapely.get_parts(hit) for c in q.coords]
                        bad = not (l0 in doors and all(q.distance(doors[l0]) <= DOOR_PASSAGE_M for q in pts))
                        cross += int(bad)
                        if bad:
                            row.setdefault("xpts", []).append((key, l0, [(round(q.x, 2), round(q.y, 2)) for q in pts], a, b))
            row[key] = (True, round(r[0] / 1.8), cross, segs)
        out.append(row)
    if png and out:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axs = plt.subplots(1, len(out), figsize=(7 * len(out), 7), squeeze=False)
        for ax, row in zip(axs[0], out):
            for f in rooms["features"]:
                if f["properties"]["level"] == row["level"]:
                    g = xy(shape(f["geometry"]))
                    for q in getattr(g, "geoms", [g]):
                        ax.plot(*q.exterior.xy, lw=0.4, color="0.6")
            if row["level"] in walls:
                for q in getattr(walls[row["level"]], "geoms", [walls[row["level"]]]):
                    ax.plot(*q.xy, lw=0.7, color="k")
            for key, col, w in (("std", "tab:blue", 2.2), ("sf", "tab:green", 1.2)):
                for lv, seg in row[key][3]:
                    if lv == row["level"]:
                        ax.plot(*seg.xy, color=col, lw=w)
            ax.set_aspect("equal")
            ax.set_title(f"{code} {row['room']} L{row['level']}: std {row['std'][:3]}, step-free {row['sf'][:3]}", fontsize=8)
        fig.savefig(png, dpi=70, bbox_inches="tight")
        plt.close(fig)
    return out


def load(code, root=MODELS):
    d = Path(root) / code
    if not d.exists() and (PLANS / code / f"{code}_plan.gpkg").exists():  # a plan build (build_building.py), e.g. ER
        return load_plan(code)
    rd = lambda s: json.loads((d / f"{code}_{s}").read_text(encoding="utf-8"))
    return {"graph": rd("graph.json"), "rooms": rd("rooms.geojson"), "walls": rd("walls.geojson"), "index": rd("index.json"),
            "qa": rd("qa_report.json")["qa"], "summary": rd("summary.json")}


PLANS = ROOT / "gis" / "plans"


def load_plan(code):
    """A plan build (build_building.py: gis/plans/<code>/<code>_plan.gpkg + <code>_graph.json) in the preprocessed model's shape,
    so --autofix can fit, fix and gate it (2026-12-14, ER): rooms (EPSG:4326; stair / lift rooms by the stairs / lifts layers or
    the name), walls (wall ink polygons -> their outlines as lines), door / opening points (with the two rooms they join),
    entrances (the build's entrance links; steps = not step-free), stair / lift connectors of the build (consecutive levels of one
    connector id) and the levels with their floor heights (m AHD)."""
    import geopandas as gpd
    d = PLANS / code
    gp = d / f"{code}_plan.gpkg"
    bg = json.loads((d / f"{code}_graph.json").read_text(encoding="utf-8"))
    to4326 = Transformer.from_crs(7854, 4326, always_xy=True)
    ll = lambda g: shapely.transform(g, lambda c: np.c_[to4326.transform(c[:, 0], c[:, 1])])
    name = (yaml_name(d) or code)
    rooms = gpd.read_file(gp, layer="rooms")
    stairs = gpd.read_file(gp, layer="stairs")
    try:
        lifts = gpd.read_file(gp, layer="lifts")
    except Exception:  # noqa: BLE001 - an empty layer
        lifts = stairs.iloc[0:0]
    core = [(int(r.level), r.geometry, r.kind, r.conn_id) for t in (stairs, lifts) for r in t.itertuples() if r.geometry is not None]
    zs = {int(l["level"]): float(l["z_floor_m_ahd"]) for l in bg["levels"]}
    feats = []
    for r in rooms.itertuples():
        lv, g = int(r.level), r.geometry
        nm = r.name if isinstance(r.name, str) else ""
        rid = r.room_id if isinstance(r.room_id, str) and r.room_id else None
        kind = next((k for l2, q, k, _ in core if l2 == lv and q.intersection(g).area >= 0.5 * min(q.area, g.area)), None)
        cat = kind or ("stair" if "STAIR" in nm.upper() else "lift" if "LIFT" in nm.upper() else "void" if r.category == "void"
                       else "room" if rid else "unnamed")
        feats.append({"type": "Feature", "geometry": shapely.geometry.mapping(ll(g)),
                      "properties": {"building": code, "building_name": name, "level": str(lv), "level_n": float(lv), "z_base": zs[lv],
                                     "height": 3.8, "room_id": rid, "name": nm, "category": cat, "tier": int(r.tier) if r.tier == r.tier else 0,
                                     "area_m2": round(g.area, 1), "printed_area_m2": r.printed_m2 if r.printed_m2 == r.printed_m2 else None}})
    walls = gpd.read_file(gp, layer="walls")
    wf = [{"type": "Feature", "properties": {"building": code, "level": str(int(r.level)), "z_base": zs[int(r.level)]},
           "geometry": shapely.geometry.mapping(ll(shapely.MultiLineString([ln for p in shapely.get_parts(r.geometry)
                                                                             for ln in shapely.get_parts(p.boundary)])))}
          for r in walls.itertuples() if r.geometry is not None]
    nodes, edges = [], []

    def node(lv, p, kind, room=None, entrance=False, steps=False, **kw):
        q = ll(p)
        nodes.append({"i": len(nodes), "level": str(lv), "z": zs[lv], "lon": round(q.x, 7), "lat": round(q.y, 7), "kind": kind,
                      "entrance": entrance, "steps": steps, "room": f"{lv}:{room}" if room else None, **kw})
        return len(nodes) - 1
    for r in gpd.read_file(gp, layer="doors").itertuples():
        link = [x for x in (r.room_a, r.room_b) if isinstance(x, str) and x]
        node(int(r.level), r.geometry, "opening" if r.kind == "opening" else "door", link[0] if link else None,
             **({"link": link} if len(link) == 2 else {}))
    bn = bg["nodes"]  # [lon, lat, level, z]
    to7854 = Transformer.from_crs(4326, 7854, always_xy=True)
    ents = []
    for e in bg.get("entrance_links") or [{"node": i, "step_free": True, "rooms": []} for i in bg.get("entrances", [])]:
        lon, lat, lv, _ = bn[e["node"]]
        p = shapely.Point(*to7854.transform(lon, lat))
        node(int(lv), p, "entrance", (e.get("rooms") or [None])[0], entrance=True, steps=not e.get("step_free", True))
        ents.append({"level": str(int(lv)), "steps": not e.get("step_free", True)})
    by_conn = {}
    for lv, g, kind, cid in core:  # a stop per level at the stair / lift polygon's inner point; consecutive levels joined
        by_conn.setdefault((cid, kind), []).append((lv, node(lv, g.point_on_surface(), kind, None)))
    for (cid, kind), stops in by_conn.items():
        stops.sort()
        for (l1, a), (l2, b) in zip(stops, stops[1:]):
            edges.append({"a": a, "b": b, "kind": kind, "conn": cid})
    levels = [{"level": str(lv), "name": f"Level {lv}", "n": float(lv), "z_base": z,
               "rooms": sum(1 for f in feats if f["properties"]["level"] == str(lv))} for lv, z in sorted(zs.items())]
    index = {"building": code, "name": name, "uid": f"CITY_WEST_{code}", "ground_rl_m": 0.0, "storey_height_m": 3.8,
             "levels": levels, "entrances": ents, "source": "plan build (build_building.py)"}
    return {"plan": True, "graph": {"building": code, "crs": "EPSG:4326", "nodes": nodes, "edges": edges}, "rooms": {"type": "FeatureCollection", "features": feats},
            "walls": {"type": "FeatureCollection", "features": wf}, "index": index, "qa": {}, "summary": {"code": code, "name": name, "source": "plan build"}}


def yaml_name(d):
    import yaml
    p = d / "config.yaml"
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("name") if p.exists() else None


def partial_anchor(om, g):
    """Containment fit for a model that covers only part of its footprint: rigid (rotation about the centroid + shift) maximising the
    model area inside `g`, then the share of the model outline within 1 m of the footprint outline (street-facing edges)."""
    import fit_plan as FP
    from scipy.optimize import minimize
    origin = np.array(om.centroid.coords[0])
    pts = FP.boundary_points(om)
    gb = g.boundary

    def anchor(x):
        return {"rotation_deg": float(x[0]), "origin": [float(v) for v in origin], "dx": float(x[1]), "dy": float(x[2])}

    def score(x):
        s = FP.apply_anchor(om, anchor(x))
        inside = s.intersection(g).area / s.area
        d = shapely.distance(shapely.points(FP.transform_xy(pts, anchor(x))), gb)
        return -(inside * 10 - np.mean(np.minimum(d, 8)) * 0.3 - np.mean(d <= 1.0))
    cy = np.array(g.centroid.coords[0]) - origin
    best = None
    for rot in range(-180, 180, 15):
        for dx in (-8, 0, 8):
            for dy in (-8, 0, 8):
                r = minimize(score, [rot, cy[0] + dx, cy[1] + dy], method="Nelder-Mead", options={"xatol": 0.02, "fatol": 1e-4, "maxiter": 400})
                if best is None or r.fun < best.fun:
                    best = r
    a = anchor(best.x)
    s = FP.apply_anchor(om, a)
    d = shapely.distance(shapely.points(FP.transform_xy(pts, a)), gb)
    return a, round(float(s.intersection(g).area / s.area), 3), round(float(np.mean(d <= 1.0)), 3)


def fit_model(m, code, only=None, scale=1.0, tol=0.25, radius=150.0, partial=False):
    """Georeference check: rigid fit (fit_plan.fit, scale fixed unless `scale`) of the model's largest level outline to the
    footprint (AU buildings.geojson + OSM_CW) within `radius` m whose area is within +-tol of it, best IoU after the fit.
    Transforms rooms, walls and graph nodes of `m` in place. Returns info: footprint, iou_before, iou, median_m, rotation, shift."""
    import geopandas as gpd
    import pandas as pd
    import shapely
    from pyproj import Transformer
    from shapely import affinity
    from shapely.ops import unary_union
    import fit_plan as FP
    osm = gpd.read_file(ROOT / "data" / "OSM_CW.gpkg", layer="multipolygons", fid_as_index=True)
    osm = osm[osm.building.notna()].reset_index()
    osm = gpd.GeoDataFrame({"label": [f"OSM:{f}:{n or ''}" for f, n in zip(osm["fid"], osm["name"])], "geometry": osm.geometry}, crs=4326)
    au = gpd.read_file(ROOT / "data" / "campus" / "CITY_WEST" / "buildings.geojson")
    au = gpd.GeoDataFrame({"label": [f"AU:{b}" for b in au["bldg_no"]], "geometry": au.geometry}, crs=4326)
    fps = pd.concat([osm, au]).set_crs(4326).to_crs(7854)
    rooms = gpd.GeoDataFrame.from_features(m["rooms"]["features"], crs=4326).to_crs(7854)
    rooms["lv"] = rooms["level"].astype(str)
    outl = {k: unary_union(g.geometry.buffer(0.3)).buffer(-0.3) for k, g in rooms.groupby("lv")}
    best = None
    for lv_, o_ in outl.items():  # any level may carry the footprint-sized outline (podium vs tower): best fit wins
        o_ = max(o_.geoms, key=lambda g: g.area) if o_.geom_type != "Polygon" else o_
        if o_.is_empty or o_.area < 30:
            continue
        o_ = shapely.Polygon(o_.exterior)
        om = affinity.scale(o_, scale, scale, origin=o_.centroid) if scale != 1 else o_
        for _, r in fps[fps.distance(om.centroid) < radius].iterrows():
            if only and only not in r["label"]:
                continue
            g = r.geometry if r.geometry.geom_type == "Polygon" else max(r.geometry.geoms, key=lambda x: x.area)
            if not only and not 1 - tol <= om.area / g.area <= 1 + tol:
                continue
            if partial:
                a, inside, edge = partial_anchor(om, g)
                res = FP.residuals(FP.apply_anchor(om, a), g)
                res["inside"], res["edge"] = inside, edge
            else:
                a = FP.fit(om, g)
                res = FP.residuals(FP.apply_anchor(om, a), g)
            key = res["inside"] + res["edge"] if partial else res["iou"]
            if best is None or key > best[6]:
                best = (res, a, r["label"], om.intersection(g).area / om.union(g).area, lv_, o_, key)
    if best is None:
        return None
    res, a, label, iou0, lv, o, _ = best
    to_m, to_ll = Transformer.from_crs(4326, 7854, always_xy=True), Transformer.from_crs(7854, 4326, always_xy=True)
    ctr = o.centroid

    def xf(lon, lat):
        x, y = to_m.transform(lon, lat)
        if scale != 1:
            x, y = ctr.x + (x - ctr.x) * scale, ctr.y + (y - ctr.y) * scale
        x, y = FP.transform_xy([[x, y]], a)[0]
        return to_ll.transform(x, y)

    def walk(c):
        if isinstance(c[0], (int, float)):
            lon, lat = xf(c[0], c[1])
            return [round(lon, 8), round(lat, 8), *c[2:]]
        return [walk(x) for x in c]
    for key in ("rooms", "walls"):
        for f in m[key]["features"]:
            f["geometry"]["coordinates"] = walk(f["geometry"]["coordinates"])
    for n in m["graph"]["nodes"]:
        n["lon"], n["lat"] = (round(v, 8) for v in xf(n["lon"], n["lat"]))
    return {"footprint": label, "iou_before": round(iou0, 3), "iou": res["iou"], "median_m": res["median_m"],
            "inside": res.get("inside"), "edge_within_1m": res.get("edge"), "rotation_deg": a["rotation_deg"], "shift_m": round((a["dx"] ** 2 + a["dy"] ** 2) ** 0.5, 2), "level": lv}


def reach_rooms(graph):
    """Room ids with a graph edge reachable from an entrance (any edge kind)."""
    adj = {}
    for a, b, *_ in graph["edges"]:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    seen, todo = set(graph["entrances"]), list(graph["entrances"])
    while todo:
        for y in adj.get(todo.pop(), []):
            if y not in seen:
                seen.add(y)
                todo.append(y)
    return {graph["edge_rooms"][i] for i, e in enumerate(graph["edges"]) if e[0] in seen}


def infer_doors(m, rc, graph_rooms, reg=None, reach=None):
    """Inferred doors for tier-1 rooms that (c) finds unreachable (standard): a door node at the midpoint of the longest shared
    edge with circulation (else with the largest tier-1 neighbour that is reachable), added to the model's nodes with
    inferred = True. Returns the list of added doors {room_id, level, to, lon, lat}."""
    from pyproj import Transformer
    to_m, to_ll = Transformer.from_crs(4326, 7854, always_xy=True), Transformer.from_crs(7854, 4326, always_xy=True)
    feats = {}
    for f in m["rooms"]["features"]:
        pr = f["properties"]
        if not whole(pr["level"]):
            continue
        g = shapely.make_valid(shapely.transform(shape(f["geometry"]), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])]))
        if g.geom_type != "Polygon":
            g = max((q for q in shapely.get_parts(g) if q.geom_type == "Polygon"), key=lambda q: q.area)
        feats[(int(pr["level"]), pr["room_id"])] = (pr, g)
    if reg:  # regularise v2: the published (regularised) shapes {(level, room_id): (category, g7)}; merged spaces are gone
        feats = {k: ({"category": c, "room_id": k[1], "level": k[0]}, g) for k, (c, g) in reg.items()}
    added, nxt = [], max(n["i"] for n in m["graph"]["nodes"]) + 1
    for lv, (_, _, _, ids) in rc.items():
        bad = {i for i in ids if "(step-free)" not in i}
        for rid in sorted(bad):
            if (int(lv), rid) not in feats or (int(lv), rid) in m.setdefault("_inferred", set()):  # one try per room
                continue
            pr, g = feats[(int(lv), rid)]
            best = {}
            for (l2, r2), (p2, g2) in feats.items():
                if l2 != int(lv) or r2 == rid or r2 in bad or (r2 not in reach if reach is not None else r2 not in graph_rooms):
                    continue
                sh = g.boundary.intersection(g2.buffer(0.6))
                if sh.is_empty or sh.length < 0.6:
                    continue
                key = (0 if p2["category"] == "circulation" else 1, -sh.length if p2["category"] == "circulation" else -g2.area)
                if r2 not in best or key < best[r2][0]:
                    best[r2] = (key, sh, g2)
            if not best:
                continue
            r2 = min(best, key=lambda k: best[k][0])
            _, sh, g2 = best[r2]
            part = max(shapely.get_parts(sh), key=lambda q: q.length) if sh.geom_type.startswith("Multi") or sh.geom_type == "GeometryCollection" else sh
            if part.geom_type != "LineString":
                part = part.buffer(0.1).boundary if part.geom_type == "Polygon" else part
            c = part.interpolate(0.5, normalized=True) if part.geom_type == "LineString" else part.centroid
            q = nearest_points(c, g2)[1]
            mid = shapely.Point((c.x + q.x) / 2, (c.y + q.y) / 2)
            lon, lat = to_ll.transform(mid.x, mid.y)
            m["graph"]["nodes"].append({"i": nxt, "level": str(lv), "z": 0, "lon": lon, "lat": lat, "kind": "door", "entrance": False,
                                        "steps": False, "room": f"{lv}:{rid}", "inferred": True})
            nxt += 1
            m["_inferred"].add((int(lv), rid))
            added.append({"room_id": rid, "level": int(lv), "to": r2, "lon": round(lon, 7), "lat": round(lat, 7)})
    return added


def fit_png(m, code, label, path):
    """Local render for the georeference check: model outlines (per level) over the footprint, neighbouring footprints and the
    OSM streets / paths (gis/footprints/_work/app/CITY_WEST_osm_paths.json). Not published."""
    import geopandas as gpd
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from shapely.ops import unary_union
    au = gpd.read_file(ROOT / "data" / "campus" / "CITY_WEST" / "buildings.geojson")
    fp = au[au["bldg_no"].astype(str) == label.split(":", 1)[-1]] if label.startswith("AU:") else None
    rooms = gpd.GeoDataFrame.from_features(m["rooms"]["features"], crs=4326)
    walls = gpd.GeoDataFrame.from_features(m["walls"]["features"], crs=4326)
    c = rooms.union_all().centroid
    fig, ax = plt.subplots(figsize=(9, 9))
    au.plot(ax=ax, color="#e8e6e0", edgecolor="#bbb", linewidth=0.5)
    if fp is not None and len(fp):
        fp.plot(ax=ax, facecolor="none", edgecolor="#1565c0", linewidth=2.5)
    osm = ROOT / "gis" / "footprints" / "_work" / "app" / "CITY_WEST_osm_paths.json"
    if osm.exists():
        for w in json.loads(osm.read_text(encoding="utf-8"))["elements"]:
            if w["type"] == "way" and "geometry" in w:
                ax.plot([q["lon"] for q in w["geometry"]], [q["lat"] for q in w["geometry"]], color="#7cb342" if w["tags"].get("highway") in ("footway", "path", "pedestrian", "steps") else "#999", linewidth=1)
    for lv, g in rooms.groupby("level"):
        gpd.GeoSeries([unary_union(g.geometry.buffer(0.00001)).boundary]).plot(ax=ax, color="#d4007a", linewidth=0.8, alpha=0.6)
    ax.set_xlim(c.x - 0.0012, c.x + 0.0012)
    ax.set_ylim(c.y - 0.001, c.y + 0.001)
    ax.set_aspect(1 / np.cos(np.radians(c.y)))
    ax.set_title(f"{code}: model outlines (magenta) vs footprint {label} (blue), streets/paths (grey/green)")
    fig.savefig(path, dpi=80)
    plt.close(fig)


def infer_entrances(m, outdoor, maxn=3, spacing=8.0):
    """Models without entrances: up to `maxn` approximate entrances on the ground-level (lowest) outline: external doors (door nodes
    within 1.5 m of the outline) nearest the walk network, else outline points nearest it. Flagged approximate; step-free access is
    not known (treated as level). Returns [{level, lon, lat, door}]."""
    from pyproj import Transformer
    to_m, to_ll = Transformer.from_crs(4326, 7854, always_xy=True), Transformer.from_crs(7854, 4326, always_xy=True)
    lvls = sorted({int(f["properties"]["level"]) for f in m["rooms"]["features"] if whole(f["properties"]["level"])})
    lv = lvls[0]
    polys = [(f["properties"]["room_id"], shapely.make_valid(shapely.transform(shape(f["geometry"]), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])])))
             for f in m["rooms"]["features"] if whole(f["properties"]["level"]) and int(f["properties"]["level"]) == lv]
    outline = shapely.union_all([g.buffer(0.3) for _, g in polys]).buffer(-0.3)
    outline = max(shapely.get_parts(outline), key=lambda g: g.area) if outline.geom_type != "Polygon" else outline
    ob = shapely.Polygon(outline.exterior).boundary
    walk = shapely.union_all([shapely.transform(shapely.LineString([(x, y) for x, y, *_ in g]), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])])
                              for g in outdoor["geom"] if g]) if outdoor else None
    cands = []
    for n in m["graph"]["nodes"]:
        if n["kind"] == "door" and whole(n["level"]) and int(n["level"]) == lv:
            p = shapely.Point(*to_m.transform(n["lon"], n["lat"]))
            if ob.distance(p) <= 1.5:
                cands.append((walk.distance(p) if walk else 0, p, True))
    if not cands:
        L = ob.length
        for k in range(int(L / 2)):
            p = ob.interpolate(k * 2.0)
            cands.append((walk.distance(p) if walk else 0, p, False))
    cands.sort(key=lambda c: c[0])
    chosen = []
    for d, p, door in cands:
        if all(p.distance(q) >= spacing for _, q, _ in chosen):
            chosen.append((d, p, door))
        if len(chosen) == maxn:
            break
    nxt, out = max(n["i"] for n in m["graph"]["nodes"]) + 1, []
    for d, p, door in chosen:
        rid = min(polys, key=lambda r: r[1].distance(p))[0]
        lon, lat = to_ll.transform(p.x, p.y)
        m["graph"]["nodes"].append({"i": nxt, "level": str(lv), "z": 0, "lon": lon, "lat": lat, "kind": "entrance", "entrance": True,
                                    "steps": False, "room": f"{lv}:{rid}", "approximate": True})
        nxt += 1
        out.append({"level": lv, "lon": round(lon, 7), "lat": round(lat, 7), "door": door, "walk_m": round(d, 1)})
    m["summary"]["entrances"] = len(out)
    return out


def infer_connectors(m, tol=3.0):
    """Inferred connectors: rooms of category stair (or lift) on consecutive levels whose centroids lie within `tol` m (after the
    fit) -> a stair (lift) edge between stop nodes inside them, unless the model already joins those two levels there. Lifts
    are step-free, stairs not. Returns [{kind, a: room, b: room, levels}] (flag: inferred)."""
    from pyproj import Transformer
    to_m = Transformer.from_crs(4326, 7854, always_xy=True)
    rooms = []
    for f in m["rooms"]["features"]:
        pr = f["properties"]
        if pr.get("category") in ("stair", "lift") and whole(pr["level"]):
            g = shapely.make_valid(shapely.transform(shape(f["geometry"]), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])]))
            rooms.append((int(pr["level"]), pr["category"], pr.get("room_id") or "", g, f))
    nodes = {n["i"]: n for n in m["graph"]["nodes"]}
    have = set()  # (kind, lower level, rounded position) of the model's own connectors
    for e in m["graph"]["edges"]:
        if e["kind"] in ("stair", "lift") and e["a"] in nodes and e["b"] in nodes:
            a, b = nodes[e["a"]], nodes[e["b"]]
            if whole(a["level"]) and whole(b["level"]):
                p = shapely.Point(*to_m.transform(a["lon"], a["lat"]))
                have.add((e["kind"], min(int(a["level"]), int(b["level"])), p))
    lvls = sorted({r[0] for r in rooms} | {int(l["level"]) for l in m["index"]["levels"] if whole(l["level"])})
    nxt, out = max(nodes) + 1, []
    for lo, hi in zip(lvls, lvls[1:]):
        for la, ka, ra, ga, fa in (r for r in rooms if r[0] == lo):
            for lb, kb, rb, gb, fb in (r for r in rooms if r[0] == hi and r[1] == ka):
                if ga.centroid.distance(gb.centroid) > tol:
                    continue
                if any(k == ka and l == lo and q.distance(ga.centroid) <= tol + 2 for k, l, q in have):
                    continue
                ids = []
                for lv, rid, g in ((lo, ra, ga), (hi, rb, gb)):
                    q = g.representative_point()
                    lon, lat = Transformer.from_crs(7854, 4326, always_xy=True).transform(q.x, q.y)
                    m["graph"]["nodes"].append({"i": nxt, "level": str(lv), "z": 0, "lon": lon, "lat": lat, "kind": "room",
                                                "entrance": False, "steps": False, "room": f"{lv}:{rid}", "inferred": True})
                    ids.append(nxt)
                    nxt += 1
                m["graph"]["edges"].append({"a": ids[0], "b": ids[1], "dist": 0.0, "kind": ka, "step_free": ka == "lift", "inferred": True})
                have.add((ka, lo, ga.centroid))
                out.append({"kind": ka, "a": ra, "b": rb, "levels": [lo, hi]})
    return out


def register_levels(m, ref_level, radius=8.0, trim=0.8, max_median=0.5):
    """Level registration: each level to `ref_level` by rigid trimmed ICP on its stair / lift room outlines and the wall lines
    within `radius` m of them (both levels, 0.5 m samples). Accepted if the median residual <= max_median m; then the level's
    rooms, walls and graph nodes move with it. Returns {level: {rotation_deg, shift_m, median_m, accepted}}."""
    from pyproj import Transformer
    from scipy.spatial import cKDTree
    to_m, to_ll = Transformer.from_crs(4326, 7854, always_xy=True), Transformer.from_crs(7854, 4326, always_xy=True)
    tm = lambda g: shapely.transform(shape(g), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])])  # noqa: E731

    def pts(lv):
        cores = [tm(f["geometry"]) for f in m["rooms"]["features"]
                 if str(f["properties"]["level"]) == lv and f["properties"].get("category") in ("stair", "lift")]
        if not cores:
            return None, None
        core = shapely.union_all(cores)
        walls = shapely.union_all([tm(f["geometry"]) for f in m["walls"]["features"] if str(f["properties"]["level"]) == lv] or [shapely.LineString()])
        geom = shapely.union_all([core.boundary, walls.intersection(core.buffer(radius))])
        seg = shapely.segmentize(geom, 0.5)
        return shapely.get_coordinates(seg), core.centroid
    ref, _ = pts(ref_level)
    out = {}
    if ref is None:
        return out
    tree = cKDTree(ref)
    for lv in sorted({str(f["properties"]["level"]) for f in m["rooms"]["features"] if whole(f["properties"]["level"])}):
        if lv == ref_level:
            continue
        src, c0 = pts(lv)
        if src is None:
            out[lv] = {"accepted": False, "note": "no stair / lift rooms"}
            continue
        R, t = np.eye(2), np.zeros(2)
        for _ in range(40):
            cur = src @ R.T + t
            d, j = tree.query(cur)
            keep = (d <= np.quantile(d, trim)) & (d <= 3.0)  # local refinement: correspondences within 3 m only
            if keep.sum() < 20:
                break
            A, B = src[keep], ref[j[keep]]
            ma, mb = A.mean(0), B.mean(0)
            U, S, Vt = np.linalg.svd((A - ma).T @ (B - mb))
            D = np.diag([1, np.sign(np.linalg.det(Vt.T @ U.T))])
            R = Vt.T @ D @ U.T
            t = mb - ma @ R.T
        d, _ = tree.query(src @ R.T + t)
        med = float(np.median(np.sort(d)[: int(len(d) * trim)]))
        share = float(np.mean(d <= 1.0))  # share of the level's core points that match the reference within 1 m
        rot = float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))
        sh = float(np.linalg.norm((np.array(c0.coords[0]) @ R.T + t) - np.array(c0.coords[0])))
        ok = med <= max_median and abs(rot) < 5 and sh < 10 and share >= 0.3
        out[lv] = {"rotation_deg": round(rot, 2), "shift_m": round(sh, 2), "median_m": round(med, 3), "matched": round(share, 2), "accepted": ok}
        if not ok or sh < 0.05:
            continue

        def xf(lon, lat):
            x, y = to_m.transform(lon, lat)
            q = np.array([x, y]) @ R.T + t
            return to_ll.transform(q[0], q[1])

        def walk(c):
            if isinstance(c[0], (int, float)):
                lon, lat = xf(c[0], c[1])
                return [round(lon, 8), round(lat, 8), *c[2:]]
            return [walk(x) for x in c]
        for key in ("rooms", "walls"):
            for f in m[key]["features"]:
                if str(f["properties"]["level"]) == lv:
                    f["geometry"]["coordinates"] = walk(f["geometry"]["coordinates"])
        for n in m["graph"]["nodes"]:
            if str(n["level"]) == lv:
                n["lon"], n["lat"] = (round(v, 8) for v in xf(n["lon"], n["lat"]))
    return out


def infer_lift_shafts(m, tol=1.5, amin=2.0, amax=10.0):
    """Inferred lift shafts: on a level without a lift there, a room of amin-amax m2 whose centroid lies within `tol` m of a known lift
    car (category lift) on another level becomes that lift (category lift, inferred = True). Returns [{room_id, level, car}]."""
    from pyproj import Transformer
    to_m = Transformer.from_crs(4326, 7854, always_xy=True)
    tm = lambda g: shapely.make_valid(shapely.transform(shape(g), lambda c: np.c_[to_m.transform(c[:, 0], c[:, 1])]))  # noqa: E731
    feats = [(f, tm(f["geometry"])) for f in m["rooms"]["features"] if whole(f["properties"]["level"])]
    cars = [(str(f["properties"]["level"]), f["properties"].get("room_id") or "", g.centroid) for f, g in feats if f["properties"].get("category") == "lift"]
    out = []
    for lvl, rid, c in cars:
        for f, g in feats:
            lv = str(f["properties"]["level"])
            if lv == lvl or f["properties"].get("category") == "lift" or not amin <= g.area <= amax:
                continue
            if f["properties"].get("name") and room_class(f["properties"]["name"], f["properties"].get("room_id") or "")[1] == 2:
                continue  # a riser / duct / store at the lift position is not the lift
            if any(l2 == lv and c2.distance(c) <= tol for l2, _, c2 in cars):
                continue  # this level already has a car at that shaft
            if g.centroid.distance(c) <= tol:
                f["properties"]["category"] = "lift"
                f["properties"]["inferred"] = True
                cars.append((lv, f["properties"].get("room_id") or "", g.centroid))
                out.append({"room_id": f["properties"].get("room_id"), "level": int(lv), "car": rid or f"L{lvl}"})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--out", type=Path, help="write the web files here when the gate passes")
    ap.add_argument("--publish", action="store_true", help="write into data/campus/CITY_WEST/indoor and merge the index.json entry (gate must pass)")
    ap.add_argument("--fit", action="store_true", help="georeference check: rigid fit to a footprint (IoU >= 0.85, median <= 1 m or the gate fails)")
    ap.add_argument("--old-levels", default="", help="comma-separated levels published with their old shapes (v2 failed the gate there)")
    ap.add_argument("--infer", action="store_true", help="add inferred doors for tier-1 rooms (c) finds unreachable (up to 3 rounds); (c) is then judged on the rebuilt graph")
    ap.add_argument("--partial", action="store_true", help="containment fit (model covers part of --fp footprint): accept inside >= 95 %% and edge_within_1m >= 0.25")
    ap.add_argument("--infer-entrances", action="store_true", help="models without entrances: up to 3 approximate ones on the ground outline")
    ap.add_argument("--register", action="store_true", help="register every level to the fitted level (trimmed ICP on stair / lift cores)")
    ap.add_argument("--fp", help="only footprints whose label contains this (e.g. AU:EH, OSM:747)")
    ap.add_argument("--scale", type=float, default=1.0, help="sheet-scale factor applied before the fit")
    ap.add_argument("--autofix", action="store_true", help="fix every fix-list problem with the most likely solution, log each fix "
                    "(gis/plans/fixlist/<code>_fixes.*), gate the fixed model (see autofix.py); other options except --publish / --out are ignored")
    args = ap.parse_args()
    OLD_LEVELS.update(x for x in args.old_levels.split(",") if x)
    if args.autofix:
        import autofix
        return autofix.run(args.code, args.publish, args.out)
    m = load(args.code)
    fitinfo = fit_model(m, args.code, args.fp, args.scale, partial=args.partial) if args.fit else None
    reg = register_levels(m, str(fitinfo["level"])) if args.register and fitinfo else {}
    if reg:
        print("registration:", reg)
    if fitinfo:
        fit_png(m, args.code, fitinfo["footprint"], ROOT / "gis" / "plans" / f"{args.code}_fit.png")
    name = m["index"]["name"]
    outdoor = json.loads(OUTDOOR.read_text(encoding="utf-8")) if OUTDOOR.exists() else None
    ents_inf = infer_entrances(m, outdoor) if args.infer_entrances and not m["summary"]["entrances"] else []
    res = gate(m["qa"], m["summary"]["entrances"])
    shafts_inf = infer_lift_shafts(m) if args.infer else []
    conns_inf = infer_connectors(m) if args.infer else []
    g, r, w, e, st = convert(args.code, name, m, outdoor)
    inferred = []
    if args.infer:
        for _ in range(3):
            rc0 = reach_check(g, r, st["steps_entrances"])
            cats = {f["properties"]["room_id"]: f["properties"]["category"] for f in r["features"]}
            new = infer_doors(m, rc0, g["rooms"], {k: (cats.get(k[1], ""), v) for k, v in st.get("g7", {}).items()},
                              reach_rooms(g) if st.get("g7") else None)
            if not new:
                break
            inferred += new
            g, r, w, e, st = convert(args.code, name, m, outdoor)
        if inferred:
            g["inferred_doors"] = inferred
        for lv in res:  # (c) from the model's own QA is stale once doors are inferred: the rebuilt graph decides
            res[lv] = [x for x in res[lv] if not x.startswith("(c) ") or "rebuilt graph" in x]
    rep = ROOT / "gis" / "plans" / f"{args.code}_model_report.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    routes = route_check(args.code, g, r, m["walls"], rep.with_name(f"{args.code}_route_check.png"), st)
    bad = [f"{x['room']} {k}: {x[k][2]} wall crossing(s)" for x in routes for k in ("std", "sf") if x[k][0] and x[k][2]]
    bad += [f"{x['room']} {k}: no route" for x in routes for k in ("std", "sf") if not x[k][0] and (k == "std" or g["entrances"])]
    if bad:
        res["routes"] = ["route check: " + "; ".join(bad)]
    for lv, f in reg_failures(st).items():  # regularise v2 QA on the published rooms
        res.setdefault(lv, []).extend(f)
    rc = reach_check(g, r, st["steps_entrances"])  # (c) on the rebuilt graph: one exception per level
    for lv, (n_, ms, mf, ids) in rc.items():
        if max(ms, mf) > 1 and str(lv) in res:
            res[str(lv)].append(f"(c) rebuilt graph: {ms} not reachable, {mf} not step-free of {n_} ({', '.join(ids[:6])})")
    if ents_inf:
        g["inferred_entrances"] = ents_inf
    if conns_inf:
        g["inferred_connectors"] = conns_inf
    if shafts_inf:
        g["inferred_lift_shafts"] = shafts_inf
    if args.fit:
        ok = fitinfo and ((fitinfo["inside"] >= 0.95 and fitinfo["edge_within_1m"] >= 0.25) if args.partial
                          else fitinfo["iou"] >= 0.85 and fitinfo["median_m"] <= 1.0)
        res["georeference"] = [] if ok else [f"fit: {fitinfo}"]
        ls = [l.get("length_m") or 0 for l in g.get("entrance_links", [])]
        if ls and min(ls) > 15:  # decided 2026-12-14: at least one entrance within 15 m; the others are reported in the report
            res["georeference"].append(f"no entrance within 15 m of a walk edge (nearest {min(ls)} m)")
        fitinfo = dict(fitinfo or {}, entrance_links_m=sorted(ls))
    failed = {k: v for k, v in res.items() if v}
    mb = [d["b_doors"] for lv, d in m["qa"].items() if whole(lv)]
    b_before = sum(d["joined"] for d in mb) / max(1, sum(d["total"] for d in mb))
    L = [f"# {args.code} {name}: model import (Phase 3a slice 3)", "",
         f"Model: {len(m['qa'])} levels, {m['summary']['rooms']} rooms, {m['summary']['entrances']} entrances, fit IoU {m['summary'].get('iou')}.",
         f"Georeference: {fitinfo}" if fitinfo else "Georeference: not checked",
         f"Level registration (to L{fitinfo['level']}, trimmed ICP on stair / lift cores + walls within 8 m): {reg}" if reg else "Level registration: not run",
         f"Inferred lift shafts (2-10 m2 rooms within 1.5 m of a lift car on another level): {shafts_inf}" if shafts_inf else "Lift shafts: from the model",
         f"Inferred connectors (stair / lift rooms on consecutive levels, centroids within 3 m): {conns_inf}" if conns_inf else "Connectors: from the model",
         f"Inferred entrances (approximate, step-free access unknown): {ents_inf}" if ents_inf else "Entrances: from the model",
         f"Inferred doors (flag: inferred; longest shared edge with circulation, else the largest reachable tier-1 neighbour): {len(inferred)}"
         + (" - " + "; ".join(f"{d['room_id']} -> {d['to']}" for d in inferred) if inferred else ""),
         f"Existing building (K, DP, L, LB, JS): {'yes: not overwritten' if args.code in EXISTING else 'no'}", "",
         f"(b) before (model): {100 * b_before:.0f} % of {sum(d['total'] for d in mb)} doors join two rooms. After door linking: "
         f"{st['doors']} doors, {st['portals']} portals, {st['closets']} closet doors (dropped from (b), kept as access points), "
         f"{st['external']} external; {100 * door_b(st):.0f} % of the doors have two sides. Graph rebuilt per room polygon (not the model's edges): {st['edges']} edges. Reported only.", "",
         "Routes (3 tier-1 rooms; cost in metres, wall crossings): " + "; ".join(
             f"{x['room']} L{x['level']} std {x['std'][1]} m/{x['std'][2]}, step-free {x['sf'][1]} m/{x['sf'][2]}" for x in routes), "",
         "(c) on the rebuilt graph (tier-1 named rooms; not reachable standard / step-free): " + "; ".join(
             f"L{lv} {v[0]} rooms {v[1]}/{v[2]}" for lv, v in sorted(rc.items())), "",
         *reg_lines(st), "",
         "| level | result |", "|---|---|"]
    L += [f"| {k} | {'; '.join(v) if v else 'pass'} |" for k, v in res.items()]
    L += ["", f"Gate: {'PASS' if not failed else 'FAIL (' + str(len(failed)) + ' levels / items): not published'}"]
    rep.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    if failed or args.code in EXISTING:
        return 1
    pins = PINNED_LEVELS.get(args.code, {})
    if {int(l["level"]) for l in e["levels"]} <= set(pins) and len(set(pins.values())) == 1:
        src = published(args.code, next(iter(pins.values())))  # a fully pinned build is its pinned files (graph, rooms, walls, entry)
        if src is not None:
            g, r, w, e = src
            print(f"fully pinned: the {next(iter(pins.values()))} files")
    if args.publish:
        PUB.mkdir(parents=True, exist_ok=True)
        for fn, obj in ((e["graph"], g), (e["rooms"], r), (e["walls"], w)):
            (PUB / fn).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        ix = json.loads((PUB / "index.json").read_text(encoding="utf-8"))
        ix["buildings"] = [b for b in ix["buildings"] if b["id"] != e["id"]] + [e]
        (PUB / "index.json").write_text(json.dumps(ix, separators=(",", ":")), encoding="utf-8")
        print(f"published to {PUB}")
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for fn, obj in ((e["graph"], g), (e["rooms"], r), (e["walls"], w), (f"{args.code}_index_entry.json", e)):
            (args.out / fn).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        print(f"written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
