# Project instructions - campusnav

## Objective and scope
- Build only the prototype defined in PLAN.md: a static web app for P Building
  (Mawson Lakes, 3 floors) with room search, tap-to-select, free start point,
  multi-floor and step-free routing in the browser, and a schematic 2.5D
  MapLibre view, hosted on GitHub Pages.
- Phase 2 (PLAN.md): campus building footprints for all Adelaide University
  campuses (campus AOI + 100 m buffer; campus, bldg_no, bldg_name, floors) and
  one <CAMPUS>_AOI_boundary.gpkg per campus, built by scripts\footprints\.
  The campus map PDF is authoritative where sources disagree.
- Phase 2d (PLAN.md): all app campuses with a campus selector and per-campus
  map limits. Permanent design rule: no navigation between campuses, now or
  later. Routing only within one campus; search covers the selected campus
  only.
- PLAN.md acceptance criteria are the definition of done. No extra features
  (no exploded-floor view, no indoor positioning, no booking data).
- Round 16 (PLAN.md): laser scans of buildings: a photo view of the 3D floor and a camera window on
  a route (GPS or slider moves it along the route; still no indoor positioning). Round 18: furniture as
  splats shaped by the laser points (not trained), walls and floors sharpened from the 360 degree pictures.

## Working directory
- Root: the repo root. Work inside it only.
- Read-only inputs, never edit, move or delete: P\, P_Building_indoor_data.zip,
  P_Building_floorplans.pdf, gis\P_Building_indoor.gpkg (unzipped once),
  data\campusMap_PDF\, data\3dCityModel\.
- Human-edited footprint inputs, scripts only read them:
  gis\footprints\AOI\<ID>_AOI_boundary_manual.gpkg,
  gis\footprints\_work\pdf\<stem>\page.png.points (QGIS GCPs),
  gis\footprints\manual\<ID>_split_manual.gpkg (code areas splitting shared
  map shapes) and gis\footprints\lookup\<ID>_building_lookup.csv.
- gis\edits.gpkg is edited by a human in QGIS. Scripts may create it once
  (--candidates); afterwards only read it. Never overwrite it.

## Stack (fixed)
- Data: Python 3 + geopandas/shapely 2/pyogrio from conda-forge, run as
  scripts\build_data.py. Process in EPSG:7854, write web files in EPSG:4326.
  Read input paths from config.yaml (template config.example.yaml); no
  hard-coded absolute paths; use pathlib.
- Footprints (Phase 2): scripts\footprints\ (steps s00-s08, run_pipeline.py,
  its own tracked config.yaml). Work CRS EPSG:8059 (GDA2020 / SA Lambert,
  state-wide; Whyalla is in MGA zone 53); web export EPSG:4326. Same conda
  env (environment.yml). Network at build time is approved for Phase 2 only:
  Overpass (OSM AOIs, building:levels) and MS GlobalMLBuildingFootprints tiles.
  Conflation rules in s06_conflate.py change only with my OK; tune config.
  Test: python scripts\footprints\tests\run_synthetic.py.
- Web: plain HTML/CSS/ES modules at the repo root (index.html, css\, js\,
  data\). MapLibre GL JS pinned in vendor\maplibre-gl\. No bundler, framework
  or npm runtime dependencies. No external tile service unless approved.
- Routing: own A* in js\router.js over data\graph.json. Keep edges in an
  edge-table shape (source, target, cost) so they can load into pgRouting.
- Tests: node --test (Node >= 20, built-in runner). No test frameworks.
- No server, database, Docker or CI.

## Building facts
- Floors L1/L2/L3, floor heights 18/22/26 m (L3 assumed).
- Lift P1-02 serves L1 and L2 only. Step-free routes to L3 do not exist;
  the app must say so clearly, not fail silently.
- Stairs: west P1-81 (L1-L2), east P1-80 (L1-L2), central P2-45/P3-01
  (L2-L3). Confirm in gis\edits.gpkg connectors layer.

