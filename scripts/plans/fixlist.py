"""Fix lists for imported building models that fail the gate or the georeference fit (local, not published).

  python -I scripts/plans/fixlist.py [CODE ...]       (default: every model under data/building_models_json/CW/ except
                                                       the published ones and the plan-built ones)

Per building: gis/plans/fixlist/<code>_fixlist.gpkg (layer problems, EPSG:4326 points in the model's own coordinates) and
<code>_fixlist.csv with fields code, level, room_id, problem, hint (+ lon, lat); one summary gis/plans/fixlist/README.md
(problem counts per building, what to supply, recommended solution). Problems:
  georeference      the model does not fit an AU / OSM_CW footprint (IoU >= 0.85, median <= 1 m): point at the model centroid
  label_outside     a label (labels/<code>_<level>.csv) whose transformed position is outside its room polygon
  label_no_polygon  a label with a room id that has no polygon on that level
  overlap           two room polygons overlapping > 0.5 m2: point in the overlap
  unreachable       tier-1 named room not reachable from an entrance on the rebuilt graph (standard)
  not_step_free     reachable, but not step-free (no lift link on the way)
  connector_unmatched  stair / lift room without a same-kind room within 3 m on the next level and no model connector
  missing_entrance  no entrance in the model: point on the ground outline nearest the walk network
  floor_not_covered gap inside the level outline not covered by rooms (> 2 m2) on a level with coverage < 95 %
"""
import copy
import csv
import json
import sys
from collections import Counter
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import import_models as IM  # noqa: E402

ROOT = HERE.parents[1]
MODELS = ROOT / "data" / "building_models_json" / "CW"
OUT = ROOT / "gis" / "plans" / "fixlist"
SKIP = {"DB", "Y", "LB"}  # published (DB, Y) / plan-built (LB)
TO_M = Transformer.from_crs(4326, 7854, always_xy=True)
TO_LL = Transformer.from_crs(7854, 4326, always_xy=True)
HINTS = {
    "georeference": "Model outline does not match a footprint. Check the sheet scale and the fit (rotation, shift) in the "
                    "preprocessing, or name the footprint the model belongs to (partial building?).",
    "label_outside": "Label lies outside its room polygon: move the label or fix the polygon (missing wall / merged rooms).",
    "label_no_polygon": "Label id has no room polygon on this level: the face was not closed (missing wall line) or the id is a typo.",
    "overlap": "Two room polygons overlap: split along the wall between them.",
    "unreachable": "Tier-1 room not reachable from an entrance: add the missing door (door node on the shared wall) or the "
                   "missing stair / lift link to its level.",
    "not_step_free": "Reachable only by stairs: add the lift (car polygon + lift link) serving this level, or confirm no lift.",
    "connector_unmatched": "Stair / lift room has no counterpart on the next level: supply the connector (which room on which level "
                           "it leads to) or the matching stair / lift polygon there.",
    "missing_entrance": "No entrance in the model: supply entrance door points (external doors, with steps yes / no). The point "
                        "marks the outline nearest the walk network (suggestion only).",
    "floor_not_covered": "Floor area not covered by any room: close the room outlines (missing wall lines) or mark the gap as void / shaft.",
}


def pt(geom_m):
    lon, lat = TO_LL.transform(geom_m.x, geom_m.y)
    return lon, lat


def rigid(A, B):
    ma, mb = A.mean(0), B.mean(0)
    U, _, Vt = np.linalg.svd((A - ma).T @ (B - mb))
    d = np.sign(np.linalg.det(Vt.T @ U.T))
    R = Vt.T @ np.diag([1, d]) @ U.T
    return R, mb - ma @ R.T


