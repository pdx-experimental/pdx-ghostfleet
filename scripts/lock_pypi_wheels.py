"""Record the public PyPI release files (URL + SHA-256) of the pinned Kernel and Engine.

Writes docs/lock/pypi-wheels.json. Network access to pypi.org is required.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PINS = {"prodocux": "0.3.0rc13", "pdx-artifact-engine": "0.3.0a13"}
OUT = ROOT / "docs" / "lock" / "pypi-wheels.json"


def main() -> int:
    packages = {}
    with httpx.Client(timeout=30) as client:
        for name, version in PINS.items():
            response = client.get(f"https://pypi.org/pypi/{name}/{version}/json")
            response.raise_for_status()
            files = [
                {
                    "filename": item["filename"],
                    "packagetype": item["packagetype"],
                    "url": item["url"],
                    "sha256": item["digests"]["sha256"],
                    "size": item["size"],
                    "upload_time": item["upload_time_iso_8601"],
                }
                for item in response.json()["urls"]
            ]
            if not files:
                print(f"no files published for {name}=={version}", file=sys.stderr)
                return 1
            packages[name] = {"version": version, "files": sorted(files, key=lambda f: f["filename"])}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"index": "https://pypi.org", "packages": packages}, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT.relative_to(ROOT))
    for name, info in packages.items():
        for f in info["files"]:
            print(f"  {name}=={info['version']}  {f['filename']}  {f['sha256'][:16]}...")
    return 0


if __name__ == "__main__":
    sys.exit(main())
