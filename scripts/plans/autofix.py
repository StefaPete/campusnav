"""--autofix for import_models.py: fix every fix-list problem of an imported building model with the most likely solution,
log each fix, then gate the result ((a), (c), (d) recomputed on the fixed model, route wall-crossing check, entrances).

    python -I scripts/plans/import_models.py <code> --autofix [--publish]

Steps (in this order; each fix is logged with a confidence high / medium / low):
  9 mezzanines   levels <n>M (GM = ground) are merged into the level below (<n>, 0).
  1 fit          footprints within 300 m (AU code match first, then the others by area and shape), sheet-scale factors from
                 1:100/200/250/300/500, rigid fit; accept IoU >= 0.70 or >= 90 % of the model inside one footprint; never over
                 a street or another modelled building. Else the building is skipped (logged). Never guessed.
  2 floors       every level registered to the fit level (import_models.register_levels); a rejected level keeps the fit transform.
  5 labels       a label outside its room: the id moves to the nearest unlabelled room within 5 m (its old polygon is merged
                 when they touch, else it becomes unnamed space), else a ~3 x 3 m room is carved at the label.
  6 overlaps     the overlap goes to the room holding its label, else to the smaller room.
  7 floor gaps   gaps (> 1 m2) join the neighbouring circulation, else become new circulation.
  3 stairs/lifts matched by id / name, then the same type within 10 m on the next level, else the shaft is invented at the
                 same position there (carved, joined to the nearest circulation); every level with tier-1 rooms gets a lift (else
                 one is invented at the core nearest the building centre). Inferred connectors are flagged approximate.
  4 entrances    OSM entrance nodes, else ground-outline doors nearest the walk network, else a new door where circulation meets
                 the outline nearest it; max 3, step-free unverified.
  8 doors        unreachable rooms: an inferred door on the longest shared edge with reached circulation, else a tier-1
                 neighbour, else any neighbour; repeated.
Log: gis/plans/fixlist/<code>_fixes.gpkg (layer fixes) + <code>_fixes.csv; summary in gis/plans/fixlist/README.md (local only).
"""
import csv
import json
import re
from collections import Counter
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import shapely.affinity
import shapely.ops
from pyproj import Transformer
from shapely.geometry import mapping, shape

import import_models as IM

ROOT = IM.ROOT
OUT = ROOT / "gis" / "plans" / "fixlist"
PLANS = ROOT / "gis" / "plans"
TO_M = Transformer.from_crs(4326, 7854, always_xy=True)
TO_LL = Transformer.from_crs(7854, 4326, always_xy=True)
SCALES = sorted({round(a / b, 4) for a in (100, 200, 250, 300, 500) for b in (100, 200, 250, 300, 500)})
OSM_PATHS = ROOT / "gis" / "footprints" / "_work" / "app" / "CITY_WEST_osm_paths.json"
ROADS = {"motorway", "trunk", "primary", "secondary", "tertiary", "residential", "unclassified", "living_street"}
CIRC = ("circulation", "unnamed")
CLOSE_PARTS = {"WL"}  # multi-part AU records used as one footprint (2026-12-14)
UNION_FIT = {"BH"}  # fitted at scale 1 to the union of the AU / OSM footprints the model overlaps (2026-12-14)
LABEL_TOL_M = 0.5  # a label within this of its room (in the wall line) counts as inside


def g7(gj):
    g = shapely.transform(shape(gj), lambda c: np.c_[TO_M.transform(c[:, 0], c[:, 1])])
    if g.geom_type in ("LineString", "MultiLineString"):
        return g  # wall lines: no validity repair (make_valid turns zero-length segments into a collection)
    g = shapely.make_valid(g)
    return IM.polys_of(g) if g.geom_type not in ("Polygon", "MultiPolygon") else g


def gj(g):
    return json.loads(json.dumps(mapping(shapely.transform(g, lambda c: np.c_[TO_LL.transform(c[:, 0], c[:, 1])]))))


