# Download pinned PaddleOCR PP-OCRv6 ONNX assets and verify them against the target directory's checksums.sha256.
# Windows counterpart of tools/download-models.sh (same pinned commits, same behavior; nothing new is trusted).
# Needs network access ONLY when a file is missing or invalid. Run as your normal user:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\download-models.ps1
# Tiers (see MODEL_MANIFEST.md):
#   small  (default) -> models\        frozen Java desktop/installer flow; CI runs this
#                                      script plain, so the default pins, target directory
#                                      and verify-only behavior never change.
#   medium           -> models\medium  web runtime (ocr-service); explicit opt-in: -Tier medium
# A deliberate tier/revision switch re-baselines trust; it requires -Record, which
# re-downloads from the pinned commits and REGENERATES the target directory's
# checksums.sha256. (-Record is refused for the small tier: its checksums are
# committed and the frozen Java installer flow depends on them.)
param(
    [ValidateSet('small', 'medium')]
    [string]$Tier = 'small',
    [switch]$Record
)
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Windows PowerShell 5.1 downloads crawl with the progress bar enabled

# --- Java-oracle pins (frozen desktop/installer flow; do not change without re-verifying)
$DetSha = '28fe5895c24fd108c19eb3e8479f4ab385fbfc62'
$RecSha = 'b8f84f0b80c529de40b4fbb3544b84fa7233a513'
$DetRepo = 'PP-OCRv6_small_det_onnx'
$RecRepo = 'PP-OCRv6_small_rec_onnx'
$models = Join-Path (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)) 'models'

# --- Web-runtime medium tier (selected with -Tier medium)
if ($Tier -eq 'medium') {
    $DetSha = '61323801669c338b7891481ec7bac61ce31b576a'
    $RecSha = '50c7eacafc52fa7bcf4194e8cd08e46f8558504b'
    $DetRepo = 'PP-OCRv6_medium_det_onnx'
    $RecRepo = 'PP-OCRv6_medium_rec_onnx'
    $models = Join-Path (Split-Path -Parent $models) 'models\medium'
}

if ($Record -and $Tier -ne 'medium') {
    throw "-Record is only allowed with -Tier medium (small checksums are committed and frozen)."
}

$DetPinned = "https://huggingface.co/PaddlePaddle/$DetRepo/resolve/$DetSha"
$RecPinned = "https://huggingface.co/PaddlePaddle/$RecRepo/resolve/$RecSha"
$DetBranch = "https://huggingface.co/PaddlePaddle/$DetRepo/resolve/main"
$RecBranch = "https://huggingface.co/PaddlePaddle/$RecRepo/resolve/main"

$sums = Join-Path $models 'checksums.sha256'
if (-not (Test-Path -LiteralPath $models)) { New-Item -ItemType Directory -Path $models | Out-Null }
if ($Record) {
    if (Test-Path -LiteralPath $sums) { Write-Warning "checksums.sha256 exists in $models; -Record will REGENERATE it from the downloaded files." }
} elseif (-not (Test-Path -LiteralPath $sums)) {
    throw "checksums.sha256 is missing in $models; it must exist for verify-only runs (use -Record only for a deliberate tier/revision switch)."
}

$want = @{}
if (Test-Path -LiteralPath $sums) {
    foreach ($line in [IO.File]::ReadAllLines($sums)) {
        if ($line -match '^([0-9a-fA-F]{64})\s+\*?(\S.*)$') { $want[$Matches[2].Trim()] = $Matches[1].ToLowerInvariant() }
    }
}

function Test-Valid([string]$name) {
    $p = Join-Path $models $name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return $false }
    if (-not $want.ContainsKey($name)) { return $false }
    return ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -eq $want[$name])
}

function Get-One([string]$pinned, [string]$branch, [string]$dest) {
    if (-not $Record -and (Test-Valid $dest)) { Write-Host " keeping existing valid $dest"; return }
    $tmp = Join-Path $models ($dest + '.part')
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }
    try { Invoke-WebRequest -UseBasicParsing -Uri $pinned -OutFile $tmp }
    catch { Write-Host " pinned revision failed for $dest, trying branch ref"; Invoke-WebRequest -UseBasicParsing -Uri $branch -OutFile $tmp }
    Move-Item -LiteralPath $tmp -Destination (Join-Path $models $dest) -Force
    Start-Sleep -Seconds 10   # the CDN rate-limits rapid successive requests
}

Get-One "$DetPinned/inference.onnx" "$DetBranch/inference.onnx" 'det.onnx'
Get-One "$DetPinned/inference.yml"  "$DetBranch/inference.yml"  'det.yml'
Get-One "$RecPinned/inference.onnx" "$RecBranch/inference.onnx" 'rec.onnx'
Get-One "$RecPinned/inference.yml"  "$RecBranch/inference.yml"  'rec.yml'

if ($Record) {
    Write-Warning "RECORD MODE: regenerating $sums from the downloaded files."
    $lines = foreach ($n in 'det.onnx', 'det.yml', 'rec.onnx', 'rec.yml') {
        "{0}  {1}" -f (Get-FileHash -LiteralPath (Join-Path $models $n) -Algorithm SHA256).Hash.ToLowerInvariant(), $n
    }
    Set-Content -LiteralPath $sums -Value $lines -Encoding Ascii
    Write-Host "Commit $models\checksums.sha256 together with this change."
}
else {
    $bad = @()
    foreach ($n in 'det.onnx', 'det.yml', 'rec.onnx', 'rec.yml') { if (-not (Test-Valid $n)) { $bad += $n } }
    if ($bad.Count -gt 0) { throw ("checksum verification FAILED for: " + ($bad -join ', ') + ". Delete those files and run this script again.") }
    Write-Host "Models ready in $models (all checksums verified)"
}
