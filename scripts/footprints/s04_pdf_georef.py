"""Step 04 - georeference the extracted PDF buildings -> _work/georef/<ID>_pdf_georef.gpkg

Control points per PDF page (first found wins):
  a) GeoPDF: georeferencing embedded in the PDF (read with rasterio/GDAL) -> automatic
  b) QGIS Georeferencer file  _work/pdf/<stem>/page.png.points
     (open page.png in Raster > Georeferencer, pick >= 6 well-spread building corners against an
      aerial basemap or the MS footprints, "Save GCP points as..." with the default name)
  c) ArcGIS Pro Georeference  _work/pdf/<stem>/page.png.aux.xml  (GeodataXform SourceGCPs/TargetGCPs,
     target CRS from WKID/WKT; pixel convention col, -row as in QGIS)
  d) CSV  _work/pdf/<stem>/gcps.csv  with columns  px,py,x,y  (+ optional column crs; px/py in
     PDF pixel space = render col, -row)
georef.gcp_crs_override {<stem>: CRS} reinterprets the target CRS of b)-d) (e.g. a mislabelled datum).
Transform: similarity | affine | tps (config georef.transform). Optional ICP refinement matches
PDF building centroids to MS footprint centroids (trimmed, robust) and refits.
Writes layers buildings + labels (EPSG:8059) and a report json with RMSE per page.
"""
from __future__ import annotations

import numpy as np
import geopandas as gpd
import pandas as pd
import pyproj
import shapely
from scipy.spatial import cKDTree

from fpcommon import (campus_pdfs, campuses, cli, frame_region, iou, log, pdf_settings, pdf_stem, find_pdf, run, wd,
                      write_json)


# --------------------------------------------------------------------------- transforms
class Tf:
    def __init__(self, kind, src, dst, smoothing=0.0, w=None):
        self.kind = kind
        src, dst = np.asarray(src, float), np.asarray(dst, float)
        self.c_src, self.c_dst = src.mean(0), dst.mean(0)
        s, d = src - self.c_src, dst - self.c_dst
        W = np.ones(len(s)) if w is None else np.asarray(w, float)
        sw = np.sqrt(W)[:, None]
        if kind == "similarity":
            A = np.zeros((2 * len(s), 4))
            A[0::2] = np.c_[s[:, 0], -s[:, 1], np.ones(len(s)), np.zeros(len(s))]
            A[1::2] = np.c_[s[:, 1], s[:, 0], np.zeros(len(s)), np.ones(len(s))]
            ww = np.repeat(np.sqrt(W), 2)
            p, *_ = np.linalg.lstsq(A * ww[:, None], d.reshape(-1) * ww, rcond=None)
            a, b, tx, ty = p
            self.M = np.array([[a, -b], [b, a]])
            self.t = np.array([tx, ty])
        else:
            A = np.c_[s, np.ones(len(s))]
            p, *_ = np.linalg.lstsq(A * sw, d * sw, rcond=None)
            self.M, self.t = p[:2].T, p[2]
        self.rbf = None
        if kind == "tps":
            from scipy.interpolate import RBFInterpolator
            resid = d - self._lin(s)
            self.rbf = RBFInterpolator(s, resid, kernel="thin_plate_spline", smoothing=smoothing)

    def _lin(self, s):
        return s @ self.M.T + self.t

    def __call__(self, xy):
        s = np.asarray(xy, float) - self.c_src
        out = self._lin(s)
        if self.rbf is not None:
            out = out + self.rbf(s)
        return out + self.c_dst

    def scale(self):
        return float(np.sqrt(abs(np.linalg.det(self.M))))


def rmse(tf, src, dst):
    r = np.linalg.norm(tf(src) - dst, axis=1)
    return float(np.sqrt((r ** 2).mean())), r


def loo_rmse(kind, src, dst, smoothing):
    if len(src) < 5:
        return None
    errs = []
    for i in range(len(src)):
        m = np.ones(len(src), bool)
        m[i] = False
        try:
            t = Tf(kind, src[m], dst[m], smoothing)
            errs.append(np.linalg.norm(t(src[i:i + 1]) - dst[i]))
        except Exception:
            pass
    return float(np.sqrt(np.mean(np.square(errs)))) if errs else None


