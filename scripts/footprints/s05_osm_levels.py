"""Step 05 - OSM building:levels per campus -> _work/osm/<ID>_osm_levels.gpkg (layer osm_levels, EPSG:8059)

One Overpass query per campus: OSM buildings (ways + multipolygon relations) that carry a
building:levels tag, within the bbox of the AOI buffer (step 01), kept if they intersect the buffer.
Step 07 joins them to the final footprints by best overlap; floors priority there is
lookup floors_override > osm_levels > MS height / storey_height_m (floors_src says which).
Licence: OSM data is ODbL - attribute "(c) OpenStreetMap contributors" wherever results are published.
(The 3D city model step is s05_citymodel.py, set aside in Phase 2.)
"""
from __future__ import annotations

import re

import geopandas as gpd
import requests

from fpcommon import aoi_path, campuses, cli, log, run, wd
from s01_aoi import osm_polygons


def parse_levels(v) -> float | None:
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(v or ""))
    return float(m.group(1)) if m else None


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
        w, s, e, n = buf.to_crs(4326).total_bounds
        bb = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
        q = (f'[out:json][timeout:120];(way["building"]["building:levels"]({bb});'
             f'relation["building"]["building:levels"]({bb}););out geom;')
        js = requests.post(url, data={"data": q}, timeout=180, headers={"User-Agent": "campusnav-footprints"})
        js.raise_for_status()
        rows = [{"osm_id": oid, "name": t.get("name", ""), "building": t.get("building", ""),
                 "building_levels": t.get("building:levels", ""), "levels": parse_levels(t.get("building:levels")),
                 "geometry": g} for oid, t, g in osm_polygons(js.json())]
        out = wd(cfg, "osm", f"{c['id']}_osm_levels.gpkg")
        out.unlink(missing_ok=True)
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
