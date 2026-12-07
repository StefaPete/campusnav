"""Step 01 - campus AOI boundaries -> AOI/<CAMPUS>_AOI_boundary.gpkg (one per campus)

Priority per campus:
  1. AOI/<ID>_AOI_boundary_manual.gpkg  (hand-edited in QGIS; any polygon layer)  -> source=manual
  2. OpenStreetMap amenity=university/college polygons near `center`, name-filtered -> source=osm
  3. concave hull of the georeferenced PDF buildings (+buffer) (needs step 04)     -> source=pdf_hull
Each AOI gpkg has layers:
  aoi_boundary   campus polygon          (campus_id, campus, source, area_ha)
  aoi_buffer     AOI buffered by buffer_m (default 100 m)
  aoi_ring       buffer minus campus (the "surrounding" zone)
Plus AOI/AU_campuses_AOI_boundary.gpkg with all campuses.
Re-run after editing a *_manual.gpkg or after step 04 (for pdf_hull fallback).
"""
from __future__ import annotations

import re

import geopandas as gpd
import pandas as pd
import requests
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize

from fpcommon import aoi_path, cli, campuses, clean, log, wd, run


def overpass(cfg, c) -> gpd.GeoDataFrame:
    lon, lat = c["center"]
    r = c.get("search_radius_m", 1000)
    tags = cfg["aoi"]["osm_tags"]
    q = f"""[out:json][timeout:90];
(way(around:{r},{lat},{lon})[{tags}];
 relation(around:{r},{lat},{lon})[{tags}];);
out geom;"""
    js = requests.post(cfg["aoi"]["overpass_url"], data={"data": q}, timeout=120,
                       headers={"User-Agent": "campusnav-footprints"}).json()
    rows = [{"osm_id": oid, "name": tags_.get("name", ""), "amenity": tags_.get("amenity", ""), "geometry": geom}
            for oid, tags_, geom in osm_polygons(js)]
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326") if rows else \
        gpd.GeoDataFrame(columns=["osm_id", "name", "amenity", "geometry"], geometry="geometry", crs="EPSG:4326")


def osm_polygons(js):
    """Overpass `out geom` JSON -> [(osm_id, tags, polygon in EPSG:4326)] for closed ways and multipolygon relations."""
    out = []
    for el in js.get("elements", []):
        tags_ = el.get("tags", {})
        geom = None
        if el["type"] == "way" and el.get("geometry"):
            pts = [(p["lon"], p["lat"]) for p in el["geometry"]]
            if len(pts) >= 4 and pts[0] == pts[-1]:
                geom = Polygon(pts)
        elif el["type"] == "relation":
            outers, inners = [], []
            for m in el.get("members", []):
                if m.get("type") != "way" or not m.get("geometry"):
                    continue
                ls = LineString([(p["lon"], p["lat"]) for p in m["geometry"]])
                (inners if m.get("role") == "inner" else outers).append(ls)
            po = list(polygonize(outers))
            if po:
                geom = shapely.union_all(po)
                pi = list(polygonize(inners))
                if pi:
                    geom = geom.difference(shapely.union_all(pi))
        if geom is not None and not geom.is_empty:
            out.append((f"{el['type']}/{el['id']}", tags_, clean(geom)))
    return out


def build_aoi(cfg, c) -> tuple[shapely.Geometry | None, str, str]:
    crs = cfg["crs_work"]
    man = aoi_path(cfg, c["id"]).with_name(f"{c['id']}_AOI_boundary_manual.gpkg")
    if man.exists():
        g = gpd.read_file(man).to_crs(crs)
        return clean(shapely.union_all(g.geometry.values)), "manual", man.name
    try:
        osm = overpass(cfg, c)
        rx = re.compile(cfg["aoi"]["osm_name_regex"], re.I)
        sel = osm[osm["name"].fillna("").str.contains(rx)]
        if sel.empty and not osm.empty:
            log.warning("%s: no OSM polygon matches name regex; names found: %s", c["id"], list(osm["name"]))
        if not sel.empty:
            sel = sel.to_crs(crs)
            # keep polygons that are within / touch the search circle
            ctr = gpd.GeoSeries.from_xy([c["center"][0]], [c["center"][1]], crs=4326).to_crs(crs).iloc[0]
            sel = sel[sel.distance(ctr) <= c.get("search_radius_m", 1000)]
            if not sel.empty:
                return clean(shapely.union_all(sel.geometry.values)), "osm", "; ".join(
                    f"{n} ({i})" for n, i in zip(sel["name"], sel["osm_id"]))
    except Exception as e:
        log.warning("%s: overpass failed: %r", c["id"], e)
    gp = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg")
    if gp.exists():
        b = gpd.read_file(gp, layer="buildings").to_crs(crs)
        hull = shapely.concave_hull(shapely.union_all(b.geometry.values), ratio=0.3)
        return clean(hull.buffer(cfg["aoi"]["fallback_pdf_hull_buffer_m"])), "pdf_hull", gp.name
    return None, "missing", ""


def main():
    a, cfg = cli(__doc__)
    crs, buf = cfg["crs_work"], cfg["buffer_m"]
    allb = []
    for c in campuses(cfg, a.campus):
        geom, src, note = build_aoi(cfg, c)
        if geom is None:
            log.error("%s: no AOI (no manual file, OSM miss, no georef PDF yet)", c["id"])
            continue
        base = {"campus_id": c["id"], "campus": c["name"], "source": src, "source_note": note}
        aoi = gpd.GeoDataFrame([{**base, "area_ha": round(geom.area / 1e4, 2)}], geometry=[geom], crs=crs)
        bg = geom.buffer(buf, quad_segs=16)
        bufdf = gpd.GeoDataFrame([{**base, "buffer_m": buf, "area_ha": round(bg.area / 1e4, 2)}], geometry=[bg], crs=crs)
        ring = gpd.GeoDataFrame([{**base, "buffer_m": buf}], geometry=[bg.difference(geom)], crs=crs)
        out = aoi_path(cfg, c["id"])
        out.unlink(missing_ok=True)
        aoi.to_file(out, layer="aoi_boundary", driver="GPKG")
        bufdf.to_file(out, layer="aoi_buffer", driver="GPKG")
        ring.to_file(out, layer="aoi_ring", driver="GPKG")
        log.info("%s: AOI %.1f ha (source=%s) -> %s", c["id"], geom.area / 1e4, src, out.name)
        allb.append(aoi)
    if allb:
        allp = cfg["_paths"]["aoi_dir"] / "AU_campuses_AOI_boundary.gpkg"
        allp.unlink(missing_ok=True)
        A = pd.concat(allb, ignore_index=True)
        A.to_file(allp, layer="aoi_boundary", driver="GPKG")
        B = A.copy()
        B["geometry"] = B.buffer(buf, quad_segs=16)
        B.to_file(allp, layer="aoi_buffer", driver="GPKG")


if __name__ == "__main__":
    run(main)
