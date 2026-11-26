#Requires -Version 5.1
<#
.SYNOPSIS
  Build a self-contained Windows client folder + zip.
  Includes portable Python, portable Node, deps, Playwright Chromium, and .env.
  Client only double-clicks START.bat.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$ReleaseRoot = Join-Path $Root "release"
$Cache = Join-Path $ReleaseRoot ".cache"
$AppName = "AI-Insurance-Portal"
$Stage = Join-Path $ReleaseRoot $AppName
$Stamp = Get-Date -Format "yyyyMMdd-HHmm"
$ZipPath = Join-Path $ReleaseRoot "$AppName-Client-$Stamp.zip"

$PythonVersion = "3.11.9"
$PythonZipName = "python-$PythonVersion-embed-amd64.zip"
$PythonUrl = "https://www.python.org/ftp/python/$PythonVersion/$PythonZipName"

$NodeVersion = "20.18.1"
$NodeZipName = "node-v$NodeVersion-win-x64.zip"
$NodeUrl = "https://nodejs.org/dist/v$NodeVersion/$NodeZipName"

function Write-Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Write-Ok($m) { Write-Host "    $m" -ForegroundColor Green }

function Get-CachedDownload([string]$Url, [string]$FileName) {
  New-Item -ItemType Directory -Force -Path $Cache | Out-Null
  $dest = Join-Path $Cache $FileName
  if (-not (Test-Path $dest)) {
    Write-Host "    Downloading $FileName ..."
    Invoke-WebRequest -Uri $Url -OutFile $dest -UseBasicParsing
  } else {
    Write-Host "    Using cached $FileName"
  }
  return $dest
}

function Copy-TreeFiltered([string]$Source, [string]$Dest, [string[]]$ExcludeDirNames) {
  New-Item -ItemType Directory -Force -Path $Dest | Out-Null
  Get-ChildItem -Path $Source -Force | ForEach-Object {
    if ($_.PSIsContainer -and ($ExcludeDirNames -contains $_.Name)) { return }
    $target = Join-Path $Dest $_.Name
    if ($_.PSIsContainer) {
      Copy-TreeFiltered -Source $_.FullName -Dest $target -ExcludeDirNames $ExcludeDirNames
    } else {
      Copy-Item $_.FullName $target -Force
    }
  }
}

Write-Host @"

Build self-contained Windows client package
-------------------------------------------
Source: $Root
Output: $Stage

"@

# --- Preconditions ---
Write-Step "Checking source files"
$backendEnv = Join-Path $Root "backend\.env"
$frontendEnv = Join-Path $Root "frontend\.env.local"
if (-not (Test-Path $backendEnv)) { throw "Missing backend\.env — create it before packing." }
if (-not (Test-Path $frontendEnv)) { throw "Missing frontend\.env.local" }
if (-not (Test-Path (Join-Path $Root "backend\requirements.txt"))) { throw "Missing backend\requirements.txt" }
Write-Ok "Source .env files present"

# --- Clean stage ---
Write-Step "Preparing stage folder"
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Stage | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "runtime") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "logs") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "backend\data") | Out-Null

# --- Portable Python ---
Write-Step "Installing portable Python $PythonVersion"
$pyZip = Get-CachedDownload $PythonUrl $PythonZipName
$pyDir = Join-Path $Stage "runtime\python"
New-Item -ItemType Directory -Force -Path $pyDir | Out-Null
Expand-Archive -Path $pyZip -DestinationPath $pyDir -Force

$pth = Get-ChildItem $pyDir -Filter "python*._pth" | Select-Object -First 1
if (-not $pth) { throw "python*._pth not found in embeddable Python" }
$pthText = Get-Content $pth.FullName -Raw
$pthText = $pthText -replace "(?m)^#\s*import site\s*$", "import site"
if ($pthText -notmatch "(?m)^import site\s*$") {
  $pthText = $pthText.TrimEnd() + "`r`nimport site`r`n"
}
if ($pthText -notmatch "Lib\\site-packages") {
  $pthText = $pthText.TrimEnd() + "`r`nLib\\site-packages`r`n"
}
Set-Content -Path $pth.FullName -Value $pthText -Encoding ASCII