# --------------------------------------------------------------------------- GCP sources
def read_points(path, crs_work, crs_override=None):
    lines = path.read_text(encoding="utf-8").splitlines()
    crs = crs_override or next((l.split(":", 1)[1].strip() for l in lines if l.startswith("#CRS")), None)
    df = pd.read_csv(path, comment="#")
    df.columns = [c.strip() for c in df.columns]
    if "enable" in df.columns:
        df = df[df["enable"].astype(int) == 1]
    src = df[["sourceX", "sourceY"]].to_numpy(float)
    dst = df[["mapX", "mapY"]].to_numpy(float)
    if not crs:
        raise ValueError(f"{path.name}: no #CRS line - set the project CRS when saving GCPs in QGIS")
    tr = pyproj.Transformer.from_crs(pyproj.CRS.from_user_input(crs), crs_work, always_xy=True)
    return src, np.c_[tr.transform(dst[:, 0], dst[:, 1])]


def read_csv_gcps(path, crs_work, crs_override=None):
    df = pd.read_csv(path)
    crs = crs_override or (df["crs"].iloc[0] if "crs" in df.columns else "EPSG:4326")
    tr = pyproj.Transformer.from_crs(crs, crs_work, always_xy=True)
    return df[["px", "py"]].to_numpy(float), np.c_[tr.transform(df["x"].to_numpy(), df["y"].to_numpy())]


def read_aux_xml(path, crs_work, crs_override=None):
    """ArcGIS Pro georeferencing saved as <raster>.aux.xml (GeodataXform: SourceGCPs / TargetGCPs as flat
    x,y lists; source in pixel space col, -row - same convention as QGIS; target CRS from WKID or WKT)."""
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    xf = next((e for e in root.iter() if e.tag.endswith("GeodataXform")), None)
    if xf is None:
        raise ValueError(f"{path.name}: no GeodataXform (not an ArcGIS georeferencing file)")

    def child(e, name):
        return next((c for c in e if c.tag.split("}")[-1] == name), None)

    def pairs(name):
        e = child(xf, name)
        v = np.array([float(d.text) for d in e], float) if e is not None else np.empty(0)
        return v.reshape(-1, 2)
    src, dst = pairs("SourceGCPs"), pairs("TargetGCPs")
    if not len(src) or len(src) != len(dst):
        raise ValueError(f"{path.name}: {len(src)} source vs {len(dst)} target GCPs")
    crs = crs_override
    sr = child(xf, "SpatialReference")
    if not crs and sr is not None:
        wkid = child(sr, "LatestWKID")
        wkid = wkid if wkid is not None else child(sr, "WKID")
        wkt = child(sr, "WKT")
        crs = f"EPSG:{int(wkid.text)}" if wkid is not None else (wkt.text if wkt is not None else None)
    if not crs:
        raise ValueError(f"{path.name}: no target CRS (WKID/WKT) - set georef.gcp_crs_override")
    tr = pyproj.Transformer.from_crs(pyproj.CRS.from_user_input(crs), crs_work, always_xy=True)
    return src, np.c_[tr.transform(dst[:, 0], dst[:, 1])]


def geopdf_gcps(pdf_path, pno, dpi, crs_work):
    try:
        import rasterio
        name = str(pdf_path) if pno == 0 else f"PDF:{pno + 1}:{pdf_path}"
        with rasterio.Env(GDAL_PDF_DPI=str(dpi)):
            with rasterio.open(name) as src:
                if src.crs is None or src.transform.is_identity:
                    return None
                T, W, H = src.transform, src.width, src.height
                cols = np.array([0, W, 0, W, W / 2])
                rows = np.array([0, 0, H, H, H / 2])
                mx, my = T * (cols, rows)
                tr = pyproj.Transformer.from_crs(src.crs, crs_work, always_xy=True)
                return np.c_[cols, -rows], np.c_[tr.transform(mx, my)]
    except Exception as e:
        log.debug("not a GeoPDF (%r)", e)
    return None


