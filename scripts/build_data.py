"""Build campusnav data from the P Building GeoPackage.

  python scripts/build_data.py --candidates
      Write door/opening/entrance candidates (doors_review) and stair/lift
      connectors (connectors) to gis/edits.gpkg for human review in QGIS.
      Runs once: refuses to touch an existing edits.gpkg.

  python scripts/build_data.py
      Build the routing graph from the reviewed gis/edits.gpkg, run QA checks
      (gis/qa_report.md) and export the web files to data/. Exit code 1 if a
      QA check fails.

Paths come from config.yaml (relative to the repo root). Processing is in
EPSG:7854, web files are EPSG:4326.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely
import yaml
from pyproj import Transformer
from shapely.geometry import mapping
from shapely.geometry.polygon import orient
from shapely.ops import nearest_points

ROOT = Path(__file__).resolve().parent.parent
WORK_CRS = "EPSG:7854"
WEB_CRS = "EPSG:4326"

CLUSTER_GAP = 0.15   # m; door linework within 2x this joins one cluster
ROOM_SNAP = 0.1      # m; rooms this close to door linework can be its sides
SIDE_MARGIN = 0.2    # m; 3rd room this much nearer than the 2nd -> ambiguous
ENTRANCE_SNAP = 1.0  # m; single-room doors this close to the outline are entrances
SEAM_TOL = 0.05      # m; rooms this close share a seam (no wall between)
BARRIER_TOL = 0.05   # m; seam parts this close to wall/door linework are closed
MIN_OPENING = 0.8    # m; shortest open seam kept as an opening

# Vertical connector rooms (AGENTS.md building facts); LIFT PLANT P1-01 excluded.
CONNECTORS = {
    "P1-02": ("lift", "lift"),
    "P1-81": ("stair_west", "stair"),
    "P1-80": ("stair_east", "stair"),
    "P2-45": ("stair_central", "stair"),
    "P3-01": ("stair_central", "stair"),
}
# L2 stops with no labelled room: proposed at the L1 connector position.
PROPOSED_L2 = ["P1-02", "P1-81", "P1-80"]

WALK_SPEED = 1.2              # m/s
SHRINK = 0.3                  # m; walkable area = room polygon shrunk by this
STAIR_S = 15                  # s per floor
LIFT_S, LIFT_FLOOR_S = 30, 10  # s per ride + s per floor
ATTACH_MAX = 3.0              # m; connector stop without room_id joins the nearest open space within this
THROUGH_FACTOR = 3.0          # search-cost factor for walking inside non-circulation rooms
OPEN_CATEGORIES = {"circulation", "stair", "lift", "external", "unnamed"}
WALL_HALF_WIDTH = 0.04        # m; wall lines become 8 cm wide polygons in walls.geojson
FIXTURE_ROOMS =["L1-P1-10", "L2-P2-28", "L1-P1-52", "L3-P3-03", "L1-P1-14", "L2-P2-41"]


def load_config():
    cfg_path = ROOT / "config.yaml"
    if not cfg_path.exists():
        sys.exit("config.yaml missing: copy config.example.yaml")
    cfg = yaml.safe_load(cfg_path.read_text())
    return {k: ROOT / v for k, v in {**cfg["inputs"], **cfg["outputs"]}.items()}


def read(gpkg, layer):
    gdf = gpd.read_file(gpkg, layer=layer)
    assert gdf.crs.to_string() == WORK_CRS, f"{layer}: unexpected CRS {gdf.crs}"
    return gdf


def room_refs(rooms):
    """room_id, or a stable placeholder for unnamed spaces."""
    fallback = "L" + rooms["level"].astype(str) + "-space" + rooms.index.astype(str)
    return rooms["room_id"].fillna(fallback)


def door_candidates(doors, rooms, outline):
    """One candidate per cluster of door linework, with the rooms on each side.

    Sides are rooms touched by the linework, ranked by distance to the cluster
    centre (the swing sits in one side, the other is across the wall)."""
    blobs = shapely.get_parts(shapely.union_all(doors.buffer(CLUSTER_GAP).values))
    blobs = gpd.GeoDataFrame(geometry=blobs, crs=doors.crs)
    hit = gpd.sjoin(doors[["geometry"]], blobs, predicate="intersects")
    rows = []
    for _, members in hit.groupby("index_right"):
        lines = shapely.union_all(doors.geometry.loc[members.index].values)
        centre = lines.convex_hull.centroid
        touched = rooms[rooms.distance(lines) <= ROOM_SNAP]
        near = touched.distance(centre).sort_values()
        refs = rooms.loc[near.index, "ref"].tolist()
        rect = shapely.get_coordinates(lines.minimum_rotated_rectangle)
        size = np.hypot(*np.diff(rect, axis=0).T).max()
        kind, note = "door", ""
        if len(refs) == 1:
            if lines.distance(outline.boundary) <= ENTRANCE_SNAP:
                kind = "entrance"
            else:
                note = "one side only"
        elif not refs:
            note = "no room within snap"
        elif len(refs) > 2 and near.iloc[2] - near.iloc[1] < SIDE_MARGIN:
            note = "ambiguous sides: " + ", ".join(refs)
        if size > 4.0:
            note = (note + "; " if note else "") + "large cluster, may merge doors"
        rows.append(dict(kind=kind, room_a=refs[0] if refs else None,
                         room_b=refs[1] if len(refs) > 1 else None,
                         n_rooms=len(refs), width_m=round(float(size), 2),
                         n_parts=len(members), note=note,
                         geometry=centre))
    return rows


def opening_candidates(rooms, barriers):
    """Open seams: near-touching room boundaries with no wall or door on them."""
    rows = []
    closed = shapely.union_all(barriers.buffer(BARRIER_TOL).values)
    pairs = gpd.sjoin(rooms[["geometry"]], rooms[["geometry"]], predicate="dwithin",
                      distance=SEAM_TOL)
    pairs = pairs[pairs.index < pairs["index_right"]]
    for a, b in zip(pairs.index, pairs["index_right"]):
        seam = rooms.geometry[a].boundary.intersection(rooms.geometry[b].buffer(SEAM_TOL))
        open_part = shapely.line_merge(shapely.union_all([seam.difference(closed)]))
        for part in shapely.get_parts(open_part):
            if part.length >= MIN_OPENING:
                rows.append(dict(kind="opening", room_a=rooms.at[a, "ref"],
                                 room_b=rooms.at[b, "ref"], n_rooms=2,
                                 width_m=round(part.length, 2), n_parts=0, note="",
                                 geometry=part.interpolate(0.5, normalized=True)))
    return rows


def connector_candidates(vc, rooms):
    vc = vc[vc["number"].isin(CONNECTORS)]
    rows = []
    for _, c in vc.iterrows():
        conn_id, kind = CONNECTORS[c["number"]]
        rows.append(dict(conn_id=conn_id, kind=kind, level=int(c["level"]),
                         room_id=c["room_id"], source="vertical_connectors",
                         status="auto", note="", geometry=c.geometry))
    for number in PROPOSED_L2:
        c = vc[vc["number"] == number].iloc[0]
        conn_id, kind = CONNECTORS[number]
        l2 = rooms[(rooms["level"] == 2) & rooms.contains(c.geometry)]
        inside = l2["ref"].iloc[0] if len(l2) else None
        note = f"L2 stop above {number}; " + (f"inside {inside}" if inside else "not inside any L2 room")
        rows.append(dict(conn_id=conn_id, kind=kind, level=2, room_id=inside,
                         source="proposed", status="proposed", note=note, geometry=c.geometry))
    return gpd.GeoDataFrame(rows, crs=vc.crs)


def candidates(cfg):
    out = cfg["edits_gpkg"]
    if out.exists():
        sys.exit(f"{out} exists; it is human-edited and is never overwritten")
    src = cfg["indoor_gpkg"]
    rooms = read(src, "rooms")
    rooms["ref"] = room_refs(rooms)
    walls = read(src, "walls")
    doors = read(src, "doors_linework")
    outlines = read(src, "floor_outlines")

    rows = []
    for level, lv_rooms in rooms.groupby("level"):
        lv_doors = doors[doors["level"] == level]
        outline = outlines.geometry[outlines["level"] == level].iloc[0]
        barriers = pd.concat([walls[walls["level"] == level].geometry, lv_doors.geometry])
        for r in door_candidates(lv_doors, lv_rooms, outline) + opening_candidates(lv_rooms, barriers):
            rows.append(dict(level=int(level), **r))
    review = gpd.GeoDataFrame(rows, crs=WORK_CRS)
    review = review.sort_values(["level", "kind"], kind="stable").reset_index(drop=True)
    prefix = review["kind"].map({"door": "D", "entrance": "E", "opening": "O"})
    review.insert(0, "cand_id", "L" + review["level"].astype(str) + "-" + prefix
                  + (review.groupby(["level", "kind"]).cumcount() + 1).map("{:03d}".format))
    review["status"] = "auto"

    conns = connector_candidates(read(src, "vertical_connectors"), rooms)

    review.to_file(out, layer="doors_review", driver="GPKG")
    conns.to_file(out, layer="connectors", driver="GPKG", mode="a")

    print(f"wrote {out}")
    counts = review.groupby(["level", "kind"]).size().unstack(fill_value=0)
    counts["connectors"] = conns.groupby("level").size()
    print(counts.fillna(0).astype(int).to_string())
    flagged = review[review["note"] != ""]
    print(f"\nflagged for review: {len(flagged)}")
    print(flagged.groupby(["level", flagged["note"].str.split(";|:").str[0]]).size().to_string())
    print("\nconnectors:")
    print(conns.drop(columns="geometry").to_string(index=False))


class Graph:
    """Nodes (x, y, level) in EPSG:7854 and an undirected edge table
    (source, target, cost, seconds, kind); cost is what the router minimises."""

    def __init__(self):
        self.nodes, self.edges = [], []

    def node(self, p, level):
        self.nodes.append((p.x, p.y, int(level)))
        return len(self.nodes) - 1

    def edge(self, a, b, seconds, kind, factor=1.0):
        self.edges.append((a, b, round(seconds * factor, 2), round(seconds, 2), kind))


def reflex_vertices(area):
    """Concave corners of the walkable area: the turning points of shortest paths."""
    pts = []
    for part in shapely.get_parts(area):
        part = orient(part, 1.0)  # walkable side on the left of every ring
        for ring in [part.exterior, *part.interiors]:
            c = np.asarray(ring.coords)[:-1]
            prev, nxt = np.roll(c, 1, axis=0), np.roll(c, -1, axis=0)
            cross = (c[:, 0] - prev[:, 0]) * (nxt[:, 1] - c[:, 1]) - (c[:, 1] - prev[:, 1]) * (nxt[:, 0] - c[:, 0])
            pts.extend(shapely.points(c[cross < -1e-9]))
    return pts


def room_graph(g, room, anchors, factor):
    """Visibility graph inside one room's walkable area (polygon shrunk by
    SHRINK). anchors are (node, point) pairs (doors, connectors) to join it.
    Returns the room's centre node, the route start/end for the room."""
    level = room["level"]
    area = room.geometry.simplify(0.05).buffer(-SHRINK, join_style="mitre")
    if area.is_empty:  # too narrow to shrink: everything meets at one point
        c = room.geometry.point_on_surface()
        centre = g.node(c, level)
        for n, p in anchors:
            g.edge(n, centre, p.distance(c) / WALK_SPEED, "walk", factor)
        return centre
    inside = area.buffer(0.01)
    shapely.prepare(inside)
    c = area.point_on_surface()
    vis = [(g.node(c, level), c)]
    for n, p in anchors:
        if inside.covers(p):
            vis.append((n, p))
        else:  # door in the wall gap: step to the nearest walkable point
            q = nearest_points(area, p)[0]
            portal = g.node(q, level)
            g.edge(n, portal, p.distance(q) / WALK_SPEED, "walk", factor)
            vis.append((portal, q))
    vis += [(g.node(p, level), p) for p in reflex_vertices(area)]
    if len(vis) > 1:
        xy = np.array([[p.x, p.y] for _, p in vis])
        i, j = np.triu_indices(len(vis), 1)
        segs = shapely.linestrings(np.stack([xy[i], xy[j]], axis=1))
        ok = shapely.covers(inside, segs)
        for a, b, s in zip(i[ok], j[ok], segs[ok]):
            g.edge(vis[a][0], vis[b][0], s.length / WALK_SPEED, "walk", factor)
    return vis[0][0]


