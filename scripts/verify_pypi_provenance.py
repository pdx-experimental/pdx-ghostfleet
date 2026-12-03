"""Verify the installed Kernel and Engine are the exact public PyPI releases.

Checks, per package:
  1. installed distribution version equals the pin in docs/lock/pypi-wheels.json
  2. no direct_url.json (so not an editable, local-path, or git install)
  3. the imported module file lives under site-packages
  4. the wheel downloaded from the recorded URL matches the recorded SHA-256
  5. every file hash listed in the wheel's RECORD matches the installed file

Exit code 0 only if every check passes.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import importlib
import io
import json
import sys
import zipfile
from importlib import metadata
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "docs" / "lock" / "pypi-wheels.json"
IMPORTS = {"prodocux": "prodocux_kernel", "pdx-artifact-engine": "pdx_artifact_engine"}


def record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def verify(name: str, info: dict, client: httpx.Client) -> list[str]:
    problems: list[str] = []
    dist = metadata.distribution(name)
    if dist.version != info["version"]:
        problems.append(f"{name}: installed {dist.version}, pinned {info['version']}")
    if dist.read_text("direct_url.json") is not None:
        problems.append(f"{name}: direct_url.json present (editable, local, or VCS install)")
    module = importlib.import_module(IMPORTS[name])
    module_path = Path(module.__file__).resolve()
    if "site-packages" not in module_path.parts:
        problems.append(f"{name}: import path {module_path} is not under site-packages")
    wheels = [f for f in info["files"] if f["packagetype"] == "bdist_wheel"]
    if not wheels:
        problems.append(f"{name}: no wheel recorded in lock file")
        return problems
    wheel = wheels[0]
    blob = client.get(wheel["url"]).content
    if hashlib.sha256(blob).hexdigest() != wheel["sha256"]:
        problems.append(f"{name}: downloaded wheel SHA-256 differs from lock file")
        return problems
    site = Path(dist.locate_file("")).resolve()
    mismatched = 0
    checked = 0
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        record_name = next(n for n in zf.namelist() if n.endswith(".dist-info/RECORD"))
        for row in csv.reader(io.StringIO(zf.read(record_name).decode("utf-8"))):
            path, digest = row[0], row[1]
            if not digest or path.endswith(".pyc") or ".dist-info/" in path:
                continue
            installed = site / path
            checked += 1
            if not installed.is_file() or record_hash(installed.read_bytes()) != digest:
                mismatched += 1
                problems.append(f"{name}: installed file differs from wheel: {path}")
    print(f"  {name}=={dist.version}: {checked} files compared, {mismatched} mismatched")
    print(f"    import path: {module_path.parent}")
    return problems


def main() -> int:
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    problems: list[str] = []
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        for name, info in lock["packages"].items():
            problems.extend(verify(name, info, client))
    if problems:
        print("PROVENANCE CHECK FAILED")
        for p in problems[:20]:
            print(" -", p)
        return 1
    print("PROVENANCE CHECK PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
