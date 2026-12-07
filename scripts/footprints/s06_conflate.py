"""Step 06 - conflate georeferenced campus-map buildings (authoritative) with reference footprints
(Microsoft ML footprints, optionally 3D city model footprints first) -> _work/conflate/<ID>_conflated.gpkg

Rule set (PDF = truth on WHAT exists and its shape; reference = better positional accuracy):
  overlap graph P(DF) <-> R(eference), edge if overlap >= min_overlap_frac of the smaller polygon;
  per connected component:
    P only                         -> PDF geometry            status new_per_pdf
    R only, inside authority area  -> dropped (QA layer)      status removed_not_on_pdf
                                      (drop_ms_only_in_campus false: kept, status ms_only_not_on_map)
    R only, outside authority area -> reference geometry      status ref_only   (surrounding buffer)
    P+R and shapes agree (IoU >= iou_agree and Hausdorff <= max(hausdorff_agree_m, 2*RMSE))
        1 P : n R                  -> union of R              status confirmed / confirmed_merged
        n P : n R                  -> R split per P           status confirmed_split
    P+R but shapes differ          -> PDF geometry            status changed_per_pdf
  conflate.geometry_preference: reference (default) changes the last rule - the maps are not to scale and
  the plans (Phase 3) give the exact shapes, so overlapping footprints keep the reference geometry:
    P+R, differ, IoU >= ref_min_iou -> reference geometry + PDF code/name   status ref_geom_pdf_differs
        (several P on the reference shapes: union of R, all codes 'A;B', ms_multi_code true)
    P+R, IoU < ref_min_iou          -> PDF geometry            status changed_per_pdf (as before)
  geometry_preference: pdf = the rule set above unchanged (Mawson Gate 3 run).
  ms_multi_code: the row's reference geometry also covers another PDF building, or the PDF shape has
  several codes (an MS merge across codes; not an anchor for the plans).
  Independent georef check per frame (confirmed / confirmed_merged, one PDF polygon, split pieces
  excluded): median centroid distance PDF polygon (after ICP) -> reference footprint, and the median
  dx/dy (systematic offset) -> _work/conflate/<ID>_georef_check.json; rows carry frame + georef_indep_m.
  authority area = AOI ∩ (hull of PDF buildings + authority_hull_buffer_m)
  reference: ms | citymodel_then_ms | osm_then_ms - OSM buildings (step 05 layer osm_buildings) where OSM
  has them; an MS footprint is used only where OSM covers < osm_cover_frac of it (OSM is ODbL).
  final selection: building overlaps AOI+buffer by >= select_min_overlap_frac (or its point-on-surface is inside)
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from fpcommon import aoi_path, campuses, clean, cli, iou, log, wd, run, write_json


def frame_of(pid):
    """frame stem of a pdf_poly_id ('<stem>_0012', '<stem>_0003;<stem>_0004', '<stem>_0003#H')."""
    return str(pid).split(";")[0].split("#")[0].rsplit("_", 1)[0]


class UF:
    def __init__(self):
        self.p = {}

    def f(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def u(self, a, b):
        self.p[self.f(a)] = self.f(b)


def load_reference(cfg, cid, work_area):
    crs = cfg["crs_work"]
    ms = gpd.read_file(wd(cfg, "ms", f"{cid}_ms.gpkg"), layer="ms").to_crs(crs)
    ms = ms[ms.intersects(work_area)].copy()
    ms["ref_src"] = "MS"
    ms = ms.rename(columns={"ms_id": "ref_id"})
    if cfg["conflate"]["reference"] == "osm_then_ms":
        return osm_then_ms(cfg, cid, ms, work_area)
    if cfg["conflate"]["reference"] != "citymodel_then_ms":
        return ms
    cmp = wd(cfg, "citymodel", "citymodel_buildings.gpkg")
    if not cmp.exists():
        log.warning("%s: reference=citymodel_then_ms but no citymodel gpkg - using MS only", cid)
        return ms
    cm = gpd.read_file(cmp, layer="buildings").to_crs(crs)
    cov = gpd.read_file(cmp, layer="coverage").to_crs(crs).geometry.iloc[0]
    cm = cm[cm.intersects(work_area)].copy()
    if cm.empty:
        return ms
    cm["ref_src"] = "CITYMODEL"
    cm["ref_id"] = cm["obj_id"].astype(str)
    cm["height"], cm["confidence"] = cm["height_m"], -1.0
    ms_out = ms[~ms.representative_point().within(cov)]
    log.info("%s: reference = %d citymodel + %d MS (outside model coverage)", cid, len(cm), len(ms_out))
    return pd.concat([cm[["ref_id", "ref_src", "height", "confidence", "geometry"]],
                      ms_out[["ref_id", "ref_src", "height", "confidence", "geometry"]]], ignore_index=True)


def osm_then_ms(cfg, cid, ms, work_area):
    """OSM buildings where OSM has them, else MS: an MS footprint is kept only if OSM covers less than
    conflate.osm_cover_frac (0.5) of its area."""
    op = wd(cfg, "osm", f"{cid}_osm_levels.gpkg")
    try:
        osm = gpd.read_file(op, layer="osm_buildings").to_crs(cfg["crs_work"])
    except Exception:
        log.warning("%s: reference=osm_then_ms but no OSM buildings (run step 05) - using MS only", cid)
        return ms
    osm = osm[osm.intersects(work_area)].copy()
    osm["ref_id"], osm["ref_src"] = "OSM:" + osm["osm_id"].astype(str), "OSM"
    osm["height"], osm["confidence"] = osm["height_m"], -1.0
    osm["height_src"] = np.where(osm["height"].fillna(0) > 0, "osm", "")
    # OSM footprints without a height tag: area-weighted mean of the overlapping MS heights > 0
    # if those MS footprints cover >= conflate.osm_ms_height_min_overlap of the OSM footprint
    msh = ms[ms["height"] > 0]
    min_ov, n_ms = cfg["conflate"].get("osm_ms_height_min_overlap", 0.3), 0
    sidx = msh.sindex
    for k in osm.index[osm["height_src"] == ""]:
        g = osm.geometry[k]
        idx = sidx.query(g, predicate="intersects")
        if not len(idx):
            continue
        inter = msh.geometry.iloc[idx].intersection(g).area.to_numpy()
        if inter.sum() >= min_ov * g.area and inter.sum() > 0:
            osm.at[k, "height"] = float((msh["height"].iloc[idx].to_numpy() * inter).sum() / inter.sum())
            osm.at[k, "height_src"] = "ms_estimate"
            n_ms += 1
    log.info("%s: OSM heights: %d tagged, %d from MS (overlap >= %.0f %%), %d none", cid,
             (osm["height_src"] == "osm").sum(), n_ms, 100 * min_ov, (osm["height_src"] == "").sum())
    ms["height_src"] = "ms_estimate"
    cov = shapely.union_all(osm.geometry.values) if len(osm) else shapely.Polygon()
    frac = ms.geometry.intersection(cov).area / ms.area
    ms_out = ms[frac < cfg["conflate"].get("osm_cover_frac", 0.5)]
    log.info("%s: reference = %d OSM + %d MS (not covered by OSM; %d MS replaced)", cid, len(osm), len(ms_out),
             len(ms) - len(ms_out))
    cols = ["ref_id", "ref_src", "height", "height_src", "confidence", "geometry"]
    return gpd.GeoDataFrame(pd.concat([osm[cols], ms_out[cols]], ignore_index=True), geometry="geometry", crs=ms.crs)


def conflate(cfg, c):
    K = cfg["conflate"]
    crs, bufm = cfg["crs_work"], cfg["buffer_m"]
    ap = aoi_path(cfg, c["id"])
    if not ap.exists():
        log.error("%s: no AOI - run step 01", c["id"])
        return
    aoi = gpd.read_file(ap, layer="aoi_boundary").to_crs(crs).geometry.iloc[0]
    buf = aoi.buffer(bufm, quad_segs=16)
    work_area = buf.buffer(60)
    R = load_reference(cfg, c["id"], work_area).reset_index(drop=True)
    gp = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg")
    if gp.exists():
        P = gpd.read_file(gp, layer="buildings").to_crs(crs)
        P = P[P.intersects(work_area)].reset_index(drop=True)
    else:
        log.warning("%s: no georeferenced PDF - output = reference footprints only", c["id"])
        P = gpd.GeoDataFrame(columns=["pdf_poly_id", "bldg_no", "bldg_name_pdf", "au_building", "georef_rmse_m", "geometry"],
                             geometry="geometry", crs=crs)
    rmse = float(np.nanmedian(P["georef_rmse_m"])) if len(P) else 0.0
    hd_tol = max(K["hausdorff_agree_m"], 2 * rmse)
    authority = aoi.intersection(shapely.convex_hull(shapely.union_all(P.geometry.values))
                                 .buffer(K["authority_hull_buffer_m"])) if len(P) else shapely.Polygon()

    # ---- overlap graph
    uf = UF()
    for i in range(len(P)):
        uf.f(("P", i))
    for j in range(len(R)):
        uf.f(("R", j))
    rsidx = R.sindex
    r_ps = {}                                   # reference footprint -> PDF buildings it overlaps
    for i, p in enumerate(P.geometry):
        for j in rsidx.query(p, predicate="intersects"):
            r = R.geometry.iloc[j]
            inter = p.intersection(r).area
            if inter >= K["min_overlap_frac"] * min(p.area, r.area):
                uf.u(("P", i), ("R", int(j)))
                r_ps.setdefault(int(j), set()).add(i)
    pref = K.get("geometry_preference", "reference")
    ncode = [len([x for x in str(b or "").split(";") if x]) for b in P["bldg_no"]] if len(P) else []
    comps = {}
    for node in list(uf.p):
        comps.setdefault(uf.f(node), []).append(node)

    out, removed = [], []

    def rec(geom, status, geom_src, ps=(), rs=(), m_iou=None, hd=None):
        pr = P.iloc[list(ps)] if ps else None
        rr = R.iloc[list(rs)] if rs else None
        h = rr[rr["height"] > 0] if rr is not None else None
        ref_geom = geom_src != "PDF" and pr is not None
        multi = ref_geom and (len(ps) > 1 or any(len(r_ps.get(j, ())) > 1 for j in rs) or any(ncode[i] > 1 for i in ps))
        out.append({
            "status": status, "geom_src": geom_src, "ms_multi_code": bool(multi),
            "frame": frame_of(pr["pdf_poly_id"].iloc[0]) if pr is not None else "",
            "pdf_poly_id": ";".join(pr["pdf_poly_id"].astype(str)) if pr is not None else "",
            "bldg_no_pdf": ";".join(x for x in pr["bldg_no"].fillna("").astype(str) if x) if pr is not None else "",
            "bldg_name_pdf": next((x for x in pr["bldg_name_pdf"].fillna("") if x), "") if pr is not None else "",
            # university building per the map fill colour; unknown (null) for reference-only footprints
            "au_building": bool(pr["au_building"].fillna(False).astype(bool).any()) if pr is not None and "au_building" in pr else None,
            "ref_ids": ";".join(rr["ref_id"].astype(str)) if rr is not None else "",
            "ref_height_m": float(np.average(h["height"], weights=h.area)) if h is not None and len(h) else None,
            # osm (height tag) only if every height used is an OSM tag, else ms_estimate
            "ref_height_src": ("" if h is None or not len(h) else
                               "osm" if "height_src" in h and (h["height_src"] == "osm").all() else "ms_estimate"),
            "ms_conf": float(rr["confidence"].max()) if rr is not None and len(rr) else None,
            "match_iou": None if m_iou is None else round(m_iou, 3),
            "hausdorff_m": None if hd is None else round(hd, 2),
            "georef_rmse_m": rmse if ps else None, "geometry": clean(geom)})

    for nodes in comps.values():
        ps = sorted(i for t, i in nodes if t == "P")
        rs = sorted(j for t, j in nodes if t == "R")
        if ps and not rs:
            for i in ps:
                rec(P.geometry.iloc[i], "new_per_pdf", "PDF", [i])
            continue
        if rs and not ps:
            for j in rs:
                r = R.geometry.iloc[j]
                in_auth = r.intersection(authority).area >= 0.5 * r.area if not authority.is_empty else False
                small_keep = K["keep_ms_only_min_area_m2"] and r.area < K["keep_ms_only_min_area_m2"]
                if in_auth and K["drop_ms_only_in_campus"] and not small_keep:
                    removed.append({"ref_id": R.ref_id.iloc[j], "ref_src": R.ref_src.iloc[j],
                                    "area_m2": round(r.area, 1), "status": "removed_not_on_pdf", "geometry": r})
                else:
                    st = ("ref_only_small_kept" if (in_auth and small_keep) else
                          "ms_only_not_on_map" if in_auth else "ref_only")
                    rec(r, st, R.ref_src.iloc[j], (), [j])
            continue
        uP = shapely.union_all(P.geometry.iloc[ps].values)
        uR = shapely.union_all(R.geometry.iloc[rs].values)
        # close small gaps between adjacent parts (map outlines / party walls) before comparing shapes
        gap = max(1.0, rmse)
        cP = uP.buffer(gap, join_style="mitre").buffer(-gap, join_style="mitre") if len(ps) > 1 else uP
        cR = uR.buffer(gap, join_style="mitre").buffer(-gap, join_style="mitre") if len(rs) > 1 else uR
        m, hd = iou(cP, cR), cP.hausdorff_distance(cR)
        src = R.ref_src.iloc[rs[0]]
        if m >= K["iou_agree"] and hd <= hd_tol:
            if len(ps) == 1:
                rec(uR, "confirmed" if len(rs) == 1 else "confirmed_merged", src, ps, rs, m, hd)
            else:
                taken = shapely.Polygon()
                tol = max(1.0, rmse)
                for i in sorted(ps, key=lambda k: -P.geometry.iloc[k].area):
                    piece = uR.intersection(P.geometry.iloc[i].buffer(tol)).difference(taken)
                    taken = taken.union(piece)
                    pi = iou(piece, P.geometry.iloc[i])
                    rec(piece, "confirmed_split", src + "_split", [i], rs, pi, piece.hausdorff_distance(P.geometry.iloc[i]))
        elif pref == "reference" and m >= K.get("ref_min_iou", 0.3):
            # one row per labelled PDF building (code or name), all with the reference geometry (ms_multi_code
            # when several); unlabelled map pieces on the same reference shapes are not repeated
            lab = [i for i in ps if str(P["bldg_no"].fillna("").iloc[i]) or str(P["bldg_name_pdf"].fillna("").iloc[i])]
            for grp in ([[i] for i in lab] if lab else [ps]):
                rec(uR, "ref_geom_pdf_differs", src, grp, rs, m, hd)
        else:
            for i in ps:
                rec(P.geometry.iloc[i], "changed_per_pdf", "PDF", [i], rs, m, hd)

    B = gpd.GeoDataFrame(out, geometry="geometry", crs=crs)
    if "au_building" in B:
        B["au_building"] = B["au_building"].astype("boolean")
    B = B[B.geometry.notna() & ~B.geometry.is_empty & (B.area > 1.0)].reset_index(drop=True)
    # reference-only footprints must not overlap PDF-derived ones
    pdf_like = B[B["pdf_poly_id"] != ""]
    if len(pdf_like):
        U = shapely.union_all(pdf_like.geometry.values)
        mask = B["pdf_poly_id"] == ""
        for k in B.index[mask]:
            g = B.geometry[k]
            if g.intersects(U):
                g2 = clean(g.difference(U))
                B.at[k, "geometry"] = g2 if g2 is not None and g2.area >= 0.3 * g.area else None
        B = B[B.geometry.notna() & ~B.geometry.is_empty].reset_index(drop=True)

    # ---- select campus + buffer, zone
    ov_buf = B.geometry.intersection(buf).area / B.area
    keep = (ov_buf >= K.get("select_min_overlap_frac", 0.25)) | B.geometry.representative_point().within(buf)
    B = B[keep].copy()
    B["zone"] = np.where(B.geometry.intersection(aoi).area / B.area >= 0.5, "campus", "buffer")
    B["area_m2"] = B.area.round(1)
    chk = {f: georef_check(f, P, B) for f in sorted(set(frame_of(x) for x in P["pdf_poly_id"]))} if len(P) else {}
    B["georef_indep_m"] = B["frame"].map(lambda f: chk.get(f, {}).get("median_m"))
    for f, v in chk.items():
        log.info("%s: independent check %s: median %s m (n=%d), systematic dx/dy %s / %s m = %s m", c["id"], f,
                 v.get("median_m"), v.get("n", 0), v.get("dx"), v.get("dy"), v.get("offset_m"))
    write_json(wd(cfg, "conflate", f"{c['id']}_georef_check.json"), chk)

    o = wd(cfg, "conflate", f"{c['id']}_conflated.gpkg")
    o.unlink(missing_ok=True)
    B.to_file(o, layer="buildings", driver="GPKG")
    if removed:
        gpd.GeoDataFrame(removed, geometry="geometry", crs=crs).to_file(o, layer="qa_removed", driver="GPKG")
    if not authority.is_empty:
        gpd.GeoDataFrame(geometry=[authority], crs=crs).to_file(o, layer="qa_authority_area", driver="GPKG")
    log.info("%s: %d buildings (%s), %d reference footprints removed (not on PDF)", c["id"], len(B),
             B["status"].value_counts().to_dict(), len(removed))


def georef_check(f, P, B):
    """independent check of frame f: confirmed / confirmed_merged rows with one PDF polygon (no split pieces);
    centroid distance georeferenced PDF polygon -> final reference footprint; median dx/dy = systematic offset."""
    pid = P.set_index(P["pdf_poly_id"].astype(str)).geometry
    d = []
    for r in B[B["status"].isin(["confirmed", "confirmed_merged"]) & (B["frame"] == f)].itertuples():
        if "#" in r.pdf_poly_id or r.pdf_poly_id not in pid.index:       # split pieces excluded
            continue
        a, b = pid[r.pdf_poly_id].centroid, r.geometry.centroid
        d.append((b.x - a.x, b.y - a.y))
    if not d:
        return {"n": 0}
    d = np.array(d)
    dx, dy = float(np.median(d[:, 0])), float(np.median(d[:, 1]))
    return {"n": len(d), "median_m": round(float(np.median(np.hypot(d[:, 0], d[:, 1]))), 2),
            "dx": round(dx, 2), "dy": round(dy, 2), "offset_m": round(float(np.hypot(dx, dy)), 2)}


def main():
    a, cfg = cli(__doc__)
    for c in campuses(cfg, a.campus):
        conflate(cfg, c)


if __name__ == "__main__":
    run(main)