def labelled_crs(d):
    """target CRS as written in the GCP file of folder d (aux.xml WKID/WKT, .points #CRS, gcps.csv crs) or None."""
    import re
    if (d / "page.png.points").exists():
        return next((l.split(":", 1)[1].strip() for l in (d / "page.png.points").read_text(encoding="utf-8").splitlines()
                     if l.startswith("#CRS")), None)
    if (d / "page.png.aux.xml").exists():
        t = (d / "page.png.aux.xml").read_text(encoding="utf-8")
        m = re.search(r"<LatestWKID>(\d+)</LatestWKID>", t) or re.search(r"<WKID>(\d+)</WKID>", t)
        return f"EPSG:{m.group(1)}" if m else None
    if (d / "gcps.csv").exists():
        df = pd.read_csv(d / "gcps.csv")
        return str(df["crs"].iloc[0]) if "crs" in df.columns else "EPSG:4326"
    return None


def ms_offset(tf, bld, ms, G):
    """median MS - PDF centroid offset of university (navy) buildings: nearest MS centroid within
    icp_max_dist_m and area ratio 0.5-2 -> (pairs, dx, dy)."""
    b = bld[bld["au_building"].astype(bool)] if "au_building" in bld else bld
    if ms is None or not len(b):
        return 0, None, None
    mc = np.c_[ms.geometry.centroid.x, ms.geometry.centroid.y]
    P = tf(np.c_[b.geometry.centroid.x, b.geometry.centroid.y])
    pa = b.area.to_numpy() * tf.scale() ** 2
    dist, j = cKDTree(mc).query(P, distance_upper_bound=G["icp_max_dist_m"])
    ok = np.isfinite(dist)
    ok[ok] &= (pa[ok] / ms.area.to_numpy()[j[ok]] >= 0.5) & (pa[ok] / ms.area.to_numpy()[j[ok]] <= 2.0)
    if ok.sum() < 3:
        return int(ok.sum()), None, None
    d = mc[j[ok]] - P[ok]
    return int(ok.sum()), float(np.median(d[:, 0])), float(np.median(d[:, 1]))


def datum_check(cfg, stem, bld, ms, G, used_override):
    """GCP targets read as labelled vs as the other GDA datum (georef.datum_alt, e.g. GDA94 Albers EPSG:3577
    <-> GDA2020 Albers EPSG:9473 = the null-transformation reading); affine on the GCPs, before ICP.
    Returns {crs: {pairs, dx, dy, offset_m}}; the override itself is set by hand in gcp_crs_override."""
    d = wd(cfg, "pdf", stem, "x").parent
    lab = labelled_crs(d)
    alt = (G.get("datum_alt") or {}).get(lab)
    out = {}
    for crs in dict.fromkeys(x for x in (lab, alt, used_override) if x):
        reader = read_points if (d / "page.png.points").exists() else read_aux_xml if (d / "page.png.aux.xml").exists() \
            else read_csv_gcps
        fn = next(f for f in ("page.png.points", "page.png.aux.xml", "gcps.csv") if (d / f).exists())
        s, t = reader(d / fn, cfg["crs_work"], crs)
        n, dx, dy = ms_offset(Tf("affine", s, t), bld, ms, G)
        out[crs] = {"pairs": n, "dx": None if dx is None else round(dx, 2), "dy": None if dy is None else round(dy, 2),
                    "offset_m": None if dx is None else round(float(np.hypot(dx, dy)), 2),
                    "role": "labelled" if crs == lab else "alternative"}
    return out


class TpsOnTop:
    """ICP affine + thin-plate correction that makes the GCPs fit (TPS keeps the ICP alignment)."""
    def __init__(self, base, src, dst, smoothing=0.0):
        from scipy.interpolate import RBFInterpolator
        self.base, self.kind = base, "tps"
        self.rbf = RBFInterpolator(np.asarray(src, float), np.asarray(dst, float) - base(src),
                                   kernel="thin_plate_spline", smoothing=smoothing)

    def __call__(self, xy):
        xy = np.asarray(xy, float)
        return self.base(xy) + self.rbf(xy)

    def scale(self):
        return self.base.scale()


