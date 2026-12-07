"""Synthetic end-to-end test of the footprint pipeline (offline: no Overpass, no MS download).

usage: python tests/run_synthetic.py [<test_root>]      (default: %TEMP%/campusnav_fp_test)
Builds the synthetic campus (make_synthetic.py), runs steps 01 03 04 05c 06 07 08 on its config_test.yaml
and checks the result. Exit code 1 on any failure.
"""
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import geopandas as gpd
import yaml

HERE = Path(__file__).resolve().parent
root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "campusnav_fp_test"
cfg = root / "config_test.yaml"
EXPECT = {"confirmed": 9, "confirmed_split": 2, "changed_per_pdf": 1, "new_per_pdf": 1, "ref_only": 2}

subprocess.run([sys.executable, str(HERE / "make_synthetic.py"), str(root)], check=True)


def set_pref(pref, drop=True):
    """conflate.geometry_preference of the test config: pdf (Gate 3 rule set) or reference (default);
    drop = drop_ms_only_in_campus. The synthetic campus has no OSM layer: reference ms."""
    c = yaml.safe_load(cfg.read_text())
    c["conflate"].update(geometry_preference=pref, drop_ms_only_in_campus=drop, reference="ms")
    cfg.write_text(yaml.safe_dump(c, sort_keys=False))


set_pref("pdf")
r = subprocess.run([sys.executable, str(HERE.parent / "run_pipeline.py"), "--config", str(cfg),
                    "--steps", "01", "03", "04", "05c", "06", "07", "08"])
