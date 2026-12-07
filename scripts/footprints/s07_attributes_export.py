"""Step 07 - attributes (campus, building no., name, floors) + export deliverables.

Sources, in priority order
  bldg_no     PDF code label(s) inside the footprint
  bldg_name   lookup/<ID>_building_lookup.csv (hand-checked)  > PDF legend  > PDF text inside footprint
  floors      lookup floors_override > OSM building:levels (step 05, best overlap) > 3D model storeys
              > round(3D model height / storey_height_m) > round(MS height / storey_height_m)
              floors_src: lookup_override | osm_levels | citymodel_storeys | est_citymodel_height | est_ms_height
              (the 3D model step s05_citymodel is set aside in Phase 2, so its sources stay empty)
  height_m    3D model (measuredHeight or zmax-zmin) > MS estimated height
  au_building university building per the campus map fill colour (null = not on the map)
Deliverables (out_dir):
  <ID>_buildings.gpkg       layers buildings, aoi_boundary, aoi_buffer, qa_removed, qa_pdf_georef
  AU_campus_buildings.gpkg  all campuses (layer buildings)
  paths.web_geojson         WGS84 GeoJSON of all campuses for the MapLibre app (WEB_COLS only)
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd

from fpcommon import aoi_path, campuses, cli, log, wd, run

COLS = ["campus_id", "campus", "bldg_no", "bldg_name", "au_building", "floors", "floors_src", "height_m", "height_src",
        "zone", "status", "geom_src", "match_iou", "hausdorff_m", "ms_conf", "georef_rmse_m", "area_m2",
        "pdf_poly_id", "ref_ids", "cm_obj_id", "osm_id", "geometry"]
WEB_COLS = ["campus_id", "campus", "bldg_no", "bldg_name", "au_building", "floors", "floors_src", "height_m",
            "zone", "status", "geom_src", "geometry"]


def read_lookup(cfg, cid):
    d = cfg["_paths"]["out_dir"] / "lookup"
    for n in (f"{cid}_building_lookup.csv", f"{cid}_building_lookup_draft.csv"):
        p = d / n
        if p.exists():
            df = pd.read_csv(p, dtype=str).fillna("")
            return {r["bldg_no"]: r for _, r in df.iterrows()}, n
    return {}, None


def floors_from_h(h, A):
    if h is None or not np.isfinite(h) or h < A["min_height_for_floor_m"]:
        return None
    return int(max(1, round(h / A["storey_height_m"])))


def attach_citymodel(cfg, B):
    p = wd(cfg, "citymodel", "citymodel_buildings.gpkg")
    B["cm_obj_id"], B["cm_storeys"], B["cm_height"] = None, np.nan, np.nan
    if not p.exists():
        return B
    cm = gpd.read_file(p, layer="buildings").to_crs(B.crs)
    sidx = cm.sindex
    for k, g in B.geometry.items():
        best, bo = None, 0.0
        for j in sidx.query(g, predicate="intersects"):
            c = cm.geometry.iloc[j]
            ov = g.intersection(c).area
            frac = max(ov / g.area, ov / c.area if c.area else 0)
            if frac >= 0.3 and ov > bo:
                best, bo = j, ov
        if best is not None:
            r = cm.iloc[best]
            B.at[k, "cm_obj_id"] = str(r["obj_id"])
            B.at[k, "cm_storeys"] = r["storeys"] if pd.notna(r["storeys"]) else np.nan
            B.at[k, "cm_height"] = r["height_m"] if pd.notna(r["height_m"]) else np.nan
    return B


def attach_osm(cfg, cid, B):
    """OSM building:levels (step 05) by best overlap (>= 30 % of either polygon)."""
    p = wd(cfg, "osm", f"{cid}_osm_levels.gpkg")
    B["osm_id"], B["osm_levels"] = None, np.nan
    if not p.exists():
        return B
    o = gpd.read_file(p, layer="osm_levels").to_crs(B.crs)
    sidx = o.sindex
    for k, g in B.geometry.items():
        best, bo = None, 0.0
        for j in sidx.query(g, predicate="intersects"):
            og = o.geometry.iloc[j]
            ov = g.intersection(og).area
            if max(ov / g.area, ov / og.area if og.area else 0) >= 0.3 and ov > bo:
                best, bo = j, ov
        if best is not None:
            B.at[k, "osm_id"] = str(o["osm_id"].iloc[best])
            B.at[k, "osm_levels"] = float(o["levels"].iloc[best])
    return B


def main():
    a, cfg = cli(__doc__)
    A = cfg["attributes"]
    od = cfg["_paths"]["out_dir"]
    allB = []
    for c in campuses(cfg, a.campus):
        cp = wd(cfg, "conflate", f"{c['id']}_conflated.gpkg")
        if not cp.exists():
            log.error("%s: run step 06 first", c["id"])
            continue
        B = gpd.read_file(cp, layer="buildings")
        lk, lk_name = read_lookup(cfg, c["id"])
        B = attach_citymodel(cfg, B)
        B = attach_osm(cfg, c["id"], B)
        if "au_building" not in B:
            B["au_building"] = pd.NA
        B["campus_id"], B["campus"] = c["id"], c["name"]
        B["bldg_no"] = B["bldg_no_pdf"].fillna("")
        names, fl, fls, hs, hsrc = [], [], [], [], []
        for _, r in B.iterrows():
            codes = [x for x in str(r["bldg_no"]).split(";") if x]
            nm = " / ".join(lk[x]["bldg_name"] for x in codes if x in lk and lk[x]["bldg_name"])
            names.append(nm or (r["bldg_name_pdf"] or ""))
            ov = next((lk[x]["floors_override"] for x in codes if x in lk and lk[x].get("floors_override")), "")
            h, hsrc_ = (r["cm_height"], "citymodel") if pd.notna(r["cm_height"]) else \
                       ((r["ref_height_m"], "ms_estimate") if pd.notna(r["ref_height_m"]) and r["ref_height_m"] > 0 else (None, ""))
            if ov:
                f, s = int(float(ov)), "lookup_override"
            elif pd.notna(r["osm_levels"]):
                f, s = int(max(1, round(r["osm_levels"]))), "osm_levels"
            elif pd.notna(r["cm_storeys"]):
                f, s = int(r["cm_storeys"]), "citymodel_storeys"
            elif hsrc_ == "citymodel":
                f, s = floors_from_h(h, A), "est_citymodel_height"
            elif hsrc_ == "ms_estimate" and A["use_ms_height_fallback"]:
                f, s = floors_from_h(h, A), "est_ms_height"
            else:
                f, s = None, ""
            if f is None:
                s = ""
            fl.append(f), fls.append(s), hs.append(None if h is None else round(float(h), 1)), hsrc.append(hsrc_)
        B["bldg_name"], B["floors"], B["floors_src"], B["height_m"], B["height_src"] = names, fl, fls, hs, hsrc
        B["floors"] = B["floors"].astype("Int64")
        B = B[COLS].sort_values(["zone", "bldg_no"]).reset_index(drop=True)

        out = od / f"{c['id']}_buildings.gpkg"
        out.unlink(missing_ok=True)
        B.to_file(out, layer="buildings", driver="GPKG")
        ap = aoi_path(cfg, c["id"])
        for lyr in ("aoi_boundary", "aoi_buffer"):
            gpd.read_file(ap, layer=lyr).to_file(out, layer=lyr, driver="GPKG")
        try:
            gpd.read_file(cp, layer="qa_removed").to_file(out, layer="qa_removed", driver="GPKG")
        except Exception:
            pass
        gp = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg")
        if gp.exists():
            gpd.read_file(gp, layer="buildings").to_file(out, layer="qa_pdf_georef", driver="GPKG")
        log.info("%s: %d buildings (campus %d / buffer %d), named %d, floors %d  [lookup: %s] -> %s",
                 c["id"], len(B), (B.zone == "campus").sum(), (B.zone == "buffer").sum(),
                 (B.bldg_name != "").sum(), B.floors.notna().sum(), lk_name, out.name)
        allB.append(B)
    # combined file always from every campus file present (also when --campus processed a subset)
    parts = [gpd.read_file(od / f"{c['id']}_buildings.gpkg", layer="buildings")
             for c in cfg["campuses"] if (od / f"{c['id']}_buildings.gpkg").exists()]
    if not parts:
        return
    ALL = pd.concat(parts, ignore_index=True)
    p = od / "AU_campus_buildings.gpkg"
    p.unlink(missing_ok=True)
    ALL.to_file(p, layer="buildings", driver="GPKG")
    web = cfg["_paths"].get("web_geojson")
    if web and A.get("export_geojson_wgs84"):
        web.parent.mkdir(parents=True, exist_ok=True)
        web.unlink(missing_ok=True)
        ALL[WEB_COLS].to_crs(4326).to_file(web, driver="GeoJSON", layer_options={"COORDINATE_PRECISION": 7})
        log.info("web export: %d buildings -> %s (%.2f MB)", len(ALL), web, web.stat().st_size / 1e6)
    log.info("ALL: %d buildings -> %s", len(ALL), p)


if __name__ == "__main__":
    run(main)