$getPip = Join-Path $Cache "get-pip.py"
if (-not (Test-Path $getPip)) {
  Write-Host "    Downloading get-pip.py ..."
  Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPip -UseBasicParsing
}
$pythonExe = Join-Path $pyDir "python.exe"
& $pythonExe $getPip --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw "get-pip failed" }
Write-Ok "Portable Python + pip ready"

# --- Portable Node ---
Write-Step "Installing portable Node $NodeVersion"
$nodeZip = Get-CachedDownload $NodeUrl $NodeZipName
$nodeStage = Join-Path $Cache "node-extract"
if (Test-Path $nodeStage) { Remove-Item $nodeStage -Recurse -Force }
Expand-Archive -Path $nodeZip -DestinationPath $nodeStage -Force
$nodeExtracted = Get-ChildItem $nodeStage -Directory | Select-Object -First 1
$nodeDir = Join-Path $Stage "runtime\node"
Move-Item $nodeExtracted.FullName $nodeDir
Write-Ok "Portable Node ready"

# --- Copy backend (with .env) ---
Write-Step "Copying backend"
$backendSrc = Join-Path $Root "backend"
$backendDst = Join-Path $Stage "backend"
$backendExclude = @(".venv", "__pycache__", ".pytest_cache", "data", ".mypy_cache", ".ruff_cache")
Copy-TreeFiltered -Source $backendSrc -Dest $backendDst -ExcludeDirNames $backendExclude
# Ensure .env is present even if somehow skipped
Copy-Item $backendEnv (Join-Path $backendDst ".env") -Force
New-Item -ItemType Directory -Force -Path (Join-Path $backendDst "data") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $backendDst "data\uploads") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $backendDst "data\browser") | Out-Null
Write-Ok "Backend copied (including .env)"

# --- Install Python deps into portable Python ---
Write-Step "Installing Python packages into portable runtime"
$browsersPath = Join-Path $Stage "runtime\ms-playwright"
$env:PLAYWRIGHT_BROWSERS_PATH = $browsersPath
& $pythonExe -m pip install --no-warn-script-location -r (Join-Path $backendDst "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Write-Ok "Python packages installed"

Write-Step "Installing Playwright Chromium into package"
& $pythonExe -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "playwright install chromium failed" }
Write-Ok "Playwright Chromium bundled"

# --- Copy frontend and install/build with portable Node ---
Write-Step "Copying frontend"
$frontendSrc = Join-Path $Root "frontend"
$frontendDst = Join-Path $Stage "frontend"
$frontendExclude = @("node_modules", ".next", ".next-build", ".turbo")
Copy-TreeFiltered -Source $frontendSrc -Dest $frontendDst -ExcludeDirNames $frontendExclude
Copy-Item $frontendEnv (Join-Path $frontendDst ".env.local") -Force
Write-Ok "Frontend copied (including .env.local)"

$nodeExe = Join-Path $nodeDir "node.exe"
$npmCmd = Join-Path $nodeDir "npm.cmd"
Write-Step "npm install (portable Node)"
Push-Location $frontendDst
try {
  & $npmCmd install
  if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
  Write-Ok "node_modules ready"

  Write-Step "Building production frontend"
  $env:NEXT_DIST_DIR = ".next-build"
  $env:NEXT_PUBLIC_API_BASE_URL = "http://localhost:8000"
  & $npmCmd run build
  if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
  Write-Ok "Frontend production build ready"
} finally {
  Pop-Location
}

# --- Launcher scripts ---
Write-Step "Copying START.bat / STOP.bat / README.txt"
$launcherSrc = Join-Path $Root "tools\client-launchers"
Copy-Item (Join-Path $launcherSrc "*") $Stage -Force
Write-Ok "Launchers copied"

# --- Zip ---
Write-Step "Creating zip"
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path $Stage -DestinationPath $ZipPath -CompressionLevel Optimal
$zipSize = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
$folderSize = [math]::Round(((Get-ChildItem $Stage -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 1)
Write-Ok "Folder: $Stage ($folderSize MB)"
Write-Ok "Zip:    $ZipPath ($zipSize MB)"

Write-Host @"

DONE
----
Give the client: $ZipPath
They unzip and double-click START.bat only.

"@ -ForegroundColor Green
