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

HERE = Path(__file__).resolve().parent
root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "campusnav_fp_test"
cfg = root / "config_test.yaml"
EXPECT = {"confirmed": 9, "confirmed_split": 2, "changed_per_pdf": 1, "new_per_pdf": 1, "ref_only": 2}

subprocess.run([sys.executable, str(HERE / "make_synthetic.py"), str(root)], check=True)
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
    print(f"synthetic: {len(B)} buildings {got}, removed {removed}, floors {fl}")
else:
    fails.append(f"{out} not written")
for f in fails:
    print("FAIL", f)
print("synthetic:", "passed" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
