# Implementation Plan - P Building navigation prototype

## Objective
A static web prototype (desktop + mobile) that finds any room in P Building
and routes room to room across 3 floors, with a step-free option and a
schematic 2.5D view. Published on GitHub Pages from a public repo.

## Inputs / outputs
In:  gis\P_Building_indoor.gpkg (185 rooms, EPSG:7854; unzipped from
     P_Building_indoor_data.zip), gis\edits.gpkg (human-reviewed doors,
     openings, entrances, stair/lift connectors)
Out: data\levels.json, data\search.json, data\rooms.geojson,
     data\walls.geojson, data\doors.geojson, data\graph.json;
     gis\qa_report.md; web app (index.html, css\, js\, vendor\);
     tests\router.test.mjs; scripts\verify.ps1, scripts\project_check.ps1

## Repo
- Repo: github.com/StefaPete/campusnav (public), MIT licence (Stefan
  Peters), branch main, GitHub Pages from the repo root of main:
  https://stefapete.github.io/campusnav/
- Add: LICENSE, README.md (purpose, data section with
  sources and Box location TODO, setup, usage, licence), .gitignore,
  environment.yml (conda-forge), config.example.yaml.

## Steps
1. Initialise: inspect environment (conda env with geopandas, Node version,
   Git), write project_check.ps1, README, LICENSE, .gitignore,
   environment.yml, config.example.yaml. Unzip the GeoPackage into gis\
   (approved). Record SHA-256 of raw inputs in gis\raw_hashes.txt.
   STOP and report.
2. Candidates: scripts\build_data.py --candidates writes doors_review
   (door clusters + open seams, status=auto) and a connectors layer from
   vertical_connectors plus proposed L2 stops to gis\edits.gpkg. Report counts per floor. STOP for QGIS review.
3. Graph + router: build_data.py builds the visibility graph per space
   (polygon shrunk 0.3 m), vertical edges from connectors (walk 1.2 m/s,
   stairs 15 s/floor, lift 30 s + 10 s/floor), web export and QA checks;
   js\router.js (A*, profiles standard and step_free); tests with fixtures:
   P1-10 -> P2-28 (standard), P1-52 -> P3-03 (standard, uses central stair),
   P1-14 -> P2-41 (step_free, uses lift), P1-10 -> P3-03 (step_free,
   expects "no step-free route").
   Known QA exception (not a failure): rooms has 185 polygons = 183 numbered
   rooms + 2 unnamed spaces (one L2, one L3); room_labels has 184 points =
   the 183 numbered rooms + P3-E02 Observation Platform, which has no
   boundary.
   edits.gpkg review: status is auto / ok / reject; use every row except
   reject. Fail the build if any doors_review row with a non-empty note is
   still status=auto. Attach each proposed L2 connector stop to the nearest
   walkable L2 space within 3 m (stair cores have no room polygon) unless its
   point was moved or room_id was filled in by hand; list every attachment
   in gis\qa_report.md.
4. Web app in one batch: map with floor rail and floor strip, room fills by
   category, tilt toggle (active-floor wall extrusion), search, tap room ->
   Go here / Start here, From/To panel, route line + step list, step-free
   switch, Use my location (outdoor blue dot, nearest entrance), ?from= /
   ?to= / ?stepfree= deep links, mobile bottom sheet.
5. Verify and deliver: verify.ps1; fix genuine failures; README run
   instructions; completion report. Commit/push/Pages only after the
   safety check and my approval.

## Acceptance criteria
- [x] Search finds all numbered rooms by number or name; selecting one
      switches floor and highlights the room.
- [x] Tapping a room on the visible floor offers Go here / Start here.
- [x] Desktop start can be set by search, map click or ?from= URL.
- [x] Routes cross floors via stairs; step-free routes use the lift between
      L1 and L2; any step-free request involving L3 shows a clear
      "no step-free route" message.
- [x] Route line shows on the active floor; floor strip marks used floors.
- [x] Tilt toggle extrudes active-floor walls; flat view still works.
- [x] Mobile (390 px wide): bottom sheet usable; Use my location shows a
      blue dot outdoors; ?from=P1-70 deep link works.
- [x] Build QA passes: every numbered room connected in the standard profile.
- [x] node --test passes; each route computes in < 50 ms.
- [x] Raw inputs unchanged (SHA-256 check in verify.ps1).
- [x] Site runs from a local static server (python -m http.server) with no
      backend; README explains build, test, serve and publish.
- [x] Public-repo safety check run with no unresolved findings before push.

## Phase 2 - Campus footprints

### Objective
For each Adelaide University campus (City East, City West, Mawson Lakes,
Magill, Waite, Roseworthy, Mount Gambier, Whyalla): building footprints of
all buildings in the campus AOI plus a 100 m buffer, with campus, bldg_no,
bldg_name, floors (+ au_building, floors_src); and one
<CAMPUS>_AOI_boundary.gpkg. The campus map PDF is authoritative where sources
disagree on what exists, and for codes and names (conflation rules:
scripts\footprints\README.md, step 06).

Scope (2026-12-07): the campus maps are not to scale, and the basemap used for
GCPs (Esri Streets) is not perfectly georeferenced either; it should align
with the MS footprints. The main purposes of this phase are:
(a) footprints are the georeferencing targets for the architectural floor
    plans (Phase 3);
(b) the PDF adds buildings missing from MS and supplies codes and names.
Exact building shapes come from the floor plans, not from the PDF. Hence
conflate.geometry_preference: reference (default): where a PDF building
overlaps MS (IoU >= 0.3 after ICP), the MS geometry is kept with the PDF
code/name (status confirmed, or ref_geom_pdf_differs as a flag only); PDF
geometry is used for PDF-only buildings (new_per_pdf; pos_acc_m = the frame's
independent median, at least 3 m). geometry_preference: pdf keeps the Gate 3
rule set. anchor_ok = MS geometry with a PDF code/name that does not span
several map buildings (ms_multi_code false) and is not shared_geom.

### Status (2026-12-08): COMPLETE
**Phase 2 is complete for the 6 app campuses** (CITY_EAST, CITY_WEST,
MAWSON_LAKES, MAGILL, WAITE, ROSEWORTHY); accepted by the user.
**WHYALLA and MOUNT_GAMBIER are excluded** (out of scope for this app;
config `excluded:`): not run by default, and their open (PENDING) lookup
rows are not part of any check or report status.
- Reference: conflate.reference osm_then_ms (OSM buildings where OSM maps
  them, else MS); reference-only buildings inside the campus are kept
  (ms_only_not_on_map). Final AOIs: manual (City East, City West, Magill,
  Waite), OSM (Mawson Lakes, Roseworthy).
- Anchor summary (campus-zone university buildings anchor_ok, osm_then_ms;
  MS only in brackets): CITY_EAST 27/55 (6), CITY_WEST 22/26 (3), MAGILL
  10/21 (10), WAITE 52/71 (53), ROSEWORTHY 40/62 (38), MAWSON_LAKES 31/38
  (26); total **182/273**. The 91 others are listed per reason in
  QA_report.md ("Anchor gaps"): multi-building shape 52, PDF-only 23, low
  IoU 11, no code 5.
- Georeferencing accepted: City East TPS; Magill as is (QA map checked);
  GCP CRS labels (3577) kept.
- Names (s07): lookup (checked legend names) > PDF map text > OSM name of the
  best-overlapping building, which only fills blanks; a differing OSM name
  goes to name_alt; name_src records the source (lookup, pdf, osm, inferred).
  Roseworthy 171 keeps its legend name (OSM name in name_alt); 172 from OSM.
  Unknown names stay blank.
- NWC inset (legend rows without a map polygon, lookup column osm_id, zone
  inset, status osm_per_lookup, anchor_ok false): NWC = OSM way/158877954
  (confirmed); Industry House = way/914354078 and Yarrabee House =
  way/915668036 inferred (name_src inferred, confidence low; verify with
  the floor plans).
- Not in git (campus-map content, backed up in Box): lookup CSVs, manual
  AOIs, footprint outputs, data\campus_buildings.geojson,
  data\campus\<ID>\buildings.geojson, data\campus_boundaries.geojson.

### Objective / downstream use
The campus footprints are the pre-step for extending the P Building pilot
into a campus-wide app. Downstream uses:
(a) campus AOIs are used outside this repo to download DEMs (layer aoi_dem,
    AU_campuses_AOI_wgs84.geojson), so AOIs are delivered first (Gate 2a);
(b) building footprints are the georeferencing target for the detailed
    building floor plans (CAD, metres; Phase 3): pos_acc_m, anchor_ok,
    bldg_uid, MGA copies;
(c) footprints become the campus-level base layer of the app (bldg_uid as
    key, data\campus_buildings.geojson).
Floors from this phase are provisional: the detailed plans override them in
Phase 3 (floors_src = plans).

### Inputs / outputs
In:  data\campusMap_PDF\*.pdf (8 maps; vector, codes and legend drawn as
     outlines, not text), MS GlobalMLBuildingFootprints (downloaded tiles,
     ODbL), OSM campus polygons and building:levels (Overpass, ODbL), human
     AOI edits, GCPs and lookup CSVs.
Out: gis\footprints\<ID>_buildings.gpkg, gis\footprints\AOI\<ID>_AOI_boundary.gpkg,
     (layers aoi_boundary, aoi_buffer, aoi_ring, aoi_dem = buffer + 200 m,
     simplified, no holes), gis\footprints\AOI\AU_campuses_AOI_wgs84.geojson
     (aoi_boundary + aoi_dem with bbox fields) and AOI_report.md,
     gis\footprints\<ID>_buildings_mga.gpkg (campus crs_out: EPSG:7854;
     Whyalla EPSG:7853), gis\footprints\AU_campus_buildings.gpkg,
     gis\footprints\lookup\, gis\footprints\qa\ (QA_report.md,
     <ID>_label_check.md; PNGs not committed); data\campus_buildings.geojson
     (EPSG:4326, ODbL; the only published file, see Constraints).
     Work CRS EPSG:8059 (state-wide).
Keys and accuracy (s07): bldg_uid = <CAMPUS_ID>_<bldg_no> (bldg_no = map
     code, upper case, as in the plans' room numbers, e.g. P -> P1-25;
     unlabelled <CAMPUS_ID>_U<nnn> by centroid order); a map shape with several
     codes (Mawson H;J, D;E) gives one row per code with shared_geom = true
     until a manual split (manual\<ID>_split_manual.gpkg, applied in s04) makes
     separate pieces (then n PDF : 1 MS -> confirmed_split); pos_acc_m = 1.5 for
     reference geometry, max(georef LOO RMSE, 2.0) for PDF geometry;
     anchor_ok = confirmed / confirmed_merged / confirmed_split with
     match_iou >= 0.8 and not shared_geom.
Not used: the 3D city model (data\3dCityModel\, s05_citymodel.py, step 05c).
     It is the ACC model: mesh-only formats (.blend/.fbx/.3ds/.x, KMZ with one
     merged SketchUp .dae), about 2013, CBD only, no storeys or building ids,
     licence unconfirmed. Set aside for Phase 2.

### Steps
1. Integrate: tools\footprints -> scripts\footprints, paths to
   gis\footprints, .gitignore, pymupdf + mercantile in environment.yml,
   AGENTS.md update; frame clipping, au_building, exit codes, OSM levels step,
   web export; synthetic test passes; s00 inventory. STOP after inventory
   (done 2026-12-07).
2a. AOIs first, all 8 campuses (s01, OSM or manual; no GCPs needed):
   aoi_dem, AU_campuses_AOI_wgs84.geojson, AOI_report.md (source, OSM
   names/ids, areas, disjoint parts, old names, City East / City West
   overlaps, Whyalla student village, City East National Wine Centre).
   STOP (Gate 2a): you check the AOIs and start the DEM download.
   After a campus is georeferenced (s04), s01 re-checks completeness: every
   university map building outside aoi_boundary is listed, and aoi_dem must
   contain all of them + 100 m, else a loud warning (DEM re-download). The
   AOI is never changed automatically; you decide via *_manual.gpkg.
2b. MS + PDF extraction (s02, s03), campus by campus starting with
   MAWSON_LAKES: frame clipping / panel frames, fill colours confirmed from
   fill_colours.png. Labels: s03 writes a crop per building polygon
   (_work\pdf\<stem>\crops\, never committed); Claude transcribes each map
   legend (code, name, grid cell) into
   gis\footprints\lookup\<ID>_building_lookup_draft.csv, reads the code
   glyph in each crop into _work\pdf\<stem>\codes_visual.csv (pdf_poly_id,
   code, confidence high/low, note), and s03 uses it as the label source.
   Cross-check in qa\<ID>_label_check.md: polygon grid cell vs legend grid
   cell, low-confidence reads, legend codes with no polygon, university
   polygons with no code. STOP (Gate 2b): you set >= 6 GCPs per map frame
   (page.png.points).
3. Georef, OSM levels, conflate, export, QA (s04, s05 OSM levels, s01, s06,
   s07, s08): report RMSE / LOO RMSE, status counts, removed, % with
   bldg_no / name / floors (by floors_src), anchor_ok count of campus-zone
   buildings, AOI completeness; read each QA map. Mawson Lakes benchmark:
   the new P footprint vs the georeferenced P Building data (EPSG:7854,
   floor_outlines L1): centroid offset (m), rotation (deg), IoU, Hausdorff,
   and whether the offset looks like roof-vs-wall (MS) or georef error.
   STOP (Gate 3): you review <ID>_building_lookup.csv (codes, names,
   floors_override), the "Open lookup questions" in QA_report.md and whether
   shared shapes (H;J, D;E) are split (one plan per code -> split); re-run
   s04 (if split), s06, s07, s08.
4. Web export and verification: data\campus_buildings.geojson built locally,
   ODbL/OSM attribution in README, LICENSE and the map; verify.ps1 and
   project_check.ps1 extended. Commit/push only after the safety check and
   my approval (and Constraints).

Floors priority (s07): lookup floors_override > OSM building:levels (best
overlap) > round(MS height / 3.8 m); floors_src names the source used.
These floors are provisional (Phase 3: floors_src = plans).

### Acceptance criteria
- [ ] Synthetic test (scripts\footprints\tests\run_synthetic.py): 15
      buildings (confirmed 9, confirmed_split 2, changed_per_pdf 1,
      new_per_pdf 1, ref_only 2), 1 removed; au_building, floors priority,
      pos_acc_m, anchor_ok, unique bldg_uid, MGA output CRS, aoi_dem,
      AOI GeoJSON, shared_geom rows and manual split checked; with
      geometry_preference reference the same run gives ref_geom_pdf_differs 1
      instead of changed_per_pdf 1, new_per_pdf pos_acc_m >= 3 m and the
      reference anchor_ok rule.
- [ ] 8 AOI GeoPackages (aoi_boundary, aoi_buffer, aoi_ring, aoi_dem), source
      recorded; AU_campuses_AOI_wgs84.geojson with bbox fields; AOIs checked
      by you at Gate 2a.
- [ ] AOI completeness after georeferencing: aoi_dem contains all university
      map buildings + 100 m for every campus (or the AOI was fixed).
- [ ] bldg_uid unique per campus; shared_geom rows resolved or accepted at
      Gate 3; <ID>_buildings_mga.gpkg in the campus MGA zone.
- [ ] pos_acc_m and anchor_ok set for every building; anchor_ok count of
      campus-zone buildings reported per campus.
- [ ] Mawson Lakes P benchmark reported (offset, rotation, IoU, Hausdorff).
- [ ] Every map frame georeferenced with LOO RMSE <= 4 m OR independent
      median (confirmed / confirmed_merged footprints vs their georeferenced
      PDF polygons, centroid distance after ICP; split pieces excluded)
      <= 1.5 m.
      Reference run (Gate 3, 2026-12-07): Mawson Lakes, ArcGIS GCPs (8,
      targets EPSG:3577 reinterpreted as EPSG:9473), affine + ICP: RMSE
      2.85 m, LOO 4.44 m, independent median 1.11 m (22 buildings;
      the Gate 3 report gave 1.14 m with the L/N split pieces and without
      G), systematic offset 0.23 m -> accepted.
- [ ] Every campus-zone building has campus and floors; every building on the
      map legend has bldg_no and bldg_name; buffer buildings may lack codes.
- [ ] au_building is true for navy (#121f47) map buildings, false for grey
      map buildings, null for reference-only footprints.
- [ ] floors_src is set for every building with floors (lookup_override,
      osm_levels or est_ms_height).
- [ ] Label check reviewed: no open grid mismatches or low-confidence reads.
- [ ] Every changed_per_pdf / new_per_pdf / removed_not_on_pdf feature listed
      in QA_report.md and reviewed (removed_not_on_pdf with lat/lon, to
      check whether the building still exists); MS footprints spanning
      several map buildings (ms_multi_code) listed.
- [ ] data\campus_buildings.geojson valid EPSG:4326, < 5 MB, required fields,
      ODbL + OSM attribution in README, LICENSE and the map.
- [ ] Raw inputs unchanged (PDF hashes in gis\raw_hashes.txt); no PDF-derived
      image, raw input or footprint gpkg committable; P Building checks pass.

### Verification
verify.ps1 adds: footprints synthetic test (run_synthetic.py, in %TEMP%);
data_check.mjs checks campus_buildings.geojson (schema, bounds, size).
project_check.ps1 adds: pymupdf/mercantile imports; campusMap_PDF,
3dCityModel, gis\footprints\_work, footprint *.gpkg / *.png and (until the
map-owner OK) data\campus_buildings.geojson not committable.

## Phase 2b - App data (multi-campus base map)
Status (2026-12-08): **complete**. Base map, terrain, contours and campuses.json
published in the repo; campus building files (ground_m) built locally only.

### Objective
The app at the repo root (no docs\ move) gets a campus switcher for the six
metropolitan / Roseworthy campuses (CITY_EAST, CITY_WEST, MAWSON_LAKES,
MAGILL, WAITE, ROSEWORTHY), a local vector base map, hillshade, contours and
a 3D terrain toggle. Everything is served from the repo (PMTiles read by
HTTP range requests); no tile service, CDN or server at runtime. The P
Building indoor pilot stays unchanged.

### Inputs / outputs
- Inputs: DEMs in data\DEM\ (read-only, gitignored; read in place via
  /vsizip/), campus regions = aoi_dem of gis\footprints\AOI\ (plus the dem
  extent of an unreviewed *_AOI_boundary_manual_DRAFT.gpkg), Protomaps daily
  build (network at build time only), go-pmtiles CLI in tools\bin\
  (gitignored).
- Build: scripts\app\build_app_data.py (+ scripts\app\config.yaml), steps
  regions, basemap, terrain, contours, campuses. Network at build time:
  Protomaps extract only.
- Outputs (published):
  - data\basemap\overview.pmtiles (Greater Adelaide incl. Roseworthy,
    z0-10), data\basemap\campus.pmtiles (campus regions + 1.5 km, z11-15),
    data\basemap\glyphs\ (Noto Sans, OFL), data\basemap\sprites\ (MIT)
  - data\terrain.pmtiles (Terrarium 512 px, z10-15, ~2 m at z15; tiles
    touching region ∩ DEM; hillshade) and data\terrain_3d.pmtiles (the same
    plus a gap-filled skirt; 3D terrain)
  - data\campus\<ID>\contours.geojson (within region ∩ DEM; ele, index)
  - data\dem_coverage.geojson (region ∩ DEM per campus: where terrain and
    contours are elevation data; the gap-filled rest is a smooth surface)
  - data\campuses.json (switcher: name, centre, bbox, DEM coverage, contour
    interval, file paths; MAWSON_LAKES pilot: ground_m of P and
    z_offset_m = ground_m(P) - 18, the pilot floor heights stay as they are)
  - vendor\pmtiles\pmtiles.js (4.5.0, IIFE build)
- Outputs (local only, gitignored until the map owner agrees):
  data\campus\<ID>\buildings.geojson (step buildings) and the lookup CSVs:
  footprints with ground_m = median DEM inside the footprint, ground_src =
  dem; partly covered: covered part used if >= 50 % of the footprint, else
  null; outside DEM: ground_m = null, ground_src = none, listed in the QA
  report.
- QA: gis\footprints\qa\app_data_report.md (region and campus area without
  DEM per campus, contour counts, file sizes, P ground).

### Steps
1. Vendor pmtiles.js; go-pmtiles in tools\bin\; glyphs and sprites.
2. Base map extracts (overview, campus).
3. Terrain: GDAL average resampling to 512 px web-mercator tiles; pixels
   outside region ∩ DEM gap-filled (raster-dem cannot be transparent:
   MapLibre decodes premultiplied pixels); MBTiles -> `pmtiles convert`.
4. Contours per campus (DEM averaged to 2 m; MAWSON_LAKES 0.5 m, WAITE 5 m,
   others 1 m; every 5th an index contour).
5. campuses.json + QA report.
6. App: campus switcher (?campus=<ID>), basemap, hillshade, contours,
   3D toggle (pitch, P walls, campus buildings fill-extrusion, terrain),
   attribution control. Missing building files are handled (base map,
   terrain and contours still load, no errors).
7. buildings.geojson + ground_m (built locally, gitignored).

### Acceptance criteria
- Terrain covers the DEM ∩ aoi_dem of every app campus; gaps are listed in
  the QA report.
- Each *.pmtiles < 50 MB (project_check exemption list); no other file
  > 5 MB.
- ui_check: every campus loads with base map, hillshade and contours; 3D
  toggle shows terrain and the fill-extrusion walls (MapLibre 6.21.0); no
  request leaves the local origin (page and workers); missing building
  files cause no errors; one screenshot per campus.
- Local dev server with Range support: scripts\serve.py (verify.ps1 uses it).

### Publication
- Base map (© OpenStreetMap contributors, ODbL; Protomaps), terrain and
  contours (Elevation: ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA))
  may be published.
- Building data derived from the campus maps (footprints, codes, names)
  stays local until the map owner agrees.

## Phase 2c - Mawson Lakes context in the P Building app
Status (2026-12-08): Stage A approved; slice 1 (base map and buildings) done;
slice 2 (P re-anchor + L1 = 0 heights) done and accepted (residual review
2026-12-08); slice 3 (views, interaction, search) done and accepted;
slice 4 (public variant and checks) done; pushed 2026-12-08 (eb51d82) and
checked live (tests/live_check.mjs, on demand, 21/21).
Added to slice 3 (2026-12-08): compact MapLibre attribution, collapsed on
load (mobile); minimum display extrusion 3 m (rendering only, data
unchanged).

Decisions (2026-12-08): P fit criterion median <= 0.5 m, RMS <= 1.0 m,
IoU >= 0.95, max / Hausdorff reported; heights from MS also for OSM
footprints (s06), default 2 floors only for the rest; s07 exports osm_name;
gis\p_anchor.json is an allowed, committable output (AGENTS.md).

### Objective
The P Building app shows its campus: base map, hillshade, optional
contours and the Mawson Lakes building footprints as extrusions, with P
switching from footprint to indoor layers. Built on the Phase 2b
multi-campus structure (campuses.json, data\campus\<ID>\) with only
MAWSON_LAKES enabled; other campuses are switched on later by config, not
code. No outdoor routing, no exploded floors, no 3D terrain at Mawson Lakes.

### Findings (Stage A)
- Indoor: rooms / walls / outline are flat fill layers per level (filter
  `level == state.level`); walls-3d extrudes the visible floor 0-3 m on
  tilt; room labels are DOM markers (zoom >= 18.6); floor rail is HTML.
  MapLibre cannot raise fill or line layers, so floors and the route stay
  drawn at ground; z only affects data and extrusions.
- Campus buildings today: flat fill (au_building colour), extrusion only on
  tilt with floors x 3.5 m; P filtered out by `bldg_no`; app layers are
  added above the basemap labels. Only 4 of 46 campus-zone buildings at
  Mawson Lakes had floors: with osm_then_ms the OSM footprints replaced the
  MS ones and their MS heights were lost (OSM height tags only at City East
  and City West). Fixed in s06 (attribute only, conflation rules unchanged):
  an OSM footprint without a height tag gets the area-weighted mean of the
  overlapping MS heights > 0 if they cover >= 30 % of it
  (conflate.osm_ms_height_min_overlap); ref_height_src osm | ms_estimate,
  floors_src est_osm_height for OSM height tags. Campus zone, height / floors
  before -> after: CITY_EAST 0/57 -> 68/73 of 78, CITY_WEST 1/50 -> 51/55
  of 57, MAWSON_LAKES 2/4 -> 31/32 of 46, MAGILL 15/17 -> 29/29 of 36,
  WAITE 19/21 -> 55/55 of 77, ROSEWORTHY 14/4 -> 126/67 of 147; statuses
  and geometry sources unchanged.
