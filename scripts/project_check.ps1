# Project health check: project files, Python env, Node, raw-data hashes,
# and public-repo hygiene of everything Git would commit.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\project_check.ps1 [-Python <python.exe>]
# Python defaults to $env:CAMPUSNAV_PYTHON, else python on PATH (activated env).
# Exit code 1 if any check FAILs. WARN items need a human look before pushing.
param(
    [string]$Python = $(if ($env:CAMPUSNAV_PYTHON) { $env:CAMPUSNAV_PYTHON } else { 'python' })
)

$root = Split-Path -Parent $PSScriptRoot
$results = New-Object System.Collections.Generic.List[object]
function Add-Result($check, $status, $detail) {
    $results.Add([pscustomobject]@{ Check = $check; Status = $status; Detail = $detail })
}

# Project files
$required = 'AGENTS.md', 'CLAUDE.md', 'PLAN.md', 'README.md', 'LICENSE', '.gitignore',
            'environment.yml', 'config.example.yaml', 'gis\raw_hashes.txt'
$missing = @($required | Where-Object { -not (Test-Path (Join-Path $root $_)) })
if ($missing.Count) { Add-Result 'project files' 'FAIL' ('missing: ' + ($missing -join ', ')) }
else { Add-Result 'project files' 'PASS' "$($required.Count) present" }

if (Test-Path (Join-Path $root 'config.yaml')) { Add-Result 'config.yaml' 'PASS' 'present' }
else { Add-Result 'config.yaml' 'WARN' 'missing; copy config.example.yaml' }

# Python env (geopandas, shapely 2, pyogrio, pyyaml; footprints: pymupdf, mercantile, scipy, matplotlib, requests)
$pyCode = "import sys, geopandas, shapely, pyogrio, yaml, pymupdf, mercantile, scipy, matplotlib, requests; " +
          "assert int(shapely.__version__.split('.')[0]) >= 2, 'shapely < 2'; " +
          "print('python', sys.version.split()[0], 'geopandas', geopandas.__version__, " +
          "'shapely', shapely.__version__, 'pyogrio', pyogrio.__version__)"
if (Get-Command $Python -ErrorAction SilentlyContinue) {
    $out = & $Python -I -c $pyCode 2>$null
    if ($LASTEXITCODE -eq 0) { Add-Result 'python env' 'PASS' "$out" }
    else { Add-Result 'python env' 'FAIL' "$Python cannot import geopandas/shapely>=2/pyogrio/yaml/pymupdf/mercantile/scipy/matplotlib/requests" }
} else { Add-Result 'python env' 'FAIL' "$Python not found; set CAMPUSNAV_PYTHON or activate the env" }

# Node >= 20
if (Get-Command node -ErrorAction SilentlyContinue) {
    $v = "$(node --version)".Trim()
    if ([int]($v.TrimStart('v').Split('.')[0]) -ge 20) { Add-Result 'node' 'PASS' $v }
    else { Add-Result 'node' 'FAIL' "$v (need >= 20)" }
} else { Add-Result 'node' 'FAIL' 'node not on PATH (need >= 20)' }

# Raw inputs unchanged
$hashFile = Join-Path $root 'gis\raw_hashes.txt'
if (Test-Path $hashFile) {
    $bad = @(); $n = 0
    foreach ($line in Get-Content $hashFile) {
        if (-not $line.Trim()) { continue }
        $hash, $rel = $line -split '\s+', 2
        $path = Join-Path $root $rel
        $n++
        if (-not (Test-Path $path)) { $bad += "$rel (missing)" }
        elseif ((Get-FileHash $path -Algorithm SHA256).Hash -ne $hash) { $bad += "$rel (changed)" }
    }
    if ($bad.Count) { Add-Result 'raw hashes' 'FAIL' ($bad -join ', ') }
    else { Add-Result 'raw hashes' 'PASS' "$n files unchanged" }
} else { Add-Result 'raw hashes' 'SKIP' 'gis\raw_hashes.txt missing' }

