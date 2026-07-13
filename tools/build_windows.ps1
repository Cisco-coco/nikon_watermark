[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$Console,
    [switch]$BuildInstaller
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot '.venv-win\Scripts\python.exe'
if (-not (Test-Path $Python)) {
    $SystemPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    if (-not (Test-Path $SystemPython)) {
        throw 'CPython 3.12 x64 is required. Install it before running this build.'
    }
    & $SystemPython -m venv (Join-Path $ProjectRoot '.venv-win')
}

Write-Host '[1/6] Installing locked build dependencies...'
& $Python -m pip install -r (Join-Path $ProjectRoot 'requirements-dev.lock')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

Write-Host '[2/6] Verifying ExifTool runtime...'
& (Join-Path $PSScriptRoot 'fetch_exiftool.ps1')
if ($LASTEXITCODE -ne 0) { throw 'ExifTool provisioning failed.' }

if (-not $SkipTests) {
    Write-Host '[3/6] Running tests...'
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
} else {
    Write-Host '[3/6] Tests skipped by request.'
}

Write-Host '[4/6] Building PyInstaller onedir application...'
$env:NIKON_WATERMARK_CONSOLE = if ($Console) { '1' } else { '0' }
try {
    & $Python -m PyInstaller 'nikon-watermark.spec' --clean --noconfirm
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
} finally {
    Remove-Item Env:NIKON_WATERMARK_CONSOLE -ErrorAction SilentlyContinue
}

$Distribution = Join-Path $ProjectRoot 'dist\NikonWatermark'
$Executable = Join-Path $Distribution 'NikonWatermark.exe'
$Internal = Join-Path $Distribution '_internal'
$Required = @(
    $Executable,
    (Join-Path $Internal 'templates\index.html'),
    (Join-Path $Internal 'static\vendor\tailwindcss.js'),
    (Join-Path $Internal 'exiftool\exiftool.exe'),
    (Join-Path $Internal 'exiftool\exiftool_files')
)
foreach ($Path in $Required) {
    if (-not (Test-Path $Path)) { throw "Missing packaged resource: $Path" }
}

Copy-Item 'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md' -Destination $Distribution -Force

Write-Host '[5/6] Creating portable ZIP and checksum...'
$ArtifactRoot = Join-Path $ProjectRoot 'artifacts'
New-Item -ItemType Directory -Force -Path $ArtifactRoot | Out-Null
$PortableZip = Join-Path $ArtifactRoot 'NikonWatermark-1.1.0-win64-portable.zip'
if (Test-Path $PortableZip) { Remove-Item -LiteralPath $PortableZip -Force }
Compress-Archive -Path $Distribution -DestinationPath $PortableZip -CompressionLevel Optimal
Get-FileHash -Algorithm SHA256 $PortableZip |
    Format-List |
    Out-File (Join-Path $ArtifactRoot 'NikonWatermark-1.1.0-win64-portable.sha256.txt') -Encoding UTF8

if ($BuildInstaller) {
    Write-Host '[6/6] Building installer...'
    $IsccCandidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    $Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Iscc) { throw 'Inno Setup 6 was not found.' }
    & $Iscc (Join-Path $ProjectRoot 'installer\NikonWatermark.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Installer build failed.' }
} else {
    Write-Host '[6/6] Installer build skipped.'
}

Write-Host "Build complete: $Executable"