class Log:
    def __init__(self, code):
        self.code, self.rows = code, []

    def add(self, level, room_id, issue, fix, conf, geom):
        self.rows.append({"code": self.code, "level": str(level), "room_id": room_id or "", "issue": issue, "fix": fix,
                          "confidence": conf, "geometry": geom})

    def counts(self):
        return Counter(r["issue"] for r in self.rows), Counter(r["confidence"] for r in self.rows)

    def low_pct(self):
        return round(100 * sum(r["confidence"] == "low" for r in self.rows) / max(1, len(self.rows)), 1)

    def write(self):
        OUT.mkdir(parents=True, exist_ok=True)
        cols = ["code", "level", "room_id", "issue", "fix", "confidence"]
        for p in (OUT / f"{self.code}_fixes.gpkg", OUT / f"{self.code}_fixes.csv"):
            p.unlink(missing_ok=True)
        if self.rows:
            gdf = gpd.GeoDataFrame(self.rows, geometry="geometry", crs=7854).to_crs(4326)
            gdf[cols + ["geometry"]].to_file(OUT / f"{self.code}_fixes.gpkg", layer="fixes", driver="GPKG")
        with open(OUT / f"{self.code}_fixes.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols + ["lon", "lat"])
            w.writeheader()
            for r in self.rows:
                q = r["geometry"].representative_point() if r["geometry"] is not None and not r["geometry"].is_empty else None
                lon, lat = TO_LL.transform(q.x, q.y) if q is not None else (None, None)
                w.writerow({**{k: r[k] for k in cols}, "lon": None if q is None else round(lon, 7), "lat": None if q is None else round(lat, 7)})


def transform_model(m, xf, level=None):
    """Apply xf(x, y) -> (x, y) (EPSG:7854) to rooms, walls and graph nodes (one level, or all)."""
    def walk(c):
        if isinstance(c[0], (int, float)):
            x, y = TO_M.transform(c[0], c[1])
            lon, lat = TO_LL.transform(*xf(x, y))
            return [round(lon, 8), round(lat, 8), *c[2:]]
        return [walk(x) for x in c]
    for key in ("rooms", "walls"):
        for f in m[key]["features"]:
            if level is None or str(f["properties"]["level"]) == str(level):
                f["geometry"]["coordinates"] = walk(f["geometry"]["coordinates"])
    for n in m["graph"]["nodes"]:
        if level is None or str(n["level"]) == str(level):
            n["lon"], n["lat"] = walk([n["lon"], n["lat"]])[:2]


# ---------- 9 mezzanines ----------
def mezz_target(lv):
    mm = re.fullmatch(r"(\d+|G)M", str(lv))
    return None if not mm else ("0" if mm.group(1) == "G" else mm.group(1))


def merge_mezzanines(m, log):
    merged = {}
    for key in ("rooms", "walls"):
        for f in m[key]["features"]:
            t = mezz_target(f["properties"]["level"])
            if t is not None:
                merged.setdefault(f["properties"]["level"], t)
                f["properties"]["level"] = t
    for n in m["graph"]["nodes"]:
        t = mezz_target(n["level"])
        if t is not None:
            n["level"] = t
            if n.get("room") and ":" in n["room"]:
                n["room"] = f"{t}:{n['room'].split(':', 1)[1]}"
    m["index"]["levels"] = [l for l in m["index"]["levels"] if mezz_target(l["level"]) is None]
    for src, t in merged.items():
        gs = [g7(f["geometry"]) for f in m["rooms"]["features"] if str(f["properties"]["level"]) == t]
        log.add(t, "", "mezzanine", f"level {src} merged into L{t}", "medium", shapely.union_all(gs).centroid)
    return merged


# ---------- 1 fit ----------
def footprints():
    osm = gpd.read_file(ROOT / "data" / "OSM_CW.gpkg", layer="multipolygons", fid_as_index=True)
    osm = osm[osm.building.notna()].reset_index()
    tags = osm["other_tags"].fillna("")
    addr = [" ".join(re.findall(r'"addr:(?:housenumber|street)"=>"([^"]*)"', t)) for t in tags]
    osm = gpd.GeoDataFrame({"label": [f"OSM:{f}:{n or ''}" for f, n in zip(osm["fid"], osm["name"])], "code": "",
                            "names": [[x for x in (n, a) if x] for n, a in zip(osm["name"], addr)], "geometry": osm.geometry}, crs=4326)
    au = gpd.read_file(ROOT / "data" / "campus" / "CITY_WEST" / "buildings.geojson")
    au = gpd.GeoDataFrame({"label": [f"AU:{b}" if b else f"AU:{u}:{n or ''}" for b, u, n in zip(au["bldg_no"].fillna(""), au["bldg_uid"], au["bldg_name"])],
                           "code": au["bldg_no"].fillna("").astype(str),
                           "names": [[n] if n else [] for n in au["bldg_name"].fillna("")], "geometry": au.geometry}, crs=4326)
    fps = pd.concat([au, osm]).set_crs(4326).to_crs(7854).reset_index(drop=True)
    fps["geometry"] = fps.geometry.make_valid()
    multi = fps[(fps.code != "") & fps.code.duplicated(keep=False)]  # one code in several AU records (WL): their union
    if len(multi):
        un = multi.dissolve("code").reset_index()
        un["geometry"] = [g.buffer(4, join_style="mitre").buffer(-4, join_style="mitre") for g in un.geometry]
        un["label"] = "AU:" + un["code"]
        fps = pd.concat([fps[~fps.index.isin(multi.index)], un[["label", "code", "names", "geometry"]]]).reset_index(drop=True)
    # a multi-part AU record (WL: two wings, 8.2 m apart) is one footprint: its parts closed across gaps < 10 m
    fps["geometry"] = [g.buffer(5, join_style="mitre").buffer(-5, join_style="mitre") if c in CLOSE_PARTS and g.geom_type != "Polygon" else g
                       for g, c in zip(fps.geometry, fps.code)]
    fps["geometry"] = [g if g.geom_type == "Polygon" else max(g.geoms, key=lambda x: x.area) for g in fps.geometry]
    fps = split_footprints(fps)
    op = PLANS / "osm_points.gpkg"  # osm_points.py (Overpass, local): the OSM building at the user's point, per code
    if op.exists():
        o = gpd.read_file(op, layer="footprints").to_crs(7854)
        fps = pd.concat([fps, gpd.GeoDataFrame({"label": [f"OSMP:{a}:{n or ''}" for a, n in zip(o.osm, o["name"])], "code": "",
                                                "names": [[n] if n else [] for n in o["name"]], "osmp": o.code, "geometry": o.geometry},
                                               crs=7854)]).reset_index(drop=True)
    return gpd.GeoDataFrame(fps, geometry="geometry", crs=7854)


# AU records holding two buildings (2026-12-14): split at a vertex of the record's outline along its long sides; the parts
# replace the record (labels AU:<code>|<part code>). AU:N = ER (west strip, 57 North Terrace) + N (east part).
SPLITS = {"N": {"vertex": (280004.1, 6132944.0), "parts": {"west": "ER", "east": "N"}}}


def split_footprints(fps):
    rows = []
    for code, sp in SPLITS.items():
        hit = fps[(fps.code == code) & fps.label.str.startswith("AU:")]
        if not len(hit):
            continue
        g = hit.geometry.iloc[0]
        v = min((shapely.Point(c) for c in g.exterior.coords), key=lambda q: q.distance(shapely.Point(sp["vertex"])))
        env = shapely.get_coordinates(shapely.oriented_envelope(g))
        e = max([env[i + 1] - env[i] for i in range(4)], key=lambda d: abs(d[1]))  # the long side (north-south here)
        u = e / np.hypot(*e)
        cut = shapely.LineString([(v.x - 100 * u[0], v.y - 100 * u[1]), (v.x + 100 * u[0], v.y + 100 * u[1])])
        parts = sorted(shapely.get_parts(shapely.ops.split(g, cut)), key=lambda q: q.centroid.x)
        if len(parts) < 2:
            continue
        west, east = parts[0], shapely.union_all(parts[1:])
        fps = fps.drop(hit.index)
        for side, q in (("west", west), ("east", east)):
            c = sp["parts"][side]
            rows.append({"label": f"AU:{code}|{c}", "code": c, "names": list(hit.names.iloc[0]), "geometry": q})
    if rows:
        fps = pd.concat([fps, gpd.GeoDataFrame(rows, crs=7854)]).reset_index(drop=True)
    return fps


ABBR = {"st": "street", "tce": "terrace", "tc": "terrace", "rd": "road", "sq": "square", "ctr": "centre", "center": "centre",
        "bldg": "", "building": "", "the": "", "and": "", "sir": ""}


def name_key(s):
    w = re.sub(r"[^a-z0-9 ]", " ", str(s).lower()).split()
    return " ".join(x for x in (ABBR.get(v, v) for v in w) if x)


def name_matches(fps, name, code, thr=0.8):
    """Footprints whose AU name / OSM name or address matches the building name (case and abbreviation insensitive,
    difflib ratio >= thr), within the campus extent (campuses.json bbox)."""
    import difflib
    k = name_key(name)
    if not k or k == name_key(code):  # a name that is only the code (7B) names nothing
        return fps.iloc[0:0]
    cp = next(c for c in json.loads((ROOT / "data" / "campuses.json").read_text(encoding="utf-8"))["campuses"] if c["id"] == "CITY_WEST")
    x0, y0, x1, y1 = cp["bbox"]
    (ax, bx), (ay, by) = TO_M.transform([x0, x1], [y0, y1])
    box = shapely.box(ax, ay, bx, by)
    ok = [any(difflib.SequenceMatcher(None, k, name_key(n)).ratio() >= thr for n in (ns if isinstance(ns, list) else []) if name_key(n))
          and g.intersects(box) for ns, g in zip(fps["names"], fps.geometry)]
    return fps[ok]


def modelled(code):
    """AU footprints of the other modelled buildings (published indoor + model folders)."""
    ix = json.loads((IM.PUB / "index.json").read_text(encoding="utf-8"))
    codes = {b["code"] for b in ix["buildings"]} | {p.name for p in IM.MODELS.iterdir() if p.is_dir()} | {"S"}
    return codes - {code}


def roads():
    if not OSM_PATHS.exists():
        return shapely.LineString()
    ls = [shapely.LineString(np.c_[TO_M.transform([q["lon"] for q in w["geometry"]], [q["lat"] for q in w["geometry"]])])
          for w in json.loads(OSM_PATHS.read_text(encoding="utf-8"))["elements"]
          if w["type"] == "way" and "geometry" in w and len(w["geometry"]) > 1 and w.get("tags", {}).get("highway") in ROADS
          and w["tags"].get("tunnel") not in ("yes", "building_passage") and w["tags"].get("covered") != "yes"]
    return shapely.union_all(ls)


def paths():
    """All OSM highways (streets and paths), for the spill check of union fits."""
    if not OSM_PATHS.exists():
        return shapely.LineString()
    return shapely.union_all([shapely.LineString(np.c_[TO_M.transform([q["lon"] for q in w["geometry"]], [q["lat"] for q in w["geometry"]])])
                              for w in json.loads(OSM_PATHS.read_text(encoding="utf-8"))["elements"]
                              if w["type"] == "way" and "geometry" in w and len(w["geometry"]) > 1 and "highway" in w.get("tags", {})
                              and w["tags"].get("tunnel") not in ("yes", "building_passage") and w["tags"].get("covered") != "yes"
                              and w["tags"].get("level") not in ("1", "2", "3")])


def outlines(m):
    rooms = [(str(f["properties"]["level"]), g7(f["geometry"])) for f in m["rooms"]["features"] if IM.whole(f["properties"]["level"])]
    out = {}
    for lv in {l for l, _ in rooms}:
        u = shapely.union_all([g.buffer(0.3) for l, g in rooms if l == lv]).buffer(-0.3)
        u = max(shapely.get_parts(u), key=lambda g: g.area) if u.geom_type != "Polygon" else u
        if not u.is_empty and u.area >= 30:
            out[lv] = shapely.Polygon(u.exterior)
    return out


def similarity_fit(r, outl, diag):
    """Similarity fit (scale and rotation free) of each level outline to footprint row r: pre-scaled by the area ratio, then
    ICP with a free scale; accepted at IoU >= 0.80 with a total scale within 0.3-3."""
    import fit_plan as FP
    best = None
    g = r.geometry
    for lv, o in outl.items():
        s0 = min(max((g.area / o.area) ** 0.5, SIM_SCALE[0]), SIM_SCALE[1])
        om = shapely.affinity.scale(o, s0, s0, origin=o.centroid)
        a = FP.fit(om, g, free_scale=True)
        tot = s0 * a.get("scale", 1.0)
        res = FP.residuals(FP.apply_anchor(om, a), g)
        diag.append({"label": r["label"], "similarity": True, "level": lv, "scale": round(tot, 3), "iou": res["iou"]})
        print("fit candidate:", diag[-1])
        if SIM_SCALE[0] <= tot <= SIM_SCALE[1] and res["iou"] >= SIM_IOU and (best is None or res["iou"] > best["key"]):
            best = {"key": res["iou"], "res": res, "a": a, "scale": s0, "o": o, "level": lv, "label": r["label"], "g": g,
                    "street_m": 0.0, "over_modelled": 0.0, "contain": False}
    return best


def autofit(m, code, log):
    """Search and apply the fit; returns info (accepted True / False, reason)."""
    import fit_plan as FP
    fps = footprints()
    outl = outlines(m)
    if not outl:
        return {"accepted": False, "reason": "no level outline"}
    ctr = shapely.union_all(list(outl.values())).centroid
    near = fps[fps.distance(ctr) < 300].copy()
    others = modelled(code)
    taken = shapely.union_all(list(near[near.code.isin(others)].geometry) or [shapely.Polygon()])
    mine = near[near.code == code]
    if code in UNION_FIT:  # the AU / OSM footprints the model (as delivered) overlaps, and its own code record: one union
        allo = shapely.union_all(list(outl.values()))
        ov = near[[g.intersection(allo).area >= 5 or c == code for g, c in zip(near.geometry, near.code)]]
        u = shapely.union_all(list(ov.geometry)).buffer(1, join_style="mitre").buffer(-1, join_style="mitre")
        u = max(shapely.get_parts(u), key=lambda q: q.area) if u.geom_type != "Polygon" else u
        mine = gpd.GeoDataFrame({"label": ["UNION:" + "+".join(ov.label)], "code": [code], "geometry": [u]}, crs=7854)
    rest = near[(near.code != code) & ~near.code.isin(others)]
    rest = rest[[g.intersection(taken).area < 0.3 * g.area for g in rest.geometry]]
    rd = roads()
    ix = json.loads((IM.PUB / "index.json").read_text(encoding="utf-8"))  # published indoor buildings (their real outlines)
    pub = shapely.union_all([g7(l["outline"]) for b in ix["buildings"] if b["code"] != code for l in b["levels"]] or [shapely.Polygon()])
    taken_all = shapely.union_all([taken, pub])

    diag = []

    def tries(cands, contain, strict=False, named=False):
        """strict (no code match): sheet scale as delivered and a shift <= 50 m only; anything else would be a guess.
        named (name match): sheet-scale factors for IoU and containment; containment needs no edge share."""
        best = None
        for _, r in cands.iterrows():
            g = r.geometry
            top = None
            for lv, o in outl.items():
                for s in (SCALES if named else [1.0] if strict or contain or code in UNION_FIT else SCALES):  # containment / union: scale 1
                    ratio = o.area * s * s / g.area
                    if contain:
                        if not 0.2 <= ratio <= 1.0 or lv != max(outl, key=lambda k: outl[k].area):
                            continue
                    elif not 0.7 <= ratio <= 1 / 0.7:
                        continue
                    om = shapely.affinity.scale(o, s, s, origin=o.centroid)
                    if contain:
                        a, inside, edge = IM.partial_anchor(om, g)
                        key = inside + (0.01 if s == 1 else 0)
                        res = {"inside": inside, "edge_within_1m": edge, **FP.residuals(FP.apply_anchor(om, a), g)}
                    else:
                        a = FP.fit(om, g)
                        res = FP.residuals(FP.apply_anchor(om, a), g)
                        key = res["iou"] + (0.02 if s == 1 else 0)  # sheet scale as delivered preferred on a near tie
                    fitted = FP.apply_anchor(om, a)
                    street = fitted.buffer(-2).intersection(rd).length if not rd.is_empty else 0
                    over = fitted.intersection(taken_all if strict else pub).area / fitted.area  # code match: published buildings only
                    shape_ok = ((res["inside"] >= 0.90 and (named or res["edge_within_1m"] >= 0.25)) if contain else res["iou"] >= 0.70)
                    ok = shape_ok and street <= 5 and over <= 0.1
                    ok = ok and (not strict or (a["dx"] ** 2 + a["dy"] ** 2) ** 0.5 <= 50)
                    if top is None or key > top[0]:  # best try per footprint (diagnostics)
                        top = (key, {"label": r["label"], "contain": contain, "scale": s, "level": lv, "iou": res.get("iou"),
                                     "inside": res.get("inside"), "edge": res.get("edge_within_1m"), "street_m": round(street, 1),
                                     "over": round(over, 3), "shift_m": round((a["dx"] ** 2 + a["dy"] ** 2) ** 0.5, 1)})
                    if ok and (best is None or key > best["key"]):
                        best = {"key": key, "res": res, "a": a, "scale": s, "o": o, "level": lv, "label": r["label"], "g": g,
                                "street_m": round(street, 1), "over_modelled": round(over, 3), "contain": contain}
            if top and not strict:
                diag.append(top[1])
                print("fit candidate:", top[1])
        return best

    if code in FIT_ENTRANCE_OSM and "osmp" in fps and (fps.osmp == code).any():  # round 5 item 5 (H): the entrance level alone
        r = fps[fps.osmp == code].iloc[0]
        elv = sorted(entrance_levels(m), key=int)[0]
        a, inside, edge = IM.partial_anchor(outl[elv], r.geometry)
        diag.append({"label": r["label"], "contain": True, "scale": 1.0, "level": elv, "inside": inside, "edge": edge})
        print("fit candidate:", diag[-1])
        if inside < 0.90:
            why = (f"needs model fix: the entrance level L{elv} alone is {inside:.0%} inside the OSM footprint {r['label']} "
                   "(containment, scale 1; >= 90 % needed)")
            log.add(elv, "", "georeference", "building skipped: " + why, "low", r.geometry.centroid)
            return {"accepted": False, "reason": why, "diag": diag}
        best = {"key": inside, "res": {"inside": inside, "edge_within_1m": edge, **FP.residuals(FP.apply_anchor(outl[elv], a), r.geometry)},
                "a": a, "scale": 1.0, "o": outl[elv], "level": elv, "label": r["label"], "g": r.geometry, "street_m": 0.0,
                "over_modelled": 0.0, "contain": True}
        how = f"OSM footprint, containment of the entrance level L{elv} alone"
        mine = rest = named = fps.iloc[0:0]
    elif code in FP_OSM and "osmp" in fps and (fps.osmp == code).any():  # round 5 (2026-12-14): the OSM building at the user's point
        at = fps[fps.osmp == code]
        print("OSM footprint at the point:", list(at.label), [round(g.area) for g in at.geometry])
        best, how = tries(at, False, named=True), "OSM footprint at the given point, IoU"
        if best is None:
            best, how = tries(at, True, named=True), "OSM footprint at the given point, containment"
        if best is None:  # no sheet scale fits: similarity fit (scale 0.3-3, rotation free), IoU >= 0.80 only
            best, how = similarity_fit(at.iloc[0], outl, diag), "OSM footprint at the given point, similarity fit"
        if best is None:
            why = f"OSM footprint at the given point ({at.label.iloc[0]}) does not fit (sheet scales; similarity IoU < 0.80)"
            log.add("", "", "georeference", "building skipped: " + why, "low", at.geometry.iloc[0].centroid)
            return {"accepted": False, "reason": why, "diag": diag}
        mine = rest = named = at.iloc[0:0]
    elif code in FP_POINTS:  # the user's point: the footprint containing it, else the nearest within 20 m (2026-12-14); nothing else
        lat, lon = FP_POINTS[code]
        P = shapely.Point(*TO_M.transform(lon, lat))
        at = fps[fps.contains(P)]
        if not len(at):
            d = fps.distance(P)
            at = fps[d == d.min()] if d.min() <= 20 else fps.iloc[0:0]
        print("footprints at the point:", list(at.label), [round(g.area) for g in at.geometry])
        best, how = tries(at, False, named=True), "footprint at the given point, IoU"
        if best is None:
            best, how = tries(at, True, named=True), "footprint at the given point, containment"
        if best is None:
            why = f"footprint at the given point ({', '.join(at.label) or 'none within 20 m'}) does not fit (IoU >= 0.70 or >= 90 % inside, sheet scales)"
            log.add("", "", "georeference", "building skipped: " + why, "low", P)
            return {"accepted": False, "reason": why, "diag": diag}
        mine = rest = named = at.iloc[0:0]
    else:
        best, how = tries(mine, False), "code match, IoU"
        if best is None and len(mine):
            best, how = tries(mine, True), "code match, containment"
    named = (name_matches(fps, m["index"].get("name") or "", code)
             if code not in FP_POINTS and code not in FP_OSM and code not in FIT_ENTRANCE_OSM else named)
    if best is None and len(named):  # name match: any distance within the campus extent, sheet-scale factors (2026-12-14)
        best, how = tries(named, False, named=True), "name match, IoU"
        if best is None:
            best, how = tries(named, True, named=True), "name match, containment"
    if best is None:
        best, how = tries(rest, False, strict=True), "nearby footprint by area and shape, IoU (scale 1, shift <= 50 m)"
    if best is None:
        why = (f"no footprint within 300 m fits (IoU >= 0.70 or >= 90 % inside, own block); code match: "
               f"{'yes' if len(mine) else 'none'}, name match: {', '.join(named.label) or 'none'}, {len(rest)} other candidates")
        if not len(mine) and not len(named):
            why = "needs footprint id (no code or name match); " + why
        log.add("", "", "georeference", "building skipped: " + why, "low", ctr)
        return {"accepted": False, "reason": why, "diag": diag}
    res, a, s, o = best["res"], best["a"], best["scale"], best["o"]
    c0 = o.centroid

    def xf(x, y):
        x, y = c0.x + (x - c0.x) * s, c0.y + (y - c0.y) * s
        return FP.transform_xy([[x, y]], a)[0]
    transform_model(m, xf)
    m["_fp"] = best["g"]
    conf = "high" if how.startswith("code") and not best["contain"] and res["iou"] >= 0.85 else "medium" if how.startswith("code") else "low"
    info = {"accepted": True, "footprint": best["label"], "how": how, "scale": round(s * a.get("scale", 1.0), 4), "iou": res["iou"], "median_m": res["median_m"],
            "inside": res.get("inside"), "rotation_deg": a["rotation_deg"], "shift_m": round((a["dx"] ** 2 + a["dy"] ** 2) ** 0.5, 2),
            "level": best["level"], "street_m": best["street_m"], "over_modelled": best["over_modelled"]}
    fitted = FP.apply_anchor(shapely.affinity.scale(o, s, s, origin=c0), a)
    log.add(best["level"], "", "georeference", f"fit to {best['label']} ({how}): scale {info['scale']}, IoU {res['iou']}, inside {res.get('inside')}, "
            f"rotation {a['rotation_deg']:.1f} deg, shift {info['shift_m']} m", conf, fitted.boundary)
    return info


# ---------- 2 floors ----------
def refit_levels(m, fp, log, inside=0.85, max_rot=12.0, max_shift=8.0):
    """A level whose outline is < `inside` within the footprint (+2 m) is refitted alone (rigid, rotation <= max_rot deg, shift <=
    max_shift m about its centroid, maximising the share inside); kept if it then passes and one of its stair / lift cores lies
    within 2 m of a same-kind core on a neighbouring level (a level without cores: kept, low confidence)."""
    from scipy.optimize import minimize
    fpb = fp.buffer(2.0)
    outl = outlines(m)
    lvls = sorted(outl, key=int)
    out = {}

    def cores(lv):
        return [(f["properties"]["category"], g7(f["geometry"]).centroid) for f in m["rooms"]["features"]
                if str(f["properties"]["level"]) == lv and f["properties"].get("category") in ("stair", "lift")]
    for lv in lvls:
        o = outl[lv]
        share0 = o.intersection(fpb).area / o.area
        if share0 >= inside:
            continue
        c = o.centroid

        def place(x):
            return shapely.affinity.translate(shapely.affinity.rotate(o, x[0], origin=c), x[1], x[2])

        def score(x):
            if abs(x[0]) > max_rot or (x[1] ** 2 + x[2] ** 2) ** 0.5 > max_shift:
                return 1.0
            q = place(x)
            return -(q.intersection(fpb).area / q.area + 0.1 * q.intersection(fp).area / q.union(fp).area)
        grid = [(r, dx, dy) for r in range(-12, 13, 2) for dx in range(-8, 9, 2) for dy in range(-8, 9, 2) if dx * dx + dy * dy <= 64]
        x0 = min(grid, key=score)
        x = minimize(score, x0, method="Nelder-Mead", options={"xatol": 0.01, "fatol": 1e-5, "maxiter": 300}).x
        share = place(x).intersection(fpb).area / place(x).area
        info = {"before": round(share0, 2), "after": round(share, 2), "rotation_deg": round(float(x[0]), 2),
                "shift_m": round(float((x[1] ** 2 + x[2] ** 2) ** 0.5), 2)}
        if share < inside:
            log.add(lv, "", "floor_registration", f"level refit rejected: {info} (< {inside:.0%} inside the footprint)", "low", o.boundary)
            out[lv] = dict(info, kept=False)
            continue
        R = np.radians(x[0])
        xf = lambda px, py, R=R, c=c, x=x: (c.x + (px - c.x) * np.cos(R) - (py - c.y) * np.sin(R) + x[1],  # noqa: E731
                                            c.y + (px - c.x) * np.sin(R) + (py - c.y) * np.cos(R) + x[2])
        mine = [(k, shapely.Point(*xf(p.x, p.y))) for k, p in cores(lv)]
        nb = [q for l2 in lvls if abs(lvls.index(l2) - lvls.index(lv)) == 1 for q in cores(l2)]
        match = [min((p.distance(q) for k2, q in nb if k2 == k), default=99) for k, p in mine]
        if mine and nb and min(match) > 2.0:
            log.add(lv, "", "floor_registration", f"level refit rejected: cores {min(match):.1f} m from the neighbouring levels' ({info})", "low", o.boundary)
            out[lv] = dict(info, kept=False, core_m=round(min(match), 2))
            continue
        transform_model(m, xf, level=lv)
        conf = "medium" if mine and nb else "low"
        log.add(lv, "", "floor_registration", f"level refit to the footprint: {info}" + (f", cores within {min(match):.1f} m" if mine and nb else ", no cores to check"),
                conf, place(x).boundary)
        out[lv] = dict(info, kept=True, core_m=round(min(match), 2) if mine and nb else None)
    return out



MAX_CROSSINGS = 8  # route wall crossings opened per building; more fails the route check
CROSS_CUT_M = 0.5  # an opening cut at a route wall crossing (1.0 m)
CORE_TOL_M = 1.5  # a level off the footprint passes when a stair / lift core lies within this of the fit level's


def model_cores(m):
    """{level: [(stair | lift, centroid)]} of the model's stair / lift rooms (EPSG:7854)."""
    out = {}
    for f in m["rooms"]["features"]:
        p = f["properties"]
        if IM.whole(p["level"]) and p.get("category") in ("stair", "lift"):
            out.setdefault(str(p["level"]), []).append((p["category"], g7(f["geometry"]).centroid))
    return out


def other_footprints(fp, code):
    """The published campus footprints (buildings.geojson) of other buildings: not this code, not >= 50 % inside the fitted footprint."""
    b = gpd.read_file(ROOT / "data" / "campus" / "CITY_WEST" / "buildings.geojson").to_crs(7854)
    gs = [(c or f"{u} {n or ''}", shapely.make_valid(g)) for g, c, u, n in zip(b.geometry, b["bldg_no"].fillna(""), b["bldg_uid"], b["bldg_name"]) if c != code]
    return [(k, g) for k, g in gs if not g.is_empty and g.intersection(fp).area < 0.5 * g.area]


ALIGN_MAX_M = 10.0  # a level whose cores are 1.5-10 m off is translated by the core offset; further off (or still failing): dropped
CLIP_MIN_M2 = 10.0  # overhang on a neighbour's footprint above this is clipped from the level
CLIP_MAX_SHARE = 0.15  # clipping more of a level than this fails the building
FP_POINTS = {"7B": (-34.925303238526915, 138.59102018304523), "HH": (-34.92276836116742, 138.59198665352045),  # lat, lon (user)
             "HC": (-34.92233538563005, 138.58950630939833), "CC": (-34.92600254213908, 138.59145705417728),
             "ER": (-34.92215416713355, 138.5916211579012), "SA": (-34.921210, 138.589690)}
FP_OSM = {"SA", "HH", "HC", "EM", "CC"}  # round 5 (2026-12-14): OSM building at the point (osm_points.py) instead of the AU record
FIT_ENTRANCE_OSM = {"H"}  # round 5 item 5: the entrance level alone, containment in the OSM footprint; else "needs model fix"
SIM_SCALE = (0.3, 3.0)
SIM_IOU = 0.80
INVENTED_PATH_M = {"7B": 60.0}  # round 6 (2026-12-15): 7B's entrances lie 54-56 m from the walk network (no lane in its block)
FIT_MIN = {"N": 0.75}  # fit level share inside its footprint (+2 m), default 0.85 (N: 2026-12-14, render decides)


def entrance_levels(m):
    ls = {str(n["level"]) for n in m["graph"]["nodes"] if n.get("entrance") and IM.whole(n["level"])}
    lv = sorted({str(f["properties"]["level"]) for f in m["rooms"]["features"] if IM.whole(f["properties"]["level"])}, key=int)
    return ls or set(lv[:1])


def drop_level(m, lv):
    """Remove a level: its rooms, walls, graph nodes and the edges touching them; lifts / stairs then pass it without a stop
    (fix_connectors links the levels either side)."""
    for key in ("rooms", "walls"):
        m[key]["features"] = [f for f in m[key]["features"] if str(f["properties"]["level"]) != lv]
    gone = {n["i"] for n in m["graph"]["nodes"] if str(n["level"]) == lv}
    m["graph"]["nodes"] = [n for n in m["graph"]["nodes"] if n["i"] not in gone]
    m["graph"]["edges"] = [e for e in m["graph"]["edges"] if e["a"] not in gone and e["b"] not in gone]
    m["index"]["levels"] = [l for l in m["index"]["levels"] if str(l["level"]) != lv]


def align_levels(m, fit_lv, fp, log):
    """Rule 2 (2026-12-14): a level < 85 % inside the footprint (+2 m) whose stair / lift cores are 1.5-10 m from the fit level's is
    translated by the core offset (rigid, no rotation) and rechecked; a level still failing, > 10 m off or without cores is dropped
    (not the entrance level: then the building fails). Returns (info, failures)."""
    fpb, info, fails = fp.buffer(2.0), {}, []
    ent = entrance_levels(m)
    fc = model_cores(m).get(fit_lv, [])
    for lv, o in sorted(outlines(m).items(), key=lambda x: int(x[0])):
        if lv == fit_lv:
            continue
        share = o.intersection(fpb).area / o.area

        def offs():
            pr = []
            for k, p in model_cores(m).get(lv, []):
                c = [q for k2, q in fc if k2 == k]
                if c:
                    q = min(c, key=p.distance)
                    pr.append((p.distance(q), q.x - p.x, q.y - p.y))
            return sorted(pr)
        pr = offs()
        d = pr[0][0] if pr else None
        if share >= 0.85 or (d is not None and d <= CORE_TOL_M):
            info[lv] = {"share": round(share, 2), "core_m": None if d is None else round(d, 2), "kept": True}
            continue
        moved = None
        if d is not None and d <= ALIGN_MAX_M:
            near = [x for x in pr if x[0] <= ALIGN_MAX_M]
            dx, dy = float(np.median([x[1] for x in near])), float(np.median([x[2] for x in near]))
            transform_model(m, lambda x, y, dx=dx, dy=dy: (x + dx, y + dy), level=lv)
            o2 = outlines(m).get(lv, o)
            share2 = o2.intersection(fpb).area / o2.area
            pr2 = offs()
            d2 = pr2[0][0] if pr2 else 99.0
            moved = (round((dx * dx + dy * dy) ** 0.5, 2), round(share2, 2), round(d2, 2))
            if share2 >= 0.85 or d2 <= CORE_TOL_M:
                log.add(lv, "", "floor_registration", f"level translated {moved[0]} m by its stair / lift core offset to the fit level L{fit_lv} "
                        f"(cores now {d2:.1f} m apart, {share2:.0%} inside)", "low", o2.boundary)
                info[lv] = {"share": round(share2, 2), "core_m": round(d2, 2), "moved_m": moved[0], "kept": True}
                continue
        if lv in ent:
            fails.append(f"entrance level L{lv} {share:.0%} inside, cores {'none' if d is None else f'{d:.1f} m'} off: cannot be dropped")
            info[lv] = {"share": round(share, 2), "core_m": d, "moved": moved, "kept": False}
            continue
        drop_level(m, lv)
        log.add(lv, "", "floor_registration", f"level dropped: {share:.0%} inside, cores {'none' if d is None else f'{d:.1f} m'} from the fit level's"
                + (f"; translated {moved[0]} m it was still off ({moved[1]:.0%} inside, cores {moved[2]} m)" if moved else "")
                + "; lifts / stairs pass it without a stop", "low", o.boundary)
        info[lv] = {"share": round(share, 2), "core_m": None if d is None else round(d, 2), "moved": moved, "kept": False, "dropped": True}
    return info, fails


def clip_overhang(m, code, log):
    """Rule 1 (2026-12-14): a level's overhang on a published neighbour's footprint (> 10 m2, outside the own footprint) is clipped:
    rooms cut, slivers < 2 m2 dropped, wall lines inside removed, the cut edge drawn as a wall (low). Fails when a level loses
    > 15 % of its room area or a labelled tier-1 room loses > 50 %; such a level is dropped instead (logged, low), unless it is an
    entrance level (then the building fails). Returns ({level: clip region}, info, failures)."""
    fp = m["_fp"]
    oth = other_footprints(fp, code)
    if not oth:
        return {}, {}, []
    O = shapely.union_all([q for _, q in oth]).difference(fp)
    regions, info, fails = {}, {}, []
    ent = entrance_levels(m)
    for lv, o in outlines(m).items():
        R = o.intersection(O)
        if R.area <= CLIP_MIN_M2:
            continue
        R = R.buffer(0.01)
        feats = [f for f in m["rooms"]["features"] if str(f["properties"]["level"]) == lv]
        before = sum(g7(f["geometry"]).area for f in feats)
        keep, lost, big = [], 0.0, []
        union0 = shapely.union_all([g7(f["geometry"]) for f in feats])
        for f in m["rooms"]["features"]:
            if str(f["properties"]["level"]) != lv:
                keep.append(f)
                continue
            g = g7(f["geometry"])
            if not g.intersects(R):
                keep.append(f)
                continue
            h = IM.polys_of(g.difference(R))
            h = shapely.union_all([q for q in shapely.get_parts(h) if q.area >= 2.0]) if not h.is_empty else h
            p = f["properties"]
            if p.get("room_id") and p.get("name") and IM.room_class(p["name"], p["room_id"])[1] == 1 and (g.area - (h.area if not h.is_empty else 0)) > 0.5 * g.area:
                big.append(p["room_id"])
            lost += g.area - (0 if h.is_empty else h.area)
            if not h.is_empty and h.area >= 2.0:
                keep.append({**f, "geometry": gj(h)})
        share = lost / before if before else 0
        info[lv] = {"clipped_m2": round(lost, 1), "share": round(share, 3), "by": [k for k, q in oth if q.intersects(R)]}
        if share > CLIP_MAX_SHARE or big:
            why = f"overhang clip would remove {share:.0%} of the level" + (f", tier-1 rooms > 50 %: {big}" if big else "")
            if lv in ent:  # rule 1b (2026-12-14): a failed clip drops the level, as for a misaligned one, unless it is an entrance level
                fails.append(f"entrance level L{lv}: {why}: cannot be dropped")
                continue
            drop_level(m, lv)
            info[lv]["dropped"] = True
            log.add(lv, "", "floor_registration", f"level dropped: {why} (overhanging {', '.join(info[lv]['by'])}); lifts / stairs pass it "
                    "without a stop", "low", o.boundary)
            continue
        m["rooms"]["features"] = keep
        for f in m["walls"]["features"]:  # wall lines inside the clipped area go
            if str(f["properties"]["level"]) == lv:
                g = g7(f["geometry"]).difference(R)
                ls = [q for q in shapely.get_parts(shapely.get_parts(g)) if q.geom_type == "LineString" and not q.is_empty]
                f["geometry"] = gj(shapely.MultiLineString(ls)) if ls else {"type": "MultiLineString", "coordinates": []}
        cut = R.boundary.intersection(union0.buffer(-0.05))  # the cut edge inside the floor: a wall
        ls = [q for q in shapely.get_parts(shapely.get_parts(cut)) if q.geom_type == "LineString" and q.length >= 0.3]
        if ls:
            m["walls"]["features"].append({"type": "Feature", "properties": {"level": lv, "inferred": True}, "geometry": gj(shapely.MultiLineString(ls))})
        regions[lv] = R
        log.add(lv, "", "overhang_clipped", f"{lost:.1f} m2 ({share:.0%} of the level) overhanging {', '.join(info[lv]['by'])} clipped; cut edge drawn as a wall",
                "low", R)
    return regions, info, fails


def register(m, ref, log, outl):
    reg = IM.register_levels(m, str(ref))
    for lv, r in reg.items():
        g = outl.get(lv, shapely.Point()).boundary if lv in outl else shapely.Point()
        if r.get("accepted"):
            log.add(lv, "", "floor_registration", f"registered to L{ref}: rotation {r['rotation_deg']} deg, shift {r['shift_m']} m, "
                    f"median {r['median_m']} m", "high", g)
        else:
            log.add(lv, "", "floor_registration", f"registration rejected ({r.get('note') or r}): fit-level transform kept", "medium", g)
    return reg


# ---------- work copy of the rooms (EPSG:7854) ----------
def work(m):
    return [{"p": dict(f["properties"]), "g": g7(f["geometry"]), "lv": str(f["properties"]["level"])}
            for f in m["rooms"]["features"]]


def unwork(m, W):
    m["rooms"]["features"] = [{"type": "Feature", "properties": {**w["p"], "level": w["lv"]}, "geometry": gj(w["g"])}
                              for w in W if not w["g"].is_empty and w["g"].area > 0.05]


def is_circ(w):
    return w["p"].get("category") in CIRC or (not w["p"].get("room_id") and w["p"].get("category") not in ("void", "stair", "lift"))


def shared(a, b):
    s = a.boundary.intersection(b.buffer(0.6))
    return s.length if not s.is_empty else 0.0


# ---------- 5 labels ----------
def simil(A, B):
    ma, mb = A.mean(0), B.mean(0)
    A0, B0 = A - ma, B - mb
    U, S, Vt = np.linalg.svd(A0.T @ B0)
    D = np.diag([1, np.sign(np.linalg.det(Vt.T @ U.T))])
    R = Vt.T @ D @ U.T
    s = float((S * np.diag(D)).sum() / (A0 ** 2).sum())
    return s * R, mb - ma @ (s * R).T


def label_points(m, code, W):
    """{level: [(id, name, Point)]}: each labels CSV mapped by a similarity fit of its points to their rooms, trimmed 3x."""
    out = {}
    d = IM.MODELS / code / "labels"
    for f in sorted(d.glob(f"{code}_*.csv")) if d.exists() else []:
        lv0 = f.stem[len(code) + 1:]
        lv = mezz_target(lv0) or lv0
        if not IM.whole(lv):
            continue
        L = pd.read_csv(f)
        L = L[L["id"].notna() & (L.get("keep", 1) != 0)]
        rr = {}
        for w in W:
            if w["lv"] == lv and w["p"].get("room_id") and w["p"]["room_id"] not in rr:
                rr[w["p"]["room_id"]] = w["g"]
        have = L[L["id"].isin(rr)]
        if len(have) < 3:
            continue
        A = have[["x_m", "y_m"]].to_numpy(float)
        B = np.array([[rr[i].representative_point().x, rr[i].representative_point().y] for i in have["id"]])
        M, t = simil(A, B)
        for _ in range(3):
            dd = np.linalg.norm(A @ M.T + t - B, axis=1)
            k = dd <= np.quantile(dd, 0.7)
            M, t = simil(A[k], B[k])
        xy = L[["x_m", "y_m"]].to_numpy(float) @ M.T + t
        ar = L["area_m2"] if "area_m2" in L else [None] * len(L)
        out.setdefault(lv, []).extend([i, str(n) if pd.notna(n) else "", shapely.Point(x, y), float(a) if pd.notna(a) else None]
                                      for i, n, (x, y), a in zip(L["id"], L["name"], xy, ar))
    return out


def labels_outside(W, labels):
    """{level: [ids]} of labels not inside a polygon with their id."""
    out = {}
    for lv, labs in labels.items():
        polys = {}
        for w in W:
            if w["lv"] == lv and w["p"].get("room_id"):
                polys.setdefault(w["p"]["room_id"], []).append(w["g"])
        out[lv] = [x[0] for x in labs if not any(g.distance(x[2]) <= LABEL_TOL_M for g in polys.get(x[0], []))]
    return out


def fix_labels(W, labels, log):
    for lv, labs in labels.items():
        bad = set(labels_outside(W, {lv: labs})[lv])
        for lab in labs:
            rid, name, p, area = lab
            if rid not in bad:
                continue
            here = [w for w in W if w["lv"] == lv]
            holds = lambda w: any(x[2].within(w["g"]) for x in labs)  # noqa: E731
            own = next((w for w in here if w["p"].get("room_id") == rid), None)
            cand = [w for w in here if w is not own and w["p"].get("category") not in ("void", "stair", "lift", "circulation")
                    and w["g"].distance(p) <= 5 and not holds(w)]
            fits = lambda w: not area or 0.5 * area <= w["g"].area + (own["g"].area if own is not None and shared(own["g"], w["g"]) >= 0.5 else 0) <= 2 * area  # noqa: E731
            cand = [w for w in cand if w["g"].area >= 4 and fits(w)]  # a room (not a fragment) of about the label's area
            if cand:
                t = min(cand, key=lambda w: w["g"].distance(p))
                dist = t["g"].distance(p)
                lab[2] = t["g"].representative_point()  # the label moves into the room
                t["p"].update(room_id=rid, name=name or (own["p"].get("name") if own else ""),
                              category=(own["p"]["category"] if own else "other") if t["p"].get("category") in CIRC else t["p"]["category"])
                if own is not None and shared(own["g"], t["g"]) >= 0.5:
                    t["g"] = IM.polys_of(shapely.union_all([t["g"], own["g"]]).buffer(0.01).buffer(-0.01))
                    W.remove(own)
                    log.add(lv, rid, "label_outside", f"label in an unlabelled space ({dist:.1f} m): merged with its room", "medium", p)
                else:
                    if own is not None:
                        own["p"].update(room_id=None, name="", category="unnamed")
                    log.add(lv, rid, "label_outside" if own is not None else "label_no_polygon",
                            f"id moved to the nearest unlabelled room ({dist:.1f} m)" + ("; old polygon now unnamed space" if own is not None else ""),
                            "medium", p)
                continue
            sq = shapely.box(p.x - 1.5, p.y - 1.5, p.x + 1.5, p.y + 1.5)
            holder = next((w for w in here if w["g"].contains(p)), None)
            if holder is not None:
                new = IM.polys_of(sq.intersection(holder["g"]))
                holder["g"] = IM.polys_of(holder["g"].difference(new))
            else:
                new = IM.polys_of(sq.difference(shapely.union_all([w["g"] for w in here])))
            if new.is_empty or new.area < 1:
                log.add(lv, rid, "label_outside", "not fixed: no space to carve at the label", "low", p)
                continue
            if own is not None:
                own["p"].update(room_id=None, name="", category="unnamed")
            W.append({"lv": lv, "g": new, "p": {"level": lv, "room_id": rid, "name": name, "category": own["p"]["category"] if own and own["p"]["category"] not in CIRC else "other",
                                                "tier": 1, "inferred": True}})
            log.add(lv, rid, "label_outside" if own is not None else "label_no_polygon",
                    f"~3 x 3 m room carved at the label from {holder['p'].get('room_id') or 'unnamed space' if holder else 'empty floor'}", "low", new)


# ---------- 6 overlaps ----------
def overlap_sum(W, lv):
    gs = [w["g"] for w in W if w["lv"] == lv]
    tree = shapely.STRtree(gs)
    return sum(gs[i].intersection(gs[j]).area for i, j in zip(*tree.query(gs, predicate="intersects")) if i < j)


def fix_overlaps(W, labels, log):
    for lv in sorted({w["lv"] for w in W if IM.whole(w["lv"])}, key=int):
        here = [w for w in W if w["lv"] == lv]
        lab = {}
        for rid, _, p, _a in labels.get(lv, []):
            lab.setdefault(rid, []).append(p)
        small = 0
        for i, a in enumerate(here):
            for b in here[i + 1:]:
                if a["g"].is_empty or b["g"].is_empty or not a["g"].intersects(b["g"]):
                    continue
                ov = a["g"].intersection(b["g"])
                if ov.area <= 0.01:
                    continue
                la = any(ov.contains(p) for p in lab.get(a["p"].get("room_id"), []))
                lb = any(ov.contains(p) for p in lab.get(b["p"].get("room_id"), []))
                keep, lose = (a, b) if la and not lb else (b, a) if lb and not la else sorted((a, b), key=lambda w: w["g"].area)
                lose["g"] = IM.polys_of(lose["g"].difference(keep["g"]))
                if ov.area < 0.5:
                    small += 1
                    continue
                log.add(lv, f"{keep['p'].get('room_id') or 'unnamed'} / {lose['p'].get('room_id') or 'unnamed'}", "overlap",
                        f"{ov.area:.1f} m2 given to {keep['p'].get('room_id') or 'the unnamed space'} ({'holds its label' if la or lb else 'smaller room'})",
                        "high" if la or lb else "medium", ov)
        if small:
            log.add(lv, "", "overlap", f"{small} overlap slivers < 0.5 m2 given to the label holder / smaller room", "high",
                    shapely.union_all([w["g"] for w in here]).centroid)


# ---------- 7 floor gaps ----------
def floor_outline(W, walls, lv):
    u = shapely.union_all([w["g"] for w in W if w["lv"] == lv])
    o = shapely.union_all([u, walls.get(lv, shapely.Polygon())]).buffer(0.75).buffer(-0.75)
    parts = []
    for q in shapely.get_parts(o):
        if q.geom_type != "Polygon":
            continue
        holes = [h for h in q.interiors if shapely.Polygon(h).area >= 150]  # larger holes: atria / courtyards stay open
        parts.append(shapely.Polygon(q.exterior, holes))
    return shapely.union_all(parts) if parts else shapely.Polygon(), u


def coverage(W, walls, lv):
    o, u = floor_outline(W, walls, lv)
    return round(100 * u.buffer(0.15).intersection(o).area / o.area, 1) if o.area else 100.0


def wall_buffers(m):
    wl = {}
    for f in m["walls"]["features"]:
        wl.setdefault(str(f["properties"]["level"]), []).append(g7(f["geometry"]))
    return {lv: shapely.union_all(v).buffer(0.1) for lv, v in wl.items()}


def fix_gaps(W, walls, log, open_m=0.25, min_a=1.0, below=None):
    """Floor gaps join the neighbouring circulation, else become new circulation. below: only levels with coverage < below %
    (the second, finer pass after the shafts and carved rooms: slivers >= min_a m2 and wider than 2 x open_m)."""
    for lv in sorted({w["lv"] for w in W if IM.whole(w["lv"])}, key=int):
        if below is not None and coverage(W, walls, lv) >= below:
            continue
        o, u = floor_outline(W, walls, lv)
        gaps = o.difference(u.buffer(0.15)).buffer(-open_m).buffer(open_m)
        for q in sorted((q for q in shapely.get_parts(gaps) if q.geom_type == "Polygon" and q.area > min_a), key=lambda q: -q.area):
            piece = IM.polys_of(q.buffer(0.15).difference(shapely.union_all([w["g"] for w in W if w["lv"] == lv])))
            if piece.is_empty:
                continue
            nb = [(shared(piece, w["g"]), w) for w in W if w["lv"] == lv and is_circ(w) and w["g"].distance(piece) < 0.4]
            nb = [x for x in nb if x[0] >= 0.5]
            if nb:
                _, w = max(nb, key=lambda x: x[0])
                w["g"] = IM.polys_of(shapely.union_all([w["g"], piece]).buffer(0.01).buffer(-0.01))
                log.add(lv, w["p"].get("room_id") or "", "floor_not_covered", f"{piece.area:.1f} m2 gap joined to the neighbouring circulation", "medium", piece)
            else:
                W.append({"lv": lv, "g": piece, "p": {"level": lv, "room_id": None, "name": "", "category": "unnamed", "tier": 0, "inferred": True}})
                log.add(lv, "", "floor_not_covered", f"{piece.area:.1f} m2 gap made new circulation", "low", piece)


# ---------- 3 stairs / lifts ----------
class Nodes:
    def __init__(self, m):
        self.m, self.nxt = m, max(n["i"] for n in m["graph"]["nodes"]) + 1

    def add(self, lv, p, kind, room="", cut=None, **kw):
        lon, lat = TO_LL.transform(p.x, p.y)
        self.m["graph"]["nodes"].append({"i": self.nxt, "level": str(lv), "z": 0, "lon": lon, "lat": lat, "kind": kind,
                                         "entrance": kind == "entrance", "steps": False, "room": room, **kw})
        if kind in ("door", "opening"):
            self.m.setdefault("_cuts", []).append((str(lv), p, cut or DOOR_CUT_M))
        self.nxt += 1
        return self.nxt - 1


DOOR_CUT_M = 0.6  # an inferred door opens the wall lines within this of its point (a 1.2 m opening)


def apply_cuts(m):
    """Inferred doors are openings: the model's wall lines within DOOR_CUT_M of each inferred door point are removed."""
    cuts = {}
    for lv, p, rad in m.pop("_cuts", []):
        cuts.setdefault(lv, []).append(p.buffer(rad))
    for f in m["walls"]["features"]:
        lv = str(f["properties"]["level"])
        if lv in cuts:
            g = g7(f["geometry"]).difference(shapely.union_all(cuts[lv]))
            ls = [q for q in shapely.get_parts(shapely.get_parts(g)) if q.geom_type == "LineString" and not q.is_empty]
            f["geometry"] = gj(shapely.MultiLineString(ls)) if ls else {"type": "MultiLineString", "coordinates": []}


def cut_batch(m, rec, kind):
    """apply_cuts, recording the inferred door / opening nodes added since the last batch and this batch's cuts (EPSG:7854) in
    rec["batches"] (the build's stable-door record, published as graph["inferred_doors"])."""
    rows = rec["log"].rows[rec["log_n"]:]
    rec["batches"].append({"kind": kind, "tried": sorted(rec["tried"]), "nodes": [dict(n) for n in m["graph"]["nodes"][rec["n"]:]],
                           "cuts": [[str(lv), p.x, p.y, rad] for lv, p, rad in m.get("_cuts", [])],
                           "log": [[r["level"], r["room_id"], r["issue"], r["fix"], r["confidence"]] for r in rows]})
    rec["n"], rec["log_n"] = len(m["graph"]["nodes"]), len(rec["log"].rows)
    apply_cuts(m)


def reuse_doors(code, m, rec, log):
    """Stable doors (2026-12-18): the published build's inferred doors / openings are fixed input, added before the first convert;
    fix_doors then only adds doors for rooms still unreachable. The published graph's inferred_doors record (batches of nodes and
    cuts) is replayed exactly, batch by batch, so a re-export with unchanged rules reproduces the published files. A build published
    before the record: its doors are recovered from the published graph: nodes joining two rooms that are not within 0.3 m of a
    door, opening, entrance or connector stop of the model (kind door, linked to both rooms, DOOR_CUT_M cut). Returns the count.
    STABLE_DOORS_SRC (a graph.json path) replaces the published graph (tests)."""
    import os
    src = Path(os.environ["STABLE_DOORS_SRC"]) if os.environ.get("STABLE_DOORS_SRC") else IM.PUB / f"{code}_graph.json"
    if not src.exists():
        return 0
    pg = json.loads(src.read_text(encoding="utf-8"))
    if "inferred_doors" in pg:
        n = 0
        for b in pg["inferred_doors"]:
            m["graph"]["nodes"].extend(dict(x) for x in b["nodes"])
            m["_cuts"] = [(lv, shapely.Point(x, y), rad) for lv, x, y, rad in b["cuts"]]
            for lv, rid, issue, fix, conf in b.get("log", []):  # the fixes they were, so the build's fix counts stay the same
                log.rows.append({"code": code, "level": lv, "room_id": rid, "issue": issue, "fix": fix, "confidence": conf, "geometry": None})
            n += len(b["nodes"])
            rec["tried"] |= {tuple(t) for t in b.get("tried", [])}
            cut_batch(m, rec, b.get("kind", "doors"))
        print(f"stable doors: {n} inferred doors / openings of the published build reused ({src.name}, {len(pg['inferred_doors'])} batches)")
        return n
    have = [(str(x["level"]), shapely.Point(*TO_M.transform(x["lon"], x["lat"]))) for x in m["graph"]["nodes"]]
    rooms_at = {}
    for (a, b, *_rest), rm in zip(pg["edges"], pg["edge_rooms"]):
        if _rest[2] == "walk" and rm:
            rooms_at.setdefault(a, set()).add(rm)
            rooms_at.setdefault(b, set()).add(rm)
    NN, n = Nodes(m), 0
    for i, rms in sorted(rooms_at.items()):
        if len(rms) < 2:
            continue
        lon, lat, lv = pg["nodes"][i][0], pg["nodes"][i][1], str(int(pg["nodes"][i][2]))
        p = shapely.Point(*TO_M.transform(lon, lat))
        if any(l == lv and p.distance(q) <= 0.3 for l, q in have):
            continue
        NN.add(lv, p, "door", inferred=True, link=sorted(rms)[:2])
        have.append((lv, p))
        n += 1
    if n:
        cut_batch(m, rec, "recovered")
        print(f"stable doors: {n} inferred doors recovered from the published graph ({src.name})")
    return n


def join_circulation(W, s, NN, log, lv, what):
    """A door from the new shaft item s to the nearest circulation (else the neighbour with the longest shared edge)."""
    nb = [w for w in W if w is not s and w["lv"] == lv and w["g"].distance(s["g"]) < 0.6]
    if not nb:
        log.add(lv, "", "connector_unmatched", f"{what}: no neighbour to join", "low", s["g"])
        return
    circ = [w for w in nb if is_circ(w)]
    t = max(circ or nb, key=lambda w: shared(s["g"], w["g"]))
    door_between(s["g"], t["g"], NN, lv)


def door_between(a, b, NN, lv):
    sh = a.boundary.intersection(b.buffer(0.6))
    parts = [q for q in shapely.get_parts(sh) if q.geom_type == "LineString"] if not sh.is_empty else []
    c = max(parts, key=lambda q: q.length).interpolate(0.5, normalized=True) if parts else shapely.ops.nearest_points(a, b)[0]
    q = shapely.ops.nearest_points(c, b)[1]
    mid = shapely.Point((c.x + q.x) / 2, (c.y + q.y) / 2)
    NN.add(lv, mid, "door", inferred=True)
    return mid


def carve(W, lv, shaft, kind, NN, log, what):
    for w in [w for w in W if w["lv"] == lv and w["g"].intersects(shaft)]:
        if w["p"].get("room_id") and w["g"].intersection(shaft).area >= 0.8 * w["g"].area:
            log.add(lv, w["p"]["room_id"], "connector_unmatched", f"{what} not placed: named room {w['p']['room_id']} at the position", "low", shaft)
            return None  # a named room (office, riser, store) sits there: not a shaft
    for w in [w for w in W if w["lv"] == lv and w["g"].intersects(shaft)]:
        rest = IM.polys_of(w["g"].difference(shaft))
        if w["p"].get("room_id") and (rest.is_empty or rest.area < 0.05):
            continue  # a named room is never removed
        w["g"] = rest
        if w["g"].is_empty or w["g"].area < 0.5:
            W.remove(w)
    s = {"lv": lv, "g": shaft, "p": {"level": lv, "room_id": None, "name": "", "category": kind, "tier": 1, "inferred": True}}
    W.append(s)
    join_circulation(W, s, NN, log, lv, what)
    return s


def suffix(rid, code, lv):
    rid = rid or ""
    return rid[len(f"{code}{lv}"):] if rid.startswith(f"{code}{lv}") else ""


def fix_connectors(m, W, code, log):
    NN = Nodes(m)
    lvls = sorted({w["lv"] for w in W if IM.whole(w["lv"])}, key=int)
    nodes = {n["i"]: n for n in m["graph"]["nodes"]}
    pt = lambda n: shapely.Point(*TO_M.transform(n["lon"], n["lat"]))  # noqa: E731
    conn = set()  # (id(item), other level)

    def item_at(lv, p, kind):
        c = [w for w in W if w["lv"] == lv and w["p"].get("category") == kind and w["g"].distance(p) <= 1.0]
        return min(c, key=lambda w: w["g"].distance(p)) if c else None
    for e in m["graph"]["edges"]:
        if e["kind"] in ("stair", "lift") and e["a"] in nodes and e["b"] in nodes:
            a, b = nodes[e["a"]], nodes[e["b"]]
            if IM.whole(a["level"]) and IM.whole(b["level"]) and a["level"] != b["level"]:
                for x, y in ((a, b), (b, a)):
                    w = item_at(str(x["level"]), pt(x), e["kind"])
                    if w is not None:
                        conn.add((id(w), str(y["level"])))
    outl = {lv: floor_outline(W, {}, lv)[0] for lv in lvls}

    def link(a, b, kind, conf, how):
        na = NN.add(a["lv"], a["g"].representative_point(), "room", inferred=True)
        nb = NN.add(b["lv"], b["g"].representative_point(), "room", inferred=True)
        m["graph"]["edges"].append({"a": na, "b": nb, "dist": 0.0, "kind": kind, "step_free": kind == "lift", "inferred": True,
                                    "approximate": conf != "high"})
        conn.add((id(a), b["lv"]))
        conn.add((id(b), a["lv"]))
        log.add(a["lv"], a["p"].get("room_id") or "", "connector_unmatched", f"{kind} L{a['lv']} -> L{b['lv']}: {how}", conf,
                shapely.union_all([a["g"].centroid, b["g"].centroid]).envelope.buffer(0.5))

    pairs = list(zip(lvls, lvls[1:]))
    for lo, hi in pairs + [(b, a) for a, b in reversed(pairs)]:  # upward pass, then downward
        for s in [w for w in W if w["lv"] == lo and w["p"].get("category") in ("stair", "lift")]:
            kind = s["p"]["category"]
            if (id(s), hi) in conn:
                continue
            other = [w for w in W if w["lv"] == hi and w["p"].get("category") == kind]
            sx = suffix(s["p"].get("room_id"), code, lo)
            t = next((w for w in other if (sx and suffix(w["p"].get("room_id"), code, hi) == sx)
                      or (s["p"].get("name") and w["p"].get("name") == s["p"].get("name"))), None)
            if t is not None:
                link(s, t, kind, "high", f"matched by id / name ({t['p'].get('room_id') or t['p'].get('name')})")
                continue
            near = sorted(other, key=lambda w: w["g"].centroid.distance(s["g"].centroid))
            if near and near[0]["g"].centroid.distance(s["g"].centroid) <= 10:
                link(s, near[0], kind, "medium", f"same type within {near[0]['g'].centroid.distance(s['g'].centroid):.1f} m")
                continue
            shaft = IM.polys_of(s["g"].intersection(outl[hi]))
            if shaft.is_empty or shaft.area < 0.6 * s["g"].area:
                continue  # the shaft lies outside the next level's floor: the stair / lift ends here
            t = carve(W, hi, shaft, kind, NN, log, f"invented {kind} shaft")
            if t is None:
                continue
            link(s, t, kind, "low", f"shaft invented at the same position on L{hi} (carved, joined to circulation)")
    # every level with tier-1 rooms gets a lift
    served = {w["lv"] for w in W if w["p"].get("category") == "lift" and any((id(w), l) in conn for l in lvls)}
    need = [lv for lv in lvls if lv not in served and any(tier1(w) for w in W if w["lv"] == lv)]
    c = shapely.union_all(list(outl.values())).centroid
    while need and len(lvls) > 1:
        lv0 = need[0]
        cores = [w for w in W if w["p"].get("category") == "stair" and outl[lv0].contains(w["g"].representative_point())] \
            or [w for w in W if w["lv"] == lv0 and is_circ(w)]
        if not cores:
            log.add(lv0, "", "connector_unmatched", "no lift: no stair core or circulation to place one", "low", outl[lv0].centroid)
            need.pop(0)
            continue
        P = min(cores, key=lambda w: w["g"].distance(c))["g"].representative_point()
        sq = shapely.box(P.x - 1, P.y - 1, P.x + 1, P.y + 1)
        i = j = lvls.index(lv0)
        while i > 0 and outl[lvls[i - 1]].contains(P):
            i -= 1
        while j < len(lvls) - 1 and outl[lvls[j + 1]].contains(P):
            j += 1
        stack = [carve(W, lv, sq, "lift", NN, log, "invented core lift") for lv in lvls[i:j + 1]]
        for a, b in zip(stack, stack[1:]):
            if a is None or b is None:
                continue
            link(a, b, "lift", "low", f"lift invented at the core nearest the building centre (step-free, unverified; for L{lv0})")
        need = [l for l in need if l not in lvls[i:j + 1]]
        if len(stack) < 2:
            log.add(lv0, "", "connector_unmatched", "lift not linked: no other level contains the core", "low", P)


def stops_inside(m, W, log):
    """Model connector stops on / near their stair or lift outline move 0.5 m inside the polygon (the stop is in the stair)."""
    nodes = {n["i"]: n for n in m["graph"]["nodes"]}
    for e in m["graph"]["edges"]:
        if e["kind"] not in ("stair", "lift") or e.get("inferred"):
            continue
        for k in (e["a"], e["b"]):
            n = nodes.get(k)
            if n is None or n.get("_moved") or not IM.whole(n["level"]):
                continue
            p = shapely.Point(*TO_M.transform(n["lon"], n["lat"]))
            cand = [w for w in W if w["lv"] == str(n["level"]) and w["p"].get("category") == e["kind"] and w["g"].distance(p) <= 1.0]
            if not cand:
                continue
            w = min(cand, key=lambda w: w["g"].distance(p))
            inner = w["g"].buffer(-0.5)
            if inner.is_empty or inner.contains(p):
                continue
            q = shapely.ops.nearest_points(inner, p)[0]
            n["lon"], n["lat"] = TO_LL.transform(q.x, q.y)
            n["_moved"] = True
            log.add(n["level"], w["p"].get("room_id") or "", "connector_unmatched", f"{e['kind']} stop moved {p.distance(q):.1f} m inside its polygon",
                    "medium", shapely.LineString([p, q]))


def tier1(w):
    rid, nm = w["p"].get("room_id"), w["p"].get("name") or ""
    return bool(rid and nm) and IM.room_class(nm, rid)[1] == 1 and w["p"].get("category") not in ("stair", "lift", "void")


# ---------- 4 entrances ----------
def fix_entrances(m, outdoor, log):
    walk = shapely.union_all([shapely.LineString(np.c_[TO_M.transform([v[0] for v in g], [v[1] for v in g])])
                              for g, ed in zip(outdoor["geom"], outdoor["edges"]) if g and ed[4] == "walk"])
    ents = [n for n in m["graph"]["nodes"] if n.get("entrance") and IM.whole(n["level"])]
    if ents and min(walk.distance(shapely.Point(*TO_M.transform(n["lon"], n["lat"]))) for n in ents) <= 15:
        return
    lvls = sorted({int(f["properties"]["level"]) for f in m["rooms"]["features"] if IM.whole(f["properties"]["level"])})
    lv = str(lvls[0])
    W = [w for w in work(m) if w["lv"] == lv]
    o = shapely.union_all([w["g"].buffer(0.3) for w in W]).buffer(-0.3)
    o = max(shapely.get_parts(o), key=lambda g: g.area) if o.geom_type != "Polygon" else o
    ob = shapely.Polygon(o.exterior).boundary
    cands = []
    if OSM_PATHS.exists():
        for e in json.loads(OSM_PATHS.read_text(encoding="utf-8"))["elements"]:
            if e["type"] == "node" and "entrance" in e.get("tags", {}):
                p = shapely.Point(*TO_M.transform(e["lon"], e["lat"]))
                if ob.distance(p) <= 2.0:
                    cands.append((walk.distance(p), ob.interpolate(ob.project(p)), "OSM entrance node", "medium"))
    if not cands:
        for n in m["graph"]["nodes"]:
            if n["kind"] == "door" and str(n["level"]) == lv:
                p = shapely.Point(*TO_M.transform(n["lon"], n["lat"]))
                if ob.distance(p) <= 1.5:
                    cands.append((walk.distance(p), p, "ground-outline door nearest the walk network", "medium"))
    if not cands:
        circ = shapely.union_all([w["g"] for w in W if is_circ(w)] or [shapely.Polygon()])
        pts = [ob.interpolate(k * 2.0) for k in range(int(ob.length / 2))]
        near_c = [p for p in pts if circ.distance(p) <= 1.0] or pts
        cands = [(walk.distance(p), p, "new door where circulation meets the outline nearest the walk network", "low") for p in near_c]
    cands.sort(key=lambda c: c[0])
    chosen = []
    for c in cands:
        if all(c[1].distance(q[1]) >= 8 for q in chosen):
            chosen.append(c)
        if len(chosen) == 3:
            break
    NN = Nodes(m)
    for d, p, how, conf in chosen:
        rid = min(W, key=lambda w: w["g"].distance(p))["p"].get("room_id") or ""
        NN.add(lv, p, "entrance", room=f"{lv}:{rid}" if rid else "", approximate=True)
        log.add(lv, "", "missing_entrance", f"entrance: {how} ({d:.1f} m to the walk network; step-free unverified)", conf, p)
    m["summary"]["entrances"] = len(chosen)


# ---------- 8 doors ----------
def fix_doors(m, code, g, st, log, tried):
    """One pass: rooms not reached from an entrance get an inferred door to a reached neighbour (circulation first, then tier-1,
    then any), in waves outward; unreached tier-2 rooms become bridges only when nothing else connects. Returns doors added."""
    items, n_u = [], {}
    for f in m["rooms"]["features"]:
        p = f["properties"]
        if not IM.whole(p["level"]):
            continue
        lv = int(p["level"])
        rid = p.get("room_id")
        if rid:
            cat, tier = IM.room_class(p.get("name") or "", rid)
        else:  # as import_models.convert
            n_u[lv] = n_u.get(lv, 0) + 1
            rid = f"{code}{lv}-U{n_u[lv]:02d}"
            nm = p.get("name") or ""
            cat, tier = ("services", 2) if p["category"] == "void" else IM.room_class(nm, rid) if nm else ("circulation", 1)
        if p["category"] in ("lift", "stair"):
            cat, tier = p["category"], 1
        gr = st.get("g7", {}).get((lv, rid))  # regularise v2: the published (regularised) shape; a merged unnamed space is gone
        if st.get("g7") and gr is None:
            continue
        items.append({"lv": lv, "rid": rid, "cat": cat, "tier": tier, "g": gr if gr is not None else g7(f["geometry"])})
    adj = {}
    for i, a in enumerate(items):
        for j, b in enumerate(items):
            if j > i and a["lv"] == b["lv"] and a["g"].distance(b["g"]) < 0.6:
                s = shared(a["g"], b["g"])
                if s >= 0.6:
                    adj.setdefault(i, {})[j] = s
                    adj.setdefault(j, {})[i] = s
    E = {}  # step-free reach: a room reached only by stairs still lacks a door on its own level
    for a, b, _, _, k in g["edges"]:
        if k not in ("stair", "stair_approx", "steps"):
            E.setdefault(a, []).append(b)
            E.setdefault(b, []).append(a)
    ent = [n for n in g["entrances"] if n not in st["steps_entrances"]] or list(g["entrances"])
    R, todo = set(ent), list(ent)
    while todo:
        for v in E.get(todo.pop(), []):
            if v not in R:
                R.add(v)
                todo.append(v)
    reached = {i for i, it in enumerate(items) if st["centres"].get(it["rid"]) in R}
    NN, added = Nodes(m), 0

    def wave(allow_t2_nb, targets):
        new = []
        for k in targets:
            nbs = [j for j in adj.get(k, {}) if j in reached and (allow_t2_nb or items[j]["tier"] == 1) and (k, j) not in tried]
            if nbs:
                new.append((k, min(nbs, key=lambda j: (0 if items[j]["cat"] == "circulation" else 1 if items[j]["tier"] == 1 else 2, -adj[k][j]))))
        for k, j in new:
            door_between(items[k]["g"], items[j]["g"], NN, items[k]["lv"])
            tried.add((k, j))
            reached.add(k)
            kind = "circulation" if items[j]["cat"] == "circulation" else "tier-1 neighbour" if items[j]["tier"] == 1 else "any neighbour (tier 2)"
            log.add(items[k]["lv"], items[k]["rid"], "unreachable", f"inferred door to {items[j]['rid']} ({kind}, longest shared edge)",
                    "medium" if items[j]["tier"] == 1 else "low", items[k]["g"].representative_point())
        return len(new)
    for _ in range(200):
        t1 = [k for k, it in enumerate(items) if k not in reached and it["tier"] == 1]
        if not t1:
            break
        n = wave(False, t1) or wave(True, t1)
        if not n:  # bridge: an unreached tier-2 room between reached space and an unreached tier-1 room
            br = [k for k, it in enumerate(items) if k not in reached and it["tier"] == 2
                  and any(j in reached for j in adj.get(k, {})) and any(j in t1 for j in adj.get(k, {}))]
            n = wave(True, br[:1])
        if not n:  # no shared edge: an invented opening to the nearest reached circulation within 2 m (low)
            for k in t1:
                near = [(items[k]["g"].distance(items[j]["g"]), j) for j in reached if items[j]["lv"] == items[k]["lv"]
                        and items[j]["cat"] == "circulation" and (k, j) not in tried]
                near = [x for x in near if x[0] <= 2.0]
                what = "nearest circulation"
                if not near:  # no circulation within 2 m: the nearest reached room of any kind within 5 m (2026-12-14)
                    near = [(items[k]["g"].distance(items[j]["g"]), j) for j in reached if items[j]["lv"] == items[k]["lv"]
                            and items[j]["cat"] not in ("stair", "lift") and (k, j) not in tried]
                    near = [x for x in near if x[0] <= 5.0]
                    what = "nearest room, no circulation within 2 m"
                if not near:
                    continue
                d, j = min(near)
                a_, b_ = shapely.ops.nearest_points(items[k]["g"], items[j]["g"])
                mid = shapely.Point((a_.x + b_.x) / 2, (a_.y + b_.y) / 2)
                NN.add(items[k]["lv"], mid, "opening", inferred=True, cut=d / 2 + DOOR_CUT_M, link=[items[k]["rid"], items[j]["rid"]])
                tried.add((k, j))
                reached.add(k)
                log.add(items[k]["lv"], items[k]["rid"], "unreachable", f"no shared edge: invented opening to {items[j]['rid']} "
                        f"({what}, {d:.1f} m)", "low", shapely.LineString([a_, b_]).buffer(0.3))
                n += 1
        if not n:
            break
        added += n
    return added


# ---------- metrics, report ----------
def metrics(W, walls, labels):
    out_a = labels_outside(W, labels)
    lv_all = sorted({w["lv"] for w in W if IM.whole(w["lv"])}, key=int)
    return {lv: {"a_out": len(out_a.get(lv, [])), "a_of": len(labels.get(lv, [])), "overlap_m2": round(overlap_sum(W, lv), 1),
                 "coverage_pct": coverage(W, walls, lv)} for lv in lv_all}


def readme():
    rows = []
    for f in sorted(OUT.glob("*_fixes.csv")):
        rows += list(csv.DictReader(open(f, encoding="utf-8")))
    issues = sorted({r["issue"] for r in rows})
    by = {}
    for r in rows:
        by.setdefault(r["code"], []).append(r)
    L = ["## Autofix log", "",
         "Per building: `<code>_fixes.gpkg` (layer `fixes`, EPSG:4326, the geometry of each fix) and `<code>_fixes.csv` "
         "(code, level, room_id, issue, fix, confidence, lon, lat). Built by `import_models.py <code> --autofix`; "
         "problem lists (before the fixes): `<code>_fixlist.*` (fixlist.py).", "",
         "| building | " + " | ".join(issues) + " | fixes | high | medium | low | low % |", "|---|" + "---|" * (len(issues) + 5)]
    for code, rs in sorted(by.items()):
        c, k = Counter(r["issue"] for r in rs), Counter(r["confidence"] for r in rs)
        L.append(f"| {code} | " + " | ".join(str(c.get(i, "")) for i in issues)
                 + f" | {len(rs)} | {k['high']} | {k['medium']} | {k['low']} | {100 * k['low'] / max(1, len(rs)):.0f} |")
    L += ["", "Buildings with > 10 % low-confidence fixes carry `approximate: true` in the app index (popup: \"Approximate indoor map\"); "
          "route steps through inferred stair / lift connectors say \"(approximate)\".", ""]
    p = OUT / "README.md"
    head = p.read_text(encoding="utf-8").split("## Autofix log")[0].rstrip() + "\n\n" if p.exists() else ""
    p.write_text(head + "\n".join(L), encoding="utf-8")


def run(code, publish=False, out=None):
    """The --autofix flow; returns 0 when the gate passes (and publishes with publish=True), else 1."""
    log = Log(code)
    m = IM.load(code)
    name = m["index"]["name"]
    outdoor = json.loads(IM.OUTDOOR.read_text(encoding="utf-8"))
    merge_mezzanines(m, log)
    fit = autofit(m, code, log)
    reg, res, rc, routes, met, g, refit, shares, info_fp = {}, {}, {}, [], {}, None, {}, {}, {}
    if fit["accepted"]:
        outl = outlines(m)
        reg = register(m, fit["level"], log, outl)
        align, pre_fail = align_levels(m, str(fit["level"]), m["_fp"], log)  # rule 2: translate / drop misaligned levels
        clipped, clip_info, clip_fail = clip_overhang(m, code, log)  # rule 1: overhang on neighbours clipped
        pre_fail += clip_fail
        cores0 = model_cores(m)  # the model's own stair / lift cores after registration (before any invented shaft)
        IM.fit_png(m, code, fit["footprint"], ROOT / "gis" / "plans" / f"{code}_fit.png")
        W = work(m)
        labels = label_points(m, code, W)
        for lv, R in clipped.items():  # labels in a clipped overhang go with it
            gone = [x for x in labels.get(lv, []) if R.contains(x[2])]
            labels[lv] = [x for x in labels.get(lv, []) if not R.contains(x[2])]
            for x in gone:
                log.add(lv, x[0], "overhang_clipped", "label in the clipped overhang: room not kept", "low", x[2])
        fix_labels(W, labels, log)
        fix_overlaps(W, labels, log)
        walls = wall_buffers(m)
        fix_gaps(W, walls, log)
        fix_overlaps(W, labels, log)
        unwork(m, W)
        for s in IM.infer_lift_shafts(m):
            log.add(s["level"], s["room_id"], "connector_unmatched", f"room at the lift position of {s['car']} -> lift shaft", "medium",
                    shapely.Point(*TO_M.transform(*next(shapely.geometry.shape(f["geometry"]).centroid.coords[0]
                                                        for f in m["rooms"]["features"] if f["properties"].get("room_id") == s["room_id"]))))
        W = work(m)
        before = labels_outside(W, labels)
        stops_inside(m, W, log)
        fix_connectors(m, W, code, log)
        for lv, ids in labels_outside(W, labels).items():  # a room carved by a shaft keeps its label in its remaining area
            for lab in labels[lv]:
                own = next((w for w in W if w["lv"] == lv and w["p"].get("room_id") == lab[0]), None)
                if lab[0] in ids and lab[0] not in before.get(lv, []) and own is not None:
                    lab[2] = own["g"].representative_point()
                    log.add(lv, lab[0], "label_outside", "room carved by an inferred shaft: label moved into its remaining area", "medium", lab[2])
        for _ in range(3):  # coverage < 95 %: the remaining gaps (2026-12-14); a filled sliver can close the outline round a notch
            fix_gaps(W, walls, log, open_m=0.1, min_a=0.3, below=95)
        fix_overlaps(W, labels, log)
        unwork(m, W)
        fix_entrances(m, outdoor, log)
        apply_cuts(m)
        rec = {"n": len(m["graph"]["nodes"]), "log": log, "log_n": len(log.rows), "batches": [], "tried": set()}
        reused = reuse_doors(code, m, rec, log)  # stable doors (2026-12-18): the published build's inferred doors / openings first
        g, r, w, e, st = IM.convert(code, name, m, outdoor)
        tried = rec["tried"]  # the replayed build's door passes count against the 6, with the pairs it tried
        for _ in range(6 - sum(b.get("kind") == "doors" for b in rec["batches"])):
            if not fix_doors(m, code, g, st, log, tried):
                break
            cut_batch(m, rec, "doors")
            g, r, w, e, st = IM.convert(code, name, m, outdoor)
        W = work(m)
        met = metrics(W, walls, labels)
        rc = IM.reach_check(g, r, st["steps_entrances"])
        for lv, d in met.items():
            f = []
            if d["a_out"] > 1:
                f.append(f"(a) {d['a_out']} of {d['a_of']} labels outside their polygon")
            n_, ms, mf, ids = rc.get(int(lv), (0, 0, 0, []))
            if max(ms, mf) > 1:
                f.append(f"(c) {ms} not reachable, {mf} not step-free of {n_} ({', '.join(ids[:6])})")
            if d["overlap_m2"] > 0 or d["coverage_pct"] < 95:
                f.append(f"(d) overlap {d['overlap_m2']} m2, coverage {d['coverage_pct']} %")
            res[lv] = f
        for lv, f in IM.reg_failures(st).items():  # regularise v2 QA on the published (regularised) rooms
            res.setdefault(lv, []).extend(f)
        png = ROOT / "gis" / "plans" / f"{code}_route_check.png"
        routes = IM.route_check(code, g, r, m["walls"], png, st)
        cl, n_x = {}, 0  # route wall crossings: each gets an inferred 1.0 m opening in the crossed wall (low), then the check re-runs;
        for _ in range(3):  # the graph routes round the walls, so a cut can move the route onto another wall: up to 3 rounds
            xp = {}
            for x in routes:
                for key, l0, pts, a_, b_ in x.get("xpts", []):
                    print(f"crossing {x['room']} {key} L{l0} at {pts} on edge {a_}-{b_}")
                    for q in pts:
                        xp.setdefault((str(l0), round(q[0], 2), round(q[1], 2)), (x["room"], q))
            if not xp:
                break
            new = 0  # crossings: points within 1 m (both lines of one wall, std and step-free routes) are one crossing
            for (lv, _, _), (rid, q) in xp.items():
                if not any(shapely.Point(q).distance(c[0]) <= 1.0 for c in cl.get(lv, [])):
                    cl.setdefault(lv, []).append([shapely.Point(q), rid, False])
            n_x = sum(len(v) for v in cl.values())
            if n_x > MAX_CROSSINGS:
                break
            for (lv, _, _), (rid, q) in xp.items():
                m.setdefault("_cuts", []).append((lv, shapely.Point(q), CROSS_CUT_M))
            for lv, cs in cl.items():
                for c in cs:
                    if not c[2]:
                        c[2] = True
                        log.add(lv, c[1], "route_wall_crossing", f"route crosses a wall: inferred {2 * CROSS_CUT_M:.1f} m opening cut in the crossed wall",
                                "low", c[0].buffer(CROSS_CUT_M))
            cut_batch(m, rec, "crossings")
            g, r, w, e, st = IM.convert(code, name, m, outdoor)
            routes = IM.route_check(code, g, r, m["walls"], png, st)
        bad = [f"{x['room']} {k}: {x[k][2]} wall crossing(s)" for x in routes for k in ("std", "sf") if x[k][0] and x[k][2]]
        bad += [f"{x['room']} {k}: no route" for x in routes for k in ("std", "sf") if not x[k][0]]
        if n_x > MAX_CROSSINGS:
            bad.insert(0, f"{n_x} wall crossings (> {MAX_CROSSINGS}: not opened)")
        res["routes"] = ["route check: " + "; ".join(bad)] if bad else []
        fp = m["_fp"].buffer(2.0)
        outl_now = outlines(m)
        shares = {lv: round(o.intersection(fp).area / o.area, 2) for lv, o in outl_now.items()}
        # footprint rule (2026-12-14): the fit level >= 85 % inside the footprint (+2 m); another level passes when it is >= 85 % inside
        # or its stair / lift cores lie within 1.5 m of the fit level's; overhang may not cover another building's footprint by > 10 m2
        fit_lv, fc = str(fit["level"]), cores0.get(str(fit["level"]), [])
        core_m, fpf = {}, list(pre_fail)
        fmin = FIT_MIN.get(code, 0.85)
        for lv, sh in shares.items():
            if lv == fit_lv:
                if sh < fmin:
                    fpf.append(f"fit level L{lv} {sh:.0%} inside (< {fmin:.0%})")
                continue
            d = sorted(min((p.distance(q) for k2, q in fc if k2 == k), default=99.0) for k, p in cores0.get(lv, []))
            core_m[lv] = round(d[0], 2) if d else None
            if sh < 0.85 and (not d or d[0] > CORE_TOL_M):
                fpf.append(f"L{lv} {sh:.0%} inside, cores {'none' if not d else f'{d[0]:.1f} m'} from the fit level's (> {CORE_TOL_M} m)")
        oth = other_footprints(m["_fp"], code)
        hang, hang_by = {}, {}
        for lv, o in outl_now.items():
            oh = o.difference(fp)
            by = {k: round(oh.intersection(q).area, 1) for k, q in oth if oh.intersects(q)}
            hang_by[lv] = {k: a for k, a in by.items() if a >= 1}
            hang[lv] = round(oh.intersection(shapely.union_all([q for _, q in oth])).area, 1) if oth else 0.0
        fpf += [f"L{lv} overhang covers another building's footprint by {a} m2 (> 10; {hang_by[lv]})" for lv, a in hang.items() if a > 10]
        res["footprint"] = fpf
        info_fp = {"shares": shares, "core_m": core_m, "overhang_m2": hang, "crossings": n_x, "align": align, "clip": clip_info,
                   "levels": sorted(outl_now, key=int)}
        print("footprint rule:", info_fp)
        ls = [l.get("length_m") or 0 for l in g.get("entrance_links", [])]
        res["entrances"] = [] if ls and min(ls) <= 15 else [f"no entrance within 15 m of a walk edge ({sorted(ls)[:3]})"]
        if res["entrances"]:  # an approximate entrance: its straight link (<= 30 m, 7B 60 m) may count when it crosses no building footprint
            lim = INVENTED_PATH_M.get(code, 30.0)
            fa = footprints()
            other = shapely.union_all([q for q in fa.geometry if q.intersection(m["_fp"]).area < 0.5 * q.area])
            for l in g["entrance_links"]:
                n = g["nodes"][l["node"]]
                line = shapely.LineString([TO_M.transform(n[0], n[1]), TO_M.transform(l["walk_lon"], l["walk_lat"])])
                if l.get("approximate") and l["length_m"] <= lim and not line.difference(m["_fp"].buffer(1)).intersects(other):
                    l["invented_path"] = True
                    res["entrances"] = []
                    log.add(n[2], "", "missing_entrance", f"entrance link {l['length_m']} m: invented straight path, crosses no building "
                            f"footprint (limit {lim:.0f} m, approximate)", "low", line)
                    break
        if code in UNION_FIT:  # BH: no level may spill over a path
            pth = paths()
            sp = {lv: round(o.buffer(-1).intersection(pth).length, 1) for lv, o in outlines(m).items()}
            res["paths"] = [f"level outlines over a path: {sp} m"] if any(v > 3 for v in sp.values()) else []
    else:
        res["georeference"] = [f"skipped: {fit['reason']}"]
    failed = {k: v for k, v in res.items() if v}
    log.write()
    readme()
    issues, conf = log.counts()
    low = log.low_pct()
    L = [f"# {code} {name}: model import with --autofix", "",
         f"Fit: {fit}", f"Level registration: {reg}", f"Footprint rule (shares inside +2 m, core distance to the fit level, overhang on other "
         f"footprints, route crossings opened): {info_fp}", "",
         f"Fixes: {len(log.rows)} ({dict(issues)}); confidence {dict(conf)}; low {low} %"
         + (" -> approximate indoor map" if low > 10 else ""), "",
         "Routes: " + "; ".join(f"{x['room']} L{x['level']} std {x['std'][1]} m/{x['std'][2]}, step-free {x['sf'][1]} m/{x['sf'][2]}" for x in routes), "",
         "Metrics (own, after the fixes): " + "; ".join(f"L{lv} a {d['a_out']}/{d['a_of']}, overlap {d['overlap_m2']}, cov {d['coverage_pct']}" for lv, d in met.items()),
         "(c): " + "; ".join(f"L{lv} {v[0]} rooms {v[1]}/{v[2]}" for lv, v in sorted(rc.items())), "",
         *IM.reg_lines(locals().get("st") or {}), "",
         "| item | result |", "|---|---|"] + [f"| {k} | {'; '.join(v) if v else 'pass'} |" for k, v in res.items()]
    L += ["", f"Gate: {'PASS' if not failed else 'FAIL: not published'}"]
    rep = ROOT / "gis" / "plans" / f"{code}_model_report.md"
    rep.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    summary = {"code": code, "regularise": (locals().get("st") or {}).get("regularise"), "fixes": dict(issues), "shares": shares, "fp_rule": info_fp, "fit": {k: v for k, v in fit.items() if k != "diag"},
               "diag": fit.get("diag"), "conf": dict(conf), "low_pct": low, "iou": fit.get("iou"), "inside": fit.get("inside"),
               "gate": not failed, "failed": failed}
    (OUT / f"{code}_autofix.json").write_text(json.dumps(summary, default=str), encoding="utf-8")
    if failed or code in IM.EXISTING:
        return 1
    g["autofix"] = {"fixes": len(log.rows), "low_pct": low, "by_issue": dict(issues)}
    pins = IM.PINNED_LEVELS.get(code, {})
    if not {int(l["level"]) for l in e["levels"]} <= set(pins):
        g["inferred_doors"] = rec["batches"]  # stable doors: replayed by the next re-export (reuse_doors)
    if low > 10:
        e["approximate"] = True
    for l in e["levels"]:  # index.json stays small: level outlines simplified by ~0.2 m
        l["outline"] = mapping(shapely.set_precision(shape(l["outline"]).simplify(2e-6), 1e-7))
    if {int(l["level"]) for l in e["levels"]} <= set(pins) and len(set(pins.values())) == 1:
        src = IM.published(code, next(iter(pins.values())))  # a fully pinned build is its pinned files (graph, rooms, walls, entry)
        if src is not None:
            g, r, w, e = src
            print(f"fully pinned: the {next(iter(pins.values()))} files")
    if publish:
        for fn, obj in ((e["graph"], g), (e["rooms"], r), (e["walls"], w)):
            (IM.PUB / fn).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
        ix = json.loads((IM.PUB / "index.json").read_text(encoding="utf-8"))
        ix["buildings"] = [b for b in ix["buildings"] if b["id"] != e["id"]] + [e]
        (IM.PUB / "index.json").write_text(json.dumps(ix, separators=(",", ":")), encoding="utf-8")
        print(f"published to {IM.PUB}")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        for fn, obj in ((e["graph"], g), (e["rooms"], r), (e["walls"], w), (f"{code}_index_entry.json", e)):
            (Path(out) / fn).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    return 0
