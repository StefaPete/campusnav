"""AOI drafts for review -> AOI/<ID>_AOI_boundary_manual_DRAFT.gpkg (never activated: rename it to
<ID>_AOI_boundary_manual.gpkg after checking it in QGIS, then re-run step 01).

draft = union(OSM AOI polygon (if the current AOI source is osm), concave hull (ratio 0.3) of the
georeferenced university (navy) map buildings + 15 m). Grey buildings are not used; navy shapes read
with low confidence and without a code (probably not buildings) are left out.
Also reports, per draft aoi_dem (s01 dem_extent: AOI + buffer + dem_margin), the area without DEM
coverage (paths.dem_dir) and the buildings (step 07 output, >= 50 % inside the draft AOI) touching it.

usage: python aoi_draft.py --campus CITY_EAST CITY_WEST MAGILL [--keep-existing]
"""
from __future__ import annotations

import geopandas as gpd
import shapely

from fpcommon import aoi_path, campuses, cli, dem_coverage, log, run, wd
from s01_aoi import dem_extent


def draft_geom(cfg, cid):
    crs = cfg["crs_work"]
    b = gpd.read_file(wd(cfg, "georef", f"{cid}_pdf_georef.gpkg"), layer="buildings").to_crs(crs)
    nav = b[b["au_building"].astype(bool)]
    if "code_conf" in nav:
        nav = nav[~((nav["code_conf"].fillna("") == "low") & (nav["bldg_no"].fillna("") == ""))]
    hull = shapely.concave_hull(shapely.union_all(nav.geometry.values), ratio=0.3).buffer(15)
    parts, src = [hull], f"hull of {len(nav)} navy buildings + 15 m"
    ap = aoi_path(cfg, cid)
    if ap.exists():
        cur = gpd.read_file(ap, layer="aoi_boundary").to_crs(crs)
        if cur["source"].iloc[0] == "osm":
            parts.append(cur.geometry.iloc[0])
            src += " + OSM polygon"
    return shapely.union_all(parts), src


def main():
    a, cfg = cli(__doc__, lambda p: p.add_argument("--keep-existing", action="store_true"))
    crs = cfg["crs_work"]
    cov = dem_coverage(cfg, crs)
    for c in campuses(cfg, a.campus):
        out = cfg["_paths"]["aoi_dir"] / f"{c['id']}_AOI_boundary_manual_DRAFT.gpkg"
        if out.exists() and a.keep_existing:
            g = gpd.read_file(out).to_crs(crs).geometry.union_all()
            src = "existing draft"
        else:
            g, src = draft_geom(cfg, c["id"])
            gpd.GeoDataFrame([{"campus_id": c["id"], "note": f"DRAFT: {src}", "area_ha": round(g.area / 1e4, 1)}],
                             geometry=[g], crs=crs).to_crs(c.get("crs_out", "EPSG:7854")).to_file(
                out, layer="aoi_boundary", driver="GPKG")
        dem = dem_extent(g, cfg)
        gap = dem.difference(cov)
        bp = cfg["_paths"]["out_dir"] / f"{c['id']}_buildings.gpkg"
        hit = []
        if bp.exists() and not gap.is_empty:
            B = gpd.read_file(bp, layer="buildings").to_crs(crs)
            inside = B.geometry.intersection(g).area / B.area >= 0.5
            hit = [f"{u} ({100 * gm.intersection(gap).area / gm.area:.0f} %)"
                   for u, gm, i in zip(B.bldg_uid, B.geometry, inside) if i and gm.intersects(gap)]
        log.info("%s: draft %.1f ha (%s) -> %s; aoi_dem %.1f ha, without DEM %.2f ha; campus buildings in the gap: %s",
                 c["id"], g.area / 1e4, src, out.name, dem.area / 1e4, gap.area / 1e4, hit or "none")


if __name__ == "__main__":
    run(main)