def problems(code):
    m = IM.load(code)
    rows = []
    add = lambda lv, rid, prob, g, extra="": rows.append(  # noqa: E731
        {"code": code, "level": lv, "room_id": rid or "", "problem": prob, "hint": HINTS[prob] + (f" ({extra})" if extra else ""),
         "geometry": g})
    rooms = gpd.GeoDataFrame.from_features(m["rooms"]["features"], crs=4326).to_crs(7854)
    rooms["level"] = rooms["level"].astype(str)
    rooms = rooms[rooms.level.str.fullmatch(r"\d+")]
    rooms["geometry"] = rooms.geometry.make_valid()
    levels = sorted(rooms.level.unique(), key=int)
    # georeference (on a copy: the fix list stays in the model's own coordinates)
    fi = IM.fit_model(copy.deepcopy(m), code)
    if not fi or fi["iou"] < 0.85 or fi["median_m"] > 1.0:
        c = rooms.union_all().centroid
        add("", "", "georeference", c, f"best: {fi['footprint']} IoU {fi['iou']}, median {fi['median_m']} m, shift {fi['shift_m']} m, "
                                       f"rotation {fi['rotation_deg']:.1f} deg" if fi else "no footprint within +-25 % area and 150 m")
    # labels (plan frame -> model coordinates: rigid fit of the label points to their rooms, trimmed)
    for lv in levels:
        f = MODELS / code / "labels" / f"{code}_{lv}.csv"
        if not f.exists():
            continue
        L = pd.read_csv(f)
        L = L[L["id"].notna() & (L.get("keep", 1) != 0)]
        rr = rooms[rooms.level == lv].dropna(subset=["room_id"]).drop_duplicates("room_id").set_index("room_id")
        have = L[L["id"].isin(rr.index)]
        if len(have) >= 3:
            A = have[["x_m", "y_m"]].to_numpy(float)
            B = np.array([[g.representative_point().x, g.representative_point().y] for g in rr.loc[have["id"]].geometry])
            R, t = rigid(A, B)
            for _ in range(3):
                d = np.linalg.norm(A @ R.T + t - B, axis=1)
                k = d <= np.quantile(d, 0.7)
                R, t = rigid(A[k], B[k])
            for i, (x, y) in zip(have["id"], A @ R.T + t):
                p = shapely.Point(x, y)
                if not rr.loc[i].geometry.contains(p):
                    add(lv, i, "label_outside", p, f"{rr.loc[i].geometry.distance(p):.1f} m outside")
            for r in L[~L["id"].isin(rr.index)].itertuples():
                p = shapely.Point(*(np.array([r.x_m, r.y_m]) @ R.T + t))
                add(lv, r.id, "label_no_polygon", p, str(r.name))
    # overlaps and floor coverage
    qa = m["qa"]
    for lv in levels:
        g = rooms[rooms.level == lv].reset_index(drop=True)
        tree = shapely.STRtree(g.geometry.values)
        for i, j in zip(*tree.query(g.geometry.values, predicate="intersects")):
            if i < j:
                ov = g.geometry[i].intersection(g.geometry[j])
                if ov.area > 0.5:
                    add(lv, f"{g.room_id[i]} / {g.room_id[j]}", "overlap", ov.representative_point(), f"{ov.area:.1f} m2")
        cov = qa.get(lv, {}).get("d_geometry", {}).get("coverage_pct", 100)
        if cov < 95:
            u = g.union_all()
            gaps = u.buffer(1.5).buffer(-1.5).difference(u)
            big = sorted((q for q in shapely.get_parts(gaps) if q.area > 2), key=lambda q: -q.area)
            for q in big[:15]:
                add(lv, "", "floor_not_covered", q.representative_point(), f"{q.area:.1f} m2; level coverage {cov} %")
            if not big:
                add(lv, "", "floor_not_covered", u.representative_point() if not u.is_empty else rooms.union_all().centroid,
                    f"level coverage {cov} %")
    # connectors without a counterpart on the next level
    nodes = {n["i"]: n for n in m["graph"]["nodes"]}
    conn_rooms = {nodes[k].get("room", "").split(":", 1)[-1] for e in m["graph"]["edges"] if e["kind"] in ("stair", "lift")
                  for k in (e["a"], e["b"]) if k in nodes}
    sl = rooms[rooms.category.isin(["stair", "lift"])]
    for r in sl.itertuples():
        if r.room_id in conn_rooms:
            continue
        i = levels.index(r.level)
        nb = [levels[k] for k in (i - 1, i + 1) if 0 <= k < len(levels)]
        if not any(((sl.level == l2) & (sl.category == r.category) & (sl.geometry.centroid.distance(r.geometry.centroid) <= 3)).any() for l2 in nb):
            add(r.level, r.room_id, "connector_unmatched", r.geometry.representative_point(), f"{r.category}, levels {', '.join(nb)} have none within 3 m")
    # entrances and reach (rebuilt graph, model as delivered)
    outdoor = json.loads(IM.OUTDOOR.read_text(encoding="utf-8")) if IM.OUTDOOR.exists() else None
    if not m["summary"]["entrances"]:
        mm = copy.deepcopy(m)
        e = IM.infer_entrances(mm, outdoor, maxn=1)
        if e:
            add(str(e[0]["level"]), "", "missing_entrance", shapely.Point(*TO_M.transform(e[0]["lon"], e[0]["lat"])),
                f"{e[0]['walk_m']} m from the walk network")
    else:
        g, r, _, _, st = IM.convert(code, m["index"]["name"], m, outdoor)
        rc = IM.reach_check(g, r, st["steps_entrances"])
        rp = {(str(f["properties"]["level"]), f["properties"]["room_id"]): f for f in r["features"]}
        for lv, (_, _, _, ids) in rc.items():
            for rid in ids:
                sf = rid.endswith(" (step-free)")
                rid0 = rid.replace(" (step-free)", "")
                if sf and rid0 in ids:
                    continue  # already listed as unreachable
                f = rp.get((str(lv), rid0))
                if f is None:
                    continue
                gm = shapely.transform(shapely.geometry.shape(f["geometry"]), lambda c: np.c_[TO_M.transform(c[:, 0], c[:, 1])])
                add(str(lv), rid0, "not_step_free" if sf else "unreachable", gm.representative_point())
    for x in rows:
        x["lon"], x["lat"] = (round(v, 7) for v in pt(x["geometry"]))
    return rows, fi, m


