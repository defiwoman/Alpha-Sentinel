# Copies the newest Alpha Sentinel backups from your server to this Windows PC. Free, and off Oracle entirely.
#   powershell -ExecutionPolicy Bypass -File get-backup.ps1 -Server 203.0.113.10 -Key "$HOME\.ssh\oracle-sentinel.key"
param(
  [Parameter(Mandatory = $true)][string]$Server,
  [Parameter(Mandatory = $true)][string]$Key,
  [string]$Folder = "$HOME\Documents\AlphaSentinelBackups",
  [int]$Keep = 12
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $Folder | Out-Null
$name = ssh -i $Key -o BatchMode=yes "ubuntu@$Server" "ls -1 /opt/alpha-sentinel/backups/ | grep '^alpha-sentinel-.*[.]tar[.]gz$' | tail -1"
if ($LASTEXITCODE -ne 0 -or -not $name) { throw "No backup found on the server yet, or the connection failed." }
$name = $name.Trim()
if ($name -notmatch '^alpha-sentinel-[0-9_-]+\.tar\.gz$') { throw "Unexpected file name: $name" }
$target = Join-Path $Folder $name
if (Test-Path $target) { Write-Host "Already have the newest backup: $target"; exit 0 }
scp -i $Key -o BatchMode=yes "ubuntu@${Server}:/opt/alpha-sentinel/backups/$name" "$target.part"
if ($LASTEXITCODE -ne 0) { throw "Copy failed." }
$want = (ssh -i $Key -o BatchMode=yes "ubuntu@$Server" "sha256sum /opt/alpha-sentinel/backups/$name").Split(" ")[0].ToUpper()
$got = (Get-FileHash "$target.part" -Algorithm SHA256).Hash
if ($want -ne $got) { Remove-Item "$target.part"; throw "The copy does not match the original. Try again." }
Move-Item "$target.part" $target
Get-ChildItem $Folder -Filter "alpha-sentinel-*.tar.gz" | Sort-Object Name -Descending | Select-Object -Skip $Keep | Remove-Item
Write-Host "Saved and checked: $target"
