<#
Builds the portable folder and zip:

    dist\SwordsOfJusticeHunter\                     the app, ready to run
    dist\SwordsOfJusticeHunter-<version>-win64.zip  the same, zipped for a release

    .\packaging\build.ps1 -FFmpeg "C:\Program Files\ffmpeg\bin\ffmpeg.exe"   # a local ffmpeg
    .\packaging\build.ps1 -DownloadFFmpeg                                     # BtbN's GPL build (needs gh)

ffmpeg must be a GPL build: clips are written with libx264. Its LICENSE goes next to it.
#>
param(
    [string]$FFmpeg = "",
    [switch]$DownloadFFmpeg
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$version = (uv run --no-sync python -c "import sojhunter; print(sojhunter.__version__)").Trim()
if ($env:GITHUB_REF_TYPE -eq "tag" -and $env:GITHUB_REF_NAME -ne "v$version") {
    throw "tag $env:GITHUB_REF_NAME does not match the version in src/sojhunter/__init__.py ($version)"
}
Write-Host "Building Swords of Justice Hunter $version"

uv sync --locked --group build
uv run pyinstaller --noconfirm --clean --distpath dist --workpath build packaging/sojhunter.spec
$app = Join-Path $root "dist\SwordsOfJusticeHunter"

# ---- ffmpeg
$ffDir = New-Item -ItemType Directory -Force (Join-Path $app "ffmpeg")
if ($DownloadFFmpeg) {
    $tmp = Join-Path $root "build\ffmpeg-download"
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force $tmp | Out-Null
    # Newest release branch (nX.Y), static GPL build for 64-bit Windows.
    $assets = (gh release view latest -R BtbN/FFmpeg-Builds --json assets | ConvertFrom-Json).assets
    $pick = $assets | ForEach-Object {
        if ($_.name -match '^ffmpeg-n(\d+)\.(\d+)-latest-win64-gpl-\d+\.\d+\.zip$') {
            [pscustomobject]@{ Name = $_.name; Version = [version]"$($Matches[1]).$($Matches[2])" }
        }
    } | Sort-Object Version -Descending | Select-Object -First 1
    if (-not $pick) { throw "no ffmpeg GPL release build found in BtbN/FFmpeg-Builds" }
    Write-Host "ffmpeg: $($pick.Name)"
    gh release download latest -R BtbN/FFmpeg-Builds -p $pick.Name -D $tmp
    Expand-Archive (Join-Path $tmp $pick.Name) -DestinationPath $tmp
    $src = Get-ChildItem $tmp -Directory | Select-Object -First 1
    Copy-Item (Join-Path $src.FullName "bin\ffmpeg.exe") $ffDir
    Copy-Item (Join-Path $src.FullName "LICENSE.txt") (Join-Path $ffDir "LICENSE.txt")
    Set-Content (Join-Path $ffDir "SOURCE.txt") "ffmpeg $($pick.Name) from https://github.com/BtbN/FFmpeg-Builds (sources: https://ffmpeg.org/download.html#get-sources)"
} elseif ($FFmpeg) {
    Copy-Item $FFmpeg $ffDir
    $lic = Get-ChildItem (Split-Path (Split-Path $FFmpeg -Parent) -Parent) -File |
        Where-Object { $_.Name -match '^(LICENSE|COPYING)' } | Select-Object -First 1
    if (-not $lic) { throw "no LICENSE next to ${FFmpeg}: the ffmpeg license must ship with it" }
    Copy-Item $lic.FullName (Join-Path $ffDir "LICENSE.txt")
    $first = (& $FFmpeg -hide_banner -version | Select-Object -First 1)
    Set-Content (Join-Path $ffDir "SOURCE.txt") "$first (sources: https://ffmpeg.org/download.html#get-sources)"
} else {
    throw "pass -FFmpeg <path to ffmpeg.exe> or -DownloadFFmpeg"
}

# ---- launcher and docs
Copy-Item "packaging\Swords of Justice Hunter (log).cmd" $app
foreach ($doc in "LICENSE", "NOTICE.md", "README.md", "README.es.md") {
    if (Test-Path $doc) { Copy-Item $doc $app }
}

# ---- check the build works without Python or hardware, then ship it without the test's data
$exe = Join-Path $app "Swords of Justice Hunter.exe"
$p = Start-Process $exe -ArgumentList "--self-test" -Wait -PassThru
if ($p.ExitCode -ne 0) {
    Get-Content (Join-Path $app "data\logs\*.log")
    throw "self-test failed (exit $($p.ExitCode))"
}
Write-Host "self-test passed"
Remove-Item (Join-Path $app "data") -Recurse -Force

$zip = Join-Path $root "dist\SwordsOfJusticeHunter-$version-win64.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path $app -DestinationPath $zip
Write-Host "Built $zip ($([math]::Round((Get-Item $zip).Length / 1MB)) MB)"