fails = [] if r.returncode == 0 else [f"pipeline exit code {r.returncode}"]
out = root / "data/footprints/TEST_buildings.gpkg"
if out.exists():
    B = gpd.read_file(out, layer="buildings")
    got = dict(Counter(B["status"]))
    removed = len(gpd.read_file(out, layer="qa_removed"))
    if got != EXPECT:
        fails.append(f"status counts {got} != {EXPECT}")
    if removed != 1:
        fails.append(f"removed {removed} != 1")
    pdf = B[B["pdf_poly_id"].fillna("") != ""]
    if not (pdf["au_building"] == True).all() or not B.loc[B["pdf_poly_id"].fillna("") == "", "au_building"].isna().all():  # noqa: E712
        fails.append("au_building: expected true for map buildings, null for reference-only")
    fl = {r.bldg_no: (r.floors, r.floors_src) for r in B.itertuples() if r.bldg_no in ("A", "H2", "B")}
    if fl.get("A") != (5, "osm_levels") or fl.get("H2") != (3, "osm_levels") or fl.get("B", (0, ""))[1] == "osm_levels":
        fails.append(f"floors priority: {fl}")
    web = root / "data/campus_buildings.geojson"
    if not web.exists() or len(gpd.read_file(web)) != len(B):
        fails.append("web GeoJSON missing or incomplete")
    # positional accuracy, anchors, uids, MGA copy, AOI products
    rmse = B["georef_rmse_m"].fillna(0)
    want_pos = rmse.clip(lower=2.0).where(B["geom_src"].eq("PDF"), 1.5).round(2)
    if not (B["pos_acc_m"].round(2) == want_pos).all():
        fails.append("pos_acc_m: 1.5 for reference geometry, max(LOO RMSE, 2.0) for PDF geometry")
    want_anchor = B["status"].isin(["confirmed", "confirmed_merged", "confirmed_split"]) & (B["match_iou"].fillna(0) >= 0.8) & ~B["shared_geom"]
    if not (B["anchor_ok"] == want_anchor).all() or not B["anchor_ok"].any():
        fails.append(f"anchor_ok rule violated or no anchors ({int(B['anchor_ok'].sum())})")
    if B["bldg_uid"].duplicated().any() or (B["bldg_uid"] == "").any():
        fails.append(f"bldg_uid not unique: {B.loc[B['bldg_uid'].duplicated(), 'bldg_uid'].tolist()}")
    if not B.loc[B["bldg_no"] == "", "bldg_uid"].str.match(r"^TEST_U\d{3}$").all() or "TEST_A" not in set(B["bldg_uid"]):
        fails.append("bldg_uid format")
    mga = root / "data/footprints/TEST_buildings_mga.gpkg"
    if not mga.exists() or gpd.read_file(mga, layer="buildings").crs.to_epsg() != 7854:
        fails.append("MGA copy missing or not EPSG:7854")
    aoi = root / "data/footprints/AOI/TEST_AOI_boundary.gpkg"
    dem = gpd.read_file(aoi, layer="aoi_dem").geometry.iloc[0]
    holes = any(len(p.interiors) for p in getattr(dem, "geoms", [dem]))
    if holes or not dem.contains(gpd.read_file(aoi, layer="aoi_buffer").geometry.iloc[0].buffer(190)):
        fails.append("aoi_dem must cover AOI buffer + ~200 m without holes")
    aw = gpd.read_file(root / "data/footprints/AOI/AU_campuses_AOI_wgs84.geojson")
    if set(aw["kind"]) != {"aoi_boundary", "aoi_dem"} or aw.crs.to_epsg() != 4326 or aw[["minx", "miny", "maxx", "maxy"]].isna().any().any():
        fails.append("AU_campuses_AOI_wgs84.geojson: kinds / CRS / bbox fields")
    print(f"synthetic: {len(B)} buildings {got}, removed {removed}, floors {fl}, anchors {int(B['anchor_ok'].sum())}")
    # reviewed lookup with keep = no: s07 drops the row, s08 lists it (then the lookup is removed again)
    lkp = root / "data/footprints/lookup/TEST_building_lookup.csv"
    lkp.parent.mkdir(parents=True, exist_ok=True)
    lkp.write_text("campus_id,bldg_no,bldg_name,grid,floors_override,keep,notes\n"
                   "TEST,A,Alpha,,,yes,\nTEST,B,,,,no,NOT_A_BUILDING\n", encoding="utf-8")
    subprocess.run([sys.executable, str(HERE.parent / "run_pipeline.py"), "--config", str(cfg), "--steps", "07", "08"])
    B2 = gpd.read_file(out, layer="buildings")
    qa = (root / "data/footprints/qa/QA_report.md").read_text(encoding="utf-8")
    if "TEST_B" in set(B2["bldg_uid"]) or len(B2) != len(B) - 1 or "`B`" not in qa.split("Dropped by lookup")[-1] \
            or B2.loc[B2["bldg_no"] == "A", "bldg_name"].tolist() != ["Alpha"]:
        fails.append(f"lookup keep=no: {len(B2)} rows (want {len(B) - 1}), names {B2.loc[B2['bldg_no'] == 'A', 'bldg_name'].tolist()}")
    lkp.unlink()
    # geometry_preference reference: B (extended; IoU ~0.68 with its old MS shape) keeps the MS geometry
    set_pref("reference", drop=False)
    subprocess.run([sys.executable, str(HERE.parent / "run_pipeline.py"), "--config", str(cfg), "--steps", "06", "07", "08"])
    R3 = gpd.read_file(out, layer="buildings")
    got3 = dict(Counter(R3["status"]))
    want3 = {**{k: v for k, v in EXPECT.items() if k != "changed_per_pdf"}, "ref_geom_pdf_differs": 1,
             "ms_only_not_on_map": 1}       # D (demolished, MS only) kept with drop_ms_only_in_campus false
    if got3 != want3:
        fails.append(f"reference preference: status counts {got3} != {want3}")
    b = R3[R3["bldg_no"] == "B"]
    if len(b) != 1 or b["geom_src"].iloc[0] != "MS" or not b["anchor_ok"].iloc[0]:
        fails.append(f"reference preference: B {b[['status', 'geom_src', 'anchor_ok']].values.tolist()}")
    new = R3[R3["status"] == "new_per_pdf"]
    if not (new["pos_acc_m"] >= 3.0).all() or new["anchor_ok"].any():
        fails.append("reference preference: new_per_pdf needs pos_acc_m >= 3 and anchor_ok false")
    ms_lab = (R3["geom_src"] != "PDF") & (R3["pdf_poly_id"].fillna("") != "") & ~R3["ms_multi_code"] & ~R3["shared_geom"]
    if not (R3["anchor_ok"] == ms_lab).all():
        fails.append("reference preference: anchor_ok = MS geometry with a code, not ms_multi_code / shared_geom")
    if R3.loc[R3["status"] == "confirmed_split", "ms_multi_code"].eq(False).any():
        fails.append("reference preference: confirmed_split pieces (one MS shape, two codes) must be ms_multi_code")
    print(f"synthetic (reference): {got3}, anchors {int(R3['anchor_ok'].sum())}")
    set_pref("pdf")
