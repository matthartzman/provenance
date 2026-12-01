# Verifies the tool's own source files before every build.
# Catches OneDrive truncation, cloud-only placeholders and empty files.
$root = Split-Path $PSScriptRoot -Parent
$manifest = Join-Path $root 'manifest.sha256'
$fail = @()

if ($env:OneDrive -and $root.StartsWith($env:OneDrive, [StringComparison]::OrdinalIgnoreCase)) {
  Write-Host "WARN repository is inside OneDrive ($root); clone it to C:\work instead." -ForegroundColor Yellow
}

if (-not (Test-Path $manifest)) {
  Write-Host 'FAIL manifest.sha256 not found; run scripts/update-manifest.ps1 on a known-good checkout.' -ForegroundColor Red
  exit 1
}

foreach ($line in Get-Content $manifest) {
  if (-not $line.Trim()) { continue }
  $hash, $rel = $line -split '\s+', 2
  $path = Join-Path $root $rel
  if (-not (Test-Path $path)) { $fail += "missing: $rel"; continue }
  $item = Get-Item $path
  if ([int]$item.Attributes -band 0x401000) { $fail += "cloud-only (OneDrive): $rel"; continue }
  if ($item.Length -eq 0) { $fail += "empty: $rel"; continue }
  if ((Get-FileHash $path -Algorithm SHA256).Hash -ne $hash) { $fail += "changed or truncated: $rel" }
}

uv run python -m compileall -q (Join-Path $root 'src') | Out-Null
if ($LASTEXITCODE -ne 0) { $fail += 'Python files do not compile' }

if (Get-Command git -ErrorAction SilentlyContinue) {
  $changed = git -C $root diff --name-only
  if ($changed) { Write-Host "WARN uncommitted changes: $($changed -join ', ')" -ForegroundColor Yellow }
}

if ($fail) {
  $fail | ForEach-Object { Write-Host "FAIL $_" -ForegroundColor Red }
  exit 1
}
Write-Host 'All source files intact.' -ForegroundColor Green
