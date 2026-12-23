#!/usr/bin/env sh
# Linux/macOS setup. Installs into .venv only.
set -eu
cd "$(dirname "$0")/.."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Python 3.12 or newer is required"; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install -q -r requirements.lock
.venv/bin/python -m pip install -q --no-deps -e .
[ -f .env ] || cp .env.example .env
.venv/bin/python -m pytest
