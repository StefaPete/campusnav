# AU campus building footprints (campus map PDF + MS footprints + 3D city model)

Builds a **building footprint GeoPackage per Adelaide University campus**. Each one covers every
building inside the campus AOI plus every building in a **100 m buffer** around it. The attributes
are **campus, building no., building name and number of floors**.
Where the sources disagree, the **campus map PDF wins**: it is treated as the current state.

Location in repo: `scripts/footprints/` (config: `config.yaml` here). Inputs `data/campusMap_PDF/` and
`data/3dCityModel/` and everything under `gis/footprints/_work/` (MS tiles, renders, crops) are
git-ignored, as are the footprint GeoPackages and PNGs in `gis/footprints/`. The only web file is
`data/campus_buildings.geojson` (not committed until the map owner agrees; see PLAN.md Phase 2).
Plan, gates and acceptance criteria: PLAN.md "Phase 2 - Campus footprints"; rules: AGENTS.md.

**Changes for campusnav (Phase 2):** map frames (`clip_pt`, `exclude_pt`, `frames` = panels/insets,
each its own stem + GCPs), `au_building` from the fill colour (`au_fills`), codes read visually from
`crops/` into `codes_visual.csv` (the AU maps draw codes and legend as outlines, not text), label
cross-check `qa/<ID>_label_check.md`, OSM `building:levels` as step 05 (`s05_osm_levels.py`), the 3D
city model reader moved to step 05c and set aside, non-zero exit codes on missing inputs, and the web
export `paths.web_geojson`. Test: `python tests/run_synthetic.py`.
Downstream (PLAN.md): AOIs are delivered first for DEM downloads (`aoi_dem` = buffer + 200 m, no holes;
`AOI/AU_campuses_AOI_wgs84.geojson`; `AOI/AOI_report.md` incl. a completeness check once a campus is
georeferenced). For georeferencing the detailed floor plans s07 adds `bldg_uid`, `shared_geom` (one row
per code of a multi-code map shape; split with `manual/<ID>_split_manual.gpkg`, applied in s04),
`pos_acc_m`, `anchor_ok`, and `<ID>_buildings_mga.gpkg` in the campus MGA zone (`crs_out`).
**Floors from this pipeline are provisional**: the detailed plans override them (`floors_src = plans`).
**`pos_acc_m` is relative to the imagery / MS frame.** The P benchmark (Mawson Lakes, Gate 3) found
the frame about 2 m from the P pilot data: the MS P footprint lies 1.9 m SW of the pilot outline.
Roof lean in the imagery can also shift tall buildings further than low ones, so the value may
understate the error for tall buildings. The footprints are the reference for Phase 3, and the
pilot is re-anchored to them; `lean_check.py` tests for lean before the plans are fitted.
Lookup column `keep`: empty or `yes` keeps the row, `no` drops it in s07 (e.g. NOT_A_BUILDING). Dropped
rows go to layer `qa_dropped` and are listed in `QA_report.md`.

**Labels.** `codes_visual.csv` has the columns `pdf_poly_id, code, name, confidence, note, px, py`.
Rows are matched to polygons by `px/py` (from `crops/index.csv`), else by `pdf_poly_id`.
- `code` is the map code. Several codes on one map shape are written `A;B` (shared_geom; Phase 3 splits them).
- `name` is filled only for **named-only** buildings, which have a name on the map but no code (mainly
  City East). Several names on one shape are written `Name1;Name2` and handled like `A;B`.
- `confidence` is high, medium or low. Medium and low reads are listed in `qa/<ID>_label_check.md`.
- In the lookup draft a named-only building has its name in `bldg_name` and an empty `bldg_no`.

`bldg_uid` takes one of three forms:
- `<ID>_<code>` for coded buildings;
- `<ID>_N_<SLUG OF NAME>` for named-only buildings (e.g. `CITY_EAST_N_BARR_SMITH_LIBRARY`); this is
  stable because it does not depend on centroid order;
- `<ID>_U<nnn>` for grey unlabelled buildings, numbered north to south.

**`bldg_no` is provisional.** It is aligned with the floor-plan building identifiers in Phase 3.
Lookup rows marked `PENDING:` in `notes` need a human decision: codes that differ between the map
glyph and the legend, or codes that are not in the legend. Unknown names stay blank (`keep = yes`,
note "name unknown – from floor plans/OSM later"); `name_osm_suggestion` holds the name of the
best-overlapping named OSM building, if any (a hint only, never copied into `bldg_name`).
**The lookup CSVs are not in git**: codes and names read from the campus maps are campus-map content,
blocked until the map owner agrees (`.gitignore`). They are backed up outside git (Box).
`legend_regex` is off (`'^$'`): the legends are outlined glyphs, and the regex matched map text such as
"60 Light Square". Roseworthy's dark-grey numbered buildings (`#5d5c7a`) are added through
`pdf_overrides.building_fills`.