- P footprint (OSM way/80334987, osm_then_ms) vs pilot L1 outline
  (EPSG:7854): before IoU 0.885, centroid offset dx -1.18 / dy -1.52 m,
  boundary RMS 1.45 m, max 2.62 m; trimmed rigid ICP (scale 1): rotation
  +0.53 deg about the L1 centroid, translation dx -1.27 / dy -1.55 m
  (2.00 m); after IoU 0.954, median 0.40 m, RMS 0.63 m, max 1.78 m.
  The outlines differ in shape (pilot 2,485 m², OSM 2,398 m²), so the
  max residual cannot reach 0.5 m.
- A rigid transform keeps every length: graph edge costs, route seconds and
  fixture results are unchanged; only coordinates move. Fixtures, deep
  links and the location checks use room ids or levels.json bounds. No QR
  codes or fixed start coordinates exist.

### Design
1. Views by zoom (no view state): campus view below 17.5, building view
   from 17.5 (fade 17-18). Indoor layers (minzoom 17.5, done in slice 1)
   and the floor rail are shown in building view; P's extrusion fades out and other buildings fade to
   ~35 % opacity. Clicking P or "Enter building" flies to P at zoom 18.6.
   The start view stays P at building zoom (deep links, tests unchanged).
2. Layer order: basemap fills -> hillshade -> roads -> contours (toggle,
   off by default) -> campus buildings (fill-extrusion, always on; flat
   at pitch 0) -> P indoor -> route -> basemap labels -> building code
   labels -> ends / blue dot; app layers inserted before the first basemap
   symbol layer. Hillshade stays under the roads (as in Phase 2b).
3. Heights: extrude_m (build_app_data.py) = height_m (MS / OSM tag),
   else floors x 3.8 m, else 2 floors (7.6 m; extrude_src default,
   "estimated" in the popup); P = indoor top (12 m, extrude_src indoor).
   Default applies to the campus zone: CITY_EAST 5 of 78, CITY_WEST 2 of
   57, MAWSON_LAKES 14 of 46, MAGILL 7 of 36, WAITE 22 of 77, ROSEWORTHY
   22 of 147 (QA: app_data_report.md). Indoor z normalised: L1 floor = 0 at ground (z - 18), so
   levels.json z_floor 0/4/8, with z_raw_offset 18; z_offset_m in
   campuses.json is kept (AHD = ground_m + z) for hilly campuses later.
   3D terrain per campus flag (campuses.json terrain_3d: false for
   MAWSON_LAKES); the 3D toggle tilts and extrudes walls only.
4. P re-anchoring: scripts\fit_plan.py (reusable rigid fit for Phase 3:
   centroid + principal-axes start, trimmed ICP on densified outlines,
   scale 1) fits the pilot L1 outline to P's OSM footprint and writes
   gis\p_anchor.json (rotation_deg, origin, dx, dy, CRS 7854, reference
   osm id and footprint WKT, residuals before / after, enabled).
   build_data.py builds the graph in the raw frame and applies the anchor
   to every exported coordinate (graph nodes, search, rooms, walls, doors,
   outlines): point_on_surface room centres and the visibility tests are
   not rotation-invariant at float precision, so building in the moved
   frame changed 5 edges and P1-10 -> P2-28 by 0.02 s. `--no-anchor` or
   enabled false builds the raw position. Raw inputs and edits.gpkg are
   unchanged. levels.json records the applied transform.
   build_app_data.py uses it for P ground_m. The fit uses OSM geometry
   only, so p_anchor.json may be committed.
5. Campus config: campuses.json gets enabled (scripts\app\config.yaml;
   only MAWSON_LAKES true). Disabled campuses keep their files but are not
   in the switcher or ?campus=; the switcher hides with one campus.
   Before enabling another campus: its buildings_public.geojson has
   overlapping raw OSM / MS footprint pairs (CITY_EAST 7, WAITE 4,
   ROSEWORTHY 4, MAGILL 1; e.g. an OSM way inside an OSM relation, or an
   MS footprint under an OSM way) that extrude on top of each other; fix
   them first (MAWSON_LAKES: none).
6. Data variants per campus (build_app_data.py, step buildings):
   - buildings.geojson (full, local, gitignored): as now plus has_indoor,
     height_src, name_src.
   - buildings_public.geojson (committable, ODbL): geometry from OSM / MS
     only (no new_per_pdf; OSM_split pieces dissolved back to their OSM
     way; shared geometry deduplicated), OSM name only (s07 exports the raw
     best-overlap `osm_name`), floors only from osm_levels / est_ms_height,
     height_m (MS), ground_m, osm / ms id, has_indoor; no bldg_no,
     bldg_name, au_building, status or campus-map attributes.
   - has_indoor = 'P' on the footprint overlapping the pilot outline most
     (no campus-map code needed). The app loads full, else public, else
     none (state.campusData.buildings = 'full' | 'public' | 'none') and
     degrades: public shows OSM names or no label, none shows P indoor only.
7. Interaction: click a campus building -> popup: code, name, floors
   ("provisional"; "estimated" for defaults), name_src; P adds "Enter
   building". Search: rooms as now plus building codes / names of the
   enabled campus (exact code ranks first; "P" -> P Building, then rooms).
   Routing unchanged (indoor, location -> nearest P entrance).
8. No external requests; MapLibre 6.21.0 as pinned; rAF frame rate
   measured with all layers on.

### Slices (STOP after each, with verify.ps1 run)
1. (done 2026-12-08) Base and buildings: layer order, contours toggle, campus buildings as
   extrusions with code labels, campuses.json enabled / terrain_3d, P
   "indoor available" marker; ui_check for enabled campuses only (disabled
   ones tested by serving an all-enabled campuses.json via CDP Fetch).
2. (done 2026-12-08, awaiting residual review) P re-anchor + height
   normalisation: fit_plan.py, gis\p_anchor.json, build_data.py
   (--no-anchor), z normalisation, P ground_m; residual report before /
   after; gis\qa\p_anchor_review.gpkg for QGIS. STOP for residual review.
   Result: rotation +0.519 deg about the L1 centroid, dx -1.234 / dy
   -1.543 m; L1 outline vs OSM footprint before / after: median 1.45 /
   0.41 m, RMS 1.45 / 0.63 m, max 2.62 / 1.74 m, Hausdorff 2.74 /
   1.82 m, IoU 0.885 / 0.954. Max along the west wall (plan 74.6 m vs
   OSM 73.0 m long; 100 m² of plan outside the footprint, 14 m² the other
   way). Fixture routes identical (edge table unchanged); entrances now
   0.06-0.29 m from the footprint edge (raw 0.9-1.9 m). P ground 7.03 m
   AHD (unchanged), z_offset_m 7.03 (AHD = z + z_offset_m).
3. (done 2026-12-08) Views, interaction and search: zoom views, fades, rail
   visibility, popups, Enter building, building search (search.js + tests),
   compact attribution collapsed on load on phones, minimum display
   extrusion 3 m. Notes: clicking P opens its popup (code, name, 3 floors
   (indoor map), Enter building); Enter building and "P" in search fit P
   in the visible map at <= 18.6 (phones: slightly less, so P is not cut
   off); building popups use a new popup per click; flyTo uses an offset,
   not padding (padding persists and broke a later fitBounds on phones);
   walls source without tile simplification (tolerance 0: dark triangle
   artefacts below zoom ~18.5); search ties: rooms before buildings
   (exact code first).
4. (done 2026-12-08) Public variant and checks: osm_name in s07 (slice 1),
   buildings_public.geojson, load order full / public / none, data_check,
   project_check, README (ODbL attribution, published vs local), frame-rate
   check. Also: public popup = OSM name or "Building" + floors "estimated"
   + footprint source, no codes; public search = OSM names only (exact name
   ranks first); "Data & attribution" note from the (i) attribution.
   buildings_public.geojson is built from the raw OSM ways / MS footprints
   named in ref_ids (osm_buildings + osm_lookup caches), not from the
   conflated shapes: merges and splits undone, PDF-only shapes dropped,
   shared refs once. Mawson Lakes: 67 footprints (65 OSM, 2 MS), 2 PDF-only
   buildings dropped, no overlaps, 42 kB. Other campuses (disabled):
   overlapping raw OSM / MS pairs CITY_EAST 7, MAGILL 1, WAITE 4,
   ROSEWORTHY 4 (OSM ways vs relations / MS; resolve before enabling).
   Frame rate (headless SwiftShader, 1280 x 800, z 17.6, buildings + indoor
   + contours + 3D walls, rotating): ~21 fps; reported, warns below
   20 fps, never fails (decision 2026-12-08).

### Acceptance criteria
- P routes unchanged: the router fixtures plus a snapshot of seconds /
  levels / connectors of the fixtures taken before slice 2
  (tests\route_snapshot.json) match within 0.01 s (node --test).
- P fit (build_data QA, gis\qa_report.md): residual median <= 0.5 m,
  RMS <= 1.0 m, IoU >= 0.95 against the P OSM footprint (way/80334987,
  stored in gis\p_anchor.json; the same geometry as P in
  buildings_public.geojson); max and Hausdorff reported; QA fails above the
  limits; `--no-anchor` reproduces the raw positions.
- data_check: levels z_floor 0/4/8 with z_raw_offset 18; anchor recorded;
  buildings_public.geojson: allowed fields only, geom_src OSM / MS, exactly
  one has_indoor P, in the campus bbox, < 5 MB.
- ui_check, desktop and 390 px mobile: campus view at zoom 16 (buildings
  extruded, labels, P marker, rail hidden) <-> building view at 18.6
  (indoor rooms, rail, P extrusion hidden, others faded), by zoom and by
  P click / Enter building; building popup; building search; contours
  toggle; the three data modes full / public / none load without errors
  (missing files simulated with CDP Fetch; full is "not run" where the
  local file is absent); no request leaves the local origin; frame rate
  reported (warns below 20 fps in headless software rendering; never
  fails).
- project_check: buildings_public.geojson and gis\p_anchor.json
  committable; buildings.geojson and campus-map data still blocked.

## Phase 2d - All app campuses (campus selector, per-campus map limits)
Status (2026-12-08): COMPLETE - pushed (eb51d82..cc2bdbf) and checked live
(tests/live_check.mjs, all six campuses, desktop + 390 px: 34/34 passed;
pmtiles 206, only the six expected 404s, no external requests).
Stage A approved with decisions (below); slice 1 (data)
done: 16 overlapping pairs resolved (10 clipped, one of them a < 0.1 m2
sliver below the threshold; 3 dropped), all six enabled,
aoi_bbox in campuses.json, campus.pmtiles covers every z13-15 tile of the
reachable views (4.4 MiB, unchanged), terrain_3d.pmtiles WAITE only (15.3 ->
6.7 MiB). Slice 2 (app) done: js/limits.js (clamp via transformConstrain, min
zoom per campus / viewport on resize, relaxed fly restored on moveend incl.
interruption, start campus), selector in the panel, localStorage, scoped
search, From / To cleared on switch, Use my location per campus, pitch 50.
Fix: the slice 1 terrain gap-fill surface ended at the campus regions after
the 3D skirt became WAITE-only, smearing hillshade at the edge of the large
low-zoom tiles (visible at ROSEWORTHY); it now covers every tile written
(terrain 6.6 MiB, terrain_3d 7.2 MiB; rebuild byte-identical). Slice 3
(checks) done: ui_check per campus (deep link, min zoom, clamp N / E / S / W,
no coarse basemap tiles at min zoom and pitch 0 on 2560 x 1440 / 1920 x 1080 /
390 x 844 at the centre and the four edges, pitch 50 reported, selector
flights incl. ROSEWORTHY -> WAITE, remembered campus, room link precedence,
full / public / none per campus, no external requests); scripts/serve.py
listen backlog 128 (bursts of range requests were refused).

Decisions (2026-12-08): min zoom per campus and per viewport (whole campus
visible on phones), not one global value; campus switch flies with relaxed
limits (min zoom 10, clamp off), restored on arrival; max pitch 50 deg,
coarse-tile check at pitch 0 and 50 (no 3x basemap; coarse fills at 50
reported); overlap rule for the public files approved (design 7; full files
and s06 unchanged); room links open MAWSON_LAKES, a switch clears From / To;
Use my location via dem_coverage.geojson; terrain_3d WAITE only (smaller
terrain_3d.pmtiles).

### Objective
Enable CITY_EAST, CITY_WEST, MAGILL, WAITE and ROSEWORTHY next to
MAWSON_LAKES: campus selector, deep link, per-campus pan limit, per-campus
and per-viewport minimum zoom, basemap coverage of the reachable view,
overlap-free public building files. Same data modes as Mawson (full locally, public on Pages).

### Permanent design rule (also in AGENTS.md)
No navigation between campuses, now or later. Routing works only within one
campus (today only inside P at MAWSON_LAKES); search covers the selected
campus only. Switching campus is a view change; it clears From / To.

### Findings (Stage A)
- campuses.json bbox = bbox of aoi_dem (AOI + 100 m buffer + 200 m margin),
  EPSG:4326: the centre-limit box. The AOI outline (aoi_boundary) sets the
  min zoom.
- AOI outline bbox: CITY_EAST 652 x 644 m, CITY_WEST 637 x 557 m,
  MAWSON_LAKES 527 x 792 m, MAGILL 390 x 535 m, WAITE 780 x 725 m,
  ROSEWORTHY 1675 x 1135 m (largest).
- (Replaced in Phase 2g: min zoom = fit zoom in the visible area - 2.0.)
  Min zoom rule (512 px tiles, Web Mercator): zoom out until the AOI bbox
  (campuses.json aoi_bbox) fills half the width and half the height of the
  current map viewport, never further; capped where the whole bbox still
  fits (whole campus visible). Without the cap, both-axes-half makes tall
  campuses (MAWSON_LAKES, MAGILL) taller than a desktop screen and wide ones
  wider than a phone. min_zoom = min(max(log2(W/2 / w0), log2(H/2 / h0)),
  min(log2(W / w0), log2(H / h0))), w0 / h0 = bbox size in px at zoom 0.
  Recomputed on resize / orientation change.

  | campus | 2560 x 1440 | 1920 x 1080 | 390 x 844 |
  |---|---|---|---|
  | CITY_EAST | 16.94 (50 % x 87 %) | 16.53 | 15.23 (100 % x 45 %, fit) |
  | CITY_WEST | 17.00 (50 % x 78 %) | 16.58 | 15.28 (100 % x 41 %, fit) |
  | MAWSON_LAKES | 16.82 (37 % x 100 %, fit) | 16.40 | 15.05 (71 % x 50 %) |
  | MAGILL | 17.39 (40 % x 100 %, fit) | 16.97 | 15.62 (77 % x 50 %) |
  | WAITE | 16.69 (50 % x 84 %) | 16.28 | 14.98 (100 % x 44 %, fit) |
  | ROSEWORTHY | 15.61 (50 % x 62 %) | 15.20 | 13.90 (100 % x 32 %, fit) |

  Shares are bbox / viewport (width x height); 1920 x 1080 has the same
  shares as 2560 x 1440. The panel / bottom sheet covers part of the map.
- Reachable view = centre box + half the viewport at min zoom on each side;
  largest over the three viewports: 1.9-2.9 x 2.2-3.0 km, ROSEWORTHY 5.5 x
  5.3 km (phone). Today's campus extract (aoi_dem + 1500 m) misses some
  corners; union area x 1.12 (z15 tiles 132 -> 145).
- Basemap estimate: campus.pmtiles 4.4 MB -> about 5.0 MB. overview.pmtiles unchanged (0.7 MB). Same
  Protomaps build date (20261207) if still downloadable; otherwise the newest
  date for both extracts (network at build time, Phase 2 approved).
- MapLibre 6.21 (vendored) has the transformConstrain(lngLat, zoom) map option
  and setTransformConstrain: the clamp runs inside the camera for every
  gesture, ease and fly, so no snap-back after a move event.
- maxBounds keeps the whole viewport inside the bounds. A small campus at min
  zoom would then hit the bounds at once (or be forced to zoom in); with the
  bounds = centre box + half viewport it depends on zoom and screen size.
  Not the same behaviour, so not used.
- Overlapping pairs in the public files (intersection > 0.5 m2), 16 in total:
  - OSM vs MS (8): WAITE_MS00202 (6502 m2) covers 4 OSM buildings (30-94 % of
    each); MAGILL_MS00136 vs an OSM way (55 % of the smaller); CITY_EAST_MS00023
    (9 %); ROSEWORTHY MS00113 (50 %), MS00140 (38 %), MS00100 vs two OSM ways
    (32 %, 10 %).
  - OSM vs OSM (8, all CITY_EAST): two duplicates (100 % of the smaller: way
    1292752686 = 678979212; 1006497242 inside 250742045), one 88 % nested
    pair (967875323 / 967875324), four slivers 1.7-22.6 m2 (<= 1 %).
- Location test needs a campus outline in the web data: campus_boundaries
  is blocked (campus-map derived). dem_coverage.geojson (published) holds
  aoi_dem ∩ DEM per campus; WAITE 98.7 % / MAGILL 99.9 % covered.
- terrain_3d is true for all but MAWSON_LAKES today; terrain_3d.pmtiles
  (15.3 MB) carries a skirt for all six. WAITE only: about 3-5 MB (rough).

### Design
1. Selector: the existing select#campus (hidden while one campus is
   enabled) shows all six, in the panel on desktop and in the bottom sheet at
   390 px. Start campus: ?campus=<ID> > room deep link (?from / ?to, P rooms
   = MAWSON_LAKES) > localStorage campusnav.campus (try/catch, ignored if
   unknown or disabled) > default MAWSON_LAKES. Every switch stores the ID
   and updates ?campus (removed for the default).
2. Switch: flyTo the new campus's AOI centre at its min zoom
   (prefers-reduced-motion: jumpTo). For the flight minZoom is 10 and the
   clamp is off; on arrival (moveend) the new campus's box and min zoom
   apply (the coarse overview shows only while flying). Max pitch 50 deg
   (tilt button 50). Contours,
   buildings, search index and terrain_3d swap as today; From / To and the
   route are cleared outside MAWSON_LAKES.
3. Centre clamp: transformConstrain = (lngLat, zoom) -> centre clamped to the
   active aoi_dem bbox, zoom clamped to [campus min zoom, max zoom]. A pure helper
   clampView(box, lngLat, zoom, minZoom, maxZoom) in js/limits.js (node test).
   It replaces MapLibre's default constrain, so the helper also clamps zoom
   and latitude.
4. Min zoom: campuses.json gains "aoi_bbox" per campus; js/limits.js
   minZoomFor(aoi_bbox, width, height) (rule above) sets map.setMinZoom for
   the selected campus, again on resize. Max zoom unchanged. The P start
   view (Enter building, deep links) is above it.
5. Basemap: build_app_data.py basemap region = union(aoi_dem + 1500 m,
   reachable-view box per campus, largest over the viewports in config
   basemap.view_px: 2560 x 1440, 1920 x 1080, 390 x 844), z11-15 (z10 is in
   overview.pmtiles).
6. Terrain: hillshade stays at region ∩ DEM. If its edge is harsh at min
   zoom, fade hillshade-exaggeration by zoom or draw a feathered mask ring
   (decided on screenshots, rendering only). config terrain_3d: WAITE true,
   others false; terrain_3d.pmtiles rebuilt for WAITE only (smaller).
7. Overlaps (public_buildings in build_app_data.py, not s06): priority OSM
   before MS, larger before smaller; each next footprint minus the union of
   the ones kept, dropped if less than 50 % (or < 10 m2) remains. Result:
   WAITE_MS00202 dropped (the OSM buildings stay), duplicates and the 88 %
   nested OSM way dropped, slivers and partial MS overlaps clipped. Each
   change is listed in the QA report. Full (local) files unchanged.
8. Use my location: fix outside the selected campus's aoi_dem outline
   (dem_coverage.geojson) -> message; inside another enabled campus -> message
   with a "Switch to <campus>" button (view only, no route). At MAWSON_LAKES
   the P entrance logic stays.
9. Popups, codes and labels as at Mawson: full mode locally, public mode on
   Pages; has_indoor only P, so Enter building only there.

### Slices (STOP after each, with verify.ps1 run)
1. Data: overlap fix in public_buildings + data_check (no pair > 0.5 m2);
   campuses.json min_zoom / aoi_bbox, all six enabled; basemap region
   rebuild (sizes reported); terrain_3d WAITE only (terrain step rebuild);
   AGENTS.md / PLAN.md design rule.
2. App: js/limits.js (clamp + min-zoom maths) with node tests; selector,
   start-campus precedence, localStorage, fly with relaxed limits; scoped
   search; route cleared on switch; Use my location messages; hillshade edge.
3. Checks: ui_check per campus (selector, deep link, clamp at N / S / E / W,
   min zoom enforced, no coarse tiles in view at min zoom (pitch 0 and 50),
   full / public / none modes, no external requests); screenshots per campus
   at 1920 x 1080 and 390 px.

### Acceptance criteria
- Six campuses selectable on desktop and 390 px; ?campus=<ID> opens each;
  the last campus is remembered; default MAWSON_LAKES.
- The map centre cannot leave the selected campus's aoi_dem bbox (all four
  edges, gestures); zoom cannot go below the campus / viewport min zoom.
- At min zoom (2560 x 1440, 1920 x 1080, 390 x 844; pitch 0), anywhere in
  the reachable view, every basemap tile in view comes from campus.pmtiles
  (checked by reading the archive in the page); at pitch 50 reported.
- Public files: no pair of footprints overlapping > 0.5 m2.
- Search and routing never cross campuses; rooms only at MAWSON_LAKES.
- 3D terrain only at WAITE (Phase 2e: + CITY_EAST); has_indoor only P.
- Use my location: messages outside the campus / in another enabled campus.
- verify.ps1 passes; project_check passes; no requests outside the origin.

### Known issues
- WAITE hillshade seam (2026-12-08, left for now): at the east of the reachable
  view a lighter rectangle with banding shows; its straight edges follow DEM
  tiles (source mosaic), not the gap fill (cubic-spline fill resampling tried,
  no real change, reverted). Fix option if needed later: a pre-rendered
  hillshade raster with alpha and a soft edge at dem_coverage (built by
  build_app_data.py, PMTiles raster), replacing the client-side hillshade
  layer.
- Pitch 50 at min zoom, looking outwards at the clamp edges: near the top of
  the view the detailed z15 tile is missing in some views (ui_check NOTE);
  z11+ campus tiles exist at every sampled point, so MapLibre's lower-zoom
  tiles for the distant part are still from campus.pmtiles. No 3x basemap
  (decision 2026-12-08).

## Phase 2e - City East on 3D terrain

### Status (2026-12-08): COMPLETE (pushed f45475c, checked live: live_check 39/39 incl. City East 3D on / off and the folded attribution)

### Objective
3D terrain for CITY_EAST like WAITE (terrain_3d: {WAITE, CITY_EAST}); basemap,
hillshade, contours, labels and campus buildings on the DEM when 3D is on.
CITY_WEST not enabled (17 m relief; the same switch would work: + 0.2 MiB, no
building sinks > 3 m). Exaggeration 1.0.

### Findings (Stage A)
- terrain_3d.pmtiles: 7.2 MiB (WAITE) -> 9.8 MiB (+ CITY_EAST, 148 tiles);
  stays on the < 50 MB tile exemption list.
- MapLibre 6.21 fill-extrusion on terrain: one ground elevation per feature
  (per tile piece) at its centroid (mean of all ring vertices without the
  closing one); flat roofs, no tilt; with base 0 the walls start 10 m below the
  centroid ground (fills downhill gaps < 10 m). On slopes the uphill side
  sinks by (max ground - centroid ground): up to 9.6 m at CITY_EAST (Barr
  Smith, Horace Lamb, Hetzel; North Terrace ~37.5 m vs river terrace ~28 m).
- Clamp / min zoom unchanged with terrain; labels sit on the terrain; no
  route lines at CITY_EAST; frame rate at 390 x 844 (headless, software GL)
  ~2/3 of the flat view.

