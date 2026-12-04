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

## Constraints
- Stack and safety rules as in AGENTS.md. Reuse existing dependencies.
- No server, database, bundler, CI or new services.

## Completion report format
TASK SUMMARY / FILES CHANGED (created, modified, deleted) / VERIFICATION
(commands run, passed, failed, not run) / DATA SAFETY (original data changed?
external uploads?) / KNOWN ISSUES / HOW TO RUN / STATUS (criteria met:
yes / partly / no)
