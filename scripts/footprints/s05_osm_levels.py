"""Step 05 - OSM buildings per campus -> _work/osm/<ID>_osm_levels.gpkg (EPSG:8059)
  layer osm_levels     buildings with a building:levels tag that intersect the AOI buffer (as before)
  layer osm_buildings  all buildings (building=*, not 'no') that intersect aoi_dem: osm_id, name, building,
                       building_levels, levels, height_m - the OSM reference of conflate.reference osm_then_ms (s06)
  layer osm_lookup     buildings named by id in the lookup column osm_id (legend rows without a map polygon,
                       e.g. the NWC inset) - step 07 adds them as zone 'inset'

One Overpass query per campus (ways + multipolygon relations, bbox of aoi_dem).
Step 07 joins them to the final footprints by best overlap; floors priority there is
lookup floors_override > osm_levels > MS height / storey_height_m (floors_src says which).
Licence: OSM data is ODbL - attribute "(c) OpenStreetMap contributors" wherever results are published.
(The 3D city model step is s05_citymodel.py, set aside in Phase 2.)
"""
from __future__ import annotations

import re

import geopandas as gpd

from fpcommon import aoi_path, campuses, cli, log, run, wd
from s01_aoi import osm_polygons, overpass_post


def parse_levels(v) -> float | None:
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(v or ""))
    return float(m.group(1)) if m else None


def fetch_lookup_ids(cfg, cid, url, out, crs):
    """lookup column osm_id (legend rows without a map polygon, e.g. insets): fetch those OSM buildings by id
    -> layer osm_lookup (used by step 07)."""
    import pandas as pd
    lkd = cfg["_paths"]["out_dir"] / "lookup"
    p = next((lkd / n for n in (f"{cid}_building_lookup.csv", f"{cid}_building_lookup_draft.csv") if (lkd / n).exists()), None)
    if p is None:
        return
    lk = pd.read_csv(p, dtype=str).fillna("")
    ids = sorted({x.strip() for x in lk.get("osm_id", pd.Series(dtype=str)) if re.fullmatch(r"(way|relation)/\d+", x.strip())})
    if not ids:
        return
    sel = "".join(f"{t}(id:{','.join(i.split('/')[1] for i in ids if i.startswith(t))});" for t in ("way", "relation")
                  if any(i.startswith(t) for i in ids))
    js = overpass_post(url, f"[out:json][timeout:60];({sel});out geom;")
    rows = [{"osm_id": oid, "name": t.get("name", ""), "building": t.get("building", ""),
             "levels": parse_levels(t.get("building:levels")), "geometry": g} for oid, t, g in osm_polygons(js)]
    if rows:
        gpd.GeoDataFrame(rows, geometry="geometry", crs=4326).to_crs(crs).to_file(out, layer="osm_lookup", driver="GPKG")
    log.info("%s: %d of %d lookup osm_id buildings fetched (layer osm_lookup)", cid, len(rows), len(ids))


def main():
    a, cfg = cli(__doc__)
    crs = cfg["crs_work"]
    url = (cfg.get("osm_levels") or {}).get("overpass_url") or cfg["aoi"]["overpass_url"]
    for c in campuses(cfg, a.campus):
        ap = aoi_path(cfg, c["id"])
        if not ap.exists():
            log.error("%s: no AOI - run step 01", c["id"])
            continue
        buf = gpd.read_file(ap, layer="aoi_buffer").to_crs(crs)
        dem = gpd.read_file(ap, layer="aoi_dem").to_crs(crs)
        w, s, e, n = dem.to_crs(4326).total_bounds
        bb = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
        q = (f'[out:json][timeout:180];(way["building"]({bb});relation["building"]({bb}););out geom;')
        js = overpass_post(url, q)
        rows = [{"osm_id": oid, "name": t.get("name", ""), "building": t.get("building", ""),
                 "building_levels": t.get("building:levels", ""), "levels": parse_levels(t.get("building:levels")),
                 "height_m": parse_levels(t.get("height")), "geometry": g}
                for oid, t, g in osm_polygons(js) if t.get("building", "no") != "no"]
        out = wd(cfg, "osm", f"{c['id']}_osm_levels.gpkg")
        out.unlink(missing_ok=True)
        if rows:
            ob = gpd.GeoDataFrame(rows, geometry="geometry", crs=4326).to_crs(crs)
            ob = ob[ob.is_valid & ob.intersects(dem.geometry.iloc[0])]
            if len(ob):
                ob.to_file(out, layer="osm_buildings", driver="GPKG")
            log.info("%s: %d OSM buildings within aoi_dem (layer osm_buildings)", c["id"], len(ob))
        fetch_lookup_ids(cfg, c["id"], url, out, crs)
        rows = [r for r in rows if r["levels"] is not None and r["levels"] >= 1]
        if not rows:
            log.warning("%s: no OSM buildings with building:levels", c["id"])
            continue
        g = gpd.GeoDataFrame(rows, geometry="geometry", crs=4326).to_crs(crs)
        g = g[g.intersects(buf.geometry.iloc[0])]
        if g.empty:
            log.warning("%s: no OSM buildings with building:levels in the buffer", c["id"])
            continue
        g.to_file(out, layer="osm_levels", driver="GPKG")
        log.info("%s: %d OSM buildings with building:levels -> %s", c["id"], len(g), out.name)


if __name__ == "__main__":
    run(main)
