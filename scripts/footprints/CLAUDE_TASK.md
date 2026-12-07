# Claude Code task brief: AU campus building footprints

> **Superseded in campusnav** by PLAN.md "Phase 2 - Campus footprints" and AGENTS.md (kept for
> reference). Paths below are the original ones: the code is now in `scripts/footprints/`, outputs in
> `gis/footprints/`, and `data/` is NOT ignored wholesale (it is the published site).

Paste or point Claude Code (VS Code) to this file. Work in `tools/footprints/` (now `scripts/footprints/`).
Stage-gated: **stop and report at each ⛔ gate** and wait for Stefan's OK.

## Goal
For each Adelaide University campus, produce `data/footprints/<ID>_buildings.gpkg` containing:
- all buildings inside the campus AOI plus a 100 m buffer;
- attributes campus, bldg_no, bldg_name, floors;
- `AOI/<ID>_AOI_boundary.gpkg` for the campus.

The campus map PDF is authoritative over the MS footprints (see README.md §2, step 06 rules).

## Rules
- Never commit anything under `data/`. Add `data/` and `*.gpkg` to `.gitignore` if missing.
  The repo StefaPete/campusnav is public.
- Don't change the conflation rules in `s06_conflate.py` without asking. Tune thresholds in `config.yaml` only.
- Run `python tests/make_synthetic.py %TEMP%\fp_test` and the pipeline on `config_test.yaml` after any code change.

## Stages
1. **Env and smoke test.** Create the conda env from `environment.yml`, then run the synthetic test
   (steps 03–08 on `config_test.yaml`). The expected result is 15 buildings: confirmed 9,
   confirmed_split 2, changed_per_pdf 1, new_per_pdf 1, ref_only 2, with 1 removed.
2. **Inventory.** Run `python run_pipeline.py --steps 00`. Summarise `_work/inventory/inventory.md`:
   - per PDF: vector, raster or GeoPDF; likely campus; whether building codes are visible; legend present?
   - 3D model: format, CRS, coverage, storeys/height fields; whether a reader in s05 fits or needs adapting.

   ⛔ **Gate 1**: propose the `config.yaml` edits (campuses[].pdfs, pdf_overrides, citymodel.crs, mesh settings).
3. **AOI + MS + PDF extraction.** Run `--steps 01 02 03`.
   - Report the AOI source and area per campus, and list OSM names used.
   - Open each `_work/pdf/<stem>/fill_colours.png` and `page.png` (Read tool). Confirm the
     building fill colours and code regex, then fix `pdf_overrides` and re-run 03.

   ⛔ **Gate 2**: Stefan checks the AOIs in QGIS (may save `<ID>_AOI_boundary_manual.gpkg`), then
   creates GCPs in QGIS Georeferencer:
   - `page.png` → ≥ 6 building corners → save as `page.png.points`.
4. **Georef + 3D + conflate + export.** Run `--steps 04 05 01 06 07 08`. Report per campus:
   - georef RMSE and LOO RMSE;
   - counts by status, count removed;
   - % of campus buildings with bldg_no, name and floors.

   Read each `qa/<ID>_qa.png` and list suspicious cases, e.g. many `changed_per_pdf` with a low
   IoU (points to bad georef rather than real change).

   ⛔ **Gate 3**: Stefan reviews and edits `lookup/<ID>_building_lookup.csv`. Then re-run `--steps 07 08`.
5. Optional: add the WGS84 GeoJSON to the campusnav web app as a `fill-extrusion` layer
   (height = `floors * 3.8` or `height_m`). Add the ODbL attribution.
