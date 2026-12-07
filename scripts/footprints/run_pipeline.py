"""Run pipeline steps in order:  python run_pipeline.py --steps 01 02 03 04 01 05 06 07 08 [--campus MAWSON_LAKES]

Step 05 = OSM building:levels (s05_osm_levels.py). The 3D city model reader (s05_citymodel.py) is step
05c and is set aside in Phase 2 (ACC model: mesh-only formats, no storeys, ~2013, CBD only).

Typical first pass:
  python run_pipeline.py --steps 00                 # inventory -> fill config.yaml (pdfs, colours, CRS)
  python run_pipeline.py --steps 01 02 03           # AOI, MS download, PDF extraction
  (human) QGIS Georeferencer -> _work/pdf/<stem>/page.png.points
  python run_pipeline.py --steps 04 05 06 07 08
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STEPS = {"00": "s00_inventory.py", "01": "s01_aoi.py", "02": "s02_ms_footprints.py", "03": "s03_pdf_extract.py",
         "04": "s04_pdf_georef.py", "05": "s05_osm_levels.py", "05c": "s05_citymodel.py", "06": "s06_conflate.py",
         "07": "s07_attributes_export.py", "08": "s08_qa.py"}

ap = argparse.ArgumentParser()
ap.add_argument("--steps", nargs="+", default=["01", "02", "03", "04", "05", "06", "07", "08"])
ap.add_argument("--config", default=str(HERE / "config.yaml"))
ap.add_argument("--campus", nargs="*")
a = ap.parse_args()
for s in a.steps:
    cmd = [sys.executable, str(HERE / STEPS[s]), "--config", a.config] + (["--campus", *a.campus] if a.campus else [])
    print(f"\n=== step {s}: {' '.join(cmd[1:])}")
    if subprocess.call(cmd) != 0:
        sys.exit(f"step {s} failed")
