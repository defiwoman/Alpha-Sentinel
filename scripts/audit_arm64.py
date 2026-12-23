"""Check that every pinned dependency installs on Linux ARM64 without compiling anything."""
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PY = "313"  # matches the Docker base image


def look(line):
    name, ver = line.split("==")
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{ver}/json", timeout=30) as r:
        files = [f["filename"] for f in json.load(r)["urls"]]
    pure = [f for f in files if f.endswith("-none-any.whl")]
    arm = [f for f in files if re.search(rf"-cp{PY}-(cp{PY}|abi3)-manylinux.*aarch64|-cp3\d+-abi3-manylinux.*aarch64", f)]
    return name, ver, "pure Python" if pure else "ARM64 wheel" if arm else "MISSING", (arm or pure or ["none"])[0]


rows = list(ThreadPoolExecutor(8).map(look, [x for x in Path("requirements.lock").read_text().split() if "==" in x]))
for r in rows:
    print(f"{r[0]:20} {r[1]:12} {r[2]:12} {r[3]}")
bad = [r[0] for r in rows if r[2] == "MISSING"]
print(f"{len(rows) - len(bad)} of {len(rows)} install on ARM64 without a compiler" + (f"; missing: {bad}" if bad else ""))
sys.exit(bool(bad))