def read_edits(path):
    doors, conns = read(path, "doors_review"), read(path, "connectors")
    pending = doors[(doors["note"].fillna("") != "") & (doors["status"] == "auto")]
    if len(pending):
        sys.exit("flagged doors_review rows still status=auto (set ok, edit or reject): "
                 + ", ".join(pending["cand_id"]))
    return doors[doors["status"] != "reject"], conns[conns["status"] != "reject"], int((doors["status"] == "reject").sum())


def components(n, edges, skip=()):
    """Connected-component label per node (union-find), ignoring edge kinds in skip."""
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b, _, _, kind in edges:
        if kind not in skip:
            parent[find(a)] = find(b)
    return [find(i) for i in range(n)]


def build(cfg):
    src = cfg["indoor_gpkg"]
    rooms = read(src, "rooms").set_index("room_id", drop=False)
    doors, conns, n_rejected = read_edits(cfg["edits_gpkg"])
    fails, g = [], Graph()
    anchors = {rid: [] for rid in rooms.index}

    door_nodes, entrances = [], []
    for d in doors.itertuples():
        n = g.node(d.geometry, d.level)
        door_nodes.append(n)
        if d.kind == "entrance":
            entrances.append(n)
        for rid in (d.room_a, d.room_b):
            if isinstance(rid, str) and rid:
                if rid in anchors:
                    anchors[rid].append((n, d.geometry))
                else:
                    fails.append(f"{d.cand_id}: unknown room {rid}")

    attachments, stops = [], {}
    open_rooms = rooms[rooms["category"].isin(OPEN_CATEGORIES)]
    for c in conns.itertuples():
        rid, how = c.room_id, "room_id in edits.gpkg"
        if not (isinstance(rid, str) and rid):
            near = open_rooms[open_rooms["level"] == c.level].distance(c.geometry)
            rid, how = (near.idxmin(), "auto: nearest open space") if len(near) and near.min() <= ATTACH_MAX \
                else (None, f"none within {ATTACH_MAX:g} m")
        n = g.node(c.geometry, c.level)
        dist = rooms.geometry[rid].distance(c.geometry) if rid in rooms.index else None
        attachments.append((c.conn_id, c.level, rid, rooms["name"].get(rid, ""), how, dist))
        if rid in anchors and dist <= ATTACH_MAX:
            anchors[rid].append((n, c.geometry))
        else:
            fails.append(f"connector {c.conn_id} L{c.level}: not attached ({how})")
        stops.setdefault(c.conn_id, []).append((int(c.level), n, c.kind))
    conn_kinds = {}
    for conn_id, s in stops.items():
        s.sort()
        conn_kinds[conn_id] = s[0][2]
        if len(s) < 2:
            fails.append(f"connector {conn_id}: only one level")
        for (l1, a, kind), (l2, b, _) in zip(s, s[1:]):
            floors = l2 - l1
            g.edge(a, b, STAIR_S * floors if kind == "stair" else LIFT_S + LIFT_FLOOR_S * floors, conn_id)

    centres = {}
    for rid, room in rooms.iterrows():
        factor = 1.0 if room["category"] in OPEN_CATEGORIES else THROUGH_FACTOR
        centres[rid] = room_graph(g, room, anchors[rid], factor)

    qa = qa_checks(rooms, doors, conns, n_rejected, g, centres, conn_kinds, stops, attachments, fails)
    cfg["qa_report"].write_text(qa["report"], encoding="utf-8")
    export(cfg, src, rooms, doors, g, centres, entrances, conn_kinds)
    print(qa["summary"])
    print(f"wrote {cfg['qa_report'].name} and data/: levels.json search.json rooms.geojson "
          "walls.geojson doors.geojson graph.json")
    if qa["failed"]:
        sys.exit("QA failed: see gis/qa_report.md")