### Design (decision 2026-12-08: option 2 with an absolute roof level)
- Build (buildings step, buildings.roof_ahd_campuses: [CITY_EAST]): per
  footprint with ground_m, roof_ahd = max DEM inside + displayed height
  (extrude_m, at least 3 m) and ground_ctr_m = DEM at MapLibre's centroid.
  Both DEM-derived public fields (data_check, project_check). QA report:
  uphill corrections and downhill gaps (ground_ctr_m - min DEM) >= 10 m
  (none at CITY_EAST, max 9.5 m public).
- App, only while 3D terrain is on: fill-extrusion-height = roof_ahd -
  ground_ctr_m (base 0); terrain off: heights unchanged.
- Known limit: buildings cut by tile borders get one ground per piece, so
  the roof can step slightly between pieces.

### Acceptance criteria
- CITY_EAST tilts to 3D terrain; rendered roof (terrain at the centroid +
  height) matches roof_ahd (ui_check: p50 < 0.5 m, p90 < 1.5 m).
- Terrain off: plain heights. roof_ahd only at CITY_EAST; no downhill gap
  >= 10 m. verify.ps1 passes.

## Phase 2f - Point-to-point routing and elevation profile (MAWSON_LAKES)

### Status (2026-12-08): complete, pushed (3452e97, 35684fd with fd41626) and checked live
- live_check 72/72 on GitHub Pages (2026-12-08): ?from=lat,lng -> P2-28 route
  (outside, L1, L2) with profile and hover marker, step-free lift profile,
  choose on map, right-click and long-press menus, mobile profile in the
  sheet (362 px). Screenshots gis/footprints/qa/app/live_latest/ (gitignored).
- Outdoor graph (OSM 2026-12-08): 1070 nodes, 1384 edges, 52.3 km, 3 steps
  edges, 37 bridge edges, z 3.3 - 13.0 m AHD (124 edges outside the DEM take
  z from their neighbours), 460 kB; 6 components before keeping the largest
  (99 %), 20 joining street ways. P entrance connectors 8.0, 8.8, 13.9, 11.9,
  11.6 m (none > 30 m); 5 OSM entrance nodes connected.
- graph.json and tests/route_snapshot.json unchanged; merged graph 2109
  nodes, one component. Fixtures (tests/route_snapshot_outdoor.json), e.g.
  outdoor east -> L2-P2-28 232 m via the east stairs, step-free 339 m via the
  lift (climb 4.5 m); outdoor -> L3 step-free: no route, L3 message; steps
  pair at the NW 21.6 m, step-free detour 166.5 m.
- verify.ps1 5/5 (data_check 44/44, node --test 32/32, ui_check 143/143);
  project_check 12/12. Fix along the way: fitBounds padding clamped
  including the map's current padding (MapLibre adds both; tall mobile sheet
  with the profile warned "Map cannot fit within canvas"); the entrance
  connector is drawn on the outdoor run (no gap at the door).
- Known limits: profile y from a 0.5 m DEM (3-vertex median), indoor z from
  levels.json z_floor (L3 assumed); OSM paths as mapped (no campus-map
  paths); constant 1.2 m/s, no slope penalty.

### Objective
Route between any two points at Mawson Lakes, outdoors and into P (current
re-anchored indoor data), with an elevation profile. campuses.json
outdoor_routing: true only for MAWSON_LAKES. No navigation between campuses
(permanent rule). Phase 3 later swaps the indoor graph; the outdoor network,
connectors (matched to the entrances by position) and profile stay.

### Findings (discovery 2026-12-08)
- OSM (Overpass, bbox of aoi_dem + 200 m): 1235 highway ways; 621 footway,
  219 service, 202 residential, 45 cycleway, 30 path, 5 pedestrian, 4 steps,
  4 living_street. 5 OSM entrance nodes (none on P).
- Footway / path / pedestrian / steps / service / living_street (+ cycleway
  unless foot=no): 62 km, 34 components, the largest 94 % of the nodes; with
  residential streets 97 %, 10 components.
- P entrances (5, graph.json entrances, anchored) to the nearest edge of the
  largest component: 8.0, 8.8, 13.9, 11.5, 11.4 m (all < 30 m, no blocker).
- DEM 0.5 m: along 5 m densified edges |2nd difference| p50 0.03 m, p90
  0.15 m, p99 0.7 m (kerbs, embankments); nodata outside the DEM.

### Design
- Build (build_app_data.py --steps outdoor, config outdoor:): ways above,
  access / foot = no or private dropped; residential / unclassified /
  tertiary only where they join two components; the largest component kept.
  Topology nodes at junctions and ends; each edge keeps its geometry
  densified to <= 5 m with z (DEM, AHD) per vertex, smoothed (moving median,
  3 vertices), bridges (bridge=yes) linear between their ends, nodata
  vertices interpolated. -> data/campus/MAWSON_LAKES/outdoor_graph.json
  (ODbL, published): nodes [lon, lat, z], edges [source, target, cost,
  seconds, kind] (kind walk | steps; seconds = length / 1.2 m/s, cost =
  seconds), geometry per edge, connectors (entrance position -> new node on
  the nearest edge, length; > 30 m flagged in the QA report), OSM entrance
  nodes (connected the same way).
- Router: graph.json unchanged (byte-identical, its snapshot unchanged). The
  app merges indoor + outdoor + connectors at load (outdoor level 0); steps
  edges are skipped in step-free mode (like stairs). Endpoints may be a room,
  a node or a point on an edge (virtual start / end nodes).
- Endpoints: "Choose on map" in From and To; right-click (desktop) /
  long-press (touch) menu "Route from here / to here"; GPS as before.
  Outdoors: nearest edge <= 50 m, else a message. Inside P: the room under
  the point on the active floor. Inside another building: its OSM entrance
  if mapped, else the network point nearest its footprint, note "indoor map
  not available". Deep links ?from=lat,lng / ?to=lat,lng next to room ids.
- Profile below the steps (own SVG): x distance (m), y elevation (m AHD);
  outdoor from edge z, indoor ground_m(P) + z_floor, stairs a ramp over the
  stair edge, lift a vertical step; total climb / descent; segments marked
  indoor / outdoor / stairs / lift; hover / tap moves a marker on the route;
  y range >= 5 m; hidden without a route. Walking speed constant (1.2 m/s).

### Slices (no stop between them; stop early only for a real blocker)
1. outdoor step + config flag + data_check; 2. merged router, endpoints,
fixtures + node tests; 3. app: choose on map, context menu, deep links,
outdoor route drawing and steps; 4. profile; 5. ui_check, verify, commit.

### Acceptance criteria
- Merged graph: every P entrance connected; all outdoor nodes in one
  component; step-free never uses steps or stairs.
- Fixtures: outdoor -> P room, P room -> outdoor point, outdoor -> outdoor,
  step-free variants (tests/route_snapshot_outdoor.json); indoor snapshot
  unchanged.
- Profile totals = sum of z deltas along the route.
- ui_check: choose on map, right-click / long-press, coordinate deep links,
  profile on desktop and 390 px; data_check: outdoor graph fields, size,
  connector lengths; no external requests. verify.ps1 passes.

## Phase 2g - Wider zoom-out, app title, contours only at Waite

### Status (2026-12-08): complete, pushed (fd41626) and checked live
- live_check 72/72 on GitHub Pages: title and prototype note; all six
  campuses at 1280 x 800 and 390 x 844 open whole at fit - 0.25 (P at
  Mawson Lakes), min zoom = fit - 2 (11.90 - 14.54), clamp, hillshade fade;
  Contours only at Waite; City East 3D; no coarse tiles checked locally
  (ui_check 152/152). campus.pmtiles 7,975,098 B served with Range (206).

### Min zoom: before and now
- Before (Phase 2d): computed from the WHOLE map container (side panel and
  bottom sheet included): zoom out until the AOI bbox fills half the width
  and half the height (a quarter of the screen), capped where it just
  fits: min(max(log2(W/2 / w0), log2(H/2 / h0)), log2(W / w0),
  log2(H / h0)); w0 / h0 = AOI bbox in px at zoom 0 (512 px tiles).
- Now: fit zoom = min(log2(Wv / w0), log2(Hv / h0)) over the VISIBLE map
  area Wv x Hv: desktop W - 372 px (side panel 360 px + 12 px margin) x H;
  phone (W <= 700 px) W x 0.54 H (bottom sheet at its default height,
  max-height 46vh). Min zoom = fit zoom - min_zoom_extra_levels (2.0,
  scripts/app/config.yaml -> campuses.json): the campus spans a quarter of
  the visible area along its limiting axis. A campus opens (and the
  selector flies) at fit zoom - 0.25 (whole outline in view). Same rule in
  js/limits.js (fitZoomFor / minZoomFor) and build_app_data.py
  (min_zoom_for, reachable basemap view). Centre clamp unchanged.
- Fit / min zoom (visible areas 2188 x 1440, 1548 x 1080, 908 x 800,
  390 x 456):

  | campus | 2560 x 1440 | 1920 x 1080 | 1280 x 800 | 390 x 844 | old min (2560 / 1920 / 1280 / 390) |
  |---|---|---|---|---|---|
  | CITY_EAST | 17.15 / 15.15 | 16.73 / 14.73 | 16.30 / 14.30 | 15.23 / 13.23 | 16.94 / 16.52 / 15.94 / 15.23 |
  | CITY_WEST | 17.34 / 15.34 | 16.93 / 14.93 | 16.50 / 14.50 | 15.28 / 13.28 | 17.00 / 16.58 / 16.00 / 15.28 |
  | MAWSON_LAKES | 16.82 / 14.82 | 16.40 / 14.40 | 15.97 / 13.97 | 15.16 / 13.16 | 16.82 / 16.40 / 15.97 / 15.05 |
  | MAGILL | 17.39 / 15.39 | 16.97 / 14.97 | 16.54 / 14.54 | 15.73 / 13.73 | 17.39 / 16.97 / 16.54 / 15.61 |
  | WAITE | 16.94 / 14.94 | 16.52 / 14.52 | 16.09 / 14.09 | 14.98 / 12.98 | 16.69 / 16.28 / 15.69 / 14.98 |
  | ROSEWORTHY | 16.31 / 14.31 | 15.89 / 13.89 | 15.12 / 13.12 | 13.90 / 11.90 | 15.61 / 15.20 / 14.61 / 13.90 |

- City East at its min zoom: 278 x 270 px of the 1548 x 1080 visible area
  (1920 x 1080), 206 x 200 px of 908 x 800 (1280 x 800): whole campus with
  room around it (ui_check).
- Basemap: campus.pmtiles region = campus regions + 1500 m, unioned with
  the reachable view (centre box + half the whole viewport at the min zoom,
  viewports 2560 x 1440, 1920 x 1080, 1280 x 800, 390 x 844, 844 x 390):
  City East 6.8 x 6.9 km, City West 6.0 x 6.6, Mawson Lakes 8.1 x 7.3,
  Magill 5.7 x 5.1, Waite 7.7 x 8.0, Roseworthy 14.0 x 16.0 km.
  campus.pmtiles 4.6 -> 8.0 MB (z11-15; lowest min zoom 11.90, Roseworthy
  on a phone). ui_check: no coarse overview tiles in view at the min zoom,
  pitch 0 (centre + 4 clamped edges, 2560 / 1920 / 390 px, all campuses).
- Hillshade: exaggeration interpolated from 0 at fit zoom - 1 to 0.35 at the
  fit zoom (per campus and viewport, updated with the limits), so the edge
  of the DEM coverage does not show when zoomed out. City East 3D terrain
  checked at the min zoom (1920 x 1080, centre and north edge): no holes or
  steps (terrain_3d skirt).

### Title
- Header, <title>, README: "AU Campus Navi / Adelaide University indoor
  navigation app" (the phone layout hides the header as before; the tab
  title shows the name). Data & attribution: "Prototype – not an official
  university service."

### Contours only at Waite
- config contours.interval_m: {WAITE: 5}; the contours step removes the
  other campuses' contours.geojson; campuses.json lists contours (and
  contour_interval_m) for WAITE only; the Contours button is hidden
  elsewhere (and switched off when leaving Waite). data_check, ui_check,
  live_check updated.

## Phase 2h - Point-to-point routing at City East and City West (outdoor only)

### Status (2026-12-08): complete, pushed (08ec3c3) and checked live (live_check 72/72; it has no City East / West routing checks yet)
- Built on the Windows machine (Overpass 2026-12-08T06:02 / 06:03Z, 0.5 m
  DEM); no "largest path component only" warning:
  | | CITY_EAST | CITY_WEST |
  |---|---|---|
  | path components before joining | 33 | 20 |
  | largest component share | 97 % | 97.8 % |
  | joining ways (join_extra) | 10 | 29 |
  | nodes / edges | 2291 / 3006 | 1385 / 1831 |
  | length | 85.4 km | 69.1 km |
  | steps edges | 132 | 48 |
  | OSM entrances (on the path / edge) | 181 (94 / 87) | 35 (12 / 23) |
  | buildings within 50 m of a path | 161 / 161 | 160 / 160 |
  | outdoor_graph.json | 848 kB | 614 kB |
- OSM entrance nodes <= 0.5 m from the walk network reuse the network node
  (entrances[] points at it; no zero-length entrance edge, data_check cost
  > 0 unchanged). Mawson Lakes graph, route_snapshot.json and
  route_snapshot_outdoor.json byte-identical.
- ui_check Phase 2h test points: only nodes with a walk edge (an
  entrance-only node tied two snap edges under 6-decimal URL rounding).
- verify.ps1: raw inputs, build_data + QA, data_check 54/54, node --test
  35/35, ui_check 169/169 - all passed.
- Code: routing graph per campus: routing graph per campus in js/app.js (no navigation
  between campuses, unchanged rule); js/outdoor.js outdoorGraph() for a
  campus without indoor data; config outdoor_routing + CITY_EAST, CITY_WEST;
  outdoor.join_extra (secondary / secondary_link may join path components at
  the two CBD campuses: North Terrace, Frome Road etc. have few separately
  mapped sidewalks); build warning if the kept component is < 90 % of the
  nodes (outdoor.largest_min_share; Mawson Lakes 99 %).
- Fixes along the way: an OSM building entrance edge (kind entrance, both ends
  outdoors) no longer reads "Leave P Building" in the steps (Mawson Lakes
  too); coordinate deep links with ?campus= open that campus (room links still
  open Mawson Lakes); the campus and its graph load before the deep link is
  read.
- Checked in the cloud session against STAND-IN networks (Protomaps z15 roads
  + terrain.pmtiles heights; never committed): node --test 35/35, ui_check
  160/160 (City East: choose on map, steps, profile, step-free, deep link,
  right-click, Use my location, switch back to Mawson Lakes), data_check all
  pass except the new path-coverage check (stand-in networks are fragmented:
  City East 88 / 161 buildings, City West 2 / 160). The stand-ins say nothing
  about the real OSM connectivity.
- Windows build (Overpass + 0.5 m DEM) and verify.ps1: done, see above.

### Objective
Route between any two points at City East and City West on the OSM walking
network with the elevation profile, as at Mawson Lakes, before their floor
plans are in. Phase 3 later merges each campus's indoor graphs into its
outdoor network through the entrances (as mergeGraph does for P).

### Build and check
1. python scripts\app\build_app_data.py --steps outdoor campuses
   (Overpass, cached in the work dir: CITY_EAST_osm_paths.json,
   CITY_WEST_osm_paths.json; delete to refetch).
2. Read the log / QA report: no "largest path component only" warning; if
   there is one, look at the dropped components in QGIS before changing
   join_extra (the rule only adds a joining way that touches >= 2
   components).
3. powershell -ExecutionPolicy Bypass -File scripts\verify.ps1

### Acceptance criteria
- campuses.json: outdoor_routing for CITY_EAST, CITY_WEST, MAWSON_LAKES only;
  CITY_EAST / CITY_WEST graphs: fields, size < 2 MB, z per vertex, no
  entrance connectors, >= 90 % of the campus buildings within 50 m of a path,
  one component (node test), a route across each campus standard and
  step-free.
- Mawson Lakes unchanged: route_snapshot.json and route_snapshot_outdoor.json
  equal; its graph rebuilt only if Overpass data is refetched.
- ui_check per campus (City East, City West): choose on map with the two test
  points >= 100 m apart, outdoor-only steps and profile, step-free, coordinate
  deep link, right-click, Use my location; switching campus swaps the graph
  and clears From / To. verify.ps1 passes.

## Phase 3a - City West indoor from the floor plan PDFs (first plan delivery, 2026-12-08)

Plans in data\floorplans\CW FLOORPLAN PDFS\ (read-only input, gitignored like
the campus map PDFs; never commit the PDFs or renders of them). Same target
as the P pilot: per building rooms / walls / doors per level, a routing graph
with stairs and lifts, schematic 2.5D in the app, linked to the City West
outdoor network (Phase 2h) through the building entrances.

### Slice 0 - inventory (stop point: report before any conversion)
Phase 3 checklist per PDF, plus for PDFs:
- vector or raster per page (PyMuPDF: page.get_drawings() count, text
  spans via page.get_text("dict"), embedded images); raster pages stop here
  and are reported (no OCR / tracing without a decision);
- one building per file / per page, level per page (title block text);
- scale: scale bar or dimension text vs PDF units; check one wall length
  against the footprint (Phase 2, CITY_WEST_buildings.gpkg);
- what is drawn: closed room outlines or loose lines; hatches; room number /
  name text inside rooms; door swings (arcs); stair / lift symbols;
- layers (optional content groups) if the PDF was exported from CAD.
Output gis\plans\CITY_WEST_inventory.csv (local) and a short summary.

### Slice 1 - one building, ground and first level (pilot within the pilot)
Pick the building with the cleanest vector PDF next to the City West
entrances. PDF vectors -> GeoPackage in plan units (PyMuPDF, shapely):
walls from stroked paths (by width / colour / layer, as the inventory shows),
rooms by polygonising the wall network (gaps under door swings closed),
labels from text inside rooms, doors from the swing arcs, stairs / lifts
from their symbols or labels. Then the Phase 3 rigid fit (scale from the
plan, rotation + translation to the footprint), floor heights from the plan
RLs (else storey_height_m), graph like scripts\build_data.py for P.

Rooms (decision 2026-12-08): no manual edits. Rooms are a simplified
representation; what counts is location (each room where its label is) and
topology (doors, openings, stairs, lifts). Priority: rooms students use
(tier 1); staff-only / service rooms (tier 2) need location only. Faces from
the wall ink, split at necks (neck_split); a face with several labels, or one
label and more than 1.5 x its printed area (not circulation), is cut by its
doorways (door closures extended along their line to the wall ink, <= 2.5 m
per end) and each part partitioned by scripts\plans\room_partition.py
(capacity-constrained geodesic growth from the label points to the printed
areas); the rest is unnamed circulation (K<l>-C<nn>). Labels no face holds
get a small room at the label (cupboards, riser cabinets); free floor joins
the one room it borders (or rooms already sharing a portal). Category and
tier from room_partition.room_class (the app's CATEGORY_COLOURS).
K_edits.gpkg: only rows added by hand are read (the old Voronoi split lines
are ignored; the K4-18 door point is kept).

Targets (per level, scripts\plans\kaurna_slice1.py report "Phase 3a targets"):
(a) every labelled room has one polygon holding its label point (100 %,
    fixtures aside; listed exception: K2-E03, external ramp, label outside
    the building outline);
(b) >= 95 % of the drawn internal doors join two different rooms;
(c) every tier-1 room has >= 1 door / opening and is reachable from an
    entrance, standard and step-free (exceptions listed with a reason);
(d) stairs / lifts link the right levels; no overlaps; rooms + circulation
    cover >= 95 % of the floor inside the walls (wall cavities < 0.5 m wide
    count as wall, as for portals);
(e) soft, reported only: tier-1 rooms within x0.67-1.5 of the printed area.

Status (2026-12-09, Kaurna, local outputs): (a)-(d) met.
| level | (a) | (b) | (c) | (d) covered / overlaps | (e) |
|---|---|---|---|---|---|
| L02 | 48 / 48 | 98 % of 53 | 49 / 49 | 96.0 % / 0 | 17 / 24 |
| L03 | 52 / 52 | 96 % of 52 | 48 / 48 | 99.2 % / 0 | 33 / 34 |
| L04 | 51 / 51 | 96 % of 51 | 43 / 43 | 99.2 % / 0 | 29 / 31 |
Connectors on consecutive levels (stairs L02-L04, stair_53 L03-L04, two
lifts L02-L04). Tier-2 rooms without a route (location only): K2-13C, K2-23
(doors only onto the north facade band, not linked on the sheet).
Ramp and the K2-90 entry flights digitised from the L02 sheet into
gis\plans\kaurna\K_access.gpkg (local, editable); ramp = 'ramp' edges,
sloped, foot joined to the walkway overlay. Heights: main L02 floor 37.71 m
AHD (street DEM + risers x 0.15 m at the three K2-90 flights: 37.71 / 37.83 /
37.65; DEM at the ramp top 37.48 as a check); dining wing (K2-22 ...,
reached only from K2-92) 36.76 (DEM at K2-92), its link to the foyer not
drawn; L03 / L04 + 3.8 m. Known limitation: the ramp K2-02A rises only
0.04 m (DEM at its foot 37.67 vs the floor estimate 37.71). QGIS project
gis\plans\kaurna\K_edit.qgz (scripts\plans\kaurna_qgis.py) for future
manual overrides only.

### Slice 2a - Kaurna in the City West app (local data)
Kaurna (K, slice 1 output) as a has_indoor building in the City West app.
The Kaurna files are plan-derived: they stay local and gitignored
(gis\plans\kaurna\, copied by the build to a gitignored web path) and the app
loads them as optional files, like buildings.geojson: without them (as on
Pages) City West works as in Phase 2h.
- Indoor graph merged into the City West outdoor graph at load: entrance
  connectors (K2-90 by steps, K2-92 step-free) and the walkway overlay
  (K_outdoor_overlay.json) joined to their walk edges.
- City West room search (Kaurna rooms), floor rail L02-L04, the profile
  through the ramp and the lifts, the demo note following topology_src
  (plans).
- ui_check and route fixtures for Kaurna (skipped when the local files are
  absent); verify.ps1 passes; Mawson Lakes / P unchanged.

Status (2026-12-08, local, not pushed): built. scripts\plans\kaurna_web.py (now indoor_web.py)
writes data\campus\CITY_WEST\indoor\ (gitignored); the app fetches
campus/<ID>/indoor/index.json at City East / West (404 on Pages, accepted by
ui_check and live_check) and merges with js/outdoor.js mergeIndoor (outdoor
edges split at the joins, entry with steps = step kind 'entrance_steps').
Room links with ?campus= keep that campus when the room is not a P room.
Tests: tests\indoor_merge.test.mjs (synthetic, always; Kaurna, local only),
ui_check Kaurna block; verify 5/5. Step-free route outside -> L04 through
the ramp K2-02A and a lift, ramp sloped in the profile (ui_check, tests).

Tier rule in the app (2026-12-09): tier-2 rooms drawn in the services /
storage colours and found by search only by their exact room id (js/search.js;
entries without a tier, as P, are tier 1); tier-1 rooms as before.

Routing rule (decision 2026-12-09, P and Kaurna): avoid walking through
rooms. Search cost only (edge field cost; seconds stay the walking time, so
times and distances do not change): edges inside a room cost seconds x
circulation (corridor, foyer, lobby, entry, walkway; stairs, lifts) 1,
tier-1 rooms >= 30 m2 2, tier-1 rooms < 30 m2 5, tier-2 rooms 10
(scripts\app\config.yaml routing; P: services / storage tier 2). The router
uses seconds inside the start and end rooms (graph.json edge_rooms), so only
passing through a room (in by one door, out by another) costs more; cost >=
seconds keeps the A* heuristic admissible (tests\router.test.mjs). P: no
route snapshot changed (13 fixtures, same paths and seconds); over all
17,020 P room pairs 4,920 routes change their path (median +0.0 s, max
+20.1 s); routes through small tier-1 rooms 2,022 -> 1,371, through tier-2
rooms 1,905 -> 1,778 (the rest have no other way).

### Slice 2b - other City West buildings (stop point first)
Room labels for the sheets with text as outlines (most City West sheets: no
text layer; decision 2026-12-09): pre-filled automatically from the renders,
no manual CSV check and no OCR dependency; suspicious labels are flagged by
the printed area vs the polygon area. Starts once Kaurna is complete. Then
per building as Kaurna (targets (a)-(e) above): rooms / walls / doors /
graph, has_indoor switching (Phase 3 step 8), each building's indoor graph
merged into the City West outdoor graph through its entrances (doors on the
ground-floor outline within 3 m of the outline -> nearest walk edge, as the
P connectors); search covers City West rooms; the demo note per building
(topology_src).

Publication (decision 2026-12-09, overrides the earlier local-only rule for
City West): plan-derived City West indoor app data is published (repo and
Pages); never the PDFs, renders or plan-sheet coordinates (app files are
EPSG:4326 only). Tier-2 rooms (services, storage, plant, comms, risers,
unnamed voids) are generic blocks: no room id, name or label, category only,
not searchable, not in the graph's room index (scripts\plans\indoor_web.py;
checked by scripts\project_check.ps1 via scripts\plans\check_indoor_publish.py).
The page-bottom demo note is removed everywhere (topology_src stays in the data).

