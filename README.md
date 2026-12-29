# campusnav - AU Campus Navi (Adelaide University indoor navigation app, prototype)

Prototype - not an official university service.

Static web prototype (desktop + mobile) to find any room in P Building
(Mawson Lakes campus, levels L1-L3) and route room to room across floors,
with a step-free option and a schematic 2.5D MapLibre view. Routing runs in
the browser; there is no backend. See [PLAN.md](PLAN.md) for scope and
acceptance criteria.

- Live site: https://stefapete.github.io/campusnav/
- Repo: https://github.com/StefaPete/campusnav

## Using the app
- Search by room number (`P2-43`, `2-43`, `243`) or name; pick a result to
  jump to its floor. Building codes and names of the campus are found too
  (`P` lists P Building first, then rooms).
- Campus view (zoomed out) shows the campus buildings in 3D with their
  codes; P is pink ("indoor map"). Zoom in, or click P and **Enter
  building**, for the building view: floors, rooms and the floor rail; other
  buildings fade. Clicking a building shows its code, name and floors
  (provisional; "estimated" where only a default is known). Buildings are
  drawn at least 3 m high. **Contours** shows the height lines (Waite only).
- Tap a room on the visible floor, then **Go here** or **Start here**.
- **Use my location** (outdoors, https only) starts from the nearest L1
  entrance. Indoors or with poor GPS accuracy it asks you to choose a start.
- **Step-free** avoids stairs. The lift serves L1-L2 only, so step-free routes
  to or from L3 do not exist and the app says so.
- The floor rail (L1-L3) switches floors; floors on the route are marked.
  Steps that change floor switch the map to that floor. **3D** tilts the map
  and extrudes the walls of the visible floor.
- Deep links: `?from=P1-70&to=P2-28&stepfree=1` (room numbers or room ids).

## Data and provenance
- Source: P Building indoor data (CAD-derived rooms, walls, doors, stairs;
  EPSG:7854) in `P_Building_indoor_data.zip`, and floor plans in
  `P_Building_floorplans.pdf`.
