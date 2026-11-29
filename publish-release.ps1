# Publish a built BBS-Cam installer as a GitHub release.
#
#   powershell -ExecutionPolicy Bypass -File publish-release.ps1 [-NotesFile notes.md]
#
# Run it after build.ps1, from an up-to-date main. It:
#   1. reads the version from bbs_cam/__init__.py (__version__) and finds
#      dist\BBS-Cam-Setup-<version>.exe;
#   2. writes dist\SHA256SUMS.txt for it;
#   3. creates release v<version> in the repo, tagged at main and marked latest.
#      Installed apps look there for updates and see it at their next launch.
#
# Needs the GitHub CLI (gh), signed in with access to the repo.

param(
    [string]$NotesFile = '',
    [string]$Repo = 'NBacon659/bbs-cam'
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$version = (Select-String -Path 'bbs_cam\__init__.py' -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
$tag = "v$version"
$name = "BBS-Cam-Setup-$version.exe"
$exe = Join-Path $PSScriptRoot "dist\$name"
if (-not (Test-Path $exe)) { throw "No $name in dist. Run build.ps1 first." }

$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne 'main') { throw "Publish from main (you are on $branch)." }
if (git status --porcelain) { throw 'Uncommitted changes. Commit them and rebuild first.' }
git fetch -q origin
$sha = (git rev-parse HEAD).Trim()
if ($sha -ne (git rev-parse origin/main).Trim()) { throw 'Local main differs from origin/main. Pull or push first.' }

$hash = (Get-FileHash -Algorithm SHA256 $exe).Hash.ToLower()
$sums = Join-Path $PSScriptRoot 'dist\SHA256SUMS.txt'
"$hash  $name" | Set-Content -Encoding ascii -NoNewline $sums
Add-Content -Encoding ascii -Path $sums -Value ''

if (-not $NotesFile) {
    $NotesFile = Join-Path $env:TEMP "bbs-cam-notes-$version.md"
    @"
BBS-Cam $version for Windows 10/11 (64-bit): use your iPhone as a webcam.

**Already installed?** BBS-Cam offers this update the next time it opens: click **Update now**. Your phone stays paired. (Version 1.0.0 only shows a link: download **$name** below and run it over your install.)

**New install:** download **$name** below and run it. If Windows says "Windows protected your PC", click **More info > Run anyway**. You also need a virtual camera driver: OBS Studio (includes one) or Unity Capture.

To check the download, compare ``Get-FileHash $name`` with ``SHA256SUMS.txt``.
"@ | Set-Content -Encoding utf8 $NotesFile
}

$title = "BBS-Cam $version"
gh release create $tag $exe $sums --repo $Repo --target $sha --title $title --notes-file $NotesFile --latest
if ($LASTEXITCODE -ne 0) { throw "Creating the release in $Repo failed." }

"Published $tag ($hash)"
"  https://github.com/$Repo/releases/tag/$tag"
