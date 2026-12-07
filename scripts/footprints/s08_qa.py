"""Step 08 - QA: per-campus overlay map (PNG) + summary report (markdown).

Map legend: grey = MS reference, red outline = georeferenced PDF buildings, fill = final footprints
coloured by status, black hatch = reference footprints removed (not on PDF), dashed = AOI / buffer.
Review every `changed_per_pdf`, `new_per_pdf` and `removed_not_on_pdf` feature before release.
The report lists per campus: georeferencing per frame (GCPs, RMSE, LOO, independent median and
systematic offset from s06, datum check), new_per_pdf (code, area), removed_not_on_pdf (area, lat/lon
to check whether the building still exists), MS footprints spanning several codes (ms_multi_code) and
anchor gaps (university buildings not anchor_ok: reason, likely to get floor plans).
"""
from __future__ import annotations

import re

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from fpcommon import aoi_path, campuses, cli, log, read_json, wd, run  # noqa: E402

STATUS_COL = {"confirmed": "#4c9a2a", "confirmed_merged": "#76b041", "confirmed_split": "#a3c55f",
              "changed_per_pdf": "#e8a33d", "ref_geom_pdf_differs": "#c9b458", "ms_only_not_on_map": "#9b7fc4", "new_per_pdf": "#d1495b", "ref_only": "#7aa6c2",
              "ref_only_small_kept": "#b8d4e3"}


UNLIKELY_PLANS = re.compile(r"shed|shade|glass|store|storage|garage|plant room|pump|toilet|kiosk|shelter|barn|yard|"
                            r"stable|silo|carport|tank|substation|compound|hut|aviary|kennel|piggery|dairy|"
                            r"machinery|hay|enclosure|bin|loading", re.I)


def anchor_gaps(B):
    """campus-zone university buildings that are not anchor_ok, with the main reason (first that applies)
    and whether floor plans are likely (named, not shed-like, >= 200 m2), unlikely, or unknown (no name)."""
    au = B[(B.zone == "campus") & B.au_building.fillna(False).astype(bool) & ~B.anchor_ok.fillna(False).astype(bool)].copy()
    code = au.bldg_no.fillna("").astype(str)
    name = au.bldg_name.fillna("").astype(str)
    multi = au.ms_multi_code.fillna(False).astype(bool) | au.shared_geom.fillna(False).astype(bool)
    au["reason"] = ["PDF-only" if s == "new_per_pdf" else
                    "low IoU" if s == "changed_per_pdf" else
                    "multi-building shape" if m else
                    "no code" if not c and not n else "other"
                    for s, m, c, n in zip(au.status, multi, code, name)]
    au["plans"] = ["unknown" if not n else "unlikely" if UNLIKELY_PLANS.search(n) or a < 200 else "likely"
                   for n, a in zip(name, au.area_m2)]
    return au


def open_questions(od, cid):
    """Before Gate 3 (draft lookup): label-check findings (s03) + lookup rows with notes or without a name.
    After Gate 3 (reviewed lookup): only rows still open - no name (and keep != no) or notes starting PENDING."""
    import pandas as pd
    L = ["\n### Open lookup questions"]
    lkd = od / "lookup"
    p = next((lkd / n for n in (f"{cid}_building_lookup.csv", f"{cid}_building_lookup_draft.csv") if (lkd / n).exists()), None)
    draft = p is None or p.name.endswith("_draft.csv")
    lc = od / "qa" / f"{cid}_label_check.csv"
    if draft and lc.exists():
        for _, r in pd.read_csv(lc, dtype=str).fillna("").iterrows():
            L.append(f"- {r['section']}: {r['item']}")
    if p is not None:
        for _, r in pd.read_csv(p, dtype=str).fillna("").iterrows():
            notes, dropped = r.get("notes", "").strip(), r.get("keep", "").strip().lower() == "no"
            if notes.upper().startswith("PENDING"):
                L.append(f"- lookup `{r['bldg_no'] or r['bldg_name']}`: {notes}")
            elif not r["bldg_name"].strip() and not dropped:
                L.append(f"- lookup `{r['bldg_no'] or r['bldg_name']}`: no name ({p.name})")
            elif draft and notes:
                L.append(f"- lookup `{r['bldg_no'] or r['bldg_name']}`: {notes}")
    return L + ([] if len(L) > 1 else ["- none"]) + [""]


