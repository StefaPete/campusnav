"""Build a synthetic test case (PDF campus map, MS footprints, AOI, GCPs, CityJSON) to exercise the pipeline.
usage: python tests/make_synthetic.py <test_root>
"""
import json
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pymupdf
import pyproj
import yaml
from shapely import affinity
from shapely.geometry import box

root = Path(sys.argv[1]).resolve()
(root / "data/campusMap_PDF").mkdir(parents=True, exist_ok=True)
(root / "data/3dCityModel").mkdir(parents=True, exist_ok=True)
(root / "data/footprints/AOI").mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(1)
X0, Y0 = pyproj.Transformer.from_crs(4326, 8059, always_xy=True).transform(138.6105, -34.8085)

def R(x, y, w, h):
    return box(X0 + x, Y0 + y, X0 + x + w, Y0 + y + h)

truth = {  # current state (what the campus map shows)
    "A": (R(-150, 50, 60, 30), "Alpha Building"),
    "B": (R(-40, 40, 50, 25).union(R(-40, 65, 20, 30)), "Bravo Building"),       # extended (L-shape)
    "C": (R(60, 60, 35, 35), "Charlie Hub"),                                       # new, not in MS
    "E1": (R(-150, -60, 30, 25), "Echo One"),
    "E2": (R(-120, -60, 30, 25), "Echo Two"),                                      # adjacent to E1
}
for k, (x, y) in enumerate([(-200, -150), (-100, -150), (0, -150), (100, -150), (150, 0), (150, 100), (-200, 120), (0, 140)]):
    truth[f"H{k + 1}"] = (R(x, y, 28 + 3 * k, 18 + 2 * k), f"Hotel {k + 1}")

ms = []
def jit(g, d=0.6):
    return affinity.translate(g, rng.normal(0, d), rng.normal(0, d))
for code, (g, _) in truth.items():
    if code == "B":
        ms.append(jit(R(-40, 40, 50, 25)))            # old shape only
    elif code == "C":
        continue
    elif code in ("E1", "E2"):
        continue
    else:
        ms.append(jit(g))
ms.append(jit(R(-150, -60, 60, 25)))                  # E1+E2 merged in MS
ms.append(jit(R(20, -60, 25, 20)))                    # D: demolished, inside campus
ms.append(jit(R(280, 0, 30, 20)))                     # F: neighbour in buffer
ms.append(jit(R(-300, -60, 15, 20)))                  # F2: neighbour in buffer (west)
ms.append(jit(R(700, 0, 30, 20)))                     # G: far away
(root / "data/footprints/_work/ms").mkdir(parents=True, exist_ok=True)
gpd.GeoDataFrame({"ms_id": [f"TEST_MS{i:05d}" for i in range(len(ms))], "height": [12.0] * len(ms),
                  "confidence": [0.9] * len(ms)}, geometry=ms, crs=8059) \
    .to_file(root / "data/footprints/_work/ms/TEST_ms.gpkg", layer="ms")

aoi = R(-250, -200, 450, 380)
gpd.GeoDataFrame({"name": ["test campus"]}, geometry=[aoi], crs=8059).to_file(
    root / "data/footprints/AOI/TEST_AOI_boundary_manual.gpkg")

# ---- PDF: world -> page (rotated 8°, 0.8 m/pt)
ang, mpp = np.radians(8), 0.8
def w2p(x, y):
    dx, dy = (x - X0) / mpp, (y - Y0) / mpp
    rx = dx * np.cos(ang) - dy * np.sin(ang)
    ry = dx * np.sin(ang) + dy * np.cos(ang)
    return 421 + rx, 300 - ry
doc = pymupdf.open()
pg = doc.new_page(width=842, height=595)
def poly(g, fill, color=None):
    pts = [pymupdf.Point(*w2p(x, y)) for x, y in g.exterior.coords]
    sh = pg.new_shape(); sh.draw_polyline(pts); sh.finish(fill=fill, color=color, closePath=True); sh.commit()
poly(aoi, (0.85, 0.93, 0.8))                                        # campus ground
poly(R(-250, 10, 450, 8), (0.7, 0.7, 0.7))                            # road
for code, (g, name) in truth.items():
    for part in getattr(g, "geoms", [g]):
        poly(part, (0.62, 0.64, 0.66), (0.3, 0.3, 0.3))
    c = g.representative_point()
    px, py = w2p(c.x, c.y)
    pg.insert_text((px - 4, py + 3), code, fontsize=7)