Pipeline (2026-12-09): scripts\plans\build_building.py <code> runs the Kaurna
steps (kaurna_slice1.py, configured per building by the local, gitignored
gis\plans\<code>\config.yaml: sheets, scale, ground / fit level, PScript
levels). Entrances: ENTRY facades and external doors on the ground-floor
outline (steps when stair line work outside / across the outline lies within
3 m, else walk); floor z = median street DEM at the entrances + n x 3.8 m.
Short tread runs inside a floor (split levels) are 'steps' rooms (walkable,
never step-free). Listed exceptions by rule: a label outside the outline or
in its external wall band (<= 0.75 m), and a RAMP room within 1.5 m of the
outline with no door / opening (external ramp); such rooms are not offered in
search. Kaurna unchanged (K_graph.json byte-identical after the refactor).
scripts\plans\indoor_web.py exports every building in its list; the app
loads all of them (js/outdoor.js combineIndoor, the first keeps its node
indices), search covers all City West rooms, a room or footprint of another
building switches the floor rail to it.

Status per building (targets per level; (b) internal doors resolved, (d)
floor covered / overlaps; (e) soft):

| building | levels | rooms | tier 1 | (a) | (b) | (c) | (d) | status |
|---|---|---|---|---|---|---|---|---|
| K Kaurna | L02-L04 | 212 | 140 | 48/48, 52/52, 51/51 | 98 / 96 / 96 % | 49/49, 48/48, 43/43 | 96.0 / 99.2 / 99.2 % / 0 | published |
| DP David Pank | L01, L02 | 120 | 92 | 48/48, 52/52 | 98 / 100 % | 43/43, 48/48 | 98.5 / 99.5 % / 0 | published (DP1-53 RAMP: listed single (c) miss, not reachable) |
| N | L01, L02 | - | - | 14/14, 9/9 | 100 / 82 % | 0/6, 0/7 | 92.9 / 94.7 % / 0 | skipped: no entrance found (doors onto the courtyards / verandah not resolved), floor cover < 95 %, two attempts |
| L Liverpool Street Studios | L01 | 42 | 35 | 16/16 | 100 % | 35/35 | 99.3 % / 0 | published |
| LS 60 Light Square | L02 | - | - | - | - | - | - | skipped: only level 02 drawn (upper-floor tenancy reached by lifts from an undrawn ground floor): no entrance possible |
| HC Health and Medical Clinic | L01 | 76 | - | 62/62 | 100 % | 40/47 | 98.7 % / 0 | skipped: the AU footprint covers only part of the plan (784 of 1,237 m2; fit median 3.5 m, IoU 0.63); rehabilitation wing reached by an unlabelled ramp |
| CC Child Care Centre | L01 | 83 | - | 43/44 | 86 % | 15/19 | 97.5 % / 0 | skipped: the sheet outline holds yards and decks; fit IoU 0.39 (indoor-room fit 0.51, median 2.1 m), doors 86 %, two attempts |
| LB Lewis O'Brien | L01, L02 | 115 | 94 | 46/46, 50/50 | 98 / 100 % | 52/52, 42/42 | 98.6 / 98.4 % / 0 | published (L00 undercroft and L03 roof plant not used; fit on L02: 0.43 m / 0.90) |
| EH Enterprise Hub | L00-L02 | - | - | - | - | - | - | skipped: the AU footprint (1,457 m2, Lloyd Building outline) is larger than the drawn floor plates (1,082-1,104 m2); fit IoU 0.73 < 0.85 on L01 and L00 |
| PH Pridham Hall | L00-L02 | 215 | - | 41/41, 48/52, 41/41 | - | 0/41, 23/36, 0/33 | - | skipped: fit passes on L01 (0.36 m, IoU 0.97) but L00 registers 17.7 deg rotated on stair PH0-60 (no common core), printed-area match 33-42 %, no lift links L00 / L02 step-free; two attempts (fit level, ground level) |
| JS Jeffrey Smart | L01, L02, L04-L07 | 569 | 347 | 48/48, 43/43, 35/35, 42/42, 48/48, 45/45 | 100 % on all six | 75/75, 50/50, 42/42, 48/48, 49/49, 76/76 | 98.3 / 97.6 / 97.6 / 97.0 / 98.2 / 95.0 % / 0 | published (L03 plan missing: lifts / stairs run L02 -> L04; L08 plant only; fit on L02 0.42 m / IoU 0.93; L01 floor outline extended by the fitted footprint (floor_from_footprint); openings read from the plan at the open stair feet of L02 (stairs 60, 61), on L04-L07 by the stair-foot rule; JS2-LIFT1-4 labels added; exceptions JS2-U04 (no way in), JS2-U11 / U17 (landings of the tiered lobby steps), single misses JS4-U02, JS5-U01, JS6-U01 (steps, not reachable), JS7-22B SHOWER (not reachable); 6 entrances, JS1-90 Hindley St standard only (not step-free)) |

JS upper floors (L04-L07; L03 plan missing, L08 plant only): superseded, published with the rules of run 2 below. Earlier: tried, not published; JS stayed at L01-L02. Registration is good (<= 0.27 m) and the lifts / stairs bridge L02 -> L04, but (b) fails on L04 77 %, L05 93 %, L06 76 %: the female toilet cubicle partitions are drawn at 0.06 pt, the same weight as furniture and hatching, so no wall-width rule separates them (needs split lines in a QGIS edits layer); (c) fails on L04-L07: the glazed project rooms have no door drawn (sliding glass) and the stair feet are open. L05 has a text layer but no CAD layers: its line work is read by width and its labels CSV comes from the text layer. Label CSVs for L04-L07 are kept locally (gis/plans/JS) for that edit pass.

Rules run (2026-12-09, all City West buildings, build role; Kaurna unchanged):
- Entrances: a room named ENTRY / AIRLOCK / AIR LOCK / FOYER / ENTRANCE / LOBBY whose outer wall lies
  within 1.5 m of the footprint edge (segments >= 1 m) gets an entrance at its external door (a door
  closure within 1.5 m of that edge), else at the midpoint of its longest facade segment; steps / walk by
  the usual rule. Added: DP1-01 FOYER, DP1-24 LOBBY; LB1-32 FOYER; JS1-01 FOYER, JS1-01A AIR LOCK, JS1-90
  ENTRY (Hindley St, restored). K and L unchanged.
- Tiers: a named room that matches no pattern is tier 1 ('other', searchable); tier 2 only for the
  explicit storage / services / staff / outdoor patterns and unnamed rooms. Added patterns: HUB,
  TECHNOLOGY, LIBRARY DESK (amenity); COLD / COOL ROOM, COMPACTUS (storage); CLNR, UTILITY, SPRINKLER,
  TRANSFORMER, MOTOR, SERVICE, COMMUNICATION, RACK, A/V, AUDIO VISUAL, DIMMER, BMS, EWIS, MECP, MSB, SVR,
  VOID, SHAFT (services); BALCONY, TERRACE, VERANDAH, DECK, PORCH, COURTYARD, ROOF (outdoor, tier 2).
  Tier 2 -> 1: DP1-41A AIR LOCK, DP1-42 TEA ALCOVE; L1-03 SEATING AREA; LB1-09 WAITING, LB1-29 MOOT COURT;
  JS1-01A AIR LOCK, JS1-05A AIR LOCK, JS1-07 CAREER SHOP, JS1-13A FORUM, JS2-03 SPECIAL COLLECTION,
  JS2-03A READING, JS2-10 TECHNOLOGY HUB, JS2-11B WAITING, JS2-22 MULTI ACCESS SUITE. One K tier-2 block
  (K2-22B COLD ROOM) changes category services -> storage only.
- (b): a door whose two sides land in the same toilet / shower / change room is a cubicle door, not
  counted (the block stays one room).
- (c), on the levels in config door_rule_levels only: a doorless named tier-1 room opens on its longest
  shared edge with circulation (else its largest neighbour); an open stair foot opens onto the
  circulation face it borders most.
JS L04-L07 with these rules (attempt 1): (a) 35/35, 42/42, 47/47, 44/44; (b) 91 / 96 / 89 / 100 %;
(c) 44/45, 48/49, 49/52, 72/77; (d) 97.6 / 97.0 / 98.2 / 95.0 %. (b) still fails on L04 and L06: doors
into small cupboards whose box has no face of its own (L04 (16.3, -25.2), L06 (59.0, -19.6)) and the
female toilet lobby door (43.7, -11.3) landing in an unnamed face; (c) fails on unreachable tread
landings (JSn-U01 / U02), JS6-15 TECHNOLOGY ROOM (door onto a VOID face), JS7-22B SHOWER and the L07
stairs (not step-free). No in-scope fix without loosening (b) or a further rule: JS stayed at L01-L02 (until run 2).
Rules run 2 (2026-12-09, approved rules, build role; Kaurna unchanged, K files byte-identical):
- (b): a door onto a closed space < 2 m2 with no room shape of its own (cupboard / riser box) is not counted
  ('closet'). A single remaining same-room door on a level, when (b) < 95 %, is a listed exception.
- Toilet lobby: an unnamed space < 15 m2 whose drawn doors lead only to toilet / shower / change rooms joins the
  toilet block it shares the longest edge with (JS2-U31 -> JS2-19A; L04 U52, U66 -> 20A; L06 U49 -> 22, U50 -> 22A;
  L07 U46 -> 23A, U157 -> 22A).
- Void as floor: an unnamed void, or a space labelled just VOID, that a named room's door opens onto and that is
  >= 0.8 m wide (inscribed circle) is circulation (JS6-E12 from JS6-15 TECHNOLOGY ROOM, JS7-E05 from JS7-23).
- (c) step-free: stairs, steps and landings (unnamed spaces opening only onto stairs / steps) are not required
  step-free. A single remaining (c) or (a) miss per level is a listed exception with its reason.
- (c) doorless / stair-foot rules on all levels (door_rule_levels removed): DP1-52 RAMP -> DP1-40 CORRIDOR and
  DP1-91 ENTRY -> DP1-01 FOYER (both now reachable), DP1-53 RAMP -> DP1-U07 (still not reachable: listed single
  miss; was the 'external ramp' exception); JS1-11 KITCHENETTE -> JS1-10 FIRE PUMP ROOM (largest neighbour);
  L and LB unchanged.
- Entrance safety: an entrance whose street DEM differs from its floor by > 0.5 m with no ramp / steps drawn
  within 6 m (stair line work outside / across the outline, steps or RAMP rooms; internal stairs do not count)
  is not step-free (standard routes keep it): JS1-90 (+1.08 m), LB1-30 (-0.62 m).
| DB Dorrit Black | L03-L07 | 288 | - | 28/28, 36/36, 35/35, 38/38, 20/20 | 92 / 98 / 100 / 100 / 97 % | 16/16, 28/28, 24/24, 30/30, 19/19 | 98.4 / 98.2 / 99.1 / 97.7 / 97.1 % / 0 | skipped: (b) L03 92 % < 95 %: 4 doors drawn where the partition wall is not (circulation C01, stair 30 lobby, corridor 01), needs a QGIS edit; fit 0.20 m / IoU 0.96 on L07; lift labels cut off on L04-L07 (DBn-LIFT1/2 added at the LIF fragments); two attempts |
| H Hawke | L02-L06 | 259 | - | 39/39, 26/26, 44/44, 37/37, 23/23 | 91 / 92 / 100 / 91 / 100 % | 25/29, 35/35, 40/41, 22/26, 23/23 | 94.0 / 89.8 / 99.3 / 99.2 / 97.9 % / 0 | skipped: (b) and (d) below target on L02 / L03, (c) on L02 / L05; the L05 sheet (text layer) gives a 130 m2 outline (9 labels outside), L02 registers 7.3 deg rotated; fit 0.28 m / IoU 0.95 on L06; L07 roof plant not used |
| Y Yungondi | L01-L04 | 351 | - | 63/63, 35/35, 58/58, 73/73 | 97 / 94 / 91 / 87 % | 66/66, 2/52, 1/58, 2/68 | 96.2 / 99.6 / 98.9 / 99.0 % / 0 | skipped: (b) below 95 % on L02-L04 (3-12 doors drawn where no partition is); the one lift is labelled on L01 only, so L02-L04 have no step-free route; fit 0.47 m / IoU 0.90 on L01; L00 (empty) and L05 roof not used |
| CS Catherine Helen Spence | L02-L06 | - | - | - | 70 / 98 / 100 / 100 / 100 % | - | 99.0 / 98.9 / 94.3 / 96.2 / 83.8 % / 0 | skipped before labelling: fit 0.59 m / IoU 0.86 on L03, but L04 registers off (45 of 49 doors outside the outline), L02 (b) 70 %, L06 cover 83.8 % |
| WL Way Lee | L01-L06 | - | - | - | - | - | - | skipped before labelling: the AU footprint (516 m2) matches only L01; L02-L06 (830-1,450 m2) overhang it and register off (60-70 doors outside the outline) |
| HH Sir Hans Heysen, GK Sir George Kingston, RR Rowland Rees | - | - | - | - | - | - | - | skipped: fit to the AU footprint fails (HH median 2.7 m / IoU 0.26, GK 0.79 m / 0.77, RR 0.91 m / 0.79); these precinct buildings share walls with their neighbours |
| AU 101 Currie Street | L01-L03 | - | - | - | 85 / 100 / 91 % | - | 97.2 / 96.6 / 97.0 % / 0 | skipped before labelling: fit 0.74 m / IoU 0.88 on L02, but (b) 85 % on L01 and 91 % on L03 (doors without a drawn partition) |
| BH Barbara Hanrahan | L01-L06 | - | - | - | - | - | - | skipped: fit to the AU footprint fails (median 1.53 m, IoU 0.72; floor plates 618-2,463 m2 against 1,433 m2) |
| EM Elton Mayo | L01-L06 | - | - | - | - | - | - | skipped: the AU footprint (222 m2) is smaller than the floor plates (388-618 m2); 25-34 doors per level fall outside it |
| HB Bradley | L00-L14 | - | - | - | 79-100 % | - | 97-99.6 % / 0 | skipped before labelling: fit 0.52 m on L01, but (b) 81 / 91 / 90 / 79 % on L02-L05 |
| AHMS | - | - | - | - | - | - | - | skipped: no floor plan sheets in the drawing set |

Run outcome (slice 2b, all buildings with an AU footprint tried): K, DP, L, LB published. The common blocker for the rest is target (b): doors drawn where the sheet has no partition line (open-plan glazing, lobbies), so both sides are one room; the fix is a split line in the building's QGIS edits layer, not a rule change. The others fail the rigid fit because the AU footprint and the drawn floor plates differ (precinct buildings sharing walls, overhanging upper floors). Engine fix in this run: polygonal parts only before GEOS overlays (mixed-dimension error on AU, BH, EM, HB); K, DP, L, LB rebuild byte-identical.

Fit criterion for City West buildings (decided 2026-12-09, unattended run): rigid fit to the AU footprint
with median residual <= 1.0 m and IoU >= 0.85 (the P criterion median <= 0.5 m / RMS <= 1.0 m / IoU >= 0.95
assumes a floor-plate footprint; AU footprints are roof / map outlines). K 0.48 m / 0.93, DP 0.37 m / 0.94,
L 0.73 m / 0.85.

More rules (build_building only, Kaurna unchanged): a stair with one stop (a flight inside the floor, or
to a level not drawn) is 'steps' (never step-free); a named room < 2 m2 without door or opening (shower,
alcove) opens to the room it borders; a room named ... ENTRY (FRONT ENTRY) is an entry; when the sheet
outline fits the footprint with IoU < 0.85 the indoor rooms are fitted instead (kept if better).

Dashed lines drawn stroke by stroke (mezzanine edges, canopies above; 0.06 pt strokes < 0.6 m, collinear,
5-60 cm gaps) are not room boundaries (L). A stair with one stop in a building whose levels above / below
are not drawn (L: stair_41 to the mezzanine) is reported, not a (d) failure. L1-09A (store at the roller
door) is a listed exception (label in the external wall band).

DP: car-park mezzanine (A717PL1M) skipped as asked; L01 labels pre-filled
from the renders (text as outlines), L02 from the text layer; exceptions
DP1-92 (entry vestibule label in the external wall band), DP1-52 / DP1-53
(external ramps along the east facade, no door to the rooms).

### Acceptance criteria (thresholds after slice 0)
- Per building and level: targets (a)-(d) of slice 1 met, (e) reported;
  walls / doors / connectors present; fit residuals within the Phase 3
  limits.
- Graph: every tier-1 room reachable from an entrance, standard and
  step-free (else a clear message); tier-2 rooms located; the through-room
  routing rule (slice 2a) applied; route_snapshot fixtures for City West.
- App: room to room, room to outdoor point and point to room across City West
  with the profile; Mawson Lakes / P unchanged. verify.ps1 passes.

Preprocessed models (2026-12-11, slice 3): data/building_models_json/CW/<code>/ holds nine models (BH, CS, DB, EH, GK, H,
HB, RR, Y) from another preprocessing pipeline: graph (nodes / edges as dicts), rooms (+ rooms_public, tier-2 as service
blocks), walls (lines), index (levels, z_base), qa_report, summary; plus labels/ CSVs and qa/ PNGs (local only, gitignored,
never published). scripts/plans/import_models.py <code> converts one to the app's indoor files (rooms: room_partition.
room_class, unnamed = circulation; walls buffered to polygons; entrances joined to the nearest City West walk edge; mezzanine
levels such as BH 2M not imported; tier-2 generic) and gates it on the model's own per-level QA counts with the same
single-exception rule; synthetic tests in scripts/plans/tests/test_import_models.py (run by verify.ps1). The conversion was
checked on Y (727 nodes, 15 entrances all linked within 14 m, 177 search entries) in a scratch folder only.
No model passes (a)-(d), none published:
| code | levels | entrances | failing levels (target) |
|---|---|---|---|
| Y Yungondi | L0-L5 | 15 | L1, L2 (b 83 %, 6 / 5 same-room doors), L3 (b 92 %, 5), L5 (b 31 %, 11); L4 (c) 2 misses (limit 1) |
| DB Dorrit Black | L3-L8 | 2 | (b) 45-79 % on L3-L7 (7-12 same-room doors each) |
| EH Lloyd Building | L0-L2 | 0 | no entrance, no connectors; L1 (b) 62 %, (c) 0 / 16 reachable |
| RR Rowland Rees | L2-L6 | 7 | (c) 2-7 misses, (b) 81 %, L6 covered 0 % |
| BH Barbara Hanrahan | L1-L6 + 2M | 8 | (a) 2-3 misses and (b) 33-55 % on L2-L5; 2M covered 87 % |
| CS Catherine Helen Spence | L2-L6 | 18 | (b) 50-90 %, (a) 8-11 misses and (c) on L4, L5 |
| GK Sir George Kingston | L2-L6 | 19 | (b) 33-76 %, (a) 6-7 misses, (c) 3-5 misses on L4, L5 |
| H Hawke | L2-L7 | 4 | (b) 75-87 % on L2-L7, (c) 5-10 misses on L2, L3, L6 |
| HB Bradley | L0-L14 | 1 | (b) and (c) fail on 13 of 15 levels, (a) 6 misses on L0 |
The common blocker is (b): the models carry one node per door and no door-closure geometry, so the cubicle / closet /
toilet-lobby rules cannot be applied to them; the fix is in the preprocessing (door closures, same rules) or a plan build
with build_building.py. Y is the nearest (5 of 6 levels fail: (b) on four, (c) on L4).

Preprocessed models, second pass (2026-12-11, branch import-models): door linking by position (room polygons within 0.5 m of a
door node are its sides: two = portal, one = closet door, dropped from (b) and kept as an access point), (b) reported but not
blocking, plus a route check (3 tier-1 rooms per building, standard and step-free; a route segment crossing a model wall line
fails; PNG gis/plans/<code>_route_check.png, local). Result: (a), (c), (d) pass on every Y and DB level except Y L4 (c) 2 of 52,
but every building with a route fails the wall check, so none is published.
| code | (b) model -> after linking (doors, portals, closets) | gate failures |
|---|---|---|
| Y | 85 % -> 93 % (174, 162, 12) | L4 (c) 2 misses; routes Y1-48 (1 crossing), Y3-52 (3) |
| DB | 68 % -> 93 % (105, 98, 7) | routes DB3-17 (1), DB5-11 (3 / 5 step-free), DB7-06 (3): long straight graph edges (14-28 m) from door nodes through wall lines |
| EH | 70 % -> 100 % (23, 23, 0) | no entrance; L1 (c) 16 of 16 |
| RR | 81 % -> 90 % (29, 26, 3) | L2-L4 (c), L6 not covered, route RR5-05 (2) |
| BH | 48 % -> 89 % (38, 34, 4) | L2, L3 (a); route BH3-13 (1) |
| CS | 79 % -> 89 % (84, 75, 9) | L4 (a)(c)(d), L5 (a); routes CS2-10, CS5-08 |
| GK | 68 % -> 91 % (78, 71, 7) | L4, L5 (a)(c), L5 (d) |
| H | 80 % -> 93 % (134, 125, 9) | L2, L3, L6 (c); routes H4-14, H6-09 |
| HB | 82 % -> 94 % (324, 299, 20) | (c) on 13 of 15 levels, L0 (a) |
The wall crossings are in the models' graph geometry (straight door-to-room-node edges through the drawing), so the fix is in the
preprocessing (route inside the room polygon), not in the import.

Third pass (2026-12-14, branch pub-DB): the models' edges are ignored; import_models rebuilds the graph the plan-build way
(room_graph per room polygon with walls as obstacles, portals and connector stops as anchors, through_factor costs, entrances
joined to the nearest CW walk edge). Route check ignores crossings within 0.6 m of a door. Gate: (a)(c)(d) one exception per level,
route check clean, (b) report only. DB: PASS, 0 wall crossings (was 1-5 per route), (c) 0 unreachable on the rebuilt graph, 10,719
edges (was 91k); published (L3-L8, 216 rooms, 2 entrances). Y: FAIL, L4 (c) 2 unreachable (Y4-62A, Y4-68), skipped. Other models
are gated one by one in later passes.

## Phase 3 - Detailed building plans (stub, not started; plans expected mid-December 2026)
### Objective
Georeference the detailed building floor plans onto the campus footprints
(Phase 2) and make them the source of floors (floors_src = plans) and of
indoor data for the campus-wide app (has_indoor buildings, like the P pilot).

### Inventory checklist (first stop point, per delivery)
One row per file in gis\plans\inventory.csv (local only):
- Format: DWG / DXF (version), IFC, Revit, PDF (vector or raster); layers,
  blocks, xrefs; one file per building, per level or per campus.
- Units: mm or m; scale check against a known length (footprint edge).
- Levels: names and order, one file or layer per level, basement /
  mezzanine / roof, floor-to-floor heights and RLs (AHD or a local datum).
- Building ids: title-block names vs bldg_no / bldg_uid (lookup), campus;
  files covering several buildings (Mawson H;J, D;E, City East Barr Smith
  group, ...); buildings of the 182 anchors / 91 anchor gaps without plans.
- CRS / origin: georeferenced (MGA zone 54, GDA94 or GDA2020) or a local
  site grid; one shared site grid per campus?; rotation; north arrow.
