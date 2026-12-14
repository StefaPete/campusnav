"""Autofix round 5 (2026-12-14): OSM building footprints at the user's points (Overpass), for codes whose AU record is a
duplicate or does not fit (AU:HH = AU:CS). For each point: the OSM building way / relation containing it, else the nearest
within 40 m. Output (local, gitignored): gis/plans/osm_points.gpkg, layer footprints (code, osm, name, how, dist_m; EPSG:7854).

    python -I scripts/plans/osm_points.py [CODE ...]
"""
import sys
import time
from pathlib import Path

import geopandas as gpd
import shapely

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "footprints"))
from s01_aoi import osm_polygons, overpass_post  # noqa: E402

URL = "https://overpass-api.de/api/interpreter"
OUT = ROOT / "gis" / "plans" / "osm_points.gpkg"
NEAR_M = 40.0
# lat, lon: the user's points (2026-12-14); EM, H: none given, a point inside the AU record's larger part
POINTS = {"SA": (-34.921210, 138.589690), "HH": (-34.92276836116742, 138.59198665352045),
          "HC": (-34.92233538563005, 138.58950630939833), "CC": (-34.92600254213908, 138.59145705417728)}


def au_point(code):
    au = gpd.read_file(ROOT / "gis" / "footprints" / "CITY_WEST_buildings_mga.gpkg", layer="buildings")
    g = max(shapely.get_parts(au[au["bldg_no"] == code].geometry.iloc[0]), key=lambda q: q.area)
    p = gpd.GeoSeries([g.point_on_surface()], crs=au.crs).to_crs(4326).iloc[0]
    return p.y, p.x


def fetch(lat, lon):
    q = (f"[out:json][timeout:60];is_in({lat},{lon})->.a;(way(pivot.a)[building];relation(pivot.a)[building];)->.in;"
         f".in out geom;way(around:{NEAR_M:.0f},{lat},{lon})[building];out geom;relation(around:{NEAR_M:.0f},{lat},{lon})[building];out geom;")
    return osm_polygons(overpass_post(URL, q))


def main(codes):
    pts = dict(POINTS, EM=au_point("EM"), H=au_point("H"))
    rows = []
    for code in codes or list(pts):
        lat, lon = pts[code]
        P = gpd.GeoSeries([shapely.Point(lon, lat)], crs=4326).to_crs(7854).iloc[0]
        polys = [(oid, tags, gpd.GeoSeries([g], crs=4326).to_crs(7854).iloc[0]) for oid, tags, g in fetch(lat, lon)]
        inside = [x for x in polys if x[2].contains(P)]
        if inside:
            oid, tags, g = min(inside, key=lambda x: x[2].area)  # the smallest building holding the point
            how, d = "contains the point", 0.0
        else:
            near = sorted(polys, key=lambda x: x[2].distance(P))
            if not near or near[0][2].distance(P) > NEAR_M:
                print(f"{code}: no OSM building within {NEAR_M:.0f} m")
                continue
            oid, tags, g = near[0]
            how, d = "nearest", round(near[0][2].distance(P), 1)
        name = tags.get("name") or tags.get("addr:housename") or " ".join(filter(None, [tags.get("addr:housenumber"), tags.get("addr:street")]))
        print(f"{code}: OSM {oid} ({how}, {d} m) {name!r} {g.area:.0f} m2")
        rows.append({"code": code, "osm": str(oid), "name": name, "how": how, "dist_m": d, "geometry": g})
        time.sleep(2)
    if rows:
        new = gpd.GeoDataFrame(rows, crs=7854)
        if OUT.exists():
            old = gpd.read_file(OUT, layer="footprints")
            new = gpd.GeoDataFrame(__import__("pandas").concat([old[~old.code.isin(new.code)], new]), crs=7854)
        new.to_file(OUT, layer="footprints", driver="GPKG")
        print(f"wrote {OUT} ({len(new)} footprints)")


if __name__ == "__main__":
    main(sys.argv[1:])