pg.insert_text((20, 560), "BUILDING INDEX", fontsize=8)
for k, (code, (_, name)) in enumerate(sorted(truth.items())):
    pg.insert_text((20 + 150 * (k // 4), 570 + 8 * (k % 4) - 0), f"{code} {name}", fontsize=6)
doc.save(root / "data/campusMap_PDF/test_mawson.pdf")

# ---- GCPs (pixel space at 200 dpi, y negated) from building corners, ~0.7 m noise
s = 200 / 72
rows = []
for code in ("A", "C", "H1", "H4", "H6", "H7", "E1"):
    x, y = truth[code][0].exterior.coords[0]
    px, py = w2p(x, y)
    rows.append({"px": px * s, "py": -py * s, "x": x + rng.normal(0, .7), "y": y + rng.normal(0, .7), "crs": "EPSG:8059"})
import pandas as pd
d = root / "data/footprints/_work/pdf/test_mawson_p1"
d.mkdir(parents=True, exist_ok=True)
pd.DataFrame(rows).to_csv(d / "gcps.csv", index=False)

# ---- CityJSON in MGA54 with storeys / heights
tr = pyproj.Transformer.from_crs(8059, 7854, always_xy=True)
verts, objs = [], {}
for code, h, st in (("A", 15.2, 4), ("B", 11.5, None), ("H1", 7.4, None)):
    g = truth[code][0] if code != "B" else R(-40, 40, 50, 25)
    ring = list(g.exterior.coords)[:-1]
    base = len(verts)
    for x, y in ring:
        X, Y = tr.transform(x, y); verts.append([X, Y, 10.0])
    for x, y in ring:
        X, Y = tr.transform(x, y); verts.append([X, Y, 10.0 + h])
    n = len(ring)
    surf = [[list(range(base, base + n))[::-1]], [list(range(base + n, base + 2 * n))]]
    surf += [[[base + i, base + (i + 1) % n, base + n + (i + 1) % n, base + n + i]] for i in range(n)]
    attrs = {"measuredHeight": h}
    if st: attrs["storeysAboveGround"] = st
    objs[f"bld_{code}"] = {"type": "Building", "attributes": attrs,
                           "geometry": [{"type": "Solid", "lod": "1", "boundaries": [surf]}]}
cj = {"type": "CityJSON", "version": "2.0", "metadata": {"referenceSystem": "https://www.opengis.net/def/crs/EPSG/0/7854"},
      "CityObjects": objs, "vertices": verts}
(root / "data/3dCityModel/test.city.json").write_text(json.dumps(cj))

# ---- test config
cfg = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text())
cfg["paths"].update(root=str(root), work_dir="data/footprints/_work", out_dir="data/footprints",
                    aoi_dir="data/footprints/AOI", web_geojson="data/campus_buildings.geojson")
cfg["campuses"] = [{"id": "TEST", "name": "Test Campus", "center": [138.6105, -34.8085], "search_radius_m": 500,
                    "crs_out": "EPSG:7854", "pdfs": ["test_mawson.pdf"]}]
# the synthetic map has text code labels and one grey building fill: generic settings, no AU-map frame
for k in ("clip_pt", "grid_pt"):
    cfg["pdf_defaults"].pop(k, None)
cfg["pdf_defaults"].update(building_fills="auto", au_fills=["#9ea3a8"], min_building_area_px=0,
                           code_regex=r"^(?:[A-Z]{1,3}\d{0,3}[A-Z]?|\d{1,3}[A-Z]?)$")
cfg["pdf_overrides"] = {}

# ---- OSM building:levels fixture (step 05 output, offline): A 5 levels (beats citymodel storeys 4), H2 3 levels
osm = [("way/1", truth["A"][0], 5.0), ("way/2", truth["H2"][0], 3.0)]
(root / "data/footprints/_work/osm").mkdir(parents=True, exist_ok=True)
gpd.GeoDataFrame({"osm_id": [o[0] for o in osm], "name": "", "building": "yes", "building_levels": [str(o[2]) for o in osm],
                  "levels": [o[2] for o in osm]}, geometry=[o[1] for o in osm], crs=8059) \
    .to_file(root / "data/footprints/_work/osm/TEST_osm_levels.gpkg", layer="osm_levels")
(root / "config_test.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
print("synthetic test case in", root)
