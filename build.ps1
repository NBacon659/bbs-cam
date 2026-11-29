# Builds dist\BBS-Cam-Setup-<version>.exe.
#
#   .\build.ps1              tests, package, self-test the packaged app, build the installer
#   .\build.ps1 -SkipTests
#
# Needs: the project venv (pip install -r requirements.txt -r requirements-build.txt) and NSIS 3.
param([switch]$SkipTests)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$build = Join-Path $root "build"
$dist = Join-Path $root "dist"

$makensis = (Get-Command makensis -ErrorAction SilentlyContinue).Source
if (-not $makensis) { $makensis = "${env:ProgramFiles(x86)}\NSIS\makensis.exe" }
if (-not (Test-Path $makensis)) { throw "NSIS not found. Install it from https://nsis.sourceforge.io" }

function Invoke-Step([string]$What, [scriptblock]$Do) {
    Write-Host "== $What" -ForegroundColor Cyan
    & $Do
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

Push-Location $root
try {
    $version = (& $py -c "import bbs_cam; print(bbs_cam.__version__)").Trim()
    Write-Host "BBS-Cam $version"

    if (-not $SkipTests) {
        Invoke-Step "Tests" { & $py -W ignore -m unittest discover -s tests }
    }

    if (Test-Path $build) { Remove-Item $build -Recurse -Force }
    New-Item -ItemType Directory -Force $build, $dist | Out-Null

    Invoke-Step "Package the app" {
        & $py -m PyInstaller "installer\bbs-cam.spec" --noconfirm --log-level WARN `
            --distpath "$build\dist" --workpath "$build\work"
    }

    Write-Host "== Self-test of the packaged app" -ForegroundColor Cyan
    $report = Join-Path $build "selftest.txt"
    $run = Start-Process "$build\dist\BBS-Cam\BBS-Cam.exe" -ArgumentList "--selftest", "`"$report`"" -Wait -PassThru
    $result = if (Test-Path $report) { Get-Content $report -Raw } else { "no report written" }
    if ($run.ExitCode -ne 0 -or $result -ne "OK") { throw "Packaged app failed its self-test: $result" }

    Invoke-Step "Third-party notices" { & $py "tools\make_notices.py" "$build\THIRD-PARTY-NOTICES.txt" }

    # License page = our terms followed by the full GPL text, with Windows line endings.
    $text = (Get-Content "installer\terms.txt" -Raw) + (Get-Content "installer\licenses\GPL-2.0.txt" -Raw)
    $text = ($text -replace "`r`n", "`n") -replace "`n", "`r`n"
    [IO.File]::WriteAllText("$build\license.txt", $text, [Text.Encoding]::ASCII)

    Invoke-Step "Installer" {
        & $makensis /V2 "/DVERSION=$version" "/DSOURCE=$build\dist\BBS-Cam" "/DBUILD=$build" "installer\bbs-cam.nsi"
    }

    $setup = Join-Path $dist "BBS-Cam-Setup-$version.exe"
    $hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
    "$hash  BBS-Cam-Setup-$version.exe" | Set-Content "$setup.sha256" -Encoding ascii
    Write-Host ""
    Write-Host "Built $setup" -ForegroundColor Green
    Write-Host ("  {0:N1} MB   SHA-256 {1}" -f ((Get-Item $setup).Length / 1MB), $hash)
}
finally {
    Pop-Location
}