- Location: Box - TODO (add folder link).
- Raw inputs are not in this repo. Place them in the repo root, then unzip
  only `P_Building_indoor.gpkg` into `gis\`. `gis\raw_hashes.txt` records
  their SHA-256 hashes; `verify.ps1` checks them.
- `gis\edits.gpkg` holds the reviewed doors, openings, entrances and
  stair/lift connectors (`edits_candidates.gpkg` = the original automatic
  candidates, `review_log.csv` and `review_graph.png` = the review record).
- **The door/connector topology is a demo approximation from an automated
  review, not surveyed.** Do not rely on it for real wayfinding or
  accessibility decisions.
- Web outputs in `data\` are EPSG:4326 and published with the site.

**Published vs local only (Phase 2 / 2b / 2c):**

| Published in the repo | Local only (gitignored, backed up in Box) |
|---|---|
| Public building footprints `data\campus\<ID>\buildings_public.geojson`: raw OpenStreetMap ways and Microsoft footprints, OSM names, heights / floors estimated from OSM / MS (ODbL 1.0, see below) | Full building data with campus codes and names `data\campus\<ID>\buildings.geojson` (the app uses it when present) |
| `gis\p_anchor.json` (P re-anchor transform; reference footprint © OpenStreetMap contributors, ODbL) | Anchor review layers `gis\qa\p_anchor_review.gpkg` |
| Base map `data\basemap\` (© OpenStreetMap contributors, ODbL; Protomaps) | Campus building data derived from the campus maps: `data\campus\<ID>\buildings.geojson` (incl. `ground_m`), `data\campus_buildings.geojson`, `gis\footprints\*_buildings*.gpkg` |
| Terrain `data\terrain*.pmtiles`, contours `data\campus\WAITE\contours.geojson`, `data\dem_coverage.geojson` (ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA)) | Building codes and names: `gis\footprints\lookup\*.csv` |
| `data\campuses.json` (campus list, bbox, centre) and the P Building pilot data | Campus boundaries: `gis\footprints\AOI\*_AOI_boundary_manual.gpkg`, `data\campus_boundaries.geojson` |

Why: building footprints, codes, names and the manual AOIs are derived from
the campus map PDFs, whose owner has not yet agreed to publication. The app
loads `buildings.geojson` if present, else `buildings_public.geojson` (the
published site: OSM names, no codes, floors marked "estimated"), else no
campus buildings; base map, terrain, contours and the indoor map always load.

`buildings_public.geojson` holds no campus-map content: for each footprint
building the raw OSM way or MS footprint named in its `ref_ids` (merged
shapes split back into their OSM ways, split shapes back to one way,
PDF-only shapes dropped), the OSM `name`, floors only from OSM
`building:levels` or estimated from OSM / MS heights, `ground_m` from the
DEM and `has_indoor` (P, from the indoor outline). Overlaps are resolved:
OSM before MS, larger before smaller, each next footprint clipped to what
is not yet covered, dropped if less than half (or 10 m2) remains; changes
listed in the app-data QA report. Fields: `src_id`,
`geom_src`, `osm_name`, `floors`, `floors_src`, `height_m`, `height_src`,
`ground_m`, `ground_src`, `has_indoor`, `extrude_m`, `extrude_src`
(checked by `tests\data_check.mjs` and `scripts\project_check.ps1`). Which
buildings are included follows the campus footprint selection (campus AOI +
100 m buffer); the AOI polygon itself is not published.

Building data licence: the footprints are © OpenStreetMap contributors and
Microsoft Global ML Building Footprints, both under the Open Database
Licence (ODbL 1.0); `buildings_public.geojson` is a derived database under
ODbL 1.0 (share-alike; attribution as below). Attribution, also in the app
(attribution control and its "Data & attribution" note):
> Buildings © OpenStreetMap contributors, Microsoft Building Footprints (ODbL) Whyalla and Mount Gambier are out of scope for this app.

## Setup
Create a conda env from `environment.yml` (or reuse any env with geopandas,
shapely 2, pyogrio and pyyaml), point `CAMPUSNAV_PYTHON` at its python.exe
and copy the config:
```
conda env create -f environment.yml
$env:CAMPUSNAV_PYTHON = "<env folder>\python.exe"
copy config.example.yaml config.yaml
```
Node.js >= 20 runs the tests (>= 22 for the browser check). The browser
check uses an installed Chrome or Edge (or `$env:CHROME_PATH`).

Check the setup with
`powershell -ExecutionPolicy Bypass -File scripts\project_check.ps1`
(tools, raw-data hashes and public-repo hygiene of committable files).

## Build
```
& $env:CAMPUSNAV_PYTHON scripts\build_data.py
```
Reads `gis\P_Building_indoor.gpkg` and the reviewed `gis\edits.gpkg`, builds
the routing graph (visibility graph per room, stairs 15 s/floor, lift
30 s + 10 s/floor, walking 1.2 m/s), writes `gis\qa_report.md` and the web
files in `data\`. Exits with code 1 if a QA check fails (for example a
numbered room not connected, or a flagged review row still `auto`).

The P plans are re-anchored onto P's OpenStreetMap footprint (way/80334987)
by a rigid fit (rotation + translation, scale 1): `scripts\fit_plan.py`
writes `gis\p_anchor.json`, and `build_data.py` moves every exported
coordinate by it (the graph is built in the raw frame, so routes are
identical). `build_data.py --no-anchor` (or `enabled: false` in the JSON)
builds the raw positions. The fit QA is in `gis\qa_report.md`; review
layers for QGIS go to `gis\qa\p_anchor_review.gpkg` (local). Heights in
`data\` start at the L1 floor: z_floor 0 / 4 / 8 m (raw 18 / 22 / 26 m,
`z_raw_offset` 18 in `levels.json`). The reference footprint in
`p_anchor.json` is © OpenStreetMap contributors, ODbL.

`build_data.py --candidates` created `gis\edits.gpkg` once for review; it
refuses to overwrite it.

## Test and verify
```
node --test                                   # router fixtures + search
powershell -ExecutionPolicy Bypass -File scripts\verify.ps1
```
`verify.ps1` is the single verification command: raw-input hashes, build +
QA, data validity (`tests\data_check.mjs`), `node --test`, and a
headless-browser check of the app (`tests\ui_check.mjs`, desktop and 390 px
mobile, simulated GPS). It prints one passed / failed / not run summary.

After a push, `node tests\live_check.mjs` checks the published site (on
demand only, not in `verify.ps1`): base map, hillshade, contours and public
buildings load, PMTiles answer with HTTP 206, no requests leave the site
except the expected 404 for the local-only `buildings.geojson`, the P indoor
map and routing fixtures work, and the Data & attribution note opens
(desktop and 390 px screenshots in a temporary folder).

## Serve locally
```
python scripts\serve.py 8000
```
Open http://localhost:8000/. `scripts\serve.py` is the standard-library static
server plus HTTP Range support, which the PMTiles base map and terrain need
(`python -m http.server` does not support Range). `?campus=WAITE` opens a
campus directly. To try it on a phone on the same Wi-Fi, add
`--bind 0.0.0.0` and open `http://<PC address>:8000/`. Browsers only allow
location on https or localhost, so Use my location works on the published
site but not over a LAN address.

