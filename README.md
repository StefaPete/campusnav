# campusnav - P Building navigation prototype

Static web prototype (desktop + mobile) to find any room in P Building
(Mawson Lakes campus, levels L1-L3) and route room to room across floors,
with a step-free option and a schematic 2.5D MapLibre view. Routing runs in
the browser; there is no backend. See [PLAN.md](PLAN.md) for scope and
acceptance criteria.

Repo: https://github.com/StefaPete/campusnav -
Site (once published): https://stefapete.github.io/campusnav/

Status: in development (PLAN.md step 1 done).

## Data
- Source: P Building indoor data (CAD-derived rooms, walls, doors, stairs;
  EPSG:7854), `P_Building_indoor_data.zip`, and floor plans
  `P_Building_floorplans.pdf`.
- Location: Box - TODO (add folder link).
- Raw inputs are not in this repo. Place them in the repo root, then unzip
  only `P_Building_indoor.gpkg` into `gis\`. `gis\raw_hashes.txt` records
  their SHA-256 hashes.
- `gis\edits.gpkg` holds human-reviewed doors and stair/lift connectors.
- The door/connector topology is a demo approximation (automated review), not surveyed.
- Web outputs in `data\` are EPSG:4326.

## Setup
Create a conda env from `environment.yml` (or reuse any env with geopandas,
shapely 2, pyogrio and pyyaml), point `CAMPUSNAV_PYTHON` at its python.exe
and copy the config:
```
conda env create -f environment.yml
$env:CAMPUSNAV_PYTHON = "<env folder>\python.exe"
copy config.example.yaml config.yaml
```
Node.js >= 20 is needed for tests.

Check the setup with
`powershell -ExecutionPolicy Bypass -File scripts\project_check.ps1`.

## Web app
Plain HTML/CSS/ES modules (`index.html`, `css\`, `js\`, `data\`); no build
step and no external tiles or CDNs at runtime. Map library: MapLibre GL JS
6.21.0 (BSD-3-Clause), vendored unmodified from the npm package `dist\` in
`vendor\maplibre-gl\` (`maplibre-gl.mjs`, `maplibre-gl-worker.mjs`,
`maplibre-gl.css`, `LICENSE.txt`).

Serve locally from the repo root: `python -m http.server 8000`, then open
http://localhost:8000/. Use my location needs https or localhost.

## Usage
TODO (build, test, serve and publish; added in PLAN.md step 5).

## Licence
MIT - see [LICENSE](LICENSE).
