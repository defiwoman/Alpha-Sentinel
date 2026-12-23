# Windows setup. Installs into .venv only.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))"
if ($LASTEXITCODE -ne 0) { throw "Python 3.12 or newer is required" }
py -3 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q -r requirements.lock
if ($LASTEXITCODE -ne 0) { throw "dependency install failed" }
& $py -m pip install -q --no-deps -e .
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
& $py -m pytest
