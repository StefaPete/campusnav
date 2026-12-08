"""Phase 3a slice 2a - Kaurna web files for the City West app (local only, gitignored).

Reads the slice 1 outputs in gis/plans/kaurna/ (K_plan.gpkg, K_graph.json, K_outdoor_overlay.json) and writes
data/campus/CITY_WEST/indoor/: index.json (building, levels with outlines, bounds, search entries, file names),
K_graph.json and K_outdoor_overlay.json (copies), K_rooms.geojson and K_walls.geojson (EPSG:4326). The app loads
index.json as an optional file and merges the graph into the City West outdoor graph at load; without these files
(as on GitHub Pages) City West stays outdoor only. Plan-derived: never commit or publish these files.

    python -I scripts/plans/kaurna_web.py
"""
import json
import re
import shutil
from pathlib import Path

import geopandas as gpd
import shapely

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "gis" / "plans" / "kaurna"
OUT = ROOT / "data" / "campus" / "CITY_WEST" / "indoor"
BUILDING = {"id": "CITY_WEST_K", "code": "K", "name": "Kaurna Building"}
# app room colours (js/app.js CATEGORY_COLOURS) from the printed names; display only
APP_CATEGORY = [(r"OFFICE", "office"), (r"STUDIO|SEMINAR|TEACHING", "teaching"), (r"MEETING", "meeting"),
                (r"^(MALE|FEMALE|ACCESS|CHANGE|WC|TOILET)", "toilet"),
                (r"KITCHEN|DINING|SERVERY|GREEN ROOM|LOUNGE", "amenity"), (r"STORE|ARCHIVE", "storage"),
                (r"CLNR|COMMS|UTILITY|SPRINKLER|SWITCH|SECURITY|A/L|RISER|ELEC|PLANT", "services")]
ROUND = 7


def app_category(row):
    if row.category in ("circulation", "stair", "lift", "unnamed"):
        return row.category
    if row.category == "shaft":
        return "services"
    name = row["name"] or ""
    return next((c for pat, c in APP_CATEGORY if re.search(pat, name)), "other")


def geojson(gdf, props):
    gdf = gdf.to_crs(4326)
    gdf["geometry"] = shapely.set_precision(gdf.geometry.values, 10 ** -ROUND)
    return json.loads(gdf[props + ["geometry"]].to_json(drop_id=True))


def main():
    graph = json.loads((SRC / "K_graph.json").read_text())
    rooms = gpd.read_file(SRC / "K_plan.gpkg", layer="rooms")
    walls = gpd.read_file(SRC / "K_plan.gpkg", layer="walls")
    outlines = gpd.read_file(SRC / "K_plan.gpkg", layer="outlines")
    rooms = rooms[rooms.category != "outdoor"].copy()
    rooms["category"] = rooms.apply(app_category, axis=1)
    rooms["name"] = rooms["name"].fillna("")
    levels = {lv["level"]: lv for lv in graph["levels"]}
    outlines = outlines[outlines.level.isin(levels)].to_crs(4326)

    # search entries: labelled rooms with a graph node, at their representative point
    lab = rooms[(rooms.label_src != "none") & rooms.room_id.isin(graph["rooms"])]
    pts = lab.geometry.representative_point().to_crs(4326)
    search = [{"id": r.room_id, "number": r.room_id, "name": r.name, "category": r.category, "level": int(r.level),
               "lon": round(p.x, ROUND), "lat": round(p.y, ROUND), "bldg": BUILDING["code"]}
              for r, p in zip(lab.itertuples(), pts)]
    w, s, e, n = outlines.total_bounds
    index = {"note": "plan-derived (Building Records PDFs): local only, never published",
             "buildings": [{**BUILDING, "topology_src": graph["topology_src"],
                            "bounds": [[round(w, ROUND), round(s, ROUND)], [round(e, ROUND), round(n, ROUND)]],
                            "levels": [{"level": int(o.level), "name": f"L{int(o.level)}",
                                        "z_floor_m_ahd": levels[int(o.level)]["z_floor_m_ahd"],
                                        "outline": shapely.geometry.mapping(shapely.set_precision(o.geometry, 10 ** -ROUND))}
                                       for o in outlines.sort_values("level").itertuples()],
                            "graph": "K_graph.json", "overlay": "K_outdoor_overlay.json",
                            "rooms": "K_rooms.geojson", "walls": "K_walls.geojson", "search": search}]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.json").write_text(json.dumps(index, separators=(",", ":")))
    for f in ("K_graph.json", "K_outdoor_overlay.json"):
        shutil.copyfile(SRC / f, OUT / f)
    rooms["level"] = rooms.level.astype(int)
    (OUT / "K_rooms.geojson").write_text(json.dumps(geojson(rooms, ["room_id", "level", "name", "category"]),
                                                    separators=(",", ":")))
    walls["level"] = walls.level.astype(int)
    (OUT / "K_walls.geojson").write_text(json.dumps(geojson(walls, ["level"]), separators=(",", ":")))
    print(f"{OUT.relative_to(ROOT)}: {len(search)} search entries, {len(rooms)} rooms, "
          f"levels {sorted(levels)}, entrances {len(graph['entrances'])}")


if __name__ == "__main__":
    main()