def main():
    a, cfg = cli(__doc__)
    od = cfg["_paths"]["out_dir"]
    qd = od / "qa"
    qd.mkdir(exist_ok=True)
    L = ["# Campus building footprints - QA report\n"]
    sel = {c["id"] for c in campuses(cfg, a.campus)}      # maps redrawn for these; the report covers ALL campuses
    for c in cfg["campuses"]:
        if c.get("excluded"):         # out of scope: listed, but no open questions / status from it
            L += [f"## {c['name']} ({c['id']})", f"- excluded: {c['excluded']}", ""]
            continue
        bp = od / f"{c['id']}_buildings.gpkg"
        if not bp.exists():
            L += [f"## {c['name']} ({c['id']})", "- no output yet (steps 04-07 not run: no GCPs / AOI)", ""]
            continue
        B = gpd.read_file(bp, layer="buildings")
        if c["id"] in sel or not (qd / f"{c['id']}_qa.png").exists():
            qa_map(cfg, c, B, bp, qd)
        add_report(cfg, c, B, bp, od, L)
        log.info("%s: QA %s", c["id"], "map + report" if c["id"] in sel else "report")
    (qd / "QA_report.md").write_text("\n".join(L), encoding="utf-8")


def qa_map(cfg, c, B, bp, qd):
    aoi = gpd.read_file(aoi_path(cfg, c["id"]), layer="aoi_boundary")
    buf = gpd.read_file(aoi_path(cfg, c["id"]), layer="aoi_buffer")
    fig, ax = plt.subplots(figsize=(13, 13))
    msp = wd(cfg, "ms", f"{c['id']}_ms.gpkg")
    if msp.exists():
        ms = gpd.read_file(msp, layer="ms").to_crs(B.crs)
        ms[ms.intersects(buf.geometry.iloc[0].buffer(50))].plot(ax=ax, color="#d9d9d9", ec="#bdbdbd", lw=0.3)
    for st, g in B.groupby("status"):
        g.plot(ax=ax, color=STATUS_COL.get(st, "#999"), alpha=0.75, ec="k", lw=0.4, label=st)
    try:
        gpd.read_file(bp, layer="qa_removed").plot(ax=ax, facecolor="none", ec="k", hatch="xxx", lw=0.6)
    except Exception:
        pass
    try:
        gpd.read_file(bp, layer="qa_pdf_georef").boundary.plot(ax=ax, color="red", lw=0.7)
    except Exception:
        pass
    aoi.boundary.plot(ax=ax, color="k", lw=1.4, ls="--")
    buf.boundary.plot(ax=ax, color="k", lw=0.8, ls=":")
    for _, r in B[B.bldg_no.fillna("") != ""].iterrows():
        p = r.geometry.representative_point()
        ax.annotate(r["bldg_no"], (p.x, p.y), fontsize=7, ha="center", va="center", weight="bold")
    ax.set_title(f"{c['name']} - {len(B)} buildings")
    ax.legend(loc="upper right", fontsize=8)
    ax.set_axis_off()
    fig.savefig(qd / f"{c['id']}_qa.png", dpi=130, bbox_inches="tight")
    plt.close(fig)


