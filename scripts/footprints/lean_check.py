"""Phase 3 prerequisite - roof-lean check: MS footprints vs ground-level wall bases.

Prepared at Gate 3 (Mawson Lakes); run only when the ground reference exists.
  python lean_check.py --ref <ground_ref.gpkg> [--layer L] [--pilot] [--out lean_check.csv]

--ref    polygons of building wall bases (where walls meet the ground), digitised on orthorectified
         imagery (Nearmap / Location SA), any CRS. Fields: campus_id, bldg_no, optional height_m
         (roof height above ground; else the MS height estimate). Planned set: Mawson Lakes P and
         one tall City East building. 2-3 buildings of different heights per campus are better,
         because campuses may come from different image acquisitions (different lean angle and
         direction).
MS       footprint = the final building's ref_ids (<ID>_buildings.gpkg) if the campus has been
         processed, else the MS tile layer (_work/ms/<ID>_ms.gpkg) by best overlap.
--pilot  also compares the P pilot (gis/P_Building_indoor.gpkg floor_outlines, all levels) with the
         ground reference, to show whether the pilot or the imagery frame is offset.

Per building: translation from the MS footprint to the ground reference (boundary ICP, translation
only, robust), dE/dN, offset and its azimuth (direction MS -> ground, i.e. opposite to the lean), height, offset / height (= tan of the off-nadir angle
if this is lean), IoU before / after the shift, area ratio MS / ground.

Expected pattern if it is lean (roof displaced away from the camera):
  - offset grows with height: offset ~ h * tan(theta), so offset / height is about the same for
    buildings from the same image (P: ~1.9 m at ~9-12 m -> tan(theta) ~0.16-0.21, theta ~9-12 deg;
    a 40 m building in the same image would then be offset ~6-8 m);
  - all offsets point the same way (azimuth within ~20 deg); a low building (< 5 m) is offset < 1 m;
  - IoU after the shift is high (shape agrees; at most slightly larger from eaves).
A frame offset (datum / imagery registration / pilot georeferencing) is instead the same vector for
every building, whatever its height. Writes the table to --out (gitignored work folder by default).
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from scipy.spatial import cKDTree
from shapely import affinity

from fpcommon import cli, log, run, wd

H_LOW, AZ_TOL = 5.0, 20.0


def boundary_pts(g, step=0.5):
    ln = g.boundary
    n = max(int(ln.length / step), 20)
    return np.array([ln.interpolate(t, normalized=True).coords[0] for t in np.linspace(0, 1, n, endpoint=False)])


def icp_translation(src, dst, iters=30, trim=0.8):
    """translation t so that src + t fits dst (boundary points, nearest neighbour, trimmed mean)."""
    a, b = boundary_pts(src), boundary_pts(dst)
    tree = cKDTree(b)
    t = np.array(dst.centroid.coords[0]) - np.array(src.centroid.coords[0])
    for _ in range(iters):
        d, j = tree.query(a + t)
        keep = d <= np.quantile(d, trim)
        step = (b[j[keep]] - (a[keep] + t)).mean(0)
        t = t + step
        if np.hypot(*step) < 0.01:
            break
    return t, float(np.median(tree.query(a + t)[0]))


def iou(a, b):
    return a.intersection(b).area / a.union(b).area


def ms_footprint(cfg, cid, code, ref_geom, crs):
    bp = cfg["_paths"]["out_dir"] / f"{cid}_buildings.gpkg"
    msp = wd(cfg, "ms", f"{cid}_ms.gpkg")
    ms = gpd.read_file(msp, layer="ms").to_crs(crs) if msp.exists() else None
    if bp.exists() and ms is not None:
        b = gpd.read_file(bp, layer="buildings")
        r = b[b["bldg_no"].fillna("").str.upper() == str(code).upper()]
        ids = set(";".join(r["ref_ids"].fillna("")).split(";")) - {""}
        if ids:
            m = ms[ms["ms_id"].isin(ids)]
            return m.union_all(), float(m["height"].max()), "buildings ref_ids"
    if ms is None:
        return None, np.nan, f"no MS layer {msp.name} (run step 02)"
    ov = ms.intersection(ref_geom).area
    if ov.max() <= 0:
        return None, np.nan, "no overlapping MS footprint"
    m = ms.iloc[int(np.argmax(ov))]
    return m.geometry, float(m["height"]), "MS best overlap"


def row(cid, code, what, src, ref, h, how):
    t, med = icp_translation(src, ref)
    off = float(np.hypot(*t))
    return {"campus_id": cid, "bldg_no": code, "compare": what, "source": how, "height_m": round(h, 1) if np.isfinite(h) else None,
            "dE_m": round(t[0], 2), "dN_m": round(t[1], 2), "offset_m": round(off, 2),
            "azimuth_deg": round(float(np.degrees(np.arctan2(t[0], t[1])) % 360), 1),
            "offset_per_m_height": round(off / h, 3) if np.isfinite(h) and h > 0 else None,
            "iou_before": round(iou(src, ref), 3), "iou_after": round(iou(affinity.translate(src, *t), ref), 3),
            "area_ratio": round(src.area / ref.area, 3), "resid_median_m": round(med, 2)}


def verdict(T):
    m = T[(T["compare"] == "MS vs ground") & T["offset_per_m_height"].notna()]
    if len(m) < 2:
        return "need >= 2 buildings with heights to separate lean from a frame offset"
    az = np.radians(m["azimuth_deg"].to_numpy())
    spread = float(np.degrees(np.arccos(min(1.0, np.hypot(np.cos(az).mean(), np.sin(az).mean())))))
    h, o = m["height_m"].to_numpy(float), m["offset_m"].to_numpy(float)
    slope = np.polyfit(h, o, 1)[0] if np.ptp(h) > 3 else np.nan
    ratio_cv = float(m["offset_per_m_height"].std() / m["offset_per_m_height"].mean())
    lines = [f"azimuth spread ~{spread:.0f} deg; offset vs height slope {slope:.3f} m/m; offset/height CV {ratio_cv:.2f}"]
    if np.isfinite(slope) and slope > 0.05 and spread < AZ_TOL and ratio_cv < 0.35:
        lines.append("pattern: LEAN (offset grows with height in one direction) - correct anchors per height")
    elif np.ptp(o) < 1.0:
        lines.append("pattern: FRAME OFFSET (same offset whatever the height) - imagery / datum / registration")
    else:
        lines.append("pattern: MIXED / unclear - check the digitising and the image dates per campus")
    return "\n".join(lines)


def main():
    a, cfg = cli(__doc__, lambda ap: (ap.add_argument("--ref", required=True),
                                      ap.add_argument("--layer"),
                                      ap.add_argument("--pilot", action="store_true"),
                                      ap.add_argument("--out", default=None)))
    crs = cfg["crs_work"]
    R = gpd.read_file(a.ref, layer=a.layer).to_crs(crs)
    rows = []
    for _, r in R.iterrows():
        cid, code = str(r["campus_id"]).upper(), str(r["bldg_no"]).upper()
        g, h_ms, how = ms_footprint(cfg, cid, code, r.geometry, crs)
        h = float(r["height_m"]) if "height_m" in R and pd.notna(r.get("height_m")) else h_ms
        if g is None:
            log.error("%s %s: %s", cid, code, how)
            continue
        rows.append(row(cid, code, "MS vs ground", g, r.geometry, h, how))
        if a.pilot and cid == "MAWSON_LAKES" and code == "P":
            pp = cfg["_paths"]["root"] / "gis" / "P_Building_indoor.gpkg"
            pg = gpd.read_file(pp, layer="floor_outlines").to_crs(crs).union_all()
            rows.append(row(cid, code, "pilot vs ground", pg, r.geometry, h, "floor_outlines L1-L3"))
    if not rows:
        log.error("no buildings compared")
        return
    T = pd.DataFrame(rows)
    out = a.out or wd(cfg, "lean", "lean_check.csv")
    T.to_csv(out, index=False)
    print(T.to_string(index=False))
    print(verdict(T))
    log.info("lean check -> %s", out)


if __name__ == "__main__":
    run(main)