def get_gcps(cfg, pdf_path, pno, S, frame=None):
    stem = pdf_stem(pdf_path.name, pno, frame)
    d = wd(cfg, "pdf", stem, "x").parent
    # GeoPDF georeferencing refers to the whole page; not usable for a clipped page / frame
    g = geopdf_gcps(pdf_path, pno, S["dpi"], cfg["crs_work"]) if frame_region(S, frame)[0] is None else None
    if g is not None:
        return (*g, "geopdf")
    # georef.gcp_crs_override: {<stem>: CRS} reinterprets the GCP target CRS (e.g. a mislabelled datum)
    ov = ((cfg.get("georef") or {}).get("gcp_crs_override") or {}).get(stem)
    if ov:
        log.info("%s: GCP target CRS overridden -> %s", stem, ov)
    for fn, reader, how in (("page.png.points", read_points, "qgis_points"),
                            ("page.png.aux.xml", read_aux_xml, "arcgis_aux_xml"),
                            ("gcps.csv", read_csv_gcps, "csv")):
        if (d / fn).exists():
            return (*reader(d / fn, cfg["crs_work"], ov), how)
    return None


# --------------------------------------------------------------------------- ICP refinement
def icp(tf0, kind, gsrc, gdst, pdf_cent, pdf_area_px, ms, G):
    """Refit with GCPs (weight 3) + matched PDF-centroid/MS-centroid pairs; trimmed 20 % worst."""
    if ms is None or len(ms) < 6:
        return tf0, {"icp": "skipped (no MS)"}
    mc = np.c_[ms.geometry.centroid.x, ms.geometry.centroid.y]
    marea = ms.area.to_numpy()
    tree = cKDTree(mc)
    tf, best = tf0, None
    hist = []
    for it in range(G["icp_iterations"]):
        P = tf(pdf_cent)
        pa = pdf_area_px * tf.scale() ** 2
        dist, j = tree.query(P, distance_upper_bound=G["icp_max_dist_m"])
        ok = np.isfinite(dist)
        ok &= np.r_[[0.5 <= pa[i] / marea[j[i]] <= 2.0 if ok[i] else False for i in range(len(P))]]
        if ok.sum() < 6:
            break
        dd = dist[ok]
        keep = dd <= np.quantile(dd, 0.8)
        src_m = pdf_cent[ok][keep]
        dst_m = mc[j[ok]][keep]
        med = float(np.median(dd))
        hist.append({"iter": it, "pairs": int(ok.sum()), "median_dist_m": round(med, 2)})
        if best is not None and med >= best[0] - 0.02:
            break
        best = (med, tf)
        k = "affine" if kind == "tps" else kind
        tf = Tf(k, np.r_[gsrc, src_m], np.r_[gdst, dst_m], w=np.r_[np.full(len(gsrc), 3.0), np.ones(len(src_m))])
    if best is None:
        return tf0, {"icp": "no pairs", "hist": hist}
    return best[1], {"icp": "ok", "hist": hist}


