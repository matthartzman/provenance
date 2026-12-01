# Records SHA-256 hashes of every source file. Run once after cloning,
# and again after each intentional code change.
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
  $files = Get-ChildItem src, scripts, data, tests -Recurse -File |
    Where-Object { $_.FullName -notmatch '__pycache__' }
  $files += Get-Item pyproject.toml
  $files | ForEach-Object {
    '{0}  {1}' -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash, (Resolve-Path -Relative $_.FullName)
  } | Set-Content manifest.sha256
  Write-Host "Recorded $($files.Count) files in manifest.sha256." -ForegroundColor Green
}
finally { Pop-Location }