## Publish (GitHub Pages)
The site is the repo root of `main` (`.nojekyll` makes Pages serve files
as-is). Before pushing, run `verify.ps1` and the public-repo safety check
(`project_check.ps1`), then `git push origin main`. Pages is enabled in the
repo settings: Settings > Pages > Deploy from a branch > `main` / root.

## Web app
Plain HTML/CSS/ES modules (`index.html`, `css\`, `js\`, `data\`); no build
step and no external tiles or CDNs at runtime. Routing: own A* in
`js\router.js` over `data\graph.json`; edges are an edge table
(source, target, cost, seconds, kind) that can be loaded into pgRouting.
Routes avoid walking through rooms: inside a room the search cost is seconds
x 1 (circulation, stairs, lifts), 2 (tier-1 rooms >= 30 m2), 5 (smaller
tier-1 rooms) or 10 (tier-2 staff-only / service rooms), set in
`scripts\app\config.yaml` (routing); the start and end rooms cost their
seconds (`edge_rooms` in graph.json). Displayed times are real walking
seconds.

Map library: MapLibre GL JS 6.21.0 (BSD-3-Clause), vendored unmodified from
the npm package `dist\` in `vendor\maplibre-gl\` (`maplibre-gl.mjs`,
`maplibre-gl-worker.mjs`, `maplibre-gl.css`, `LICENSE.txt`). PMTiles reader:
pmtiles 4.5.0 (BSD-3-Clause), `dist/pmtiles.js` (IIFE build) vendored
unmodified in `vendor\pmtiles\` (see `VERSION.txt`).

## Base map, terrain and contours (Phase 2b)
A campus selector in the panel (`?campus=<ID>`) moves between CITY_EAST,
CITY_WEST, MAWSON_LAKES, MAGILL, WAITE and ROSEWORTHY (`enabled` in
`data\campuses.json`; all six since Phase 2d). The start campus is: a room
link (`?from` / `?to`) opens Mawson Lakes, else `?campus=`, else the last
campus (browser storage), else Mawson Lakes. Switching flies to the campus
and clears From / To: there is no navigation between campuses, and search
covers the selected campus only (rooms only at Mawson Lakes). Per campus
the map centre stays inside the campus outer boundary (`bbox`) and you can
zoom out two levels beyond the zoom at which the campus outline (`aoi_bbox`)
just fits the visible map area (the window without the side panel or the
phone's bottom sheet; Phase 2g, `min_zoom_extra_levels` 2.0); a campus opens
with the whole outline in view. Recomputed when the window or phone
orientation changes (`js\limits.js`).
Max tilt 50 deg; 3D terrain at Waite and City East. Use my location tells you when
you are outside the selected campus and offers a switch when you are on
another one. The map has
a light-grey vector base map, hillshade (faded out below the campus fit zoom)
and, at Waite, contours; **3D** also turns on
the terrain. All files are local (`data\`), read by HTTP range requests.
Built by `scripts\app\build_app_data.py` (settings in
`scripts\app\config.yaml`; see PLAN.md Phase 2b):
```
python scripts\app\build_app_data.py                   # all steps
python scripts\app\build_app_data.py --steps terrain contours campuses
```
QA: `gis\footprints\qa\app_data_report.md` (DEM gaps per campus, sizes).

| Component | Version / date | Licence | Source |
|---|---|---|---|
| Base map tiles (`data\basemap\*.pmtiles`) | Protomaps daily build 2026-12-07 (`20261207.pmtiles`), extracted 2026-12-07 | ODbL 1.0 (OpenStreetMap data) | https://build.protomaps.com/ |
| Glyphs (`data\basemap\glyphs\`, Noto Sans Regular / Medium / Italic, ranges 0-255, 256-511, 8192-8447) | protomaps/basemaps-assets commit 028c18f (2025-10-31), downloaded 2026-12-07 | SIL OFL 1.1 (`glyphs\OFL.txt`) | https://github.com/protomaps/basemaps-assets |
| Sprites (`data\basemap\sprites\grayscale*`) | same commit | MIT (derived from tangrams/icons) | same |
| go-pmtiles CLI (`tools\bin\`, build only, gitignored) | v1.31.2 | BSD-3-Clause | https://github.com/protomaps/go-pmtiles |
| pmtiles.js (`vendor\pmtiles\`) | 4.5.0 | BSD-3-Clause | npm `pmtiles` |
| Building footprints (`data\campus\<ID>\buildings_public.geojson`) | OSM via Overpass and Microsoft Global ML Building Footprints tiles, fetched by `scripts\footprints\` (Phase 2) | ODbL 1.0 | https://www.openstreetmap.org/copyright, https://github.com/microsoft/GlobalMLBuildingFootprints |
| Elevation (`data\terrain*.pmtiles`, `data\campus\<ID>\contours.geojson`) | DEMs in `data\DEM\` (0.5 m, AHD), obtained via ELVIS | ELVIS terms of use; no licence restriction for this use | ELVIS (Elevation Information System, Geoscience Australia / Digital Earth Australia); custodian DEW / Location SA |

Elevation sources: LiDAR DEMs obtained via ELVIS (Elevation Information
System, Geoscience Australia / Digital Earth Australia), surveys
AdelaideMetro2026 and MiddleBeach2021 (Roseworthy); custodian Department for
Environment and Water (DEW) / Location SA. Used under the ELVIS terms; no
licence restriction for this use. Attribution (also shown in the app's
attribution control):
> Elevation: ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA)

Base map attribution: © OpenStreetMap contributors (ODbL), Protomaps.

Terrain notes: terrain covers each campus region (aoi_dem) ∩ DEM. Raster-dem
tiles cannot be transparent in MapLibre, so pixels outside the DEM are
gap-filled (smooth surface, not elevation data); `terrain.pmtiles` (hillshade)
holds only tiles that touch the DEM, `terrain_3d.pmtiles` adds a gap-filled
skirt so the 3D view has no cliffs at the data edge. `data\dem_coverage.geojson`
shows, per campus, where terrain and contours are elevation data. Campus building
files (`data\campus\<ID>\buildings.geojson`, step `buildings`: `ground_m` = median
DEM inside the footprint, null if the DEM covers < 50 % of it) are derived from the
campus maps: built locally, not published until the map owner agrees; the app works
without them. The lookup CSVs (`gis\footprints\lookup\`), the manual AOIs
(`gis\footprints\AOI\*_AOI_boundary_manual.gpkg`) and `data\campus_boundaries.geojson`
are not in git either (campus-map content); they are backed up outside git (Box).
The app takes each campus's bbox and centre from `data\campuses.json`.

## Known issues
- A dark wedge near P1-11 on L1: dense CAD wall linework renders as solid fill.
- Room labels show only when zoomed in (zoom >= 18.6).
- In the 3D view, extruded walls can hide short parts of the route line.
- The two unnamed spaces have the source room ids `L2-nan` and `L3-nan`;
  they are routable but not searchable.

## Campus footprints (Phase 2, in progress)
`scripts\footprints\` builds building footprints for all Adelaide University
campuses (campus AOI + 100 m buffer; campus, building number and name,
floors) from the campus map PDFs, Microsoft GlobalMLBuildingFootprints and
OpenStreetMap. See [PLAN.md](PLAN.md) (Phase 2) and
[scripts/footprints/README.md](scripts/footprints/README.md).
Inputs (`data\campusMap_PDF\`, `data\3dCityModel\`) and the work folder
`gis\footprints\_work\` are not in the repo.
```
python scripts\footprints\tests\run_synthetic.py      # offline pipeline test
cd scripts\footprints
python run_pipeline.py --campus MAWSON_LAKES --steps 01 02 03
```
The web file `data\campus_buildings.geojson` is built locally only: it is not
published until the owner of the campus maps agrees.

Attribution (applies once `data\campus_buildings.geojson` is published):
> Campus building footprints: derived from Microsoft Building Footprints
> (https://github.com/microsoft/GlobalMLBuildingFootprints) and
> © OpenStreetMap contributors, both under the Open Database License (ODbL
> 1.0, https://opendatacommons.org/licenses/odbl/1-0/); building numbers and
> names from the Adelaide University campus maps. The footprint data file is
> available under the ODbL; the code in this repo remains MIT.

## Indoor from floor plan PDFs (Phase 3a, in progress, local only)
`scripts\plans\` converts the City West Building Records plan PDFs (vector,
1:200 by the scale bar) into rooms, walls, doors, stairs, lifts and a routing
graph per building, fitted to the building's OpenStreetMap footprint. See
[PLAN.md](PLAN.md) (Phase 3a). `plan_pdf.py` reads a sheet into line work in
metres; `kaurna_slice1.py` builds Kaurna (K) levels 02-04:
```
python scripts\plans\kaurna_slice1.py
```
The plan PDFs (`data\floorplans\`) and all outputs (`gis\plans\`: GeoPackage,
graph, QA report, label CSV) are not in the repo: plan-derived geometry is
not published.

For hand edits, `scripts\plans\kaurna_qgis.py` (run with a QGIS install's
`python-qgis.bat`) builds the local QGIS project `gis\plans\kaurna\K_edit.qgz`:
per level the editing background, rooms coloured by area match, walls, doors
and the edit layers, with snapping on walls and split lines. Rooms are built
automatically (PLAN.md Phase 3a targets); the edit layers are only for
future manual overrides.

Other City West buildings use the same steps, configured per building in
the local `gis\plans\<code>\config.yaml` (sheets, scale, ground and fit level,
sheets with text as outlines):
```
python scripts\plans\build_building.py DP --labels-csv   # label CSV skeletons (text-as-outline sheets)
python scripts\plans\build_building.py DP                # rooms, doors, graph, targets report
python scripts\plans\indoor_web.py                       # app files of all listed buildings
```
`indoor_web.py` writes `data\campus\CITY_WEST\indoor\` (published, EPSG:4326
only; tier-2 rooms as generic blocks without id or name). The app merges every
building's graph into the City West walking network through its entrances.

## Laser scan of a building (Rounds 16 to 18)

Coloured SLAM or terrestrial scans (.laz) and the scanner's 360 degree photos go to `gis\plans\P_scan\` (never published). The scan needs no map
coordinates: its place is found by fitting its walls to the app's floor plan. A second environment holds the packages:

```
conda create -n campusnav-scan -c conda-forge python=3.12 geopandas scipy pyyaml laspy lazrs-python numba pillow opencv onnxruntime "shapely>=2.1"
python scripts\pointcloud\prepare.py gis\plans\P_scan\<folder>\<scan>.laz    # only for scans over a few hundred MB: 1.5 cm copy in parts
python scripts\pointcloud\build_cloud.py                                      # writes data\pointcloud\P\
python scripts\pointcloud\aerial.py                                           # only the aerial photo again (roof, ground without scan)
node tests\scan_check.mjs P                                                  # checks both views in a browser
```

`scripts\pointcloud\config.yaml` lists the scans and says which rooms are published: `keep_categories` (corridors, stairs) in both views, `view_rooms`
(teaching rooms) only in the photo view, of all others the bare floor. It also holds the height of the door plates (staff names), the point spacing and
the picture sizes; the model that finds people in the photos is downloaded once (address in the config). `build_cloud.py` prints how well the scan fits,
the floor heights and the sizes, and writes contact sheets of the camera window's pictures to `gis\plans\P_scan\_work\check\`: look at them, at the
wall pictures (`data\pointcloud\P\L*_walls.webp`) and at every room in the photo view before publishing (people, number plates, screens, papers,
private rooms). `--no-panos` builds only the photo view (17 minutes) and keeps the camera window's pictures.
The last step (`sharpen.py`) measures how far each 360 degree picture is off the scan and gives walls, facade, floors and paving the pictures' detail: the
closer the pictures stand (every 0.5 m is good), the more of the building becomes sharp.
An aerial photo of the building (straight down, north up, a screenshot will do) beside the scans gives the roof and the ground the scan did not
see: name it in the config (`aerial`); it is fitted to the scan's ground by itself. Check that it may be published, and credit it in `index.html`.
Try a scan in the app with `?scan=P`; it goes live with `"scans": ["P"]` in `data\campuses.json`.

## Licence
MIT - see [LICENSE](LICENSE). MapLibre GL JS: BSD-3-Clause, see
`vendor\maplibre-gl\LICENSE.txt`. pmtiles.js: BSD-3-Clause. Base map data:
ODbL (© OpenStreetMap contributors); fonts: SIL OFL 1.1; elevation: see
"Base map, terrain and contours".

## Feedback

*Send feedback* opens an in-app form (problem / suggestion, description, optional public email; campus, map view, floor,
route and app version added). No account is needed: the form is protected by Cloudflare Turnstile (its script loads only when
the form opens) and posts to a Cloudflare Worker (source: `worker/` in
[StefaPete/campusnav-feedback](https://github.com/StefaPete/campusnav-feedback)), which verifies the Turnstile token, limits
submissions to 5 per hour per IP and files a public GitHub issue there. Users with a GitHub account can also use that repo's
issue forms directly.
All feedback, open and closed: <https://stefapete.github.io/campusnav-feedback/> (read only, public GitHub REST API, no tokens).
