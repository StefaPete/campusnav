"""Step 07 - attributes (campus, building no., name, floors) + export deliverables.

Sources, in priority order
  bldg_no     PDF code label(s) inside the footprint
  bldg_name   lookup/<ID>_building_lookup.csv (hand-checked)  > PDF legend  > PDF text inside footprint
  name_src    lookup column name_src (e.g. pdf, osm, inferred) or lookup | pdf (map text) | osm (OSM name
              fills a blank) | "" (no name); name_alt: the lookup name_alt or a differing OSM name
  confidence  lookup column confidence (e.g. low for inferred assignments)
  lookup osm_id: legend rows without a map polygon (insets) get that OSM footprint, zone inset,
              status osm_per_lookup, anchor_ok false
  floors      lookup floors_override > OSM building:levels (step 05, best overlap) > 3D model storeys
              > round(3D model height / storey_height_m) > round(MS height / storey_height_m)
              > round(OSM height tag / storey_height_m)
              floors_src: lookup_override | osm_levels | citymodel_storeys | est_citymodel_height | est_ms_height
              | est_osm_height
              (the 3D model step s05_citymodel is set aside in Phase 2, so its sources stay empty)
  height_m    3D model (measuredHeight or zmax-zmin) > reference height from s06 (ref_height_src):
              OSM height tag (osm) or MS estimate (ms_estimate; for OSM footprints without a height tag
              the area-weighted mean of the overlapping MS heights > 0, if they cover >= 30 % of it)
  osm_name    raw name of the best-overlapping named OSM building (also when the row's name differs)
  au_building university building per the campus map fill colour (null = not on the map)
  Floors from this phase are provisional: the detailed floor plans (Phase 3) override them
  (floors_src = plans).
App / Phase 3 keys
  bldg_uid    <CAMPUS_ID>_<bldg_no> (bldg_no = map code, upper case, the style of the plans' room
              numbers, e.g. P -> rooms P1-25); named-only (a name on the map, no code; bldg_no empty):
              <CAMPUS_ID>_N_<SLUG OF NAME> (fpcommon.bldg_key, stable while the name is); unlabelled:
              <CAMPUS_ID>_U<nnn>, numbered by centroid (north to south, then west to east) so it is
              stable across re-runs of the same inputs. bldg_no is aligned with the floor-plan building
              identifiers in Phase 3.
  shared_geom true when one map shape carries several codes (e.g. H;J): one row per code, same
              geometry, until a manual split (s04, manual/<ID>_split_manual.gpkg) separates them.
  pos_acc_m   1.5 (pos_acc_ref_m) for reference geometry (MS / confirmed* / ref_geom_pdf_differs);
              PDF geometry (new_per_pdf, changed_per_pdf): geometry_preference reference ->
              max(independent median of its frame (s06), pos_acc_new_min_m = 3 m); pdf ->
              max(georef LOO RMSE, pos_acc_pdf_min_m).
  anchor_ok   footprints a floor plan's outline can be fitted to (Phase 3). geometry_preference
              reference: reference geometry with a PDF code or name, not ms_multi_code (the MS shape
              also covers another code) and not shared_geom. pdf: confirmed* with match_iou >=
              anchor_min_iou and not shared_geom.
  ms_multi_code  s06: the reference footprint spans several PDF buildings / codes (e.g. one MS shape
              for D;E and F) - kept whole with all codes, listed in the QA report.
Deliverables (out_dir):
  <ID>_buildings.gpkg       layers buildings, aoi_boundary, aoi_buffer, aoi_dem, qa_removed, qa_pdf_georef,
                            qa_dropped (lookup keep = no, e.g. NOT_A_BUILDING; listed in QA_report.md)
  <ID>_buildings_mga.gpkg   buildings + AOI layers in the campus MGA zone (campus crs_out)
  AU_campus_buildings.gpkg  all campuses (layer buildings)
  paths.web_geojson         WGS84 GeoJSON of all campuses for the MapLibre app (WEB_COLS only)
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd

from fpcommon import aoi_path, bldg_key, campuses, cli, log, wd, run

COLS = ["bldg_uid", "campus_id", "campus", "bldg_no", "bldg_name", "name_src", "name_alt", "osm_name", "confidence", "au_building", "shared_geom", "floors",
        "floors_src", "height_m", "height_src", "zone", "status", "geom_src", "pos_acc_m", "anchor_ok", "ms_multi_code", "match_iou", "hausdorff_m",
        "ms_conf", "georef_rmse_m", "area_m2", "pdf_poly_id", "ref_ids", "cm_obj_id", "osm_id", "geometry"]
WEB_COLS = ["bldg_uid", "campus_id", "campus", "bldg_no", "bldg_name", "name_src", "name_alt", "osm_name", "confidence", "au_building", "shared_geom", "floors",
            "floors_src", "height_m", "height_src", "zone", "status", "geom_src", "geometry"]
ANCHOR_STATUS = ("confirmed", "confirmed_merged", "confirmed_split")


def norm_code(x) -> str:
    return str(x or "").strip().upper()


def read_lookup(cfg, cid):
    d = cfg["_paths"]["out_dir"] / "lookup"
    for n in (f"{cid}_building_lookup.csv", f"{cid}_building_lookup_draft.csv"):
        p = d / n
        if p.exists():
            df = pd.read_csv(p, dtype=str).fillna("")
            return {bldg_key(r["bldg_no"], r["bldg_name"]): r for _, r in df.iterrows()}, n
    return {}, None


def explode_codes(B):
    """one row per code; rows of a multi-code map shape share the geometry (shared_geom true).
    Named-only shapes (no code) with several names 'A;B' likewise get one row per name."""
    rows = []
    for _, r in B.iterrows():
        codes = list(dict.fromkeys(norm_code(x) for x in str(r["bldg_no"]).split(";") if norm_code(x)))
        nm = str(r.get("bldg_name_pdf") or "")
        names = [x.strip() for x in nm.split(";") if x.strip()] if not codes and ";" in nm else []
        for code in codes or [""]:
            for name in names or [None]:
                d = r.to_dict()
                d["bldg_no"], d["shared_geom"] = code, len(codes) > 1 or len(names) > 1
                if name is not None:
                    d["bldg_name_pdf"] = name
                rows.append(d)
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=B.crs)


def assign_uids(B, cid):
    """<cid>_<code> or <cid>_N_<SLUG> (named-only); duplicates get _2, _3 (warning); unlabelled <cid>_U001..
    ordered north->south, west->east."""
    uid = pd.Series("", index=B.index, dtype=object)
    names = B["bldg_name_pdf"].fillna("") if "bldg_name_pdf" in B else pd.Series("", index=B.index)
    key = pd.Series([bldg_key(c, n) for c, n in zip(B["bldg_no"], names)], index=B.index)
    coded = key != ""
    seen = {}
    for k in B.index[coded]:
        u = f"{cid}_{key[k]}"
        seen[u] = seen.get(u, 0) + 1
        if seen[u] > 1 and not B.at[k, "shared_geom"]:
            log.warning("%s: code / name %s on %d separate footprints - uid %s_%d", cid, key[k], seen[u], u, seen[u])
        uid[k] = u if seen[u] == 1 else f"{u}_{seen[u]}"
    c = B.geometry[~coded].centroid
    order = sorted(c.index, key=lambda k: (-round(c[k].y), round(c[k].x)))
    for n, k in enumerate(order, 1):
        uid[k] = f"{cid}_U{n:03d}"
    return uid


def positional(B, A, pref="reference"):
    pdf = B["geom_src"].fillna("") == "PDF"
    rmse = pd.to_numeric(B["georef_rmse_m"], errors="coerce").fillna(0)
    shared = B["shared_geom"].astype(bool)
    if pref == "pdf":
        pos = np.where(pdf, np.maximum(rmse, A.get("pos_acc_pdf_min_m", 2.0)), A.get("pos_acc_ref_m", 1.5))
        anchor = B["status"].isin(ANCHOR_STATUS) & (pd.to_numeric(B["match_iou"], errors="coerce").fillna(0)
                                                    >= A.get("anchor_min_iou", 0.8)) & ~shared
        return np.round(pos, 2), anchor
    indep = pd.to_numeric(B.get("georef_indep_m", pd.Series(np.nan, index=B.index)), errors="coerce").fillna(rmse)
    pos = np.where(pdf, np.maximum(indep, A.get("pos_acc_new_min_m", 3.0)), A.get("pos_acc_ref_m", 1.5))
    labelled = B["lk_key"].fillna("") != ""
    multi = B.get("ms_multi_code", pd.Series(False, index=B.index)).fillna(False).astype(bool)
    anchor = ~pdf & (B["pdf_poly_id"].fillna("") != "") & labelled & ~multi & ~shared
    return np.round(pos, 2), anchor


def floors_from_h(h, A):
    if h is None or not np.isfinite(h) or h < A["min_height_for_floor_m"]:
        return None
    return int(max(1, round(h / A["storey_height_m"])))


def attach_citymodel(cfg, B):
    p = wd(cfg, "citymodel", "citymodel_buildings.gpkg")
    B["cm_obj_id"], B["cm_storeys"], B["cm_height"] = None, np.nan, np.nan
    if not p.exists():
        return B
    cm = gpd.read_file(p, layer="buildings").to_crs(B.crs)
    sidx = cm.sindex
    for k, g in B.geometry.items():
        best, bo = None, 0.0
        for j in sidx.query(g, predicate="intersects"):
            c = cm.geometry.iloc[j]
            ov = g.intersection(c).area
            frac = max(ov / g.area, ov / c.area if c.area else 0)
            if frac >= 0.3 and ov > bo:
                best, bo = j, ov
        if best is not None:
            r = cm.iloc[best]
            B.at[k, "cm_obj_id"] = str(r["obj_id"])
            B.at[k, "cm_storeys"] = r["storeys"] if pd.notna(r["storeys"]) else np.nan
            B.at[k, "cm_height"] = r["height_m"] if pd.notna(r["height_m"]) else np.nan
    return B


def attach_osm(cfg, cid, B):
    """OSM building:levels (step 05) by best overlap (>= 30 % of either polygon)."""
    p = wd(cfg, "osm", f"{cid}_osm_levels.gpkg")
    B["osm_id"], B["osm_levels"] = None, np.nan
    if not p.exists() or "osm_levels" not in gpd.list_layers(p)["name"].values:   # no building:levels (step 05)
        return B
    o = gpd.read_file(p, layer="osm_levels").to_crs(B.crs)
    sidx = o.sindex
    for k, g in B.geometry.items():
        best, bo = None, 0.0
        for j in sidx.query(g, predicate="intersects"):
            og = o.geometry.iloc[j]
            ov = g.intersection(og).area
            if max(ov / g.area, ov / og.area if og.area else 0) >= 0.3 and ov > bo:
                best, bo = j, ov
        if best is not None:
            B.at[k, "osm_id"] = str(o["osm_id"].iloc[best])
            B.at[k, "osm_levels"] = float(o["levels"].iloc[best])
    return B


def attach_osm_names(cfg, cid, B):
    """name of the best-overlapping named OSM building (step 05 layer osm_buildings, >= 30 % of either)."""
    p = wd(cfg, "osm", f"{cid}_osm_levels.gpkg")
    B["osm_name"] = ""
    if not p.exists() or "osm_buildings" not in gpd.list_layers(p)["name"].values:
        return B
    o = gpd.read_file(p, layer="osm_buildings").to_crs(B.crs)
    o = o[o["name"].fillna("") != ""]
    sidx = o.sindex
    for k, g in B.geometry.items():
        best, bo = None, 0.0
        for j in sidx.query(g, predicate="intersects"):
            og = o.geometry.iloc[j]
            ov = g.intersection(og).area
            if max(ov / g.area, ov / og.area if og.area else 0) >= 0.3 and ov > bo:
                best, bo = j, ov
        if best is not None:
            B.at[k, "osm_name"] = str(o["name"].iloc[best])
    return B


def lookup_osm_rows(cfg, cid, B, lk):
    """lookup rows with an osm_id whose building is not in B (e.g. map insets such as the NWC precinct):
    footprint = that OSM building (step 05 layer osm_lookup), zone 'inset', status osm_per_lookup."""
    p = wd(cfg, "osm", f"{cid}_osm_levels.gpkg")
    want = {k: r for k, r in lk.items() if str(r.get("osm_id", "")).strip() and k not in set(B["lk_key"])}
    if not want:
        return B
    if not p.exists() or "osm_lookup" not in gpd.list_layers(p)["name"].values:
        log.warning("%s: lookup osm_id rows %s but no layer osm_lookup - run step 05", cid, sorted(want))
        return B
    o = gpd.read_file(p, layer="osm_lookup").to_crs(B.crs).set_index("osm_id")
    rows = []
    for k, r in want.items():
        oid = str(r["osm_id"]).strip()
        if oid not in o.index:
            log.warning("%s: lookup %s osm_id %s not fetched", cid, k, oid)
            continue
        g = o.geometry[oid]
        rows.append({"bldg_no": r["bldg_no"], "bldg_name_pdf": r["bldg_name"], "lk_key": k, "au_building": True,
                     "zone": "inset", "status": "osm_per_lookup", "geom_src": "OSM", "ref_ids": f"OSM:{oid}",
                     "shared_geom": False, "ms_multi_code": False, "pdf_poly_id": "", "area_m2": round(g.area, 1),
                     "osm_id": oid, "osm_levels": o["levels"][oid] if "levels" in o else np.nan, "osm_name": "",
                     "cm_height": np.nan, "cm_storeys": np.nan, "ref_height_m": np.nan, "ref_height_src": "", "geometry": g})
    log.info("%s: %d lookup buildings from OSM ids (zone inset): %s", cid, len(rows), [r["lk_key"] for r in rows])
    return pd.concat([B, gpd.GeoDataFrame(rows, geometry="geometry", crs=B.crs)], ignore_index=True) if rows else B


def main():
    a, cfg = cli(__doc__)
    A = cfg["attributes"]
    od = cfg["_paths"]["out_dir"]
    allB = []
    for c in campuses(cfg, a.campus):
        cp = wd(cfg, "conflate", f"{c['id']}_conflated.gpkg")
        if not cp.exists():
            log.error("%s: run step 06 first", c["id"])
            continue
        B = gpd.read_file(cp, layer="buildings")
        lk, lk_name = read_lookup(cfg, c["id"])
        B = attach_citymodel(cfg, B)
        B = attach_osm(cfg, c["id"], B)
        B = attach_osm_names(cfg, c["id"], B)
        if "au_building" not in B:
            B["au_building"] = pd.NA
        B["campus_id"], B["campus"] = c["id"], c["name"]
        B["bldg_no"] = B["bldg_no_pdf"].fillna("")
        B = explode_codes(B)
        # lookup keep = no (e.g. NOT_A_BUILDING): drop the row, keep it in layer qa_dropped for QA_report.md
        # lookup key: code, or N_<SLUG> of the map name for named-only buildings
        B["lk_key"] = [bldg_key(c, n) for c, n in zip(B["bldg_no"], B["bldg_name_pdf"].fillna(""))]
        drop = B["lk_key"].map(lambda x: x in lk and str(lk[x].get("keep", "")).strip().lower() == "no")
        dropped = B[drop].assign(lookup_name=lambda d: d["lk_key"].map(lambda x: lk[x]["bldg_name"]),
                                 lookup_notes=lambda d: d["lk_key"].map(lambda x: lk[x].get("notes", "")))
        B = B[~drop].copy()
        if len(dropped):
            log.info("%s: lookup keep=no -> dropped %s", c["id"], sorted(dropped["lk_key"]))
        B = lookup_osm_rows(cfg, c["id"], B, lk)
        names, nsrc, nalt, conf, fl, fls, hs, hsrc = [], [], [], [], [], [], [], []
        for _, r in B.iterrows():
            codes = [x for x in str(r["bldg_no"]).split(";") if x] or ([r["lk_key"]] if r["lk_key"] else [])
            inlk = [x for x in codes if x in lk]
            # name rule: lookup (checked legend names; name_src column if set, else "lookup") > PDF map text
            # ("pdf") > OSM name of the best-overlapping building ("osm", fills blanks only); a differing OSM
            # name (or the lookup's name_alt) goes to name_alt
            nm = " / ".join(lk[x]["bldg_name"] for x in inlk if lk[x]["bldg_name"])
            pdf_nm = r["bldg_name_pdf"] if isinstance(r["bldg_name_pdf"], str) else ""
            osm_nm = r["osm_name"] if isinstance(r["osm_name"], str) else ""
            if nm:
                name, src = nm, next(lk[x].get("name_src", "") or "lookup" for x in inlk if lk[x]["bldg_name"])
            elif pdf_nm:
                name, src = pdf_nm, "pdf"
            else:
                name, src = osm_nm, ("osm" if osm_nm else "")
            alt = next((lk[x].get("name_alt", "") for x in inlk if lk[x].get("name_alt", "")), "")
            names.append(name), nsrc.append(src), conf.append(next((lk[x].get("confidence", "") for x in inlk
                                                                       if lk[x].get("confidence", "")), ""))
            nalt.append(alt or (osm_nm if osm_nm and osm_nm.casefold() != name.casefold() else ""))
            ov = next((lk[x]["floors_override"] for x in codes if x in lk and lk[x].get("floors_override")), "")
            h, hsrc_ = (r["cm_height"], "citymodel") if pd.notna(r["cm_height"]) else \
                       ((r["ref_height_m"], r.get("ref_height_src") or "ms_estimate")
                        if pd.notna(r["ref_height_m"]) and r["ref_height_m"] > 0 else (None, ""))
            if ov:
                f, s = int(float(ov)), "lookup_override"
            elif pd.notna(r["osm_levels"]):
                f, s = int(max(1, round(r["osm_levels"]))), "osm_levels"
            elif pd.notna(r["cm_storeys"]):
                f, s = int(r["cm_storeys"]), "citymodel_storeys"
            elif hsrc_ == "citymodel":
                f, s = floors_from_h(h, A), "est_citymodel_height"
            elif hsrc_ == "ms_estimate" and A["use_ms_height_fallback"]:
                f, s = floors_from_h(h, A), "est_ms_height"
            elif hsrc_ == "osm":
                f, s = floors_from_h(h, A), "est_osm_height"
            else:
                f, s = None, ""
            if f is None:
                s = ""
            fl.append(f), fls.append(s), hs.append(None if h is None else round(float(h), 1)), hsrc.append(hsrc_)
        B["bldg_name"], B["name_src"], B["name_alt"], B["confidence"] = names, nsrc, nalt, conf
        B["floors"], B["floors_src"], B["height_m"], B["height_src"] = fl, fls, hs, hsrc
        B["floors"] = B["floors"].astype("Int64")
        if "ms_multi_code" not in B:
            B["ms_multi_code"] = False
        B["pos_acc_m"], B["anchor_ok"] = positional(B, A, cfg["conflate"].get("geometry_preference", "reference"))
        B["bldg_uid"] = assign_uids(B, c["id"])
        B = B[COLS].sort_values(["zone", "bldg_uid"]).reset_index(drop=True)

        out = od / f"{c['id']}_buildings.gpkg"
        out.unlink(missing_ok=True)
        B.to_file(out, layer="buildings", driver="GPKG")
        ap = aoi_path(cfg, c["id"])
        aoi_layers = {}
        for lyr in ("aoi_boundary", "aoi_buffer", "aoi_dem"):
            try:
                aoi_layers[lyr] = gpd.read_file(ap, layer=lyr)
            except Exception:
                log.warning("%s: AOI layer %s missing - re-run step 01", c["id"], lyr)
                continue
            aoi_layers[lyr].to_file(out, layer=lyr, driver="GPKG")
        crs_out = c.get("crs_out", "EPSG:7854")
        mga = od / f"{c['id']}_buildings_mga.gpkg"
        mga.unlink(missing_ok=True)
        B.to_crs(crs_out).to_file(mga, layer="buildings", driver="GPKG")
        for lyr, g in aoi_layers.items():
            g.to_crs(crs_out).to_file(mga, layer=lyr, driver="GPKG")
        n_c = (B.zone == "campus").sum()
        log.info("%s: anchor_ok %d of %d campus-zone buildings; MGA copy %s (%s)", c["id"],
                 int((B.anchor_ok & (B.zone == "campus")).sum()), n_c, mga.name, crs_out)
        if len(dropped):
            dropped[["bldg_no", "lk_key", "lookup_name", "lookup_notes", "status", "zone", "area_m2", "pdf_poly_id", "ref_ids",
                     "geometry"]].to_file(out, layer="qa_dropped", driver="GPKG")
        try:
            gpd.read_file(cp, layer="qa_removed").to_file(out, layer="qa_removed", driver="GPKG")
        except Exception:
            pass
        gp = wd(cfg, "georef", f"{c['id']}_pdf_georef.gpkg")
        if gp.exists():
            gpd.read_file(gp, layer="buildings").to_file(out, layer="qa_pdf_georef", driver="GPKG")
        log.info("%s: %d buildings (campus %d / buffer %d), named %d, floors %d  [lookup: %s] -> %s",
                 c["id"], len(B), (B.zone == "campus").sum(), (B.zone == "buffer").sum(),
                 (B.bldg_name != "").sum(), B.floors.notna().sum(), lk_name, out.name)
        allB.append(B)
    # combined file always from every campus file present (also when --campus processed a subset)
    parts = [gpd.read_file(od / f"{c['id']}_buildings.gpkg", layer="buildings")
             for c in cfg["campuses"] if not c.get("excluded") and (od / f"{c['id']}_buildings.gpkg").exists()]
    if not parts:
        return
    ALL = pd.concat(parts, ignore_index=True)
    p = od / "AU_campus_buildings.gpkg"
    p.unlink(missing_ok=True)
    ALL.to_file(p, layer="buildings", driver="GPKG")
    web = cfg["_paths"].get("web_geojson")
    if web and A.get("export_geojson_wgs84"):
        web.parent.mkdir(parents=True, exist_ok=True)
        web.unlink(missing_ok=True)
        ALL[WEB_COLS].to_crs(4326).to_file(web, driver="GeoJSON", layer_options={"COORDINATE_PRECISION": 7})
        log.info("web export: %d buildings -> %s (%.2f MB)", len(ALL), web, web.stat().st_size / 1e6)
    log.info("ALL: %d buildings -> %s", len(ALL), p)


if __name__ == "__main__":
    run(main)
