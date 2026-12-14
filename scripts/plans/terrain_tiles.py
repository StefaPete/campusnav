"""Ground heights where the local DEM has no coverage: AWS Terrain Tiles (terrarium PNG, z15, no auth; network at build time)
mosaicked around a footprint and written as a GeoTIFF in EPSG:7854 (local, gitignored: gis/plans/<code>/).

  python scripts/plans/terrain_tiles.py <code> <footprint.gpkg> [--pad 150]

height m = R * 256 + G + B / 256 - 32768 (terrarium). Coarser than the 50 cm DEM (z15: about 4 m px; source SRTM / national
DEMs): flagged in the build report.
"""
import argparse
import io
import math
import urllib.request
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, calculate_default_transform, reproject

URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
Z = 15
ROOT = Path(__file__).resolve().parents[2]


def tile_xy(lon, lat, z=Z):
    n = 2 ** z
    s = math.sin(math.radians(lat))
    return int((lon + 180) / 360 * n), int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("footprint", type=Path)
    ap.add_argument("--pad", type=float, default=150.0)
    a = ap.parse_args()
    fp = gpd.read_file(a.footprint).to_crs(7854)
    w, s, e, n = gpd.GeoSeries([fp.union_all().buffer(a.pad)], crs=7854).to_crs(4326).total_bounds
    x0, y0 = tile_xy(w, n)
    x1, y1 = tile_xy(e, s)
    rows = []
    for y in range(y0, y1 + 1):
        row = []
        for x in range(x0, x1 + 1):
            req = urllib.request.Request(URL.format(z=Z, x=x, y=y), headers={"User-Agent": "campusnav-build"})
            im = np.asarray(Image.open(io.BytesIO(urllib.request.urlopen(req, timeout=60).read())).convert("RGB"), dtype=float)
            row.append(im[..., 0] * 256 + im[..., 1] + im[..., 2] / 256 - 32768)
        rows.append(np.hstack(row))
    h = np.vstack(rows).astype("float32")
    world = 2 * math.pi * 6378137
    m = lambda t: t / 2 ** Z * world - world / 2  # noqa: E731
    src_t = from_bounds(m(x0), -m(y1 + 1), m(x1 + 1), -m(y0), h.shape[1], h.shape[0])
    t, W, H = calculate_default_transform(3857, 7854, h.shape[1], h.shape[0], m(x0), -m(y1 + 1), m(x1 + 1), -m(y0), resolution=2.0)
    out = np.full((H, W), np.nan, dtype="float32")
    reproject(h, out, src_transform=src_t, src_crs=3857, dst_transform=t, dst_crs=7854, resampling=Resampling.bilinear, dst_nodata=np.nan)
    path = ROOT / "gis" / "plans" / a.code / f"{a.code}_terrain.tif"
    with rasterio.open(path, "w", driver="GTiff", width=W, height=H, count=1, dtype="float32", crs="EPSG:7854", transform=t, nodata=np.nan) as d:
        d.write(out, 1)
    print(f"wrote {path} ({(y1 - y0 + 1) * (x1 - x0 + 1)} tiles z{Z}); median over the footprint area box {np.nanmedian(out):.2f} m")


if __name__ == "__main__":
    main()
