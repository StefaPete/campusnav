"""Phase 3a slice 2b - City West indoor web files: every building in BUILDINGS (its targets (a)-(d) met).

Reads each building's outputs (gis/plans/<dir>/<code>_plan.gpkg, <code>_graph.json, optional
<code>_outdoor_overlay.json) and writes data/campus/CITY_WEST/indoor/: index.json (buildings with levels and
outlines, bounds, search entries, file names), <code>_graph.json, <code>_outdoor_overlay.json, <code>_rooms.geojson
and <code>_walls.geojson (EPSG:4326). The app loads index.json and merges every building's graph into the City West
outdoor graph through its entrances. Publication (2026-12-09): plan-derived City West indoor data may be published;
never the PDFs, renders or plan-sheet coordinates. Tier-2 rooms (services, storage, plant, comms, risers, unnamed
voids) are generic blocks: no room id, name or label, category only, not searchable (also not in the graph's room
index, zones or edge_rooms).

    python -I scripts/plans/indoor_web.py
"""
import json
from pathlib import Path

import geopandas as gpd
import shapely

ROOT = Path(__file__).resolve().parents[2]
PLANS = ROOT / "gis" / "plans"
OUT = ROOT / "data" / "campus" / "CITY_WEST" / "indoor"
# (code, plan folder, name): order = merge order (Kaurna first: its node indices stay as before)
BUILDINGS = [("K", "kaurna", "Kaurna Building"), ("DP", "DP", "David Pank Building"),
             ("L", "L", "Liverpool Street Studios"), ("LB", "LB", "Lewis O'Brien Building"),
             ("JS", "JS", "Jeffrey Smart Building"), ("S", "S", "Sports Science Hub")]
# round 10 (2026-12-22): plan builds that replaced the preprocessed models; exported in place of their entry, or after all others
EXTRA = [("CC", "CC", "Child Care Centre"), ("GK", "GK", "Sir George Kingston"), ("H", "H", "Hawke Building"),
         ("HC", "HC", "Health and Medical Clinic"), ("HH", "HH", "Sir Hans Heysen"), ("LS", "LS", "60 Light Square"),
         ("N", "N", "Building N"), ("RR", "RR", "Rowland Rees")]
ROUND = 7


def app_category(row):
    """The app colour (js/app.js CATEGORY_COLOURS): the room's app_category (room_partition.room_class) for
    tier-1 rooms; tier-2 rooms (staff-only / service) in the storage or services colour."""
    if int(row.tier) == 2:
        return "storage" if row.app_category == "storage" else "services"
    return row.app_category


def geojson(gdf, props):
    gdf = gdf.to_crs(4326)
    g = gdf.geometry.values.copy()
    bad = ~shapely.is_valid(g)  # round 13: an invalid wall (RR) made set_precision fail; valid geometries untouched
    g[bad] = [shapely.union_all([q for q in shapely.get_parts(v) if q.geom_type in ("Polygon", "MultiPolygon")])
              for v in shapely.make_valid(g[bad])]  # its polygons only (no collection)
    gdf["geometry"] = shapely.set_precision(g, 10 ** -ROUND)
    return json.loads(gdf[props + ["geometry"]].to_json(drop_id=True))


def reachable(graph):
    """Nodes connected (any edge) to an entrance node."""
    adj = {}
    for a, b, *_ in graph["edges"]:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    seen, todo = set(graph["entrances"]), list(graph["entrances"])
    while todo:
        for m in adj.get(todo.pop(), []):
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return seen