---------------------------------------------------------------------------------------------------
## 1. Task and data

| Source | Role | Strength | Weakness |
|---|---|---|---|
| Campus map PDFs (`data/campusMap_PDF`) | **Authority**: which buildings exist now, their shape, building no. and name | current; official codes and names | not georeferenced (usually); may be schematic or generalised; often vector, sometimes flattened |
| MS GlobalMLBuildingFootprints | **Geometric reference**: accurate outlines; height estimate | positionally good; covers the buffer zone | imagery 2014–2024 (outdated in places); merges or splits buildings; no names |
| 3D city model (`data/3dCityModel`) | **Floors and height** (storeys attribute or height); optional geometric reference | measured heights; maybe `storeysAboveGround` | coverage probably CBD only (City East and West); format to be checked |
| OSM `amenity=university` | **Campus AOI** default | quick | old UoA/UniSA names; extent needs checking |

Campuses (8 AOIs): City East (North Terrace), City West, Mawson Lakes, Magill, Waite,
Roseworthy, Mount Gambier, Whyalla. The `center` values in `config.yaml` are approximate and are
only used to search.

Work CRS: **GDA2020 / SA Lambert, EPSG:8059**. It is metric and valid state-wide (Whyalla sits in MGA zone 53, the rest in zone 54).

---------------------------------------------------------------------------------------------------
## 2. Conceptual workflow

```
            ┌────────────┐   ┌──────────────┐   ┌─────────────────┐
 00 inventory│ PDFs, 3D   │   │ OSM / manual │   │ MS link table   │
            └─────┬──────┘   └──────┬───────┘   └────────┬────────┘
                  │          01 AOI │ AOI_boundary.gpkg   │ 02 tiles ∩ AOI+buffer
 03 PDF extract   ▼                 ▼                     ▼
  vector paths → polygons      AOI / buffer / ring     MS footprints (+height)
  text → codes, names, legend         │                     │
                  │ (pixel space)      │                     │
 04 georef  GCPs (QGIS) → affine/TPS ──┼──── ICP refine ◄────┤
                  ▼                    │                     │
           PDF buildings (EPSG:8059)   │      05 3D model → footprint, height, storeys
                  └──────── 06 CONFLATE (PDF authoritative) ─┘
                                     ▼
                07 attributes: campus, bldg_no, bldg_name, floors (+src)
                                     ▼
            <CAMPUS>_buildings.gpkg · AU_campus_buildings.gpkg/.geojson · 08 QA maps
```

**Step 00, inventory (run first).** Classifies each PDF page: vector, raster or GeoPDF. It also
reports fill-colour histograms, candidate building codes, OCG layers, and which campus each file
probably belongs to. For the 3D model it reports formats, CRS hints and height/storey fields. This
decides the PDF mode, colours, label regex and city-model reader settings.

**Step 01, AOI.** One `AOI/<ID>_AOI_boundary.gpkg` per campus, with layers `aoi_boundary`,
`aoi_buffer` (+100 m) and `aoi_ring`. The source is picked in this order:
1. a hand-edited `<ID>_AOI_boundary_manual.gpkg` (not in git: partly derived from the campus maps,
   blocked like the lookups; backed up outside git (Box));
2. OSM polygons, filtered by name;
3. the hull of the georeferenced PDF buildings.

Also writes `AU_campuses_AOI_boundary.gpkg` and `AU_campuses_AOI_wgs84.geojson`. These are always
rebuilt from **every** `<ID>_AOI_boundary.gpkg` present, also when run with `--campus` or after one
campus fails. `AOI_report.md` lists campuses without an AOI and the reason.

**Step 02, MS footprints.** Reads `dataset-links.csv`. Downloads only the level-9 quadkey tiles that
intersect each campus, caches them, clips and reprojects. Keeps `height` and `confidence` (−1 means
none).

**Step 03, PDF extraction.** Works in *PDF pixel space*: the page rendered at 200 dpi with y negated.
This is the same frame QGIS Georeferencer uses, so its GCP file applies directly.
- Vector mode: paths become polygons (Bézier curves flattened, even-odd holes). Buildings are picked
  by fill colour. With `auto`, the colours that contain the building-code labels are chosen.
