"""Step 05 - read the 3D city model -> _work/citymodel/citymodel_buildings.gpkg (EPSG:8059)

One record per building object: 2D footprint, height_m, storeys (if attributed), zmin/zmax,
obj_id, name, src_file. Supported inputs (auto-detected by extension under citymodel_dir):
  CityGML (.gml/.xml)     bldg:Building (+parts): measuredHeight, storeysAboveGround, gen attributes,
                          footprint from GroundSurface / lod0FootPrint / lowest polygons
  CityJSON (.json/.city.json)
  OGR vector (.gpkg/.shp/.fgb/.geojson/.gdb/.kml) - incl. multipatch / PolygonZ, height/storey columns
  meshes (.obj/.glb/.gltf/.ply/.stl/.dae/.off) via trimesh - one object per scene node
     (or per connected component if mesh_split_components); footprint = convex hull
Not readable directly: .skp/.fbx/.3ds/.max/.rvt/.ifc -> export to CityGML/OBJ/glTF first (FME/Blender).
Set citymodel.crs when files carry no CRS (mesh/OBJ always need it, + mesh_offset for local origins).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely.geometry import MultiPoint, Polygon

from fpcommon import cli, clean, log, wd, run

VEC = {".gpkg", ".shp", ".fgb", ".geojson", ".gdb", ".kml", ".gml_ogr"}
MESH = {".obj", ".glb", ".gltf", ".ply", ".stl", ".dae", ".off"}


def epsg_from_srs(s: str | None):
    if not s:
        return None
    m = re.findall(r"EPSG(?::|::|/0/|/)(\d{4,5})", s, re.I)
    return f"EPSG:{m[0]}" if m else s


def footprint_from_polys(polys3d):
    """polys3d: list of (N,3) arrays. Use the lowest near-horizontal polygons; fallback convex hull."""
    if not polys3d:
        return None, None, None
    allz = np.concatenate([p[:, 2] for p in polys3d])
    zmin, zmax = float(allz.min()), float(allz.max())
    tol = max(0.3, 0.02 * (zmax - zmin))
    base = [Polygon(p[:, :2]) for p in polys3d
            if len(p) >= 3 and np.ptp(p[:, 2]) < 0.2 and p[:, 2].mean() <= zmin + tol]
    base = [clean(b) for b in base if b.is_valid or True]
    base = [b for b in base if b is not None and not b.is_empty and b.area > 0.5]
    if base:
        fp = clean(shapely.union_all(base))
    else:
        roofs = [clean(Polygon(p[:, :2])) for p in polys3d if len(p) >= 3]
        roofs = [r for r in roofs if r is not None and not r.is_empty and r.area > 0.5]
        fp = clean(shapely.union_all(roofs)) if roofs else None
        if fp is None or fp.is_empty:
            fp = MultiPoint(np.concatenate([p[:, :2] for p in polys3d])).convex_hull
    return fp, zmin, zmax


# --------------------------------------------------------------------------- CityGML
def read_citygml(path: Path, C):
    from lxml import etree
    rows, srs = [], None
    hre, sre = re.compile(C["height_attr_regex"]), re.compile(C["storey_attr_regex"])

    def ln(e):
        return etree.QName(e).localname

    def coords(el):
        out = []
        for pl in el.iter():
            if not isinstance(pl.tag, str):
                continue
            if ln(pl) == "posList" and pl.text:
                v = np.array(pl.text.split(), float)
                dim = int(pl.get("srsDimension") or 3)
                out.append(v.reshape(-1, dim)[:, :3] if dim >= 3 else np.c_[v.reshape(-1, 2), np.zeros(len(v) // 2)])
            elif ln(pl) == "LinearRing":
                ps = [np.array(p.text.split(), float) for p in pl if isinstance(p.tag, str) and ln(p) == "pos" and p.text]
                if ps:
                    out.append(np.array([np.r_[p[:3], [0] * (3 - len(p[:3]))] for p in ps]))
        return out

    for ev, el in etree.iterparse(str(path), events=("start", "end"), huge_tree=True):
        if not isinstance(el.tag, str):
            continue
        if ev == "start":
            if srs is None and el.get("srsName"):
                srs = el.get("srsName")
            continue
        if ln(el) != "Building" or (el.getparent() is not None and ln(el.getparent()) == "consistsOfBuildingPart"):
            continue
        attrs, name = {}, None
        for ch in el.iter():
            if not isinstance(ch.tag, str):
                continue
            t = ln(ch)
            if t in ("measuredHeight", "storeysAboveGround", "storeysBelowGround") and ch.text:
                attrs.setdefault(t, ch.text.strip())
            elif t == "name" and ch.text and name is None:
                name = ch.text.strip()
            elif t.endswith("Attribute") and ch.get("name"):
                val = next((v.text for v in ch if isinstance(v.tag, str) and ln(v) == "value"), None)
                if val is not None:
                    attrs.setdefault(ch.get("name"), val.strip())
        ground = [p for s_ in el.iter() if isinstance(s_.tag, str) and ln(s_) in ("GroundSurface", "lod0FootPrint")
                  for p in coords(s_)]
        allp = coords(el)
        fp, zmin, zmax = footprint_from_polys(ground or allp)
        if ground and allp:
            _, zmin, zmax = footprint_from_polys(allp)
        h = next((attrs[k] for k in attrs if hre.match(k)), None)
        st = next((attrs[k] for k in attrs if sre.search(k) and "below" not in k.lower()), None)
        rows.append({"obj_id": el.get("{http://www.opengis.net/gml}id") or el.get("id"), "name": name,
                     "height_attr": _num(h), "storeys": _num(st), "zmin": zmin, "zmax": zmax,
                     "attrs": json.dumps(attrs)[:2000], "geometry": fp})
        el.clear()
    return rows, epsg_from_srs(srs)


def _num(v):
    try:
        return float(str(v).replace(",", "."))
    except Exception:
        return None


# --------------------------------------------------------------------------- CityJSON
def read_cityjson(path: Path, C):
    js = json.loads(path.read_text(encoding="utf-8"))
    if js.get("type") != "CityJSON":
        return [], None
    V = np.array(js["vertices"], float)
    if "transform" in js:
        V = V * js["transform"]["scale"] + js["transform"]["translate"]
    hre, sre = re.compile(C["height_attr_regex"]), re.compile(C["storey_attr_regex"])

    def rings(b):
        if b and isinstance(b[0], int):
            yield V[b]
        else:
            for x in b:
                yield from rings(x)

    objs = js["CityObjects"]
    rows = []
    for oid, o in objs.items():
        if o.get("type") != "Building":
            continue
        polys = []
        for cid in [oid] + list(o.get("children", [])):
            for g in objs.get(cid, {}).get("geometry", []):
                polys.extend(r for r in rings(g["boundaries"]) if len(r) >= 3)
        fp, zmin, zmax = footprint_from_polys(polys)
        at = o.get("attributes", {})
        h = next((at[k] for k in at if hre.match(k)), None)
        st = next((at[k] for k in at if sre.search(k) and "below" not in k.lower()), None)
        rows.append({"obj_id": oid, "name": at.get("name"), "height_attr": _num(h), "storeys": _num(st),
                     "zmin": zmin, "zmax": zmax, "attrs": json.dumps(at)[:2000], "geometry": fp})
    srs = (js.get("metadata") or {}).get("referenceSystem")
    return rows, epsg_from_srs(srs)


# --------------------------------------------------------------------------- OGR vector
def read_vector(path: Path, C):
    import pyogrio
    rows, crs = [], None
    layers = [l[0] for l in pyogrio.list_layers(path)]
    hre, sre = re.compile(C["height_attr_regex"]), re.compile(C["storey_attr_regex"])
    for lyr in layers:
        g = gpd.read_file(path, layer=lyr)
        if g.empty or g.geometry.isna().all():
            continue
        crs = g.crs or crs
        hcol = next((c for c in g.columns if hre.match(c)), None)
        scol = next((c for c in g.columns if sre.search(c) and "below" not in c.lower()), None)
        for i, r in g.iterrows():
            geom = r.geometry
            if geom is None:
                continue
            zmin = zmax = None
            if geom.has_z:
                z = shapely.get_coordinates(geom, include_z=True)[:, 2]
                zmin, zmax = float(np.nanmin(z)), float(np.nanmax(z))
            fp = clean(shapely.force_2d(geom))
            if fp is None or fp.is_empty or fp.area < 0.5:
                fp = MultiPoint(shapely.get_coordinates(geom)).convex_hull
            rows.append({"obj_id": f"{lyr}:{i}", "name": r.get("name") if "name" in g.columns else None,
                         "height_attr": _num(r[hcol]) if hcol else None, "storeys": _num(r[scol]) if scol else None,
                         "zmin": zmin, "zmax": zmax, "attrs": "", "geometry": fp})
    # multipatch -> several rows per building are possible; dissolve on obj_id prefix not attempted
    return rows, crs.to_string() if crs is not None else None


# --------------------------------------------------------------------------- meshes
def read_mesh(path: Path, C):
    import trimesh
    sc = trimesh.load(str(path), force="scene")
    off = np.array(C.get("mesh_offset", [0, 0, 0]), float)
    rows = []
    for node in sc.graph.nodes_geometry:
        T, gname = sc.graph[node]
        m = sc.geometry[gname].copy()
        m.apply_transform(T)
        parts = m.split(only_watertight=False) if C.get("mesh_split_components") else [m]
        for k, p in enumerate(parts):
            v = np.asarray(p.vertices, float)
            if not C.get("mesh_z_up", True):
                v = np.c_[v[:, 0], -v[:, 2], v[:, 1]]
            v = v + off
            if len(v) < 3:
                continue
            fp = MultiPoint(v[:, :2]).convex_hull
            rows.append({"obj_id": f"{node}:{k}", "name": node, "height_attr": None, "storeys": None,
                         "zmin": float(v[:, 2].min()), "zmax": float(v[:, 2].max()), "attrs": "", "geometry": fp})
    return rows, None


def main():
    a, cfg = cli(__doc__)
    C = cfg["citymodel"]
    root = cfg["_paths"]["citymodel_dir"]
    files = [p for p in root.rglob("*") if p.is_file() or p.suffix.lower() == ".gdb"]
    out = []
    for p in sorted(files):
        ext = "".join(p.suffixes[-2:]).lower() if p.name.lower().endswith(".city.json") else p.suffix.lower()
        try:
            if ext in (".gml", ".xml", ".citygml"):
                rows, crs = read_citygml(p, C)
            elif ext in (".json", ".city.json", ".cityjson"):
                rows, crs = read_cityjson(p, C)
            elif ext in VEC:
                rows, crs = read_vector(p, C)
            elif ext in MESH:
                rows, crs = read_mesh(p, C)
            else:
                continue
        except Exception as e:
            log.error("%s: %r", p.name, e)
            continue
        crs = C.get("crs") or crs
        if not rows:
            continue
        if not crs:
            log.error("%s: no CRS - set citymodel.crs in config.yaml", p.name)
            continue
        g = gpd.GeoDataFrame(rows, geometry="geometry", crs=crs).to_crs(cfg["crs_work"])
        g["src_file"] = str(p.relative_to(root))
        out.append(g)
        log.info("%s: %d building objects (crs %s)", p.name, len(g), crs)
    if not out:
        log.warning("no 3D city model objects read from %s", root)
        return
    G = pd.concat(out, ignore_index=True)
    G = G[G.geometry.notna() & ~G.geometry.is_empty]
    G["height_geom"] = (G["zmax"] - G["zmin"]).where(G["zmax"].notna())
    G["height_m"] = G["height_attr"].where(G["height_attr"].notna() & (G["height_attr"] > 0), G["height_geom"])
    o = wd(cfg, "citymodel", "citymodel_buildings.gpkg")
    o.unlink(missing_ok=True)
    G.to_file(o, layer="buildings", driver="GPKG")
    cov = shapely.union_all(G.buffer(40).values).buffer(-25).simplify(5)   # coverage area of the model
    gpd.GeoDataFrame(geometry=[cov], crs=G.crs).to_file(o, layer="coverage", driver="GPKG")
    log.info("citymodel: %d objects, %d with storeys, %d with height -> %s",
             len(G), G["storeys"].notna().sum(), G["height_m"].notna().sum(), o)


if __name__ == "__main__":
    run(main)