- Content: closed room polygons or only lines; room number / name / use
  text; doors; stairs, lifts and ramps per level (vertical connectors).
- Date, revision, owner; publication permission (assumed blocked, like the
  campus maps, until the owner agrees).

### Approach
1. Read: convert per building and level to GeoPackage (pyogrio / GDAL DXF
   driver; IFC / Revit / PDF only after the inventory says how), detect units.
2. Rigid fit (rotation + translation, scale fixed = 1; plans are in metres)
   of the ground-floor outer wall outline to its anchor_ok footprint (OSM / MS
   frame, <ID>_buildings.gpkg), joined by bldg_uid / bldg_no. Initialise
   from centroid and principal axes; trimmed ICP on densified outlines.
   Report per building: residual RMS and max (m), rotation (deg),
   translation (m), outline IoU; flag fits worse than ~2 x pos_acc_m.
3. Site grid: if the inventory shows that a campus's plans share a site
   coordinate system, estimate one per-campus transform (robust, e.g. median
   / RANSAC over the anchor fits) and apply it to all plans of that campus,
   including the anchor gaps; per-building fits then serve as a check only.
4. Fallbacks per anchor-gap reason (QA_report.md "Anchor gaps", 91 buildings):
   - multi-building shape (52): partial boundary fit - only the plan's
     exterior walls that lie on the shared shape's boundary are matched
     (trimmed ICP on those segments); then split the shared shape along the
     plan walls (manual\<ID>_split_manual.gpkg; Mawson H;J and D;E) and
     re-run s04, s06, s07, s08.
   - PDF-only (23) and low IoU (11): fit via neighbouring anchors (transform
     of the nearest anchor_ok buildings of the same plan set / site grid),
     else manual GCPs (plan corners vs imagery / footprints).
   - no code (5): identify from the plan title block, then as above.
   - Plans are likely for ~60 of the 91 (named teaching / research
     buildings), unlikely for sheds / shadehouses / yards (16), unknown (15).
5. Prerequisite, before the first plan fit: roof-lean check
   (scripts\footprints\lean_check.py, prepared, not run). MS / OSM footprint
   vs a ground-level reference (wall bases digitised on Nearmap or Location
   SA imagery, provided by the user) for P and one tall City East building.
   Lean shows as an offset that grows with height in one common direction
   (offset / height ~ constant); a frame offset is the same for both.
6. P pilot re-anchoring: the campus footprints (OSM / MS frame) are the
   reference (decided at Gate 3). Fit the pilot (gis\P_Building_indoor.gpkg,
   ~1.9 m NE of the MS footprint) to its footprint with the same rigid fit
   and apply the transform to rooms, walls, doors and the graph; pilot floor
   heights go to AHD with z_offset_m (campuses.json: ground_m(P) - L1
   z_floor). Re-run the pilot checks (verify.ps1). Interim rigid re-anchor
   done in Phase 2c slice 2 (gis\p_anchor.json).
   Prerequisite - P scale (open, 2026-12-08): hypothesis that the pilot's
   2.66 % scale-up (x 1.0266) over-corrected P; the plan is ~2 % larger than
   both the OSM and the MS outline. Resolve with the true-scale CAD plan or
   a field measurement (one long and one short outer wall) before
   re-anchoring P with the Phase 3 method. fit_plan.py stays rigid
   (scale = 1) by default; free scale is a diagnostic only
   (`fit_plan.py --diagnose`, writes nothing). Evidence (EPSG:7854,
   minimum rotated rectangle, trimmed ICP):
   | outline | area m² | perimeter m | length m | width m |
   |---|---|---|---|---|
   | pilot L1 (as delivered) | 2485.1 | 233.5 | 74.63 | 36.65 |
   | pilot L1 / 1.0266 | 2357.9 | 227.4 | 72.69 | 35.70 |
   | OSM way/80334987 | 2398.4 | 232.3 | 72.92 | 37.04 |
   | MS MAWSON_LAKES_MS00127 | 2391.1 | 221.1 | 74.13 | 34.21 |
   - sqrt(area ratio) pilot / reference: OSM 1.018, MS 1.020; divided by
     1.0266: OSM 0.992, MS 0.993.
   - Free-scale fit, pilot as delivered: OSM scale 0.980 (median / RMS /
     max 0.22 / 0.42 / 1.54 m, IoU 0.971); MS scale 0.993 (0.29 / 0.91 /
     2.65 m, IoU 0.949). Rigid for comparison: OSM 0.41 / 0.63 / 1.74 m,
     IoU 0.954; MS 0.30 / 0.96 / 2.78 m, IoU 0.950.
   - Rigid fit of pilot / 1.0266: OSM 0.28 / 0.45 / 1.27 m, IoU 0.968
     (better than as delivered); MS 0.65 / 0.92 / 2.26 m, IoU 0.936.
   - Caveats: the excess is along the length (pilot 2.3 % longer than
     OSM) but not the width (1.1 % narrower), so a uniform 1.0266 removal
     makes the width 3.6 % short of OSM; the MS outline is regularised
     (perimeter 5 % below OSM, width 34.2 m), so its free scale is weakly
     constrained. OSM and MS are roof-edge outlines (eaves may add
     width); the roof-lean / ground reference check (item 5) also bears
     on this.
   - Conclusion (2026-12-08): the error is anisotropic (longer but
     narrower than OSM), so the pilot error is likely non-uniform (affine,
     different E-W and N-S scales), not a single wrong scale factor. Two
     field measurements settle it - one long E-W and one short N-S
     exterior wall - or the true-scale CAD plan. No change to the anchor
     until then (gis\p_anchor.json stays rigid).
7. Attributes: floors_src = plans (floors = plan levels above ground), a
   levels table per building, has_indoor = true in buildings.geojson where
   indoor data exists.
8. App: has_indoor switching - selecting or zooming into a has_indoor
   building loads its indoor layers (rooms, walls, doors per level) and its
   floor rail; other buildings stay extruded footprints. P is the first
   has_indoor building; routing stays per building (graph per building) until
   outdoor links are planned.

### Stop points
After the inventory; after the fits (residual review); after the P
re-anchoring. Acceptance thresholds are set after the inventory.

### Acceptance criteria (recorded 2026-12-08; thresholds after the inventory)
- Topology source per indoor building: levels / building metadata carry
  topology_src = approximated | plans. Routing from the surveyed CAD doors and
  stairs sets plans.
- The note "Demo: door and stair topology is approximated, not surveyed."
  (panel, and the P line in the Data & attribution note) shows only while the
  selected building is approximated; it is gone for buildings routed from
  the plans. Checked in ui_check for both values.
- Phase 2e roof_ahd (DEM max + estimated height) is replaced by the plan RLs
  (AHD roof / top levels) for buildings with floor plans.

## Constraints
- Stack and safety rules as in AGENTS.md. Reuse existing dependencies.
- No server, database, bundler, CI or new services.
- Phase 2 publication blocked until map-owner OK: data\campus_buildings.geojson
  and data\campus\<ID>\buildings.geojson (PDF-traced geometry, codes, names)
  are built locally but not committed or pushed until the owner of the
  campus maps agrees. Phase 2b base map, terrain and contours may be
  published.

## Completion report format
TASK SUMMARY / FILES CHANGED (created, modified, deleted) / VERIFICATION
(commands run, passed, failed, not run) / DATA SAFETY (original data changed?
external uploads?) / KNOWN ISSUES / HOW TO RUN / STATUS (criteria met:
yes / partly / no)
BE (2026-12-14): gate PASS (1 level, 34 rooms, 5 entrances, rebuilt graph 1733 edges, route BE1-07 clean); published. Footprint fit IoU is only 0.258 (location is approximate). CC passes the gate too (1 level, 55 rooms, 7 entrances, IoU 0.549). 7B AU EM HC HH LS N PH WL EH RR BH CS GK H HB fail the gate (levels/items: 7B 1, AU 5, EM 5, HC 2, HH 4, LS 3, N 3, PH 4, WL 6, EH 5, RR 5, BH 6, CS 4, GK 3, H 4, HB 16): not published.
CC (2026-12-14): published (1 level, 55 rooms, 7 entrances, IoU 0.549).

City West background buildings and extent (2026-12-14, scripts/app/add_osm_cw.py): all 55 building footprints of data/OSM_CW.gpkg (multipolygons; none overlapped an existing footprint, so none skipped) added to CITY_WEST buildings_public.geojson (239 -> 294, ODbL) and the local buildings.geojson (223 -> 278; floors from building:levels x 3.8 m, else default). campuses.json CITY_WEST bbox (centre limit, outdoor graph area) widened to [138.57496, -34.93202, 138.59939, -34.91857] so fid 747 (OSM way 1453521467, "South Australian Sports Institute", 3 levels; the Sports Science Hub) is inside; aoi_bbox (min zoom) unchanged. Outdoor graph rebuilt via Overpass for the new bbox: 2499 nodes, 3260 edges, 31 components (largest 98 %). data/OSM_CW.gpkg and the user's second copy of OSM_CW.gpkg hold the same geometry for fid 747.
Basemap campus.pmtiles re-extracted (Protomaps 20261207) for the widened City West centre limit (7.98 -> 8.35 MB). Kaurna overlay joins re-pointed to the renumbered outdoor edges (add_osm_cw.py remap_overlay); the earlier Overpass fetch wins over the new one so the old area stays unchanged.

Building S, Sports Science Hub (2026-12-14, not published): no preprocessed model, so a plan build was tried (sheet A736PL02, level 02; config and the OSM_CW fid 747 footprint in gis/plans/S/, local; kaurna_slice1.configure takes an optional `footprint` gpkg). Findings: the sheet is 1:300 (1:200 gave a poly/printed area ratio of 0.44 on every large room; at 1:300 the footprint fit has IoU 0.88 and 27 of 55 printed areas match within 5 %); text is outlines, so 66 label blocks were read from a local render (58 rooms labelled; 4 small riser/electrical rooms added). Blockers: the DEM tiles (data/DEM, E 279.6-281 km) do not reach the site (E 278.7 km): floor z is nan; no external door was recognised (glass facade, no door swings drawn: 0 entrances, 0 rooms reachable); 240 faces for about 70 printed rooms. Needs entrances and a ground height from the user (or a DEM that covers the site). Not published.

Feedback button (2026-12-14, not done): the repo StefaPete/campusnav-feedback could not be created (no gh CLI and no credentials in this session; a repo and Pages must not be created with borrowed credentials). Nothing for it is in the live app. To do: create the repo, add an issue form + a Pages list (REST API, unauthenticated), then the app button and its ui_check.

3D stacked floors (2026-12-14): 3D on stacks every floor of the indoor buildings (floor index = level - the campus's lowest level, base = index x floor_gap_m, campuses.json floor_gap_m, config.yaml floor_gap_m 6 m): slab 0.3 m + walls 1.2 m per floor; the selected floor in full colours (layers rooms-3d, walls-3d), the other floors grey at 25 % (rooms-3d-other, walls-3d-other); buildings without the selected floor are all grey; the rail switch changes the filters live; the route is drawn as 1.2 m wide strips at its floor's height (route-3d; MapLibre 6.21 has no elevated lines), highlighted rooms as a thin slab (room-hl-3d); outdoor runs stay lines. 3D off: the 2D layers as before. Performance: headless software rendering 24 fps at P with all layers (not measured separately at City West; fallback if slow: walls only for the other floors). ui_check 201/201.

Georeference check (2026-12-14, first pass; scripts: scratch only). Rigid fit (fit_plan.fit) of each model's largest level outline to AU / OSM_CW footprints within 150 m, scale fixed (area ratio 0.75-1.25 only counts as a match):
- Unfitted model vs own-code footprint IoU: DB 0.96, EH 0.97, H 0.94, AU 0.87, GK 0.90, LB 0.89, RR 0.86, LS 0.82, EM 0.81; BE 0.26 (model area 27 % of the footprint), CC 0.40 (186 %), 7B 0.32, HC 0.31, N 0.43.
- BE and CC (live until now) cannot be fitted to a footprint of their own code at scale 1 (IoU < 0.85; the only better fits are other buildings or invented scale factors), so both are taken offline (removed from index.json and the data folder); published again only with a corrected model.
- DB: fitted IoU 0.935, median 0.47 m (passes); the local render inspection and the other 15 models (fits and re-gate) are NOT done in this pass. Items 2 (Y doors) and 3 (S) of the same request are not started.

Georeference check and inferred doors, second pass (2026-12-14; import_models.py --fit [--fp] [--scale] --infer). Fit = rigid (fit_plan.fit), best level outline vs AU / OSM_CW footprints within 150 m (area +-25 %); accept IoU >= 0.85, median <= 1 m, at least one entrance within 15 m of a walk edge (decided: the other entrance links are only reported); inferred doors = midpoint of the longest shared edge with circulation, else the largest reachable tier-1 neighbour, flagged `inferred_doors` in the graph and the report; (c) judged on the rebuilt graph. No building was published or republished in this pass; render inspection was not done (no building reached the acceptance numbers together with the gate).
| code | footprint | IoU before -> after | median m | gate | live |
|---|---|---|---|---|---|
| DB | AU:DB | 0.962 -> 0.963 (L7) | 0.37 | (entrance link 34 m on one of 2; nearest 4.5 m) | yes, unchanged: the fit moves it 0.46 m, no visible gain |
| EH | AU:EH | 0.97 -> 0.973 | 0.15 | fails: no entrance in the model, (c) 6 / 21 / 3 unreachable, routes | no |
| H | AU:H | 0.944 -> 0.943 | 0.28 | fails: L3 / L6 step-free (c), route H6-09 (crossing, no step-free route); 4 doors inferred fixed L2, L4, L5 | no |
| GK | AU:GK | 0.926 -> 0.927 | 0.28 | fails: (a) 6 / 7 labels outside on L4 / L5, L5 (d) coverage 87.6 %, (c) 2 left; 9 doors inferred | no |
| AU | AU (no code) | 0.0 -> 0.942 (model 105 m off) | 0.36 | fails: no entrance, (a) / (d) / (c) on all levels | no |
| RR | AU:RR | 0.863 -> 0.881 | 0.62 | fails: L3 / L4 (c) 8 / 11 unreachable after 1 inferred door, L6 not covered, routes | no |
| LS | none | 0.0 -> 0.638 (116 m off) | 3.1 | fails the fit; no entrance, (c) 11 | no |
| EM | AU:L | 0.0 -> 0.802 (126 m off) | 0.64 | fails the fit; entrances 15-28 m, (a) / (c) / (d) | no |
| Y | AU:Y | 0.686 -> 0.683 | 1.67 | fails the fit (model area 72 % of the footprint); with 3 inferred doors every level passes (a)(c)(d) | no |
| 7B, HC, N | none within IoU 0.85 (wider candidates, scale 0.67 / 1 / 1.5: best 0.64 / 0.63 / 0.76) | | | fail the fit | no |
BE and CC stay offline. Y would publish once its footprint or model area is explained (the model covers 72 % of the AU Y footprint).

Y published (2026-12-14, import_models.py Y --fit --partial --fp AU:Y --infer): containment fit (model 97.5 % inside the AU Y footprint, 26.9 % of its outline within 1 m of the footprint outline, rotation 2.0 deg, shift 1.2 m); render (local, gis/plans/Y_fit.png): the model outlines lie inside the footprint's central part with the north edge along the footprint's north edge facing the street; the footprint's side wings are not covered. Inferred doors (flag `inferred_doors` in Y_graph.json): Y1-41E, Y3-48, Y4-62A, Y4-68. Gate PASS on all levels (a)(c)(d), routes clean; 15 entrances (links 9.8-18.7 m). The edge share threshold 0.25 was set after this fit (the fit's 0.269); the render decides.

Partial fits and inferred entrances (2026-12-14, import_models.py --partial, --infer-entrances): LS (model area 97 % of its footprint) and EM (119 %) are not smaller than a footprint, so the partial rule does not apply; both stay offline. EH and AU: one approximate entrance each was inferred (EH: external door 11 m from the walk network; AU: 24 m, so AU also fails the 15 m rule), but the gate still fails: EH (c) on L0 (3), L1 (21), L2 (3) unreachable (the upper floors do not connect to the entrance level); AU (a) 11 labels outside, (d) coverage 92-94.5 %, (c) 33-42 unreachable per level (no connection to the ground level). Not published.

Inferred connectors (2026-12-14, import_models.py --infer): stair / lift rooms on consecutive levels with centroids within 3 m after the fit become stair / lift connectors (lifts step-free), flag `inferred_connectors`. Result: GK gets one (GK2-50 -> GK3-50) but still fails (a) on L4 / L5 and (d) on L5; H's matching stairs are already model connectors (its failures are step-free: lifts only on L2); EH's stairs lie 6.9 m and 37.7 m apart (over 3 m); AU's lifts are already joined L1-L3 but nothing joins them to L0 / the entrance. None published.

Building S, Sports Science Hub, published (2026-12-14, plan build): sheet A736PL02 (L02 only), 1:300, fitted to OSM_CW fid 747 (IoU 0.88; the larger irregular footprint at the SW corner of the SA Athletics Stadium, east of James Congdon Drive; the rotated rectangle to its east is not used). Ground: AWS Terrain Tiles (terrarium z15, scripts/plans/terrain_tiles.py, local GeoTIFF; coarse, flagged): L02 floor 19.18 m AHD (median at the entrances). No OSM entrance=* near 747 and no external door swing on the sheet: 3 approximate entrances (outline points nearest the walk network, 7.6 / 12.7 / 16.2 m; `approximate: true` on the entrance links; step-free not verified). Labels read from a local render (55 rooms); STUDENT HUB label moved onto its text. Targets: (a) 55/55, (c) 58/58 with 7 listed exceptions (step flights to floors not in the plan set), (d) 98.9 % / 0 overlaps; (e) 35/41 (soft). Search: "Sports Science Hub" and the alias "South Australian Sports Institute" (building search aliases: indoor name + OSM name). Render check (local gis/plans/S/S_fit.png): plan rooms fill the 747 outline, entrances on its south-east side lead to the paths, the separate rectangle to the east is untouched; the hatched stand area at the south-west is drawn as a dense wall block.

Feedback (2026-12-14): repo StefaPete/campusnav-feedback (public, Pages main/root): issue forms bug.yml (label bug) and suggestion.yml (label suggestion) with campus, building / room, description, screenshot, app link and version fields (prefilled by query parameters); index.html lists open and closed feedback from the public REST API (no token; type from the label or the [Bug] / [Suggestion] title prefix). App: "Feedback (GitHub account needed): report a problem · suggest · all feedback" at the end of the panel (desktop and mobile sheet; clear of rail, 3D and zoom), links filled on focus / click (campus, app URL + at / z / level, from / to, APP_VERSION); README note; ui_check checks the links. The label "suggestion" must exist in the repo for the form to apply it (GitHub ignores unknown labels; the list falls back to the title prefix).

Level registration and inferred lift shafts (2026-12-14, import_models.py --register, --infer): each level is registered to the fitted level by trimmed rigid ICP (correspondences within 3 m, best 80 %) on its stair / lift room outlines and the walls within 8 m of them; accepted if median <= 0.5 m, rotation < 5 deg, shift < 10 m and >= 30 % of the core points match within 1 m. Lift shafts: a 2-10 m2 room within 1.5 m of a lift car on another level becomes that lift (inferred), then the connector rule links consecutive levels.
| code | level shifts (accepted) | connectors / shafts added | gate | live |
|---|---|---|---|---|
| EH | none: L1 / L2 cores do not match L0 (0 % within 1 m; different stairs) | none (stairs 6.9 / 37.7 m apart) | fails (c) L0-L2 | no |
| H | L7 0.76 m / 0.9 deg; L2-L5 rejected (median 0.24-4.4 m but rotation 5-20 deg) | none: no 2-10 m2 room over the L2 lift cars on other levels (only a 50 m2 unnamed room) | fails L3 / L6 step-free, route H6-09 | no |
| AU | L1 0.03 m, L3 0.22 m | none: no room on L0 near the lift cars (L0 has no stair / lift rooms) | fails (a) L1, (d) L1-L3, (c) L1-L3, entrance 24 m | no |
| GK | L2 0.62 m / 4.4 deg, L3 2.74 m / 2.6 deg; L5, L6 rejected | GK2-50 -> GK3-50 stair (earlier rule) | fails (a) L4 / L5, (d) L5 | no |
S cosmetic: the hatched stand seating (south-west, dense line work, 914 m2 block) is cut out of S_walls.geojson (indoor_web.py hatch_void, config hatch_void: true): rendered as a void, no wall fill; step faces and edge wall pieces stay.