def qa_checks(rooms, doors, conns, n_rejected, g, centres, conn_kinds, stops, attachments, fails):
    numbered = rooms[rooms["number"].notna()]
    comp = components(len(g.nodes), g.edges)
    main = Counter(comp[centres[r]] for r in numbered.index).most_common(1)[0][0]
    cut = [r for r in numbered.index if comp[centres[r]] != main]
    if cut:
        fails.append(f"{len(cut)} numbered rooms not connected (standard): " + ", ".join(cut))
    unnamed = [f"{r} ({'connected' if comp[centres[r]] == main else 'not connected'})"
               for r in rooms.index[rooms["number"].isna()]]

    stairs = {k for k, v in conn_kinds.items() if v == "stair"}
    sf = components(len(g.nodes), g.edges, skip=stairs)
    lift_room = rooms.index[rooms["number"] == "P1-02"][0]
    reach = numbered.index.to_series().map(lambda r: sf[centres[r]] == sf[centres[lift_room]])
    step_free = reach.groupby(numbered["level"]).agg(["sum", "size"])
    if step_free.loc[3, "sum"] > 0:
        fails.append("L3 rooms reachable step-free, but the lift serves L1-L2 only")
    if step_free.loc[2, "sum"] == 0:
        fails.append("lift does not connect L1 and L2 step-free")
    lift_levels = sorted(l for l, _, _ in stops.get("lift", []))
    if lift_levels != [1, 2]:
        fails.append(f"lift serves levels {lift_levels}, expected [1, 2]")
    missing_fixtures = [r for r in FIXTURE_ROOMS if r not in centres]
    if missing_fixtures:
        fails.append("fixture rooms missing: " + ", ".join(missing_fixtures))

    kinds = Counter(e[4] for e in g.edges)
    used = doors.groupby(["level", "kind"]).size().unstack(fill_value=0)
    lines = [
        "# QA report - campusnav build", "",
        f"Result: **{'FAIL' if fails else 'PASS'}**", "",
        "## Failures", "", *([f"- {f}" for f in fails] or ["- none"]), "",
        "## Connectivity (standard profile)", "",
        f"- Numbered rooms: {len(numbered)}; connected: {len(numbered) - len(cut)}.",
        f"- Unnamed spaces: {', '.join(unnamed) or 'none'}.", "",
        "## Step-free (no stairs) reachability from the L1 lift room P1-02", "",
        "| Level | Reachable | Numbered rooms |", "|---|---|---|",
        *[f"| L{lv} | {int(r['sum'])} | {int(r['size'])} |" for lv, r in step_free.iterrows()],
        "", "Expected: all of L1 and L2, none of L3 (lift P1-02 serves L1-L2 only).", "",
        "## Connector attachments", "",
        "| Connector | Level | Room | Name | Attached by | Distance to room (m) |", "|---|---|---|---|---|---|",
        *[f"| {c} | L{lv} | {r} | {nm} | {how} | {'' if d is None else f'{d:.2f}'} |"
          for c, lv, r, nm, how, d in attachments], "",
        "## Graph", "",
        f"- Nodes: {len(g.nodes)}; edges: {len(g.edges)} ("
        + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) + ").",
        f"- doors_review rows used: {len(doors)}; rejected: {n_rejected}; connectors used: {len(conns)}.", "",
        "| Level | " + " | ".join(used.columns) + " |", "|---" * (len(used.columns) + 1) + "|",
        *[f"| L{lv} | " + " | ".join(str(v) for v in row) + " |" for lv, row in used.iterrows()], "",
        "## Known exceptions (not failures)", "",
        "- rooms has 185 polygons = 183 numbered rooms + 2 unnamed spaces (L2, L3);"
        " room_labels has 184 points = the 183 numbered rooms + P3-E02 Observation"
        " Platform, which has no boundary and is not routable.",
        "- P2-34 is two polygons (L2-P2-34_1 STAFF ROOM, L2-P2-34_2 KITCHENETTE);"
        " rooms are keyed by room_id.",
        "- Door and connector topology comes from an automated demo review, not a survey.", "",
    ]
    summary = (f"QA {'FAIL' if fails else 'PASS'}: {len(numbered) - len(cut)}/{len(numbered)} numbered rooms connected; "
               f"step-free L1 {int(step_free.loc[1, 'sum'])}/{int(step_free.loc[1, 'size'])}, "
               f"L2 {int(step_free.loc[2, 'sum'])}/{int(step_free.loc[2, 'size'])}, "
               f"L3 {int(step_free.loc[3, 'sum'])}/{int(step_free.loc[3, 'size'])}; "
               f"{len(g.nodes)} nodes, {len(g.edges)} edges")
    return {"failed": bool(fails), "report": "\n".join(lines), "summary": summary}