- Overlapping pieces are merged, but buildings that only touch stay separate. Unlabelled annexes
  join their labelled neighbour.
- Code labels are matched to polygons. Names come from the legend/index, else from text inside the
  polygon.
- Fallbacks: `stroke` mode (outline-only maps) and `raster` mode (scanned maps, colour threshold,
  label holes removed).
- Writes a draft lookup table per campus: `lookup/<ID>_building_lookup_draft.csv`.
- Building shapes are clipped to the frame box, because some map shapes run past the map frame.
- `page.png` is written only when the render changes. If the render differs while the frame
  already has GCPs, s03 stops: the GCPs refer to the old pixels.

**Step 04, georeferencing (one human step).** If the PDF is a GeoPDF, georeferencing is automatic.
Otherwise:
1. Open `_work/pdf/<stem>/page.png` in QGIS Georeferencer.
2. Pick at least 6 well-spread building corners against an aerial basemap or the MS layer.
3. Save the `.points` file with its default name.

ArcGIS Pro works too. Use Georeference on `page.png`, a 1st-order polynomial and the same kind of
GCPs, then Save. ArcGIS writes `page.png.aux.xml` next to the image. Step 04 reads its
SourceGCPs/TargetGCPs (pixel convention col, −row, as in QGIS) and takes the target CRS from WKID/WKT.
Source order: GeoPDF > `.points` > `.aux.xml` > `gcps.csv`.
- Target CRS for new maps: the map's MGA zone, **EPSG:7854** (Whyalla **EPSG:7853**).
- Check that the map has no datum transformation hidden between the basemap and the map CRS. If the
  targets were picked on imagery in a GDA94 map with a null transformation, the coordinates are
  GDA2020-like but labelled GDA94.
- Fix such a mislabel in config with `georef.gcp_crs_override: {<stem>: EPSG:...}`. Mawson Lakes uses
  EPSG:9473 (GDA2020 Albers) for its GDA94 Albers targets.

The script fits a similarity, affine or **TPS** transform (TPS is for schematic maps). It then
refines the fit by matching PDF centroids to MS centroids (ICP, worst 20 % trimmed), and reports
RMSE and leave-one-out RMSE.
- **Affine or TPS.** s04 logs the LOO RMSE of affine and of TPS (TPS needs ≥ 6 GCPs) and stores
  `loo_affine_m`, `loo_tps_m` and `tps_suggested` in the report. Use TPS only if affine LOO is above
  `max_rmse_m` (4 m) *and* TPS LOO is below `tps_better_frac` (0.75) × affine LOO. Then set
  `pdf_overrides.<pdf>.transform: tps` for that frame. Mount Gambier is decided on its GCPs.
- **TPS with ICP.** ICP refines the affine part, and a thin-plate correction through the GCPs is
  added on top, so the ICP alignment is kept. Judge TPS on the independent median of the same
  buildings, not on LOO alone. City East uses TPS: on the same 10 buildings the independent median is
  3.66 m with affine and 2.36 m with TPS, while LOO is about 20 m either way.
- **Datum check** (log and report `datum_check`): the GCP targets are read as labelled and as the
  other GDA datum (`georef.datum_alt`, e.g. EPSG:3577 ↔ 9473, the null-transformation reading). For
  each reading, an affine fit before ICP gives the median MS − PDF offset of the navy buildings. Set
  `gcp_crs_override` only if the alternative reading clearly reduces the offset (Mawson: 1.39 → 0.39 m).
- **GCP minimum per frame** (warning, not an error): `min_gcp` (4) where ICP has MS matches, and
  `min_gcp_sparse` (6) where ICP has fewer than `sparse_ms_matches` (15) matches. Frames expected
  to be sparse: the City East NWC inset, Whyalla campus and village, Mount Gambier.

**Step 05, 3D city model.** Readers for CityGML, CityJSON, OGR vectors (including multipatch) and
meshes (OBJ/glTF/PLY…). Each gives a footprint, `storeys` (from `storeysAboveGround` or similar),
`height_m` (`measuredHeight` or zmax−zmin) and the model's coverage area.

**Step 06, conflation (the core rule set).** Overlap graph PDF↔reference, evaluated per connected
component:

