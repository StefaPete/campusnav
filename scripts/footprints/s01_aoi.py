"""Step 01 - campus AOI boundaries -> AOI/<CAMPUS>_AOI_boundary.gpkg (one per campus)

Priority per campus:
  1. AOI/<ID>_AOI_boundary_manual.gpkg  (hand-edited in QGIS; any polygon layer)  -> source=manual
  2. OpenStreetMap amenity=university/college polygons near `center`, name-filtered -> source=osm
  3. concave hull of the georeferenced PDF buildings (+buffer) (needs step 04)     -> source=pdf_hull
Each AOI gpkg has layers:
  aoi_boundary   campus polygon          (campus_id, campus, source, area_ha)
  aoi_buffer     AOI buffered by buffer_m (default 100 m)
  aoi_ring       buffer minus campus (the "surrounding" zone)
  aoi_dem        AOI buffer + aoi.dem_margin_m, simplified, holes removed (DEM download extent)
Plus, from every campus AOI file present (also when --campus ran a subset):
  AOI/AU_campuses_AOI_boundary.gpkg   layers aoi_boundary, aoi_buffer, aoi_dem
  AOI/AU_campuses_AOI_wgs84.geojson   aoi_boundary + aoi_dem polygons (field kind) with bbox minx..maxy
  AOI/AOI_report.md                   source, OSM names/ids, areas, parts, completeness check
Completeness check (once step 04 has georeferenced a campus): every university (au_building) map
polygon outside aoi_boundary is listed; aoi_dem must contain all of them + completeness_margin_m,
else a loud warning (the DEM extent would need re-downloading). The AOI is never changed
automatically: fix it with <ID>_AOI_boundary_manual.gpkg.
Re-run after editing a *_manual.gpkg or after step 04 (for pdf_hull fallback and the check).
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
    js = overpass_post(cfg["aoi"]["overpass_url"], q)
    rows = [{"osm_id": oid, "name": tags_.get("name", ""), "amenity": tags_.get("amenity", ""), "geometry": geom}
            for oid, tags_, geom in osm_polygons(js)]
    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326") if rows else \
        gpd.GeoDataFrame(columns=["osm_id", "name", "amenity", "geometry"], geometry="geometry", crs="EPSG:4326")


def overpass_post(url, q, waits=(10, 30, 60)):
    """POST an Overpass query; retry on rate limiting / busy server (non-200 or non-JSON reply)."""
    import time
    for i in range(len(waits) + 1):
        try:
            r = requests.post(url, data={"data": q}, timeout=180, headers={"User-Agent": "campusnav-footprints"})
            if r.status_code == 200:
                return r.json()
            err = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            err = repr(e)
        if i < len(waits):
            log.info("  overpass: %s - retry in %d s", err, waits[i])
            time.sleep(waits[i])
    raise RuntimeError(f"overpass failed after {len(waits) + 1} tries: {err}")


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


def dem_extent(geom, cfg):
    """AOI buffer + dem_margin_m, simplified, holes removed."""
    g = geom.buffer(cfg["buffer_m"] + cfg["aoi"].get("dem_margin_m", 200), quad_segs=16)
    g = g.simplify(cfg["aoi"].get("dem_simplify_m", 5))
    return clean(shapely.union_all([Polygon(p.exterior) for p in getattr(g, "geoms", [g])]))


def completeness(cfg, cid, aoi, dem) -> list[str]:
    """after georeferencing: university map buildings outside the AOI / not covered by aoi_dem + margin."""
    gp = wd(cfg, "georef", f"{cid}_pdf_georef.gpkg")
    if not gp.exists():
        return ["- completeness check: not run (campus not georeferenced yet, step 04)"]
    b = gpd.read_file(gp, layer="buildings").to_crs(cfg["crs_work"])
    if "au_building" in b:
        b = b[b["au_building"].fillna(False).astype(bool)]
    m = cfg["aoi"].get("completeness_margin_m", 100)
    out_aoi = b[~b.geometry.within(aoi)]
    L = [f"- completeness check: {len(b)} university map buildings, {len(out_aoi)} not fully inside aoi_boundary"]
    for _, r in out_aoi.iterrows():
        frac = r.geometry.difference(aoi).area / r.geometry.area
        L.append(f"  - `{r.get('bldg_no') or r['pdf_poly_id']}` {frac:.0%} outside the AOI")
    short = b[~b.geometry.buffer(m).within(dem)]
    if len(short):
        codes = ", ".join(str(r.get("bldg_no") or r["pdf_poly_id"]) for _, r in short.iterrows())
        log.warning("!!! %s: aoi_dem does NOT contain %d university buildings + %d m (%s) - the DEM extent "
                    "would need re-downloading; fix the AOI via %s_AOI_boundary_manual.gpkg", cid, len(short), m, codes, cid)
        L.append(f"- **WARNING: aoi_dem does not contain {len(short)} university buildings + {m} m: {codes}**")
    else:
        L.append(f"- aoi_dem contains all university map buildings + {m} m")
    return L


def main():
    a, cfg = cli(__doc__)
    try:
        for c in campuses(cfg, a.campus):
            one_aoi(cfg, c)
    finally:
        combine(cfg)        # always from ALL per-campus AOI files, also with --campus or after a failure


def one_aoi(cfg, c):
    crs, buf = cfg["crs_work"], cfg["buffer_m"]
    geom, src, note = build_aoi(cfg, c)
    if geom is None:
        log.error("%s: no AOI (no manual file, OSM miss, no georef PDF yet)", c["id"])
        return
    base = {"campus_id": c["id"], "campus": c["name"], "source": src, "source_note": note}
    aoi = gpd.GeoDataFrame([{**base, "area_ha": round(geom.area / 1e4, 2)}], geometry=[geom], crs=crs)
    bg = geom.buffer(buf, quad_segs=16)
    bufdf = gpd.GeoDataFrame([{**base, "buffer_m": buf, "area_ha": round(bg.area / 1e4, 2)}], geometry=[bg], crs=crs)
    ring = gpd.GeoDataFrame([{**base, "buffer_m": buf}], geometry=[bg.difference(geom)], crs=crs)
    dg = dem_extent(geom, cfg)
    dem = gpd.GeoDataFrame([{**base, "margin_m": buf + cfg["aoi"].get("dem_margin_m", 200),
                             "area_ha": round(dg.area / 1e4, 2)}], geometry=[dg], crs=crs)
    out = aoi_path(cfg, c["id"])
    out.unlink(missing_ok=True)
    aoi.to_file(out, layer="aoi_boundary", driver="GPKG")
    bufdf.to_file(out, layer="aoi_buffer", driver="GPKG")
    ring.to_file(out, layer="aoi_ring", driver="GPKG")
    dem.to_file(out, layer="aoi_dem", driver="GPKG")
    log.info("%s: AOI %.1f ha (source=%s), aoi_dem %.1f ha -> %s", c["id"], geom.area / 1e4, src, dg.area / 1e4, out.name)


OLD_NAMES = re.compile(r"University of South Australia|UniSA|University of Adelaide", re.I)


def combine(cfg):
    """combined GeoPackage, WGS84 GeoJSON and AOI_report.md from every campus AOI file present."""
    crs, ad = cfg["crs_work"], cfg["_paths"]["aoi_dir"]
    lay = {k: [] for k in ("aoi_boundary", "aoi_buffer", "aoi_dem")}
    rep = ["# Campus AOIs\n", "| campus | source | OSM names (ids) | parts | AOI ha | aoi_dem ha | notes |",
           "|---|---|---|---|---|---|---|"]
    details, missing = [], []
    for c in cfg["campuses"]:
        p = aoi_path(cfg, c["id"])
        if not p.exists():
            geo = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg").exists()
            missing.append(f"- {c['id']}: no {p.name} - no {c['id']}_AOI_boundary_manual.gpkg, no OSM polygon matching "
                           "osm_name_regex, " + ("georef PDF present: re-run step 01" if geo else
                                                 "no georeferenced PDF (GCPs) for the pdf_hull fallback"))
            continue
        cur = {}
        for k in lay:
            try:
                cur[k] = gpd.read_file(p, layer=k).to_crs(crs)
                lay[k].append(cur[k])
            except Exception:
                log.warning("%s: layer %s missing - re-run step 01", c["id"], k)
        A = cur["aoi_boundary"].iloc[0]
        D = cur["aoi_dem"].iloc[0] if "aoi_dem" in cur else None
        parts = list(getattr(A.geometry, "geoms", [A.geometry]))
        notes = []
        if len(parts) > 1:
            gaps = [round(parts[i].distance(parts[j])) for i in range(len(parts)) for j in range(i + 1, len(parts))]
            notes.append(f"{len(parts)} disjoint parts (max gap {max(gaps)} m)")
        ctr = gpd.GeoSeries.from_xy([c["center"][0]], [c["center"][1]], crs=4326).to_crs(crs).iloc[0]
        far = [round(p_.distance(ctr)) for p_ in parts if p_.distance(ctr) > c.get("search_radius_m", 1000) * 0.75]
        if far:
            notes.append(f"part(s) {far} m from the config center")
        if OLD_NAMES.search(str(A.get("source_note", ""))):
            notes.append("old UoA/UniSA name in OSM")
        rep.append(f"| {c['id']} | {A['source']} | {A.get('source_note', '')} | {len(parts)} | {A.geometry.area / 1e4:.1f} | "
                   f"{'' if D is None else f'{D.geometry.area / 1e4:.1f}'} | {'; '.join(notes)} |")
        details += [f"\n## {c['id']}"] + completeness(cfg, c["id"], A.geometry, D.geometry if D is not None else A.geometry)
    if not lay["aoi_boundary"]:
        return
    G = {k: pd.concat(v, ignore_index=True) for k, v in lay.items() if v}
    # pairwise overlaps (e.g. City East / City West buffers)
    ov = []
    for k in ("aoi_boundary", "aoi_buffer", "aoi_dem"):
        g = G.get(k)
        for i in range(len(g) if g is not None else 0):
            for j in range(i + 1, len(g)):
                x = g.geometry.iloc[i].intersection(g.geometry.iloc[j]).area
                if x > 0:
                    ov.append(f"- {k}: {g.campus_id.iloc[i]} / {g.campus_id.iloc[j]} overlap {x / 1e4:.2f} ha")
    rep += ["\n## Campuses without an AOI"] + (missing or ["- none"])
    rep += ["\n## Overlaps between campuses"] + (ov or ["- none"]) + details
    allp = ad / "AU_campuses_AOI_boundary.gpkg"
    allp.unlink(missing_ok=True)
    for k, g in G.items():
        g.to_file(allp, layer=k, driver="GPKG")
    feats = []
    for k in ("aoi_boundary", "aoi_dem"):
        if k in G:
            w = G[k].to_crs(4326)
            b = w.geometry.bounds.round(6)
            feats.append(w[["campus_id", "campus", "source", "area_ha", "geometry"]].assign(
                kind=k, minx=b.minx, miny=b.miny, maxx=b.maxx, maxy=b.maxy))
    gj = ad / "AU_campuses_AOI_wgs84.geojson"
    gj.unlink(missing_ok=True)
    pd.concat(feats, ignore_index=True).to_file(gj, driver="GeoJSON", layer_options={"COORDINATE_PRECISION": 7})
    (ad / "AOI_report.md").write_text("\n".join(rep) + "\n", encoding="utf-8")
    log.info("combined %d campus AOIs -> %s, %s, AOI_report.md", len(G["aoi_boundary"]), allp.name, gj.name)


if __name__ == "__main__":
    run(main)