## Efficient discovery
- Inspect once: shallow listing, PLAN.md, README.md, layer names via
  pyogrio.list_layers. Do not read full datasets; sample 5 features max.
- Do not open the .3ws scene, the zip contents beyond the GeoPackage, or the PDF.

## Implementation
- Follow PLAN.md steps in order; batch related changes.
- Smallest maintainable solution; no speculative abstraction or refactoring.

## Iteration and checkpoints (lean auto-continue)
- Within the agreed PLAN.md scope, keep going through steps and slices
  without asking when the next step is the plan's next step or your own
  recommendation and it is reversible. Pick the recommended option
  yourself; don't ask "shall I?".
- Fine without asking: fixes within the existing rules and thresholds;
  test fixes that don't weaken a check; new local checks; PLAN.md status
  updates; local commits after the safety check passes; a fallback for a
  failed assumption if it stays in scope and is reversible.
- Stop at a checkpoint only for:
  1. input only I can give (facts, files, QGIS edits, contact with other
     people or organisations);
  2. scope changes: new features or phases, new dependencies, services or
     network access beyond this file;
  3. changes to acceptance criteria, thresholds or design / build rules
     that alter accepted outputs (P, Mawson Lakes, published data), or
     that weaken a check;
  4. data safety: publishing plan-derived or PDF-traced data, raw inputs,
     anything destructive, push or deploy;
  5. the same issue failing after two attempts, or a finding that rules
     out the plan's approach with no in-scope fallback;
  6. a PLAN.md stop point, or a phase's acceptance criteria met.
- At a checkpoint: one report (PLAN.md completion format) plus a "Decided
  without asking" list (decision, why, how to revert). No interim reports
  between checkpoints.

## Data and filesystem safety
- No git stash/pop or other operations that swap working files while a
  build or tile job is running.
- Laser scans: raw .laz, photos and trajectories only in gis\plans\<code>_scan\ (gitignored). Only public
  rooms (scripts\pointcloud\config.yaml: keep_categories; view_rooms = teaching rooms, photo view only)
  reach data\pointcloud\, of all others only the bare floor. P Building: published with my OK (2026-12-24).
  Look at every picture before a new build of it is committed. Other buildings and further rooms:
  ask me first. Aerial photos: only with my OK and their credit line (index.html, Data & attribution).
- Build outputs go to data\ (web files), gis\qa_report.md,
  gis\p_anchor.json (P re-anchor parameters, committable),
  gis\qa\p_anchor_review.gpkg (anchor review layers, gitignored) and
  gis\edits.gpkg (first run only); footprints to gis\footprints\ and the one
  web file data\campus_buildings.geojson. Nothing else is written.
- Repo is public (github.com/StefaPete/campusnav, MIT). Raw CAD data, the
  zip, the PDFs, the 3D model, gis\P_Building_indoor.gpkg, the root
  config.yaml, gis\footprints\_work\ and footprint GeoPackages / PNGs stay
  gitignored. Never publish campus map PDFs or renders of them.
- data\campus_buildings.geojson is not committed until I confirm the map
  owner's OK for PDF-traced geometry; once published it is ODbL (MS, OSM).
- Public-repo safety check: credentials, partner data, personal info,
  files > 5 MB, local paths. Local commits: after the public-repo safety
  check passes, no need to ask. Push / deploy: ask me. Ask before creating
  the GitHub repo or enabling Pages.
- No credentials in the repo.

## Debugging and verification
- Reproduce before fixing; smallest fix; targeted re-run.
- After two failed attempts on the same issue, stop and report evidence.
- scripts\verify.ps1 is the single verification command.
- Report checks as run / passed / failed / not run.

## Completion
- Stop when PLAN.md criteria are met. Use the completion report format in
  PLAN.md. Never claim a check passed unless it ran.