Autofix (2026-12-14, import_models.py --autofix, scripts/plans/autofix.py): every fix-list problem gets the most likely fix, each logged with a confidence (gis/plans/fixlist/<code>_fixes.gpkg / .csv, summary in fixlist/README.md, local). Order: mezzanines merged into the level below; fit (300 m, AU code match first, sheet-scale factors, IoU >= 0.70 or >= 90 % inside, not over a street or a published building; else skipped); level registration (rejected: fit transform kept); labels (moved into the nearest unlabelled room of about the label's area within 5 m, else a ~3 x 3 m room carved); overlaps (to the label holder, else the smaller room); floor gaps (to the neighbouring circulation, else new circulation); stairs / lifts (id / name, same type within 10 m, else the shaft invented on the next level; a lift on every level with tier-1 rooms); entrances (OSM entrance nodes, outline doors, else a new door on the outline nearest the walk network; max 3, step-free unverified); doors (step-free reach, circulation, then tier-1, then any neighbour). The gate is recomputed on the fixed model: (a) labels outside (0.5 m tolerance), (c) rebuilt graph, (d) overlap 0 / coverage >= 95 % (rooms + 0.15 m vs the closed outline), route wall-crossing check, an entrance within 15 m. App: inferred connectors are edge kinds stair_approx / lift_approx (route step "(approximate)"); buildings with > 10 % low-confidence fixes carry approximate: true (popup "Approximate indoor map"); invented rooms carry inferred: true.
Decided without asking: non-code-match fits only at scale 1 with a shift <= 50 m (7B fitted at scale 3 / 132 m otherwise: a guess); containment fits only at scale 1 with >= 25 % of the outline within 1 m of the footprint edge (BE / CC placed arbitrarily otherwise); "another modelled building" = published indoor outlines (the AU CS / HH footprints overlap 95 %); inferred doors cut a 1.2 m opening in the model's wall lines (DOOR_PASSAGE_M unchanged); entrances count as door passages in the route check.
Autofix publish pass (2026-12-14): live EH (approximate), AU (approximate), HB Bradley (approximate, L0-L14; campus rail now L14-L0). PH was published, then taken offline the same day: a wall-loss bug (autofix.g7 ran make_valid on wall lines; zero-length segments after rounding turned them into collections and the walls were dropped) left PH and AU without walls and voided their route checks; with walls restored PH fails the route check (2 wall crossings at a stair stop, L1 / L2). EH, AU and HB were republished with walls and pass. Skipped (render / footprint rule: every level outline >= 85 % inside the fitted footprint + 2 m): BH (outlines spill over a path, thin footprint), RR (upper levels rotated ~10 deg, over the path and the next building), WL (fitted to one of two AU:WL rectangles), GK, N, H (one or more levels 47-66 % inside). No fit: 7B, BE, CC, EM, HC, HH. LS: nearest entrance 22 m from the walk network. CS: (c) L4 / L5 after two attempts.
Decided without asking (2): the footprint rule above (the render rule automated, 85 %: HB's L0 podium is 89 % inside and on its own block); a shaft is not invented where a named room covers >= 80 % of its position (risers / offices are not lifts); infer_lift_shafts skips tier-2 rooms (risers); a model space with a name but no id is classified by its name (convert); index outlines of autofix buildings simplified by ~0.2 m (index.json < 5 MB).
Autofix round 2 (2026-12-14): WL fitted to its whole AU record (two wings 8.2 m apart, closed: IoU 0.97, L1-L5 100 % inside) but L6 stays 58 % inside (refit hits 12 deg / 8 m, cores 7.1 m off): offline. Per-level refit (rigid, <= 12 deg, <= 8 m, kept at >= 85 % inside with a stair / lift core within 2 m of a neighbouring level's): GK L2/L3/L6 reach 0.66-0.71, RR L3/L4 0.51-0.53, H L2 0.63, N L1 0.60 (larger floor plates than the AU footprint, not misplaced): offline. PH: connector stops count as passages and model stops move 0.5 m inside their stair / lift polygon; 1 wall crossing left (PH2-06, L1, not at a stop): offline. CS: openings to the nearest circulation within 2 m; L4 still 4 rooms with no circulation within 2 m, coverage 94.2 %, L6 67 % inside: offline. LS: invented straight entrance link 22.3 m crossing no building footprint (limit 30 m, approximate): published (approximate, 48 % low-confidence fixes). BH: scale 1 containment in the union of the footprints it overlaps (94 % inside, no level over a path) but 4 route wall crossings: offline. Floor rail: shows as many floors as fit above the mobile sheet / in the window, scrolls for the rest (half a button as a cue), active floor kept in view (ui_check 1280 x 800 and 375 x 667).
Decided without asking (3): the multi-part closing applies to WL only (applied to every AU record, N lost its fit); invalid room polygons are repaired before output (convert).
Autofix round 3 (2026-12-14): footprint rule replaced: only the fit level must be >= 85 % inside the fitted footprint (+2 m); another level passes when it is >= 85 % inside or one of its own stair / lift cores (after registration) lies within 1.5 m of a same-kind core on the fit level; level overhang outside the footprint may cover another building's published footprint (buildings.geojson) by <= 10 m2. The per-level refit of round 2 is no longer run. Route wall crossings: an inferred 1.0 m opening is cut at each crossing (low), the check re-runs (up to 3 rounds, the graph routes round walls); > 8 crossings (points within 1 m = one) fail. Unreachable rooms with no circulation within 2 m: an invented opening to the nearest reached room of any kind within 5 m (low; the opening links exactly those two rooms). Levels below 95 % coverage: a second, finer gap pass (gaps >= 0.3 m2, up to 3 rounds) joins gaps to the neighbouring circulation, else new circulation. Name match (7B BE CC EM HC HH): building name vs AU bldg_name and OSM_CW name / addr (case and abbreviation insensitive, difflib >= 0.8), any distance within the campus bbox, sheet-scale factors, IoU >= 0.70 or containment >= 90 %.
Published: PH Pridham Hall (1 crossing opened; 5.9 % low), BH Barbara Hanrahan (3 crossings opened; 8.6 % low), BE 189 Hindley Street (name match AU:BE, containment at scale 1, the model a strip along the footprint's east side over its full depth; IoU 0.27, so the position inside the building is approximate; 40 % low, approximate). Offline: WL (L6 overhang 30 m2 on the Adelaide Riviera Hotel footprint), GK (L2 / L6 cores 3.7 / 6.9 m off; L2 / L3 / L6 overhang on DB 246-328 m2), H (L2 cores 19.7 m off; L2-L4 overhang on RR / EM 52-332 m2), RR (L3 / L4 no cores, 50 % inside, overhang on H 106-119 m2), N (fit level L2 80 % inside), CS (all else passes; L6 overhang 118 m2 on BH), EM (gate (a) L2, (d) L6 91 %), HC (fit level 1 % inside, overhang on Fairmont 234 m2), HH (gate (a) L2 / L5; scale-0.4 containment fit), CC (gate passes with a containment fit at scale 1/3, rejected at render: the shrunk model fills about 20 % of the footprint, no scale matches its shape, best IoU 0.42). Need a footprint id: 7B (no code or name match), HH (the AU HH record is the same geometry as AU CS, 1453 m2, 100 % overlap; the CS model fits it, IoU 0.86, the HH model does not, 0.64 with a 15 m shift), ER 57 North Terrace / West Bar AUSA Clubhouse (A733PL00-02; no AU / OSM name match), SA SAHMRI (A728PL08, L8 only; name match AU:SMI is 783 m2, two parts, 43 x 33 m, while the plan at 1:250 is about 66 x 50 m: cannot fit; no plan build run).
Decided without asking (round 3): a level >= 85 % inside still passes without a core check (the new rule only relaxes); overhang counts against every other published campus footprint, excluding records >= 50 % inside the fitted footprint; crossing points within 1 m count as one; the 5 m opening links its two rooms directly (convert `link`); containment for name matches does not need the 25 % edge share (the user's rule), so renders decide (CC rejected).
Cartography round (2026-12-14, app): (1) 3D: maxPitch 75, the 3D toggle tilts to 50; 2D: maxPitch 0, touch pitch off, pitch reset to 0. (2) 3D stacked floors: other floors have no room fill (layer rooms-3d-other removed), only grey walls at opacity 0.12 (was 0.25); the selected floor unchanged. (3) 2D: non-modelled buildings flat (campus-bldg-flat fill + line), modelled buildings extruded as before; 3D: all extruded (campus-bldg-3d). (4) Non-modelled buildings: no popup on click, no pointer cursor (popups and Enter building only for modelled buildings; a building chosen in search still opens its card). (5) Route steps: consecutive lift / stair rides in one shaft (stops within 1.5 m, or the same connector id) merge: "Take the lift from L3 to L8" (all steps now "from L<a> to L<b>"; "(approximate)" kept). (6) Clearing From / To clears every route layer (route, 3D strips, ends, profile marker, steps, profile). (7) Floor selector: a native <select> (closed "L4"; open: per floor the number of modelled buildings in view, greyed when none, "on route") with up / down step buttons, top right below the 3D / contour buttons; 44 px targets on phones; follows route steps; ?level= deep link; a campus switch resets to the lowest floor; the scrolling rail is removed. (8) Building labels: code below the campus's name zoom (16.5, City West 17.2), full name above (modelled: name + "indoor map · L<a>–L<b>"); text-size 9 -> 11 -> 14 px (z15 -> name zoom -> z18); collision on (text-allow-overlap false, padding 2 px; the no-floor labels no longer overlap either), modelled labels placed first (layer above, symbol-sort-key; coded before OSM-only). ui_check 215/215 (floor selector, labels at z15 / 16.5 / 18 via the collision grid, pitch 75, lift ride K2-08 -> DB8-01 L3 -> L8, clear route in 2D and 3D, all at 1280 x 800 and 375 x 667 where it applies); live_check updated (flat buildings, floor selector).
Decided without asking (cartography): City West name zoom 17.2 (others 16.5); public data (no codes) keeps OSM names as the "code" below the name zoom, as before; a building picked in search still opens its card (only map clicks lost the popup); the open floor list counts the modelled buildings whose bounds intersect the view.
Autofix round 4 (2026-12-14): (1) overhang: a level's overlap with another published footprint (buildings.geojson, own footprint aside) is clipped from the level (rooms cut, parts < 2 m2 dropped, walls inside removed, the cut edge drawn as a wall, labels inside dropped; logged `overhang_clipped`, low); fail only if the clip removes > 15 % of a level or a labelled tier-1 room loses > 50 %. (2) Misaligned levels: a level < 85 % inside whose nearest same-kind core is 1.5-10 m from the fit level's is translated by the median core offset and rechecked; still failing, > 10 m off or without cores: dropped (logged `floor_registration`, low; lifts / stairs pass it without a stop), unless it is an entrance level (then the building fails). The popup / label floor range shows gaps ("L2, L5–L6"). (3) N: fit level threshold 0.75. (5) Footprints from points (7B HH HC CC ER SA): the AU / OSM_CW footprint containing the point (else the nearest within 20 m), IoU then containment at the sheet-scale factors, then the gate.
Published: CS Catherine Helen Spence (L2-L6; L6 overhang on BH clipped, 118.5 m2 = 5.9 % of the level; 33.3 % low, approximate; commit 88d50de's message calls it "Centenary" in error), RR Rowland Rees (L2, L5-L6; L3 / L4 dropped, 50 % inside without cores; overhang on H clipped on L2 / L5, 14.5 / 13.6 m2; 66.7 % low, approximate). Offline: WL (L6 clip 18 % of the level, WL6-12 > 50 %), GK (L2 / L3 / L6 clips 18-31 % on DB, GK6-01), H (entrance level L2 63 % inside, cores 19.7 m off; clips take H2-50 / H3-50 / H4-*), N (rule 3 and a second try, containment on L1 in the delivered orientation: L1 71 % inside after the fixes, L2 68 % after registration; the delivered L1 rooms are scrambled, LOUNGE 8.3 vs 101.6 m2 printed, and L1 takes in the rear courtyards, ~35 m deep vs the 23 m footprint; the L1 containment fit at 0.71 rotates it 179 deg, wrong way round), EM (label / gap rules applied: (a) L2 8 of 37 outside, (d) L6 91.1 %; fit a scale-1/3 containment in one corner of AU:EM, wrong block at render), HH (point in AU:CS / AU:HH, same geometry; scale-0.4 containment fit; (a) L2 / L5), HC (fit level 1 % inside, overhang on Fairmont 234 m2), CC (gate passes, scale-1/3 containment rotated 179 deg in the west corner of AU:CC: wrong block at render), 7B (AU CITY_WEST_U094 at scale 0.8 / 172 deg; no entrance within 15 m, 54-56 m), SA (no footprint within 20 m of the point; nearest AU:SMI 23.6 m), ER (point in AU:N, whose west 8.5 m strip matches ER's plan; build_building.py ER run (1:150 from the bar, labels from a local render): fit to all of AU:N IoU 0.31 / 22 deg, targets (a) / (c) fail (L02 stairs drawn without stair labels, L00 / L02 not connected); autofix needs the preprocessed model JSON, which build_building does not write: not published).
Decided without asking (round 4): the old overhang message stays next to a failed clip (both reasons shown); an align / drop needs a same-kind core pair; ER's footprint is AU:N as given (not split at its vertex), its config local (gis/plans/ER/config.yaml, bldg_no N); the N L1-containment try was reverted (not published, no code kept); ui_check "campus CITY_WEST: buildings undefined" failed once in verify (a load-timing flake: 215/215 on the rerun with the same data), RR shipped on the second verify.

Autofix round 5 (2026-12-14): (1) a failed overhang clip drops the level (logged `floor_registration`, low; lifts / stairs pass it without a stop) unless it is an entrance level (then the building fails). (2) ER / N: AU:N split along its oriented long side through the north-edge vertex (280004.1, 6132944.0): west strip ER, east part N; autofix reads a build_building output (gis/plans/<code>/<code>_plan.gpkg + graph) when no preprocessed model exists (stair connectors from the stair line work, the other rules as for models). (3) OSM footprints at the user's points (SA HH HC CC; EM and H at their AU record's point), scripts/plans/osm_points.py: the Overpass building way / relation containing the point (else the nearest within 40 m), used instead of the AU record; fit as before (IoU >= 0.70 / containment at the sheet-scale factors), then a similarity fit (scale 0.3-3, rotation free) accepted only at IoU >= 0.80; every pass is render-checked. (4) 7B: OSM service / footway / pedestrian ways (access=private included) near 7B. (5) H: the entrance level alone, containment in the OSM footprint, else "needs model fix".
Published: WL Way Lee (L1-L5, L6 dropped by rule 1; 10.9 % low), ER 57 North Terrace (west strip of AU:N, IoU 0.85, L0-L2; L1-L2 stair connectors at the L1 stair positions, one unverified lift; 42.1 % low), EM Elton Mayo (OSM relation 3552360 at IoU 0.81, scale 1, rotation 1.9 deg; render: both wings on the OSM footprint, street-aligned; 43.4 % low). Offline: GK (entrance level L2 clip 20 % on DB: cannot be dropped; fit rotation 179 deg), N (east part: L2 IoU 0.68 / containment 54 %; the model is 18 m deep vs the 15 m east part, L1 rooms scrambled), HH (OSM Sir Hans Heysen 497 m2: best IoU 0.65 at scale 1.25 with 66 % on CS, similarity best 0.58), HC (OSM way 285510577: containment at scale 1.2 puts L1 1 % inside, 234 m2 on Fairmont), CC (gate passes with a scale-1/3 containment rotated 20 deg off the street grid inside OSM way 287048552: not credible at render, not published), SA (only the L8 sheet: no entrance level), 7B (no OSM way inside its block; all 54 nearby ways already in the walk graph; entrances still 54-56 m off: not unlocked, outdoor graph unchanged), H (needs model fix: entrance level L2 alone 51 % inside the OSM Hawke Building).
Decided without asking (round 5): EM and H use their AU record's point (no user point); the split vertex is the outline vertex nearest the given point; CC's passing gate is overridden by the render (the round-4 rule: render on the right block); the 7B lane fetch was reverted (no new ways, identical graph).

Batch 2 (2026-12-14/15): (1) 3D transparency: non-modelled campus extrusions 0.6 x (fill-extrusion-opacity 0.51 -> 0.21 between z17 and z18), modelled buildings' other floors' walls 0.12 -> 0.22 (no room fill), the selected floor unchanged; ui_check checks both values (published with EM, 94fdc06). (2) Room regularisation, scripts/plans/regularise.py, applied by import_models.convert (the web export) to every level: dominant axes per building; dangling wall ends extended <= 4 m and collinear gaps <= 1.5 m joined, a gap with a door / opening node within 0.6 m becomes a door sill (a face boundary only: never a wall or a graph obstacle; the published walls are unchanged); faces of walls + closures + sills + the level outline; a labelled room takes the face holding its label (+ adjacent faces it covers >= 60 %), else its own polygon simplified by 0.3 m, squared to the axes and snapped to wall lines within 0.5 m (kept only at IoU >= 0.8); accepted when the label is inside, the area is 0.67-1.5 x the printed area (else the model area), nothing overlaps and every door / opening joins the same rooms; circulation = outline - rooms - wall bodies, shared among the level's circulation spaces; per level, a level whose entrances / connector stops find no room, or whose rebuilt graph reaches fewer tier-1 rooms ((c)), is reverted. Log: gis/plans/fixlist/<code>_regularise.gpkg / .csv (rooms: regularised / kept + reason; lines: join / extend / door_sill). Test: scripts/plans/tests/test_regularise.py (in verify).
Batch 1 (AU EH HB PH BH): AU L2 regularised (33 rooms incl. AU2-10 and AU2-30 as wall-bounded rectangles; AU2-24 / AU2-23 kept: an opening between them would join AU2-24 and the corridor; L0 reverted: the invented L0 entrance finds no room; L1 / L3 reverted for (c)), EH 19 regularised / 21 kept, HB 148 / 381 (L6 reverted for (c)), PH 31 / 85, BH 50 / 86; levels, room ids, entrances and search unchanged (AU search 117 -> 118); gates pass.
Decided without asking (batch 2): door gaps are sills for the faces (the model's walls are double lines with every door left open: without sills no room closes); the model has no front walls for many rooms (AU2-08..11), so the squared fallback is fully rectilinear (each edge run to its axis, IoU >= 0.8 with the model polygon), the 0.3 m tolerance is the simplification; small overlaps (<= 1 m2 and <= 5 %) are resolved by clipping the smaller regularised room or trimming a kept room's jagged edge, larger ones keep the room; the printed area is the area reference where the model has one; outline holes < 20 m2 are gaps between model rooms (filled); DB, Y and BE (published before autofix) are left for a later batch; recomputed circulation is simplified by 0.05 m and the wall bodies cut out of it use a 2-segment round buffer (HB_rooms.geojson was 5.3 MB with full round caps, now 1.6 MB; flat caps cut AU L2 corridors off), the first batch-1 try stopped at the safety check (files > 5 MB), nothing committed.
Batch 2 of the regularisation (CS RR WL EM): CS 78 regularised / 31 kept (L2 reverted for (c)), RR 16 / 9, WL 155 / 41 (L2 reverted for (c)), EM 97 / 45; levels, room ids, entrances and search unchanged, union shift <= 0.13 m; gates pass. Not regularised: plan builds (ER, K, DP, L, LB, JS, S: their rooms are the plan's partition, their walls the room boundaries; convert skips them; ER's first try lost its outer circulation strip); LS held back (the current autofix adds LS2-U24 / U25 to the round-2 publish without regularisation too: an unreviewed autofix change, not published).
Batch 3 of the regularisation (DB BE): DB 104 regularised / 45 kept (its first command, import_models DB), BE 17 / 6 (autofix); levels, room ids, entrances and search unchanged, union shift <= 0.17 m; gates pass. Y left as published: its command (Y --fit --partial --fp AU:Y --infer) no longer passes the gate (route check: no route to Y0-U01), with or without regularisation.

### Entered buildings and AU "101 Currie" (2026-12-15)
AU (101 Currie Street, L0-L3) is shown as "101 Currie" (map label, popup, search, route steps, index.json name; code AU kept), search aliases
"101 Currie Street" and "AU" (index.json `alias`); scripts/plans/import_models.py NAMES keeps both on every re-export. Exact alias matches
rank first in search. No other live building has a missing or code-only name.
Entered buildings replace the campus-wide floor selector and the dark "no such floor" footprints: nothing entered -> no indoor floors in
2D or 3D at any zoom; modelled buildings stay extrusions with name, "indoor map" line and popup ("Enter building"). Enter building,
choosing a room in search, From / To in a modelled building and route ends enter it (at most 2; a third replaces the one entered
first, toast "Left <name>"); each entered building shows its own floor (2D) or its stacked floors with that one highlighted (3D).
Floor selector: one row per entered building "<code> [L4 v] [up][down] [x]", its own floors only, x leaves it; stacked on phones
(44 px targets). Routes: start and destination buildings entered at the first floor the route uses in each; route steps and the
floor strip switch that building's floor; a building the route only passes through shows its route line only; clearing the route
keeps the buildings entered. Deep links ?enter=JS:L4,DB:L6 (the URL follows; old ?level= links enter the link's room's building at
that floor, else ignored). Room labels only for entered buildings; in 3D each label sits at its floor's height in the stack (screen
offset; markers have no altitude). Mawson Lakes opens with P entered (its start view).
2D without extrusions (2026-12-15): in 2D no fill-extrusion layer draws; modelled buildings not entered are flat like the others
(pink footprint fill + outline + name / "indoor map" label, popup kept; campus-bldg-indoor / -out are fills, their extrusions are
campus-bldg-indoor-3d / -out-3d, shown in 3D only); entered buildings show their selected floor flat. 3D unchanged. ui_check: 2D
(z16, z17.6) no visible fill-extrusion layer has features in view; 3D extrusions back.
Y rebuild (2026-12-15): its command (Y --fit --partial --fp AU:Y --infer) failed the route check (no route to Y0-U01) because commit
54169c8 classifies an unnumbered space by its name, and Y's L0 space carries the drafting note "LINEOFBUILDINGABOVE." (an overhang
line), which made it a tier-1 "other" room on the empty L0. import_models.py NOTE_NAME: "LINE OF BUILDING / ROOF / SLAB / CANOPY /
BALCONY ABOVE / OVER" is no name (the space stays circulation, as in the live Y); test in test_import_models.py. The re-export passes
the gate and is published with regularisation: levels, rooms (235), entrances (15) unchanged, union shift 0.01 m; 70 regularised /
159 kept; Y1-41E (cloak) reached through its own door (3 inferred doors instead of 4) and searchable (178 -> 179). EH0-U01 and
EM1-U02 carry the same note as live "other" rooms; a re-export of EH / EM drops it.
Approximate access, 7B (2026-12-15): autofix.py INVENTED_PATH_M allows 7B an invented straight entrance path up to 60 m (default 30)
when it crosses no building footprint. 7B published (approximate, 40.7 % low): containment in AU CITY_WEST_U094 at the user's point,
scale 0.8, rotation 172 deg (its L1 walls frame the footprint's west and north edges; rooms: a toilet / shower block, the rest open);
entrance link 56.0 m north to the street as an invented path (logged, low). Name "7B" only (no name in the model, the lookup or OSM).
Fix: the publication check's file-name rule (check_indoor_publish.py) allowed letters only in a building code; it now allows
digits too (7B_*.json), all other conditions unchanged.
Approximate access, SA (2026-12-15): not published. L8 labels read from a local render into SA_L08_labels.csv (43 of 45 blocks;
the two atrium-void labels left out; 12 leader ends misread on partitions replaced by their text positions); build_building.py SA
fails the fit gate: the L8 sheet covers only part of SAHMRI (65 x 47 m vs a 110 x 55 m footprint), rigid fit IoU 0.23 (gate 0.85),
median 4.8 m (gate 1.0 m); 32 of 43 labels placed, printed areas 2 of 11 within 5 %. The invented ground entrance and lift to L8
wait for a fit rule for partial sheets (a gate change: user decision).
SA published (2026-12-15, partial-sheet gate approved): kaurna_slice1.py `fit: containment` (contain_fit: rigid, sheet scale, the
drawn plan, concave hull of the line work, >= 95 % inside the footprint + 2 m, then best edge match: 100 % inside, diagrid along
the footprint's NE edge, render checked); `floor_from_footprint` clipped to the drawn extent (the sheet's floor ring is open: walls
are 0.72 pt only at the core / offices, facade and atrium edges are fine lines); atria / voids labelled SA8-E01..E04 (not in the
graph). `invented_access` (low, approximate): ground entrance (L0, DEM 38.67 m) at the footprint edge point nearest the North
Terrace walk edges (where an OSM footway meets the SW edge, 0 m), ground walk 54 m to below the L8 lift core, lift_approx L0 -> L8
(route step "Take the lift from L0 to L8 (approximate)"); L8 at 38.67 + 8 x 3.8 = 69.07 m AHD; L0 published as the footprint outline
(no rooms); the sheet's 2 doors onto atria / bridges dropped. Targets: (a) 40/40, (b) 100 % of 66, (c) 151/151 standard + step-free,
(d) 95.3 % covered / 0 overlaps; connectors on L8 only (single sheet; GAP by construction); (e) 6/14. index.json approximate: true.
SA fix (2026-12-15): the first fit was rotated 180 deg. North arrows: kaurna_slice1.north_arrow reads each sheet's arrow (a circle
with an "N", text or glyph outlines, just outside it; the lowest such circle on the sheet); build_building.py takes the most
common reading (config north_deg overrides) and holds the fit rotation within -north +- 15 deg (fit_plan.fit rot_window; the
containment fit's rotation grid and penalty). Read on all plan sheets: the published plan builds already agree (K -90 / 95.0,
DP 90 / -86.1, L 0 / 2.9, LB -90 / 95.1, S -34.8 / 34.8; JS has no arrow), only SA (arrow 90 = sheet left) was off (94.5 ->
-85.0 now): void / plant room at the footprint's south tip by North Terrace, spiral stair to the north, 99.8 % inside the
footprint + 2 m. SA publishes L8 only (popup / label "L8", floor row L8): the invented ground entrance and the footpath to below
the lift core (27.5 m, edge kind walk_approx) are outdoor graph parts at level 0 without a published floor; app.js counts a
building's nodes at a level it publishes no floor for as outdoors and words that lift "Enter SAHMRI and take the lift to L8
(approximate)" / "Take the lift down and leave SAHMRI (approximate)". Targets: (a) 40/40, (b) 100 % of 64, (c) 150/150,
(d) 95.2 % / 0.
Feedback without login (2026-12-15): in-app form (problem / suggestion, description, optional public email; campus, view, floor, route, version added) with Cloudflare Turnstile (sitekey 0x4AAAAAAGu02BjZLow6LsqT, action campusnav_feedback, hostname stefapete.github.io only; script loaded on first open; local runs render Cloudflare's test sitekey) posting to the Worker https://campusnav-feedback.speters-tum.workers.dev/feedback (source worker/ in StefaPete/campusnav-feedback, deployed from there; siteverify with action + hostname check, KV rate limit 5 per IP per hour, files a public issue). Secrets TURNSTILE_SECRET (widget secret rotated after it was shared in a chat, written via stdin, siteverify dummy test invalid-input-response) and GITHUB_TOKEN (fine-grained, Issues read / write, typed by the user) bound with wrangler secret put; none in either repo. Worker tests 8/8 (mocked); ui_check mocks Turnstile and the endpoint.
CC Child Care Centre (2026-12-15): plan build (build_building.py CC, sheet A730PL01 from CW_PDF_drawing_list.xlsx, not the
preprocessed json). Scale 1:200 (config; printed areas agree: airlock 0 %, office -1.4 %, laundry -1.5 %), north arrow 0 deg,
fit rotation 5.0 deg (Waymouth St bearing; edge match flat within +-2 deg). kaurna_slice1.py `indoor_only` (config; only CC):
spaces named YARD / DECK / PLAY / VERANDAH / OUTDOOR / COURTYARD, config `outdoor_rooms` (CC1-90 FRONT ENTRY, the external entry
steps) and unnamed faces with < 50 % of their boundary along named indoor rooms are outdoor, removed before the fit and not
exported (no rooms, walls, labels or routing; walls clipped to the indoor outline); bands < 0.6 m wide along the decks trimmed
from indoor faces; the outline keeps holes that hold outdoor spaces; `detached_blocks: drop` keeps the largest indoor part (the
north activity block CC1-16..23 stands apart in the play yard, OSM way/1410286245, reached only across the yard: not exported);
containment fit of the indoor part in OSM way/287048552 (the footprint at the user's CC point): 99.4 % inside + 2 m (95.4 % inside),
51.9 % of its edge within 1 m. Entrances: external doors (no openings) whose straight link to a walk edge crosses no indoor part
and no other building, <= 8 m: CC1-01 FOYER front door (6.3 m; step-free via the switchback ramp CC1-E03, config entry_access).
Gate (b) counts doors with an indoor room on at least one side. Labels: 7 leader ends replaced by their text positions, CC1-09 /
08A / 08B added. The activity wing (CC1-30..39) opens only onto the covered southern deck: config `deck_path` (approved): one
approximate path 1 m outside the indoor outline along the deck, 49.2 m, joining the deck doors of CC1-01 / 32 / 34 / 36 / 38,
edges walk_approx, 100 % within the footprint; logged low in gis/plans/fixlist/CC_fixes (3 fixes, 33 % low: index.json
approximate: true, popup "Approximate indoor map"). app.js: a walk step over a walk_approx edge ends "(approximate)" (also the
SA ground walk). Targets: (a) 36/36, (b) 100 % of 28, (c) 27/27 standard + step-free (CC1-11 MULTIPURPOSE, opening only onto
the northern deck, listed as the single miss), (d) 98.2 % / 0. SA / DP rebuilt with the new code: identical graphs.
Room regularisation v2 (2026-12-17), scripts/plans/regularise.py, replaces v1 in import_models.convert (every level of every model
building; no level reverts). Walls are authoritative; printed / model areas are reported only. (1) Wall network closed: collinear
gaps <= 1.5 m joined, wall components snapped <= 0.5 m, door / opening nodes closed by sills (both rays <= 1.2 m along an axis;
face boundaries only, never walls or obstacles), every dangling end and wall-body end cap extended straight along its own
direction <= 8 m (or to a wall within 2 m in a +-30 deg cone) until it meets a wall, the outline or an accepted closure; closure
lines overshoot 0.01 m so they node. (2) Faces = polygonize(walls + closures + outline); wall bodies (<= 0.4 m wide, >= 50 % on
walls) dropped; faces < 0.5 m2 or < 0.4 m wide merged into the neighbour with the longest shared edge. (3) One label in a face:
the room is the face. Several labels: split by straight axis lines at the largest gap between labels (parts >= 2 m2). Open areas
(a face > 3 x its rooms' area, or several labels in a face >= 25 % model circulation, e.g. an open hall; or no valid split): model
polygons squared to the axes, snapped to walls within 0.5 m, clipped to the face; a split part > 3 x its room likewise. Stair /
lift shafts count as open from 1.5 x and are squared to the whole face with priority (RR2-U06 no longer grows into the corridor).
Unlabelled pieces: covered >= 60 % by an adjacent room's model polygon -> that room; corridor-like (mean width < 2.5 m and
elongation >= 3, >= 3 doors, or >= 50 % on model circulation) -> circulation (the unnamed space it overlaps most; further parts
new U ids); else a new room <id>_(n) after the labelled room with the longest shared edge: category unassigned, tier 2
(through x10), inferred, label on the map (index `labels`, italic), not in search; in the rooms file a generic block (no id /
name: the tier-2 publication rule and its safety check unchanged; ui_check's tier rule accepts the unassigned colour). Final shapes made disjoint in priority order
(faces / splits, squared, kept, circulation, new). (4) Topology rebuilt from the new rooms by convert (doors join the faces they
lie between); (c) failures get inferred doors (rule 8: autofix fix_doors, import_models --infer) on the regularised shapes, to a
reachable neighbour. (5) QA per level: share of room boundary within 0.3 m of a wall / closure line (target 85 %), the level
fails < 70 % (gate); (a) labels the model polygon held, (d) overlap > 0.05 m2 or coverage < 95 % (wall bodies count as wall).
(6) Log gis/plans/fixlist/<code>_regularise.gpkg / .csv (closure lines; rooms face / split / squared / kept / circulation / new /
merged). Robustness: output shapes made valid (largest polygon), level outlines from a snapped union, the routing shape made
valid after simplification. Tests: test_regularise (+ new <id>_(n) room); test_import_models runs with REGULARISE off (its
fixtures have one wall line). app.js: CATEGORY_COLOURS / legend `unassigned`, unassigned labels italic.
Batch 1 (v2): EH (L0 87 -> 92 %, L1 61 -> 74 %, L2 97 -> 99 %; 2 new _(n) rooms), RR (L2 73 -> 80 %, L5 76 -> 88 %; 1), LS (L2
70 -> 82 %), EM (L1-L6 67-97 -> 80-100 %), 7B (L1 90 -> 93 %); gates pass. EH0-U01 is circulation in the current autofix output
(was other). 7B: B1-10 (carved at its label by autofix, model label 5 m away) now takes the wall-bounded face holding the label.
Batch 2 (v2): BE (L1 61 -> 78 %; 1 new _(n) room; autofix) and Y (L1 61 -> 71 %, L2 66 -> 85 %, L3 85 -> 91 %, L4 86 -> 94 %;
10 new _(n) rooms; Y --fit --partial --fp AU:Y --infer, rule 8 now on the regularised shapes to a reachable neighbour, 17
inferred doors); levels and search unchanged (BE 25, Y 179); gates pass. Not published with v2 (left as published): CS L2 65 %,
WL L1 64 %, BH L5 69 %, AU L2 69 %, PH L1 65 %, DB L3 69.5 % (< 70 %: open floors, rooms in halls without walls; DB L6 also 2
unreachable after --infer), HB (L13 < 70 %, L12 circulation pieces unreachable), ER (route check: 9 wall crossings > 8). Plan
builds (K DP L LB JS S SA CC) are not regenerated (their rooms are the plan's wall faces; convert cannot rebuild their ramps,
zones, invented access or the CC deck path); measured against their walls + v2 closures: K 94 / 87 / 83 -> 96 / 91 / 86 %, DP
94 / 92 -> 96 / 96 %, L 93 -> 96 %, LB 94 / 95 -> 96 / 99 %.
Mobile bottom sheet (2026-12-17; width <= 600 px; desktop unchanged): the fixed 50 % panel is a bottom sheet with a drag handle
and three snap heights: min (handle + one-line From -> To / route summary, 72 px + safe area), default (1/3 of the screen) and
max (85 %, a map strip stays above). Pointer drag on the sheet header with velocity snap (> 0.4 px/ms goes to the next snap, else
the nearest); header buttons "Map" (maximise map -> min) and "Menu" (maximise menu -> max); a tap on the handle toggles min <->
default. Content scrolls inside the sheet (overscroll-behavior: contain); the page never scrolls. A rendered route sets default
(map >= 50 %) and is fitted to the visible map (padding = sheet height + controls), refitted after each sheet change; the steps
list scrolls in the sheet. Focus in From / To / search -> max, a choice -> default; the keyboard inset (visualViewport) lifts
the sheet so inputs stay visible. map.resize() after each change; zoom / 3D / feedback controls and the floor rail sit above the
sheet (hidden at max), popups above the sheet. Landscape phones (height <= 500 px, width 601-1000 px): a left side panel (33 % of
the width; min = header only, max 60 %), same buttons. The last sheet height is kept for the session (sessionStorage). Choose on
map -> min. limits.js / build_app_data.py: the visible-area model has the side-panel case (map 67 % of the width; data not
regenerated, the limits only get wider). ui_check at 360 x 640, 375 x 667, 390 x 844 and 667 x 375: default map share >= 66 %,
route -> map >= 50 % with >= 3 steps scrolling in the sheet and the route inside the visible map, Map / Menu buttons, handle
toggle, flick and slow-drag snaps, focus -> max with the input visible, choice -> default, controls not covered, page not
scrolled, session memory; 1280 x 800 panel unchanged.
Regularisation v2, round 2 (2026-12-17): per-level acceptance in import_models.convert: a level publishes its v2 shapes when the
gate passes and boundary-on-wall >= 70 % or it improved >= 5 points; a level that gets worse, or < 70 % and < +5 points, keeps
its old (model) shapes (second convert pass with those levels skipped); --old-levels L,.. keeps a level's old shapes after a gate
failure with v2. The build report lists every level as v2 or OLD (reason). Circulation: pieces touching across a closure (shared
edge >= 0.5 m, not at a door / opening node) are one space (union-find), each group to the unnamed space it overlaps most, else a
new U id: a closure never splits one corridor from another (across a door the two spaces stay joined by the door: AU L0 lost its
entrance links when merged across doors). The route wall-crossing check counts model wall lines only (closures / sills never
enter it). Results (boundary on walls, old -> v2): PH L0 75 -> 83, L1 53 -> 64, L2 56 -> 70; AU L0 84 -> 94, L1 73 -> 84, L2 56
-> 69, L3 60 -> 74; CS L2 53 -> 65, L3 84 -> 93, L4 80 -> 90, L5 72 -> 80, L6 94 -> 96; WL L1 OLD (62 -> 52, worse), L2-L5 79-90
-> 89-94; BH L1-L6 55-98 -> 68-99; DB L3 57 -> 71, L4 77 -> 84, L5 79 -> 93, L6 OLD (v2 82 -> 92 but 4 rooms unreachable after
--infer; DB --infer --old-levels 6), L7 69 -> 77, L8 OLD (99 -> 98, worse); HB L0-L14 56-84 -> 70-95 (L12 reachable: 1/34
named room not reachable, within the gate). ER not published with v2 (left as published): it passes (94-100 %) but its levels
keep only 69-80 % of the published floor area (L0 corridor ring, L2 west services room cut down to the double wall lines of the
plan build). AU L0 keeps 89 % (part of the open hall north of AU0-01 not in any face). Renders checked per level.
Regularisation v2, round 3 (2026-12-17): (1) double-line walls: before the faces, each pair of parallel wall segments 0.08-0.6 m
apart overlapping along >= 70 % of the shorter one is one wall band (regularise.bands); a face >= 50 % in a band is wall, other
faces have the band cut out (rooms fill up to the band). (2) No lost floor: after the disjoint step, floor inside the level
outline in no room and not wall (wall lines, bands, wall bodies; pieces >= 0.5 m2) becomes circulation, joined to the
circulation sharing the longest open edge (not along a wall line), else a new U id. (3) import_models: a generated U id never
repeats a model room id (ER2-U01 / ER2-U03 existed twice: the 33 m2 ER L2 west room was overwritten by its namesake); only the
colliding id moves above the level's highest U number, the others keep theirs (label / stop nodes refer to them). Tests:
test_regularise (band, rooms up to the band, rooms + band cover the level). Republish rule: a building is republished only
when every level stays >= live on boundary-on-wall (whole %) and on floor area net of walls (>= 99.5 %; old shapes overlapped
the wall thickness, so raw area falls wherever a double-line wall becomes a band). Republished: EH (L0-L2 92 / 75 / 99 %, area
net 100 %), RR (L2 81 %, L5 88 %; 100 %), LS (L2 83 %; 99.9 %). Not republished (left as live): AU (L1-L3 -1 / -1 / -2 points),
PH (L0 -1), CS (L5 -1), WL (L2 -1, L3 -2; WL L1 now passes with v2, 62 -> 70 %), EM, BE, Y (L4 -1), HB, DB (gate fails), BH
(all levels >= on boundary, L1 area net 99.2 %), 7B (passes both, but the render shows reshaped rooms B1-04 8.6 -> 12.2 m2,
B1-05 6.3 -> 2.4 m2 and a yard square turning from circulation into a storage block: held for review). ER (v2 with bands, L2 west
room restored): L0 area net 98.1 % but the "corridor ring" is a 0.3-0.4 m strip between the outer double wall and the inner
wall line (wall by the band rule, not a corridor), L1 area net 92.6 % (< 95 %): not published. AU L0 hall north of AU0-01:
not in the current model (no room and no wall there; the earlier autofix build of AU had rooms there, the round-2 publish of
AU lost them): area vs the pre-round-2 AU L0 87 % net; recovering it needs AU's pre-round-2 files or a model fix.
AU mixed build (2026-12-17, approved): L0 from the pre-round-2 files (commit fec6baf: rooms, walls, L0 graph nodes / edges,
search, outline; the open hall north of AU0-01 back), L1-L3 the live round-2 v2 build. The L0-L1 connector (lift_approx; AU has no
L0-L1 stair) re-linked to the live L1 stop: matched at 0.00 m, none unmatched; the 3 entrances (L0) from fec6baf. Gate on the
whole building: (a) room nodes in their polygons L0-L3 31/31, 54/54, 61/61, 57/57; (c) L1 1 of 34 (AU1-35, as live), others 0;
(d) as at each part's own build (exported-file overlaps 0.05-0.23 m2 are coordinate rounding, the live files show the same);
route check AUGM-06 L0 5 m, AU2-19A L2 119 m, AU3-20 L3 104 m, standard and step-free, 0 wall crossings.
Root cause and protection (round 4): import_models.convert compares every regularised level with the currently published shapes
(protect): a level that would lose a published named room or > 2 % of the published floor (published union minus the new union
grown by 0.3 m, so wall thickness is not counted) is not replaced: the published level is spliced in (splice_levels: rooms,
walls, graph nodes / edges, entrances, search, labels, outline; connectors to the other levels re-linked to their stop within
1 m, unmatched ones reported). PINNED_LEVELS = {"AU": {0: "fec6baf"}}: re-exports take AU L0 from that commit's published files
(git show). Tests (test_import_models): protect (same floor -> replaced; a lost named room or 25 % less floor -> kept) and
splice (L0 from the source, the lift re-linked within 1 m; a stop 8 m away reported, not linked).
Round 5 (2026-12-17): (1) AU1-35 not changed: it lies on a detached strip ~1 m wide, ~6 m east of the main L1 floor (with
AU1-U08 / U09 / U11 / U26 / U28 / U34, all unreachable); the nearest reachable space is 1.77 m away, so rule 8 (a door to a
reachable neighbour sharing an edge, <= 0.6 m) does not apply; a link would invent a 1.8 m passage. (2) 7B review
(gis/plans/7B/7B_review.png, local): the batch-1 and round-2 regularisers give the same shapes as round 3 on today's input, so
the change comes from the converted input, not the round-2 / 3 rules: B1-01 / B1-02 / B1-04 / B1-10 labels now share one 59 m2
face (open area: model polygons squared, B1-04 12.2 m2 takes its model extent over the U08 strip); B1-10's model label lies in
that face, so it keeps its autofix-carved 3 x 3 m polygon in the yard (live gave that square to circulation U05); B1-05 is
squared in its 29 m2 open face (2.4 m2). Not published. (3) ER L1: the west strip (11 m2 services, 0.38 m wide) is removed by the
band rule (two parallel wall lines: a cavity / duct, wall). Floor lost besides it came from apply() keeping one polygon per
room (ER1-10 in two parts lost 3.8 m2) and the lost-floor step skipping pieces < 0.5 m2: regularise now keeps the part holding
the label and returns the other parts to the lost-floor step, and pieces 0.1-0.5 m2 join the neighbour with the longest open
edge. ER v2 (measured without the protection splice): L0 98.1 %, L1 95.2 %, L2 100 % (old shapes) of the published floor net of
walls, gate passes; with the round-4 protection L1 loses 9.8 % of the published floor (the west strip counts as published floor)
and keeps its published shapes, and that mixed ER fails the route check (ER2-04 no route): ER not published.

Round 6 (2026-12-17): (1) protection exemption (approved): lost published floor inside a double-line wall band (bands of the
level's model walls), narrower than 0.6 m (2A/P), crossed by no published route and holding no named room (>= 10 % of a published
named room's area), room label (published search point or room node, 0.05 m) or door (model door / opening / entrance / connector
stop, 0.1 m) is wall, not lost floor; every exempted piece is printed and kept in stats["protect_exempt"] (level, m2, m); tests in
test_import_models.py. (2) ER re-checked, not published: 15 pieces exempted (L0 0.40 m2 / 0.18 m; L1 1.51 / 0.20, 1.30 / 0.39,
0.39 / 0.16, 0.29 / 0.09, 0.26 / 0.12, 0.18 / 0.18, 0.16 / 0.18, 0.12 / 0.10, 0.10 / 0.14, 0.08 / 0.08, 0.06 / 0.10, 0.05 / 0.11;
L2 0.19 / 0.21, 0.08 / 0.07); L1 still loses 7.3 % (the lost pieces lie only partly in bands; their non-band parts stay lost), so
L1 keeps its published shapes and the mixed ER fails the route check (ER2-04 no route). Correction to round 5: the 11 m2 west
services room is 1.08 m wide and protection loses none of it; L1's loss is scattered 0.2-0.5 m strips. (3) 7B: the input has not
changed since 12 Dec (model files dated 2026-12-12; buildings / outdoor graph unchanged since 4bb6a54); the batch-1 code on
today's input reproduces live exactly. Bisect on today's input: fec6baf = live; 930deb9 (round 2 circulation grouping) changes
the unnumbered circulation (U01 / U05, 80 m2 moved) and grows B1-04 8.6 -> 12.1 m2 (unreachable fixes 13 -> 11); 9849588 (round 3
wall bands) shrinks B1-05 6.3 -> 2.4 m2 (closures 59 -> 44, sills 59 -> 29, unreachable fixes 9), as today. Correction to round
5 (2): the change comes from the round-2 / 3 rules, not the input. 7B L1 is pinned to the live files (PINNED_LEVELS, 4bb6a54); a
re-export reproduces them exactly (rooms, walls, graph equal).

Round 7 (2026-12-17): (1) ER v2 closed: ER keeps the live files (8bae9c8); all levels pinned (PINNED_LEVELS ER L0-L2), a
re-export reproduces them exactly (rooms, walls, graph equal; gate passes). (2) Room-size audit (report only,
gis/plans/fixlist/room_size_audit.csv, local): named rooms of the v2 buildings (PH, AU L1-L3, CS, WL, BH, DB, HB, EH, RR, LS, Y, BE,
EM) against their area before the building's first v2 commit and the model's printed area; 234 rooms changed by > 40 % or are
< 3 m2 (113 grew, 78 shrank, 40 only small); of 147 changed rooms with a printed area, 38 moved closer to it. Nothing republished.
(3) .gitattributes: data/*.geojson, *.js, *.css, *.html eol=lf (the build writes LF; with core.autocrlf the working copy was CRLF,
so every rebuild left line-ending-only changes); the index was already LF, renormalising changed no file.

Round 8, room-size correction (2026-12-18, regularise.py + import_models.py): target area of a named room = its printed area,
else its pre-v2 area (PRE_V2: the published state before the building's first v2 commit); within x0.67-1.5 unchanged, and only
rooms whose pre-v2 area was closer to the target than the v2 area are corrected; stair / lift cores excluded (connector stops).
Too big: carve(): axis-aligned rectangle of ~target area (up to 1.45 x when the label needs it) anchored in a corner of the room's
face with wall lines on both sides, nearest the label first, aspect <= 3, label inside, and it keeps one of the room's doors; the
rest of the face joins the circulation it shares >= 0.3 m of open edge with, else becomes a new <id>_(n) room (tier 2). Too
small: grow(): extruded from the longest open axis-parallel edge shared with circulation, the circulation keeping its parts,
its 0.8 m passages and its doors, the room its doors; else its pre-v2 shape where free (not in another room, not wall).
IDs from names (id_from_name()): a generated <code><level>-Unn whose name holds a room id of that level ("MALE HB12-64A") takes
it and the name without it unless the id is taken; it keeps its pool (circulation) role; protection treats the published U id
as the same room. Logged per room (size: ... carved / grown / restored / too big: no wall corner fits / too small ...).
Round 8 results (published batches A-C: ebeb294 EM Y, a586883 PH WL BH EH, be7b61f RR LS BE; live_check 79/79 each): flagged
rooms (> 40 % vs pre-v2 or < 3 m2) / share of rooms with a printed area within x0.67-1.5 of it, before -> after: EM 26 -> 21,
79 -> 83 %; Y 24 -> 20, 36 -> 39 %; PH 17 -> 20, 49 -> 53 %; WL 16 -> 10, 89 -> 91 %; BH 17 -> 16, 42 -> 44 %; EH 4 -> 3,
84 -> 88 %; RR 4 -> 4, 85 -> 92 %; LS 3 -> 1, 33 -> 67 %; BE 7 -> 7, 73 -> 73 %. Audit over all v2 buildings 234 -> 218 flagged.
Not published: AU (gate passes, share 71 -> 67 %; without the size pass 70 %), CS (gate passes, 80 -> 76 %; without it 78 %):
rooms such as AU2-12 / 13 / 14 are oversized before the correction (no wall corner fits) because autofix's inferred doors, which
depend on the previous pass's shapes, differ between builds (the 7B feedback loop); HB (L10 / L11 rooms not reachable: HB10-48,
HB10-90, HB11-49, HB11-53, HB11-29; also without the size pass) and DB (route check: wall crossings in DB5-11, DB7-06; also
without it): today's code against their older builds, not the size pass. ids from names apply to HB only (L10-L14, held).
Many too-big rooms stay unchanged because no wall corner fits (e.g. RR2-07, Y1-54A, WL2-10).

Round 9 (2026-12-18): (1) stable inferred doors (autofix.py): each build records its inferred doors / openings and route-crossing
cuts per pass (graph inferred_doors: nodes, cuts in EPSG:7854, the fix-log rows, door pairs tried); a re-export replays them
before the first convert, the replayed door passes counting against the 6, so fix_doors only adds doors for rooms still
unreachable; a build published before the record gets its doors recovered from the published graph (nodes joining two rooms, not
within 0.3 m of a model door / opening / entrance / connector stop). Reproducibility: AU and CS re-exported from their own record
byte-identical (graph, rooms, walls); 7B (pinned) byte-identical incl. its index entry. A fully pinned build outputs its pinned
files (autofix, import_models main, indoor_web for the plan builds). (2) carve fallback (regularise.py): no two-wall corner fits
-> the rectangle on the face's longest wall by the label, else label-centred, clipped to the face; doors kept. AU 71 -> 80 %,
flagged 27 -> 18; CS 80 -> 87 %, 21 -> 14 (within x0.67-1.5 of the printed area); both gate pass, published (AU L0 still
fec6baf). (3) HB: 118 generated ids whose name holds the room id renamed on the published files (room ids, names, search,
labels, graph rooms / edge_rooms; no geometry change; no duplicates; gate checks as published); 65 of the 183 build renames
name rooms the published build merged into circulation. (4) DB keeps its published files (pinned). (5) Freeze: PINNED_LEVELS
pins every published level of every City West indoor building to the last commit that changed its files; a building changes
only when it is removed from PINNED_LEVELS (unpinned) explicitly. indoor_web.py (plan builds) keeps a pinned building's files and
entry, and now keeps every building outside its own list (it kept topology_src "models" only and would have dropped SA and CC);
with everything pinned its run leaves data/campus/CITY_WEST/indoor byte-identical.

Round 10 (2026-12-22): GK, H, HC, HH, N and the north block of CC built from their plan sheets (build_building.py + indoor_web.py EXTRA), not
from the preprocessed models. Causes found: GK was fitted 179 deg round (its lift, stairs and Way Lee links face north on the sheet;
the "overhang on DB" was the flipped balcony); HH's footprint is the 31 x 16 m block east of CS (OSM way/768007030; the AU record holds
both); HC is two AU parts (clinic 784 m2 + gym wing 298 m2, together 1,248 m2 with the gap closed; the sheet outline is 1,238 m2); N is
the AU:N record east of the ER strip (L02 outline IoU 0.94); H's L02 sheet has two inset drawings that broke its outline.
New config keys (build_building / kaurna_slice1 docstrings and comments): fit_part, level_shift (one drawing frame: translation only),
clip, floor, erase / erase_fine, walls, dividers, indoor_ids, entrances, connectors, paths, floor_entry, anchor, no_lift, approximate.
| code | levels | fit | (a) | (b) | (c) | (d) | rooms searchable |
|---|---|---|---|---|---|---|---|
| GK | L2-L5 | north arrow, enclosed block | all | 96-100 % | all | 98.4-98.7 % | 79 |
| H | L2-L6 | IoU 0.96, median 0.19 m | all | 100 % | all | 97.4-99.4 % | 136 |
| HC | L1 | plan rectangle centred on the two AU parts (IoU 0.93 with their hull), +-1.5 m: approximate | all | 100 % | all | 98.5 % | 55 |
| HH | L2-L5 | OSM block | all | 100 % | standard | 98.9-99.4 % | 33 |
| N | L1-L2 | IoU 0.94, median 0.10 m; rear ramp path approximate | all | 100 % | standard | 96-98 % | 16 |
| CC | L1 | placement unchanged (anchor); north block CC1-16..23 and CC1-11 joined by approximate deck paths | all | 100 % | all | 97.5 % | 36 |
HH and N: the sheets draw no lift (no_lift): step-free on the entrance level only; HH's upper floors have bridges to BH (not linked).
Not exported: roof / plant sheets GK L6, H L7, HH L6, HC L2. H3-16U is the upper seating of the auditorium H2-16 (id not on the sheet).
App: two modelled buildings on one footprint record (N / ER; CS / HH in the full data) each get their own lowest floor outline
(js/app.js markIndoor), so both keep label, popup and Enter building. room_class: PRAYER, CASE STUDY, POST GRADS, SERVICE ACCESS.
CC removed from PINNED_LEVELS and re-exported. Test: tests/indoor_round10.test.mjs (every room routed, orientation, lifts).

## Round 11 (2026-12-22): size, direction and floor heights of the City West buildings

Found while preparing the HH bridges: the preprocessed models read every sheet as 1:200 and were fitted to footprints without
their north arrow, and no gate looked at size or direction. `scripts/plans/correct_placement.py` corrects the published files as
a whole (from 292462f; rooms, doors, stairs and lifts keep their topology), `scripts/plans/bridges.py` adds the bridges.

| code | was | now |
|---|---|---|
| BH | 67 % of true size (1:300), levels 3-5 hull-shaped, street doors on L5 / L6 | true size, cut to the floor plate of A704PL03-05, doors on L2 |
| Y | 80 % (1:250), 9.9 m too low, street doors on L3-L5 | true size, L3 / L4 level with BH, doors on L1 / L2 |
| HB | 83 % (1:300) | true size |
| BE | a quarter turn off | along Hindley Street, entered by the main foyer (approximate) |
| AU | upside down; mezzanine mid-building; 113 rooms missing from the search since 4727cd3 | north arrow; Currie Street door (approximate); 117 rooms searchable |
| PH, 7B | upside down | north arrow |
| LS | upside down, rooms stretched by a third | rebuilt from A731PL02 (1:150, IoU 0.99) |
| CS, EM, WL | 7.6 / 7.6 / 3.8 m too low, street doors on upper floors | level 2 at the plaza, doors read from the level 2 sheets |
| RR | three street doors on L5 | doors on L2 |
| HH | L3 theatres closed off by the first tread line | open to the foyer |

Bridges: HH3-01 - BH3-18, HH4-01 - BH4-25, HH5-01 - BH5-14 (12.1 m, level, sheets A707PL03-05 / A704PL03-05). index.json `bridges`
of the first building; js/outdoor.js combineIndoor adds edges of kind `bridge`; route step "Cross the bridge to ...". All 33 HH
rooms are now step-free (lift in BH). Not linked yet: BH - Y (L3, L4), BH - Hawke (L5), WL - GK, EM - RR.

Rooms that only a false street door had reached are joined to their own floor at the nearest point (33 joins, 8.1 m at most,
`placement_joins`). Approximate: the street doors of AU, BE, WL, EM, CS, RR and the joins. LS target (b) is 88 % (2 of 16 doors open
into the same room); every room is reachable.

Guard: `tests/placement.test.mjs` compares every building with its sheet's scale bar and north arrow (reference
`tests/fixtures/placement_cw.json`, written by `placement_reference.py`), street doors with the street height, and the bridges. On
292462f it fails for nine buildings. A new building without a reference fails too.

Order of a rebuild: indoor_web.py, correct_placement.py, bridges.py, then the tests.

## Round 12 (2026-12-22): the remaining City West bridges

Each link was checked on both buildings' sheets (A701-A707, A720 PL02-06): drawn as "LINK" on both, doors at each end, no
steps or ramp. Published by `scripts/plans/bridges.py` (rows now name the room the link leaves straight out of; the door is
where that line crosses the facade):

| link | levels | sheets | in the data |
|---|---|---|---|
| Y - BH | L3, L4, two each (Y3-E02 / E01, Y4-E02 / E01) | A701PL03-04, A704PL03-04 (to the BH balcony) | 8.9-11.0 m, floors within 0.07 m |
| WL - GK | L3, L4, L5, two each (WLn-E02 / E01) | A703PL03-05, A706PL03-05 (to the balcony GKn-01) | 11.4-11.9 m, straight |
| EM - RR | L5 (EM5-E01) | A702PL03-05, A705PL03-05 | 9.3 m |

Floor heights (your call 2026-12-22): WL +0.71 m (level with GK, whose height comes from the ground at its door) and EM
+1.66 m (level with RR) in `correct_placement.py`; street doors move with them (within the 3 m gate). Not linked: EM - RR L3 /
L4 (RR's levels 3-4 are not published), BH - Hawke L5: a ramp on both sheets (A720PL05 two runs "DN" to BH, A704PL05 "UP" to
Hawke), so Hawke L5 is a little above BH L5, but Hawke's floors above L2 are L2 + n x 3.8 m and put L5 1.76 m below BH: needs
Hawke's real storey heights first. Also drawn, not asked: RR - GK (L4, L5), RR - Hawke (L5, ramp), Hawke - Kaurna (L5).

The Y - BH links run 23-34 degrees off straight and EM - RR 30 degrees: each end sits where its own sheet puts it, but the Y / BH
and EM / RR models stand 3-7 m apart sideways. Guard: `tests/placement.test.mjs` lists the 14 bridges (level within 0.5 m).

Rebuild only the buildings that change (`correct_placement.py WL EM`, then `bridges.py`): a full `correct_placement.py` run
redraws the Y L3 outline in index.json slightly differently from the published one (pinned; graph and rooms are identical).

## Round 13 (2026-12-22): RR from its sheets, Kaurna L5, Hawke at BH's storeys, the last City West links

Your calls (2026-12-22): RR rebuilt from A705PL02-05 (replaces the model's L2 / L5 rooms, drops its L6 roof level); Kaurna L5
built from A718PL05 with L2-L4 unchanged; Hawke's storeys as BH's (all floors +1.76 m, `correct_placement.py` heights only,
`join: False`): L5 47.94 m = BH L5; ramps where the data's floors differ.

- RR: `build_building.py RR` (gis/plans/RR/config.yaml: clip to RR, its balcony and stair E01; floor rings for the balcony and
  the open L2 edges; labels read from the sheets; no lift; new key `z_ground: 38.37` holds the published L2, so EM and GK stay
  level with it). Gates (a)-(d) met on L2-L5; 38 search entries; 2 entrances (the colonnade's openings north and west, data_check
  guard 5 -> 2). L3-L5 are step-free only over the EM bridges.
- Kaurna L5: `kaurna_slice1.py` SHEETS + L05 (text as outlines: K_L05_labels.csv read from the sheet; floor ring K_FLOOR for the
  open glazing / exhibition edge). Gates met, 26 searchable tier-1 rooms, lifts and stairs 50-52 to L5. `indoor_web.py`
  `add_levels`: a pinned building whose plan build has a new level keeps its published files and gets the new level added; K's
  L2-L4 rooms, walls, nodes, edges and overlay are byte-identical to 7d7c4f4 (the current engine would redraw them).
- Links (`bridges.py`, 21 in all; new door spec: points read from the sheets, kind "ramp"):

| link | levels | sheets | in the data |
|---|---|---|---|
| EM - RR | L3, L4, L5 (EMn-E01) | A702PL03-05, A705PL03-05 | 11.0-11.7 m, level |
| RR - GK | L4, L5 (RRn-E03) | A705PL04-05, A706PL04-05 (LINK east of the balcony) | 12.6-12.7 m, level |
| Hawke - BH | L5 (H5-E02) | A720PL05, A704PL05 | 9.9 m, level; plus a 10 m walk across Hawke's court H5-E01 (not in the data) from corridor H5-03 |
| RR - Hawke | L5 (ramp on the RR balcony, unnumbered: RR5-RAMP) | A705PL05, A720PL05 | ramp 18.4 m, down 1.83 m (1:10) |
| Hawke - Kaurna | L5 (H5-E03) | A720PL05, A718PL05 | ramp 18.5 m, up 1.17 m (1:16), across the court |

The sheets draw RR - Hawke going up to Hawke; with RR held at its published height it goes down 1.83 m in the data (your call:
data heights). Ramp links are 'ramp' edges (js/outdoor.js), step-free; the step reads "Take the ramp up / down to <building>
(L5, about N m)" (js/app.js, the ramp step and its run's building). RR's outline overlaps Hawke's west edge by 11-17 m2 per
level (the old RR model's L5 overlapped by 15 m2). Guards: placement.test.mjs (21 links; ramps carry rise_m, < 2.5 m, <= 1:8;
RR's reference from its own labels now), tests/indoor_round13.test.mjs; UI check expects K L2-L5.

## Round 14 (2026-12-22): 3D view without buildings and names in front of the floors

Request: with a building entered or a route shown in 3D, extruded neighbours hid parts of the floor plans. Chosen: only the buildings
in the way go flat (option c), depending on the view; the others stay 3D. js/occlude.js (pure functions, tests/occlude.test.mjs): lines
of sight from the camera to sample points of the shown and the lowest floor of each entered building (z >= 17.5) and to the route; a
building one of them passes below its roof is drawn flat (layers campus-bldg-occ, -line; feature property occ_id). js/app.js
updateOccluders: at most every 120 ms while the view moves (about 3 ms), a building gets its height back 0.4 s after it is out of the way.
Names of other buildings that would lie over the entered buildings' stacked floors on screen are hidden (label box against the hull of
the floors); label anchors are now one point per building (source campus-bldg-pt), so a name no longer appears twice at a tile edge.
The other floors' faint walls (walls-3d-other) are drawn last: drawn before the selected floor they cut holes into it (depth test).
Pixel check over 6 buildings x 6 directions: room points not shown clearly 141 -> 2 of 918 (former release -> this one); names over
room points 100 -> 0 of 908. 2D is unchanged.

## Round 15 (2026-12-23): 3D view, a wide clear corridor around the entered building

Round 14 only flattened buildings that a line of sight passes through; low neighbours (N), buildings behind (DP) and close to the
viewer stayed extruded and crowded the floors. Now, with a building entered (z >= 17.5), every other building whose footprint touches the
view corridor is flat, whatever its height: from the viewer (as wide as the target there), over the entered building with at least 20 m on both
sides, to 100 m behind it, widening with the perspective (js/occlude.js corridor, buildingsIn; `CORRIDOR` in js/app.js sets both
distances). Each entered building has its own corridor. Routes keep the round 14 rule (only buildings that hide part of the line), so a
long route does not flatten the whole campus.

## Round 16 (2026-12-23): laser scan of a building: photo view and camera window

Request: use a coloured point cloud (.laz) of P Building for (a) a photorealistic 3D view next to 2D and 3D, with the surroundings as far as
captured, and (b) a camera-like window in the menu that shows what a walker sees on the route, moved by GPS or by a slider on the elevation
profile.

Scans (Emesent Hovermap ST with Aura, 2026-12-23; `gis/plans/P_scan/`, never published): both floors and the surroundings (449 M points), first
floor and a loop around the building (81 M points, 231 photos), a small one at the main entrance (26 M points, 41 photos). They have no map
coordinates; that does not matter.

- `scripts/pointcloud/prepare.py` (on the PC that holds a large scan): one point per 1.5 cm voxel, near measurements count more. Aura gives points
  its camera did not see the colour 32/32/32: they count for the shape only.
- `locate.py`: finds the scan's place on the app's plan from its walls (floor heights, main direction, correlation, point to line). The plan of P
  Building is 0.5 % too long east-west and its cross walls are turned by 0.9 degrees against reality (all three scans agree); the scan is stretched
  the same way, so that rooms, routes and pictures coincide. Median distance to the plan's walls 3 - 4 cm.
- `build_cloud.py` (config.yaml beside it) -> `data/pointcloud/<code>/` (points and walls of the photo view since Round 17: see there): per floor, public rooms only: point tiles in three levels of detail (9 /
  4.5 / 2.2 cm), without loose points seen through glass or from far away; level 0: the building from outside and its surroundings up to 45 m away
  (32 / 16 / 8 cm, ground picture 4 cm), heights over the ground because the map is flat, leaves cleaned of the sky's colour; behind the scanned
  facade, which has gaps and no roof, a plain body: the floors' outlines, as high and in the colour the scan measured. Points and photo are cut
  to one rectangle around the building (config `outdoor.area`: Stefan's screenshot of 2026-12-24, 122 x 89 m).
- `aerial.py` (called by build_cloud.py; alone in seconds for another photo): an aerial photo without map coordinates (Stefan, 2026-12-24;
  `gis/plans/P_scan/ML-P-roof.png`, 12 cm per pixel, from the state's SAPPA atlas, published with his OK) as the building's roof and as the ground wherever the scan has none. It finds the scan's own
  picture of the ground in the photo: scale and place roughly, then small pieces, then the affine map most of them agree on (340 of 491 pieces,
  median 9 cm). Brightness and tint follow the scan's ground, near its edges also locally; the scan's ground fades into the photo over 1.5 m.
  Roof: main roof (the plan's outline, set back from the walls), what stands on it and the canopies (config `aerial.roof`: corners read from the
  photo, heights measured in the scan) as a few hundred triangles that show the photo; upright sides in the roof's colour, lit as in the photo.
- `floors.py`: picture of the whole floor from above, all rooms (Stefan, 2026-12-24: no artificial fill, the scan's own floor): rooms the scanner
  was in as scanned (only the floor's surface, nothing that stands on it); in the others the floor in front of their door goes on (its measured
  colour, the scan's carpet structure).
- `photos.py`: the scanner's 360 degree photos as pictures for the camera window: turned with their pose, a common error of the camera's mounting
  and each photo's own small one taken out by laying photo edges on point edges; what the scanner's body or a person hides (a quarter of each
  photo) is filled from the neighbouring photos through the points' distances, nearest photo first, each piece's tone led over to what is there
  already; the sky from photos that look another way. The distances are closed at narrow gaps, their borders straightened, surfaces smoothed.
  Places without a photo get a picture drawn from the points, if these cover at least 70 % of it.
- Privacy in the photos: people (found with YOLOX, Apache 2.0) taken out, except those on posters (config `posters`); private rooms seen through
  doors and panes and near cars blurred; door plates keep their room number, the text beside it (staff names) is emptied (`names.py`: white strips
  1.46 - 1.59 m over the floor; found in one picture, known in all). People who stood outside during one scan are taken out of its points by
  comparing it with the first scan (config `passers`).
- (a) `js/cloud.js`: MapLibre custom layer, no library. Points facing away from the viewer are left out, so near walls do not hide the
  corridor. Switch 2D / 3D / Photo instead of the 3D button on a campus with a scanned building.
  From outside or inside (Stefan, 2026-12-24): the photo view shows the building from outside with its surroundings, at any zoom, also close up;
  nothing switches by itself. Pointing at the building (touch: a tap) opens its card with "Enter building"; only this, or choosing a room in the
  search, shows the scanned floor, then alone on the plain map. Outside again: zoom out past the building view (17.5), right click / long press in
  the building and "Exit building" (new, below "Route from here" / "Route to here"; also in 2D and 3D), or the x of the floor row. A building
  that the app itself had entered (start view, route) is entered again when the photo view is switched off.
  Inside, rooms have no category colours and no numbers (Stefan, 2026-12-23): the number of the room under the pointer (touch: tapped) is shown;
  start and destination are markers at the height of their floor.
- (b) `js/walkview.js` (drawing), `js/walk.js` (geometry, no DOM): the best photos (near, looking the walker's way) are drawn as reliefs and
  blended, the route lies on the floor, the current step above. In rooms without a scan it waits at the door for up to 7 m; outdoors it works
  within 6 m of a photo. GPS: fixes better than 25 m, snapped to the route; indoors the slider. Phones: the sheet is as tall as picture, profile and
  slider together need; the map keeps at least 40 % of the screen (without the camera window 50 %, as before).
- A building gets its scan with `"scans": ["P"]` in data/campuses.json; `?scan=P` tries it before that. Without a scan nothing changes and
  nothing is requested.

What the scan corrected in the app's data of P Building (scripts/build_data.py OUTSIDE_DOORS, PASSAGES; the scanner walked through all of them):
two entrances that the plan import had taken for doors between rooms (main entrance south-west beside the reception, side door north-east) and four
doorways between corridors (L1 P1-72 / P1-73; L2 P2-62 / P2-63, P2-63 / P2-64, P2-64 / P2-65). All 17,020 room pairs: 35.6 % -> 28.8 % pass a room, 59.7 -> 50.2 s
on average, 899 pairs more than a minute faster (P2-29 to P2-30: 134 -> 6 s). Two footpaths that OpenStreetMap lacks (scripts/app/config.yaml
outdoor.extra_ways: from the crossing to the main entrance south-west; along the east side from the lane to the path in the north), so that routes run where
one walks and where the pictures are: footpath south-west to P1-10: 116 -> 42 s. Ground heights at the seven entrances: only the north-east one has a step
(13 cm; build_data.py STEPPED, graph.json stepped_entrances, edge kind entrance_steps: not on step-free routes), the others are level or have a ramp.

Routes stay in corridors (Stefan, 2026-12-23), all buildings: passing through a room costs 120 s once in the route search (js/router.js
PASS_ROOM_S), however far one walks in it; shown times stay walking times. All indoor buildings (sample of 8,030 pairs): 28 % fewer rooms passed, 5.7 s longer
on average, at most 198 s. A price per metre was tried first and dropped: whoever had to cross a room left it by the nearest door and walked round
the building.

Acceptance: `node tests/scan_check.mjs` passes on the real scan; alignment: at least 60 % of the wall points within 12 cm; no web file over 5 MB;
no point outside public rooms; every published picture looked at; ui_check and live_check pass; smooth on Stefan's phone (his check).
Publishing P Building's corridors: approved by Stefan, 2026-12-23; published after his look at the final build, 2026-12-24.

Aerial photo and area: Stefan, 2026-12-24 ("use the entire provided aerial image", then "cut the point cloud and the aerial image to the extent in
the attached screenshot").

Open: level 2 has no photos yet (its pictures are drawn from the points until the photos of the two-floor scan are exported), stairs (pictures only on
level floor).

## Round 17 (2026-12-24): the photo view in detail

Request (Stefan): outside the points are too coarse and too big; inside more resolution or a schematic form, and the small things (chairs, tables,
bins) back.

- **Walls and facade are pictures now, not points** (`scripts/pointcloud/surfaces.py`): every edge of the plan moves to where the scan has the wall
  (corners follow), and the points on it become a picture (indoors 1.5 cm per pixel up to 2.3 m, outside 2 cm), all of a level on one sheet with
  transparent openings: sharp at any zoom, 0.9 MB for the whole building. Small gaps are closed; panes and dark screens, which send no echo, become dark
  glass; open doors stay open. The scanner lit the same wall differently at every step: bare corridor walls get one colour (told from doors, boards and
  posters by depth and colour), rooms only an even light, the brick outside its usual colour. Outside, each wall is taken from the scan that saw more
  of it (config `scans: facade`). Walls are drawn only from the side they face, with a light top as thick as a wall.
- **Furniture and small things** (`things.py`): what the scan has in front of the walls and over the floor, at its full 1.5 cm. Each point moves onto
  the plane of its neighbours (the scan scatters by 1 - 2 cm), colours are evened out; thin veils (glass, reflections), scraps and what hangs from the
  ceiling go; what hangs on a wall is drawn only together with it. Therefore the photo view now also shows the teaching rooms (config `view_rooms`);
  offices, meeting and staff rooms and toilets stay bare floor, and the camera window stays with corridors and stairs.
- **Finer points everywhere** (`tiles.py`): a pyramid of four levels that each stand alone (indoors 12 / 6 / 3 / 1.5 cm, outside 32 / 16 / 8 / 4 cm;
  before: 9 / 4.5 / 2.2 and 32 / 16 / 8 cm, added up). A point is the mean of its little cube, so there is no grain. 2.6 - 3.2 bytes per point (before 6.6),
  25 M points in 77 MB; all files of P Building: 137 MB (before 117).
  `js/cloud.js` takes at each place the level whose points lie about a pixel apart on the screen, the nearest places first, at most 3.5 M points (phones
  1.2 M), shows coarser or finer tiles until the right ones are there, and frees what has not been drawn for long. Plants are drawn as small
  leaves when close.
- **A route is never hidden:** while one is shown, the walls of the scanned floor are see-through. Street names, which lay on the photographed road,
  are off in the photo view from zoom 18 on.
- Outside: glaring, black and violet points in plants and trunks take the colour around them; cars of which the scan has only a strip are left out
  (config `outdoor.leave_out`).

Acceptance: `node tests/scan_check.mjs` passes (new: walls, finer points when closer, the route seen through the walls that stand before it); node tests
(tile format, choice of tiles); ui_check; no web file over 5 MB; every picture and room looked at. All met. Published with Stefan's
OK (2026-12-24), with the interiors of the ten teaching rooms in `view_rooms`.

## Round 18 (2026-12-29): splats and sharper pictures

Request (Stefan): research and design a better photo view with Gaussian splatting; then: start with the present photos (furniture in the photo view,
corridors in the camera window); no drone, trees and roof stay; next building to scan: Bonython Jubilee (BJ, City East).

- **Furniture as splats** (`scripts/pointcloud/splats.py`, `js/splats.js`): every point of the finest level (now 2 cm, before 1.5) and of the coarser ones
  becomes a small soft disc that lies in the surface of its neighbours, as large as the gap to them. Place, size and direction come from the laser
  points alone; nothing is trained. Four more bytes per point in the tile files (`tiles.py`, manifest `splats`). The browser lays them over each other
  from far to near; a worker sorts them (about 30 ms per million). Closed surfaces and smooth edges with fewer elements: at most 1.5 M at a time (phones
  0.5 M). Outside stays with points.
- **Place and direction of the 360 degree pictures** (`sharpen.py`): each picture is laid on the walls it shows; what is off is solved for as one small
  turn and shift per picture (0.4 degrees and 4 cm in the median, up to 1.2 degrees and 16 cm), its lenses' own errors piece by piece per wall.
- **Walls, facade, floors and paving from those pictures** (`sharpen.py`, config `fine`): 1 cm per pixel indoors, 1.25 cm outside, floors 1.25 / 2.5 cm.
  The fine detail comes from the picture that sees a place best, the slow colours stay those of the points, the bare wall keeps its one colour (no
  lamps, no shadows). Bricks, paving stones, signs, posters and doors can be made out; doors that stood open in the scan are closed if a picture shows
  them so. Only the published pictures are used, in which people, names and private rooms are already taken out. Walls without a picture near them
  (teaching rooms, level 2, some upper walls) stay as they were.
- **Camera window:** the pictures themselves are unchanged; the manifest now holds each one's correction and tone (`c`, `g`), which `js/walkview.js` applies.
- **Not done, with reasons:** trained splats. In the camera window they were tested at five places whose own picture was held back (20 views): today's
  window 19.5 dB, trained splats alone 18.5 dB, the corrected window 20.7 dB; trained splats in its gaps changed nothing (-0.1 dB). From above, trained
  splats look worse than the laser points (no camera ever looked from there). Finer depth pictures (+0.1 dB for 3 MB more) were left out as well.

Acceptance: node tests (new: tile format of splats); `node tests/scan_check.mjs P`; ui_check; no web file over 5 MB; every new wall and floor picture looked
at (people, names, private rooms). Design and field guide for further buildings: Claude Docs "Round 18: Gaussian splats for the photo view" and
"Field guide: scanning a building for AU Campus Navi".