def polygon_parts(geom):
    """Non-empty Polygons inside any (Multi)Polygon or GeometryCollection."""
    parts = []
    for p in shapely.get_parts(geom):
        if p.geom_type == "Polygon" and not p.is_empty:
            parts.append(p)
        elif p.geom_type in ("MultiPolygon", "GeometryCollection"):
            parts += polygon_parts(p)
    return parts


def write_json(path, obj):
    path.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")


def export(cfg, src, rooms, doors, g, centres, entrances, conn_kinds):
    out = cfg["data_dir"]
    out.mkdir(exist_ok=True)
    # Not RFC7946 mode: GDAL's RFC7946 writer turns some many-holed wall polygons
    # into GeometryCollections, which MapLibre does not draw.
    geojson = dict(driver="GeoJSON", layer_options={"COORDINATE_PRECISION": 7})

    xyz = np.array(g.nodes)
    lon, lat = Transformer.from_crs(WORK_CRS, WEB_CRS, always_xy=True).transform(xyz[:, 0], xyz[:, 1])
    nodes = [[round(float(a), 7), round(float(b), 7), int(lv)] for a, b, lv in zip(lon, lat, xyz[:, 2])]
    # A* lower bound: fastest horizontal progress per second of any edge (walking or connectors).
    speed = WALK_SPEED
    for a, b, _, seconds, kind in g.edges:
        if kind != "walk" and seconds > 0:
            speed = max(speed, float(np.hypot(*(xyz[a, :2] - xyz[b, :2]))) / seconds)
    write_json(out / "graph.json", {
        "crs": WEB_CRS, "walk_speed": WALK_SPEED, "heuristic_speed": round(speed * 1.01, 3),
        "node_fields": ["lon", "lat", "level"], "nodes": nodes,
        "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": g.edges,
        "connectors": conn_kinds, "rooms": centres, "entrances": entrances,
    })

    numbered = rooms[rooms["number"].notna()].sort_values("number")
    write_json(out / "search.json", [
        {"id": r.room_id, "number": r.number, "name": r.name if isinstance(r.name, str) else "",
         "category": r.category, "level": int(r.level),
         "lon": nodes[centres[r.room_id]][0], "lat": nodes[centres[r.room_id]][1]}
        for r in numbered.itertuples()])

    levels = pyogrio.read_dataframe(src, layer="levels")
    outlines = read(src, "floor_outlines").to_crs(WEB_CRS).set_index("level")
    round7 = lambda geom: shapely.transform(geom, lambda c: c.round(7))
    write_json(out / "levels.json", {
        "bounds": [round(v, 7) for v in outlines.total_bounds],
        "levels": [{"level": int(lv.level), "name": lv.level_name, "z_floor": float(lv.z_floor),
                    "storey_height": float(lv.storey_height),
                    "outline": mapping(round7(outlines.geometry[lv.level]))}
                   for lv in levels.itertuples()]})

    cols = ["room_id", "level", "number", "name", "category", "area_m2", "z_floor", "z_ceiling", "geometry"]
    rooms[cols].reset_index(drop=True).to_crs(WEB_CRS).to_file(out / "rooms.geojson", **geojson)
    # Wall linework as thin polygons, merged per level, so the web map can extrude them.
    walls = read(src, "walls")
    walls["geometry"] = walls.buffer(WALL_HALF_WIDTH, cap_style="flat")
    walls = walls[["level", "geometry"]].dissolve("level")
    walls["geometry"] = walls.simplify(0.02)
    walls = gpd.GeoDataFrame(  # keep polygon parts only: web renderers drop GeometryCollections
        [(lv, p) for lv, g in walls.geometry.items() for p in polygon_parts(g)],
        columns=["level", "geometry"], crs=walls.crs)
    walls.to_crs(WEB_CRS).to_file(out / "walls.geojson", **geojson)
    doors[["cand_id", "level", "kind", "room_a", "room_b", "geometry"]].to_crs(WEB_CRS).to_file(
        out / "doors.geojson", **geojson)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--candidates", action="store_true", help="write gis/edits.gpkg for review (once)")
    args = p.parse_args()
    cfg = load_config()
    if args.candidates:
        candidates(cfg)
    else:
        build(cfg)


if __name__ == "__main__":
    main()