# Public-repo hygiene of committable files (tracked + untracked, not ignored)
if (-not (Test-Path (Join-Path $root '.git'))) {
    Add-Result 'git' 'FAIL' 'not a Git repository'
} else {
    $files = @(git -C $root ls-files --cached --others --exclude-standard |
               Where-Object { Test-Path (Join-Path $root $_) })
    Add-Result 'git' 'PASS' "$($files.Count) committable files"

    $raw = @($files | Where-Object { $_ -match '^(P/|gis/P_Building_indoor\.gpkg$|config\.yaml$)|\.(zip|pdf)$' })
    if ($raw.Count) { Add-Result 'raw data excluded' 'FAIL' ($raw -join ', ') }
    else { Add-Result 'raw data excluded' 'PASS' 'no raw inputs or config.yaml committable' }

    # Phase 2 footprints: inputs, work folder, PDF renders, footprint GeoPackages incl. manual AOIs (except
    # split_manual), lookup CSVs, QA reports / label checks (gis/footprints/qa/: codes and names) and the web
    # GeoJSONs (campus-map content: blocked until the map owner agrees)
    $fp = @($files | Where-Object {
        $_ -match '^data/(campusMap_PDF|3dCityModel|DEM)/|^gis/footprints/_work/|^gis/footprints/.*\.png$|^data/campus_buildings\.geojson$|^data/campus/[^/]+/buildings\.geojson$|^data/campus_boundaries\.geojson$|^gis/footprints/lookup/.*\.csv$|^gis/footprints/qa/|^tools/' -or
        $_ -match '^gis/footprints/.*\.geojson$' -or
        ($_ -match '^gis/footprints/.*\.gpkg$' -and $_ -notmatch '_split_manual\.gpkg$') })
    if ($fp.Count) { Add-Result 'footprint data excluded' 'FAIL' ($fp -join ', ') }
    else { Add-Result 'footprint data excluded' 'PASS' 'no map PDFs/renders, 3D model, work files, footprint gpkg, QA reports or web GeoJSON committable' }

    # Phase 3a publication rule (2026-12-09): plan-derived City West indoor app data only (EPSG:4326, tier-2 rooms
    # generic); never plan PDFs, renders, local plan outputs or plan-sheet coordinates
    $lst = Join-Path ([IO.Path]::GetTempPath()) 'campusnav_committable.txt'
    $files | Set-Content -LiteralPath $lst -Encoding utf8
    $chk = & $Python -I (Join-Path $root 'scripts\plans\check_indoor_publish.py') $lst 2>&1 | Select-Object -Last 1
    Remove-Item -LiteralPath $lst -ErrorAction SilentlyContinue
    if ("$chk" -match '^PASS (.*)') { Add-Result 'plan-derived indoor data' 'PASS' $Matches[1] }
    else { Add-Result 'plan-derived indoor data' 'FAIL' "$chk" }

    # Phase 2c public building data (ODbL, committable): every campus file present and committable, allowed fields
    # only (no campus codes / names / statuses), OSM / MS geometry only; gis/p_anchor.json committable
    $pubFields = @('src_id', 'geom_src', 'osm_name', 'floors', 'floors_src', 'height_m', 'height_src', 'ground_m',
                   'ground_src', 'has_indoor', 'extrude_m', 'extrude_src', 'roof_ahd', 'ground_ctr_m')  # Phase 2e: DEM-derived
    $pubBad = @()
    $pubFiles = @(Get-ChildItem (Join-Path $root 'data\campus') -Filter buildings_public.geojson -Recurse -ErrorAction SilentlyContinue)
    foreach ($f in $pubFiles) {
        $rel = 'data/campus/' + $f.Directory.Name + '/buildings_public.geojson'
        if ($files -notcontains $rel) { $pubBad += "$rel (not committable)"; continue }
        $j = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        $keys = @($j.features | ForEach-Object { $_.properties.PSObject.Properties.Name } | Sort-Object -Unique)
        $extra = @($keys | Where-Object { $pubFields -notcontains $_ })
        $src = @($j.features | Where-Object { @('OSM', 'MS') -notcontains $_.properties.geom_src })
        if ($extra.Count) { $pubBad += "$rel extra fields: $($extra -join ' ')" }
        if ($src.Count) { $pubBad += "$rel $($src.Count) features not OSM / MS" }
    }
    if ($files -notcontains 'gis/p_anchor.json') { $pubBad += 'gis/p_anchor.json not committable' }
    if (-not $pubFiles.Count) { Add-Result 'public building data' 'WARN' 'no data/campus/<ID>/buildings_public.geojson (run build_app_data.py --steps buildings)' }
    elseif ($pubBad.Count) { Add-Result 'public building data' 'FAIL' ($pubBad -join '; ') }
    else { Add-Result 'public building data' 'PASS' "$($pubFiles.Count) buildings_public.geojson (OSM / MS, allowed fields) and gis/p_anchor.json committable" }

    # Phase 2b tile archives (published, PLAN.md Phase 2b): explicit exemption list, each < 50 MB
    $tileExempt = @('data/basemap/overview.pmtiles', 'data/basemap/campus.pmtiles', 'data/terrain.pmtiles', 'data/terrain_3d.pmtiles')
    $size = { (Get-Item -LiteralPath (Join-Path $root $args[0])).Length }
    $big = @($files | Where-Object { (& $size $_) -gt 5MB -and $tileExempt -notcontains $_ })
    $bigTiles = @($files | Where-Object { $tileExempt -contains $_ -and (& $size $_) -gt 50MB })
    if ($big.Count -or $bigTiles.Count) { Add-Result 'files > 5 MB' 'FAIL' (($big + $bigTiles) -join ', ') }
    else {
        $ex = ($files | Where-Object { $tileExempt -contains $_ } | ForEach-Object { '{0} {1:N1} MB' -f $_, ((& $size $_) / 1MB) }) -join ', '
        Add-Result 'files > 5 MB' 'PASS' $(if ($ex) { "none; exempt (< 50 MB): $ex" } else { 'none' })
    }

    $text = @($files | Where-Object {
        $_ -match '\.(md|txt|csv|ya?ml|json|geojson|js|mjs|html|css|py|ps1)$|^\.gitignore$' -and
        $_ -ne 'scripts/project_check.ps1' -and
        $_ -notlike 'vendor/*' } | ForEach-Object { Join-Path $root $_ })  # vendor: unmodified third-party dist
    $secretRx = '(?i)(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}'
    $personalRx = '[A-Za-z]:\\[A-Za-z]|[\w.+-]+@[\w-]+\.[\w.]+|' + [regex]::Escape($env:USERNAME)
    if ($text.Count) {
        $secrets = @(Select-String -Path $text -Pattern $secretRx)
        $personal = @(Select-String -Path $text -Pattern $personalRx)
    } else { $secrets = @(); $personal = @() }
    $fmt = { ($args[0] | ForEach-Object { "$($_.Path.Substring($root.Length + 1)):$($_.LineNumber)" }) -join ', ' }
    if ($secrets.Count) { Add-Result 'credentials' 'FAIL' (& $fmt $secrets) }
    else { Add-Result 'credentials' 'PASS' "$($text.Count) text files scanned" }
    if ($personal.Count) { Add-Result 'local paths / personal info' 'WARN' (& $fmt $personal) }
    else { Add-Result 'local paths / personal info' 'PASS' 'none found' }
}

$results | Format-Table -AutoSize -Wrap
$fail = @($results | Where-Object Status -eq 'FAIL').Count
"{0} checks: {1} pass, {2} fail, {3} warn, {4} skip" -f $results.Count,
    @($results | Where-Object Status -eq 'PASS').Count, $fail,
    @($results | Where-Object Status -eq 'WARN').Count,
    @($results | Where-Object Status -eq 'SKIP').Count
if ($fail) { exit 1 } else { exit 0 }