def main():
    a, cfg = cli(__doc__)
    G = cfg["georef"]
    crs = cfg["crs_work"]
    for c in campuses(cfg, a.campus):
        msp = wd(cfg, "ms", f"{c['id']}_ms.gpkg")
        ms = gpd.read_file(msp, layer="ms").to_crs(crs) if msp.exists() else None
        outs_b, outs_l, report = [], [], {}
        for name, pno, frame in campus_pdfs(cfg, c):
            S = pdf_settings(cfg, name)
            pdf_path = find_pdf(cfg, name)
            stem = pdf_stem(name, pno, frame)
            gp = wd(cfg, "pdf", stem, "pdfspace.gpkg")
            if not gp.exists():
                log.error("%s: run step 03 first", stem)
                continue
            gc = get_gcps(cfg, pdf_path, pno, S, frame)
            if gc is None:
                log.error("%s: NO GCPs - create %s (QGIS Georeferencer) or gcps.csv", stem,
                          wd(cfg, "pdf", stem, "page.png.points"))
                continue
            gsrc, gdst, how = gc
            kind = S.get("transform") or G["transform"]          # per-PDF override (pdf_overrides)
            if kind == "tps" and len(gsrc) < 6:
                kind = "affine"
            if len(gsrc) < (2 if kind == "similarity" else 3):
                log.error("%s: too few GCPs (%d)", stem, len(gsrc))
                continue
            tf = Tf(kind, gsrc, gdst, G.get("tps_smoothing", 0.0))
            r0, res = rmse(tf, gsrc, gdst)
            rep = {"gcp_source": how, "n_gcp": len(gsrc), "transform": kind, "rmse_gcp_m": round(r0, 2),
                   "loo_rmse_m": (lambda v: None if v is None else round(v, 2))(loo_rmse(kind, gsrc, gdst, G.get("tps_smoothing", 0.0))),
                   "gcp_residuals_m": [round(x, 2) for x in res], "m_per_px": round(tf.scale(), 4)}
            bld = gpd.read_file(gp, layer="buildings")
            bld = bld.set_crs(None, allow_override=True) if bld.crs else bld
            if G.get("icp_refine") and how != "geopdf" and len(bld):
                cent = np.c_[bld.geometry.centroid.x, bld.geometry.centroid.y]
                # TPS: ICP on the affine part, then a thin-plate correction through the GCPs
                base = Tf("affine", gsrc, gdst) if kind == "tps" else tf
                tf, info = icp(base, kind, gsrc, gdst, cent, bld.area.to_numpy(), ms, G)
                if kind == "tps":
                    tf = TpsOnTop(tf, gsrc, gdst, G.get("tps_smoothing", 0.0))
                rep.update(info)
                rep["rmse_gcp_after_icp_m"] = round(rmse(tf, gsrc, gdst)[0], 2)
            if how != "geopdf":
                ov = ((G.get("gcp_crs_override") or {}).get(stem))
                rep["datum_check"] = datum_check(cfg, stem, bld, ms, G, ov)
                log.info("%s: datum check (affine, before ICP; median MS - PDF navy offset): %s%s", stem,
                         ", ".join(f"{k} {v['offset_m']} m ({v['pairs']} pairs)" for k, v in rep["datum_check"].items()),
                         f"; in use {ov}" if ov else "")
            # transform choice (README): LOO of affine and TPS side by side; TPS only if affine LOO > max_rmse_m
            # and TPS is clearly better (< tps_better_frac of affine) -> set pdf_overrides.<pdf>.transform
            sm = G.get("tps_smoothing", 0.0)
            la = loo_rmse("affine", gsrc, gdst, sm)
            lt = loo_rmse("tps", gsrc, gdst, sm) if len(gsrc) >= 6 else None
            rep["loo_affine_m"], rep["loo_tps_m"] = (None if v is None else round(v, 2) for v in (la, lt))
            rep["tps_suggested"] = bool(la is not None and lt is not None and la > G["max_rmse_m"]
                                        and lt < G.get("tps_better_frac", 0.75) * la)
            log.info("%s: LOO affine %s m, TPS %s m%s", stem, rep["loo_affine_m"], rep["loo_tps_m"],
                     " -> TPS suggested" if rep["tps_suggested"] else "")
            # GCP minimum per frame (warn only): min_gcp with ICP, min_gcp_sparse where ICP has < sparse_ms_matches pairs
            pairs = max([h["pairs"] for h in rep.get("hist", [])] or [0])
            need = G.get("min_gcp", 4) if pairs >= G.get("sparse_ms_matches", 15) else G.get("min_gcp_sparse", 6)
            rep["ms_matches"], rep["min_gcp"] = pairs, need
            if len(gsrc) < need:
                log.warning("%s: %d GCPs < %d recommended (%d MS matches for ICP)", stem, len(gsrc), need, pairs)
            worst = rep.get("loo_rmse_m") or rep["rmse_gcp_m"]
            if worst > G["max_rmse_m"]:
                log.warning("%s: RMSE %.2f m > %.1f m - check GCPs%s", stem, worst, G["max_rmse_m"],
                            " or use transform: tps" if rep["tps_suggested"] and kind != "tps" else "")
            f = lambda xy: tf(xy)
            bg = gpd.GeoDataFrame(bld.drop(columns="geometry"),
                                  geometry=[shapely.transform(g, f) for g in bld.geometry], crs=crs)
            bg["georef_rmse_m"] = worst
            outs_b.append(bg)
            try:
                lab = gpd.read_file(gp, layer="labels")
                outs_l.append(gpd.GeoDataFrame(lab.drop(columns="geometry"),
                                               geometry=[shapely.transform(g, f) for g in lab.geometry], crs=crs)
                              .assign(pdf=name))
            except Exception:
                pass
            report[stem] = rep
            log.info("%s: %s, %d GCPs, RMSE %.2f m (LOO %s), %d buildings", stem, kind, len(gsrc), r0,
                     rep["loo_rmse_m"], len(bg))
        if not outs_b:
            continue
        B = pd.concat(outs_b, ignore_index=True)
        B = dedupe(B)
        sp = split_path(cfg, c["id"])
        if sp.exists():
            B = apply_split(B, gpd.read_file(sp).to_crs(crs), c["id"])
        out = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg")
        out.unlink(missing_ok=True)
        B.to_file(out, layer="buildings", driver="GPKG")
        if outs_l:
            pd.concat(outs_l, ignore_index=True).to_file(out, layer="labels", driver="GPKG")
        write_json(wd(cfg, "georef", f"{c['id']}_georef_report.json"), report)


