"""Step 02 - Microsoft GlobalMLBuildingFootprints for each campus AOI + buffer.

Reads the dataset-links.csv (country x Bing level-9 quadkey -> .csv.gz of line-delimited GeoJSON),
downloads only the tiles intersecting each campus (cached in _work/ms/tiles), clips to
AOI buffer + margin and writes _work/ms/<ID>_ms.gpkg (layer ms, EPSG:8059) with
ms_id, height (m, -1 = none), confidence (-1 = none).
Licence: ODbL - attribute "Microsoft Building Footprints, ODbL" wherever the result is published.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
from pathlib import Path

import geopandas as gpd
import mercantile
import requests
from shapely.geometry import box, shape

from fpcommon import aoi_path, cli, campuses, clean, log, wd, run


def get_links(cfg) -> list[dict]:
    p = wd(cfg, "ms", "dataset-links.csv")
    if not p.exists():
        log.info("download %s", cfg["ms"]["links_url"])
        r = requests.get(cfg["ms"]["links_url"], timeout=300)
        r.raise_for_status()
        p.write_bytes(r.content)
    rows = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))))
    if not rows:
        raise RuntimeError("empty dataset-links.csv")
    keys = {k.lower().replace(" ", ""): k for k in rows[0].keys()}
    need = {"location": None, "quadkey": None, "url": None}
    for want in need:
        need[want] = next((v for k, v in keys.items() if want in k), None)
    if None in need.values():
        raise RuntimeError(f"unexpected columns in dataset-links.csv: {list(rows[0].keys())}")
    return [{"location": r[need["location"]], "quadkey": str(r[need["quadkey"]]).strip(), "url": r[need["url"]]}
            for r in rows]


def tile_file(cfg, url: str, qk: str) -> Path:
    p = wd(cfg, "ms", "tiles", f"{qk}_{Path(url).name}")
    if not p.exists():
        log.info("  download tile %s", qk)
        with requests.get(url, stream=True, timeout=600) as r:
            r.raise_for_status()
            tmp = p.with_suffix(".part")
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            tmp.replace(p)
    return p


def iter_features(path: Path):
    op = gzip.open if path.suffix == ".gz" or path.name.endswith(".csv.gz") else open
    with op(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("{"):
                yield json.loads(line)


def campus_bbox_ll(cfg, c):
    crs = cfg["crs_work"]
    margin = cfg["ms"]["extra_margin_m"]
    ap = aoi_path(cfg, c["id"])
    if ap.exists():
        g = gpd.read_file(ap, layer="aoi_buffer").to_crs(crs).buffer(margin)
    else:
        log.warning("%s: no AOI yet - using center + search radius", c["id"])
        g = gpd.GeoSeries.from_xy([c["center"][0]], [c["center"][1]], crs=4326).to_crs(crs) \
            .buffer(c.get("search_radius_m", 1000) + cfg["buffer_m"] + margin)
    return g.to_crs(4326).total_bounds, g.iloc[0]


def main():
    a, cfg = cli(__doc__)
    links = [r for r in get_links(cfg) if r["location"].lower() == cfg["ms"]["location"].lower()]
    log.info("%d link rows for %s", len(links), cfg["ms"]["location"])
    z = cfg["ms"]["quadkey_zoom"]
    for c in campuses(cfg, a.campus):
        bb, clip_geom = campus_bbox_ll(cfg, c)
        qks = {mercantile.quadkey(t) for t in mercantile.tiles(*bb, zooms=z)}
        rows = [r for r in links if any(r["quadkey"].startswith(q) or q.startswith(r["quadkey"]) for q in qks)]
        log.info("%s: quadkeys %s -> %d files", c["id"], sorted(qks), len(rows))
        bbox_geom = box(*bb)
        feats, seen = [], set()
        for r in rows:
            for ft in iter_features(tile_file(cfg, r["url"], r["quadkey"])):
                g = shape(ft["geometry"])
                if not g.intersects(bbox_geom):
                    continue
                wkb = g.wkb
                if wkb in seen:
                    continue
                seen.add(wkb)
                pr = ft.get("properties") or {}
                feats.append({"height": float(pr.get("height", -1) or -1),
                              "confidence": float(pr.get("confidence", -1) or -1), "geometry": g})
        if not feats:
            log.error("%s: no MS footprints found", c["id"])
            continue
        gdf = gpd.GeoDataFrame(feats, geometry="geometry", crs=4326).to_crs(cfg["crs_work"])
        gdf = gdf[gdf.intersects(clip_geom)].copy()
        gdf["geometry"] = gdf.geometry.apply(clean)
        gdf.insert(0, "ms_id", [f"{c['id']}_MS{i:05d}" for i in range(len(gdf))])
        out = wd(cfg, "ms", f"{c['id']}_ms.gpkg")
        out.unlink(missing_ok=True)
        gdf.to_file(out, layer="ms", driver="GPKG")
        log.info("%s: %d MS footprints -> %s (heights: %d)", c["id"], len(gdf), out.name, (gdf.height > 0).sum())


if __name__ == "__main__":
    run(main)
