"""City West: OSM_CW.gpkg building footprints as background buildings + a wider campus extent (PLAN.md, 2026-12-14).

Reads data/OSM_CW.gpkg (layer multipolygons, building = *). A footprint is skipped when an existing City West footprint
covers more than half of it (the existing attributes win); smaller overlaps are clipped off the new polygon. Added to
data/campus/CITY_WEST/buildings_public.geojson (ODbL) and, if present locally, buildings.geojson. campuses.json
CITY_WEST bbox (centre limit, outdoor graph area) is widened so that feature fid 747 (+ margin) is inside; aoi_bbox
(min zoom) is unchanged. Then the outdoor graph is rebuilt for the new bbox (Overpass, cached in the work dir).
Usage: python scripts/app/add_osm_cw.py [--no-outdoor]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "footprints")]
from build_app_data import load, scratch  # noqa: E402

ROOT = HERE.parents[1]
CID = "CITY_WEST"
KEY_FID, MARGIN_DEG = 747, 0.0015


def remap_overlay(graph_path, ov_path):
    """The Kaurna overlay joins refer to outdoor edges by index; the rebuilt graph renumbers them: re-point each join
    to the edge nearest its join point (same geometry, so the same edge)."""
    if not ov_path.exists():
        return
    import numpy as np
    from shapely.geometry import LineString, Point
    g = json.loads(graph_path.read_text(encoding="utf-8"))
    ov = json.loads(ov_path.read_text(encoding="utf-8"))
    lines = [LineString([(x, y) for x, y, *_ in ge]) for ge in g["geom"]]
    for j in ov["joins"]:
        pt = Point(j["lon"], j["lat"])
        d = np.array([ln.distance(pt) for ln in lines])
        k = int(d.argmin())
        assert d[k] < 2e-6, (j, d[k])  # ~0.2 m: the join point lies on its edge
        j["walk_edge"] = k
    ov_path.write_text(json.dumps(ov, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-outdoor", action="store_true")
    ap.add_argument("--basemap", action="store_true", help="re-extract data/basemap/*.pmtiles for the widened bbox (network)")
    a = ap.parse_args()
    cfg = load()
    storey = cfg["buildings"]["storey_height_m"]
    src = gpd.read_file(ROOT / "data" / "OSM_CW.gpkg", layer="multipolygons", fid_as_index=True)
    src = src[src["building"].notna()]
    key = src.loc[KEY_FID]
    cdir = ROOT / "data" / "campus" / CID
    pub = gpd.read_file(cdir / "buildings_public.geojson").to_crs(7854)
    new = src.to_crs(7854)
    have = set(pub["src_id"])
    rows, skipped = [], 0
    for fid, r in new.iterrows():
        sid = f"OSM:way/{r['osm_way_id']}"
        g = r.geometry
        if sid in have or g.area < 4:
            skipped += 1
            continue
        near = pub[pub.intersects(g)]
        if len(near) and near.intersection(g).area.sum() > 0.5 * g.area:
            skipped += 1
            continue
        if len(near):
            g = g.difference(near.union_all())
            if g.is_empty or g.area < 4:
                skipped += 1
                continue
        tags = dict(x.split('"=>"') for x in (r["other_tags"] or "").strip('"').split('","') if '"=>"' in x)
        lv = tags.get("building:levels")
        fl = float(lv) if lv and lv.replace(".", "", 1).isdigit() else None
        name = r["name"] if isinstance(r["name"], str) else ""
        ex = round(fl * storey, 1) if fl else round(cfg["buildings"]["default_floors"] * storey, 1)
        rows.append({"src_id": sid, "geom_src": "OSM", "osm_name": name, "floors": fl,
                     "floors_src": "osm_levels" if fl else "", "height_m": None, "height_src": "",
                     "ground_m": None, "ground_src": "", "has_indoor": None, "extrude_m": ex,
                     "extrude_src": "floors" if fl else "default", "geometry": g})
    add = gpd.GeoDataFrame(rows, columns=[*pub.columns], geometry="geometry", crs=7854).to_crs(4326)
    print(f"{len(add)} OSM_CW footprints added, {skipped} skipped (already present / mostly covered)")

    def merge(path, make):
        if not path.exists():
            return
        cur = gpd.read_file(path)
        cur = cur.astype({c: "object" for c in cur.columns if c != "geometry"})
        out = pd.concat([cur, make(cur)], ignore_index=True)
        path.write_text(gpd.GeoDataFrame(out, geometry="geometry", crs=4326).to_json(drop_id=True, na="null"),
                        encoding="utf-8")
        print(f"{path.name}: {len(cur)} -> {len(out)}")

    merge(cdir / "buildings_public.geojson", lambda cur: add)

    def full(cur):  # buildings.geojson (local): plan attributes for the new background buildings
        f = add.copy()
        f["bldg_uid"] = [f"{CID}_{s.replace(':', '_').replace('/', '_').upper()}" for s in f["src_id"]]
        f["campus"], f["bldg_no"], f["bldg_name"] = cfg["names"][CID], "", f["osm_name"]
        f["name_src"] = "osm_background"
        f["status"], f["zone"], f["au_building"] = "osm_background", "buffer", 0.0
        f["dem_cover"] = None
        return f[[c for c in cur.columns if c in f.columns]]

    merge(cdir / "buildings.geojson", full)

    cj = ROOT / "data" / "campuses.json"
    d = json.loads(cj.read_text(encoding="utf-8"))
    c = next(x for x in d["campuses"] if x["id"] == CID)
    kw, ks, ke, kn = key.geometry.bounds
    w, s, e, n = c["bbox"]
    c["bbox"] = [round(min(w, kw - MARGIN_DEG), 5), round(min(s, ks - MARGIN_DEG), 5),
                 round(max(e, ke + MARGIN_DEG), 5), round(max(n, kn + MARGIN_DEG), 5)]
    cj.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print("bbox", [w, s, e, n], "->", c["bbox"])

    if a.basemap:  # reachable view (build_app_data.basemap) from the widened City West centre-limit box
        import shapely
        from build_app_data import basemap, regions
        R = regions(cfg)
        wide = gpd.GeoSeries([shapely.geometry.box(*c["bbox"])], crs=4326).to_crs(7854).iloc[0]
        i = R.index[R.campus_id == CID][0]
        R.loc[i, "geometry"] = R.geometry[i].union(wide).envelope
        basemap(cfg, R)

    if not a.no_outdoor:
        from build_outdoor import build
        summ = {}
        # keep the existing area stable (Kaurna overlay joins, routes): elements of the earlier Overpass fetch win,
        # the new fetch only adds ways and entrance nodes that are not in it
        work = scratch(cfg)
        old, cur = work / f"{CID}_osm_paths.old.json", work / f"{CID}_osm_paths.json"
        if old.exists() and cur.exists():
            o, n_ = json.loads(old.read_text(encoding="utf-8")), json.loads(cur.read_text(encoding="utf-8"))
            have_ = {(x["type"], x["id"]) for x in o["elements"]}
            o["elements"] += [x for x in n_["elements"] if (x["type"], x["id"]) not in have_]
            cur.write_text(json.dumps(o), encoding="utf-8")
        build(cfg, CID, c["bbox"], cfg["data_dir"], scratch(cfg), [], summ)
        remap_overlay(cdir / "outdoor_graph.json", cdir / "indoor" / "K_outdoor_overlay.json")
        print("outdoor", {k: summ[k] for k in ("nodes", "edges", "components", "largest_share") if k in summ})


if __name__ == "__main__":
    main()
