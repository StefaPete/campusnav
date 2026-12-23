"""Phase 2b - app data for the multi-campus app (PLAN.md "Phase 2b - App data").

Steps (--steps, default all):
  regions   per app campus: region = aoi_dem (s01), unioned with the dem extent of an unreviewed
            <ID>_AOI_boundary_manual_DRAFT.gpkg if one exists (so the data still covers it after renaming)
  basemap   Protomaps extracts with go-pmtiles: overview (bbox, z0-overview_maxzoom) and campus
            (regions + campus_buffer_m, unioned with the reachable view per campus: aoi_dem bbox + half
            the viewport at the campus min zoom, largest over basemap.view_px; campus_minzoom-campus_maxzoom)
            -> data/basemap/*.pmtiles
  terrain   Terrarium raster-dem from the DEMs only (read in place via /vsizip/), 512 px tiles,
            z minzoom-maxzoom; pixels outside region ∩ DEM gap-filled (raster-dem cannot be
            transparent: MapLibre decodes premultiplied pixels) -> MBTiles -> `pmtiles convert` -> data/terrain.pmtiles (tiles
            touching region ∩ DEM: hillshade) + data/terrain_3d.pmtiles (campuses with terrain_3d only,
            plus a gap-filled skirt: 3D)
  contours  per campus in contours.interval_m (Phase 2g: WAITE only), within region and DEM ->
            data/campus/<ID>/contours.geojson (other campuses: removed)
  buildings per campus footprints (gis/footprints/<ID>_buildings.gpkg, step 07) + ground_m = median DEM
            inside the footprint if the DEM covers >= ground_min_cover of it, else null (ground_src none)
            -> data/campus/<ID>/buildings.geojson (LOCAL ONLY, gitignored: campus-map derived)
            + data/campus/<ID>/buildings_public.geojson (committable, ODbL): the raw OSM ways / MS
            footprints named in ref_ids (merges and splits undone, PDF-only shapes dropped, shared ids
            once), OSM name only, floors / heights only from OSM / MS; no codes, campus-map names or
            statuses; overlaps resolved (OSM before MS, larger before smaller; clipped, or dropped if
            < overlap_keep_min_share / _m2 remains), each change in the QA report
            Phase 2e (buildings.roof_ahd_campuses): roof_ahd = max DEM inside + displayed height and
            ground_ctr_m = DEM at MapLibre's centroid (the app extrudes roof_ahd - ground_ctr_m on 3D terrain)
  outdoor   Phase 2f (build_outdoor.py): OSM walking network with DEM z per vertex for campuses with
            outdoor_routing (2f: MAWSON_LAKES with P; 2h: + CITY_EAST, CITY_WEST, outdoor only)
            -> data/campus/<ID>/outdoor_graph.json (ODbL)
  campuses  data/campuses.json (switcher: name, centre, bbox (aoi_dem: centre limit), aoi_bbox (AOI
            outline: min zoom), contour interval, DEM coverage, P
            z_offset_m = ground_m(P) - L1 z_floor, 0 since Phase 2c), data/dem_coverage.geojson (region ∩ DEM per campus: where
            terrain and contours are elevation data) + QA report gis/footprints/qa/app_data_report.md
usage: python build_app_data.py [--steps regions basemap terrain contours campuses]
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sqlite3
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely
import shapely.prepared
import yaml
from shapely.geometry import box, mapping

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "footprints"))
sys.path.insert(0, str(HERE))
from fpcommon import aoi_path, dem_coverage, dem_tiles, load_cfg  # noqa: E402
from s01_aoi import dem_extent  # noqa: E402

log = logging.getLogger("app")
STEPS = ["regions", "basemap", "terrain", "contours", "buildings", "outdoor", "campuses"]
WM = 20037508.342789244


def load():
    cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
    for k in ("footprints_config", "data_dir", "pmtiles_cli"):
        cfg[k] = (HERE / cfg[k]).resolve()
    cfg["fp"] = load_cfg(cfg["footprints_config"])
    cfg["names"] = {c["id"]: c["name"] for c in cfg["fp"]["campuses"]}
    return cfg


def scratch(cfg) -> Path:
    p = cfg["fp"]["_paths"]["work_dir"] / "app"
    p.mkdir(parents=True, exist_ok=True)
    return p


# --------------------------------------------------------------------------- regions
def regions(cfg) -> gpd.GeoDataFrame:
    """region (aoi_dem [+ draft dem extent]) and boundary (aoi_boundary or draft) per app campus, EPSG:7854."""
    fp, rows = cfg["fp"], []
    for cid in cfg["app_campuses"]:
        ap = aoi_path(fp, cid)
        dem = gpd.read_file(ap, layer="aoi_dem").to_crs(7854).geometry.union_all()
        bnd = gpd.read_file(ap, layer="aoi_boundary").to_crs(7854).geometry.union_all()
        dp = fp["_paths"]["aoi_dir"] / f"{cid}_AOI_boundary_manual_DRAFT.gpkg"
        src = "aoi_dem"
        if dp.exists():
            dr = gpd.read_file(dp).to_crs(fp["crs_work"]).geometry.union_all()
            dem = shapely.union_all([dem, gpd.GeoSeries([dem_extent(dr, fp)], crs=fp["crs_work"]).to_crs(7854).iloc[0]])
            bnd = gpd.GeoSeries([dr], crs=fp["crs_work"]).to_crs(7854).iloc[0]
            src = "aoi_dem + DRAFT"
        rows.append({"campus_id": cid, "src": src, "boundary": bnd, "geometry": dem})
    g = gpd.GeoDataFrame(rows, geometry="geometry", crs=7854)
    g.to_file(scratch(cfg) / "regions.gpkg", layer="regions", driver="GPKG")
    for r in g.itertuples():
        log.info("%s: region %.1f ha (%s)", r.campus_id, r.geometry.area / 1e4, r.src)
    return g


# --------------------------------------------------------------------------- view limits (js/limits.js)
def merc(lon, lat):
    """lon / lat -> Web Mercator world fraction (0..1, y down)."""
    s = math.sin(math.radians(lat))
    return (lon + 180) / 360, 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)


def unmerc(x, y):
    return x * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y))))


PANEL_PX, MOBILE_MAX_W, SHEET_FRAC = 372, 600, 1 / 3  # = js/limits.js (side panel / bottom sheet; 2026-12-17 mobile sheet)
SIDE_MAX_H, SIDE_MAX_W, SIDE_FRAC = 500, 1000, 0.33  # landscape phones: left panel


def visible_area(w, h):
    """visible map area (px): without the desktop side panel, the mobile bottom sheet at its default height or the
    landscape-phone side panel."""
    if w <= MOBILE_MAX_W:
        return (w, h * (1 - SHEET_FRAC))
    if h <= SIDE_MAX_H and w <= SIDE_MAX_W:
        return (w * (1 - SIDE_FRAC), h)
    return (max(1, w - PANEL_PX), h)


def min_zoom_for(bbox, w, h, extra, tile=512):
    """Phase 2g min zoom (= js/limits.js minZoomFor): zoom at which the AOI bbox fits the visible area, minus
    extra levels."""
    (x0, y0), (x1, y1) = merc(bbox[0], bbox[3]), merc(bbox[2], bbox[1])
    vw, vh = visible_area(w, h)
    return min(math.log2(vw / ((x1 - x0) * tile)), math.log2(vh / ((y1 - y0) * tile))) - extra


def view_boxes(R, view_px, extra, tile=512):
    """reachable view per campus (EPSG:4326 box): centre box (aoi_dem bbox) + half the (whole) viewport at the
    min zoom, union over the viewports."""
    out = {}
    for r in R.itertuples():
        cb = gpd.GeoSeries([r.geometry], crs=7854).to_crs(4326).total_bounds
        ab = gpd.GeoSeries([r.boundary], crs=7854).to_crs(4326).total_bounds
        (x0, y0), (x1, y1) = merc(cb[0], cb[3]), merc(cb[2], cb[1])
        boxes = []
        for w, h in view_px:
            s = tile * 2 ** min_zoom_for(ab, w, h, extra, tile)
            boxes.append(box(*unmerc(x0 - w / 2 / s, y1 + h / 2 / s), *unmerc(x1 + w / 2 / s, y0 - h / 2 / s)))
        out[r.campus_id] = box(*shapely.union_all(boxes).bounds)
    return out


# --------------------------------------------------------------------------- basemap
def basemap(cfg, R):
    b, out = cfg["basemap"], cfg["data_dir"] / "basemap"
    src = b["source"].format(date=b["date"])
    cli = str(cfg["pmtiles_cli"])
    bb = ",".join(str(v) for v in b["overview_bbox"])
    subprocess.run([cli, "extract", src, str(out / "overview.pmtiles"), f"--bbox={bb}",
                    "--minzoom=0", f"--maxzoom={b['overview_maxzoom']}"], check=True)
    reg = R.geometry.buffer(b["campus_buffer_m"]).simplify(20).to_crs(4326).union_all()
    views = view_boxes(R, b["view_px"], cfg["min_zoom_extra_levels"])
    reg = shapely.union_all([reg, *views.values()])
    for cid, v in views.items():
        log.info("%s: reachable view %s (%.1f x %.1f km)", cid, [round(c, 4) for c in v.bounds],
                 *(d / 1e3 for d in np.ptp(np.array(gpd.GeoSeries([v], crs=4326).to_crs(7854).iloc[0].exterior.coords), axis=0)))
    rp = scratch(cfg) / "campus_region.geojson"
    rp.write_text(json.dumps({"type": "Feature", "properties": {}, "geometry": mapping(reg)}), encoding="utf-8")
    subprocess.run([cli, "extract", src, str(out / "campus.pmtiles"), f"--region={rp}",
                    f"--minzoom={b['campus_minzoom']}", f"--maxzoom={b['campus_maxzoom']}"], check=True)
    for n in ("overview", "campus"):
        log.info("basemap %s.pmtiles: %.1f MB", n, (out / f"{n}.pmtiles").stat().st_size / 1e6)


# --------------------------------------------------------------------------- terrain
def dem_vrt(cfg):
    from osgeo import gdal
    gdal.UseExceptions()
    p = str(scratch(cfg) / "dem.vrt")
    gdal.BuildVRT(p, [t for t, _ in dem_tiles(cfg["fp"])], srcNodata=-9999, VRTNodata=-9999)
    return p


def tile_bounds(z, x, y):
    s = 2 * WM / 2 ** z
    return -WM + x * s, WM - (y + 1) * s, -WM + (x + 1) * s, WM - y * s


def tiles_for(geom3857, z):
    s = 2 * WM / 2 ** z
    minx, miny, maxx, maxy = geom3857.bounds
    for x in range(int((minx + WM) // s), int((maxx + WM) // s) + 1):
        for y in range(int((WM - maxy) // s), int((WM - miny) // s) + 1):
            if geom3857.intersects(box(*tile_bounds(z, x, y))):
                yield x, y


def terrarium(h):
    """Terrarium PNG bytes, RGB: MapLibre decodes raster-dem from premultiplied pixels, so alpha cannot
    mark no data (alpha 0 destroys RGB); no-data pixels are gap-filled instead."""
    from PIL import Image
    v = h.astype(np.float64) + 32768.0
    r = np.floor(v / 256)
    g = np.floor(v) - r * 256
    bl = np.floor((v - np.floor(v)) * 256)
    img = np.dstack([r, g, bl]).clip(0, 255).astype(np.uint8)
    buf = BytesIO()
    Image.fromarray(img, "RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue()


def gap_fill(h, f, valid, px_m, blend_m):
    """no-data pixels: coarse fill f plus the edge difference (h - f) of the nearest valid pixel, decaying
    over blend_m: continuous at the data edge, no nearest-neighbour streaks far from it."""
    from scipy import ndimage
    if valid.all():
        return h
    if not valid.any():
        return f
    dist, idx = ndimage.distance_transform_edt(~valid, return_indices=True)
    corr = (h - f)[tuple(idx)]
    return np.where(valid, h, f + corr * np.exp(-dist * px_m / blend_m))


def fill_surface(vrt, area, extent, t):
    """coarse gap-fill surface (EPSG:3857, MEM): DEM inside area, outside it nearest-extended and
    smoothed with distance (no cliffs or steps at the data edge in hillshade and 3D terrain)."""
    from osgeo import gdal
    from rasterio import features
    from rasterio.transform import from_origin
    from scipy import ndimage
    res = t["fill_res_m"]
    ds = gdal.Warp("", vrt, format="MEM", dstSRS="EPSG:3857", outputBounds=extent, xRes=res, yRes=res,
                   resampleAlg="average", srcNodata=-9999, dstNodata=-9999)
    h = ds.GetRasterBand(1).ReadAsArray().astype(np.float64)
    gt = ds.GetGeoTransform()
    inside = features.geometry_mask([area], h.shape, from_origin(gt[0], gt[3], res, res), invert=True, all_touched=True)
    valid = inside & (h > -1000)
    dist, idx = ndimage.distance_transform_edt(~valid, return_indices=True)
    near = h[tuple(idx)]
    smooth = ndimage.gaussian_filter(near, sigma=t["fill_smooth_m"] / res)
    w = np.clip(dist * res / t["fill_smooth_m"], 0, 1)
    out = np.where(valid, h, (1 - w) * near + w * smooth).astype(np.float32)
    ds.GetRasterBand(1).WriteArray(out)
    ds.GetRasterBand(1).SetNoDataValue(-32768)
    return ds


def new_mbtiles(path, meta):
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE metadata (name text, value text)")
    db.execute("CREATE TABLE tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob)")
    db.executemany("INSERT INTO metadata VALUES (?, ?)", [(k, str(v)) for k, v in meta.items()])
    return db


def terrain(cfg, R):
    """terrain.pmtiles: tiles touching region ∩ DEM (hillshade, data); terrain_3d.pmtiles: the same plus a
    skirt of gap-filled tiles (buffer skirt_m at maxzoom, doubling per zoom out) for map.setTerrain."""
    from osgeo import gdal
    from rasterio import features
    from rasterio.transform import from_bounds
    t = cfg["terrain"]
    n = t["tile_size"]
    cov = dem_coverage(cfg["fp"], 7854)
    area = gpd.GeoSeries([R.geometry.union_all().intersection(cov)], crs=7854).to_crs(3857).iloc[0]
    # 3D terrain only for the campuses with terrain_3d (Phase 2d: WAITE)
    r3d = R[R.campus_id.map(lambda c: cfg.get("terrain_3d", {}).get(c, False))]
    a3d = gpd.GeoSeries([r3d.geometry.union_all().intersection(cov)], crs=7854).to_crs(3857).iloc[0]
    skirt = {z: a3d.buffer(min(t["skirt_m"] * 2 ** (t["maxzoom"] - z), t["skirt_max_m"]) / math.cos(math.radians(35)))
             for z in range(t["minzoom"], t["maxzoom"] + 1)}
    log.info("terrain_3d: %s", ", ".join(r3d.campus_id) or "none")
    vrt = gdal.Open(dem_vrt(cfg))
    # gap-fill surface over every tile written (all zooms nest in the minzoom tiles) plus the tile margin
    z0, m0 = t["minzoom"], t["fill_margin_px"] * (2 * WM / 2 ** t["minzoom"]) / t["tile_size"]
    tb = np.array([tile_bounds(z0, x, y) for x, y in set(tiles_for(area, z0)) | set(tiles_for(skirt[z0], z0))])
    fill = fill_surface(vrt, area, (tb[:, 0].min() - m0, tb[:, 1].min() - m0, tb[:, 2].max() + m0, tb[:, 3].max() + m0), t)
    ll = gpd.GeoSeries([area], crs=3857).to_crs(4326).total_bounds
    meta = {"name": "campusnav terrain", "format": "png", "type": "baselayer", "minzoom": t["minzoom"],
            "maxzoom": t["maxzoom"], "bounds": ",".join(f"{v:.6f}" for v in ll),
            "description": "Terrarium DEM (AHD m), SA Government LiDAR DEM; outside the DEM / campus regions gap-filled",
            "attribution": "Elevation: ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA)"}
    dbs = {"terrain": new_mbtiles(scratch(cfg) / "terrain.mbtiles", meta),
           "terrain_3d": new_mbtiles(scratch(cfg) / "terrain_3d.mbtiles", meta)}
    cnt = {k: 0 for k in dbs}
    m = t["fill_margin_px"]                     # tiles computed with a margin: gap fill matches across seams
    for z in range(t["minzoom"], t["maxzoom"] + 1):
        sk = shapely.prepared.prep(skirt[z])
        for x, y in sorted(set(tiles_for(skirt[z], z)) | set(tiles_for(area, z))):
            b = tile_bounds(z, x, y)
            px = (b[2] - b[0]) / n
            bb = (b[0] - m * px, b[1] - m * px, b[2] + m * px, b[3] + m * px)
            N = n + 2 * m
            kw = dict(format="MEM", dstSRS="EPSG:3857", outputBounds=bb, width=N, height=N)
            h = gdal.Warp("", vrt, resampleAlg="average", srcNodata=-9999, dstNodata=-9999, **kw).ReadAsArray().astype(np.float64)
            f = gdal.Warp("", fill, resampleAlg="bilinear", **kw).ReadAsArray().astype(np.float64)
            inside = features.geometry_mask([area], (N, N), from_bounds(*bb, N, N), invert=True, all_touched=True)
            valid = inside & (h > -1000)
            out = gap_fill(h, f, valid, px * math.cos(math.radians(35)), t["fill_blend_m"])[m:m + n, m:m + n]
            png = terrarium(out)
            to = (("terrain",) if valid[m:m + n, m:m + n].any() else ()) + (("terrain_3d",) if sk.intersects(box(*b)) else ())
            for k in to:
                dbs[k].execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (z, x, 2 ** z - 1 - y, png))
                cnt[k] += 1
        log.info("terrain z%d: %s tiles so far", z, cnt)
    for k, db in dbs.items():
        db.commit()
        db.close()
        out = cfg["data_dir"] / f"{k}.pmtiles"
        out.unlink(missing_ok=True)
        subprocess.run([str(cfg["pmtiles_cli"]), "convert", str(scratch(cfg) / f"{k}.mbtiles"), str(out)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("%s.pmtiles: %d tiles, %.1f MB", k, cnt[k], out.stat().st_size / 1e6)


# --------------------------------------------------------------------------- contours
def contours(cfg, R):
    from osgeo import gdal, ogr, osr
    c = cfg["contours"]
    cov = dem_coverage(cfg["fp"], 7854)
    vrt = dem_vrt(cfg)
    res = c["resolution_m"]
    for r in R.itertuples():
        area = r.geometry.intersection(cov)
        out = cfg["data_dir"] / "campus" / r.campus_id / "contours.geojson"
        out.parent.mkdir(parents=True, exist_ok=True)
        if r.campus_id not in c["interval_m"]:  # Phase 2g: contours only for the configured campuses (WAITE)
            out.unlink(missing_ok=True)
            continue
        if area.is_empty:
            log.warning("%s: no DEM coverage, no contours", r.campus_id)
            out.unlink(missing_ok=True)
            continue
        minx, miny, maxx, maxy = area.buffer(2 * res).bounds
        ds = gdal.Warp("", vrt, format="MEM", outputBounds=(minx, miny, maxx, maxy), xRes=res, yRes=res,
                       resampleAlg="average", srcNodata=-9999, dstNodata=-9999)
        iv = float(c["interval_m"][r.campus_id])
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(7854)
        mem = ogr.GetDriverByName("MEM").CreateDataSource("c")
        lyr = mem.CreateLayer("c", srs, ogr.wkbLineString)
        lyr.CreateField(ogr.FieldDefn("ele", ogr.OFTReal))
        gdal.ContourGenerateEx(ds.GetRasterBand(1), lyr, options=[f"LEVEL_INTERVAL={iv}", "ELEV_FIELD=ele", "NODATA=-9999"])
        lyr.ResetReading()
        rows = [(f.GetField("ele"), shapely.from_wkb(bytes(f.GetGeometryRef().ExportToWkb()))) for f in lyr]
        g = gpd.GeoDataFrame({"ele": [e for e, _ in rows]}, geometry=[s for _, s in rows], crs=7854)
        g["geometry"] = g.geometry.intersection(area).simplify(c["simplify_m"])
        g = g[~g.geometry.is_empty & (g.length > 2 * res)].explode(index_parts=False)
        g["ele"] = g["ele"].round(2)
        g["index"] = (np.round(g["ele"] / iv).astype(int) % c["index_every"]) == 0
        g.to_crs(4326).to_file(out, driver="GeoJSON", layer_options={"COORDINATE_PRECISION": 6, "RFC7946": "YES"})
        log.info("%s: %d contours every %g m (%.1f-%.1f m), %.0f kB", r.campus_id, len(g), iv,
                 g.ele.min(), g.ele.max(), out.stat().st_size / 1e3)


# --------------------------------------------------------------------------- buildings + ground_m
BCOLS = ["bldg_uid", "campus", "bldg_no", "bldg_name", "name_src", "au_building", "floors", "floors_src", "height_m",
         "height_src", "status", "zone"]


def indoor(cfg):
    """(L1 outline in EPSG:7854, indoor top above L1 floor in m) of the P Building pilot from data/levels.json."""
    lv = json.loads((cfg["data_dir"] / "levels.json").read_text(encoding="utf-8"))
    g = next(l["outline"] for l in lv["levels"] if l["level"] == 1)
    top = max(l["z_floor"] + l["storey_height"] for l in lv["levels"]) - min(l["z_floor"] for l in lv["levels"])
    return gpd.GeoSeries([shapely.geometry.shape(g)], crs=4326).to_crs(7854).iloc[0], round(float(top), 2)


def extrusion(cfg, B, pilot_cid):
    """has_indoor (footprint overlapping the pilot L1 outline most, >= 50 % of it), extrude_m, extrude_src."""
    E = cfg["buildings"]
    B["has_indoor"] = None
    if pilot_cid:
        outline, top = indoor(cfg)
        ov = B.geometry.intersection(outline).area
        if len(B) and ov.max() >= 0.5 * outline.area:
            B.loc[ov.idxmax(), "has_indoor"] = "P"
    h, fl = B["height_m"].astype(float), B["floors"].astype(float)
    B["extrude_src"] = np.where(h > 0, "height_m", np.where(fl > 0, "floors", "default"))
    B["extrude_m"] = np.where(h > 0, h, np.where(fl > 0, fl * E["storey_height_m"],
                                                  E["default_floors"] * E["storey_height_m"])).round(1)
    if pilot_cid and B["has_indoor"].notna().any():
        k = B.index[B["has_indoor"].notna()][0]
        B.loc[k, ["extrude_m", "extrude_src"]] = [top, "indoor"]
    return B


def ground(ds, geom, min_cover):
    """(ground_m, ground_src, DEM cover fraction): median of the DEM pixels inside geom."""
    from rasterio import features
    from rasterio.mask import mask
    a, tr = mask(ds, [geom], crop=True, filled=False)
    inside = features.geometry_mask([geom], a.shape[1:], tr, invert=True)
    if not inside.any():
        inside = features.geometry_mask([geom], a.shape[1:], tr, invert=True, all_touched=True)
    v = a[0].data[inside & ~np.ma.getmaskarray(a[0]) & (a[0].data > -1000)]
    cover = len(v) / inside.sum() if inside.any() else 0.0
    if cover >= min_cover and len(v):
        return round(float(np.median(v)), 2), "dem", round(cover, 3)
    return None, "none", round(cover, 3)


def roof(ds, geom, extrude_m, min_m):
    """Phase 2e: (roof_ahd, ground_ctr_m, ground_min, ground_max) or Nones. ground_ctr_m: DEM at the centroid as
    MapLibre 6.21 computes it (fill-extrusion a_centroid: mean of all ring vertices without the closing one, per
    polygon; largest part of a MultiPolygon); roof_ahd = max DEM inside + max(extrude_m, min_m)."""
    from rasterio.mask import mask
    part = max(getattr(geom, "geoms", [geom]), key=lambda q: q.area)
    xy = np.vstack([np.asarray(r.coords)[:-1] for r in [part.exterior, *part.interiors]])
    c = xy.mean(axis=0)
    cz = float(next(ds.sample([tuple(c)]))[0])
    a, _ = mask(ds, [geom], crop=True, filled=False)
    v = a.compressed()
    v = v[v > -1000]
    if cz < -1000 or not len(v):
        return None, None, None, None
    lo, hi = float(v.min()), float(v.max())
    return round(hi + max(float(extrude_m), min_m), 2), round(cz, 2), round(lo, 2), round(hi, 2)


def roof_fields(cfg, ds, cid, X, label):
    """roof_ahd + ground_ctr_m columns (null outside buildings.roof_ahd_campuses or without ground_m);
    returns the QA summary (count, downhill gaps >= roof_gap_max_m, largest uphill correction)."""
    E = cfg["buildings"]
    X["roof_ahd"], X["ground_ctr_m"] = None, None
    if cid not in E.get("roof_ahd_campuses", []):
        return None
    rows, gaps = [], []
    for i, r in zip(X.index, X.itertuples()):
        if r.ground_src != "dem":
            continue
        ra, gc, lo, hi = roof(ds, r.geometry, r.extrude_m, E["display_min_m"])
        if ra is None:
            continue
        X.at[i, "roof_ahd"], X.at[i, "ground_ctr_m"] = ra, gc
        rows.append((hi - gc, gc - lo))
        if gc - lo >= E["roof_gap_max_m"]:
            gaps.append(f"{getattr(r, 'src_id', None) or getattr(r, 'bldg_uid', '?')} ({gc - lo:.1f} m)")
    X["roof_ahd"], X["ground_ctr_m"] = X["roof_ahd"].astype(float), X["ground_ctr_m"].astype(float)  # numbers, not strings
    up = sorted(u for u, _ in rows)
    s = {"n": len(rows), "of": len(X), "gaps": gaps, "up_max": round(up[-1], 1) if up else 0,
         "up_gt1": sum(u > 1 for u in up), "up_gt3": sum(u > 3 for u in up),
         "down_max": round(max((d for _, d in rows), default=0), 1)}
    log.info("%s %s: roof_ahd for %d of %d (uphill correction max %.1f m, > 1 m: %d, > 3 m: %d; downhill gap max "
             "%.1f m, >= %g m: %s)", cid, label, s["n"], s["of"], s["up_max"], s["up_gt1"], s["up_gt3"], s["down_max"],
             E["roof_gap_max_m"], ", ".join(gaps) or "none")
    return s


PCOLS = ["src_id", "geom_src", "osm_name", "floors", "floors_src", "height_m", "height_src", "ground_m", "ground_src",
         "has_indoor", "extrude_m", "extrude_src", "roof_ahd", "ground_ctr_m"]
PUBLIC_FLOORS = {"osm_levels", "est_ms_height", "est_osm_height"}  # floors from OSM / MS only


def public_buildings(cfg, cid, B):
    """Raw OSM / MS footprints referenced by the campus buildings (ref_ids), deduplicated; EPSG:7854."""
    wd = cfg["fp"]["_paths"]["work_dir"]
    og = wd / "osm" / f"{cid}_osm_levels.gpkg"  # osm_buildings + osm_lookup (OSM ways fetched by id, s05)
    o = pd.concat([gpd.read_file(og, layer=l)[["osm_id", "name", "geometry"]] for l in ("osm_buildings", "osm_lookup")
                   if l in pyogrio.list_layers(og)[:, 0]]).drop_duplicates("osm_id").to_crs(7854).set_index("osm_id")
    m = gpd.read_file(wd / "ms" / f"{cid}_ms.gpkg", layer="ms").to_crs(7854).set_index("ms_id")
    rows, dropped = {}, 0
    for r in B.itertuples():
        refs = [x.strip() for x in str(r.ref_ids or "").split(";") if x.strip() and x.strip() != "None"]
        dropped += not refs
        for ref in refs:
            if ref in rows:
                continue  # merged / split / shared: each raw footprint once
            if ref.startswith("OSM:") and ref[4:] in o.index:
                src, geom, name = "OSM", o.geometry[ref[4:]], o["name"][ref[4:]]
            elif ref in m.index:
                src, geom, name = "MS", m.geometry[ref], ""
            else:
                log.warning("%s: %s not in the OSM / MS caches - skipped", cid, ref)
                continue
            fl = r.floors if r.floors_src in PUBLIC_FLOORS and r.floors == r.floors else None
            ms_h = r.height_src in ("ms_estimate", "osm") and r.height_m == r.height_m
            rows[ref] = {"src_id": ref, "geom_src": src, "osm_name": name if isinstance(name, str) else "",
                         "floors": fl, "floors_src": r.floors_src if fl else "",
                         "height_m": r.height_m if ms_h else None, "height_src": r.height_src if ms_h else "",
                         "geometry": geom}
    P = gpd.GeoDataFrame(list(rows.values()), geometry="geometry", crs=7854)
    return resolve_overlaps(cfg, P) + (dropped,)


def resolve_overlaps(cfg, P):
    """Phase 2d overlap rule: OSM before MS, larger before smaller; each next footprint minus the union of the
    ones kept (parts < 1 m2 removed), dropped if < overlap_keep_min_share of it or < overlap_keep_min_m2 remains.
    Returns (P without overlaps, changes)."""
    E = cfg["buildings"]
    P = P.assign(_o=(P.geom_src != "OSM").astype(int), _a=-P.area).sort_values(["_o", "_a", "src_id"])
    kept, geoms, changes = [], [], []
    for i, r in zip(P.index, P.itertuples()):
        g = shapely.make_valid(r.geometry)
        hit = [j for j, k in enumerate(geoms) if k.intersects(g) and k.intersection(g).area > 0.01]
        if hit:
            d = shapely.make_valid(g.difference(shapely.union_all([geoms[j] for j in hit])))
            parts = [q for q in getattr(d, "geoms", [d]) if q.geom_type == "Polygon" and q.area >= 1]
            d = shapely.union_all(parts) if parts else shapely.Polygon()
            against = ", ".join(P.src_id.iloc[kept[j]] for j in hit)
            if d.area < E["overlap_keep_min_share"] * g.area or d.area < E["overlap_keep_min_m2"]:
                changes.append({"src_id": r.src_id, "action": "dropped", "area_m2": round(g.area, 1),
                                "kept_m2": round(d.area, 1), "against": against})
                continue
            changes.append({"src_id": r.src_id, "action": "clipped", "area_m2": round(g.area, 1),
                            "kept_m2": round(d.area, 1), "against": against})
            g = d
        kept.append(P.index.get_loc(i))
        geoms.append(g)
    out = P.iloc[kept].copy()
    out["geometry"] = geoms
    return out.drop(columns=["_o", "_a"]).sort_index(), changes


def used(X, cols):
    """cols without the Phase 2e roof columns where they are all null (campuses without roof_ahd)."""
    return [c for c in cols if c not in ("roof_ahd", "ground_ctr_m") or X[c].notna().any()]


def buildings(cfg, R):
    import rasterio
    out_dir, summ = cfg["fp"]["_paths"]["out_dir"], {}
    with rasterio.open(dem_vrt(cfg)) as ds:
        for cid in R.campus_id:
            bp = out_dir / f"{cid}_buildings.gpkg"
            out = cfg["data_dir"] / "campus" / cid / "buildings.geojson"
            if not bp.exists():
                log.warning("%s: no footprints (step 07) - no buildings.geojson", cid)
                continue
            B = gpd.read_file(bp, layer="buildings").to_crs(7854)
            g = [ground(ds, geom, cfg["buildings"]["ground_min_cover"]) for geom in B.geometry]
            B["ground_m"], B["ground_src"], B["dem_cover"] = zip(*g) if g else ([], [], [])
            B = extrusion(cfg, B, cid == "MAWSON_LAKES")
            roof_full = roof_fields(cfg, ds, cid, B, "full")
            cols = [c for c in BCOLS if c in B] + ["ground_m", "ground_src", "dem_cover", "has_indoor", "extrude_m",
                                                  "extrude_src", "roof_ahd", "ground_ctr_m"]
            B[used(B, cols) + ["geometry"]].to_crs(4326).to_file(out, driver="GeoJSON",
                                                         layer_options={"COORDINATE_PRECISION": 7, "RFC7946": "YES"})
            P, changes, dropped = public_buildings(cfg, cid, B)
            for c in changes:
                log.info("%s: overlap %s %s (%.1f -> %.1f m2, against %s)", cid, c["action"], c["src_id"],
                         c["area_m2"], c["kept_m2"], c["against"])
            g = [ground(ds, geom, cfg["buildings"]["ground_min_cover"]) for geom in P.geometry]
            P["ground_m"], P["ground_src"], _ = zip(*g) if g else ([], [], [])
            P = extrusion(cfg, P, cid == "MAWSON_LAKES")
            roof_pub = roof_fields(cfg, ds, cid, P, "public")
            pout = out.with_name("buildings_public.geojson")
            P[used(P, PCOLS) + ["geometry"]].to_crs(4326).to_file(pout, driver="GeoJSON",
                                                          layer_options={"COORDINATE_PRECISION": 7, "RFC7946": "YES"})
            ov = P.sindex.query(P.geometry, predicate="intersects")
            ov = [(a, b) for a, b in ov.T if a < b and P.geometry.iloc[a].intersection(P.geometry.iloc[b]).area > 1]
            log.info("%s: public %d footprints (OSM %d, MS %d) from %d buildings (%d without OSM / MS ref dropped), "
                     "%d overlapping pairs, %.0f kB -> %s", cid, len(P), (P.geom_src == "OSM").sum(),
                     (P.geom_src == "MS").sum(), len(B), dropped, len(ov), pout.stat().st_size / 1e3, pout.name)
            miss = B[B.ground_src == "none"]
            summ[cid] = {"n": len(B), "ground": int((B.ground_src == "dem").sum()),
                         "public": {"n": len(P), "osm": int((P.geom_src == "OSM").sum()), "ms": int((P.geom_src == "MS").sum()),
                                    "dropped_no_ref": dropped, "overlaps": len(ov), "osm_name": int((P.osm_name != "").sum()),
                                    "floors": int(P.floors.notna().sum()), "height": int(P.height_m.notna().sum()),
                                    "default": int((P.extrude_src == "default").sum()), "overlap_fix": changes,
                                    "kb": round(pout.stat().st_size / 1e3, 1)},
                         "extrude": {k: int(v) for k, v in B.extrude_src.value_counts().items()},
                         "extrude_campus": {k: int(v) for k, v in B[B.zone == "campus"].extrude_src.value_counts().items()},
                         "roof": {"full": roof_full, "public": roof_pub},
                         "partial": int(((B.dem_cover < 1) & (B.ground_src == "dem")).sum()),
                         "missing": [f"{u} ({z}, DEM cover {c:.0%})" for u, z, c in zip(miss.bldg_uid, miss.zone, miss.dem_cover)]}
            log.info("%s: %d buildings, ground_m %d, partly covered %d, without ground_m %d -> %s",
                     cid, len(B), summ[cid]["ground"], summ[cid]["partial"], len(miss), out.name)
    (scratch(cfg) / "buildings_ground.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")


# --------------------------------------------------------------------------- outdoor network (Phase 2f)
def outdoor(cfg, R):
    """build_outdoor.py per campus with outdoor_routing; P entrances (graph.json, level 1) on the pilot campus."""
    from build_outdoor import build
    g = json.loads((cfg["data_dir"] / "graph.json").read_text(encoding="utf-8"))
    ents = [g["nodes"][i][:2] for i in g["entrances"] if g["nodes"][i][2] == 1]
    summ = {}
    for r in R.itertuples():
        if not cfg.get("outdoor_routing", {}).get(r.campus_id):
            continue
        bbox = gpd.GeoSeries([r.geometry], crs=7854).to_crs(4326).total_bounds
        summ[r.campus_id] = {}
        build(cfg, r.campus_id, bbox, cfg["data_dir"], scratch(cfg), ents if r.campus_id == "MAWSON_LAKES" else [],
              summ[r.campus_id])
    (scratch(cfg) / "outdoor_summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")


# --------------------------------------------------------------------------- campuses + QA
def p_ground(cfg):
    """median DEM (AHD) inside the P Building L1 outline (data/levels.json)."""
    import rasterio
    from rasterio.mask import mask
    lv = json.loads((cfg["data_dir"] / "levels.json").read_text(encoding="utf-8"))
    g = next(l["outline"] for l in lv["levels"] if l["level"] == 1)
    geom = gpd.GeoSeries([shapely.geometry.shape(g)], crs=4326).to_crs(7854).iloc[0]
    with rasterio.open(dem_vrt(cfg)) as ds:
        a, _ = mask(ds, [geom], crop=True, filled=False)
    v = a.compressed()
    v = v[v > -1000]
    return round(float(np.median(v)), 2) if len(v) else None


def campuses(cfg, R):
    cov = dem_coverage(cfg["fp"], 7854)
    out, L = [], ["# App data (Phase 2b) - QA report\n",
                  "Terrain and contours cover region (aoi_dem) ∩ DEM. Gaps = region without DEM coverage.\n",
                  "| campus | region | region ha | without DEM ha | campus (AOI) without DEM ha | contour lines |",
                  "|---|---|---|---|---|---|"]
    pg = p_ground(cfg)
    z1 = next(l["z_floor"] for l in json.loads((cfg["data_dir"] / "levels.json").read_text(encoding="utf-8"))["levels"]
              if l["level"] == 1)  # 0 since Phase 2c (raw 18 m: z_raw_offset)
    for r in R.itertuples():
        gap = r.geometry.difference(cov)
        bgap = r.boundary.difference(cov)
        ll = gpd.GeoSeries([r.geometry], crs=7854).to_crs(4326)
        c = ll.iloc[0].centroid
        e = {"id": r.campus_id, "name": cfg["names"][r.campus_id],
             "center": [round(c.x, 6), round(c.y, 6)],
             "bbox": [round(v, 5) for v in ll.total_bounds],
             "aoi_bbox": [round(v, 5) for v in gpd.GeoSeries([r.boundary], crs=7854).to_crs(4326).total_bounds],
             "dem_coverage": round(1 - gap.area / r.geometry.area, 3),
             "contour_interval_m": cfg["contours"]["interval_m"].get(r.campus_id),
             "enabled": r.campus_id in cfg["enabled_campuses"],
             "terrain_3d": cfg.get("terrain_3d", {}).get(r.campus_id, False),
             "outdoor_routing": cfg.get("outdoor_routing", {}).get(r.campus_id, False),
             "buildings": f"campus/{r.campus_id}/buildings.geojson",
             "buildings_public": f"campus/{r.campus_id}/buildings_public.geojson"}
        if e["contour_interval_m"]:  # Phase 2g: contours only where configured (WAITE)
            e["contours"] = f"campus/{r.campus_id}/contours.geojson"
        else:
            del e["contour_interval_m"]
        if e["outdoor_routing"]:
            e["outdoor_graph"] = f"campus/{r.campus_id}/outdoor_graph.json"
        if r.campus_id == "MAWSON_LAKES":
            e["pilot"] = {"building": "P", "ground_m": pg, "z_offset_m": None if pg is None else round(pg - z1, 2),
                          "note": "pilot floor heights (levels.json z_floor, L1 = 0) are not AHD: "
                                  "AHD = z + z_offset_m (ground_m: median DEM inside the anchored L1 outline)"}
        out.append(e)
        cp = cfg["data_dir"] / "campus" / r.campus_id / "contours.geojson"
        L.append(f"| {r.campus_id} | {r.src} | {r.geometry.area / 1e4:.1f} | {gap.area / 1e4:.2f} | "
                 f"{bgap.area / 1e4:.2f} | {len(json.loads(cp.read_text(encoding='utf-8'))['features']) if cp.exists() else 'none'} |")
    covg = gpd.GeoDataFrame({"campus_id": R.campus_id, "area_ha": (R.geometry.intersection(cov).area / 1e4).round(1)},
                            geometry=R.geometry.intersection(cov).simplify(1), crs=7854)
    covg.to_crs(4326).to_file(cfg["data_dir"] / "dem_coverage.geojson", driver="GeoJSON",
                              layer_options={"COORDINATE_PRECISION": 6, "RFC7946": "YES"})
    bs = json.loads((scratch(cfg) / "buildings_ground.json").read_text(encoding="utf-8"))         if (scratch(cfg) / "buildings_ground.json").exists() else {}
    if bs:
        L += ["", "## Building ground heights (data/campus/<ID>/buildings.geojson, local only)", "",
              f"ground_m = median DEM inside the footprint if the DEM covers >= {cfg['buildings']['ground_min_cover']:.0%}"
              " of it (partly covered: the covered part), else null / ground_src none.", "",
              "| campus | buildings | with ground_m | of them partly covered | without ground_m |", "|---|---|---|---|---|"]
        L += [f"| {k} | {v['n']} | {v['ground']} | {v['partial']} | {len(v['missing'])} |" for k, v in bs.items()]
        L += [f"- {k} without ground_m: {', '.join(v['missing'])}" for k, v in bs.items() if v["missing"]]
        E = cfg["buildings"]
        L += ["", "## Building extrusion heights (Phase 2c)", "",
              f"extrude_m = height_m > floors x {E['storey_height_m']} m > default {E['default_floors']} floors"
              f" ({E['default_floors'] * E['storey_height_m']:.1f} m); indoor = top of the indoor data (P).", "",
              "| campus | campus zone: height_m | floors | default | indoor | all buildings: default |", "|---|---|---|---|---|---|"]
        L += [f"| {k} | {v.get('extrude_campus', {}).get('height_m', 0)} | {v.get('extrude_campus', {}).get('floors', 0)} | "
              f"{v.get('extrude_campus', {}).get('default', 0)} | {v.get('extrude_campus', {}).get('indoor', 0)} | "
              f"{v.get('extrude', {}).get('default', 0)} of {v['n']} |" for k, v in bs.items()]
        L += ["", "## Buildings on 3D terrain (Phase 2e)", "",
              "roof_ahd = max DEM inside the footprint + displayed height; ground_ctr_m = DEM at the MapLibre centroid;"
              " with 3D terrain on the app extrudes roof_ahd - ground_ctr_m (base 0: walls from 10 m below the centroid"
              f" ground). The downhill gap (ground_ctr_m - min DEM) must stay < {E['roof_gap_max_m']} m.", "",
              "| campus | variant | with roof_ahd | uphill correction max m | > 1 m | > 3 m | downhill gap max m | gaps >= limit |",
              "|---|---|---|---|---|---|---|---|"]
        L += [f"| {k} | {var} | {r['n']} of {r['of']} | {r['up_max']} | {r['up_gt1']} | {r['up_gt3']} | {r['down_max']} | "
              f"{', '.join(r['gaps']) or 'none'} |" for k, v in bs.items() for var, r in v.get("roof", {}).items() if r]
        L += ["", "## Public building variant (data/campus/<ID>/buildings_public.geojson, committable, ODbL)", "",
              "Raw OSM ways / MS footprints named in ref_ids (merges and splits undone, PDF-only shapes dropped),"
              " OSM name only, floors / heights from OSM / MS only; fields: " + ", ".join(PCOLS) + ".", "",
              "| campus | footprints | OSM | MS | buildings without OSM / MS ref (dropped) | with OSM name | floors |"
              " height_m | default height | overlapping pairs | kB |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        L += [f"| {k} | {p['n']} | {p['osm']} | {p['ms']} | {p['dropped_no_ref']} | {p['osm_name']} | {p['floors']} | "
              f"{p['height']} | {p['default']} | {p['overlaps']} | {p['kb']} |"
              for k, v in bs.items() if (p := v.get('public'))]
        L += ["", "### Overlap rule (Phase 2d)", "",
              "OSM before MS, larger before smaller; each next footprint minus the ones kept; dropped if less than"
              f" {E['overlap_keep_min_share']:.0%} or {E['overlap_keep_min_m2']} m2 of it remains.", "",
              "| campus | footprint | action | area m2 | kept m2 | overlapped |", "|---|---|---|---|---|---|"]
        L += [f"| {k} | {c['src_id']} | {c['action']} | {c['area_m2']} | {c['kept_m2']} | {c['against']} |"
              for k, v in bs.items() for c in v.get("public", {}).get("overlap_fix", [])]
    doc = {"default": cfg["default_campus"], "min_zoom_extra_levels": cfg["min_zoom_extra_levels"],
           "floor_gap_m": cfg["floor_gap_m"], "scans": cfg.get("scans", []), "campuses": out,
           "attribution": {"basemap": "© OpenStreetMap contributors, Protomaps",
                           "terrain": "Elevation: ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA)"}}
    (cfg["data_dir"] / "campuses.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    L += ["", f"- P Building ground (median DEM inside the anchored L1 outline): {pg} m AHD; "
               f"z_offset_m = {pg} - {z1} (L1 z_floor)",
          "- No data cannot be transparent in raster-dem (MapLibre decodes premultiplied pixels: alpha 0"
          " destroys the elevation). terrain.pmtiles (hillshade) holds only tiles touching region ∩ DEM;"
          " pixels outside region ∩ DEM in those tiles are gap-filled (coarse smoothed surface + decaying"
          " edge difference). terrain_3d.pmtiles adds a skirt of gap-filled tiles so the 3D view has no"
          " cliffs at the data edge. Gap-filled areas are a smooth surface, not elevation data;"
          " data/dem_coverage.geojson shows where terrain and contours are elevation data.", ""]
    for n in ("basemap/overview.pmtiles", "basemap/campus.pmtiles", "terrain.pmtiles", "terrain_3d.pmtiles"):
        p = cfg["data_dir"] / n
        L.append(f"- data/{n}: {p.stat().st_size / 1e6:.1f} MB" if p.exists() else f"- data/{n}: missing")
    so = scratch(cfg) / "outdoor_summary.json"
    for k, v in (json.loads(so.read_text(encoding="utf-8")) if so.exists() else {}).items():
        L += ["", f"## Outdoor walking network (Phase 2f): {k}", "",
              f"OSM {v['osm_timestamp']}: {v['osm_ways']} candidate ways; {v['components']} components before keeping the"
              f" largest ({v['largest_share']:.0%} of the nodes); {v['joining_ways']} ways of"
              f" {' / '.join(v.get('join_highways', ['residential', 'tertiary', 'unclassified']))} joining components. Graph: {v['nodes']} nodes, {v['edges']} edges, {v['vertices']} vertices,"
              f" {v['km']} km, {v['steps_edges']} steps edges, {v['bridge_edges']} bridge edges; z {v['z_min']} -"
              f" {v['z_max']} m AHD ({v.get('z_filled_edges', 0)} edges outside the DEM take z from their"
              f" neighbours); {v['kb']} kB.",
              (f"- P entrance connectors (m): {v['connectors']}; longer than {cfg['outdoor']['connector_flag_m']} m:"
               f" {v['connectors_flagged'] or 'none'}; " if v["connectors"] else "- No indoor data (Phase 2h: outdoor only); ")
              + f"OSM entrance nodes connected: {v['osm_entrances']}"]
    qa = cfg["fp"]["_paths"]["out_dir"] / "qa" / "app_data_report.md"
    qa.parent.mkdir(parents=True, exist_ok=True)
    qa.write_text("\n".join(L) + "\n", encoding="utf-8")
    log.info("campuses.json: %d campuses; P ground %s m; report %s", len(out), pg, qa.name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--steps", nargs="*", default=STEPS, choices=STEPS)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = load()
    R = regions(cfg)
    for s in a.steps:
        if s != "regions":
            globals()[s](cfg, R)


if __name__ == "__main__":
    main()