| Case | Result | `status` |
|---|---|---|
| shapes agree (IoU ≥ 0.70 and Hausdorff ≤ max(3 m, 2·RMSE)) | reference geometry: more accurate, and confirmed current by the PDF | `confirmed` |
| 1 PDF ↔ n reference, agree | union of the reference parts | `confirmed_merged` |
| n PDF ↔ 1 reference, agree | reference split along the PDF buildings | `confirmed_split` |
| shapes differ (extension, part demolition, rebuild) | **PDF geometry** | `changed_per_pdf` |
| PDF only | **PDF geometry** (new building) | `new_per_pdf` |
| reference only, inside campus authority area | **dropped** (demolished or not on the map), kept in layer `qa_removed`; with `drop_ms_only_in_campus: false` (default since 2026-12-07) **kept** | `removed_not_on_pdf` / `ms_only_not_on_map` |
| reference only, in the buffer or outside the PDF's coverage | reference geometry | `ref_only` |

**`conflate.geometry_preference: reference` (default since 2026-12-07)** changes how overlapping shapes
are handled. The maps are not to scale, and the floor plans (Phase 3) give the exact shapes.
- If the shapes differ but IoU ≥ `ref_min_iou` (0.3), the footprint keeps the **MS geometry** with
  the PDF code/name, status `ref_geom_pdf_differs`. This is a flag only, not a change.
- When several labelled map buildings fall on the same MS shapes, each gets its own row with that
  MS geometry, and `ms_multi_code` is true.
- PDF geometry stays only for `new_per_pdf`, and for `changed_per_pdf` where IoU < 0.3.

`geometry_preference: pdf` keeps the table above unchanged (the Gate 3 rule set).

s06 also writes `_work/conflate/<ID>_georef_check.json`, the **independent check** per frame:
confirmed / confirmed_merged footprints with one PDF polygon (split pieces excluded). It holds the
median centroid distance between the PDF polygon (after ICP) and its MS footprint, and the median
dx/dy, which is the systematic offset. Rows carry `frame` and `georef_indep_m`.

The authority area is the AOI ∩ the hull of the PDF buildings. This stops the rule from deleting
buildings in parts of the campus the map doesn't show (e.g. Roseworthy farmland). A building is
kept if at least 25 % of it lies in AOI+buffer, and `zone` is `campus` or `buffer`.
With `reference: citymodel_then_ms`, the 3D-model footprints are used ahead of MS wherever the
model has coverage (CBD).
With `reference: osm_then_ms` (default since 2026-12-07), OSM buildings (step 05, layer
`osm_buildings` of `_work/osm/<ID>_osm_levels.gpkg`: building=* within aoi_dem, with osm_id, name,
building:levels) are the reference wherever OSM maps individual buildings; an MS footprint is added
only where OSM covers less than `osm_cover_frac` (0.5) of it. `ref_ids` then read `OSM:way/<id>` or
the MS id; the s06 log gives the OSM / MS counts per campus. OSM is ODbL: attribute
"© OpenStreetMap contributors".

