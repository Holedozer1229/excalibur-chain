# Build all release binaries and Inno Setup installer package
$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$version = "3.1.3"

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host "  Building All AetherionEXCAL Release Binaries" -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan

function Build-ReleaseExecutable {
    param([string]$Name, [string]$Spec)

    Write-Host "`nBuilding $Name..." -ForegroundColor Yellow
    & $python -m PyInstaller --clean --noconfirm $Spec
    if ($LASTEXITCODE -ne 0) { throw "Failed to build $Name." }
}

Build-ReleaseExecutable 'AetherionEXCAL.exe (main wallet and node)' 'AetherionEXCAL.spec'
Build-ReleaseExecutable 'EXCAL-Wallet.exe' 'EXCAL-Wallet.spec'
Build-ReleaseExecutable 'AetherionEXCAL-Beacon.exe (SkyNet Beacon)' 'AetherionEXCAL-Beacon.spec'
Build-ReleaseExecutable 'AetherionEXCAL-StratumMiner.exe' 'AetherionEXCAL-StratumMiner.spec'
Build-ReleaseExecutable 'AetherionEXCAL-P2P.exe' 'AetherionEXCAL-P2P.spec'
Build-ReleaseExecutable 'AetherionEXCAL-AutonomousNode.exe' 'AetherionEXCAL-AutonomousNode.spec'

Write-Host "`nPreparing installer dependencies..." -ForegroundColor Yellow
$prepareKubo = Join-Path $PSScriptRoot "prepare-kubo.ps1"
& $prepareKubo
if ($LASTEXITCODE -ne 0) {
    throw "Failed to prepare the verified Kubo IPFS binary."
}

$iscc = "C:\Program Files\Inno Setup 7\ISCC.exe"
if (-not (Test-Path $iscc)) {
    throw "Inno Setup compiler not found: $iscc"
}
New-Item -ItemType Directory -Force -Path "installer" | Out-Null
& $iscc "AetherionEXCAL-installer.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compilation failed with exit code $LASTEXITCODE."
}

$walletRelease = "installer\EXCAL-Wallet-$version-x64.exe"
Copy-Item -LiteralPath "dist\EXCAL-Wallet.exe" -Destination $walletRelease -Force

$artifacts = @(
    "dist\AetherionEXCAL.exe",
    "dist\EXCAL-Wallet.exe",
    "dist\AetherionEXCAL-Beacon.exe",
    "dist\AetherionEXCAL-StratumMiner.exe",
    "dist\AetherionEXCAL-P2P.exe",
    "dist\AetherionEXCAL-AutonomousNode.exe",
    "installer\AetherionEXCAL-SkyNet-Full-$version.exe",
    $walletRelease
)
foreach ($artifact in $artifacts) {
    if (-not (Test-Path $artifact) -or (Get-Item $artifact).Length -eq 0) {
        throw "Expected build artifact is missing or empty: $artifact"
    }
}

Write-Host "`n=============================================" -ForegroundColor Green
Write-Host "  All Release Binaries Built Successfully!" -ForegroundColor Green
Write-Host "=============================================" -ForegroundColor Green
$artifacts | ForEach-Object {
    $item = Get-Item $_
    Write-Host ("{0} ({1:N0} bytes)" -f $item.FullName, $item.Length) -ForegroundColor Green
}
