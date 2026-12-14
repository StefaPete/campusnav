# Single verification command: raw-data hashes, data build + QA, data validity,
# node tests and the headless-browser UI check. Prints one summary table.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\verify.ps1 [-Port 8765]
# Python defaults to $env:CAMPUSNAV_PYTHON, else python on PATH (activated env).
# UI check needs Chrome or Edge ($env:CHROME_PATH or the standard install folders).
# Exit code 1 if any check failed.
param(
    [int]$Port = 8765,
    [string]$Python = $(if ($env:CAMPUSNAV_PYTHON) { $env:CAMPUSNAV_PYTHON } else { 'python' })
)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$results = New-Object System.Collections.Generic.List[object]
function Add-Result($check, $status, $detail) {
    $results.Add([pscustomobject]@{ Check = $check; Status = $status; Detail = $detail })
}
function Get-LastLine($text, $pattern) { ($text -split "`r?`n" | Where-Object { $_ -match $pattern } | Select-Object -Last 1) }
$hasPython = [bool](Get-Command $Python -ErrorAction SilentlyContinue)
$hasNode = [bool](Get-Command node -ErrorAction SilentlyContinue)

# 1. Raw inputs unchanged
$hashFile = Join-Path $root 'gis\raw_hashes.txt'
if (Test-Path $hashFile) {
    $bad = @(); $n = 0
    foreach ($line in Get-Content $hashFile) {
        if (-not $line.Trim()) { continue }
        $hash, $rel = $line -split '\s+', 2
        $n++
        if (-not (Test-Path (Join-Path $root $rel))) { $bad += "$rel (missing)" }
        elseif ((Get-FileHash (Join-Path $root $rel) -Algorithm SHA256).Hash -ne $hash) { $bad += "$rel (changed)" }
    }
    if ($bad.Count) { Add-Result 'raw inputs unchanged (SHA-256)' 'failed' ($bad -join ', ') }
    else { Add-Result 'raw inputs unchanged (SHA-256)' 'passed' "$n files" }
} else { Add-Result 'raw inputs unchanged (SHA-256)' 'not run' 'gis\raw_hashes.txt missing' }

# 2. Build data + QA (rewrites data\ and gis\qa_report.md; reads gis\edits.gpkg)
if ($hasPython) {
    $out = & $Python -I scripts\build_data.py 2>&1 | Out-String
    $status = if ($LASTEXITCODE -eq 0) { 'passed' } else { 'failed' }
    Add-Result 'build_data.py + QA' $status (Get-LastLine $out '^QA|Error|exit|failed')
} else { Add-Result 'build_data.py + QA' 'not run' "$Python not found; set CAMPUSNAV_PYTHON" }

if ($hasNode) {
    # 3. Data validity
    $out = node tests/data_check.mjs 2>&1 | Out-String
    Add-Result 'data validity (tests\data_check.mjs)' $(if ($LASTEXITCODE -eq 0) { 'passed' } else { 'failed' }) `
        ((Get-LastLine $out 'data_check:') + ' ' + (($out -split "`r?`n" | Where-Object { $_ -like 'FAIL*' }) -join '; '))

    # 4. Unit tests (router fixtures, search)
    $out = node --test 2>&1 | Out-String
    $nodeOk = ($LASTEXITCODE -eq 0)
    $pass = Get-LastLine $out '^\S+ pass \d+'; $fail = Get-LastLine $out '^\S+ fail \d+'
    $pyBad = @()  # Python plan tests (synthetic, no plan data): room_partition, import_models, regularise
    if ($hasPython) {
        foreach ($t in 'test_room_partition', 'test_import_models', 'test_regularise') {
            & $Python -I "scripts/plans/tests/$t.py" *> $null
            if ($LASTEXITCODE -ne 0) { $pyBad += $t }
        }
    }
    Add-Result 'node --test' $(if ($nodeOk -and -not $pyBad) { 'passed' } else { 'failed' }) "$($pass -replace '^\S+ ','') $($fail -replace '^\S+ ','')$(if ($hasPython) { '; python plan tests ' + $(if ($pyBad) { 'failed: ' + ($pyBad -join ', ') } else { '3/3' }) })"

    # 5. UI check against a local static server (scripts/serve.py: Range requests for PMTiles)
    if ($hasPython) {
        $server = Start-Process $Python -ArgumentList 'scripts/serve.py', $Port, '--bind', '127.0.0.1', '-d', "`"$root`"" `
            -PassThru -WindowStyle Hidden
        try {
            $up = $false
            for ($i = 0; $i -lt 40 -and -not $up; $i++) {
                try { $up = (Invoke-WebRequest "http://127.0.0.1:$Port/index.html" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 }
                catch { Start-Sleep -Milliseconds 250 }
            }
            if (-not $up) { Add-Result 'UI check (tests\ui_check.mjs)' 'not run' "local server on port $Port did not start" }
            else {
                $out = node tests/ui_check.mjs "http://127.0.0.1:$Port/" 2>&1 | Out-String
                $code = $LASTEXITCODE
                $fails = ($out -split "`r?`n" | Where-Object { $_ -like 'FAIL*' -or $_ -like 'WARN*' -or $_ -like 'FPS*' }) -join '; '
                $status = switch ($code) { 0 { 'passed' } 2 { 'not run' } default { 'failed' } }
                $detail = (Get-LastLine $out 'ui_check:|NOT RUN') -replace '; screenshots in.*', ''
                Add-Result 'UI check (tests\ui_check.mjs)' $status "$detail $fails".Trim()
            }
        } finally {
            Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
        }
    } else { Add-Result 'UI check (tests\ui_check.mjs)' 'not run' 'no Python for the local server' }
} else {
    foreach ($c in 'data validity (tests\data_check.mjs)', 'node --test', 'UI check (tests\ui_check.mjs)') {
        Add-Result $c 'not run' 'node not on PATH (need >= 22 for the UI check, >= 20 otherwise)'
    }
}

$results | Format-Table -AutoSize -Wrap
$failed = @($results | Where-Object Status -eq 'failed').Count
"verify: {0} passed, {1} failed, {2} not run" -f @($results | Where-Object Status -eq 'passed').Count, $failed,
    @($results | Where-Object Status -eq 'not run').Count
if ($failed) { exit 1 } else { exit 0 }
