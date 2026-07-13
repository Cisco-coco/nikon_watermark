[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$Console,
    [switch]$BuildInstaller,
    [string]$PythonExecutable
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $ProjectRoot

function Test-Python312X64 {
    param([Parameter(Mandatory = $true)][string]$Candidate)

    if (-not (Test-Path -LiteralPath $Candidate -PathType Leaf)) {
        return $false
    }

    try {
        & $Candidate -c "import struct, sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8 else 1)" *> $null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

$VenvRoot = Join-Path $ProjectRoot '.venv-win'
$Python = Join-Path $VenvRoot 'Scripts\python.exe'
if (Test-Path -LiteralPath $Python -PathType Leaf) {
    if (-not (Test-Python312X64 $Python)) {
        throw 'The existing .venv-win is not using CPython 3.12 x64. Remove it and run the build again.'
    }
} else {
    $Candidates = [System.Collections.Generic.List[string]]::new()
    if ($PythonExecutable) {
        $Candidates.Add($PythonExecutable)
    }

    $SetupPythonRoot = [Environment]::GetEnvironmentVariable('pythonLocation')
    if ($SetupPythonRoot) {
        $Candidates.Add((Join-Path $SetupPythonRoot 'python.exe'))
    }

    $LocalAppData = [Environment]::GetEnvironmentVariable('LOCALAPPDATA')
    if ($LocalAppData) {
        $Candidates.Add((Join-Path $LocalAppData 'Programs\Python\Python312\python.exe'))
    }

    Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue |
        ForEach-Object { $Candidates.Add($_.Source) }

    $SystemPython = $Candidates |
        Select-Object -Unique |
        Where-Object { Test-Python312X64 $_ } |
        Select-Object -First 1
    if (-not $SystemPython) {
        throw 'CPython 3.12 x64 is required. Install it or pass -PythonExecutable with its python.exe path.'
    }

    Write-Host "Creating .venv-win with $SystemPython"
    & $SystemPython -m venv $VenvRoot
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create .venv-win.' }
}

Write-Host '[1/7] Installing locked build dependencies...'
& $Python -m pip install -r (Join-Path $ProjectRoot 'requirements-dev.lock')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

Write-Host '[2/7] Verifying ExifTool runtime...'
& (Join-Path $PSScriptRoot 'fetch_exiftool.ps1')
if ($LASTEXITCODE -ne 0) { throw 'ExifTool provisioning failed.' }

if (-not $SkipTests) {
    Write-Host '[3/7] Running tests...'
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
} else {
    Write-Host '[3/7] Tests skipped by request.'
}

Write-Host '[4/7] Building PyInstaller onedir application...'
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

Write-Host '[5/7] Smoke-testing frozen application...'
$SmokeProcess = Start-Process `
    -FilePath $Executable `
    -ArgumentList '--smoke-test' `
    -WindowStyle Hidden `
    -PassThru
$SmokeExited = $SmokeProcess.WaitForExit(30000)
if (-not $SmokeExited) {
    Stop-Process -Id $SmokeProcess.Id -Force -ErrorAction SilentlyContinue
    throw 'Frozen application smoke test timed out.'
}
if ($SmokeProcess.ExitCode -ne 0) {
    throw "Frozen application smoke test failed with exit code $($SmokeProcess.ExitCode)."
}

Copy-Item 'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md' -Destination $Distribution -Force

Write-Host '[6/7] Creating portable ZIP and checksum...'
$ArtifactRoot = Join-Path $ProjectRoot 'artifacts'
New-Item -ItemType Directory -Force -Path $ArtifactRoot | Out-Null
$PortableZip = Join-Path $ArtifactRoot 'NikonWatermark-1.1.0-win64-portable.zip'
if (Test-Path $PortableZip) { Remove-Item -LiteralPath $PortableZip -Force }
Compress-Archive -Path $Distribution -DestinationPath $PortableZip -CompressionLevel Optimal
Get-FileHash -Algorithm SHA256 $PortableZip |
    Format-List |
    Out-File (Join-Path $ArtifactRoot 'NikonWatermark-1.1.0-win64-portable.sha256.txt') -Encoding UTF8

if ($BuildInstaller) {
    Write-Host '[7/7] Building installer...'
    $IsccCandidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    $Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Iscc) { throw 'Inno Setup 6 was not found.' }
    & $Iscc (Join-Path $ProjectRoot 'installer\NikonWatermark.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Installer build failed.' }
} else {
    Write-Host '[7/7] Installer build skipped.'
}

Write-Host "Build complete: $Executable"