def export(code, folder, name):
    src = PLANS / folder
    graph = json.loads((src / f"{code}_graph.json").read_text())
    rooms = gpd.read_file(src / f"{code}_plan.gpkg", layer="rooms")
    walls = gpd.read_file(src / f"{code}_plan.gpkg", layer="walls")
    outlines = gpd.read_file(src / f"{code}_plan.gpkg", layer="outlines")
    rooms = rooms[rooms.category != "outdoor"].copy()
    rooms["category"] = rooms.apply(app_category, axis=1)
    rooms["name"] = rooms["name"].fillna("")
    rooms["tier"] = rooms.tier.astype(int)
    hidden = set(rooms.loc[rooms.tier == 2, "room_id"])
    levels = {lv["level"]: lv for lv in graph["levels"]}
    outlines = outlines[outlines.level.isin(levels)].to_crs(4326)
    # tier 2: generic blocks (no id / name / label), not searchable, not in the graph's room index
    graph["rooms"] = {k: v for k, v in graph["rooms"].items() if k not in hidden}
    graph["edge_rooms"] = [None if r in hidden else r for r in graph.get("edge_rooms", [])]
    for z in graph.get("zones", []):
        z["rooms"] = [r for r in z["rooms"] if r not in hidden]
    for lk in graph.get("entrance_links", []):
        lk["rooms"] = [r for r in lk.get("rooms", []) if r not in hidden]
    rooms.loc[rooms.tier == 2, ["room_id", "name"]] = ""
    # search entries: labelled tier-1 rooms with a graph node, at their representative point
    # (a room no entrance reaches, e.g. an external ramp listed as an exception, is not offered)
    reach = reachable(graph)
    cut = sorted(k for k, v in graph["rooms"].items() if v not in reach)
    if cut:
        print(f"{code}: not searchable (no route from an entrance): {', '.join(cut)}")
    lab = rooms[(rooms.label_src != "none") & (rooms.tier == 1) & rooms.room_id.isin(graph["rooms"])
                & ~rooms.room_id.isin(cut)]
    pts = lab.geometry.representative_point().to_crs(4326)
    search = [{"id": r.room_id, "number": r.room_id, "name": r.name, "category": r.category, "level": int(r.level),
               "lon": round(p.x, ROUND), "lat": round(p.y, ROUND), "bldg": code, "tier": 1}
              for r, p in zip(lab.itertuples(), pts)]
    w, s, e, n = outlines.total_bounds
    entry = {"id": f"CITY_WEST_{code}", "code": code, "name": name, "topology_src": graph["topology_src"],
             "bounds": [[round(w, ROUND), round(s, ROUND)], [round(e, ROUND), round(n, ROUND)]],
             "levels": [{"level": int(o.level), "name": f"L{int(o.level)}",
                         "z_floor_m_ahd": levels[int(o.level)]["z_floor_m_ahd"],
                         "outline": shapely.geometry.mapping(shapely.set_precision(o.geometry, 10 ** -ROUND))}
                        for o in outlines.sort_values("level").itertuples()],
             "graph": f"{code}_graph.json", "rooms": f"{code}_rooms.geojson", "walls": f"{code}_walls.geojson",
             "search": search}
    (OUT / f"{code}_graph.json").write_text(json.dumps(graph, separators=(",", ":")))
    ov = src / f"{code}_outdoor_overlay.json"
    if ov.exists():
        o = json.loads(ov.read_text())
        o["source"] = "plan-derived (Building Records PDFs), schematic"
        (OUT / ov.name).write_text(json.dumps(o, separators=(",", ":")))
        entry["overlay"] = ov.name
    rooms["level"] = rooms.level.astype(int)
    (OUT / f"{code}_rooms.geojson").write_text(json.dumps(geojson(rooms, ["room_id", "level", "name", "category", "tier"]),
                                                          separators=(",", ":")))
    cfg = src / "config.yaml"
    if cfg.exists() and "approximate: true" in cfg.read_text(encoding="utf-8"):  # placement or access read with doubt (popup note)
        entry["approximate"] = True
    if cfg.exists() and "hatch_void: true" in cfg.read_text(encoding="utf-8"):
        walls, cut = hatch_void(walls)
        print(f"{code}: hatched block cut out of the walls ({cut} m2, rendered as a void)")
    walls["level"] = walls.level.astype(int)
    (OUT / f"{code}_walls.geojson").write_text(json.dumps(geojson(walls, ["level"]), separators=(",", ":")))
    print(f"{code}: {len(search)} search entries, {len(rooms)} rooms ({len(hidden)} tier 2 generic), "
          f"levels {sorted(levels)}, entrances {len(graph['entrances'])}")
    return entry


def hatch_void(walls, cell=4.0, density=0.3, min_area=300.0):
    """Hatched areas drawn as dense line work (e.g. stand seating at S) are not walls: the largest connected block of 4 m cells
    whose wall cover exceeds `density` (>= min_area m2) is cut out of the walls (rendered as a void, no wall fill). EPSG:7854."""
    import numpy as np
    w = walls.union_all()
    x0, y0, x1, y1 = w.bounds
    cells = [shapely.box(x, y, x + cell, y + cell) for x in np.arange(x0, x1, cell) for y in np.arange(y0, y1, cell)
             if w.intersection(shapely.box(x, y, x + cell, y + cell)).area / cell ** 2 > density]
    parts = [q for q in shapely.get_parts(shapely.union_all(cells)) if q.area >= min_area] if cells else []
    if not parts:
        return walls, 0.0
    block = shapely.union_all(parts).buffer(0.5)
    walls = walls.copy()
    walls["geometry"] = walls.geometry.difference(block)
    return walls[~walls.geometry.is_empty], round(block.area, 1)


