[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Version = '13.59'
$ExpectedSha256 = '44b512b25af500724ba579d0a53c8fc5851628b692dd5e5d94ae4a15c2cba9ec'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ArtifactRoot = Join-Path $ProjectRoot 'artifacts'
$Archive = Join-Path $ArtifactRoot "exiftool-$($Version)_64.zip"
$Destination = Join-Path $ProjectRoot 'exiftool'
$DestinationExe = Join-Path $Destination 'exiftool.exe'
$DestinationFiles = Join-Path $Destination 'exiftool_files'
$VersionFile = Join-Path $Destination 'VERSION.txt'

function Test-InstalledExifTool {
    if (-not (Test-Path $DestinationExe) -or -not (Test-Path $DestinationFiles)) {
        return $false
    }
    try {
        $DetectedVersion = ((& $DestinationExe -ver 2>$null) | Out-String).Trim()
        return $LASTEXITCODE -eq 0 -and $DetectedVersion -eq $Version
    } catch {
        return $false
    }
}

if (-not $Force -and (Test-InstalledExifTool)) {
    Write-Host "ExifTool runtime already present: $Destination"
    exit 0
}

New-Item -ItemType Directory -Force -Path $ArtifactRoot | Out-Null
New-Item -ItemType Directory -Force -Path $Destination | Out-Null

$ValidArchive = $false
if (Test-Path $Archive) {
    $ExistingHash = (Get-FileHash -Algorithm SHA256 $Archive).Hash.ToLowerInvariant()
    $ValidArchive = $ExistingHash -eq $ExpectedSha256
}

if (-not $ValidArchive) {
    if (Test-Path $Archive) {
        Remove-Item -LiteralPath $Archive -Force
    }
    $Urls = @(
        "https://downloads.sourceforge.net/project/exiftool/exiftool-$($Version)_64.zip?download",
        "https://netactuate.dl.sourceforge.net/project/exiftool/exiftool-$($Version)_64.zip",
        "https://ixpeering.dl.sourceforge.net/project/exiftool/exiftool-$($Version)_64.zip",
        "https://pilotfiber.dl.sourceforge.net/project/exiftool/exiftool-$($Version)_64.zip"
    )
    $Curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    $PartialArchive = "$Archive.part"
    $Downloaded = $false
    foreach ($Url in $Urls) {
        try {
            Write-Host "Downloading ExifTool $Version from $Url"
            Remove-Item -LiteralPath $PartialArchive -Force -ErrorAction SilentlyContinue
            if ($Curl) {
                & $Curl.Source --location --fail --silent --show-error `
                    --retry 3 --retry-delay 2 --connect-timeout 20 --max-time 240 `
                    --output $PartialArchive $Url
                if ($LASTEXITCODE -ne 0) {
                    throw "curl exited with code $LASTEXITCODE"
                }
            } else {
                Invoke-WebRequest -Uri $Url -OutFile $PartialArchive -UseBasicParsing
            }
            $ActualHash = (Get-FileHash -Algorithm SHA256 $PartialArchive).Hash.ToLowerInvariant()
            if ($ActualHash -ne $ExpectedSha256) {
                throw "Checksum mismatch: $ActualHash"
            }
            Move-Item -LiteralPath $PartialArchive -Destination $Archive -Force
            $Downloaded = $true
            break
        } catch {
            Write-Warning $_.Exception.Message
            Remove-Item -LiteralPath $PartialArchive -Force -ErrorAction SilentlyContinue
        }
    }
    if (-not $Downloaded) {
        throw 'Unable to download a verified ExifTool Windows runtime.'
    }
}

$ExtractRoot = Join-Path $ArtifactRoot "exiftool-$Version-extracted"
$ResolvedArtifacts = [IO.Path]::GetFullPath($ArtifactRoot)
$ResolvedExtract = [IO.Path]::GetFullPath($ExtractRoot)
if (-not $ResolvedExtract.StartsWith($ResolvedArtifacts, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Unsafe extraction path: $ResolvedExtract"
}
if (Test-Path $ExtractRoot) {
    Remove-Item -LiteralPath $ExtractRoot -Recurse -Force
}
try {
    Expand-Archive -LiteralPath $Archive -DestinationPath $ExtractRoot -Force

    $PackageRoot = Get-ChildItem -LiteralPath $ExtractRoot -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName 'exiftool_files') } |
        Select-Object -First 1
    if (-not $PackageRoot) {
        throw 'Downloaded ExifTool archive has an unexpected structure.'
    }

    $PackagedExe = Get-ChildItem -LiteralPath $PackageRoot.FullName -File |
        Where-Object { $_.Name -like 'exiftool*.exe' } |
        Select-Object -First 1
    if (-not $PackagedExe) {
        throw 'Downloaded ExifTool archive does not contain an executable.'
    }

    Copy-Item -LiteralPath $PackagedExe.FullName -Destination $DestinationExe -Force
    if (Test-Path $DestinationFiles) {
        $ResolvedDestination = [IO.Path]::GetFullPath($DestinationFiles)
        if (-not $ResolvedDestination.StartsWith([IO.Path]::GetFullPath($Destination), [StringComparison]::OrdinalIgnoreCase)) {
            throw "Unsafe ExifTool destination: $ResolvedDestination"
        }
        Remove-Item -LiteralPath $DestinationFiles -Recurse -Force
    }
    Copy-Item -LiteralPath (Join-Path $PackageRoot.FullName 'exiftool_files') -Destination $DestinationFiles -Recurse

    @(
        "ExifTool $Version (Windows x64)",
        "Archive SHA-256: $ExpectedSha256",
        'Source: https://exiftool.org/'
    ) | Set-Content -LiteralPath $VersionFile -Encoding UTF8
} finally {
    if (Test-Path $ExtractRoot) {
        Remove-Item -LiteralPath $ExtractRoot -Recurse -Force
    }
}

if (-not (Test-InstalledExifTool)) {
    throw 'The installed ExifTool runtime failed its version check.'
}

Write-Host "ExifTool $Version installed in $Destination"