def add_report(cfg, c, B, bp, od, L):
    rep = read_json(wd(cfg, "georef", f"{c['id']}_georef_report.json"), {})
    L += [f"## {c['name']} ({c['id']})", f"![qa]({c['id']}_qa.png)\n",
          f"- buildings: {len(B)} (campus {(B.zone == 'campus').sum()}, buffer {(B.zone == 'buffer').sum()})",
          f"- status: {B.status.value_counts().to_dict()}",
          f"- with bldg_no: {(B.bldg_no.fillna('') != '').sum()}, with name: {(B.bldg_name.fillna('') != '').sum()}, "
          f"with floors: {B.floors.notna().sum()} {B.floors_src.value_counts().to_dict()}",
          ""]
    chk = read_json(wd(cfg, "conflate", f"{c['id']}_georef_check.json"), {})
    L.append("- georeferencing:")
    for k, v in rep.items():
        ic = chk.get(k, {})
        dc = "; ".join(f"{crs} {d.get('offset_m')} m" for crs, d in (v.get("datum_check") or {}).items())
        L.append(f"  - {k}: {v.get('transform')}, {v.get('n_gcp')} GCPs, RMSE {v.get('rmse_gcp_m')} m "
                 f"(after ICP {v.get('rmse_gcp_after_icp_m')}), LOO {v.get('loo_rmse_m')} m; independent median "
                 f"{ic.get('median_m')} m (n={ic.get('n', 0)}), systematic {ic.get('offset_m')} m; datum check: {dc or '-'}")
    new = B[B.status == "new_per_pdf"]
    L.append(f"\n### new_per_pdf ({len(new)}) - PDF geometry, not in MS")
    L += [f"- `{r.bldg_uid}` {r.bldg_name or ''} ({r.area_m2:.0f} m², {r.zone}, pos_acc {r.pos_acc_m} m)"
          for r in new.sort_values("area_m2", ascending=False).itertuples()] or ["- none"]
    if "ms_multi_code" in B:
        mm = B[B.ms_multi_code.fillna(False).astype(bool)]
        L.append(f"\n### MS footprints spanning several map buildings ({mm['ref_ids'].nunique()} shapes, {len(mm)} rows; not anchors)")
        L += [f"- MS {ids}: {', '.join(g.bldg_uid)} ({g.status.iloc[0]}, {g.area_m2.sum():.0f} m²)"
              for ids, g in mm.groupby("ref_ids")] or ["- none"]
    try:
        rm = gpd.read_file(bp, layer="qa_removed")
        ll = rm.geometry.representative_point().to_crs(4326)
        L.append(f"\n### removed_not_on_pdf ({len(rm)}) - MS only inside the authority area: still there?")
        L += [f"- MS {r.ref_id}: {r.area_m2:.0f} m² at {p.y:.6f}, {p.x:.6f}"
              for r, p in sorted(zip(rm.itertuples(), ll), key=lambda t: -t[0].area_m2)] or ["- none"]
    except Exception:
        pass
    mo = B[B.status == "ms_only_not_on_map"]
    if len(mo):
        ll = mo.geometry.representative_point().to_crs(4326)
        L.append(f"\n### ms_only_not_on_map ({len(mo)}) - reference only inside the campus, kept: still there?")
        L += [f"- `{r.bldg_uid}` {r.ref_ids}: {r.area_m2:.0f} m² at {p.y:.6f}, {p.x:.6f}"
              for r, p in sorted(zip(mo.itertuples(), ll), key=lambda t: -t[0].area_m2)]
    L.append("")
    if "anchor_ok" in B:
        cz = B[B.zone == "campus"]
        au = cz[cz.au_building.fillna(False).astype(bool)]
        L.append(f"- anchor_ok (plan georeferencing targets): {int(cz.anchor_ok.sum())} of {len(cz)} campus-zone "
                 f"buildings; university: {int(au.anchor_ok.sum())} of {len(au)}; "
                 f"shared_geom rows: {int(B['shared_geom'].sum()) if 'shared_geom' in B else 0}")
    nocode = (B.zone == "campus") & (B.bldg_no.fillna("") == "")
    named = nocode & B.bldg_uid.str.contains("_N_", regex=False)       # named-only (map name, no code)
    if nocode.any():
        L.append(f"- ⚠ {int(nocode.sum())} campus buildings without building number ({int(named.sum())} of them "
                 f"named-only, bldg_uid <ID>_N_<NAME>; check lookup / labels)\n")
    try:
        dr = gpd.read_file(bp, layer="qa_dropped")
        L.append("\n### Dropped by lookup (keep = no)")
        L += [f"- `{r.bldg_no or getattr(r, 'lk_key', '')}` {r.lookup_name or ''} ({r.status}, {r.area_m2:.0f} m²): {r.lookup_notes or ''}"
              for r in dr.itertuples()]
    except Exception:
        pass
    if "anchor_ok" in B:
        g = anchor_gaps(B)
        L.append(f"\n### Anchor gaps ({len(g)} campus-zone university buildings not anchor_ok)")
        L.append(f"- by reason: {g.reason.value_counts().to_dict()}; floor plans: {g.plans.value_counts().to_dict()}")
        L += [f"- `{r.bldg_uid}` {r.bldg_name or ''} ({r.area_m2:.0f} m²): {r.reason}, plans {r.plans}"
              for r in g.sort_values(["reason", "area_m2"], ascending=[True, False]).itertuples()]
    L += open_questions(od, c["id"])


if __name__ == "__main__":
    run(main)