def add_levels(was, pub, entry, kept):
    """round 13 (2026-12-22): a pinned building whose plan build has a new level (Kaurna L5). The published files stay as they
    are (pub: their text, read before the export; pinned levels unchanged); the new levels' nodes and edges, rooms, walls, search entries and outlines are added to them.
    Their connectors join the pinned nodes at the same position (exact match, else KeyError), the published overlay is kept."""
    load = lambda f: json.loads((OUT / f).read_text())
    g0, g1 = json.loads(pub["graph"]), load(entry["graph"])
    pos = {tuple(n): i for i, n in enumerate(g0["nodes"])}
    m = {}
    for i, n in enumerate(g1["nodes"]):
        if int(n[2]) not in kept:
            m[i] = len(g0["nodes"])
            g0["nodes"].append(n)
    for e, r in zip(g1["edges"], g1["edge_rooms"]):
        if e[0] in m or e[1] in m:
            g0["edges"].append([*(m[x] if x in m else pos[tuple(g1["nodes"][x])] for x in e[:2]), *e[2:]])
            g0["edge_rooms"].append(r)
    g0["levels"] += [lv for lv in g1["levels"] if lv["level"] not in kept]
    g0["connectors"].update({k: v for k, v in g1["connectors"].items() if k not in g0["connectors"]})
    g0["rooms"].update({k: m[v] for k, v in g1["rooms"].items() if v in m})
    (OUT / was["graph"]).write_text(json.dumps(g0, separators=(",", ":")))
    for k in ("rooms", "walls"):
        fc = json.loads(pub[k])
        fc["features"] += [f for f in load(entry[k])["features"] if f["properties"]["level"] not in kept]
        (OUT / was[k]).write_text(json.dumps(fc, separators=(",", ":")))
    if "overlay" in pub:
        (OUT / was["overlay"]).write_text(pub["overlay"])
    out = dict(was)
    out["levels"] = was["levels"] + [lv for lv in entry["levels"] if lv["level"] not in kept]
    out["search"] = was["search"] + [r for r in entry["search"] if r["level"] not in kept]
    if "labels" in entry:
        out["labels"] = was.get("labels", []) + [r for r in entry["labels"] if r["level"] not in kept]
    (x0, y0), (x1, y1) = was["bounds"]
    (a0, b0), (a1, b1) = entry["bounds"]
    out["bounds"] = [[min(x0, a0), min(y0, b0)], [max(x1, a1), max(y1, b1)]]
    print(f"{entry['code']}: pinned levels {sorted(kept)} kept, added {sorted(lv['level'] for lv in out['levels'] if lv['level'] not in kept)}")
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    keep = set()
    entries = []
    old = json.loads((OUT / "index.json").read_text()) if (OUT / "index.json").exists() else {"buildings": []}
    # every other published building (import_models.py exports, models or plan builds such as SA / CC) is kept (2026-12-18: was
    # topology_src == "models" only, which dropped SA and CC)
    models = [b for b in old["buildings"] if b.get("code") not in {c for c, _, _ in BUILDINGS}]
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from import_models import PINNED_LEVELS  # freeze (2026-12-18): a pinned building keeps its published files and entry
    for code, folder, name in BUILDINGS:
        was = next((b for b in old["buildings"] if b.get("code") == code), None)
        pins = set(PINNED_LEVELS.get(code, {}))
        built = PLANS / folder / f"{code}_plan.gpkg"
        new = set(gpd.read_file(built, layer="outlines").level.astype(int)) - pins if was is not None and built.exists() else set()
        if was is not None and {int(l["level"]) for l in was["levels"]} <= pins and new:
            pub = {k: (OUT / was[k]).read_text() for k in ("graph", "rooms", "walls", "overlay") if k in was}  # before the export
            entries.append(add_levels(was, pub, export(code, folder, name), pins))
        elif was is not None and {int(l["level"]) for l in was["levels"]} <= pins:
            entries.append(was)
            print(f"{code}: pinned, published files kept")
        else:
            entries.append(export(code, folder, name))
        keep |= {entries[-1][k] for k in ("graph", "rooms", "walls", "overlay") if k in entries[-1]}
    extra = {c: (c, f, n) for c, f, n in EXTRA}
    listed = {b.get("code") for b in models}
    for b in models + [{"code": c} for c in extra if c not in listed]:
        c = b["code"]
        pinned = "levels" in b and {int(l["level"]) for l in b["levels"]} <= set(PINNED_LEVELS.get(c, {}))
        if c in extra and not pinned:
            if (PLANS / extra[c][1] / f"{c}_plan.gpkg").exists():
                b = export(*extra[c])
            elif "levels" not in b:  # not built on this computer and not published
                continue
        entries.append(b)
        keep |= {b[k] for k in ("graph", "rooms", "walls", "overlay") if k in b}
    index = {"note": "plan-derived (Building Records PDFs), schematic: location and topology, not survey",
             "buildings": entries}
    (OUT / "index.json").write_text(json.dumps(index, separators=(",", ":")))
    for f in OUT.iterdir():  # files of buildings no longer listed
        if f.name != "index.json" and f.name not in keep:
            f.unlink()
    print(f"{OUT.relative_to(ROOT)}: {len(entries)} buildings")


if __name__ == "__main__":
    main()
