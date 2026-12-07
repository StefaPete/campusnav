# campusnav - P Building navigation prototype

Static web prototype (desktop + mobile) to find any room in P Building
(Mawson Lakes campus, levels L1-L3) and route room to room across floors,
with a step-free option and a schematic 2.5D MapLibre view. Routing runs in
the browser; there is no backend. See [PLAN.md](PLAN.md) for scope and
acceptance criteria.

- Live site: https://stefapete.github.io/campusnav/
- Repo: https://github.com/StefaPete/campusnav

## Using the app
- Search by room number (`P2-43`, `2-43`, `243`) or name; pick a result to
  jump to its floor.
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

## Serve locally
```
python -m http.server 8000
```
Open http://localhost:8000/. To try it on a phone on the same Wi-Fi, add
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
Walking through offices and labs costs 3x in the search so routes prefer
corridors; displayed times are real walking seconds.

Map library: MapLibre GL JS 6.21.0 (BSD-3-Clause), vendored unmodified from
the npm package `dist\` in `vendor\maplibre-gl\` (`maplibre-gl.mjs`,
`maplibre-gl-worker.mjs`, `maplibre-gl.css`, `LICENSE.txt`).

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

## Licence
MIT - see [LICENSE](LICENSE). MapLibre GL JS: BSD-3-Clause, see
`vendor\maplibre-gl\LICENSE.txt`.