else:
    fails.append(f"{out} not written")

# ---- unit checks: multi-code map shapes (one row per code, shared_geom) and the manual split
sys.path.insert(0, str(HERE.parent))
from shapely.geometry import box  # noqa: E402
from s04_pdf_georef import apply_split  # noqa: E402
from s07_attributes_export import assign_uids, explode_codes  # noqa: E402

two = gpd.GeoDataFrame({"bldg_no": ["H;J", "K", ""], "pdf_poly_id": ["p1", "p2", "p3"]},
                       geometry=[box(0, 0, 20, 10), box(30, 0, 40, 10), box(0, 30, 5, 35)], crs=8059)
E = explode_codes(two)
E["bldg_uid"] = assign_uids(E, "T")
if sorted(E["bldg_uid"]) != ["T_H", "T_J", "T_K", "T_U001"] or E["shared_geom"].tolist() != [True, True, False, False]:
    fails.append(f"explode_codes / assign_uids: {E[['bldg_uid', 'shared_geom']].values.tolist()}")
# named-only shapes: uid <cid>_N_<SLUG> from the name (not centroid order); 'A;B' names -> one row each
nm = gpd.GeoDataFrame({"bldg_no": ["", "", ""], "bldg_name_pdf": ["Hawke Building", "Jordan;Johnson", ""]},
                      geometry=[box(0, 0, 5, 5), box(10, 0, 15, 5), box(20, 0, 25, 5)], crs=8059)
N = explode_codes(nm)
N["bldg_uid"] = assign_uids(N, "T")
if sorted(N["bldg_uid"]) != ["T_N_HAWKE_BUILDING", "T_N_JOHNSON", "T_N_JORDAN", "T_U001"] \
        or N["shared_geom"].tolist() != [False, True, True, False]:
    fails.append(f"named-only uids: {N[['bldg_uid', 'shared_geom']].values.tolist()}")
S = gpd.GeoDataFrame({"bldg_no": ["h", "J"]}, geometry=[box(-1, -1, 12, 11), box(12, -1, 21, 11)], crs=8059)
P = apply_split(two, S, "T")
pc = {r.bldg_no: round(r.geometry.area) for r in P.itertuples()}
if pc != {"H": 120, "J": 80, "K": 100, "": 25}:
    fails.append(f"apply_split: {pc}")

# ---- unit check: ArcGIS Pro GCPs (page.png.aux.xml), CRS from WKID, and gcp_crs_override
from s04_pdf_georef import read_aux_xml  # noqa: E402
ax = root / "aux_test.png.aux.xml"
ax.write_text('<PAMDataset><Metadata domain="xml:ESRI" format="xml"><GeodataXform xmlns:typens="x">'
              '<SpatialReference><WKID>7854</WKID></SpatialReference>'
              '<SourceGCPs><Double>10</Double><Double>-20</Double><Double>30</Double><Double>-40</Double></SourceGCPs>'
              '<TargetGCPs><Double>282000</Double><Double>6146000</Double><Double>282100</Double><Double>6146100</Double>'
              '</TargetGCPs></GeodataXform></Metadata></PAMDataset>', encoding="utf-8")
s_, d_ = read_aux_xml(ax, "EPSG:7854")
s2_, d2_ = read_aux_xml(ax, "EPSG:7854", "EPSG:7853")
if s_.tolist() != [[10, -20], [30, -40]] or d_.round(3).tolist() != [[282000, 6146000], [282100, 6146100]] \
        or abs(d2_[0, 0] - 282000) < 1e5:
    fails.append(f"read_aux_xml: {s_.tolist()} {d_.round(1).tolist()} override {d2_.round(0).tolist()}")
for f in fails:
    print("FAIL", f)
print("synthetic:", "passed" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
