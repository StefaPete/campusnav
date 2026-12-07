"""Step 08 - QA: per-campus overlay map (PNG) + summary report (markdown).

Map legend: grey = MS reference, red outline = georeferenced PDF buildings, fill = final footprints
coloured by status, black hatch = reference footprints removed (not on PDF), dashed = AOI / buffer.
Review every `changed_per_pdf`, `new_per_pdf` and `removed_not_on_pdf` feature before release.
"""
from __future__ import annotations

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from fpcommon import aoi_path, campuses, cli, log, read_json, wd, run  # noqa: E402

STATUS_COL = {"confirmed": "#4c9a2a", "confirmed_merged": "#76b041", "confirmed_split": "#a3c55f",
              "changed_per_pdf": "#e8a33d", "new_per_pdf": "#d1495b", "ref_only": "#7aa6c2",
              "ref_only_small_kept": "#b8d4e3"}


def main():
    a, cfg = cli(__doc__)
    od = cfg["_paths"]["out_dir"]
    qd = od / "qa"
    qd.mkdir(exist_ok=True)
    L = ["# Campus building footprints - QA report\n"]
    for c in campuses(cfg, a.campus):
        bp = od / f"{c['id']}_buildings.gpkg"
        if not bp.exists():
            continue
        B = gpd.read_file(bp, layer="buildings")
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
        rep = read_json(wd(cfg, "georef", f"{c['id']}_georef_report.json"), {})
        L += [f"## {c['name']} ({c['id']})", f"![qa]({c['id']}_qa.png)\n",
              f"- buildings: {len(B)} (campus {(B.zone == 'campus').sum()}, buffer {(B.zone == 'buffer').sum()})",
              f"- status: {B.status.value_counts().to_dict()}",
              f"- with bldg_no: {(B.bldg_no.fillna('') != '').sum()}, with name: {(B.bldg_name.fillna('') != '').sum()}, "
              f"with floors: {B.floors.notna().sum()} {B.floors_src.value_counts().to_dict()}",
              "- georeferencing: " + "; ".join(f"{k}: {v.get('transform')} {v.get('n_gcp')} GCPs, RMSE "
                                                  f"{v.get('rmse_gcp_m')} m, LOO {v.get('loo_rmse_m')}" for k, v in rep.items()),
              ""]
        unl = B[(B.zone == "campus") & (B.bldg_no.fillna("") == "")]
        if len(unl):
            L.append(f"- ⚠ {len(unl)} campus buildings without building number (check lookup / labels)\n")
        log.info("%s: QA map written", c["id"])
    (qd / "QA_report.md").write_text("\n".join(L), encoding="utf-8")


if __name__ == "__main__":
    run(main)