**Step 07, attributes and export.**
- `bldg_no`: PDF code(s).
- `bldg_name`: the checked lookup CSV (legend names), then the PDF map text, then the name of the
  best-overlapping named OSM building (OSM only fills blanks; the campus map wins). A differing OSM
  name (or the lookup's `name_alt`) goes to `name_alt`. `name_src` says which: the lookup's own
  `name_src` column if set (`pdf`, `osm`, `inferred`), else `lookup`; `pdf`; `osm`; empty if no name.
  `confidence` comes from the lookup (e.g. `low` for inferred assignments).
- Legend rows without a map polygon (e.g. the City East NWC inset) can name an OSM building in the
  lookup column `osm_id`: step 05 fetches it (layer `osm_lookup`) and step 07 adds it with zone
  `inset`, status `osm_per_lookup` and `anchor_ok` false.
- Campuses with `excluded: <reason>` in config.yaml (Whyalla, Mount Gambier: out of scope for the app)
  are skipped unless named with `--campus`; QA_report.md lists them as excluded, without open questions.
- `floors`: lookup override, then OSM `building:levels` (step 05, best overlap), then 3D `storeys`,
  then round(3D height ÷ 3.8 m), then round(MS height ÷ 3.8 m). `floors_src` records which one was
  used (`lookup_override`, `osm_levels`, `citymodel_storeys`, `est_citymodel_height`, `est_ms_height`,
  `est_osm_height`).
- `au_building`: true for navy (university) map buildings, false for grey ones, null if not on the map.
- `height_m` and `height_src`: 3D model, else the reference height from s06 — an OSM `height` tag (`osm`)
  or an MS estimate (`ms_estimate`). With `osm_then_ms`, an OSM footprint without a height tag gets the
  area-weighted mean of the overlapping MS heights > 0 if they cover ≥ `conflate.osm_ms_height_min_overlap`
  (0.3) of it; before this, OSM footprints lost the MS height of the footprint they replaced.
- `osm_name`: raw name of the best-overlapping named OSM building (kept also when the row's name
  differs); the public app file uses only this name.

Output: per campus `<ID>_buildings.gpkg` with layers `buildings`, `aoi_boundary`, `aoi_buffer`,
`qa_removed` and `qa_pdf_georef`, plus `AU_campus_buildings.gpkg` and a WGS84 GeoJSON for
MapLibre `fill-extrusion`.

**Step 08, QA.** An overlay map per campus (MS, PDF outline, final footprints by status, removed,
AOI and buffer) and `qa/QA_report.md`. The report always covers **all** campuses (maps are redrawn
only for the `--campus` selection; campuses without output say so). Review every feature with status
`changed_per_pdf`, `new_per_pdf`, `removed_not_on_pdf` or `ms_only_not_on_map` (listed with lat/lon).
"Anchor gaps" lists the campus-zone university buildings that are not anchor_ok, with one reason each
(first that applies: PDF-only, low IoU, multi-building shape, no code, other) and whether floor plans
are likely (named, not shed-like, >= 200 m²), unlikely or unknown (no name); see PLAN.md Phase 3.

**AOI drafts (`aoi_draft.py`).** `python aoi_draft.py --campus CITY_EAST CITY_WEST MAGILL` writes
`AOI/<ID>_AOI_boundary_manual_DRAFT.gpkg` = union(OSM AOI polygon if the current AOI source is osm,
concave hull (ratio 0.3) of the georeferenced navy map buildings + 15 m). Grey buildings and
low-confidence uncoded navy shapes are not used. It also logs the draft aoi_dem area without DEM
coverage (`paths.dem_dir`) and the campus buildings in it. A draft is never used by s01: check it
in QGIS and rename it to `<ID>_AOI_boundary_manual.gpkg`, then re-run step 01.

### Output attributes (layer `buildings`)
`campus_id, campus, bldg_no, bldg_name, au_building, floors, floors_src, height_m, height_src, zone (campus|buffer),
status, geom_src (MS|CITYMODEL|PDF|MS_split), match_iou, hausdorff_m, ms_conf, georef_rmse_m, area_m2,
pdf_poly_id, ref_ids, cm_obj_id, osm_id`

---------------------------------------------------------------------------------------------------
## 3. Run

```bash
# conda env from the repo-root environment.yml (same env as build_data.py)
cd scripts/footprints
python run_pipeline.py --steps 00            # read gis/footprints/_work/inventory/inventory.md
#  -> edit config.yaml: campuses[].pdfs, pdf_overrides (frames/colours), transform
python run_pipeline.py --steps 01 02 03      # check AOIs in QGIS; check _work/pdf/<stem>/fill_colours.png
#  -> codes: read _work/pdf/<stem>/crops/sheet_*.png into codes_visual.csv, legend into the lookup draft; re-run 03
#  -> HUMAN: QGIS Georeferencer GCPs per PDF page / frame -> _work/pdf/<stem>/page.png.points
python run_pipeline.py --steps 04 05 06 07 08
#  -> review qa/*.png; copy lookup/<ID>_building_lookup_draft.csv to <ID>_building_lookup.csv, fix names/floors
python run_pipeline.py --steps 07 08         # re-export with the checked lookup
```
Use `--campus MAWSON_LAKES` to run one campus (Mawson Lakes is the best pilot: the P Building
data is already known).

## 4. Known limits and decisions
- **Georeferencing is the main source of error.** Schematic or oblique maps need `transform: tps`
  and more GCPs. Check `loo_rmse_m`; anything above about 4 m produces false `changed_per_pdf`.
- Campus maps often leave out small sheds and plant rooms. With `drop_ms_only_in_campus: true` they
  are removed (but listed in `qa_removed`). Set `keep_ms_only_min_area_m2: 60` to keep small ones,
  flagged.
- Floors estimated from height assume 3.8 m floor-to-floor. Labs and lecture theatres break that,
  so use the lookup `floors_override` column for known buildings.
- The derived dataset contains MS data (**ODbL**). Attribute "Microsoft Building Footprints (ODbL)"
  and OSM in the public campusnav app.
- `tests/make_synthetic.py` builds a synthetic campus that exercises every conflation case.