SUPPLY = {
    "georeference": "footprint it belongs to / sheet scale",
    "label_outside": "label positions or room outlines",
    "label_no_polygon": "closed room outlines (missing walls)",
    "overlap": "split walls between rooms",
    "unreachable": "doors (or stair / lift links)",
    "not_step_free": "lifts (car polygons + links)",
    "connector_unmatched": "stair / lift connector table",
    "missing_entrance": "entrance points (steps yes / no)",
    "floor_not_covered": "closed room outlines or void / shaft marks",
}


def recommend(cnt):
    if cnt.get("georeference"):
        return "Fix the georeference first (scale / footprint); then re-run the gate."
    if cnt.get("missing_entrance"):
        return "Supply entrances; most (c) failures follow from it."
    if cnt.get("connector_unmatched") and (cnt.get("unreachable") or cnt.get("not_step_free")):
        return "Supply the stair / lift connector table; then re-run with --infer for the remaining doors."
    if cnt.get("label_outside") or cnt.get("floor_not_covered") or cnt.get("overlap"):
        return "Close the room outlines / move labels on the listed levels (geometry), then re-gate."
    return "Add the listed doors (or accept --infer doors) and re-gate."


def main():
    codes = sys.argv[1:] or sorted(p.name for p in MODELS.iterdir() if p.is_dir() and p.name not in SKIP)
    OUT.mkdir(parents=True, exist_ok=True)
    summary = []
    for code in codes:
        rows, fi, m = problems(code)
        cnt = Counter(r["problem"] for r in rows)
        if rows:
            gdf = gpd.GeoDataFrame(rows, geometry="geometry", crs=7854).to_crs(4326)
            gdf[["code", "level", "room_id", "problem", "hint", "lon", "lat", "geometry"]].to_file(
                OUT / f"{code}_fixlist.gpkg", layer="problems", driver="GPKG")
            with open(OUT / f"{code}_fixlist.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["code", "level", "room_id", "problem", "hint", "lon", "lat"])
                w.writeheader()
                w.writerows({k: r[k] for k in w.fieldnames} for r in rows)
        summary.append((code, m["index"]["name"], cnt, fi))
        print(code, dict(cnt))
    probs = list(SUPPLY)
    L = ["# Fix lists for the imported building models (local, not published)", "",
         "One GeoPackage (layer `problems`, points, EPSG:4326, the model's own coordinates) and one CSV per building: "
         "fields code, level, room_id, problem, hint, lon, lat. Built by `python -I scripts/plans/fixlist.py`. "
         "Not listed: DB and Y (published), LB (plan build).", "",
         "| building | " + " | ".join(probs) + " | what to supply | recommended next step |",
         "|---|" + "---|" * len(probs) + "---|---|"]
    for code, name, cnt, fi in summary:
        need = "; ".join(dict.fromkeys(SUPPLY[p] for p in probs if cnt.get(p))) or "-"
        L.append(f"| {code} {name} | " + " | ".join(str(cnt.get(p, "")) for p in probs) + f" | {need} | {recommend(cnt)} |")
    L += ["", "## Recommended solution", "",
          "1. **Fix at the source (the preprocessing that writes `building_models_json`)**, not in the app data: every point here "
          "is a defect of the model as delivered. The importer already infers what it can (doors, lift shafts, connectors, "
          "entrances, fits); what is left needs information only the drawings or a site visit give.",
          "2. **Order per building:** georeference (scale / footprint) → entrances → stair / lift connector table → room "
          "outlines and labels (a, d) → doors (c). Each step removes most of the next one's points.",
          "3. **Supply small tables instead of geometry edits where possible** (the importer does not read them yet: a small `--tables` option would; recommended next code step):",
          "   - `<code>_entrances.csv`: level, lon, lat, steps (yes / no), note;",
          "   - `<code>_connectors.csv`: kind (stair / lift), room on level n, room on level n+1 (one row per flight / lift stop);",
          "   - `<code>_footprint.txt`: the footprint the model belongs to (AU code or OSM id), and `partial` if it covers part of it.",
          "4. **Geometry fixes (a, d, overlaps)** are QGIS edits of the room polygons on the listed levels: close the missing "
          "wall lines, split merged rooms, move labels; the points are snapped to the problem location.",
          "5. **Re-run** `import_models.py <code> --fit [--partial --fp ...] --register --infer --infer-entrances` and publish "
          "per building when the gate passes (verify 5/5, render check).",
          "", "Problem types: " + "; ".join(f"`{k}`: {v.split('.')[0]}" for k, v in HINTS.items()), ""]
    (OUT / "README.md").write_text("\n".join(L), encoding="utf-8")
    print(f"wrote {OUT / 'README.md'}")


if __name__ == "__main__":
    main()