def split_path(cfg, cid):
    return cfg["_paths"]["out_dir"] / "manual" / f"{cid}_split_manual.gpkg"


def apply_split(B, S, cid="", min_rest_frac=0.05):
    """Split map polygons that carry several codes (e.g. 'H;J', drawn as one shape) with hand-drawn split
    areas (polygons, field bldg_no = one code each, EPSG any). Each code's piece = polygon ∩ its area; a
    remainder goes to the codes without an area, else to the largest piece. s06 then treats the pieces as
    separate PDF buildings (n PDF : 1 reference -> confirmed_split)."""
    S = S.assign(bldg_no=S["bldg_no"].astype(str).str.strip().str.upper())
    rows = []
    for _, r in B.iterrows():
        codes = [x for x in str(r.get("bldg_no") or "").split(";") if x]
        areas = S[S["bldg_no"].isin(codes)] if len(codes) > 1 else S.iloc[0:0]
        if not len(areas):
            rows.append(r.to_dict())
            continue
        pieces, rest = [], r.geometry
        for _, s in areas.iterrows():
            pc = r.geometry.intersection(s.geometry)
            if pc.is_empty or pc.area < 1.0:
                continue
            d = r.to_dict()
            d.update(bldg_no=s["bldg_no"], n_codes=1, pdf_poly_id=f"{r['pdf_poly_id']}#{s['bldg_no']}", geometry=pc)
            pieces.append(d)
            rest = rest.difference(pc)
        left = [x for x in codes if x not in {p["bldg_no"] for p in pieces}]
        if not rest.is_empty and rest.area >= min_rest_frac * r.geometry.area:
            if left:
                d = r.to_dict()
                d.update(bldg_no=";".join(left), n_codes=len(left), pdf_poly_id=f"{r['pdf_poly_id']}#rest", geometry=rest)
                pieces.append(d)
            elif pieces:
                big = max(pieces, key=lambda p: p["geometry"].area)
                big["geometry"] = big["geometry"].union(rest)
                log.warning("%s: split of %s leaves %.0f m² uncovered - added to %s", cid, r["bldg_no"], rest.area, big["bldg_no"])
        rows += pieces or [r.to_dict()]
        log.info("%s: split %s -> %s", cid, r["bldg_no"], [p["bldg_no"] for p in pieces])
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=B.crs)


def dedupe(B):
    """several PDFs (overview + detail map) may show the same building - keep the labelled / more detailed one."""
    if B["pdf"].nunique() < 2:
        return B
    B = B.assign(_lab=(B["bldg_no"].fillna("") != "").astype(int), _a=B.area) \
         .sort_values(["_lab", "georef_rmse_m"], ascending=[False, True]).reset_index(drop=True)
    keep = np.ones(len(B), bool)
    sidx = B.sindex
    for i in range(len(B)):
        if not keep[i]:
            continue
        for j in sidx.query(B.geometry[i], predicate="intersects"):
            if j > i and keep[j] and B.pdf[j] != B.pdf[i] and iou(B.geometry[i], B.geometry[j]) > 0.5:
                keep[j] = False
    return B[keep].drop(columns=["_lab", "_a"]).reset_index(drop=True)


if __name__ == "__main__":
    run(main)
