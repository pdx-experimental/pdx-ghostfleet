"""Content-addressed artifact store shared by every Engine service.

The Engine re-reads artifacts through this resolver when it freezes receipts, so every report,
patch, manifest and evidence document GhostFleet produces is stored here first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import rfc8785
from pdx_artifact_engine.contracts.external_operations import validation as engine_validation

ARTIFACT_NAMESPACE = "ghostfleet"


class ArtifactStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put_json(self, value: Any) -> dict[str, Any]:
        return self.put_bytes(rfc8785.dumps(value), "application/json")

    def put_bytes(self, raw: bytes, media_type: str) -> dict[str, Any]:
        digest = engine_validation.sha(raw)
        path = self.root / digest
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(raw)
            tmp.replace(path)
        return {
            "schema_version": "prodocux_opaque_artifact_v1",
            "artifact_id": "art_" + digest,
            "uri": f"artifact://{ARTIFACT_NAMESPACE}/{digest}",
            "sha256": digest,
            "size_bytes": len(raw),
            "media_type": media_type,
        }

    def get(self, sha256: str) -> bytes:
        raw = (self.root / sha256).read_bytes()
        if engine_validation.sha(raw) != sha256:
            raise ValueError(f"artifact {sha256} is corrupt")
        return raw

    def resolve(self, artifact: dict[str, Any]) -> bytes:
        """Engine `artifact_resolver`: full identity must match the stored bytes."""
        raw = self.get(artifact["sha256"])
        if len(raw) != artifact["size_bytes"]:
            raise ValueError(f"artifact {artifact['artifact_id']} size mismatch")
        return raw
