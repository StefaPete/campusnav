"""Step 06 - conflate georeferenced campus-map buildings (authoritative) with reference footprints
(Microsoft ML footprints, optionally 3D city model footprints first) -> _work/conflate/<ID>_conflated.gpkg

Rule set (PDF = truth on WHAT exists and its shape; reference = better positional accuracy):
  overlap graph P(DF) <-> R(eference), edge if overlap >= min_overlap_frac of the smaller polygon;
  per connected component:
    P only                         -> PDF geometry            status new_per_pdf
    R only, inside authority area  -> dropped (QA layer)      status removed_not_on_pdf
    R only, outside authority area -> reference geometry      status ref_only   (surrounding buffer)
    P+R and shapes agree (IoU >= iou_agree and Hausdorff <= max(hausdorff_agree_m, 2*RMSE))
        1 P : n R                  -> union of R              status confirmed / confirmed_merged
        n P : n R                  -> R split per P           status confirmed_split
    P+R but shapes differ          -> PDF geometry            status changed_per_pdf
  authority area = AOI ∩ (hull of PDF buildings + authority_hull_buffer_m)
  final selection: building overlaps AOI+buffer by >= select_min_overlap_frac (or its point-on-surface is inside)
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from fpcommon import aoi_path, campuses, clean, cli, iou, log, wd, run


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
    for i, p in enumerate(P.geometry):
        for j in rsidx.query(p, predicate="intersects"):
            r = R.geometry.iloc[j]
            inter = p.intersection(r).area
            if inter >= K["min_overlap_frac"] * min(p.area, r.area):
                uf.u(("P", i), ("R", int(j)))
    comps = {}
    for node in list(uf.p):
        comps.setdefault(uf.f(node), []).append(node)

    out, removed = [], []

    def rec(geom, status, geom_src, ps=(), rs=(), m_iou=None, hd=None):
        pr = P.iloc[list(ps)] if ps else None
        rr = R.iloc[list(rs)] if rs else None
        h = rr[rr["height"] > 0] if rr is not None else None
        out.append({
            "status": status, "geom_src": geom_src,
            "pdf_poly_id": ";".join(pr["pdf_poly_id"].astype(str)) if pr is not None else "",
            "bldg_no_pdf": ";".join(x for x in pr["bldg_no"].fillna("").astype(str) if x) if pr is not None else "",
            "bldg_name_pdf": next((x for x in pr["bldg_name_pdf"].fillna("") if x), "") if pr is not None else "",
            # university building per the map fill colour; unknown (null) for reference-only footprints
            "au_building": bool(pr["au_building"].fillna(False).astype(bool).any()) if pr is not None and "au_building" in pr else None,
            "ref_ids": ";".join(rr["ref_id"].astype(str)) if rr is not None else "",
            "ref_height_m": float(np.average(h["height"], weights=h.area)) if h is not None and len(h) else None,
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
                    rec(r, "ref_only_small_kept" if (in_auth and small_keep) else "ref_only", R.ref_src.iloc[j], (), [j])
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

    o = wd(cfg, "conflate", f"{c['id']}_conflated.gpkg")
    o.unlink(missing_ok=True)
    B.to_file(o, layer="buildings", driver="GPKG")
    if removed:
        gpd.GeoDataFrame(removed, geometry="geometry", crs=crs).to_file(o, layer="qa_removed", driver="GPKG")
    if not authority.is_empty:
        gpd.GeoDataFrame(geometry=[authority], crs=crs).to_file(o, layer="qa_authority_area", driver="GPKG")
    log.info("%s: %d buildings (%s), %d reference footprints removed (not on PDF)", c["id"], len(B),
             B["status"].value_counts().to_dict(), len(removed))


def main():
    a, cfg = cli(__doc__)
    for c in campuses(cfg, a.campus):
        conflate(cfg, c)


if __name__ == "__main__":
    run(main)
